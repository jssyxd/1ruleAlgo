"""Check the Nautilus strategy against hand-computed fills on a synthetic series.

Run:  python3 -m nautilus.verify_semantics
"""

from __future__ import annotations

import logging

import pandas as pd

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models.fee import FixedFeeModel
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.objects import Money

from nautilus.one_bar_breakout import OneBarBreakout, OneBarBreakoutConfig
from nautilus.prepare import prepare
from nautilus.rule import DAY_BOUNDARY_TZ, STOP_DOLLARS, RuleParams, day_boundary_hour_for
from nautilus.series import SERIES

logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
logging.getLogger().setLevel(logging.WARNING)

STEP_NS = 30 * 60 * 1_000_000_000
VENUE = Venue("SIM")
INSTRUMENT_ID = InstrumentId(Symbol("TEST"), VENUE)


def synthetic_frame(rows):
    return pd.DataFrame(
        {
            "ts_event": [(i + 1) * STEP_NS for i in range(len(rows))],
            "open": [row[0] for row in rows],
            "high": [row[1] for row in rows],
            "low": [row[2] for row in rows],
            "close": [row[3] for row in rows],
            "volume": [100] * len(rows),
        }
    )


def main() -> None:
    flat = [(99.50, 100.00, 99.00, 99.50)] * 50
    rows = flat + [
        (99.80, 101.00, 99.50, 100.80),  # bar 50: the long stop at 100.00 triggers on the high tick
        (100.90, 101.20, 100.70, 101.00),  # bar 51
        (101.00, 101.50, 100.90, 101.20),  # bar 52
    ]
    spec = SERIES["ES"].__class__(
        key="TEST",
        proxy="synthetic",
        lake_path="",
        instrument_kind="futures",
        dollars_per_point=5.0,
        trade_quantity=1,
        price_precision=2,
        price_increment="0.01",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=day_boundary_hour_for("futures"),
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=4.50,
        session_filter="all",
        caveat="",
    )
    prepared = prepare(spec, frame=synthetic_frame(rows), instrument_id=INSTRUMENT_ID)
    engine = BacktestEngine()
    engine.add_venue(
        venue=prepared.venue,
        oms_type=OmsType.HEDGING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(1_000_000, USD)],
        fee_model=FixedFeeModel(commission=Money(2.25, USD)),
        reject_stop_orders=False,
        use_message_queue=True,
        bar_execution=True,
        bar_adaptive_high_low_ordering=False,
    )
    engine.add_instrument(prepared.instrument)
    engine.add_data(prepared.bars)
    strategy = OneBarBreakout(
        OneBarBreakoutConfig.from_params(
            RuleParams(day_boundary_hour=day_boundary_hour_for(spec.instrument_kind)),
            instrument_id=str(prepared.instrument_id),
            bar_type=str(prepared.bar_type),
            trade_quantity=1,
            dollars_per_point=5.0,
            price_precision=2,
        )
    )
    engine.add_strategy(strategy)
    engine.run()

    trades = strategy.trades
    print(f"trades={len(trades)} entry_fills={strategy.entry_fills}")
    for trade in trades:
        print(
            f"  {trade.side} entry={trade.entry_px} exit={trade.exit_px} points={trade.points:.2f} "
            f"dollars={trade.dollars:.2f} commission={trade.commission:.2f} breach={trade.stop_breached}"
        )
    assert len(trades) == 2, f"expected two round trips, got {len(trades)}"
    first, second = trades
    assert first.side == "long", first.side
    assert abs(first.entry_px - 100.00) < 1e-9, f"entry must fill at the trigger, got {first.entry_px}"
    assert abs(first.exit_px - 100.80) < 1e-9, f"exit must fill at the entry bar close, got {first.exit_px}"
    assert abs(first.dollars - 4.00) < 1e-9, first.dollars
    assert abs(first.commission - 4.50) < 1e-9, first.commission
    assert not first.stop_breached, "a 200 point stop cannot be breached by this bar"
    assert abs(second.entry_px - 101.20) < 1e-9, second.entry_px
    assert abs(second.exit_px - 101.20) < 1e-9, second.exit_px
    assert strategy.entry_fills == 2, strategy.entry_fills
    print("OK: entry at the stop trigger, exit at the entry bar close, round turn commission, daily cap of two")


if __name__ == "__main__":
    main()
