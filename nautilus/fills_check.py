"""Check the fill contract against the defect it exists to prevent.

The contract is only worth something if a fill that arrives without a declared role, or that lands
away from its declared reference price, fails the run. The defect this guards is a second print of
a partially filled entry order: the engine's simulated book for a bar holds a quarter of the bar's
volume, so an order larger than that prints once at its trigger and again one tick further for the
rest. A strategy that decides a fill's role from a collection its first fill empties no longer
recognises the second print, and records a round trip whose exit leg is the entry order.

The scenario below is engine-driven, so it fails on the real mechanism rather than on a story
about one. It is run against the strategy under test, and then against a reconstruction of the
historical shape, which must be caught.

Run:  python3 -m nautilus.fills_check [--results results/nautilus] [--strategy module.Class]
"""

from __future__ import annotations

import argparse
import importlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from nautilus.fills import (
    TOLERANCE_TICKS,
    FillContract,
    FillContractError,
    MissingFillPriceError,
    OffReferenceFillError,
    OrderRole,
    UndeclaredFillError,
    guard_repeat_prints,
    guard_results_dir,
    guard_trade_frame,
    require_within_ticks,
)
from nautilus.one_bar_breakout import OneBarBreakout, OneBarBreakoutConfig
from nautilus.rule import LOOKBACK, MAX_ENTRIES_PER_DAY
from nautilus.series import SERIES

STEP_NS = 30 * 60 * 1_000_000_000
DEFAULT_STRATEGY = "nautilus.one_bar_breakout.OneBarBreakout"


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
    unfilled = frame.assign(entry_fill_price=[100.00, float("nan")])
    try:
        guard_trade_frame(unfilled, 0.01)
    except MissingFillPriceError:
        pass
    else:
        raise AssertionError("a leg with no fill price must raise, not count as a leg within tolerance")

    assert guard_repeat_prints({"entry_prints_after_record": 0, "exit_prints_after_record": 0}) == 0
    try:
        guard_repeat_prints({"entry_prints_after_record": 1, "exit_prints_after_record": 0})
    except FillContractError:
        pass
    else:
        raise AssertionError("a print that arrived after its leg was recorded must fail the guard")


class RoleLostOnFirstFill(OneBarBreakout):
    """The measured defect, reconstructed: the role comes from a set its first fill empties.

    The historical strategy collected its entry client order ids when it submitted them and
    discarded the id when the order filled, so the second print of a partially filled entry order
    was no longer recognised as an entry and was recorded as the exit leg of the trade.
    """

    def __init__(self, config: OneBarBreakoutConfig) -> None:
        super().__init__(config)
        self._entry_order_ids: set[str] = set()
        declare = self._fills.declare

        def remember(client_order_id: str, role: OrderRole, reference_price: float, bar_ts: int) -> None:
            if role is OrderRole.ENTRY:
                self._entry_order_ids.add(client_order_id)
            declare(client_order_id, role, reference_price, bar_ts)

        self._fills.declare = remember

    def on_order_filled(self, event) -> None:
        client_order_id = str(event.client_order_id)
        if client_order_id in self._entry_order_ids:
            self._entry_order_ids.discard(client_order_id)
            super().on_order_filled(event)
            return
        # the id is gone from the entry set, so this print is read as the exit leg
        record = self._open.pop(str(event.position_id), None)
        if record is None:
            return
        record.exit_ts = event.ts_event
        record.exit_px = float(event.last_px)
        record.exit_client_order_id = client_order_id
        record.exit_order_type = str(event.order_type)
        record.exit_liquidity = str(event.liquidity_side)
        record.exit_quantity = int(event.last_qty)
        record.exit_commission = float(event.commission) if event.commission is not None else 0.0
        record.points = (
            record.exit_px - record.entry_px if record.side == "long" else record.entry_px - record.exit_px
        )
        record.dollars = record.points * self.config.dollars_per_point * self.config.trade_quantity
        record.commission = record.entry_commission + record.exit_commission
        self.trades.append(record)


def _load_strategy(path: str) -> type[OneBarBreakout]:
    module_name, _, class_name = path.rpartition(".")
    return getattr(importlib.import_module(module_name), class_name)


def _run_partial_print(strategy_class: type[OneBarBreakout]):
    """Run one bar sequence whose simulated book cannot cover the entry order, and return the strategy.

    Bar 51 triggers the buy stop at 100.00. The engine sizes the simulated book at a quarter of the
    bar's volume, so an order for 100 shares against a bar of volume 100 prints 25 at the trigger
    and the remaining 75 one tick further, and the exit order prints the same way.
    """
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.backtest.models.fee import FixedFeeModel
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.data import Bar, BarType
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
    from nautilus_trader.model.objects import Money, Price, Quantity

    from nautilus.backtest import engine_logs_silenced
    from nautilus.prepare import instrument_for

    venue = Venue("SIM")
    instrument_id = InstrumentId(Symbol("TEST"), venue)
    bar_type = BarType.from_str("TEST.SIM-30-MINUTE-LAST-EXTERNAL")
    spec = replace(SERIES["EMD"], key="TEST", proxy="synthetic", lake_path="", caveat="synthetic")
    rows = [(99.50, 100.00, 99.00, 99.50)] * 50 + [
        (99.80, 101.00, 99.50, 100.80),  # bar 51: the buy stop at 100.00 triggers on the high tick
        (100.90, 101.20, 100.70, 101.00),  # bar 52: the exit of that entry is drained against its close
    ]
    bars = [
        Bar(
            bar_type=bar_type,
            open=Price.from_str(f"{o:.{spec.price_precision}f}"),
            high=Price.from_str(f"{h:.{spec.price_precision}f}"),
            low=Price.from_str(f"{l:.{spec.price_precision}f}"),
            close=Price.from_str(f"{c:.{spec.price_precision}f}"),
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
        strategy = strategy_class(
            OneBarBreakoutConfig(
                instrument_id=str(instrument_id),
                bar_type=str(bar_type),
                lookback=LOOKBACK,
                max_entries_per_day=MAX_ENTRIES_PER_DAY,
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
        engine.dispose()
    return strategy


def _assert_partial_print_recorded(strategy) -> None:
    """Fail unless the second print of the entry order stayed part of the entry leg."""
    misclassified = [
        trade for trade in strategy.trades if trade.exit_client_order_id == trade.entry_client_order_id
    ]
    assert not misclassified, (
        f"{len(misclassified)} trade(s) record the entry order as their own exit leg: the second print "
        "of a partially filled entry lost the role declared for it at submission"
    )
    assert strategy.entry_fills == 1, f"expected one entry fill, got {strategy.entry_fills}"
    assert strategy.entry_repeat_prints == 1, (
        f"expected the entry order to print twice, got {strategy.entry_repeat_prints} repeat prints"
    )
    assert len(strategy.trades) == 1, f"expected one round trip, got {len(strategy.trades)}"
    trade = strategy.trades[0]
    tick = float(SERIES["EMD"].price_increment)
    assert trade.entry_quantity == 100, f"the entry leg must hold both prints, got {trade.entry_quantity}"
    assert 0.0 < trade.entry_px - trade.entry_reference_px <= tick, (
        f"the entry price {trade.entry_px} must average both prints, not stop at the trigger "
        f"{trade.entry_reference_px}"
    )
    frame = pd.DataFrame(
        {
            "entry_trigger_price": [trade.entry_reference_px],
            "entry_fill_price": [trade.entry_px],
            "exit_reference_price": [trade.exit_reference_px],
            "exit_fill_price": [trade.exit_px],
        }
    )
    assert guard_trade_frame(frame, tick) == 2, "a frame with an undeclared reference must not pass"


def _check_partial_entry_print(strategy_class: type[OneBarBreakout]) -> None:
    _assert_partial_print_recorded(_run_partial_print(strategy_class))


def _check_defect_is_detected() -> None:
    """The reconstruction of the historical shape has to fail the same assertions."""
    try:
        _assert_partial_print_recorded(_run_partial_print(RoleLostOnFirstFill))
    except AssertionError as exc:
        print(f"OK: the reconstruction that loses the role on the first fill is caught — {exc}")
        return
    raise AssertionError("the check cannot see a strategy that loses the role on the first fill")


def _check_cancelled_entry_fill() -> None:
    """A cancelled entry stop that fills anyway keeps the role declared for it at submission.

    The late fill here carries a partial quantity and a price one tick from the trigger, which is
    what the engine produces when a bar's simulated book cannot cover the order.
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

    from nautilus.backtest import engine_logs_silenced
    from nautilus.prepare import instrument_for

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
                lookback=LOOKBACK,
                max_entries_per_day=MAX_ENTRIES_PER_DAY,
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

    tick = float(spec.price_increment)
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
        last_qty=Quantity.from_int(max(int(order.quantity) // 2, 1)),
        last_px=Price.from_str(f"{float(order.trigger_price) + tick:.2f}"),
        currency=USD,
        commission=Money(0.0, USD),
        liquidity_side=LiquiditySide.TAKER,
        event_id=UUID4(),
        ts_event=51 * STEP_NS,
        ts_init=51 * STEP_NS,
    )

    entries_before = strategy.entry_fills
    strategy.on_order_filled(late_fill)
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
        pass
    else:
        raise AssertionError("a fill the strategy never declared must raise, not return silently")

    assert guard_repeat_prints(strategy.diagnostics) == 0, "a clean run must drop no print"
    strategy.diagnostics["entry_prints_after_record"] += 1
    try:
        guard_repeat_prints(strategy.diagnostics)
    except FillContractError:
        return
    raise AssertionError("a print that arrived after its leg was recorded must fail the guard")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", nargs="*", default=["results/nautilus"])
    parser.add_argument("--strategy", default=DEFAULT_STRATEGY, help="dotted path to the strategy under test")
    args = parser.parse_args()
    strategy_class = _load_strategy(args.strategy)

    _check_contract()
    print("OK: an undeclared fill, a redeclared id, an off-reference fill and a missing fill price all raise")
    _check_partial_entry_print(strategy_class)
    print(f"OK: {args.strategy} keeps the declared role on the second print of a partially filled entry")
    _check_defect_is_detected()
    _check_cancelled_entry_fill()
    print("OK: a fill for a cancelled entry stop keeps the role and reference declared at submission")
    _check_unrecognised_okx_fill()
    print("OK: an unrecognised fill in the OKX strategy raises, and a dropped print fails the guard")
    for directory in args.results:
        legs = guard_results_dir(Path(directory))
        print(f"OK: {directory} — {legs} legs within {TOLERANCE_TICKS} tick of their declared reference")


if __name__ == "__main__":
    main()
