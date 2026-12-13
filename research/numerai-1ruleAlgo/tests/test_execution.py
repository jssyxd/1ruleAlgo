"""Execution tests. Each one pins a price rule a reader of the log could observe."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from onerule import (
    BacktestResult,
    Bar,
    ContractSpec,
    EntryExpired,
    EntryFilled,
    EntryPolicy,
    EnterOrder,
    ExecutionSpec,
    ExitPolicy,
    ExitReason,
    ExitReference,
    FeeModel,
    FilterRow,
    Levels,
    Liquidity,
    MinutePath,
    Position,
    PositionExited,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    Side,
    StrategyConfig,
    audit_log,
    fee_dollars,
    fold,
)
from onerule.execute import EntryExpired as ExpiredOrder, ExitOrder, execute_bar

CT = ZoneInfo("America/Chicago")
BAR = timedelta(minutes=30)
NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
PCT = FeeModel(maker_rate=0.0002, taker_rate=0.0005)


def path(*rows: tuple[float, float, float, float]) -> MinutePath:
    return MinutePath(np.array(rows, dtype=float))


def levels(highest_high: float = 100.0, lowest_low: float = 90.0) -> Levels:
    start = datetime(2024, 1, 3, 17, 0, tzinfo=CT)
    return Levels(
        highest_high=highest_high,
        lowest_low=lowest_low,
        first_bar_start=start,
        last_bar_start=start,
        segment=0,
    )


def long_position(entry_price: float = 100.0, stop_price: float = 50.0) -> Position:
    return Position(
        side=Side.LONG,
        entry_price=entry_price,
        stop_price=stop_price,
        entry_bar_start=datetime(2024, 1, 3, 17, 0, tzinfo=CT),
        trade_date=date(2024, 1, 4),
        segment=0,
    )


def enter(policy: EntryPolicy, **overrides: object) -> EnterOrder:
    return EnterOrder(
        policy=policy,
        levels=overrides.pop("levels", levels()),
        both_sides="skip",
        stop_points=50.0,
    )


def exit_order(policy: ExitPolicy, minutes: MinutePath, *, reference: float | None = 100.0,
               terminal: float | None = None, position: Position | None = None) -> ExitOrder:
    return ExitOrder(
        policy=policy,
        position=position or long_position(),
        reference_price=reference,
        terminal_price=terminal if terminal is not None else float(minutes.rows[-1][3]),
    )


def enter_outcome(order: EnterOrder, minutes: MinutePath, execution: ExecutionSpec):
    return execute_bar((order,), minutes, NQ, execution)[0]


def exit_outcome(order: ExitOrder, minutes: MinutePath, execution: ExecutionSpec):
    return execute_bar((order,), minutes, NQ, execution)[0]


def test_a_limit_entry_fills_only_from_the_minute_after_the_touch():
    minutes = path((99.0, 100.5, 98.5, 99.5), (100.5, 101.0, 100.0, 100.5))
    execution = ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH, fees=PCT)

    outcome = enter_outcome(enter(EntryPolicy.LIMIT_AFTER_TOUCH), minutes, execution)

    assert outcome.fill.minute == 1
    assert outcome.fill.raw_price == 100.0
    assert outcome.fill.liquidity is Liquidity.MAKER
    assert outcome.fill.fee_dollars == pytest.approx(100.0 * 20.0 * 0.0002)
    assert outcome.walk.first_minute == 0


def test_a_limit_entry_that_no_later_minute_reaches_expires():
    minutes = path((99.0, 100.5, 98.5, 99.5), (100.5, 101.0, 100.25, 100.75))
    execution = ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH, fees=PCT)

    outcome = enter_outcome(enter(EntryPolicy.LIMIT_AFTER_TOUCH), minutes, execution)

    assert isinstance(outcome, ExpiredOrder)
    assert outcome.limit_price == 100.0
    assert outcome.walk.fill_minute == -1


def test_a_maker_fill_and_a_taker_fill_on_the_same_price_pay_different_fees():
    execution = ExecutionSpec(fees=PCT)

    maker = fee_dollars(20000.0, Liquidity.MAKER, NQ, execution)
    taker = fee_dollars(20000.0, Liquidity.TAKER, NQ, execution)

    assert maker == pytest.approx(80.0)
    assert taker == pytest.approx(200.0)


def test_a_limit_filling_at_its_own_price_is_maker_and_at_a_better_open_is_taker():
    own_price = path((99.0, 100.5, 98.5, 99.5), (100.5, 101.0, 100.0, 100.5))
    better_open = path((99.0, 100.5, 98.5, 99.5), (99.0, 99.5, 98.0, 99.25))
    execution = ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH, fees=PCT)

    at_limit = enter_outcome(enter(EntryPolicy.LIMIT_AFTER_TOUCH), own_price, execution)
    at_open = enter_outcome(enter(EntryPolicy.LIMIT_AFTER_TOUCH), better_open, execution)

    assert at_limit.fill.price == 100.0
    assert at_limit.fill.liquidity is Liquidity.MAKER
    assert at_open.fill.price == 99.0
    assert at_open.fill.liquidity is Liquidity.TAKER
    assert at_open.fill.fee_dollars > at_limit.fill.fee_dollars


def test_rung_zero_fills_at_its_own_limit():
    minutes = path((99.5, 100.0, 99.0, 99.5))
    execution = ExecutionSpec(
        exit=ExitPolicy.LIMIT_LADDER, exit_reference=ExitReference.FILL_BAR_CLOSE, fees=PCT
    )

    outcome = exit_outcome(exit_order(ExitPolicy.LIMIT_LADDER, minutes), minutes, execution)

    assert outcome.reason is ExitReason.LADDER_RUNG
    assert outcome.rung == 0
    assert outcome.fill.raw_price == 100.0
    assert outcome.fill.liquidity is Liquidity.MAKER


def test_rung_one_fills_at_minute_ones_open_when_rung_zero_misses():
    minutes = path((99.0, 99.5, 98.5, 99.0), (99.0, 99.25, 98.75, 99.0))
    execution = ExecutionSpec(
        exit=ExitPolicy.LIMIT_LADDER, exit_reference=ExitReference.FILL_BAR_CLOSE, fees=PCT
    )

    outcome = exit_outcome(exit_order(ExitPolicy.LIMIT_LADDER, minutes), minutes, execution)

    assert outcome.rung == 1
    assert outcome.fill.raw_price == 99.0
    assert outcome.fill.liquidity is Liquidity.TAKER
    assert [attempt.rung for attempt in outcome.rungs] == [0, 1]
    assert [attempt.filled for attempt in outcome.rungs] == [False, True]


def test_rung_two_fires_at_minute_twos_open_when_both_limits_miss():
    minutes = path((99.0, 99.5, 98.5, 99.0), (98.0, 98.25, 97.75, 98.0), (97.5, 98.0, 97.0, 97.75))
    execution = ExecutionSpec(
        exit=ExitPolicy.LIMIT_LADDER, exit_reference=ExitReference.FILL_BAR_CLOSE, fees=PCT
    )

    outcome = exit_outcome(exit_order(ExitPolicy.LIMIT_LADDER, minutes), minutes, execution)

    assert outcome.rung == 2
    assert outcome.fill.raw_price == 97.5
    assert outcome.fill.liquidity is Liquidity.TAKER
    assert [attempt.rung for attempt in outcome.rungs] == [0, 1, 2]


def test_a_stop_and_a_rung_in_the_same_minute_resolve_to_the_stop():
    minutes = path((99.0, 100.5, 97.5, 99.0))
    execution = ExecutionSpec(
        exit=ExitPolicy.LIMIT_LADDER, exit_reference=ExitReference.FILL_BAR_CLOSE, fees=PCT
    )
    order = exit_order(
        ExitPolicy.LIMIT_LADDER, minutes, position=long_position(stop_price=98.0)
    )

    outcome = exit_outcome(order, minutes, execution)

    assert outcome.reason is ExitReason.PROTECTIVE_STOP
    assert outcome.fill.raw_price == 98.0


def test_a_stop_in_the_successor_bar_exits_at_the_stop_not_at_the_close():
    minutes = path((99.0, 99.5, 98.5, 99.0), (98.0, 98.5, 97.0, 97.5))
    execution = ExecutionSpec(exit=ExitPolicy.MARKET_AT_NEXT_CLOSE, fees=PCT)
    order = exit_order(
        ExitPolicy.MARKET_AT_NEXT_CLOSE,
        minutes,
        terminal=97.5,
        position=long_position(stop_price=98.0),
    )

    outcome = exit_outcome(order, minutes, execution)

    assert outcome.reason is ExitReason.PROTECTIVE_STOP
    assert outcome.fill.raw_price == 98.0
    assert outcome.fill.minute == 1


def test_market_at_next_close_exits_at_the_successor_bars_close():
    minutes = path((99.0, 99.5, 98.5, 99.0), (99.0, 105.0, 98.5, 104.0))
    execution = ExecutionSpec(exit=ExitPolicy.MARKET_AT_NEXT_CLOSE, fees=PCT)
    order = exit_order(ExitPolicy.MARKET_AT_NEXT_CLOSE, minutes, terminal=104.0)

    outcome = exit_outcome(order, minutes, execution)

    assert outcome.reason is ExitReason.NEXT_BAR_CLOSE
    assert outcome.fill.raw_price == 104.0
    assert outcome.fill.liquidity is Liquidity.TAKER
    assert len(outcome.walk.rows) == 2


def test_a_path_shorter_than_three_minutes_degrades_to_a_close_exit():
    minutes = path((99.0, 99.5, 98.5, 99.0), (98.0, 98.25, 97.75, 98.0))
    execution = ExecutionSpec(
        exit=ExitPolicy.LIMIT_LADDER, exit_reference=ExitReference.FILL_BAR_CLOSE, fees=PCT
    )

    outcome = exit_outcome(exit_order(ExitPolicy.LIMIT_LADDER, minutes), minutes, execution)

    assert outcome.reason is ExitReason.NEXT_BAR_CLOSE
    assert outcome.fill.raw_price == 98.0
    assert [attempt.rung for attempt in outcome.rungs] == [0, 1]
    assert len(outcome.walk.rows) == 2


def session_start(trade_date: date) -> datetime:
    return datetime.combine(trade_date - timedelta(days=1), time(17, 0), tzinfo=CT)


def bar(start: datetime, *rows: tuple[float, float, float, float], trade_date: date) -> Bar:
    values = np.array(rows, dtype=float)
    return Bar(
        start=start,
        open=float(values[0, 0]),
        high=float(values[:, 1].max()),
        low=float(values[:, 2].min()),
        close=float(values[-1, 3]),
        volume=1.0,
        trade_date=trade_date,
        segment=0,
        minutes=len(rows),
        path=values,
    )


def limit_spec() -> RunSpec:
    return RunSpec(
        config=StrategyConfig(lookback=2),
        contract=NQ,
        execution=ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH, fees=PCT),
        calendar=SessionCalendar(),
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
    )


def limit_bars(trade_date: date) -> list[Bar]:
    start = session_start(trade_date)
    bars = [
        bar(start, (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(start + BAR, (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(
            start + 2 * BAR,
            (100.0, 101.5, 99.5, 101.25),
            (101.5, 102.0, 101.25, 101.75),
            trade_date=trade_date,
        ),
        bar(
            start + 3 * BAR,
            (101.5, 102.5, 101.6, 102.0),
            (102.0, 102.5, 101.5, 102.0),
            trade_date=trade_date,
        ),
        bar(start + 4 * BAR, (102.0, 102.5, 101.5, 102.0), trade_date=trade_date),
    ]
    return bars


def test_an_expired_entry_limit_does_not_move_the_daily_cap():
    trade_date = date(2024, 1, 4)
    spec = limit_spec()

    _, events = fold(limit_bars(trade_date), spec)

    expired = [event for event in events if isinstance(event, EntryExpired)]
    filled = [event for event in events if isinstance(event, EntryFilled)]
    assert len(expired) == 1
    assert len(filled) == 1
    assert filled[0].entries_used == 1


def test_the_summary_counts_a_limit_entry_that_never_filled_as_expired():
    trade_date = date(2024, 1, 4)
    spec = limit_spec()
    bars = tuple(limit_bars(trade_date))

    state, events = fold(bars, spec)
    summary = BacktestResult(spec=spec, bars=bars, events=events, final_state=state).summary(
        SampleWindow(trade_date, trade_date, "one session")
    )

    assert summary.entry_limit_fills == 1
    assert summary.entry_limit_expired == 1
    assert summary.entry_limit_attempts == 2
    assert summary.as_row()["entry_limit_expired"] == 1


def test_the_log_audits_clean_for_a_limit_entry_run():
    trade_date = date(2024, 1, 4)
    spec = limit_spec()

    _, events = fold(limit_bars(trade_date), spec)

    assert audit_log(events, spec) == ()


def ladder_spec() -> RunSpec:
    return RunSpec(
        config=StrategyConfig(lookback=2),
        contract=NQ,
        execution=ExecutionSpec(
            exit=ExitPolicy.LIMIT_LADDER,
            exit_reference=ExitReference.FILL_BAR_CLOSE,
            fees=PCT,
        ),
        calendar=SessionCalendar(),
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
    )


def test_the_log_audits_clean_for_a_ladder_run():
    trade_date = date(2024, 1, 4)
    spec = ladder_spec()
    bars = [
        bar(session_start(trade_date), (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(session_start(trade_date) + BAR, (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(session_start(trade_date) + 2 * BAR, (100.0, 101.5, 99.5, 100.5), trade_date=trade_date),
        bar(
            session_start(trade_date) + 3 * BAR,
            (100.5, 101.0, 100.0, 100.25),
            (100.25, 100.5, 100.0, 100.25),
            trade_date=trade_date,
        ),
        bar(session_start(trade_date) + 4 * BAR, (100.25, 100.5, 100.0, 100.25), trade_date=trade_date),
    ]

    _, events = fold(bars, spec)

    assert [event for event in events if isinstance(event, PositionExited)]
    assert audit_log(events, spec) == ()


def test_the_auditor_rejects_a_ladder_exit_priced_worse_than_its_limit():
    trade_date = date(2024, 1, 4)
    spec = ladder_spec()
    bars = [
        bar(session_start(trade_date), (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(session_start(trade_date) + BAR, (100.0, 101.0, 99.0, 100.0), trade_date=trade_date),
        bar(session_start(trade_date) + 2 * BAR, (100.0, 101.5, 99.5, 100.5), trade_date=trade_date),
        bar(
            session_start(trade_date) + 3 * BAR,
            (100.5, 101.0, 100.0, 100.25),
            (100.25, 100.5, 100.0, 100.25),
            trade_date=trade_date,
        ),
        bar(session_start(trade_date) + 4 * BAR, (100.25, 100.5, 100.0, 100.25), trade_date=trade_date),
    ]
    _, events = fold(bars, spec)
    exit_event = next(event for event in events if isinstance(event, PositionExited))
    assert exit_event.reason is ExitReason.LADDER_RUNG

    tampered = tuple(
        replace(event, raw_price=event.raw_price - 1.0) if event is exit_event else event
        for event in events
    )

    problems = audit_log(tampered, spec)
    assert any("priced" in problem for problem in problems)
