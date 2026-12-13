"""Every price rule, as one pure call per bar.

The engine hands over intents it fixed before any price was seen, and this module
prices them against the bar's minute path. No rule here reads the bar's own close:
the path hands out open, high and low, and a bar's close reaches a rule only as an
order's terminal price.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

import numpy as np

from .domain import (
    BOTH_SIDES,
    Bar,
    ContractSpec,
    ExitReason,
    Levels,
    Minute,
    Position,
    RungAttempt,
    Side,
    Walk,
)
from .fees import FeeModel, Liquidity


class EntryPolicy(Enum):
    STOP_AT_LEVEL = "stop_at_level"
    LIMIT_AFTER_TOUCH = "limit_after_touch"
    ENTRY_LADDER = "entry_ladder"


class ExitPolicy(Enum):
    MARKET_AT_NEXT_OPEN = "market_at_next_open"
    LIMIT_LADDER = "limit_ladder"
    MARKET_AT_NEXT_CLOSE = "market_at_next_close"
    SESSION_CLOSE = "session_close"


class ExitReference(Enum):
    ENTRY_PRICE = "entry_price"
    FILL_BAR_CLOSE = "fill_bar_close"
    SUCCESSOR_OPEN = "successor_open"


@dataclass(frozen=True, slots=True)
class ExecutionSpec:
    """How an order is priced: which policy works it, what it costs, how it slips.

    The three delays are a venue's published matching-engine delays. The bars
    here are one minute long and the delays are 140 to 300 ms, so they cannot be
    resolved by the data. They are modelled as two rules that approximate a
    sub-minute window, stated in `walk_rungs`.
    """

    entry: EntryPolicy = EntryPolicy.STOP_AT_LEVEL
    exit: ExitPolicy = ExitPolicy.MARKET_AT_NEXT_OPEN
    exit_reference: ExitReference | None = None
    taker_slippage_ticks: int = 0
    maker_slippage_ticks: int = 0
    fees: FeeModel = field(default_factory=FeeModel)
    entry_rungs: int = 4
    exit_rungs: int = 3
    maker_place_delay_ms: int = 0
    taker_place_delay_ms: int = 0
    cancel_delay_ms: int = 0

    def __post_init__(self) -> None:
        if self.taker_slippage_ticks < 0 or self.maker_slippage_ticks < 0:
            raise ValueError("slippage cannot be negative")
        if self.exit is ExitPolicy.SESSION_CLOSE:
            raise ValueError("session close is the engine's safety net, not a scenario exit")
        if self.exit is ExitPolicy.LIMIT_LADDER and self.exit_reference is None:
            raise ValueError("a ladder needs the price its first rung rests at")
        if self.entry_rungs < 2 or self.exit_rungs < 2:
            raise ValueError("a ladder needs a limit rung and its market rung")
        if min(self.maker_place_delay_ms, self.taker_place_delay_ms, self.cancel_delay_ms) < 0:
            raise ValueError("a venue delay cannot be negative")

    def slippage_ticks(self, liquidity: Liquidity) -> int:
        return self.maker_slippage_ticks if liquidity is Liquidity.MAKER else self.taker_slippage_ticks


@dataclass(frozen=True, slots=True, eq=False)
class MinutePath:
    """The minutes of one bar in time order. Decisions read open, high and low only."""

    rows: np.ndarray

    @classmethod
    def of(cls, bar: Bar) -> "MinutePath":
        if bar.path is not None:
            return cls(bar.path)
        return cls(np.array([[bar.open, bar.high, bar.low, bar.close]]))

    def __len__(self) -> int:
        return len(self.rows)

    def ohl(self, minute: int) -> tuple[float, float, float]:
        row = self.rows[minute]
        return float(row[0]), float(row[1]), float(row[2])

    def close_before(self, minute: int) -> float:
        """The mid proxy for `minute`: the previous minute's close, never the bar's own."""
        if not 0 < minute < len(self.rows):
            raise IndexError("the bar's close is not readable from a path")
        return float(self.rows[minute - 1, 3])

    def log_rows(self, first: int, stop: int) -> tuple[Minute, ...]:
        return tuple(
            (float(row[0]), float(row[1]), float(row[2]), float(row[3]))
            for row in self.rows[first:stop]
        )


@dataclass(frozen=True, slots=True)
class EnterOrder:
    """Handed over for a bar with no position.

    `sides` is what the filters permitted, so a level the rows barred is never
    worked. `offset_ticks` moves a resting entry limit the trader's way.
    `stop_points` is the distance from the fill to the protective stop, or
    None when the rule carries no stop, and `contracts` is how many contracts
    the position holds.
    """

    policy: EntryPolicy
    levels: Levels
    both_sides: Literal["skip", "adverse_first"]
    stop_points: float | None
    contracts: int = 1
    sides: frozenset[Side] = BOTH_SIDES
    offset_ticks: int = 0


@dataclass(frozen=True, slots=True)
class ExitOrder:
    """Handed over for a bar that carries a position.

    `reference_price` is the ladder's first rung when the scenario names one the
    engine already knows, and `terminal_price` is the close the position ends at
    when no rung fills.
    """

    policy: ExitPolicy
    position: Position
    reference_price: float | None
    terminal_price: float | None


OrderIntent = EnterOrder | ExitOrder


@dataclass(frozen=True, slots=True)
class Fill:
    """A fill before and after adverse slippage, with the cost it paid."""

    raw_price: float
    price: float
    slippage_points: float
    liquidity: Liquidity
    minute: int
    fee_dollars: float


@dataclass(frozen=True, slots=True)
class EntryFill:
    side: Side
    fill: Fill
    stop_price: float | None
    touch_minute: int
    walk: Walk
    levels: Levels
    rung: int | None = None
    rungs: tuple[RungAttempt, ...] = ()
    reference_price: float | None = None
    contracts: int = 1


@dataclass(frozen=True, slots=True)
class EntryExpired:
    """The resting entry was cancelled at the bar's end: no later minute reached it."""

    side: Side
    limit_price: float
    touch_minute: int
    walk: Walk
    levels: Levels
    rungs: tuple[RungAttempt, ...] = ()
    reference_price: float | None = None


@dataclass(frozen=True, slots=True)
class EntryCapped:
    """A level the order's `sides` barred was touched and nothing filled."""

    side: Side
    minute: int
    levels: Levels
    walk: Walk


@dataclass(frozen=True, slots=True)
class ExitFill:
    reason: ExitReason
    rung: int | None
    fill: Fill
    rungs: tuple[RungAttempt, ...]
    walk: Walk
    reference_price: float | None
    terminal_price: float | None


EntryUnresolved = Literal["no_touch", "both_levels_touched"]
ExecEvent = EntryFill | EntryExpired | EntryCapped | ExitFill | EntryUnresolved


@dataclass(frozen=True, slots=True)
class Preemptor:
    """The stop that competes with a rung inside the rung's own minute.

    Exit ladder: the protective stop of the open position, so `side` is the
    position's. Entry ladder: the opposite side's breakout stop, so `side` is
    the side the ladder is entering on and `price` is the opposite level.
    """

    side: Side
    price: float


@dataclass(frozen=True, slots=True)
class LadderPlan:
    """One rung per minute from `first_minute`, `rungs` of them, last one a market rung.

    `walk_start` is where the logged walk begins when it is earlier than the
    first rung, which is how an entry ladder keeps the minute that touched the
    level in its log.
    """

    order_side: Side
    rungs: int
    reference: float
    preemptor: Preemptor | None = None
    terminal_price: float | None = None
    first_minute: int = 0
    walk_start: int | None = None

    @property
    def walk_first(self) -> int:
        return self.first_minute if self.walk_start is None else self.walk_start


@dataclass(frozen=True, slots=True)
class RungFill:
    rung: int
    raw: float
    liquidity: Liquidity
    minute: int
    rungs: tuple[RungAttempt, ...]
    walk: Walk
    reference_price: float
    terminal_price: float | None


@dataclass(frozen=True, slots=True)
class RungStop:
    raw: float
    minute: int
    rungs: tuple[RungAttempt, ...]
    walk: Walk
    reference_price: float
    terminal_price: float | None


@dataclass(frozen=True, slots=True)
class RungDegraded:
    rungs: tuple[RungAttempt, ...]
    walk: Walk
    reference_price: float
    terminal_price: float | None


LadderOutcome = RungFill | RungStop | RungDegraded


@dataclass(frozen=True, slots=True)
class _Touch:
    side: Side | None = None
    ambiguous: bool = False
    blocked: Side | None = None


def fee_dollars(
    price: float,
    liquidity: Liquidity,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> float:
    return execution.fees.fee(liquidity, price, contract.multiplier)


def limit_fill_raw(side: Side, limit: float, ohl: tuple[float, float, float]) -> float | None:
    """`side` is the side of the order: LONG buys, SHORT sells.

    A buy limit fills only if the minute reaches it from above, at the better of
    the limit and that minute's open. A sell limit fills only if the minute
    reaches it from below, at the better of the limit and that minute's open. A
    limit never fills worse than its own price.
    """
    open_, high, low = ohl
    if side is Side.LONG:
        return min(limit, open_) if low <= limit else None
    return max(limit, open_) if high >= limit else None


def stop_fill_raw(
    side: Side,
    stop: float,
    ohl: tuple[float, float, float],
    *,
    at_fill_minute: bool,
) -> float | None:
    """A resting stop on a position of `side`.

    The price is exactly the stop in the minute that filled the entry, because
    that minute's open preceded the entry. In a later minute an open already
    beyond the stop fills at that open.
    """
    open_, high, low = ohl
    if side is Side.LONG:
        if low > stop:
            return None
        return stop if at_fill_minute else min(stop, open_)
    if high < stop:
        return None
    return stop if at_fill_minute else max(stop, open_)


def _fill(
    raw: float,
    *,
    buying: bool,
    liquidity: Liquidity,
    minute: int,
    contract: ContractSpec,
    execution: ExecutionSpec,
    contracts: int = 1,
) -> Fill:
    slippage = execution.slippage_ticks(liquidity) * contract.tick
    price = raw + slippage if buying else raw - slippage
    return Fill(
        raw_price=raw,
        price=price,
        slippage_points=slippage,
        liquidity=liquidity,
        minute=minute,
        fee_dollars=contracts * fee_dollars(price, liquidity, contract, execution),
    )


def _limit_liquidity(order_side: Side, limit: float, open_: float) -> Liquidity:
    """A limit the market opened at or beyond was immediately marketable, so it pays taker.

    A limit the market had to travel to rests and fills at its own price, which is
    maker. The degenerate case is a limit resting exactly at the minute's open.
    """
    marketable = open_ <= limit if order_side is Side.LONG else open_ >= limit
    return Liquidity.TAKER if marketable else Liquidity.MAKER


def _walk(path: MinutePath, first: int, minute: int) -> Walk:
    return Walk(len(path), first, path.log_rows(first, minute + 1), minute)


def _unfilled_walk(path: MinutePath, first: int, last: int) -> Walk:
    """A walk that ends without a fill: it covers every minute it had and reports -1."""
    return Walk(len(path), first, path.log_rows(first, last + 1), -1)


def _touch(
    ohl: tuple[float, float, float],
    levels: Levels,
    both_sides: Literal["skip", "adverse_first"],
    sides: frozenset[Side] = BOTH_SIDES,
) -> _Touch:
    open_, high, low = ohl
    long_hit = high >= levels.highest_high
    short_hit = low <= levels.lowest_low
    long_ok, short_ok = long_hit and Side.LONG in sides, short_hit and Side.SHORT in sides
    blocked = (
        Side.LONG if long_hit and not long_ok else Side.SHORT if short_hit and not short_ok else None
    )
    if not (long_ok or short_ok):
        return _Touch(blocked=blocked)
    if long_ok and short_ok:
        if open_ >= levels.highest_high:
            return _Touch(side=Side.LONG, blocked=blocked)
        if open_ <= levels.lowest_low:
            return _Touch(side=Side.SHORT, blocked=blocked)
        if both_sides == "skip":
            return _Touch(ambiguous=True, blocked=blocked)
        long_adverse = levels.highest_high - low
        short_adverse = high - levels.lowest_low
        return _Touch(side=Side.LONG if long_adverse >= short_adverse else Side.SHORT, blocked=blocked)
    return _Touch(side=Side.LONG if long_ok else Side.SHORT, blocked=blocked)


def _level(side: Side, levels: Levels) -> float:
    return levels.highest_high if side is Side.LONG else levels.lowest_low


def _entry_limit(side: Side, levels: Levels, contract: ContractSpec, offset_ticks: int) -> float:
    """The resting entry limit: the level, moved `offset_ticks` ticks the trader's way."""
    level, offset = _level(side, levels), offset_ticks * contract.tick
    return contract.round_to_tick(level - offset if side is Side.LONG else level + offset)


def _entry_fill(
    side: Side,
    raw: float,
    liquidity: Liquidity,
    minute: int,
    touch_minute: int,
    walk: Walk,
    order: EnterOrder,
    contract: ContractSpec,
    execution: ExecutionSpec,
    *,
    rung: int | None = None,
    rungs: tuple[RungAttempt, ...] = (),
    reference_price: float | None = None,
) -> EntryFill:
    fill = _fill(
        raw,
        buying=side is Side.LONG,
        liquidity=liquidity,
        minute=minute,
        contract=contract,
        execution=execution,
        contracts=order.contracts,
    )
    stop_price = (
        None
        if order.stop_points is None
        else contract.round_to_tick(
            fill.price - order.stop_points if side is Side.LONG else fill.price + order.stop_points
        )
    )
    return EntryFill(
        side=side,
        fill=fill,
        stop_price=stop_price,
        touch_minute=touch_minute,
        walk=walk,
        levels=order.levels,
        rung=rung,
        rungs=rungs,
        reference_price=reference_price,
        contracts=order.contracts,
    )


def _rest_entry(
    order: EnterOrder,
    side: Side,
    limit: float,
    touch_minute: int,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> EntryFill | EntryExpired:
    """Rest the limit from the minute after the touch, which is never eligible itself."""
    for minute in range(touch_minute + 1, len(path)):
        ohl = path.ohl(minute)
        raw = limit_fill_raw(side, limit, ohl)
        if raw is not None:
            return _entry_fill(
                side,
                raw,
                _limit_liquidity(side, limit, ohl[0]),
                minute,
                touch_minute,
                _walk(path, touch_minute, minute),
                order,
                contract,
                execution,
            )
    return EntryExpired(
        side=side,
        limit_price=limit,
        touch_minute=touch_minute,
        walk=Walk(len(path), touch_minute, path.log_rows(touch_minute, len(path)), -1),
        levels=order.levels,
    )


def _resolve_entry_ladder(
    order: EnterOrder,
    side: Side,
    touch_minute: int,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> EntryFill | EntryExpired:
    """The exit ladder's loop on the entry side.

    Rung `r` rests in bar minute `touch_minute + 1 + r`, so the touch minute is
    never eligible: inside one minute the order of events is unknowable and not
    filling is the adverse assumption for a limit entry. Rung 0 rests a limit at
    the level, the next rungs step one tick worse per minute, and the last rung
    is a market order. The opposite side's breakout level is live in every rung
    minute when the filters permit that side; a rung the price has to travel to
    loses to it, because the adverse event is assumed first.
    """
    reference = _entry_limit(side, order.levels, contract, order.offset_ticks)
    opposite = Side.SHORT if side is Side.LONG else Side.LONG
    preemptor = (
        Preemptor(side, _level(opposite, order.levels)) if opposite in order.sides else None
    )
    outcome = walk_rungs(
        LadderPlan(
            order_side=side,
            rungs=execution.entry_rungs,
            reference=reference,
            preemptor=preemptor,
            first_minute=touch_minute + 1,
            walk_start=touch_minute,
        ),
        path,
        contract,
        execution,
    )
    if isinstance(outcome, RungFill):
        return _entry_fill(
            side,
            outcome.raw,
            outcome.liquidity,
            outcome.minute,
            touch_minute,
            outcome.walk,
            order,
            contract,
            execution,
            rung=outcome.rung,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
        )
    if isinstance(outcome, RungStop):
        return _entry_fill(
            opposite,
            outcome.raw,
            Liquidity.TAKER,
            outcome.minute,
            outcome.minute,
            outcome.walk,
            order,
            contract,
            execution,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
        )
    return EntryExpired(
        side=side,
        limit_price=reference,
        touch_minute=touch_minute,
        walk=outcome.walk,
        levels=order.levels,
        rungs=outcome.rungs,
        reference_price=outcome.reference_price,
    )


def _capped_event(
    capped: tuple[Side, int], order: EnterOrder, path: MinutePath, first_minute: int
) -> EntryCapped:
    """A barred touch the filters never let an order rest on, with the whole bar in its walk."""
    side, minute = capped
    return EntryCapped(side, minute, order.levels, _unfilled_walk(path, first_minute, len(path) - 1))


def _resolve_entry(
    order: EnterOrder,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
    first_minute: int = 0,
) -> tuple[EntryFill | EntryExpired | EntryCapped | EntryUnresolved, ...]:
    """Price one entry intent. A barred touch is reported next to an expiry, never lost."""
    capped: tuple[Side, int] | None = None
    for minute in range(first_minute, len(path)):
        ohl = path.ohl(minute)
        touch = _touch(ohl, order.levels, order.both_sides, order.sides)
        if touch.blocked is not None and capped is None:
            capped = (touch.blocked, minute)
        if touch.ambiguous:
            return ("both_levels_touched",)
        if touch.side is None:
            continue
        if order.policy is EntryPolicy.ENTRY_LADDER:
            outcome: EntryFill | EntryExpired = _resolve_entry_ladder(
                order, touch.side, minute, path, contract, execution
            )
        elif order.policy is EntryPolicy.LIMIT_AFTER_TOUCH:
            limit = _entry_limit(touch.side, order.levels, contract, order.offset_ticks)
            outcome = _rest_entry(order, touch.side, limit, minute, path, contract, execution)
        else:
            level = _level(touch.side, order.levels)
            raw = max(level, ohl[0]) if touch.side is Side.LONG else min(level, ohl[0])
            outcome = _entry_fill(
                touch.side,
                raw,
                Liquidity.TAKER,
                minute,
                minute,
                _walk(path, first_minute, minute),
                order,
                contract,
                execution,
            )
        if isinstance(outcome, EntryExpired) and capped is not None:
            # the barred touch came first and nothing filled, so the log still shows it
            return (_capped_event(capped, order, path, first_minute), outcome)
        return (outcome,)
    if capped is not None:
        return (_capped_event(capped, order, path, first_minute),)
    return ("no_touch",)


def _exit_fill(
    reason: ExitReason,
    rung: int | None,
    raw: float,
    liquidity: Liquidity,
    minute: int,
    walk: Walk,
    side: Side,
    contract: ContractSpec,
    execution: ExecutionSpec,
    *,
    rungs: tuple[RungAttempt, ...] = (),
    reference_price: float | None = None,
    terminal_price: float | None = None,
    contracts: int = 1,
) -> ExitFill:
    return ExitFill(
        reason=reason,
        rung=rung,
        fill=_fill(
            raw,
            buying=side is Side.SHORT,
            liquidity=liquidity,
            minute=minute,
            contract=contract,
            execution=execution,
            contracts=contracts,
        ),
        rungs=rungs,
        walk=walk,
        reference_price=reference_price,
        terminal_price=terminal_price,
    )


def _watch_stop(
    entry: EntryFill,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> ExitFill | None:
    """The stop rests from the fill minute to the end of the fill bar.

    A rule with no stop has nothing to watch, so it never exits here.
    """
    if entry.stop_price is None:
        return None
    first = entry.fill.minute
    for minute in range(first, len(path)):
        raw = stop_fill_raw(
            entry.side, entry.stop_price, path.ohl(minute), at_fill_minute=minute == first
        )
        if raw is not None:
            return _exit_fill(
                ExitReason.PROTECTIVE_STOP,
                None,
                raw,
                Liquidity.TAKER,
                minute,
                _walk(path, first, minute),
                entry.side,
                contract,
                execution,
                contracts=entry.contracts,
            )
    return None


def _rung_zero_source(order: ExitOrder, path: MinutePath, execution: ExecutionSpec) -> float:
    if execution.exit_reference is ExitReference.SUCCESSOR_OPEN:
        return path.ohl(0)[0]
    return order.reference_price


def walk_rungs(
    plan: LadderPlan,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> LadderOutcome:
    """One rung per minute, first to last, with the preemptor live in every minute.

    Rung 0 rests at `plan.reference` and rung `k >= 1` rests one tick worse than
    the mid at its own boundary, which is the previous minute's close and never
    the bar's own. The last rung is a market order. A rung that fills at its
    minute's open was marketable there, so it precedes that minute's range and
    the preemptor cannot take it. A rung the price has to travel to loses to the
    preemptor, because inside one minute the order is unknowable and the adverse
    event is assumed first. A path that ends before the market rung's minute has
    no market rung, so the walk ends at `terminal_price` with the preemptor live
    in every minute it had.

    The venue delays are approximations of a sub-minute window, because the bars
    are one minute long and the published delays are 140 to 300 ms:

    * A rung cancelled at a minute boundary stays fillable against the next
      minute's open while `cancel_delay_ms > 0`, and it takes that open ahead of
      the rung that replaced it.
    * A rung placed at a minute boundary is not live at that minute's open while
      its place delay is positive, `taker_place_delay_ms` for the market rung and
      `maker_place_delay_ms` for a limit rung. It loses the open price and must
      be reached by the minute's range: a limit rung fills only if the minute
      trades at its limit, at the limit, and the market rung fills at the
      minute's adverse extreme. Such a rung no longer precedes the preemptor.
    """
    order_side, tick = plan.order_side, contract.tick
    reference = contract.round_to_tick(plan.reference)
    last = plan.rungs - 1
    attempts: list[RungAttempt] = []
    for rung in range(plan.rungs):
        minute = plan.first_minute + rung
        if minute >= len(path):
            break
        ohl = path.ohl(minute)
        open_ = ohl[0]
        if rung and execution.cancel_delay_ms > 0:
            outgoing = attempts[-1]
            raw = limit_fill_raw(order_side, outgoing.limit_price, ohl)
            if raw is not None and abs(raw - open_) <= 1e-9:
                attempts.append(
                    RungAttempt(
                        outgoing.rung, minute, "limit", True, outgoing.limit_price, outgoing.derived_from
                    )
                )
                return RungFill(
                    outgoing.rung,
                    open_,
                    Liquidity.TAKER,
                    minute,
                    tuple(attempts),
                    _walk(path, plan.walk_first, minute),
                    reference,
                    plan.terminal_price,
                )
        market = rung == last
        delay = execution.taker_place_delay_ms if market else execution.maker_place_delay_ms
        if market:
            source = limit = None
        elif rung == 0:
            source, limit = plan.reference, reference
        else:
            source = contract.round_to_tick(path.close_before(minute))
            limit = source + tick if order_side is Side.LONG else source - tick
        if market:
            raw, at_open = ((ohl[1] if order_side is Side.LONG else ohl[2]), False) if delay else (open_, True)
        else:
            raw = limit_fill_raw(order_side, limit, ohl)
            at_open = raw is not None and abs(raw - open_) <= 1e-9
            if at_open and delay > 0:
                raw = limit if ohl[2] <= limit <= ohl[1] else None
                at_open = False
        if not at_open and plan.preemptor is not None:
            raw_stop = stop_fill_raw(
                plan.preemptor.side, plan.preemptor.price, ohl, at_fill_minute=False
            )
            if raw_stop is not None:
                attempts.append(RungAttempt(rung, minute, "market" if market else "limit", False, limit, source))
                return RungStop(
                    raw_stop,
                    minute,
                    tuple(attempts),
                    _walk(path, plan.walk_first, minute),
                    reference,
                    plan.terminal_price,
                )
        if market:
            attempts.append(RungAttempt(rung, minute, "market", True, None, None))
            return RungFill(
                rung,
                raw,
                Liquidity.TAKER,
                minute,
                tuple(attempts),
                _walk(path, plan.walk_first, minute),
                reference,
                plan.terminal_price,
            )
        attempts.append(RungAttempt(rung, minute, "limit", raw is not None, limit, source))
        if raw is not None:
            # a rung that filled at the open was marketable there, so it pays taker. One that
            # filled at its own limit rested for the minute and pays maker, even when a place
            # delay is what cost it the open.
            return RungFill(
                rung,
                raw,
                Liquidity.TAKER if at_open else Liquidity.MAKER,
                minute,
                tuple(attempts),
                _walk(path, plan.walk_first, minute),
                reference,
                plan.terminal_price,
            )
    return RungDegraded(
        tuple(attempts),
        _unfilled_walk(path, plan.walk_first, len(path) - 1),
        reference,
        plan.terminal_price,
    )


def _resolve_ladder(
    order: ExitOrder,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> ExitFill:
    """The exit ladder: rungs from minute 0, with the position's stop live throughout."""
    position = order.position
    preemptor = (
        None if position.stop_price is None else Preemptor(position.side, position.stop_price)
    )
    outcome = walk_rungs(
        LadderPlan(
            order_side=Side.SHORT if position.side is Side.LONG else Side.LONG,
            rungs=execution.exit_rungs,
            reference=_rung_zero_source(order, path, execution),
            preemptor=preemptor,
            terminal_price=order.terminal_price,
        ),
        path,
        contract,
        execution,
    )
    if isinstance(outcome, RungFill):
        return _exit_fill(
            ExitReason.LADDER_RUNG,
            outcome.rung,
            outcome.raw,
            outcome.liquidity,
            outcome.minute,
            outcome.walk,
            position.side,
            contract,
            execution,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
            terminal_price=order.terminal_price,
            contracts=position.contracts,
        )
    if isinstance(outcome, RungStop):
        return _exit_fill(
            ExitReason.PROTECTIVE_STOP,
            None,
            outcome.raw,
            Liquidity.TAKER,
            outcome.minute,
            outcome.walk,
            position.side,
            contract,
            execution,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
            terminal_price=order.terminal_price,
            contracts=position.contracts,
        )
    return _exit_fill(
        ExitReason.NEXT_BAR_CLOSE,
        None,
        order.terminal_price,
        Liquidity.TAKER,
        len(path) - 1,
        outcome.walk,
        position.side,
        contract,
        execution,
        rungs=outcome.rungs,
        reference_price=outcome.reference_price,
        terminal_price=order.terminal_price,
        contracts=position.contracts,
    )


def _resolve_hold(
    order: ExitOrder,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> ExitFill:
    """Hold the whole successor bar with the stop live, then exit at that bar's close."""
    side, stop = order.position.side, order.position.stop_price
    if stop is not None:
        for minute in range(len(path)):
            raw = stop_fill_raw(side, stop, path.ohl(minute), at_fill_minute=False)
            if raw is not None:
                return _exit_fill(
                    ExitReason.PROTECTIVE_STOP,
                    None,
                    raw,
                    Liquidity.TAKER,
                    minute,
                    _walk(path, 0, minute),
                    side,
                    contract,
                    execution,
                    terminal_price=order.terminal_price,
                    contracts=order.position.contracts,
                )
    return _exit_fill(
        ExitReason.NEXT_BAR_CLOSE,
        None,
        order.terminal_price,
        Liquidity.TAKER,
        len(path) - 1,
        _walk(path, 0, len(path) - 1),
        side,
        contract,
        execution,
        terminal_price=order.terminal_price,
        contracts=order.position.contracts,
    )


def _resolve_exit(
    order: ExitOrder,
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> ExitFill:
    if order.policy is ExitPolicy.MARKET_AT_NEXT_OPEN:
        raw = path.ohl(0)[0]
        return _exit_fill(
            ExitReason.NEXT_BAR_OPEN,
            None,
            raw,
            Liquidity.TAKER,
            0,
            _walk(path, 0, 0),
            order.position.side,
            contract,
            execution,
            contracts=order.position.contracts,
        )
    if order.policy is ExitPolicy.SESSION_CLOSE:
        return _exit_fill(
            ExitReason.SESSION_CLOSE,
            None,
            order.terminal_price,
            Liquidity.TAKER,
            len(path) - 1,
            Walk(len(path), 0, (), -1),
            order.position.side,
            contract,
            execution,
            terminal_price=order.terminal_price,
            contracts=order.position.contracts,
        )
    if order.policy is ExitPolicy.LIMIT_LADDER:
        return _resolve_ladder(order, path, contract, execution)
    return _resolve_hold(order, path, contract, execution)


def execute_bar(
    intents: tuple[OrderIntent, ...],
    path: MinutePath,
    contract: ContractSpec,
    execution: ExecutionSpec,
) -> tuple[ExecEvent, ...]:
    """Price every intent against one bar's path, in the order they were handed over.

    When a bar carries both an exit and an entry, the entry may only fill from the
    minute after the exit, so the two never hold a position at the same time. An
    exit with no fill minute in this bar leaves no room for an entry.
    """
    events: list[ExecEvent] = []
    next_entry_minute = 0
    for intent in intents:
        if isinstance(intent, EnterOrder):
            outcomes = _resolve_entry(
                intent, path, contract, execution, first_minute=next_entry_minute
            )
            events.extend(outcomes)
            for outcome in outcomes:
                if isinstance(outcome, EntryFill):
                    stop = _watch_stop(outcome, path, contract, execution)
                    if stop is not None:
                        events.append(stop)
        else:
            exit_fill = _resolve_exit(intent, path, contract, execution)
            events.append(exit_fill)
            minute = exit_fill.walk.fill_minute
            next_entry_minute = minute + 1 if minute >= 0 else len(path)
    return tuple(events)
