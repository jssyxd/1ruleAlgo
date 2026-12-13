"""Engine tests. Every fixture is synthetic, so a failure names a rule, not a data quirk."""

from __future__ import annotations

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
    EntrySuppressed,
    ExecutionSpec,
    ExitReason,
    FilterRejected,
    FilterRow,
    PositionExited,
    RunHalted,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    Side,
    StrategyConfig,
    SuppressionReason,
    audit_log,
    fold,
    holding_bars,
    project_trades,
)

CT = ZoneInfo("America/Chicago")
BAR = timedelta(minutes=30)


def spec_with(
    execution: ExecutionSpec | None = None,
    filters: tuple[FilterRow, ...] | None = None,
    **config: object,
) -> RunSpec:
    return RunSpec(
        config=StrategyConfig(**config),
        contract=ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25),
        execution=execution or ExecutionSpec(),
        calendar=SessionCalendar(),
        filters=(
            filters
            if filters is not None
            else (FilterRow("daily_entry_cap", {"max_entries": 2}),)
        ),
    )


def session_start(trade_date: date) -> datetime:
    return datetime.combine(trade_date - timedelta(days=1), time(17, 0), tzinfo=CT)


def make_bar(
    start: datetime,
    *,
    open_: float = 100.0,
    high: float | None = None,
    low: float | None = None,
    close: float | None = None,
    trade_date: date | None = None,
    segment: int = 0,
) -> Bar:
    close = open_ if close is None else close
    high = max(open_, close) if high is None else high
    low = min(open_, close) if low is None else low
    return Bar(
        start=start,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1.0,
        trade_date=trade_date or (start + timedelta(hours=7)).date(),
        segment=segment,
        minutes=30,
    )


def flat_bars(
    start: datetime,
    count: int,
    *,
    trade_date: date,
    segment: int = 0,
    high: float = 101.0,
    low: float = 99.0,
) -> list[Bar]:
    return [
        make_bar(start + index * BAR, high=high, low=low, trade_date=trade_date, segment=segment)
        for index in range(count)
    ]


def fills(events) -> list[EntryFilled]:
    return [event for event in events if isinstance(event, EntryFilled)]


def suppressions(events, reason: SuppressionReason) -> list[EntrySuppressed]:
    return [event for event in events if isinstance(event, EntrySuppressed) and event.reason is reason]


def test_level_excludes_the_bar_being_traded():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=150.0, high=151.0, low=149.0, close=150.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    entries = fills(events)
    assert len(entries) == 1
    assert entries[0].levels.highest_high == 101.0
    assert entries[0].levels.last_bar_start < entries[0].bar_start


def test_bar_that_opens_beyond_the_level_fills_at_its_open():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=150.0, high=151.0, low=149.0, close=150.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=150.0, high=151.0, low=149.0, close=150.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    assert fills(events)[0].price == 150.0


def test_ambiguous_bar_is_skipped_by_default():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=105.0, low=95.0, close=100.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=100.0, high=101.0, low=99.0, close=100.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    assert not fills(events)
    assert len(suppressions(events, SuppressionReason.BOTH_LEVELS_TOUCHED)) == 1


def test_adverse_first_policy_takes_the_worse_side():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=105.0, low=90.0, close=100.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=100.0, high=101.0, low=99.0, close=100.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5, both_sides="adverse_first"))

    entries = fills(events)
    assert len(entries) == 1
    assert entries[0].side is Side.LONG


def test_stop_inside_the_fill_bar_is_taken():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    bars.append(make_bar(start + 5 * BAR, open_=150.0, high=201.0, low=140.0, close=145.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.PROTECTIVE_STOP
    assert exits[0].raw_price == 150.0


def rising_bars(trade_date: date, count: int) -> list[Bar]:
    start = session_start(trade_date)
    bars = flat_bars(start, 2, trade_date=trade_date)
    for index in range(2, 2 + count):
        price = 100.0 + (index - 1) * 5.0
        bars.append(
            make_bar(
                start + index * BAR,
                open_=price,
                high=price + 6.0,
                low=price - 1.0,
                close=price + 1.0,
                trade_date=trade_date,
            )
        )
    return bars


def test_daily_cap_blocks_the_third_entry():
    trade_date = date(2024, 1, 3)
    bars = rising_bars(trade_date, 12)

    _, events = fold(bars, spec_with(lookback=2))

    entries = fills(events)
    assert len(entries) == 2
    assert [entry.entries_used for entry in entries] == [1, 2]
    refused = [
        event
        for event in events
        if isinstance(event, FilterRejected) and event.name == "daily_entry_cap"
    ]
    assert refused
    assert all(event.entries_used == 2 for event in refused)


def test_no_entry_in_the_final_bar_of_a_session():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 45, trade_date=trade_date)
    bars.append(make_bar(start + 45 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    assert not fills(events)
    assert len(suppressions(events, SuppressionReason.FINAL_BAR_OF_SESSION)) == 1


def test_a_missing_successor_bar_halts_instead_of_inventing_an_exit():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=trade_date))
    bars.append(make_bar(start + 7 * BAR, open_=150.0, high=151.0, low=149.0, close=150.0, trade_date=trade_date))
    spec = spec_with(lookback=5)

    state, events = fold(bars, spec)
    result = BacktestResult(spec=spec, bars=tuple(bars), events=events, final_state=state)
    summary = result.summary(SampleWindow(trade_date, trade_date, "halted"))

    assert [event for event in events if isinstance(event, RunHalted)]
    assert summary.halted is True
    assert summary.halted_at == bars[-1].start
    assert summary.bars == len(bars)
    assert any("halted" in problem for problem in audit_log(events, spec))
    assert any("never exited" in problem for problem in audit_log(events, spec))


def test_a_segment_change_restarts_the_warm_up():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=trade_date, segment=1))
    bars.append(make_bar(start + 6 * BAR, open_=150.0, high=151.0, low=149.0, close=150.0, trade_date=trade_date, segment=1))

    _, events = fold(bars, spec_with(lookback=5))

    assert not fills(events)
    assert suppressions(events, SuppressionReason.WARMUP)


def test_truncation_does_not_change_the_past():
    trade_date = date(2024, 1, 3)
    bars = rising_bars(trade_date, 40)
    spec = spec_with(lookback=5)
    _, full = fold(bars, spec)

    for cut in (10, 20, 30, 38):
        _, part = fold(bars[:cut], spec)
        expected = [event for event in full if event.bar_start < bars[cut].start]
        assert list(part) == expected


def test_rewriting_the_future_changes_nothing_before_it():
    trade_date = date(2024, 1, 3)
    bars = rising_bars(trade_date, 40)
    spec = spec_with(lookback=5)
    _, full = fold(bars, spec)

    for cut in (10, 20, 30):
        poisoned = list(bars[:cut])
        for bar in bars[cut:]:
            poisoned.append(
                Bar(
                    start=bar.start,
                    open=bar.open * 7,
                    high=bar.high * 7,
                    low=bar.low * 7,
                    close=bar.close * 7,
                    volume=bar.volume,
                    trade_date=bar.trade_date,
                    segment=bar.segment,
                    minutes=bar.minutes,
                )
            )
        _, events = fold(poisoned, spec)
        expected = [event for event in full if event.bar_start < bars[cut].start]
        assert [event for event in events if event.bar_start < bars[cut].start] == expected


def test_every_trade_holds_at_most_one_bar():
    trade_date = date(2024, 1, 3)
    spec = spec_with(lookback=5)
    _, events = fold(rising_bars(trade_date, 40), spec)

    trades = project_trades(events, spec)
    assert trades
    assert all(holding_bars(trade, spec.bar_seconds) <= 1 for trade in trades)


def test_the_log_audits_clean_on_a_synthetic_run():
    trade_date = date(2024, 1, 3)
    spec = spec_with(lookback=5)
    _, events = fold(rising_bars(trade_date, 40), spec)

    assert audit_log(events, spec) == ()


def test_the_one_minute_path_decides_whether_a_dip_was_a_stop():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    path = np.array([[150.0, 151.0, 120.0, 150.0], [150.0, 201.0, 190.0, 200.0]])
    bars.append(
        Bar(
            start=start + 5 * BAR,
            open=150.0,
            high=201.0,
            low=120.0,
            close=200.0,
            volume=1.0,
            trade_date=trade_date,
            segment=0,
            minutes=2,
            path=path,
        )
    )
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.NEXT_BAR_OPEN


def test_the_same_bar_without_a_path_stops_out():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    bars.append(make_bar(start + 5 * BAR, open_=150.0, high=201.0, low=120.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    _, events = fold(bars, spec_with(lookback=5))

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.PROTECTIVE_STOP


def test_the_log_audits_clean_with_a_path():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    path = np.array([[150.0, 151.0, 120.0, 150.0], [150.0, 201.0, 190.0, 200.0]])
    bars.append(
        Bar(
            start=start + 5 * BAR,
            open=150.0,
            high=201.0,
            low=120.0,
            close=200.0,
            volume=1.0,
            trade_date=trade_date,
            segment=0,
            minutes=2,
            path=path,
        )
    )
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    spec = spec_with(lookback=5)

    _, events = fold(bars, spec)

    assert audit_log(events, spec) == ()


def test_a_stop_in_the_fill_sub_bar_fills_at_the_stop_not_at_the_earlier_open():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    path = np.array([[120.0, 201.0, 119.0, 200.0]])
    bars.append(
        Bar(
            start=start + 5 * BAR,
            open=120.0,
            high=201.0,
            low=119.0,
            close=200.0,
            volume=1.0,
            trade_date=trade_date,
            segment=0,
            minutes=1,
            path=path,
        )
    )

    _, events = fold(bars, spec_with(lookback=5))

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.PROTECTIVE_STOP
    assert exits[0].raw_price == 150.0


def test_a_stop_in_a_later_sub_bar_fills_at_that_sub_bar_open_when_it_gaps_past_the_stop():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date, high=200.0, low=100.0)
    path = np.array([[150.0, 201.0, 190.0, 200.0], [100.0, 105.0, 99.0, 100.0]])
    bars.append(
        Bar(
            start=start + 5 * BAR,
            open=150.0,
            high=201.0,
            low=99.0,
            close=100.0,
            volume=1.0,
            trade_date=trade_date,
            segment=0,
            minutes=2,
            path=path,
        )
    )

    _, events = fold(bars, spec_with(lookback=5))

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.PROTECTIVE_STOP
    assert exits[0].raw_price == 100.0


def test_an_entry_in_the_last_bar_of_a_short_session_exits_at_that_bar_close():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    last = start + 5 * BAR
    bars.append(make_bar(last, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=trade_date))
    bars.append(make_bar(session_start(date(2024, 1, 4)), open_=150.0, high=151.0, low=149.0, close=150.0))
    spec = spec_with(lookback=5)

    _, events = fold(bars, spec)

    exits = [event for event in events if isinstance(event, PositionExited)]
    assert len(exits) == 1
    assert exits[0].reason is ExitReason.SESSION_CLOSE
    assert exits[0].raw_price == 150.0
    assert audit_log(events, spec) == ()


def test_truncation_does_not_change_the_past_across_a_session_boundary():
    first = date(2024, 1, 3)
    second = date(2024, 1, 4)
    bars = flat_bars(session_start(first), 5, trade_date=first)
    bars.append(make_bar(session_start(first) + 5 * BAR, open_=100.0, high=200.0, low=100.0, close=150.0, trade_date=first))
    second_start = session_start(second)
    for index in range(20):
        price = 150.0 + index * 5.0
        bars.append(
            make_bar(
                second_start + index * BAR,
                open_=price,
                high=price + 6.0,
                low=price - 1.0,
                close=price + 1.0,
                trade_date=second,
            )
        )
    spec = spec_with(lookback=5)
    _, full = fold(bars, spec)

    for cut in (6, 7, 10, 20, 25):
        _, part = fold(bars[:cut], spec)
        expected = [event for event in full if event.bar_start < bars[cut].start]
        assert list(part) == expected


def test_an_expired_entry_leaves_no_position_and_no_exit_order():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = flat_bars(start, 5, trade_date=trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=100.0, high=105.0, low=100.5, close=104.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=104.0, high=105.0, low=103.0, close=104.0, trade_date=trade_date))
    spec = spec_with(ExecutionSpec(entry=EntryPolicy.LIMIT_AFTER_TOUCH), lookback=5)

    state, events = fold(bars, spec)

    assert [event for event in events if isinstance(event, EntryExpired)]
    assert not [event for event in events if isinstance(event, EntryFilled)]
    assert not [event for event in events if isinstance(event, PositionExited)]
    assert state.position is None
    assert audit_log(events, spec) == ()


def test_the_spec_refuses_to_exceed_the_hard_limits():
    with pytest.raises(ValueError):
        StrategyConfig(risk_dollars=1000.01)
    with pytest.raises(ValueError):
        StrategyConfig(max_entries_per_trade_date=3)
    with pytest.raises(ValueError):
        ExecutionSpec(taker_slippage_ticks=-1)
