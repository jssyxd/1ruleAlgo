"""Check the fill contract against the defect it exists to prevent.

The contract is only worth something if a fill that arrives without a declared role, or that lands
away from its declared reference price, fails the run. This replays the measured defect — an entry
stop the strategy had already cancelled filling anyway — and guards the committed per-trade CSVs.

Run:  python3 -m nautilus.fills_check [--results results/nautilus]
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from nautilus.fills import (
    TOLERANCE_TICKS,
    FillContract,
    FillContractError,
    OffReferenceFillError,
    OrderRole,
    UndeclaredFillError,
    guard_results_dir,
    guard_trade_frame,
    require_within_ticks,
)
from nautilus.series import SERIES

STEP_NS = 30 * 60 * 1_000_000_000


def _check_contract() -> None:
    contract = FillContract()
    contract.declare("O-1", OrderRole.ENTRY, 100.00, 1)
    declared = contract.declared("O-1")
    assert declared.role is OrderRole.ENTRY, declared.role
    assert declared.reference_price == 100.00, declared.reference_price

    try:
        contract.declared("O-2")
    except UndeclaredFillError:
        pass
    else:
        raise AssertionError("a fill for an order that was never declared must raise")

    try:
        contract.declare("O-1", OrderRole.EXIT, 101.00, 2)
    except FillContractError:
        pass
    else:
        raise AssertionError("declaring one client order id twice must raise")

    require_within_ticks(100.00, 100.00, 0.01, "entry O-1")
    require_within_ticks(100.01, 100.00, 0.01, "entry O-1")
    try:
        require_within_ticks(100.02, 100.00, 0.01, "entry O-1")
    except OffReferenceFillError:
        pass
    else:
        raise AssertionError("a fill two ticks from its declared reference must raise")

    frame = pd.DataFrame(
        {
            "entry_trigger_price": [100.00, 101.00],
            "entry_fill_price": [100.00, 101.01],
            "exit_reference_price": [100.80, 101.20],
            "exit_fill_price": [100.80, 101.19],
        }
    )
    assert guard_trade_frame(frame, 0.01) == 4, "a clean frame must pass"
    off_reference = frame.assign(exit_fill_price=[100.80, 101.25])
    try:
        guard_trade_frame(off_reference, 0.01)
    except OffReferenceFillError:
        pass
    else:
        raise AssertionError("a frame with an off-reference leg must raise")
    undeclared = frame.assign(exit_reference_price=[100.80, float("nan")])
    try:
        guard_trade_frame(undeclared, 0.01)
    except UndeclaredFillError:
        pass
    else:
        raise AssertionError("a frame with an undeclared reference must raise")


def _check_cancelled_entry_fill() -> None:
    """Replay the measured defect: an entry stop the strategy cancelled fills anyway.

    The engine can fill a resting stop after the strategy has cancelled it, so the fill's role has
    to survive the cancel. The historical shape decided the role from a set that cancel emptied,
    which turned the entry into an exit with a reference price nobody had declared.
    """
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.backtest.models.fee import FixedFeeModel
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.data import Bar, BarType
    from nautilus_trader.model.enums import AccountType, LiquiditySide, OmsType, OrderStatus
    from nautilus_trader.model.events import OrderFilled
    from nautilus_trader.model.identifiers import (
        AccountId,
        InstrumentId,
        PositionId,
        Symbol,
        TradeId,
        Venue,
        VenueOrderId,
    )
    from nautilus_trader.model.objects import Money, Price, Quantity

    from nautilus.backtest import engine_logs_silenced, instrument_for
    from nautilus.one_bar_breakout import OneBarBreakout, OneBarBreakoutConfig

    venue = Venue("SIM")
    instrument_id = InstrumentId(Symbol("TEST"), venue)
    bar_type = BarType.from_str("TEST.SIM-30-MINUTE-LAST-EXTERNAL")
    spec = replace(SERIES["ES"], key="TEST", proxy="synthetic", lake_path="", caveat="synthetic")
    # Bar 1 carries the window's highest high, so bar 50 submits a buy stop at 105.00 and bar 51,
    # which drops bar 1 from the window, replaces it with a stop at 100.00. Nothing in bar 51's
    # range touches either stop, so the replaced order is cancelled and never filled by the engine.
    rows = [(99.50, 105.00, 99.00, 99.50)] + [(99.50, 100.00, 99.00, 99.50)] * 49 + [(99.50, 100.00, 99.50, 99.50)]
    bars = [
        Bar(
            bar_type=bar_type,
            open=Price.from_str(f"{o:.2f}"),
            high=Price.from_str(f"{h:.2f}"),
            low=Price.from_str(f"{l:.2f}"),
            close=Price.from_str(f"{c:.2f}"),
            volume=Quantity.from_int(100),
            ts_event=(i + 1) * STEP_NS,
            ts_init=(i + 1) * STEP_NS,
        )
        for i, (o, h, l, c) in enumerate(rows)
    ]

    with engine_logs_silenced():
        engine = BacktestEngine()
        engine.add_venue(
            venue=venue,
            oms_type=OmsType.HEDGING,
            account_type=AccountType.MARGIN,
            starting_balances=[Money(10_000_000, USD)],
            fee_model=FixedFeeModel(commission=Money(spec.round_turn_cost / 2, USD)),
            fill_model=None,
            reject_stop_orders=False,
            use_message_queue=True,
            bar_execution=True,
            bar_adaptive_high_low_ordering=False,
        )
        engine.add_instrument(instrument_for(spec, instrument_id, venue))
        engine.add_data(bars)
        strategy = OneBarBreakout(
            OneBarBreakoutConfig(
                instrument_id=str(instrument_id),
                bar_type=str(bar_type),
                lookback=50,
                max_entries_per_day=2,
                trade_quantity=spec.trade_quantity,
                dollars_per_point=spec.dollars_per_point,
                price_precision=spec.price_precision,
                stop_dollars=spec.stop_dollars,
                day_boundary_tz=spec.day_boundary_tz,
                day_boundary_hour=spec.day_boundary_hour,
                exit_mode="entry_bar_close",
            )
        )
        engine.add_strategy(strategy)
        engine.run()

    replaced = [order for order in strategy.cache.orders() if order.status == OrderStatus.CANCELED]
    assert replaced, "the scenario must cancel a resting entry stop, or it proves nothing"
    order = max(replaced, key=lambda candidate: float(candidate.trigger_price))
    assert float(order.trigger_price) == 105.00, f"expected the replaced stop at 105.00, got {order.trigger_price}"

    late_fill = OrderFilled(
        trader_id=strategy.trader_id,
        strategy_id=strategy.id,
        instrument_id=instrument_id,
        client_order_id=order.client_order_id,
        venue_order_id=VenueOrderId("V-LATE"),
        account_id=AccountId("SIM-001"),
        trade_id=TradeId("T-LATE"),
        position_id=PositionId("P-LATE"),
        order_side=order.side,
        order_type=order.order_type,
        last_qty=order.quantity,
        last_px=order.trigger_price,
        currency=USD,
        commission=Money(0.0, USD),
        liquidity_side=LiquiditySide.TAKER,
        event_id=UUID4(),
        ts_event=51 * STEP_NS,
        ts_init=51 * STEP_NS,
    )

    entries_before = strategy.entry_fills
    try:
        strategy.on_order_filled(late_fill)
    except FillContractError as exc:
        print(f"refused the late fill: {exc}")
    else:
        assert strategy.entry_fills == entries_before + 1, (
            f"the fill for {order.client_order_id} was declared as an entry but was not counted as one: "
            "its role came from something other than the declaration made at submission"
        )
    assert not [
        trade for trade in strategy.trades if trade.exit_client_order_id == str(order.client_order_id)
    ], "a declared entry order was recorded as the exit leg of a trade"
    with engine_logs_silenced():
        engine.dispose()


def _check_unrecognised_okx_fill() -> None:
    """The OKX strategy used to return silently from a fill it did not recognise."""
    from nautilus.okx_breakout import OkxBreakout, OkxBreakoutConfig

    strategy = OkxBreakout(
        OkxBreakoutConfig(
            instrument_id="QQQUSDT.OKX",
            bar_type="QQQUSDT.OKX-30-MINUTE-LAST-EXTERNAL",
        )
    )
    fill = SimpleNamespace(
        client_order_id="O-UNKNOWN",
        last_px=100.00,
        last_qty=1.0,
        commission=None,
        liquidity_side=None,
    )
    try:
        strategy.on_order_filled(fill)
    except UndeclaredFillError:
        return
    raise AssertionError("a fill the strategy never declared must raise, not return silently")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", nargs="*", default=["results/nautilus"])
    args = parser.parse_args()

    _check_contract()
    print("OK: an undeclared fill, a redeclared id and an off-reference fill all raise")
    _check_cancelled_entry_fill()
    print("OK: a fill for a cancelled entry stop keeps the role and reference declared at submission")
    _check_unrecognised_okx_fill()
    print("OK: an unrecognised fill in the OKX strategy raises instead of returning silently")
    for directory in args.results:
        legs = guard_results_dir(Path(directory))
        print(f"OK: {directory} — {legs} legs within {TOLERANCE_TICKS} tick of their declared reference")


if __name__ == "__main__":
    main()
