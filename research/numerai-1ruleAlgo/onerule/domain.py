"""Domain types. Every event carries the rows it was priced from."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Mapping

import numpy as np

from .fees import Liquidity

LOOKBACK_BARS = 50
BAR_SECONDS = 1800
MAX_ENTRIES_PER_TRADE_DATE = 2

Minute = tuple[float, float, float, float]
Params = Mapping[str, float | int | str]


class Side(Enum):
    LONG = "long"
    SHORT = "short"


BOTH_SIDES = frozenset((Side.LONG, Side.SHORT))


class ExitReason(Enum):
    NEXT_BAR_OPEN = "next_bar_open"
    PROTECTIVE_STOP = "protective_stop"
    LADDER_RUNG = "ladder_rung"
    NEXT_BAR_CLOSE = "next_bar_close"
    SESSION_CLOSE = "session_close"


class SuppressionReason(Enum):
    WARMUP = "warmup"
    FINAL_BAR_OF_SESSION = "final_bar_of_session"
    EXIT_IN_THIS_BAR = "exit_in_this_bar"
    BOTH_LEVELS_TOUCHED = "both_levels_touched"


class HaltReason(Enum):
    UNRESOLVABLE_EXIT = "unresolvable_exit"


@dataclass(frozen=True, slots=True)
class ContractSpec:
    """Point value and tick grid of one futures contract."""

    symbol: str
    multiplier: float
    tick: float

    def points_for(self, dollars: float) -> float:
        """The only dollars-to-points conversion in the package."""
        return dollars / self.multiplier

    def round_to_tick(self, price: float) -> float:
        return round(round(price / self.tick) * self.tick, 10)


@dataclass(frozen=True, slots=True, eq=False)
class Bar:
    """One completed bar. `start` is exchange time and is the bar's identity.

    `path` holds the finer bars inside this bar as an (k, 4) array of open, high,
    low and close, in time order. A 1-minute feed makes the order of events inside
    a 30-minute bar observable instead of assumed. When it is absent the engine
    treats the bar itself as a one-row path, which is the adverse-first rule.
    """

    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    trade_date: date
    segment: int
    minutes: int = 0
    path: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class OhlBar:
    """Open, high and low only.

    The record of the bar that hosted a fill, without the close that must not
    order events inside it.
    """

    start: datetime
    open: float
    high: float
    low: float

    @staticmethod
    def from_bar(bar: Bar) -> "OhlBar":
        return OhlBar(start=bar.start, open=bar.open, high=bar.high, low=bar.low)


@dataclass(frozen=True, slots=True)
class Levels:
    """Breakout levels frozen at the open of the bar being traded."""

    highest_high: float
    lowest_low: float
    first_bar_start: datetime
    last_bar_start: datetime
    segment: int


@dataclass(frozen=True, slots=True)
class Walk:
    """The minutes an order was live for, verbatim, so the log alone can re-price it.

    `first_minute` indexes the bar's path, so `rows[0]` is minute `first_minute`
    and `rows[-1]` is minute `fill_minute`. A walk that ends without a fill
    reports `fill_minute` as -1.
    """

    path_minutes: int
    first_minute: int
    rows: tuple[Minute, ...]
    fill_minute: int


@dataclass(frozen=True, slots=True)
class RungAttempt:
    """One rung of the exit ladder as it was submitted, filled or not."""

    rung: int
    minute: int
    order: str
    filled: bool
    limit_price: float | None
    derived_from: float | None


@dataclass(frozen=True, slots=True)
class Position:
    """An open position, and how many contracts it holds.

    `stop_price` is None when the rule carries no protective stop, which the
    hand-sized risk model does: the position's size is the risk control.
    """

    side: Side
    entry_price: float
    stop_price: float | None
    entry_bar_start: datetime
    trade_date: date
    segment: int
    contracts: int = 1


@dataclass(frozen=True, slots=True)
class SegmentChanged:
    bar_start: datetime
    segment: int


@dataclass(frozen=True, slots=True)
class EntryFilled:
    """A fill, with the levels, the bar and the minutes it was priced from.

    `walk` starts at the minute the order began working: minute 0 for a stop
    entry, the touch minute for a limit entry, whose own minute is never
    eligible. `bar_close` is the close of the bar that hosted the fill, which is
    the price a session-close exit uses. `rung` and `rungs` are the entry
    ladder's, and `current_range` and `previous_ranges` are the evidence the
    volatility row read, so the log alone can re-derive the admission.
    """

    bar_start: datetime
    trade_date: date
    side: Side
    price: float
    raw_price: float
    stop_price: float | None
    entries_used: int
    levels: Levels
    ohl: OhlBar
    walk: Walk
    minute: int
    touch_minute: int
    liquidity: Liquidity
    slippage_points: float
    fee_dollars: float
    bar_close: float
    rung: int | None = None
    rungs: tuple[RungAttempt, ...] = ()
    reference_price: float | None = None
    current_range: float | None = None
    previous_ranges: tuple[float, ...] = ()
    contracts: int = 1
    atr_points: float | None = None


@dataclass(frozen=True, slots=True)
class EntryExpired:
    """A resting entry that no later minute reached, cancelled at the bar's end.

    An expiry is not a fill, so it never touches the daily cap.
    """

    bar_start: datetime
    trade_date: date
    side: Side
    limit_price: float
    touch_minute: int
    levels: Levels
    walk: Walk
    rungs: tuple[RungAttempt, ...] = ()
    reference_price: float | None = None


@dataclass(frozen=True, slots=True)
class PositionExited:
    """An exit.

    `bar_start` is the bar whose step produced the event, so a prefix-invariance
    test can compare events by bar without a blind spot. `price_bar_start` is the
    bar that supplied the exit price: the successor bar for every exit inside it,
    the fill bar for a session-close exit. `walk` holds the minutes the exit
    order was live for and `rungs` the ladder rungs that were submitted.
    """

    bar_start: datetime
    price_bar_start: datetime
    raw_price: float
    price: float
    reason: ExitReason
    rung: int | None
    rungs: tuple[RungAttempt, ...]
    walk: Walk
    minute: int
    liquidity: Liquidity
    slippage_points: float
    fee_dollars: float
    reference_price: float | None
    terminal_price: float | None
    contracts: int = 1


@dataclass(frozen=True, slots=True)
class EntrySuppressed:
    bar_start: datetime
    reason: SuppressionReason


@dataclass(frozen=True, slots=True)
class FilterRejected:
    """A filter row refused the bar. Everything the predicate read is on the event."""

    bar_start: datetime
    trade_date: date
    name: str
    params: Params
    entries_used: int
    sides_used: Mapping[Side, int]
    current_range: float | None
    previous_ranges: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class EntryCapped:
    """A level the filters barred was touched and no order rested on it.

    Not a fill and not silence: the audit can tell a barred touch from a bar
    that never reached a level.
    """

    bar_start: datetime
    trade_date: date
    side: Side
    minute: int
    levels: Levels
    walk: Walk


@dataclass(frozen=True, slots=True)
class RunHalted:
    bar_start: datetime
    reason: HaltReason
    detail: str


Event = (
    SegmentChanged
    | EntryFilled
    | EntryExpired
    | EntryCapped
    | PositionExited
    | EntrySuppressed
    | FilterRejected
    | RunHalted
)


@dataclass(frozen=True, slots=True)
class Trade:
    """A round trip, projected from one EntryFilled and the PositionExited after it.

    `dollars` is the whole position: `points` times the contract multiplier
    times `contracts`, less the fees that position paid.
    """

    trade_id: int
    trade_date: date
    segment: int
    side: Side
    entry_bar_start: datetime
    entry_price: float
    stop_price: float | None
    exit_bar_start: datetime
    exit_price: float
    exit_reason: ExitReason
    points: float
    fees: float
    dollars: float
    contracts: int = 1
