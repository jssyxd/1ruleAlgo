"""Run the One Rule, One Bar strategy in NautilusTrader on the NQ 30-minute OHLCV bars.

Data: research/numerai-1ruleAlgo/data/nq_30min.parquet (34,959 bars, 2022-12-27..2025-12-11),
built from the 1-minute vendor file. Instrument: NQ futures, $20/point, tick 0.25, $1,000 stop
(reported as a diagnostic; Nautilus bar execution cannot enforce a protective stop inside the
entry bar). Costs are a placeholder $2.10 per side (round-turn $4.20); slippage is applied in
post-processing because the engine's one-tick fill model cannot price stop entries (see
research/alphakiln-1ruleAlgo/nautilus/README.md).

Run from the workspace root:
    python3 verification/design/scripts/nq30_nautilus_backtest.py
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
ALPHA = ROOT / "research" / "alphakiln-1ruleAlgo"
sys.path.insert(0, str(ALPHA))

from nautilus.backtest import (  # noqa: E402
    STARTING_BALANCE,
    engine_logs_silenced,
    metrics,
    trades_frame,
)
from nautilus.one_bar_breakout import OneBarBreakout, OneBarBreakoutConfig  # noqa: E402
from nautilus.prepare import prepare  # noqa: E402
from nautilus.rule import (  # noqa: E402
    DAY_BOUNDARY_TZ,
    RuleParams,
    day_boundary_hour_for,
)
from nautilus.series import SERIES, SeriesSpec  # noqa: E402

from nautilus_trader.backtest.engine import BacktestEngine  # noqa: E402
from nautilus_trader.backtest.models.fee import FixedFeeModel  # noqa: E402
from nautilus_trader.model.currencies import USD  # noqa: E402
from nautilus_trader.model.enums import AccountType, OmsType  # noqa: E402
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue  # noqa: E402
from nautilus_trader.model.objects import Money  # noqa: E402

logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
logging.getLogger().setLevel(logging.WARNING)

DATA = ROOT / "research" / "numerai-1ruleAlgo" / "data" / "nq_30min.parquet"
OUT = ROOT / "verification" / "design" / "output" / "nq30_nautilus"
VENUE = Venue("XCME")
IID = InstrumentId(Symbol("NQ"), VENUE)


def load_frame() -> pd.DataFrame:
    df = pd.read_parquet(DATA).reset_index()
    ts = pd.to_datetime(df["end"], utc=True)
    return pd.DataFrame(
        {
            "ts_event": ts.astype("int64"),
            "open": df["open"].astype(float).to_numpy(),
            "high": df["high"].astype(float).to_numpy(),
            "low": df["low"].astype(float).to_numpy(),
            "close": df["close"].astype(float).to_numpy(),
            "volume": df["volume"].fillna(0).astype(float).to_numpy(),
        }
    )


def run_one(prepared, spec: SeriesSpec, cost: float, exit_mode: str) -> tuple[dict, pd.DataFrame]:
    engine = BacktestEngine()
    engine.add_venue(
        venue=prepared.venue,
        oms_type=OmsType.HEDGING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(STARTING_BALANCE, USD)],
        fee_model=FixedFeeModel(commission=Money(cost / 2, USD)) if cost > 0 else None,
        fill_model=None,
        reject_stop_orders=False,
        use_message_queue=True,
        bar_execution=True,
        bar_adaptive_high_low_ordering=False,
    )
    engine.add_instrument(prepared.instrument)
    engine.add_data(prepared.bars)
    params = RuleParams(exit_mode=exit_mode)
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
        "exit_mode": exit_mode,
        "slippage_ticks": 0,
        "bars": len(prepared.frame),
        "entry_fills": strategy.entry_fills,
        "bars_skipped_by_cap": strategy.skipped_by_cap,
        "round_turn_cost": cost,
        "bar_type": str(prepared.bar_type),
    }
    row = metrics(strategy.trades, prepared.frame, replace(spec, round_turn_cost=cost), extra)
    return row, trades_frame(strategy.trades, replace(spec, round_turn_cost=cost))


def main() -> None:
    frame = load_frame()
    spec = SERIES["ES"].__class__(
        key="NQ",
        proxy="NQ 30m OHLCV (nq_30min.parquet)",
        lake_path="",
        instrument_kind="futures",
        dollars_per_point=20.0,
        trade_quantity=1,
        price_precision=2,
        price_increment="0.25",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=day_boundary_hour_for("futures"),
        stop_dollars=1000.0,
        round_turn_cost=4.20,
        session_filter="all",
        caveat="Bar-only engine: entry stop fills at its trigger; exit fills at the entry bar close; "
               "$1,000 stop is a diagnostic (stop_breached) and is not enforced; no segment reset.",
    )
    prepared = prepare(spec, frame=frame, instrument_id=IID)
    OUT.mkdir(parents=True, exist_ok=True)

    rows = []
    for cost, mode in ((0.0, "entry_bar_close"), (4.20, "entry_bar_close"), (4.20, "next_bar_close")):
        row, table = run_one(prepared, spec, cost, mode)
        name = f"{mode}_{cost:.2f}"
        (OUT / f"{name}.json").write_text(json.dumps(row, indent=2, default=str))
        table.to_csv(OUT / f"trades_{name}.csv", index=False)
        rows.append(row)
        print(f"{name}: trades={row['trades']} gross=${row['total_gross']:,.0f} "
              f"net=${row['total_net']:,.0f} avg_net=${row['avg_trade_net']:.2f} "
              f"max_dd=${row['max_dd']:,.0f} sharpe={row['sharpe']:.3f} "
              f"stop_breach={row['stop_breach_rate']:.3f}")
    (OUT / "metrics.json").write_text(json.dumps(rows, indent=2, default=str))


if __name__ == "__main__":
    main()
