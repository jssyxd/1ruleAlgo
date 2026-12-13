"""The fold. One bar in, one state and a tuple of events out.

`step` receives exactly one bar and no series, so look-ahead is impossible by
signature. It decides the strategy: the 50-bar window, eligibility, the daily
cap, one position at a time. Every price comes from `execute.execute_bar`, which
is called once per bar with intents fixed before a price is seen.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Iterable, Iterator, Mapping

from .domain import (
    Bar,
    EntryCapped,
    EntryExpired,
    EntryFilled,
    EntrySuppressed,
    Event,
    ExitReason,
    FilterRejected,
    HaltReason,
    Levels,
    OhlBar,
    Position,
    PositionExited,
    RunHalted,
    SegmentChanged,
    Side,
    SuppressionReason,
)
from .execute import (
    EntryCapped as CappedEntryOrder,
    EntryExpired as ExpiredEntryOrder,
    EntryFill,
    EnterOrder,
    ExitFill,
    ExitOrder,
    ExitPolicy,
    ExitReference,
    MinutePath,
    OrderIntent,
    execute_bar,
)
from .filters import FilterView, evaluate
from .spec import RunSpec


@dataclass(frozen=True, slots=True)
class LevelWindow:
    """The last `lookback` completed bars of exactly one continuous-series segment.

    `ranges` keeps the range of each completed window, oldest first, so the
    volatility row reads ranges of completed bars only. `ranges[-1]` is the
    range of the bars in the window right now. `closes` is kept beside them so
    the average true range can be measured on the same completed bars.
    """

    lookback: int
    range_keep: int = 0
    segment: int = -1
    highs: tuple[float, ...] = ()
    lows: tuple[float, ...] = ()
    starts: tuple[datetime, ...] = ()
    ranges: tuple[float, ...] = ()
    closes: tuple[float, ...] = ()

    def push(self, bar: Bar) -> "LevelWindow":
        highs = (self.highs + (bar.high,))[-self.lookback :]
        lows = (self.lows + (bar.low,))[-self.lookback :]
        ranges = self.ranges
        if self.range_keep and len(highs) == self.lookback:
            ranges = (ranges + (max(highs) - min(lows),))[-self.range_keep :]
        return LevelWindow(
            lookback=self.lookback,
            range_keep=self.range_keep,
            segment=bar.segment,
            highs=highs,
            lows=lows,
            starts=(self.starts + (bar.start,))[-self.lookback :],
            ranges=ranges,
            closes=(self.closes + (bar.close,))[-self.lookback :],
        )

    def levels(self) -> Levels | None:
        if len(self.highs) < self.lookback:
            return None
        return Levels(
            highest_high=max(self.highs),
            lowest_low=min(self.lows),
            first_bar_start=self.starts[0],
            last_bar_start=self.starts[-1],
            segment=self.segment,
        )

    def atr(self, period: int) -> float | None:
        """The mean true range of the last `period` completed bars, or None in warm-up.

        A true range is the bar's own range or the move from the previous
        close, whichever is larger, so a gap is not counted as smaller risk.
        Every bar read here closed before the bar being traded.
        """
        count = len(self.closes)
        if count < period + 1:
            return None
        total = 0.0
        for index in range(count - period, count):
            high, low = self.highs[index], self.lows[index]
            previous_close = self.closes[index - 1]
            total += max(high - low, abs(high - previous_close), abs(low - previous_close))
        return total / period

    def current_range(self) -> float | None:
        """The range of the completed bars before the bar being traded, or None in warm-up."""
        if len(self.highs) < self.lookback:
            return None
        return max(self.highs) - min(self.lows)

    def previous_ranges(self, count: int) -> tuple[float, ...]:
        """The `count` ranges before the current one, or () while the history is short."""
        if len(self.ranges) < count + 1:
            return ()
        return self.ranges[-1 - count : -1]


@dataclass(frozen=True, slots=True)
class State:
    spec: RunSpec
    window: LevelWindow
    position: Position | None = None
    entry_trade_date: date | None = None
    entries_used: int = 0
    sides_used: Mapping[Side, int] = field(default_factory=dict)
    last_close: float | None = None
    halted: bool = False


def initial_state(spec: RunSpec) -> State:
    return State(
        spec=spec,
        window=LevelWindow(lookback=spec.config.lookback, range_keep=spec.range_history + 1),
    )


def _suppressions(
    levels: Levels | None,
    exited_this_bar: bool,
    bar: Bar,
    spec: RunSpec,
) -> tuple[SuppressionReason, ...]:
    """Every engine rule that blocks an entry in this bar, not just the first one.

    The daily cap is not here: it is a filter row, so the cap is decided by a
    predicate over the fills already made, never by a comparison in the fold.
    """
    reasons: list[SuppressionReason] = []
    if levels is None:
        reasons.append(SuppressionReason.WARMUP)
    if exited_this_bar and not spec.config.allow_entry_in_exit_bar:
        reasons.append(SuppressionReason.EXIT_IN_THIS_BAR)
    if spec.calendar.is_final_bar_of_session(bar.start, spec.bar_seconds):
        reasons.append(SuppressionReason.FINAL_BAR_OF_SESSION)
    return tuple(reasons)


def _range_evidence(spec: RunSpec, window: LevelWindow) -> tuple[float | None, tuple[float, ...]]:
    """What the volatility row read, or the empty pair when no row reads ranges."""
    if not spec.range_history:
        return None, ()
    return window.current_range(), window.previous_ranges(spec.range_history)


def _reference_price(spec: RunSpec, position: Position, last_close: float | None) -> float | None:
    if spec.execution.exit_reference is ExitReference.ENTRY_PRICE:
        return position.entry_price
    if spec.execution.exit_reference is ExitReference.FILL_BAR_CLOSE:
        return last_close
    return None


def step(state: State, bar: Bar) -> tuple[State, tuple[Event, ...]]:
    """Advance the backtest by one bar."""
    if state.halted:
        return state, ()
    spec = state.spec
    events: list[Event] = []

    entries_used = state.entries_used if state.entry_trade_date == bar.trade_date else 0
    sides_used: Mapping[Side, int] = (
        state.sides_used if state.entry_trade_date == bar.trade_date else {}
    )
    entry_trade_date = bar.trade_date
    position = state.position

    window = state.window
    if bar.segment != window.segment:
        window = LevelWindow(
            lookback=spec.config.lookback,
            range_keep=spec.range_history + 1,
            segment=bar.segment,
        )
        events.append(SegmentChanged(bar_start=bar.start, segment=bar.segment))

    levels = window.levels()
    intents: list[OrderIntent] = []
    if position is not None:
        expected = position.entry_bar_start + timedelta(seconds=spec.bar_seconds)
        if bar.start == expected:
            intents.append(
                ExitOrder(
                    policy=spec.execution.exit,
                    position=position,
                    reference_price=_reference_price(spec, position, state.last_close),
                    terminal_price=bar.close,
                )
            )
        elif bar.trade_date != position.trade_date:
            intents.append(
                ExitOrder(
                    policy=ExitPolicy.SESSION_CLOSE,
                    position=position,
                    reference_price=state.last_close,
                    terminal_price=state.last_close,
                )
            )
        else:
            events.append(
                RunHalted(
                    bar_start=bar.start,
                    reason=HaltReason.UNRESOLVABLE_EXIT,
                    detail=(
                        f"a position opened at {position.entry_bar_start.isoformat()} has no bar "
                        f"starting at {expected.isoformat()} inside the same trade date"
                    ),
                )
            )
            return replace(state, halted=True, last_close=bar.close), tuple(events)

    suppressions = _suppressions(levels, position is not None, bar, spec)
    if suppressions:
        events.extend(
            EntrySuppressed(bar_start=bar.start, reason=reason) for reason in suppressions
        )
    else:
        verdict, refused = evaluate(
            spec.filters,
            FilterView(
                bar_start=bar.start,
                bar_seconds=spec.bar_seconds,
                calendar=spec.calendar,
                window=window,
                levels=levels,
                entries_used=entries_used,
                sides_used=sides_used,
            ),
        )
        if refused:
            current_range, previous_ranges = _range_evidence(spec, window)
            events.extend(
                FilterRejected(
                    bar_start=bar.start,
                    trade_date=bar.trade_date,
                    name=row.name,
                    params=row.params,
                    entries_used=entries_used,
                    sides_used=sides_used,
                    current_range=current_range,
                    previous_ranges=previous_ranges,
                )
                for row in refused
            )
        else:
            atr_points = window.atr(spec.risk.atr_period)
            contracts = spec.risk.contracts_for(atr_points, spec.contract.multiplier)
            stop_points = spec.risk.stop_distance_points(
                atr_points, spec.contract.points_for(spec.config.risk_dollars)
            )
            intents.append(
                EnterOrder(
                    policy=spec.execution.entry,
                    levels=levels,
                    both_sides=spec.config.both_sides,
                    stop_points=stop_points,
                    contracts=contracts,
                    sides=verdict.sides,
                    offset_ticks=verdict.entry_offset_ticks,
                )
            )

    for outcome in execute_bar(tuple(intents), MinutePath.of(bar), spec.contract, spec.execution):
        if isinstance(outcome, EntryFill):
            entries_used += 1
            sides_used = {**sides_used, outcome.side: sides_used.get(outcome.side, 0) + 1}
            current_range, previous_ranges = _range_evidence(spec, window)
            events.append(
                EntryFilled(
                    bar_start=bar.start,
                    trade_date=bar.trade_date,
                    side=outcome.side,
                    price=outcome.fill.price,
                    raw_price=outcome.fill.raw_price,
                    stop_price=outcome.stop_price,
                    entries_used=entries_used,
                    levels=outcome.levels,
                    ohl=OhlBar.from_bar(bar),
                    walk=outcome.walk,
                    minute=outcome.fill.minute,
                    touch_minute=outcome.touch_minute,
                    liquidity=outcome.fill.liquidity,
                    slippage_points=outcome.fill.slippage_points,
                    fee_dollars=outcome.fill.fee_dollars,
                    bar_close=bar.close,
                    rung=outcome.rung,
                    rungs=outcome.rungs,
                    reference_price=outcome.reference_price,
                    current_range=current_range,
                    previous_ranges=previous_ranges,
                    contracts=outcome.contracts,
                    atr_points=atr_points,
                )
            )
            position = Position(
                side=outcome.side,
                entry_price=outcome.fill.price,
                stop_price=outcome.stop_price,
                entry_bar_start=bar.start,
                trade_date=bar.trade_date,
                segment=bar.segment,
                contracts=outcome.contracts,
            )
        elif isinstance(outcome, ExpiredEntryOrder):
            events.append(
                EntryExpired(
                    bar_start=bar.start,
                    trade_date=bar.trade_date,
                    side=outcome.side,
                    limit_price=outcome.limit_price,
                    touch_minute=outcome.touch_minute,
                    levels=outcome.levels,
                    walk=outcome.walk,
                    rungs=outcome.rungs,
                    reference_price=outcome.reference_price,
                )
            )
        elif isinstance(outcome, CappedEntryOrder):
            events.append(
                EntryCapped(
                    bar_start=bar.start,
                    trade_date=bar.trade_date,
                    side=outcome.side,
                    minute=outcome.minute,
                    levels=outcome.levels,
                    walk=outcome.walk,
                )
            )
        elif isinstance(outcome, ExitFill):
            events.append(
                PositionExited(
                    bar_start=bar.start,
                    price_bar_start=(
                        position.entry_bar_start
                        if outcome.reason is ExitReason.SESSION_CLOSE
                        else bar.start
                    ),
                    raw_price=outcome.fill.raw_price,
                    price=outcome.fill.price,
                    reason=outcome.reason,
                    rung=outcome.rung,
                    rungs=outcome.rungs,
                    walk=outcome.walk,
                    minute=outcome.fill.minute,
                    liquidity=outcome.fill.liquidity,
                    slippage_points=outcome.fill.slippage_points,
                    fee_dollars=outcome.fill.fee_dollars,
                    reference_price=outcome.reference_price,
                    terminal_price=outcome.terminal_price,
                    contracts=position.contracts if position is not None else 1,
                )
            )
            position = None
        elif outcome == "both_levels_touched":
            events.append(
                EntrySuppressed(bar_start=bar.start, reason=SuppressionReason.BOTH_LEVELS_TOUCHED)
            )

    return (
        State(
            spec=spec,
            window=window.push(bar),
            position=position,
            entry_trade_date=entry_trade_date,
            entries_used=entries_used,
            sides_used=sides_used,
            last_close=bar.close,
            halted=False,
        ),
        tuple(events),
    )


def scan(bars: Iterable[Bar], spec: RunSpec) -> Iterator[tuple[State, tuple[Event, ...]]]:
    state = initial_state(spec)
    for bar in bars:
        state, events = step(state, bar)
        yield state, events


def fold(bars: Iterable[Bar], spec: RunSpec) -> tuple[State, tuple[Event, ...]]:
    state = initial_state(spec)
    events: list[Event] = []
    for bar in bars:
        state, step_events = step(state, bar)
        events.extend(step_events)
    return state, tuple(events)
