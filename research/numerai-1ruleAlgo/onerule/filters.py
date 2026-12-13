"""Entry filters as data. A row names a predicate and binds its parameters.

A row is a registry name plus parameters, so a scenario states its approach in
the frozen file instead of in a branch of the engine. A predicate reads only
what was stamped at or before the bar's open: the clock, the completed window
and the fills already made on the trade date. It never sees a price of the bar
being traded, so a filter cannot become a price rule.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .calendar import SessionCalendar
from .domain import BOTH_SIDES, MAX_ENTRIES_PER_TRADE_DATE, Levels, Params, Side

if TYPE_CHECKING:
    from .engine import LevelWindow


@dataclass(frozen=True, slots=True)
class FilterRow:
    """One approach as data: a registry name plus the parameters it binds."""

    name: str
    params: Params = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What one row decided about the bar being traded."""

    allowed: bool = True
    sides: frozenset[Side] = BOTH_SIDES
    entry_offset_ticks: int = 0


@dataclass(frozen=True, slots=True)
class FilterView:
    """Everything a predicate may read, all stamped at or before the bar's open."""

    bar_start: datetime
    bar_seconds: int
    calendar: SessionCalendar
    window: "LevelWindow"
    levels: Levels | None
    entries_used: int
    sides_used: Mapping[Side, int]


Predicate = Callable[[FilterView], Verdict]
Factory = Callable[[Params], Predicate]


def _int_param(params: Params, name: str, *, minimum: int, maximum: int | None = None) -> int:
    """A whole-number parameter inside its range, refused at bind time."""
    if name not in params:
        raise ValueError(f"filter parameter {name} is missing")
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise ValueError(f"filter parameter {name} must be a whole number, not {value!r}")
    whole = int(value)
    if whole < minimum or (maximum is not None and whole > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f"at least {minimum}"
        raise ValueError(f"filter parameter {name} must be {bound}, not {whole}")
    return whole


def _clock_param(params: Params, name: str) -> time:
    if name not in params:
        raise ValueError(f"filter parameter {name} is missing")
    try:
        return time.fromisoformat(str(params[name]))
    except ValueError:
        raise ValueError(f"filter parameter {name} must be HH:MM, not {params[name]!r}") from None


def _daily_entry_cap(params: Params) -> Predicate:
    """The source's hard limit: refuse a bar that would start the next entry."""
    max_entries = _int_param(
        params, "max_entries", minimum=1, maximum=MAX_ENTRIES_PER_TRADE_DATE
    )

    def predicate(view: FilterView) -> Verdict:
        return Verdict(allowed=view.entries_used < max_entries)

    return predicate


def _one_entry_per_side(params: Params) -> Predicate:
    """Permit only the sides still under their own limit, and refuse when none is left."""
    max_per_side = _int_param(params, "max_per_side", minimum=1)

    def predicate(view: FilterView) -> Verdict:
        sides = frozenset(
            side for side in BOTH_SIDES if view.sides_used.get(side, 0) < max_per_side
        )
        return Verdict(allowed=bool(sides), sides=sides)

    return predicate


def _entry_limit_offset(params: Params) -> Predicate:
    """Never refuses. Moves the resting entry limit this many ticks the trader's way."""
    ticks = _int_param(params, "ticks", minimum=0)

    def predicate(view: FilterView) -> Verdict:
        return Verdict(entry_offset_ticks=ticks)

    return predicate


def _regular_session_only(params: Params) -> Predicate:
    """The clock alone: the bar must start at or after the open and end at or before the close."""
    session_open = _clock_param(params, "open")
    session_close = _clock_param(params, "close")
    tz = ZoneInfo(str(params.get("tz", "America/New_York")))

    def predicate(view: FilterView) -> Verdict:
        start = view.bar_start.astimezone(tz)
        end = start + timedelta(seconds=view.bar_seconds)
        close_at = datetime.combine(start.date(), session_close, tzinfo=tz)
        return Verdict(allowed=start.time() >= session_open and end <= close_at)

    return predicate


def _range_above_median(params: Params) -> Predicate:
    """The current 50-bar range against the median of the `history` ranges before it."""
    history = _int_param(params, "history", minimum=1)

    def predicate(view: FilterView) -> Verdict:
        current = view.window.current_range()
        previous = view.window.previous_ranges(history)
        if current is None or len(previous) < history:
            return Verdict(allowed=False)
        return Verdict(allowed=current > statistics.median(previous))

    return predicate


FILTERS: Mapping[str, Factory] = {
    "daily_entry_cap": _daily_entry_cap,
    "one_entry_per_side": _one_entry_per_side,
    "entry_limit_offset_ticks": _entry_limit_offset,
    "regular_session_only": _regular_session_only,
    "range_above_median": _range_above_median,
}

KNOWN_FILTERS = tuple(FILTERS)


def resolve(row: FilterRow) -> Predicate:
    """Bind a row. An unknown name or an out-of-range parameter raises here, not mid-run."""
    factory = FILTERS.get(row.name)
    if factory is None:
        raise ValueError(f"unknown filter {row.name}")
    return factory(row.params)


def evaluate(
    rows: Sequence[FilterRow], view: FilterView
) -> tuple[Verdict, tuple[FilterRow, ...]]:
    """Fold the rows over one bar.

    `allowed` is false when any row refuses and `sides` is the intersection of
    what they permit. The second element is every row that refused, so a bar
    blocked by two rows counts under both.
    """
    if sum(1 for row in rows if row.name == "entry_limit_offset_ticks") > 1:
        raise ValueError("only one entry_limit_offset_ticks row can apply to a bar")
    allowed = True
    sides = BOTH_SIDES
    offset = 0
    refused: list[FilterRow] = []
    for row in rows:
        verdict = resolve(row)(view)
        if not verdict.allowed:
            allowed = False
            refused.append(row)
        sides = sides & verdict.sides
        if verdict.entry_offset_ticks:
            offset = verdict.entry_offset_ticks
    if not sides:
        # two rows that each permit a different single side leave nothing to trade
        allowed = False
        for row in rows:
            if row not in refused and not resolve(row)(view).sides:
                refused.append(row)
    return Verdict(allowed=allowed, sides=sides, entry_offset_ticks=offset), tuple(refused)
