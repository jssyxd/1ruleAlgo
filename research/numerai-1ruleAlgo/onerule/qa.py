"""Independent checks.

The two auditor scripts are executed as they ship, the roll ledger reports what
the data cannot evidence, and `audit_log` re-derives the hard rules from the event
log alone, so a rule violation shows up even if the engine is wrong. The auditor
shares no price rule with `execute.py`: it re-derives limits, rung prices, stop
precedence, the slippage sign and the fee from the logged rows.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .domain import (
    BOTH_SIDES,
    Bar,
    ContractSpec,
    EntryCapped,
    EntryExpired,
    EntryFilled,
    Event,
    ExitReason,
    FilterRejected,
    Levels,
    PositionExited,
    RungAttempt,
    RunHalted,
    Side,
)
from .execute import EntryPolicy, ExitPolicy, ExitReference
from .fees import Liquidity
from .filters import FilterRow
from .spec import RunSpec

BAR_AUDIT_SCRIPT = Path("/home/da/.agents/skills/intraday-data-quality-auditor/scripts/audit_bars.py")
ROLL_AUDIT_SCRIPT = Path("/home/da/.agents/skills/futures-roll-auditor/scripts/audit_rolls.py")


def run_bar_audit(
    csv_path: str | Path,
    expected_seconds: int,
    *,
    rows: int,
    script: Path = BAR_AUDIT_SCRIPT,
    out: str | Path | None = None,
) -> dict:
    """Run the intraday auditor and refuse a report that audited other rows.

    Both auditor scripts fall back to their built-in demo rows when the input CSV
    fails validation, and they still emit a row count. A report is only trusted
    when that count matches the frame we wrote.
    """
    command = [sys.executable, str(script), "--input", str(csv_path), "--expected-seconds", str(expected_seconds)]
    if out is not None:
        command += ["--out", str(out)]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"bar audit exited {completed.returncode}: {completed.stderr.strip()[:400]}")
    report = json.loads(Path(out).read_text() if out is not None else completed.stdout)
    audited = report.get("input_summary", {}).get("rows")
    if audited != rows:
        raise RuntimeError(f"bar audit ran on {audited} rows, expected {rows}")
    return report


def roll_ledger(bars: Sequence[Bar]) -> dict:
    """The source series carries no contract identifier, so no ledger can be evidenced."""
    return {
        "status": "insufficient-evidence",
        "reason": (
            "the series is a continuous contract with no contract identifier, so front and back "
            "prices cannot be paired on a date"
        ),
        "segments": sorted({bar.segment for bar in bars}),
        "required_fix": "supply per-contract bars with a contract column and a stated roll rule",
    }


def _fee(price: float, liquidity: Liquidity, spec: RunSpec) -> float:
    fees = spec.execution.fees
    rate = fees.maker_rate if liquidity is Liquidity.MAKER else fees.taker_rate
    per_contract = fees.maker_per_contract if liquidity is Liquidity.MAKER else fees.taker_per_contract
    return price * spec.contract.multiplier * rate + per_contract


def _slippage(liquidity: Liquidity, spec: RunSpec) -> float:
    execution = spec.execution
    ticks = execution.maker_slippage_ticks if liquidity is Liquidity.MAKER else execution.taker_slippage_ticks
    return ticks * spec.contract.tick


def _reaches_level(side: Side, level: float, high: float, low: float) -> bool:
    return high >= level if side is Side.LONG else low <= level


def _stop_reachable(side: Side, stop: float, high: float, low: float) -> bool:
    return low <= stop if side is Side.LONG else high >= stop


def _limit_reachable(order_side: Side, limit: float, high: float, low: float) -> bool:
    """A buy limit fills when the minute reaches it from above, a sell limit from below."""
    return low <= limit if order_side is Side.LONG else high >= limit


def _limit_liquidity(order_side: Side, limit: float, open_: float) -> Liquidity:
    """A limit the minute opened at or beyond was immediately marketable, so it is taker."""
    marketable = open_ <= limit if order_side is Side.LONG else open_ >= limit
    return Liquidity.TAKER if marketable else Liquidity.MAKER


def _median(values: Sequence[float]) -> float:
    """The middle value, computed here so the audit shares no helper with the engine."""
    ordered = sorted(values)
    count = len(ordered)
    if count % 2:
        return ordered[count // 2]
    return (ordered[count // 2 - 1] + ordered[count // 2]) / 2


def _row_sides(
    row: FilterRow,
    *,
    bar_start: datetime,
    bar_seconds: int,
    entries_used: int,
    sides_used: Mapping[Side, int],
    current_range: float | None,
    previous_ranges: Sequence[float],
) -> frozenset[Side]:
    """The sides one filter row permits, re-derived from the log. Empty means it refused.

    The auditor keeps its own copy of every predicate, so a filter the engine
    applies wrongly still shows up here.
    """
    params = row.params
    if row.name == "daily_entry_cap":
        return BOTH_SIDES if entries_used < int(params["max_entries"]) else frozenset()
    if row.name == "one_entry_per_side":
        limit = int(params["max_per_side"])
        return frozenset(side for side in BOTH_SIDES if sides_used.get(side, 0) < limit)
    if row.name == "entry_limit_offset_ticks":
        return BOTH_SIDES
    if row.name == "regular_session_only":
        zone = ZoneInfo(str(params.get("tz", "America/New_York")))
        start = bar_start.astimezone(zone)
        end = start + timedelta(seconds=bar_seconds)
        close_at = datetime.combine(
            start.date(), time.fromisoformat(str(params["close"])), tzinfo=zone
        )
        opens = time.fromisoformat(str(params["open"]))
        return BOTH_SIDES if start.time() >= opens and end <= close_at else frozenset()
    if row.name == "range_above_median":
        history = int(params["history"])
        if current_range is None or len(previous_ranges) < history:
            return frozenset()
        return BOTH_SIDES if current_range > _median(previous_ranges) else frozenset()
    raise ValueError(f"the auditor does not know filter {row.name}")


def _permitted_sides(
    spec: RunSpec,
    *,
    bar_start: datetime,
    entries_used: int,
    sides_used: Mapping[Side, int],
    current_range: float | None = None,
    previous_ranges: Sequence[float] = (),
    skip: Sequence[str] = (),
) -> frozenset[Side]:
    """Every row has to permit a side before the engine may trade it.

    `skip` names the rows an event does not carry the evidence for, so the audit
    states the gap instead of refusing on a missing input.
    """
    allowed = BOTH_SIDES
    for row in spec.filters:
        if row.name in skip:
            continue
        allowed &= _row_sides(
            row,
            bar_start=bar_start,
            bar_seconds=spec.bar_seconds,
            entries_used=entries_used,
            sides_used=sides_used,
            current_range=current_range,
            previous_ranges=previous_ranges,
        )
    return allowed


def _entry_reference(
    side: Side, levels: Levels, contract: ContractSpec, offset_ticks: int
) -> float:
    """The resting entry limit: the level moved `offset_ticks` ticks the trader's way."""
    level = levels.highest_high if side is Side.LONG else levels.lowest_low
    offset = offset_ticks * contract.tick
    return contract.round_to_tick(level - offset if side is Side.LONG else level + offset)


def _ladder_limit_fill(
    side: Side, limit: float, ohl: tuple[float, float, float, float], delay_ms: int
) -> tuple[float | None, bool]:
    """A limit rung's raw fill price, and whether it filled at the minute's open."""
    open_, high, low, _ = ohl
    reachable = low <= limit if side is Side.LONG else high >= limit
    if not reachable:
        return None, False
    raw = min(limit, open_) if side is Side.LONG else max(limit, open_)
    at_open = abs(raw - open_) <= 1e-9
    if at_open and delay_ms > 0:
        traded = low <= limit <= high
        return (limit, False) if traded else (None, False)
    return raw, at_open


def _entry_rung_price(
    rung: int,
    *,
    touch: int,
    first: int,
    rows: Sequence[tuple[float, float, float, float]],
    ladder_side: Side,
    reference: float,
    market_rung: int,
    contract: ContractSpec,
) -> tuple[float, float] | None:
    """The price a rung was derived from and the limit it rested at, None for the market rung."""
    if rung == market_rung:
        return None
    if rung == 0:
        return reference, reference
    index = touch + rung - first
    if not 0 <= index < len(rows):
        return None
    source = contract.round_to_tick(rows[index][3])
    return source, source + contract.tick if ladder_side is Side.LONG else source - contract.tick


def _audit_entry_rungs(
    bar_start: datetime,
    attempts: Sequence[RungAttempt],
    *,
    touch: int,
    first: int,
    rows: Sequence[tuple[float, float, float, float]],
    ladder_side: Side,
    reference: float,
    market_rung: int,
    contract: ContractSpec,
    problems: list[str],
    carry: bool = False,
) -> None:
    """Every logged entry rung must be the rung the log implies, at the price it implies.

    With a cancel delay the outgoing rung stays fillable against the next minute's
    open, so the log may repeat that rung one minute later.
    """
    previous: int | None = None
    for attempt in attempts:
        rung = attempt.rung
        minute = touch + 1 + rung + (1 if carry and previous == rung else 0)
        if attempt.minute != minute:
            problems.append(
                f"rung {rung} at {bar_start} is logged at minute {attempt.minute}, not {minute}"
            )
        previous = rung
        priced = _entry_rung_price(
            rung,
            touch=touch,
            first=first,
            rows=rows,
            ladder_side=ladder_side,
            reference=reference,
            market_rung=market_rung,
            contract=contract,
        )
        if priced is None:
            if rung == market_rung and (
                attempt.order != "market"
                or attempt.limit_price is not None
                or attempt.derived_from is not None
            ):
                problems.append(f"market rung {rung} at {bar_start} is logged as a limit rung")
            elif rung != market_rung:
                problems.append(f"rung {rung} at {bar_start} has no earlier minute to price from")
            continue
        source, limit = priced
        if attempt.order != "limit":
            problems.append(f"limit rung {rung} at {bar_start} is logged as {attempt.order}")
        if attempt.limit_price is None or abs(attempt.limit_price - limit) > 1e-9:
            problems.append(
                f"rung {rung} at {bar_start} rested at {attempt.limit_price}, not {limit}"
            )
        if attempt.derived_from is None or abs(attempt.derived_from - source) > 1e-9:
            problems.append(
                f"rung {rung} at {bar_start} was derived from {attempt.derived_from}, not {source}"
            )


def _audit_entry_ladder(
    event: EntryFilled, spec: RunSpec, permitted: frozenset[Side]
) -> tuple[list[str], float | None, Liquidity | None, tuple[float, float, float, float] | None]:
    """The entry ladder re-derived: rung minutes, rung prices, the competing stop and the fill.

    The fourth element is the row the gap-through rule belongs to, or None when the
    competing stop took the bar, because then no gap rule decided the side.
    """
    problems: list[str] = []
    execution, contract = spec.execution, spec.contract
    rows, first = event.walk.rows, event.walk.first_minute
    if not rows:
        return [f"ladder entry at {event.bar_start} carries no walk"], None, None, None
    market_rung = execution.entry_rungs - 1
    filled = event.rung
    # The walk starts at the minute that touched the ladder's own side. A stop entry taken by
    # the competing opposite level reports that level's minute as its touch minute, which is
    # later than where its walk starts.
    touch = first
    if filled is not None and event.touch_minute != touch:
        problems.append(
            f"ladder entry at {event.bar_start} does not start its walk at the touch minute"
        )
    if filled is None and event.touch_minute <= touch:
        problems.append(
            f"stop entry at {event.bar_start} names minute {event.touch_minute} inside its own walk"
        )
    ladder_side = event.side if filled is not None else (
        Side.SHORT if event.side is Side.LONG else Side.LONG
    )
    reference = _entry_reference(ladder_side, event.levels, contract, spec.offset_ticks)
    if event.reference_price is None or abs(event.reference_price - reference) > 1e-9:
        problems.append(
            f"ladder entry at {event.bar_start} rested at {event.reference_price}, not {reference}"
        )
    _audit_entry_rungs(
        event.bar_start,
        event.rungs,
        touch=touch,
        first=first,
        rows=rows,
        ladder_side=ladder_side,
        reference=reference,
        market_rung=market_rung,
        contract=contract,
        problems=problems,
        carry=execution.cancel_delay_ms > 0,
    )
    # the opposite side's breakout stop competes in every rung minute while that side is permitted.
    # It is that side's entry stop, so it fills when the price reaches its level from the other
    # side, which is the same test the engine uses to decide a touch.
    other = Side.SHORT if ladder_side is Side.LONG else Side.LONG
    other_price = event.levels.lowest_low if ladder_side is Side.LONG else event.levels.highest_high
    live = other in permitted
    for attempt in event.rungs:
        index = attempt.minute - first
        if not 0 <= index < len(rows):
            continue
        open_, high, low, _ = rows[index]
        if not (live and _reaches_level(other, other_price, high, low)):
            continue
        last = attempt is event.rungs[-1]
        if filled is not None:
            # a rung that filled at the open precedes the stop; one the price had to travel to loses
            if last and abs(event.raw_price - open_) <= 1e-9:
                continue
            problems.append(
                f"the opposite stop was reachable at minute {attempt.minute} of {event.bar_start} "
                f"but the ladder did not stop there"
            )
        elif not last:
            problems.append(
                f"the opposite stop was reachable at minute {attempt.minute} of {event.bar_start} "
                f"before the stop entry"
            )

    index = event.minute - first
    if not 0 <= index < len(rows):
        problems.append(f"ladder entry at {event.bar_start} filled outside its walk")
        return problems, None, None, None
    ohl = rows[index]
    carried = (
        execution.cancel_delay_ms > 0
        and len(event.rungs) >= 2
        and event.rungs[-1].rung == event.rungs[-2].rung
    )
    if filled is None:
        # the competing stop took the bar, so the fill is that side's stop price
        level = event.levels.highest_high if event.side is Side.LONG else event.levels.lowest_low
        expected_raw = max(level, ohl[0]) if event.side is Side.LONG else min(level, ohl[0])
        expected_liquidity = Liquidity.TAKER
        if not _reaches_level(event.side, level, ohl[1], ohl[2]):
            problems.append(f"stop entry at {event.bar_start} filled where its level was not reached")
        expected_minute = event.touch_minute
    elif filled == market_rung:
        delay = execution.taker_place_delay_ms
        expected_raw = (ohl[1] if ladder_side is Side.LONG else ohl[2]) if delay else ohl[0]
        expected_liquidity = Liquidity.TAKER
        expected_minute = touch + 1 + filled
    elif carried:
        # the outgoing rung was already live, so it fills at the open and no place delay applies
        expected_raw = ohl[0]
        expected_liquidity = Liquidity.TAKER
        expected_minute = touch + 2 + filled
    else:
        priced = _entry_rung_price(
            filled,
            touch=touch,
            first=first,
            rows=rows,
            ladder_side=ladder_side,
            reference=reference,
            market_rung=market_rung,
            contract=contract,
        )
        if priced is None:
            problems.append(f"rung {filled} at {event.bar_start} has no price to check the fill against")
            return problems, None, None, None
        _, limit = priced
        expected_raw, at_open = _ladder_limit_fill(
            ladder_side, limit, ohl, execution.maker_place_delay_ms
        )
        expected_liquidity = Liquidity.TAKER if at_open else Liquidity.MAKER
        if expected_raw is None:
            problems.append(f"rung {filled} at {event.bar_start} filled where its limit was not reachable")
            return problems, None, None, None
        expected_minute = touch + 1 + filled
    if event.minute != expected_minute:
        problems.append(
            f"ladder entry at {event.bar_start} filled at minute {event.minute}, not {expected_minute}"
        )
    gap_row = rows[0] if filled is not None else None
    return problems, expected_raw, expected_liquidity, gap_row


def _audit_fill_economics(event: EntryFilled, spec: RunSpec, problems: list[str]) -> None:
    """The slippage sign, the fee and the stop distance, checked the same way for every entry."""
    slip = _slippage(event.liquidity, spec)
    signed = event.raw_price + slip if event.side is Side.LONG else event.raw_price - slip
    if abs(event.price - signed) > 1e-9:
        problems.append(
            f"fill price {event.price} at {event.bar_start} is not {event.raw_price} adjusted for slippage"
        )
    expected_fee = event.contracts * _fee(event.price, event.liquidity, spec)
    if abs(event.fee_dollars - expected_fee) > 1e-9:
        problems.append(f"entry fee at {event.bar_start} does not match its price and liquidity")
    if event.stop_price is None:
        if spec.risk.has_stop:
            problems.append(f"entry at {event.bar_start} carries no stop where the rule has one")
    else:
        if spec.risk.stop == "atr":
            expected_stop = spec.risk.atr_multiple * (event.atr_points or 0.0)
        else:
            expected_stop = spec.contract.points_for(spec.config.risk_dollars)
        if abs(abs(event.price - event.stop_price) - expected_stop) > spec.contract.tick:
            problems.append(f"stop distance at {event.bar_start} is not {expected_stop} points")


def _audit_entry(event: EntryFilled, spec: RunSpec, permitted: frozenset[Side]) -> list[str]:
    problems: list[str] = []
    side = event.side
    level = event.levels.highest_high if side is Side.LONG else event.levels.lowest_low
    rows, first = event.walk.rows, event.walk.first_minute
    if not rows:
        return [f"entry at {event.bar_start} carries no walk"]
    if side not in permitted:
        problems.append(f"entry at {event.bar_start} took {side.value}, which no filter row permitted")

    if spec.execution.entry is EntryPolicy.ENTRY_LADDER:
        ladder_problems, expected_raw, expected_liquidity, gap_row = _audit_entry_ladder(
            event, spec, permitted
        )
        problems += ladder_problems
    elif spec.execution.entry is EntryPolicy.STOP_AT_LEVEL:
        for index, (_, high, low, _) in enumerate(rows[:-1]):
            if _reaches_level(side, level, high, low):
                problems.append(
                    f"entry at {event.bar_start} filled at minute {event.minute} although minute "
                    f"{first + index} already reached the level"
                )
        open_, high, low, _ = rows[-1]
        if not _reaches_level(side, level, high, low):
            problems.append(f"entry at {event.bar_start} without touching its level")
        expected_raw = max(level, open_) if side is Side.LONG else min(level, open_)
        expected_liquidity = Liquidity.TAKER
        gap_row = rows[-1]
    else:
        if first != event.touch_minute:
            problems.append(f"limit entry at {event.bar_start} does not start its walk at the touch minute")
        if event.minute == event.touch_minute:
            problems.append(
                f"limit entry at {event.bar_start} filled in its touch minute, which is never eligible"
            )
        _, touch_high, touch_low, _ = rows[0]
        if not _reaches_level(side, level, touch_high, touch_low):
            problems.append(f"limit entry at {event.bar_start} touches a level its touch minute never reached")
        limit = _entry_reference(side, event.levels, spec.contract, spec.offset_ticks)
        for index, (_, high, low, _) in enumerate(rows[1:-1], start=1):
            if _limit_reachable(side, limit, high, low):
                problems.append(
                    f"entry limit at {event.bar_start} was reachable at minute {first + index} "
                    f"but filled later"
                )
        open_, high, low, _ = rows[-1]
        if not _limit_reachable(side, limit, high, low):
            problems.append(f"limit entry at {event.bar_start} filled where the limit was not reachable")
        expected_raw = min(limit, open_) if side is Side.LONG else max(limit, open_)
        expected_liquidity = _limit_liquidity(side, limit, open_)
        gap_row = rows[0]

    if expected_liquidity is not None and event.liquidity is not expected_liquidity:
        problems.append(f"entry at {event.bar_start} was charged the wrong liquidity")
    if expected_raw is not None and abs(event.raw_price - expected_raw) > 1e-9:
        problems.append(
            f"entry at {event.bar_start} is priced {event.raw_price}, not {expected_raw}"
        )
    if gap_row is not None:
        _audit_gap_side(event, gap_row, problems)
    _audit_fill_economics(event, spec, problems)
    return problems


def _audit_gap_side(
    event: EntryFilled, row: tuple[float, float, float, float], problems: list[str]
) -> None:
    """When a row reaches both levels, the open decides which side filled first."""
    open_, high, low, _ = row
    levels = event.levels
    if not (high >= levels.highest_high and low <= levels.lowest_low):
        return
    if open_ >= levels.highest_high and event.side is not Side.LONG:
        problems.append(
            f"entry at {event.bar_start} took {event.side.value} although the open gapped "
            f"through the highest high"
        )
    if open_ <= levels.lowest_low and event.side is not Side.SHORT:
        problems.append(
            f"entry at {event.bar_start} took {event.side.value} although the open gapped "
            f"through the lowest low"
        )


def _audit_expiry(
    event: EntryExpired, spec: RunSpec, permitted: frozenset[Side]
) -> list[str]:
    """An expired entry rests at its limit and nothing in its walk could have filled it."""
    problems: list[str] = []
    side = event.side
    level = event.levels.highest_high if side is Side.LONG else event.levels.lowest_low
    reference = _entry_reference(side, event.levels, spec.contract, spec.offset_ticks)
    if abs(event.limit_price - reference) > 1e-9:
        problems.append(
            f"expired entry at {event.bar_start} rested at {event.limit_price}, not {reference}"
        )
    if side not in permitted:
        problems.append(f"expired entry at {event.bar_start} took {side.value}, which no filter row permitted")
    rows, first = event.walk.rows, event.walk.first_minute
    if not rows or first != event.touch_minute:
        return problems + [f"expired entry at {event.bar_start} does not record its touch minute"]
    _, touch_high, touch_low, _ = rows[0]
    if not _reaches_level(side, level, touch_high, touch_low):
        problems.append(f"expired entry at {event.bar_start} never touched its level")

    if spec.execution.entry is EntryPolicy.ENTRY_LADDER:
        market_rung = spec.execution.entry_rungs - 1
        _audit_entry_rungs(
            event.bar_start,
            event.rungs,
            touch=event.touch_minute,
            first=first,
            rows=rows,
            ladder_side=side,
            reference=reference,
            market_rung=market_rung,
            contract=spec.contract,
            problems=problems,
            carry=spec.execution.cancel_delay_ms > 0,
        )
        other = Side.SHORT if side is Side.LONG else Side.LONG
        other_price = event.levels.lowest_low if side is Side.LONG else event.levels.highest_high
        for attempt in event.rungs:
            index = attempt.minute - first
            if not 0 <= index < len(rows):
                continue
            ohl = rows[index]
            if attempt.filled:
                problems.append(f"expired entry at {event.bar_start} logged a filled rung")
            priced = _entry_rung_price(
                attempt.rung,
                touch=event.touch_minute,
                first=first,
                rows=rows,
                ladder_side=side,
                reference=reference,
                market_rung=market_rung,
                contract=spec.contract,
            )
            if priced is not None:
                raw, _ = _ladder_limit_fill(
                    side, priced[1], ohl, spec.execution.maker_place_delay_ms
                )
                if raw is not None:
                    problems.append(
                        f"rung {attempt.rung} at {event.bar_start} was fillable but the ladder expired"
                    )
            if other in permitted and _reaches_level(other, other_price, ohl[1], ohl[2]):
                problems.append(
                    f"the opposite stop was reachable at minute {attempt.minute} of {event.bar_start} "
                    f"but the ladder expired"
                )
    else:
        for index, (_, high, low, _) in enumerate(rows[1:], start=1):
            if _limit_reachable(side, reference, high, low):
                problems.append(
                    f"entry limit at {event.bar_start} was reachable at minute {first + index} "
                    f"but the order expired"
                )
    if spec.execution.entry is EntryPolicy.ENTRY_LADDER:
        market_minute = event.touch_minute + 1 + spec.execution.entry_rungs - 1
        if market_minute < first + len(rows):
            problems.append(
                f"expired entry at {event.bar_start} still had a market rung at minute {market_minute}"
            )
    if event.walk.fill_minute != -1:
        problems.append(
            f"expired entry at {event.bar_start} reports fill minute {event.walk.fill_minute}, not -1"
        )
    return problems


def _audit_capped(
    event: EntryCapped, permitted: frozenset[Side], spec: RunSpec
) -> list[str]:
    """A capped touch is on a side the filters barred, and it filled nothing.

    A permitted side may still have touched later in the same bar, as long as its own
    order expired, so `audit_log` checks that no fill shares the bar.
    """
    problems: list[str] = []
    side = event.side
    if side in permitted:
        problems.append(f"capped touch at {event.bar_start} is on a side the filters permitted")
    rows, first = event.walk.rows, event.walk.first_minute
    if not rows:
        return problems + [f"capped touch at {event.bar_start} carries no walk"]
    level = event.levels.highest_high if side is Side.LONG else event.levels.lowest_low
    index = event.minute - first
    if not 0 <= index < len(rows) or not _reaches_level(
        side, level, rows[index][1], rows[index][2]
    ):
        problems.append(
            f"capped touch at {event.bar_start} never reached its level at minute {event.minute}"
        )
    if event.walk.fill_minute != -1:
        problems.append(f"capped touch at {event.bar_start} reports a fill minute")
    return problems


def _rung_limits(
    event: PositionExited, entry: EntryFilled, spec: RunSpec
) -> tuple[dict[int, float], dict[int, float]]:
    """The rung limits and the prices they were derived from, re-derived from the log.

    Rung 0 rests at the reference, rung `k >= 1` rests one tick worse than the previous
    minute's close, and the last rung is a market order, so it has no limit here.
    """
    reference = spec.execution.exit_reference
    if reference is ExitReference.ENTRY_PRICE:
        source = entry.price
    elif reference is ExitReference.FILL_BAR_CLOSE:
        source = entry.bar_close
    else:
        source = event.walk.rows[0][0]
    contract = spec.contract
    limits = {0: contract.round_to_tick(source)}
    sources = {0: source}
    for rung in range(1, spec.execution.exit_rungs - 1):
        index = rung - 1
        if index >= len(event.walk.rows):
            break
        mid = contract.round_to_tick(event.walk.rows[index][3])
        limits[rung] = mid - contract.tick if entry.side is Side.LONG else mid + contract.tick
        sources[rung] = mid
    return limits, sources


def _marketable_at_open(order_side: Side, limit: float, open_: float, delay_ms: int) -> bool:
    """A rung placed at this minute's boundary is not live at its open while its place delay runs."""
    if delay_ms > 0:
        return False
    return open_ <= limit if order_side is Side.LONG else open_ >= limit


def _audit_rungs(
    event: PositionExited,
    limits: Mapping[int, float],
    sources: Mapping[int, float],
    problems: list[str],
    *,
    carry: bool = False,
    market_rung: int = 2,
) -> None:
    """Every logged rung attempt must be the rung the log implies, at the price it implies.

    With a cancel delay the outgoing rung stays fillable against the next minute's
    open, so the log may repeat that rung one minute later.
    """
    previous: int | None = None
    for attempt in event.rungs:
        rung = attempt.rung
        minute = rung + 1 if carry and previous == rung else rung
        if attempt.minute != minute:
            problems.append(f"rung {rung} at {event.bar_start} is logged at minute {attempt.minute}")
        previous = rung
        if rung == market_rung:
            if attempt.order != "market" or attempt.limit_price is not None or attempt.derived_from is not None:
                problems.append(f"market rung {rung} at {event.bar_start} is logged as a limit rung")
            continue
        if rung not in limits:
            problems.append(f"rung {rung} at {event.bar_start} is not a limit rung")
            continue
        if attempt.order != "limit":
            problems.append(f"limit rung {rung} at {event.bar_start} is logged as {attempt.order}")
        if abs(attempt.limit_price - limits[rung]) > 1e-9:
            problems.append(
                f"rung {rung} at {event.bar_start} rested at {attempt.limit_price}, not {limits[rung]}"
            )
        if abs(attempt.derived_from - sources[rung]) > 1e-9:
            problems.append(
                f"rung {rung} at {event.bar_start} was derived from {attempt.derived_from}, "
                f"not {sources[rung]}"
            )


def _audit_exit(event: PositionExited, entry: EntryFilled, spec: RunSpec) -> list[str]:
    problems: list[str] = []
    side, stop, walk = entry.side, entry.stop_price, event.walk
    in_fill_bar = event.bar_start == entry.bar_start
    expected_liquidity = Liquidity.TAKER

    if event.reason is ExitReason.SESSION_CLOSE:
        if abs(event.raw_price - entry.bar_close) > 1e-9:
            problems.append(
                f"session-close exit at {event.bar_start} is priced {event.raw_price}, "
                f"not the fill bar's close {entry.bar_close}"
            )
        if event.price_bar_start != entry.bar_start:
            problems.append(
                f"session-close exit at {event.bar_start} is priced from a bar other than the fill bar"
            )
    else:
        if not in_fill_bar and event.bar_start - entry.bar_start != timedelta(seconds=spec.bar_seconds):
            problems.append(
                f"exit at {event.bar_start} is not in the bar after the fill bar {entry.bar_start}"
            )
        if not walk.rows:
            problems.append(f"exit at {event.bar_start} carries no walk")
            return problems
        if in_fill_bar and walk.first_minute != entry.minute:
            problems.append(
                f"stop exit at {event.bar_start} starts its walk at minute {walk.first_minute}, "
                f"not the fill minute {entry.minute}"
            )
        for index, (_, high, low, _) in enumerate(walk.rows[:-1]):
            if stop is not None and _stop_reachable(side, stop, high, low):
                problems.append(
                    f"stop reachable at minute {walk.first_minute + index} of {event.bar_start} "
                    f"but the exit came later"
                )
        _, high, low, _ = walk.rows[-1]
        reached = stop is not None and _stop_reachable(side, stop, high, low)

        if event.reason is ExitReason.NEXT_BAR_OPEN:
            if walk.fill_minute != 0 or len(walk.rows) != 1:
                problems.append(f"next-bar exit at {event.bar_start} did not end at minute 0's open")
            if abs(walk.rows[0][0] - event.raw_price) > 1e-9:
                problems.append(f"next-bar exit at {event.bar_start} is not priced at that bar's open")
        elif event.reason is ExitReason.PROTECTIVE_STOP:
            if not reached:
                problems.append(f"stop exit at {event.bar_start} where the stop was not reachable")
            open_ = walk.rows[-1][0]
            at_stop = abs(event.raw_price - stop) <= 1e-9
            gapped = (
                open_ < stop and abs(event.raw_price - open_) <= 1e-9
                if side is Side.LONG
                else open_ > stop and abs(event.raw_price - open_) <= 1e-9
            )
            if in_fill_bar and walk.fill_minute == entry.minute:
                if not at_stop:
                    problems.append(
                        f"stop exit at {event.bar_start} in the fill minute is priced "
                        f"{event.raw_price}, not the stop {stop}"
                    )
            elif not (at_stop or gapped):
                problems.append(
                    f"stop exit at {event.bar_start} is priced {event.raw_price}, which is "
                    f"neither the stop {stop} nor a gapped open"
                )
            if spec.execution.exit is ExitPolicy.LIMIT_LADDER and not in_fill_bar:
                ladder_problems, _ = _audit_ladder(event, entry, spec, reached)
                problems += ladder_problems
        else:
            if event.reason is ExitReason.NEXT_BAR_CLOSE:
                if abs(event.raw_price - event.terminal_price) > 1e-9:
                    problems.append(
                        f"next-close exit at {event.bar_start} is priced {event.raw_price}, "
                        f"not its terminal price {event.terminal_price}"
                    )
                if abs(event.terminal_price - walk.rows[-1][3]) > 1e-9:
                    problems.append(
                        f"next-close exit at {event.bar_start} uses terminal price "
                        f"{event.terminal_price}, not the bar's close {walk.rows[-1][3]}"
                    )
            ladder_problems, expected_liquidity = _audit_ladder(event, entry, spec, reached)
            problems += ladder_problems

    if event.liquidity is not expected_liquidity:
        problems.append(
            f"exit at {event.bar_start} was charged {event.liquidity.value}, "
            f"expected {expected_liquidity.value}"
        )
    slip = _slippage(expected_liquidity, spec)
    signed = event.raw_price - slip if side is Side.LONG else event.raw_price + slip
    if abs(event.price - signed) > 1e-9:
        problems.append(
            f"exit price {event.price} at {event.bar_start} is not {event.raw_price} adjusted"
        )
    if abs(event.fee_dollars - entry.contracts * _fee(event.price, expected_liquidity, spec)) > 1e-9:
        problems.append(f"exit fee at {event.bar_start} does not match its price and liquidity")
    return problems


def _stop_at_fill(event: PositionExited, walk: Walk) -> str:
    return (
        f"stop reachable at minute {walk.fill_minute} of {event.bar_start} but the exit "
        f"was {event.reason.value}"
    )


def _audit_ladder(
    event: PositionExited,
    entry: EntryFilled,
    spec: RunSpec,
    stop_reached_at_fill: bool,
) -> tuple[list[str], Liquidity]:
    problems: list[str] = []
    side, walk = entry.side, event.walk
    if event.reason is ExitReason.NEXT_BAR_CLOSE and len(walk.rows) != walk.path_minutes:
        problems.append("a next-close exit must walk the whole bar, or the stop cannot be shown live")
    if spec.execution.exit is not ExitPolicy.LIMIT_LADDER:
        if stop_reached_at_fill:
            problems.append(_stop_at_fill(event, walk))
        return problems, Liquidity.TAKER

    limits, sources = _rung_limits(event, entry, spec)
    market_rung = spec.execution.exit_rungs - 1
    order_side = Side.SHORT if side is Side.LONG else Side.LONG
    if walk.first_minute != 0:
        problems.append(f"ladder exit at {event.bar_start} does not start its walk at minute 0")
    if abs(event.reference_price - limits[0]) > 1e-9:
        problems.append(
            f"rung 0 at {event.bar_start} rests at {event.reference_price}, not {limits[0]}"
        )
    if event.reason is ExitReason.LADDER_RUNG and walk.fill_minute != event.minute:
        problems.append(
            f"ladder exit at {event.bar_start} names minute {event.minute} but its walk ends at "
            f"{walk.fill_minute}"
        )
    for index, row in enumerate(walk.rows):
        minute = walk.first_minute + index
        if minute not in limits:
            continue
        open_, high, low, _ = row
        fillable = (
            _ladder_limit_fill(
                order_side, limits[minute], row, spec.execution.maker_place_delay_ms
            )[0]
            is not None
        )
        if event.reason is ExitReason.NEXT_BAR_CLOSE:
            if fillable:
                problems.append(
                    f"rung {minute} was fillable at minute {minute} but the ladder degraded to the close"
                )
        elif minute < walk.fill_minute:
            if fillable:
                problems.append(
                    f"rung {minute} was fillable at minute {minute} but the ladder filled later"
                )
        elif minute == event.minute:
            if event.reason is ExitReason.PROTECTIVE_STOP:
                if _marketable_at_open(
                    order_side, limits[minute], open_, spec.execution.maker_place_delay_ms
                ):
                    problems.append(
                        f"rung {minute} was marketable at minute {minute}'s open, so it should have "
                        f"filled before the stop"
                    )
            elif event.reason is ExitReason.LADDER_RUNG and not fillable:
                problems.append(
                    f"rung {minute} at {event.bar_start} filled where its limit was not reachable"
                )
    _audit_rungs(
        event,
        limits,
        sources,
        problems,
        carry=spec.execution.cancel_delay_ms > 0,
        market_rung=market_rung,
    )

    if event.reason is ExitReason.NEXT_BAR_CLOSE:
        if stop_reached_at_fill:
            problems.append(_stop_at_fill(event, walk))
        if len(walk.rows) >= market_rung + 1:
            problems.append(
                f"ladder at {event.bar_start} degraded to the bar's close although minute "
                f"{market_rung} could have taken a market rung"
            )
        if any(attempt.filled for attempt in event.rungs):
            problems.append(f"degraded ladder at {event.bar_start} logged a filled rung")
        return problems, Liquidity.TAKER

    if event.reason is ExitReason.PROTECTIVE_STOP:
        logged = [attempt.rung for attempt in event.rungs]
        if logged != list(range(len(logged))):
            problems.append(f"stop exit at {event.bar_start} logged rungs {logged}")
        elif any(attempt.filled for attempt in event.rungs):
            problems.append(f"stop exit at {event.bar_start} logged a filled rung")
        return problems, Liquidity.TAKER

    rung = event.rung
    if rung not in range(spec.execution.exit_rungs):
        problems.append(f"ladder exit at {event.bar_start} names rung {rung}")
        return problems, Liquidity.TAKER
    open_ = walk.rows[-1][0]
    if stop_reached_at_fill:
        marketable = rung == market_rung or _marketable_at_open(
            order_side, limits[rung], open_, spec.execution.maker_place_delay_ms
        )
        if not marketable:
            problems.append(_stop_at_fill(event, walk))
    if rung == market_rung:
        # a market rung whose place delay is running loses the open and pays the adverse extreme
        delay = spec.execution.taker_place_delay_ms
        high, low = walk.rows[-1][1], walk.rows[-1][2]
        expected_raw = (high if order_side is Side.LONG else low) if delay else open_
        expected_liquidity = Liquidity.TAKER
    else:
        expected_raw, at_open = _ladder_limit_fill(
            order_side, limits[rung], walk.rows[-1], spec.execution.maker_place_delay_ms
        )
        expected_liquidity = Liquidity.TAKER if at_open else Liquidity.MAKER
        if expected_raw is None:
            problems.append(
                f"rung {rung} at {event.bar_start} filled where its limit was not reachable"
            )
            return problems, Liquidity.TAKER
    if abs(event.raw_price - expected_raw) > 1e-9:
        problems.append(f"rung {rung} priced {event.raw_price}, not {expected_raw}")
    logged = [attempt.rung for attempt in event.rungs]
    carried = (
        spec.execution.cancel_delay_ms > 0
        and len(logged) >= 2
        and logged[-1] == logged[-2]
    )
    expected_logged = list(range(rung + 1)) + ([rung] if carried else [])
    if logged != expected_logged:
        problems.append(
            f"ladder exit at {event.bar_start} logged rungs {logged}, not {expected_logged}"
        )
    elif [attempt.filled for attempt in event.rungs] != [False] * (len(logged) - 1) + [True]:
        problems.append(f"ladder exit at {event.bar_start} logged a rung filled before the last")
    return problems, expected_liquidity


def audit_log(events: Iterable[Event], spec: RunSpec) -> tuple[str, ...]:
    """Re-derive the hard rules from the event log alone. Empty means no violation found."""
    problems: list[str] = []
    open_entry: EntryFilled | None = None
    entries_by_date: dict[date, int] = {}
    sides_by_date: dict[date, dict[Side, int]] = {}
    capped_bars: set[datetime] = set()
    exited_bars: set[datetime] = set()
    prior_exit_minute: dict[datetime, int] = {}

    for event in events:
        if isinstance(event, EntryFilled):
            if open_entry is not None:
                problems.append(f"two positions at once: {open_entry.bar_start} and {event.bar_start}")
            if event.bar_start in capped_bars:
                problems.append(
                    f"entry at {event.bar_start} filled in a bar that also logged a barred touch"
                )
            if event.bar_start in exited_bars and not spec.config.allow_entry_in_exit_bar:
                problems.append(f"entry at {event.bar_start} in a bar that also closed a position")
            prior_minute = prior_exit_minute.get(event.bar_start)
            if prior_minute is not None and event.minute <= prior_minute:
                problems.append(
                    f"entry at {event.bar_start} filled at minute {event.minute}, not after the "
                    f"exit minute {prior_minute} of the position it shared the bar with"
                )
            before = entries_by_date.get(event.trade_date, 0)
            sides_before = sides_by_date.get(event.trade_date, {})
            permitted = _permitted_sides(
                spec,
                bar_start=event.bar_start,
                entries_used=before,
                sides_used=sides_before,
                current_range=event.current_range,
                previous_ranges=event.previous_ranges,
            )
            entries_by_date[event.trade_date] = before + 1
            used = entries_by_date[event.trade_date]
            sides_by_date[event.trade_date] = {
                **sides_before,
                event.side: sides_before.get(event.side, 0) + 1,
            }
            if used > spec.max_entries:
                problems.append(f"{used} entries on {event.trade_date}")
            if event.entries_used != used:
                problems.append(f"entries_used {event.entries_used} disagrees with {used} on {event.trade_date}")
            if event.levels.last_bar_start >= event.bar_start:
                problems.append(
                    f"levels at {event.bar_start} include a bar that is not earlier: "
                    f"{event.levels.last_bar_start}"
                )
            if spec.calendar.is_final_bar_of_session(event.bar_start, spec.bar_seconds):
                problems.append(f"entry at {event.bar_start} in the final bar of its session")
            problems += _audit_entry(event, spec, permitted)
            open_entry = event
        elif isinstance(event, EntryExpired):
            if open_entry is not None:
                problems.append(f"entry limit at {event.bar_start} expired while a position was open")
            # an expiry opens nothing, so the volatility row's verdict has no effect and the
            # event does not log the range evidence it would need
            permitted = _permitted_sides(
                spec,
                bar_start=event.bar_start,
                entries_used=entries_by_date.get(event.trade_date, 0),
                sides_used=sides_by_date.get(event.trade_date, {}),
                skip=("range_above_median",),
            )
            problems += _audit_expiry(event, spec, permitted)
        elif isinstance(event, EntryCapped):
            if open_entry is not None:
                problems.append(f"capped touch at {event.bar_start} while a position was open")
            permitted = _permitted_sides(
                spec,
                bar_start=event.bar_start,
                entries_used=entries_by_date.get(event.trade_date, 0),
                sides_used=sides_by_date.get(event.trade_date, {}),
                skip=("range_above_median",),
            )
            problems += _audit_capped(event, permitted, spec)
            capped_bars.add(event.bar_start)
        elif isinstance(event, FilterRejected):
            row = next(
                (
                    row
                    for row in spec.filters
                    if row.name == event.name and dict(row.params) == dict(event.params)
                ),
                None,
            )
            if row is None:
                problems.append(
                    f"rejection at {event.bar_start} names a row this run does not carry: {event.name}"
                )
                continue
            known_entries = entries_by_date.get(event.trade_date, 0)
            if event.entries_used != known_entries:
                problems.append(
                    f"rejection at {event.bar_start} read {event.entries_used} entries, not {known_entries}"
                )
            logged_sides = {side: event.sides_used.get(side, 0) for side in BOTH_SIDES}
            known_sides = {
                side: sides_by_date.get(event.trade_date, {}).get(side, 0) for side in BOTH_SIDES
            }
            if logged_sides != known_sides:
                problems.append(
                    f"rejection at {event.bar_start} read sides {logged_sides}, not {known_sides}"
                )
            if _row_sides(
                row,
                bar_start=event.bar_start,
                bar_seconds=spec.bar_seconds,
                entries_used=event.entries_used,
                sides_used=event.sides_used,
                current_range=event.current_range,
                previous_ranges=event.previous_ranges,
            ):
                problems.append(
                    f"filter {event.name} refused {event.bar_start} although it permits it"
                )
        elif isinstance(event, PositionExited):
            if open_entry is None:
                problems.append(f"exit at {event.bar_start} with no open entry")
                continue
            problems += _audit_exit(event, open_entry, spec)
            exited_bars.add(event.bar_start)
            if open_entry is not None and event.bar_start != open_entry.bar_start:
                prior_exit_minute[event.bar_start] = event.walk.fill_minute
            open_entry = None
        elif isinstance(event, RunHalted):
            problems.append(f"run halted at {event.bar_start}: {event.detail}")

    if open_entry is not None:
        problems.append(f"entry at {open_entry.bar_start} never exited")
    return tuple(problems)
