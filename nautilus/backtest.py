"""Run the one-bar breakout strategy on one datalake series with the Nautilus backtest engine.

Run:  python3 -m nautilus.backtest --series ES EMD YM QQQ SPY --out results/nautilus
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

import pandas as pd

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models.fee import FeeModel, FixedFeeModel
from nautilus_trader.backtest.models.fill import OneTickSlippageFillModel
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.objects import Money

from nautilus.one_bar_breakout import OneBarBreakout, OneBarBreakoutConfig
from nautilus.prepare import prepare
from nautilus.rule import DEFAULT_EXIT_MODE, EXIT_MODES, RuleParams
from nautilus.series import SERIES, SeriesSpec

STARTING_BALANCE = 10_000_000

logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
logging.getLogger().setLevel(logging.WARNING)


class ZeroFeeModel(FeeModel):
    """Charge nothing, for a series whose declared `round_turn_cost` is zero.

    `FixedFeeModel` refuses a commission that is not positive, so a free series cannot use it.
    The engine calls this model exactly as it calls any other fee model.
    """

    def get_commission(self, order, fill_qty, fill_px, instrument):
        return Money(0.0, instrument.quote_currency)


def fee_model_for(spec: SeriesSpec) -> FeeModel:
    """The venue fee model a series' declared round-turn cost asks for."""
    if spec.round_turn_cost == 0.0:
        return ZeroFeeModel()
    return FixedFeeModel(commission=Money(spec.round_turn_cost / 2, USD))


def metrics(trades, frame: pd.DataFrame, spec: SeriesSpec, extra: dict) -> dict:
    if not trades:
        return {"series": spec.key, "proxy": spec.proxy, "trades": 0, **extra}
    table = pd.DataFrame([asdict(t) for t in trades])
    table["gross"] = table["dollars"]
    table["net"] = table["dollars"] - table["commission"]
    daily = table.groupby("session")["net"].sum().sort_index()
    equity = daily.cumsum()
    years = (frame["ts_event"].iloc[-1] - frame["ts_event"].iloc[0]) / 1e9 / 86400 / 365.25
    drawdown = equity - equity.cummax()
    returns = daily.to_numpy()
    std = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    downside = returns[returns < 0]
    down_std = math.sqrt(float((downside**2).mean())) if len(downside) else 0.0
    mean = float(returns.mean())
    wins = float(table.loc[table["net"] > 0, "net"].sum())
    losses = float(-table.loc[table["net"] < 0, "net"].sum())
    annual = float(table["net"].sum()) / years if years > 0 else float("nan")
    max_dd = float(drawdown.min())
    return {
        "series": spec.key,
        "proxy": spec.proxy,
        "trades": len(table),
        "active_days": int(daily.index.nunique()),
        "max_entries_in_a_session": int(table.groupby("session").size().max()),
        "trades_per_active_day": len(table) / max(daily.index.nunique(), 1),
        "win_rate": float((table["net"] > 0).mean()),
        "avg_trade_gross": float(table["gross"].mean()),
        "avg_trade_net": float(table["net"].mean()),
        "total_gross": float(table["gross"].sum()),
        "total_net": float(table["net"].sum()),
        "annual_net": annual,
        "max_dd": max_dd,
        "sharpe": mean / std * math.sqrt(252) if std > 0 else float("nan"),
        "sortino": mean / down_std * math.sqrt(252) if down_std > 0 else float("nan"),
        "calmar": annual / abs(max_dd) if max_dd < 0 else float("nan"),
        "profit_factor": wins / losses if losses > 0 else float("nan"),
        "stop_breach_rate": float(table["stop_breached"].mean()),
        "long_share": float((table["side"] == "long").mean()),
        "years": years,
        "first_trade": str(pd.to_datetime(table["entry_ts"].min(), unit="ns", utc=True)),
        "last_trade": str(pd.to_datetime(table["entry_ts"].max(), unit="ns", utc=True)),
        "caveat": spec.caveat,
        **extra,
    }


@contextmanager
def engine_logs_silenced():
    """The engine logs every event at INFO; keep it off the console and off the disk."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    saved = os.dup(1)
    os.dup2(devnull, 1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(devnull)


def trades_frame(records, spec: SeriesSpec) -> pd.DataFrame:
    """One row per round trip with both legs, slippage, commission and running equity."""
    tick = float(spec.price_increment)
    size = spec.dollars_per_point * spec.trade_quantity
    rows = []
    equity = 0.0
    for trade_id, record in enumerate(records, start=1):
        direction = 1.0 if record.side == "long" else -1.0
        reference_points = (record.exit_reference_px - record.entry_reference_px) * direction
        gross_at_reference = reference_points * size
        slippage_dollars = gross_at_reference - record.dollars
        notional = record.entry_px * size
        equity += record.dollars - record.commission
        rows.append(
            {
                "series": spec.key,
                "proxy": spec.proxy,
                "trade_id": trade_id,
                "session": record.session,
                "side": record.side,
                "quantity": record.entry_quantity,
                "entry_ts_ns": record.entry_ts,
                "entry_ts_utc": str(pd.Timestamp(record.entry_ts, unit="ns", tz="UTC")),
                "entry_order_type": record.entry_order_type,
                "entry_client_order_id": record.entry_client_order_id,
                "entry_position_id": record.entry_position_id,
                "entry_liquidity": record.entry_liquidity,
                "entry_trigger_price": record.entry_reference_px,
                "entry_fill_price": record.entry_px,
                "entry_commission": record.entry_commission,
                "exit_ts_ns": record.exit_ts,
                "exit_ts_utc": str(pd.Timestamp(record.exit_ts, unit="ns", tz="UTC")),
                "exit_order_type": record.exit_order_type,
                "exit_client_order_id": record.exit_client_order_id,
                "exit_liquidity": record.exit_liquidity,
                "exit_reference_price": record.exit_reference_px,
                "exit_fill_price": record.exit_px,
                "exit_commission": record.exit_commission,
                "notional_dollars": notional,
                "points": record.points,
                "gross_dollars": record.dollars,
                "gross_at_reference": gross_at_reference,
                "slippage_dollars": slippage_dollars,
                "slippage_ticks": slippage_dollars / (tick * size),
                "commission_dollars": record.commission,
                "commission_ticks": record.commission / (tick * size),
                "commission_bps": record.commission / notional * 1e4 if notional else float("nan"),
                "net_dollars": record.dollars - record.commission,
                "equity_after": equity,
                "stop_breached": record.stop_breached,
            }
        )
    return pd.DataFrame(rows)


def require_supported_slippage(slippage_ticks: int) -> None:
    """Fail before any backtest work when the engine's one-tick slippage model was asked for.

    `OneTickSlippageFillModel` replaces the venue book with unlimited volume one tick beyond the
    current best quote, and that synthetic book is the only one the engine prices a market fill
    from. A triggered stop therefore fills at the current best quote plus a tick instead of at its
    trigger price, which is the reference the strategy declared for it: measured 1,000,001 ticks
    away on the synthetic check series at the EMD spec's `0.000001` increment, 101 ticks at a
    `0.01` increment, and 640,100 ticks away on EMD's committed slippage table. The fill contract
    has to reject that, so the option is refused up front rather than after a full backtest.
    """
    if slippage_ticks:
        raise ValueError(
            f"--slippage-ticks {slippage_ticks} cannot be run on this data: "
            "OneTickSlippageFillModel prices a triggered stop from its own synthetic book, one tick "
            "beyond the current best quote, instead of from the stop trigger, so entry fills land far "
            "outside the one tick the fill contract allows (measured 1,000,001 ticks on the synthetic "
            "check series at the EMD increment and 640,100 ticks on EMD). Run with --slippage-ticks 0; "
            "see nautilus/README.md."
        )


def run_series(key: str, params: RuleParams | None = None, slippage_ticks: int = 0) -> tuple[dict, pd.DataFrame]:
    require_supported_slippage(slippage_ticks)
    prepared = prepare(SERIES[key])
    spec = prepared.spec
    frame = prepared.frame
    # The day boundary is declared per series, so it is not a caller choice.
    params = replace(
        params or RuleParams(),
        day_boundary_tz=spec.day_boundary_tz,
        day_boundary_hour=spec.day_boundary_hour,
    )

    engine = BacktestEngine()
    logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
    engine.add_venue(
        venue=prepared.venue,
        oms_type=OmsType.HEDGING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(STARTING_BALANCE, USD)],
        fee_model=fee_model_for(spec),
        fill_model=OneTickSlippageFillModel() if slippage_ticks else None,
        reject_stop_orders=False,
        use_message_queue=True,
        bar_execution=True,
        bar_adaptive_high_low_ordering=False,
    )
    engine.add_instrument(prepared.instrument)
    engine.add_data(prepared.bars)
    strategy = OneBarBreakout(
        OneBarBreakoutConfig.from_params(
            params,
            instrument_id=str(prepared.instrument_id),
            bar_type=str(prepared.bar_type),
            trade_quantity=spec.trade_quantity,
            dollars_per_point=spec.dollars_per_point,
            price_precision=spec.price_precision,
        )
    )
    engine.add_strategy(strategy)
    with engine_logs_silenced():
        engine.run()

    extra = {
        "exit_mode": params.exit_mode,
        "slippage_ticks": slippage_ticks,
        "bars": len(frame),
        "entry_fills": strategy.entry_fills,
        "bars_skipped_by_cap": strategy.skipped_by_cap,
        "round_turn_cost": spec.round_turn_cost,
        "bar_type": str(prepared.bar_type),
    }
    row = metrics(strategy.trades, frame, spec, extra)
    return row, trades_frame(strategy.trades, spec)


def run_and_write(key: str, out: Path, params: RuleParams, slippage_ticks: int) -> dict:
    row, table = run_series(key, params=params, slippage_ticks=slippage_ticks)
    table.to_csv(out / f"trades_{key}.csv", index=False)
    (out / f"{key}.json").write_text(json.dumps(row, indent=2, default=str))
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--out", default="results/nautilus")
    parser.add_argument("--jobs", type=int, default=min(len(SERIES), os.cpu_count() or 1))
    parser.add_argument("--exit-mode", default=DEFAULT_EXIT_MODE, choices=list(EXIT_MODES))
    parser.add_argument("--slippage-ticks", type=int, default=0, choices=[0, 1])
    args = parser.parse_args()
    require_supported_slippage(args.slippage_ticks)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(
            pool.map(
                run_and_write,
                args.series,
                [out] * len(args.series),
                [RuleParams(exit_mode=args.exit_mode)] * len(args.series),
                [args.slippage_ticks] * len(args.series),
            )
        )
    pd.DataFrame(rows).to_csv(out / "metrics.csv", index=False)
    for row in rows:
        print(
            f"{row['series']} ({row['proxy']}): trades={row.get('trades')} "
            f"avg_net={row.get('avg_trade_net')} total_net={row.get('total_net')} "
            f"max_dd={row.get('max_dd')} sharpe={row.get('sharpe')}"
        )


if __name__ == "__main__":
    main()
