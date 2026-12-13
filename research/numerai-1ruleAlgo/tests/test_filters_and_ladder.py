"""The filter rows, the entry ladder and the venue delays, each pinned by what a reader of the log sees."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from onerule import (
    Bar,
    ContractSpec,
    EntryCapped,
    EntryExpired,
    EntryFilled,
    EntryPolicy,
    EnterOrder,
    ExecutionSpec,
    FeeModel,
    FilterRejected,
    FilterRow,
    Levels,
    Liquidity,
    MinutePath,
    PositionExited,
    RunSpec,
    SessionCalendar,
    Side,
    StrategyConfig,
    audit_log,
    execute_bar,
    fold,
)
from onerule.execute import EntryExpired as ExpiredOrder

CT = ZoneInfo("America/Chicago")
BAR = timedelta(minutes=30)
NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
PCT = FeeModel(maker_rate=0.0002, taker_rate=0.0005)
CAP = FilterRow("daily_entry_cap", {"max_entries": 2})
TRADE_DATE = date(2024, 1, 3)


def session_start(trade_date: date = TRADE_DATE) -> datetime:
    return datetime.combine(trade_date - timedelta(days=1), time(17, 0), tzinfo=CT)


def levels(highest_high: float = 100.0, lowest_low: float = 90.0) -> Levels:
    start = session_start()
    return Levels(
        highest_high=highest_high,
        lowest_low=lowest_low,
        first_bar_start=start,
        last_bar_start=start,
        segment=0,
    )


def path(*rows: tuple[float, float, float, float]) -> MinutePath:
    return MinutePath(np.array(rows, dtype=float))


def plain_bar(
    start: datetime,
    *,
    open_: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    trade_date: date = TRADE_DATE,
) -> Bar:
    return Bar(
        start=start,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1.0,
        trade_date=trade_date,
        segment=0,
        minutes=30,
    )


def path_bar(start: datetime, *rows: tuple[float, float, float, float], trade_date: date = TRADE_DATE) -> Bar:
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


def spec_with(
    filters: tuple[FilterRow, ...],
    execution: ExecutionSpec | None = None,
    **config: object,
) -> RunSpec:
    return RunSpec(
        config=StrategyConfig(**config),
        contract=NQ,
        execution=execution or ExecutionSpec(),
        calendar=SessionCalendar(),
        filters=filters,
    )


def enter(policy: EntryPolicy, **overrides: object) -> EnterOrder:
    return EnterOrder(
        policy=policy,
        levels=overrides.pop("levels", levels()),
        both_sides="skip",
        stop_points=50.0,
        **overrides,
    )


def enter_outcome(order: EnterOrder, minutes: MinutePath, execution: ExecutionSpec):
    return execute_bar((order,), minutes, NQ, execution)[0]


def fills(events) -> list[EntryFilled]:
    return [event for event in events if isinstance(event, EntryFilled)]


def rising_bars(count: int, *, start: datetime | None = None) -> list[Bar]:
    """A warm-up of flat bars, then bars that keep breaking the level above."""
    start = start or session_start()
    bars = [plain_bar(start + index * BAR) for index in range(3)]
    price = 100.0
    for index in range(3, count):
        bars.append(
            plain_bar(
                start + index * BAR,
                open_=price,
                high=price + 3.0,
                low=price - 0.5,
                close=price + 2.0,
            )
        )
        price += 2.0
    return bars


def falling_bars(count: int, *, start: datetime | None = None) -> list[Bar]:
    start = start or session_start()
    bars = [plain_bar(start + index * BAR) for index in range(3)]
    price = 100.0
    for index in range(3, count):
        bars.append(
            plain_bar(
                start + index * BAR,
                open_=price,
                high=price + 0.5,
                low=price - 3.0,
                close=price - 2.0,
            )
        )
        price -= 2.0
    return bars


# ---------------------------------------------------------------- the filter rows


def test_one_entry_per_side_bars_a_second_entry_on_the_same_side():
    bars = rising_bars(12)

    _, unfiltered = fold(bars, spec_with((CAP,), lookback=2))
    assert [event.side for event in fills(unfiltered)].count(Side.LONG) >= 2

    one_each = FilterRow("one_entry_per_side", {"max_per_side": 1})
    spec = spec_with((CAP, one_each), lookback=2)
    _, events = fold(bars, spec)

    sides = [event.side for event in fills(events)]
    assert sides.count(Side.LONG) == 1
    assert sides.count(Side.SHORT) <= 1
    # one side is still open, so the barred touch is a capped event rather than a rejection
    assert any(
        isinstance(event, EntryCapped) and event.side is Side.LONG for event in events
    ) or any(
        isinstance(event, FilterRejected) and event.name == "one_entry_per_side"
        for event in events
    )
    assert audit_log(events, spec) == ()


def test_a_touch_on_a_barred_side_emits_a_capped_event_and_no_fill():
    bars = falling_bars(12)
    one_each = FilterRow("one_entry_per_side", {"max_per_side": 1})
    spec = spec_with((CAP, one_each), lookback=2)

    _, events = fold(bars, spec)

    capped = [event for event in events if isinstance(event, EntryCapped)]
    assert capped
    assert all(event.side is Side.SHORT for event in capped)
    assert [event.side for event in fills(events)].count(Side.SHORT) == 1
    assert audit_log(events, spec) == ()


def test_the_offset_row_moves_the_resting_entry_limit_one_tick_better():
    start = session_start()
    bars = [plain_bar(start + index * BAR) for index in range(2)]
    # minute 0 touches the long level only, minute 1 trades back down through it
    bars.append(
        path_bar(
            start + 2 * BAR,
            (99.5, 101.0, 99.5, 100.0),
            (101.0, 101.25, 100.0, 100.5),
        )
    )
    bars.append(plain_bar(start + 3 * BAR))
    resting = ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH)

    _, plain = fold(bars, spec_with((CAP,), resting, lookback=2))
    assert fills(plain)[0].raw_price == 101.0

    better = FilterRow("entry_limit_offset_ticks", {"ticks": 1})
    spec = spec_with((CAP, better), resting, lookback=2)
    _, events = fold(bars, spec)

    entry = fills(events)[0]
    assert entry.raw_price == 100.75
    assert entry.liquidity is Liquidity.MAKER
    assert audit_log(events, spec) == ()


def test_the_regular_session_row_refuses_a_bar_that_straddles_the_close():
    session = FilterRow(
        "regular_session_only",
        {"open": "09:30", "close": "16:00", "tz": "America/New_York"},
    )
    # 08:30 CT is 09:30 ET, so a bar there ends at 10:00 ET and sits inside the session
    inside_start = datetime.combine(TRADE_DATE, time(8, 30), tzinfo=CT)
    bars = [plain_bar(inside_start + index * BAR) for index in range(2)]
    bars.append(
        plain_bar(inside_start + 2 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0)
    )
    bars.append(plain_bar(inside_start + 3 * BAR))

    spec = spec_with((CAP, session), lookback=2)
    _, events = fold(bars, spec)
    assert len(fills(events)) == 1
    assert audit_log(events, spec) == ()

    # the entry bar starts at 14:45 CT, which is 15:45 ET, so it ends at 16:15 ET and straddles
    # the close while staying clear of the session's own final-bar rule
    late_start = datetime.combine(TRADE_DATE, time(13, 45), tzinfo=CT)
    late = [plain_bar(late_start + index * BAR) for index in range(2)]
    late.append(
        plain_bar(late_start + 2 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0)
    )
    late.append(plain_bar(late_start + 3 * BAR))

    spec = spec_with((CAP, session), lookback=2)
    _, events = fold(late, spec)
    assert fills(events) == []
    assert any(
        isinstance(event, FilterRejected) and event.name == "regular_session_only"
        for event in events
    )
    assert audit_log(events, spec) == ()


def test_the_range_row_refuses_a_short_history_and_admits_only_above_the_median():
    row = FilterRow("range_above_median", {"history": 200})
    start = session_start()

    short = [plain_bar(start + index * BAR) for index in range(6)]
    short.append(plain_bar(start + 6 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0))
    spec = spec_with((CAP, row), lookback=2)
    _, events = fold(short, spec)
    assert fills(events) == []
    assert any(
        isinstance(event, FilterRejected) and event.name == "range_above_median"
        for event in events
    )
    assert audit_log(events, spec) == ()

    # 246 narrow bars, then two wide ones, so the range the row reads is above the median of
    # the 200 before it, and the entry bar touches the long level only
    long_history = [
        plain_bar(start + index * BAR, high=100.5, low=99.5) for index in range(246)
    ]
    for index in (246, 247):
        long_history.append(
            plain_bar(start + index * BAR, open_=100.0, high=105.0, low=95.0, close=100.0)
        )
    long_history.append(
        plain_bar(start + 248 * BAR, open_=100.0, high=106.0, low=99.75, close=105.0)
    )
    long_history.append(plain_bar(start + 249 * BAR))
    spec = spec_with((CAP, row), lookback=2)
    _, events = fold(long_history, spec)
    assert len(fills(events)) == 1
    assert audit_log(events, spec) == ()


def test_the_auditor_rejects_a_rejection_whose_counts_disagree_with_the_prefix():
    bars = rising_bars(12)
    spec = spec_with((CAP,), lookback=2)
    _, events = fold(bars, spec)

    tampered = [
        replace(event, entries_used=event.entries_used + 1)
        if isinstance(event, FilterRejected)
        else event
        for event in events
    ]

    assert audit_log(events, spec) == ()
    assert any("entries" in problem for problem in audit_log(tampered, spec))


# ---------------------------------------------------------------- the entry ladder


def test_the_entry_ladder_rests_after_the_touch_and_fills_at_its_limit_as_maker():
    minutes = path(
        (99.0, 100.0, 98.5, 99.5),  # minute 0 touches the long level
        (100.5, 100.75, 99.5, 100.0),  # minute 1 trades back down to it
        (100.0, 100.5, 99.5, 100.0),
    )
    execution = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT)

    outcome = enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, execution)

    assert outcome.rung == 0
    assert outcome.touch_minute == 0
    assert outcome.fill.minute == 1
    assert outcome.fill.raw_price == 100.0
    assert outcome.fill.liquidity is Liquidity.MAKER
    assert [attempt.rung for attempt in outcome.rungs] == [0]
    assert outcome.rungs[0].limit_price == 100.0


def test_the_entry_ladder_steps_one_tick_worse_and_takes_its_market_rung():
    minutes = path(
        (99.0, 100.0, 98.5, 99.5),  # minute 0 touches the long level
        (101.0, 101.5, 101.0, 101.5),  # rung 0 at 100.0 is out of reach
        (102.0, 102.5, 102.0, 102.5),  # rung 1 at 101.75 is out of reach
        (103.0, 103.5, 103.0, 103.5),  # rung 2 at 102.75 is out of reach
        (104.0, 104.5, 104.0, 104.5),  # the market rung
    )
    execution = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT)

    outcome = enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, execution)

    assert outcome.rung == 3
    assert outcome.fill.minute == 4
    assert outcome.fill.raw_price == 104.0
    assert outcome.fill.liquidity is Liquidity.TAKER
    assert [attempt.minute for attempt in outcome.rungs] == [1, 2, 3, 4]
    assert [attempt.limit_price for attempt in outcome.rungs] == [100.0, 101.75, 102.75, None]
    assert outcome.rungs[-1].order == "market"


def test_an_entry_ladder_that_runs_out_of_minutes_expires_and_never_exits():
    minutes = path(
        (99.0, 100.0, 98.5, 99.5),  # minute 0 touches the long level
        (101.0, 101.5, 101.0, 101.5),  # the only rung minute, and it is out of reach
    )
    execution = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT)

    outcome = enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, execution)

    assert isinstance(outcome, ExpiredOrder)
    assert outcome.limit_price == 100.0
    assert [attempt.rung for attempt in outcome.rungs] == [0]
    assert not any(attempt.filled for attempt in outcome.rungs)

    # the same shape through the fold: an expired entry leaves no position to exit
    start = session_start()
    bars = [plain_bar(start + index * BAR) for index in range(2)]
    bars.append(
        path_bar(
            start + 2 * BAR,
            (99.5, 101.0, 99.5, 100.0),
            (101.5, 102.0, 101.5, 102.0),
        )
    )
    bars.append(plain_bar(start + 3 * BAR))
    spec = spec_with((CAP,), lookback=2)
    spec = replace(spec, execution=execution)
    _, events = fold(bars, spec)

    assert [event for event in events if isinstance(event, EntryExpired)]
    assert [event for event in events if isinstance(event, PositionExited)] == []
    assert audit_log(events, spec) == ()


def test_a_cancel_delay_keeps_the_outgoing_rung_fillable_at_the_next_open():
    minutes = path(
        (99.0, 100.0, 98.5, 99.5),  # minute 0 touches the long level
        (101.0, 101.5, 101.0, 101.5),  # rung 0 at 100.0 is out of reach
        (99.5, 100.0, 99.25, 99.75),  # minute 2 opens below both rungs
    )

    immediate = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT)
    assert enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, immediate).rung == 1

    delayed = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT, cancel_delay_ms=300)
    outcome = enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, delayed)

    assert outcome.rung == 0
    assert outcome.fill.minute == 2
    assert outcome.fill.raw_price == 99.5
    assert outcome.fill.liquidity is Liquidity.TAKER


def test_a_taker_place_delay_moves_the_market_rung_off_its_open():
    minutes = path(
        (99.0, 100.0, 98.5, 99.5),
        (101.0, 101.5, 101.0, 101.5),
        (102.0, 102.5, 102.0, 102.5),
        (103.0, 103.5, 103.0, 103.5),
        (104.0, 104.5, 103.5, 104.0),
    )

    immediate = ExecutionSpec(entry=EntryPolicy.ENTRY_LADDER, fees=PCT)
    assert enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, immediate).fill.raw_price == 104.0

    delayed = ExecutionSpec(
        entry=EntryPolicy.ENTRY_LADDER, fees=PCT, taker_place_delay_ms=300
    )
    outcome = enter_outcome(enter(EntryPolicy.ENTRY_LADDER), minutes, delayed)

    assert outcome.rung == 3
    assert outcome.fill.raw_price == 104.5


def test_the_spec_refuses_a_run_without_the_cap_row():
    with pytest.raises(ValueError, match="daily_entry_cap"):
        spec_with(())
