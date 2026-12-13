"""Run the One Rule, One Bar strategy on OKX QQQ-USDT-SWAP with a realistic OKX simulation.

Run:  python3 -m nautilus.okx_backtest --out results/okx

Price path comes from the datalake's 30m QQQUSDT proxy; contract specs, fees, margin tiers,
order-book depth and funding come from OKX public data (`nautilus.okx_fetch`). See
`nautilus/okx_path.py` for the intrabar assumption and `nautilus/okx_fill.py` for the fill
model. Every variant writes its own trade-by-trade CSV.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import MakerTakerFeeModel, StandardMarginModel
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType, BookType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Currency, Money, Price, Quantity

from nautilus.fills import guard_repeat_prints
from nautilus.okx_breakout import OkxBreakout, OkxBreakoutConfig
from nautilus.okx_fill import OkxDepthFillModel
from nautilus.okx_path import PathSpec, build_bars, build_paths, build_quotes, load_bars
from nautilus.okx_specs import BAR_NS, VENUE_NAME, load_specs
from nautilus.rule import LOOKBACK, MAX_ENTRIES_PER_DAY

STARTING_BALANCE = 20.0

logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
logging.getLogger().setLevel(logging.WARNING)


@dataclass(frozen=True)
class Variant:
    name: str
    entry_mode: str = "stop_market"
    path_order: str = "near_first"
    spread_ticks: int = 1
    use_stop_loss: bool = True
    stop_pct: float = 0.005
    sizing: str = "leveraged"
    queue_trades: float = 5.0
    stop_limit_ticks: int = 2
    limit_offset_ticks: int = 1
    tick_step: int = 1
    trigger_slip_ticks: int = 1
    trigger_delay_quotes: int = 1
    note: str = ""


VARIANTS: dict[str, Variant] = {
    "taker_stop": Variant("taker_stop", note="baseline: stop-market entry, next-open market exit"),
    "taker_stop_far_first": Variant(
        "taker_stop_far_first", path_order="far_first", note="intrabar path runs to the far extreme first"
    ),
    "taker_stop_no_sl": Variant("taker_stop_no_sl", use_stop_loss=False, note="no intrabar stop"),
    "taker_stop_spread2": Variant("taker_stop_spread2", spread_ticks=2, note="2-tick spread"),
    "taker_stop_fixed60": Variant(
        "taker_stop_fixed60", sizing="fixed_notional", note="fixed 60 USDT notional, no compounding"
    ),
    "stop_limit_2t": Variant(
        "stop_limit_2t", entry_mode="stop_limit", note="stop-limit entry capped 2 ticks beyond the level"
    ),
    "maker_after_trigger": Variant(
        "maker_after_trigger",
        entry_mode="limit_after_trigger",
        limit_offset_ticks=0,
        trigger_delay_quotes=1,
        note="rest a limit at the level on the touching quote; the queue model decides the fill",
    ),
    "maker_queue_tight": Variant(
        "maker_queue_tight",
        entry_mode="limit_after_trigger",
        limit_offset_ticks=0,
        queue_trades=0.5,
        note="same as maker_after_trigger with a queue of half a print, so the accumulator decides fills",
    ),
    "maker_after_trigger_2q": Variant(
        "maker_after_trigger_2q",
        entry_mode="limit_after_trigger",
        limit_offset_ticks=0,
        trigger_delay_quotes=2,
        note="same, but the level must be touched on two consecutive quotes before sending",
    ),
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


def make_instrument(specs, instrument_id: InstrumentId, currency: Currency) -> CryptoPerpetual:
    return CryptoPerpetual(
        instrument_id=instrument_id,
        raw_symbol=instrument_id.symbol,
        base_currency=Currency.from_str("QQQ"),
        quote_currency=currency,
        settlement_currency=currency,
        is_inverse=False,
        price_precision=specs.price_precision,
        size_precision=specs.size_precision,
        price_increment=Price.from_str(specs.tick_str),
        size_increment=Quantity.from_str(specs.lot_str),
        multiplier=Quantity.from_str(f"{specs.contract_value:.{specs.size_precision}f}"),
        lot_size=Quantity.from_str(specs.lot_str),
        min_quantity=Quantity.from_str(f"{specs.min_quantity:.{specs.size_precision}f}"),
        max_quantity=Quantity.from_str(f"{specs.max_quantity:.{specs.size_precision}f}"),
        margin_init=Decimal(str(1.0 / 3.0)),
        margin_maint=Decimal(str(specs.maintenance_margin_rate)),
        maker_fee=Decimal(str(specs.maker_fee)),
        taker_fee=Decimal(str(specs.taker_fee)),
        ts_event=0,
        ts_init=0,
    )


def levels_for(frame: pd.DataFrame, lookback: int) -> dict[int, tuple[float, float]]:
    highs = frame["high"].to_numpy()
    lows = frame["low"].to_numpy()
    stamps = frame["ts_event"].to_numpy()
    levels: dict[int, tuple[float, float]] = {}
    for index in range(lookback, len(frame)):
        levels[int(stamps[index])] = (
            float(highs[index - lookback : index].max()),
            float(lows[index - lookback : index].min()),
        )
    return levels


def iso(ts_ns: int) -> str:
    if not ts_ns:
        return ""
    return datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_variant(
    variant: Variant,
    frame: pd.DataFrame,
    specs,
    out: Path,
    currency: Currency,
    max_quotes_per_bar: int = 1000,
) -> dict:
    venue = Venue(VENUE_NAME)
    instrument_id = InstrumentId(Symbol(specs.symbol), venue)
    path_spec = PathSpec(
        path_order=variant.path_order,
        spread_ticks=variant.spread_ticks,
        tick_step=variant.tick_step,
        max_quotes_per_bar=max_quotes_per_bar,
    )
    paths = build_paths(frame, path_spec, specs.tick, specs.price_precision)
    quotes = build_quotes(paths, instrument_id, specs, path_spec)
    bar_type = BarType.from_str(f"{instrument_id}-30-MINUTE-LAST-EXTERNAL")
    bars = build_bars(frame, bar_type, specs)
    levels = levels_for(frame, LOOKBACK)

    fill_model = OkxDepthFillModel(
        specs,
        trigger_slip_ticks=variant.trigger_slip_ticks,
        queue_trades=variant.queue_trades,
    )

    engine = BacktestEngine()
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(STARTING_BALANCE, currency)],
        base_currency=currency,
        default_leverage=Decimal(3),
        margin_model=StandardMarginModel(),
        fill_model=fill_model,
        fee_model=MakerTakerFeeModel(),
        book_type=BookType.L1_MBP,
        reject_stop_orders=False,
        support_gtd_orders=True,
        use_message_queue=True,
        bar_execution=False,
    )
    engine.add_instrument(make_instrument(specs, instrument_id, currency))
    engine.add_data(quotes + bars)

    strategy = OkxBreakout(
        OkxBreakoutConfig(
            instrument_id=str(instrument_id),
            bar_type=str(bar_type),
            lookback=LOOKBACK,
            max_entries_per_day=MAX_ENTRIES_PER_DAY,
            leverage=3.0,
            sizing=variant.sizing,
            fixed_notional=60.0,
            stop_pct=variant.stop_pct,
            entry_mode=variant.entry_mode,
            trigger_delay_quotes=variant.trigger_delay_quotes,
            queue_trades=variant.queue_trades,
            stop_limit_ticks=variant.stop_limit_ticks,
            limit_offset_ticks=variant.limit_offset_ticks,
            use_stop_loss=variant.use_stop_loss,
            bar_ns=BAR_NS,
            price_precision=specs.price_precision,
            size_precision=specs.size_precision,
            tick=specs.tick,
            lot=specs.lot,
            min_quantity=specs.min_quantity,
            min_notional=specs.min_notional,
            quote_currency=currency.code,
            maintenance_margin_rate=specs.maintenance_margin_rate,
        )
    )
    strategy.attach(fill_model)
    engine.add_strategy(strategy)
    with engine_logs_silenced():
        engine.run()
    # a print that arrived after its leg was recorded is a fill no trade in the table accounts for
    guard_repeat_prints(strategy.diagnostics)

    orders = engine.trader.generate_order_fills_report()
    account = engine.trader.generate_account_report(venue)
    positions = engine.trader.generate_positions_report()
    engine.dispose()

    table = trade_table(variant, strategy, specs, frame, levels)
    table.to_csv(out / f"trades_{variant.name}.csv", index=False)
    row = metrics(variant, strategy, table, specs, frame, orders, fill_model, len(quotes))
    row["max_quotes_per_bar"] = max_quotes_per_bar
    row["max_step"] = max((bar.step for bar in paths), default=0.0)
    row["window_start"] = iso(int(frame["ts_event"].iloc[0]))
    row["window_end"] = iso(int(frame["ts_event"].iloc[-1]))
    verify(variant, strategy, table, orders, specs, row)
    return row


TRADE_COLUMNS = [
    "variant", "trade_id", "side", "session", "entry_bar_ts", "entry_bar_ts_ns", "entry_ts",
    "entry_ts_ns", "entry_level", "entry_px", "entry_liquidity", "entry_slip_ticks",
    "entry_slip_bps", "entry_commission", "qty", "notional", "stop_level", "exit_bar_ts",
    "exit_bar_ts_ns", "exit_ts", "exit_ts_ns", "exit_reason", "exit_px", "exit_bar_open",
    "exit_liquidity", "exit_slip_ticks", "exit_commission", "gross_pnl", "fees", "funding",
    "funding_events", "funding_missing", "net_pnl", "equity_after", "bars_held",
]


def trade_table(variant: Variant, strategy: OkxBreakout, specs, frame: pd.DataFrame, levels) -> pd.DataFrame:
    opens = {int(ts): float(value) for ts, value in zip(frame["ts_event"], frame["open"])}
    rows = []
    equity = STARTING_BALANCE
    for record in strategy.trades:
        sign = 1.0 if record.side == "long" else -1.0
        notional = record.entry_px * record.entry_qty
        gross = (record.exit_px - record.entry_px) * record.entry_qty * sign
        fees = record.entry_commission + record.exit_commission
        funding_events, funding_missing, funding = 0, 0, 0.0
        cursor = record.entry_ts - record.entry_ts % (8 * 3600 * 1_000_000_000) + 8 * 3600 * 1_000_000_000
        while cursor <= record.exit_ts:  # a position open at the stamp pays it
            rate = specs.funding_rate(cursor)
            if rate is None:
                funding_missing += 1
            else:
                funding_events += 1
                funding += notional * rate * sign
            cursor += 8 * 3600 * 1_000_000_000
        net = gross - fees - funding
        equity += net
        entry_slip = (record.entry_px - record.entry_level) * sign
        exit_open = opens.get(record.exit_bar_ts, float("nan"))
        exit_slip = float("nan")
        if record.exit_reason == "next_open" and exit_open == exit_open:
            exit_slip = (exit_open - record.exit_px) * sign
        rows.append(
            {
                "variant": variant.name,
                "trade_id": record.trade_id,
                "side": record.side,
                "session": record.session,
                "entry_bar_ts": iso(record.entry_bar_ts),
                "entry_bar_ts_ns": record.entry_bar_ts,
                "entry_ts": iso(record.entry_ts),
                "entry_ts_ns": record.entry_ts,
                "entry_level": record.entry_level,
                "entry_px": record.entry_px,
                "entry_liquidity": record.entry_liquidity,
                "entry_slip_ticks": round(entry_slip / specs.tick, 2),
                "entry_slip_bps": round(entry_slip / record.entry_level * 1e4, 3),
                "entry_commission": record.entry_commission,
                "qty": record.entry_qty,
                "notional": round(notional, 4),
                "stop_level": record.stop_level,
                "exit_bar_ts": iso(record.exit_bar_ts),
                "exit_bar_ts_ns": record.exit_bar_ts,
                "exit_ts": iso(record.exit_ts),
                "exit_ts_ns": record.exit_ts,
                "exit_reason": record.exit_reason,
                "exit_px": record.exit_px,
                "exit_bar_open": exit_open,
                "exit_liquidity": record.exit_liquidity,
                "exit_slip_ticks": round(exit_slip / specs.tick, 2) if exit_slip == exit_slip else None,
                "exit_commission": record.exit_commission,
                "gross_pnl": round(gross, 6),
                "fees": round(fees, 6),
                "funding": round(funding, 6),
                "funding_events": funding_events,
                "funding_missing": funding_missing,
                "net_pnl": round(net, 6),
                "equity_after": round(equity, 6),
                "bars_held": round((record.exit_ts - record.entry_ts) / BAR_NS, 2),
            }
        )
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)


def metrics(variant, strategy, table: pd.DataFrame, specs, frame, orders, fill_model, quote_count: int) -> dict:
    diagnostics = dict(strategy.diagnostics)
    base = {
        "variant": variant.name,
        "note": variant.note,
        "entry_mode": variant.entry_mode,
        "path_order": variant.path_order,
        "spread_ticks": variant.spread_ticks,
        "sizing": variant.sizing,
        "use_stop_loss": variant.use_stop_loss,
        "bars": len(frame),
        "quotes": quote_count,
        "entries_submitted": diagnostics["entries_submitted"],
        "entry_fills": diagnostics["entry_fills"],
        "entry_fill_rate": diagnostics["entry_fills"] / max(diagnostics["entries_submitted"], 1),
        "skipped_by_cap": diagnostics["skipped_by_cap"],
        "skipped_margin": diagnostics["skipped_margin"],
        "below_min_size": diagnostics["below_min_size"],
        "below_min_notional": diagnostics["below_min_notional"],
        "stops_triggered": diagnostics["stops_triggered"],
        "liquidations": diagnostics["liquidations"],
        "queue_blocked": fill_model.blocked_by_queue,
        "fill_attempts": fill_model.fill_attempts,
        "open_at_end": 1 if strategy._open is not None else 0,
    }
    if table.empty:
        return {**base, "trades": 0}

    equity = table["equity_after"]
    peak = equity.cummax()
    drawdown = equity - peak
    daily = table.groupby("session")["net_pnl"].sum()
    wins = float(table.loc[table["net_pnl"] > 0, "net_pnl"].sum())
    losses = float(-table.loc[table["net_pnl"] < 0, "net_pnl"].sum())
    std = float(daily.std(ddof=1)) if len(daily) > 1 else 0.0
    mean = float(daily.mean()) if len(daily) else 0.0
    notional = table["notional"].sum()
    return {
        **base,
        "trades": len(table),
        "active_days": int(table["session"].nunique()),
        "trades_per_active_day": len(table) / max(table["session"].nunique(), 1),
        "maker_entries": int((table["entry_liquidity"] == "MAKER").sum()),
        "taker_entries": int((table["entry_liquidity"] == "TAKER").sum()),
        "maker_exits": int((table["exit_liquidity"] == "MAKER").sum()),
        "win_rate": float((table["net_pnl"] > 0).mean()),
        "avg_entry_slip_ticks": float(table["entry_slip_ticks"].mean()),
        "avg_entry_slip_bps": float(table["entry_slip_bps"].mean()),
        "avg_exit_slip_ticks": float(table["exit_slip_ticks"].mean()),
        "avg_gross_bps": float(table["gross_pnl"].sum() / notional * 1e4),
        "avg_fee_bps": float(table["fees"].sum() / notional * 1e4),
        "avg_funding_bps": float(table["funding"].sum() / notional * 1e4),
        "avg_net_bps": float(table["net_pnl"].sum() / notional * 1e4),
        "avg_net_per_trade": float(table["net_pnl"].mean()),
        "total_gross": float(table["gross_pnl"].sum()),
        "total_fees": float(table["fees"].sum()),
        "total_funding": float(table["funding"].sum()),
        "total_net": float(table["net_pnl"].sum()),
        "final_equity": float(equity.iloc[-1]),
        "max_drawdown": float(drawdown.min()),
        "profit_factor": wins / losses if losses > 0 else float("nan"),
        "sharpe_daily": mean / std * math.sqrt(365) if std > 0 else float("nan"),
        "stop_rate": float((table["exit_reason"] == "stop_loss").mean()),
        "long_share": float((table["side"] == "long").mean()),
        "funding_events": int(table["funding_events"].sum()),
        "funding_missing": int(table["funding_missing"].sum()),
        "avg_bars_held": float(table["bars_held"].mean()),
    }


def verify(variant, strategy, table: pd.DataFrame, orders: pd.DataFrame, specs, row: dict) -> None:
    """Assert the execution invariants the report claims."""
    if not table.empty:
        assert (table["exit_ts_ns"] >= table["entry_ts_ns"]).all(), "exit before entry"
        assert (table["qty"] > 0).all(), "non-positive size"
        for _, trade in table.iterrows():
            rate = specs.maker_fee if trade["entry_liquidity"] == "MAKER" else specs.taker_fee
            expected = trade["qty"] * trade["entry_px"] * rate
            assert abs(expected - trade["entry_commission"]) < 1e-6, f"entry fee mismatch {trade['trade_id']}"
            exit_rate = specs.maker_fee if trade["exit_liquidity"] == "MAKER" else specs.taker_fee
            expected_exit = trade["qty"] * trade["exit_px"] * exit_rate
            assert abs(expected_exit - trade["exit_commission"]) < 1e-6, f"exit fee mismatch {trade['trade_id']}"

    if orders is not None and not orders.empty:
        filled = orders[orders["status"] == "FILLED"]
        exits = filled[filled["is_reduce_only"] == True]  # noqa: E712
        entries = filled[filled["is_reduce_only"] == False]  # noqa: E712
        assert len(exits) == len(table), (
            f"{variant.name}: {len(exits)} closing fills for {len(table)} closed trades"
        )
        assert len(entries) == row["entry_fills"], (
            f"{variant.name}: {len(entries)} opening fills vs {row['entry_fills']} counted"
        )
        if not exits.empty and not entries.empty:
            assert exits["ts_last"].min() >= entries["ts_last"].min(), "a closing fill preceded every opening fill"
        assert (orders["status"] == "REJECTED").sum() == 0, f"{variant.name}: rejected orders"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", nargs="+", default=list(VARIANTS))
    parser.add_argument("--out", default="results/okx")
    parser.add_argument("--bars", type=int, default=0, help="limit the bar count (smoke tests)")
    parser.add_argument("--symbol", default="", help="calibration key, for example crypto/perp/BTCUSDT")
    parser.add_argument("--max-quotes", type=int, default=1000, help="synthetic prints per bar")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.symbol:
        from nautilus.calibration import load_all, load_frame, specs_for

        row = load_all()[args.symbol]
        specs = specs_for(row)
        frame = load_frame(row)
        currency = Currency.from_str(row.quote_currency)
    else:
        specs = load_specs()
        frame = load_bars()
        currency = USDT
    if args.bars:
        frame = frame.tail(args.bars).reset_index(drop=True)

    rows = []
    for name in args.variants:
        variant = VARIANTS[name]
        row = run_variant(variant, frame, specs, out, currency, args.max_quotes)
        rows.append(row)
        print(
            f"{name}: trades={row.get('trades')} fills={row['entry_fills']}/{row['entries_submitted']} "
            f"net={row.get('total_net')} equity={row.get('final_equity')} "
            f"avg_net_bps={row.get('avg_net_bps')} queue_blocked={row['queue_blocked']} "
            f"min_size={row['below_min_size']} min_notional={row['below_min_notional']}"
        )
    pd.DataFrame(rows).to_csv(out / "metrics.csv", index=False)
    (out / "metrics.json").write_text(json.dumps(rows, indent=2, default=str))


if __name__ == "__main__":
    main()
