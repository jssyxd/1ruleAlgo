"""Tests for the sized rule.

The rule has three parts, and each one can fail on its own:

  the count    - a risk budget divided by what one contract risks;
  the absence  - no price stop, which has to be a state the engine supports
                 rather than a stop at an unreachable price;
  the boundary - the volatility the count is derived from has to be the
                 volatility of bars that had already closed when the order was
                 placed.

The fixtures are synthetic, so a failure names a rule rather than a quirk of
the data.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from onerule import (
    Bar,
    ContractSpec,
    EntryFilled,
    ExecutionSpec,
    ExitReason,
    FilterRow,
    PositionExited,
    RunSpec,
    SessionCalendar,
    Side,
    StrategyConfig,
    Trade,
    fold,
    project_trades,
)
from onerule.spec import RiskPolicy

CT = ZoneInfo("America/Chicago")
BAR = timedelta(minutes=30)


def spec_with(risk: RiskPolicy, **config: object) -> RunSpec:
    return RunSpec(
        config=StrategyConfig(**config),
        contract=ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25),
        execution=ExecutionSpec(),
        calendar=SessionCalendar(),
        risk=risk,
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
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
    trade_date: date,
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
        trade_date=trade_date,
        segment=segment,
        minutes=30,
    )


def bars_with_ranges(start: datetime, ranges: list[float], trade_date: date) -> list[Bar]:
    """Bars whose true range is the given number of points each."""
    bars = []
    for index, width in enumerate(ranges):
        base = 100.0 + index
        bars.append(
            make_bar(
                start + index * BAR,
                open_=base,
                high=base + width,
                low=base,
                close=base,
                trade_date=trade_date,
            )
        )
    return bars


# --- the count ------------------------------------------------------------


def test_a_budget_divides_into_the_whole_number_of_contracts():
    # 20 points of risk at $20 a point is $400 a contract, so a $1,000 budget
    # buys two contracts and the remainder is not enough for a third.
    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0)
    assert policy.contracts_for(20.0, 20.0) == 2
    assert policy.contracts_for(40.0, 20.0) == 1
    assert policy.contracts_for(10.0, 20.0) == 5


def test_a_quieter_market_buys_more_contracts():
    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0)
    assert policy.contracts_for(20.0, 20.0) > policy.contracts_for(40.0, 20.0)


def test_the_multiple_scales_the_risk_one_contract_carries():
    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=2.0)
    assert policy.contracts_for(20.0, 20.0) == 1
    assert policy.contracts_for(20.0, 20.0) < RiskPolicy(
        stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0
    ).contracts_for(20.0, 20.0)


def test_the_count_never_drops_a_trade():
    """A rule that drops trades is a filter, and the filters did not survive."""
    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, min_contracts=1)
    assert policy.contracts_for(5000.0, 20.0) == 1
    assert policy.contracts_for(None, 20.0) == 1
    assert policy.contracts_for(0.0, 20.0) == 1


def test_the_cap_bounds_the_position():
    policy = RiskPolicy(stop="none", size="budget", budget_dollars=100000.0, max_contracts=4)
    assert policy.contracts_for(1.0, 20.0) == 4


def test_a_fixed_count_ignores_the_market():
    policy = RiskPolicy(stop="none", size="fixed", fixed_contracts=3)
    assert policy.contracts_for(5.0, 20.0) == 3
    assert policy.contracts_for(500.0, 20.0) == 3


def test_a_budget_above_the_hard_limit_is_refused():
    with pytest.raises(ValueError):
        RiskPolicy(stop="none", size="budget", budget_dollars=100001.0)


# --- the absence of a stop ------------------------------------------------


def test_no_stop_is_a_state_and_not_a_stop_at_an_unreachable_price():
    policy = RiskPolicy(stop="none")
    assert policy.has_stop is False
    assert RiskPolicy(stop="fixed_dollars").has_stop is True


def test_a_position_without_a_stop_carries_no_stop_price():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 5, trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    spec = spec_with(RiskPolicy(stop="none"), lookback=5)
    _, events = fold(bars, spec)

    entries = [event for event in events if isinstance(event, EntryFilled)]
    assert len(entries) == 1
    trades = project_trades(events, spec)
    assert trades
    assert all(trade.stop_price is None for trade in trades)
    assert all(trade.exit_reason is ExitReason.NEXT_BAR_OPEN for trade in trades)


# --- the boundary ---------------------------------------------------------


def test_the_count_uses_the_volatility_of_bars_that_had_already_closed():
    """The bar being traded is not in the volatility the count is derived from.

    The entry bar is made very wide. It has not closed when the order is
    placed, so its range cannot be part of the ATR. If it were, the count would
    fall to one contract.
    """
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 5, trade_date)
    # the entry bar: opened beyond the level and is very wide
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=400.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    policy = RiskPolicy(
        stop="none",
        size="budget",
        budget_dollars=1000.0,
        atr_multiple=1.0,
        atr_period=2,
        max_contracts=50,
    )
    _, events = fold(bars, spec_with(policy, lookback=5))

    entries = [event for event in events if isinstance(event, EntryFilled)]
    assert len(entries) == 1
    # the ATR read is the mean of the two calm bars that had closed
    assert entries[0].atr_points is not None
    assert entries[0].atr_points < 10.0
    assert entries[0].contracts > 2


def test_a_wide_bar_that_had_closed_is_part_of_the_volatility():
    """The rule reads recent volatility, so a closed wide bar counts."""
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 4, trade_date)
    bars.append(
        make_bar(start + 4 * BAR, open_=100.0, high=160.0, low=100.0, close=100.0, trade_date=trade_date)
    )
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    policy = RiskPolicy(
        stop="none",
        size="budget",
        budget_dollars=1000.0,
        atr_multiple=1.0,
        atr_period=2,
        max_contracts=50,
    )
    _, events = fold(bars, spec_with(policy, lookback=5))

    entries = [event for event in events if isinstance(event, EntryFilled)]
    assert len(entries) == 1
    assert entries[0].atr_points is not None
    assert entries[0].atr_points > 10.0
    assert entries[0].contracts == 1


def test_the_count_is_one_until_there_is_enough_history_to_read_a_volatility():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 5, trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))

    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0, atr_period=14)
    _, events = fold(bars, spec_with(policy, lookback=5))
    # the entry happened while the window was still short, so there was no
    # volatility to read and the trade fell back to one contract

    entries = [event for event in events if isinstance(event, EntryFilled)]
    assert len(entries) == 1
    assert entries[0].atr_points is None
    assert entries[0].contracts == 1


# --- the effect on the books ----------------------------------------------


def test_the_dollars_scale_with_the_contracts():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 5, trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=100.0, high=101.0, low=99.0, close=100.0, trade_date=trade_date))

    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0, atr_period=2)
    spec = spec_with(policy, lookback=5)
    _, events = fold(bars, spec)
    trades = project_trades(events, spec)
    assert trades
    for trade in trades:
        assert trade.dollars == pytest.approx(trade.points * 20.0 * trade.contracts)


def test_a_trade_records_the_contracts_it_held():
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 5, trade_date)
    bars.append(make_bar(start + 5 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 6 * BAR, open_=100.0, high=101.0, low=99.0, close=100.0, trade_date=trade_date))

    policy = RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0, atr_period=2)
    spec = spec_with(policy, lookback=5)
    _, events = fold(bars, spec)
    trades = project_trades(events, spec)
    assert trades
    assert all(trade.contracts >= 1 for trade in trades)


def test_the_same_entries_are_taken_whatever_the_size():
    """The size varies. The set of trades does not."""
    trade_date = date(2024, 1, 3)
    start = session_start(trade_date)
    bars = bars_with_ranges(start, [2.0] * 6, trade_date)
    bars.append(make_bar(start + 6 * BAR, open_=200.0, high=201.0, low=199.0, close=200.0, trade_date=trade_date))
    bars.append(make_bar(start + 7 * BAR, open_=100.0, high=101.0, low=99.0, close=100.0, trade_date=trade_date))

    flat = RiskPolicy(stop="none", size="fixed", fixed_contracts=1)
    sized = RiskPolicy(stop="none", size="budget", budget_dollars=100000.0, atr_multiple=1.0, atr_period=2)
    _, flat_events = fold(bars, spec_with(flat, lookback=5))
    _, sized_events = fold(bars, spec_with(sized, lookback=5))

    flat_entries = [(e.trade_date, e.bar_start) for e in flat_events if isinstance(e, EntryFilled)]
    sized_entries = [(e.trade_date, e.bar_start) for e in sized_events if isinstance(e, EntryFilled)]
    assert flat_entries == sized_entries
    assert len(sized_entries) >= 1
