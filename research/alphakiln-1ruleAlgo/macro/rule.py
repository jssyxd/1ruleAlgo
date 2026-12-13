"""The spec's one-rule-one-bar fills, vectorised: no engine, no bar loop, no friction.

Run:  python3 -m macro.verify_equivalence --series ES EMD YM QQQ SPY

`audit/one_bar_audit.py` is the reference implementation of `strategy/one_rule_one_bar.md`;
this module computes the same trades with numpy over whole arrays. Friction is zero by
construction: no commission, no slippage, no funding, every order fills, no capacity cap.
Rule parameters come from `nautilus.rule`; this module writes none of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

from nautilus.rule import (
    DAY_BOUNDARY_TZ,
    EQUITY_DAY_BOUNDARY_HOUR,
    LOOKBACK,
    MAX_ENTRIES_PER_DAY,
    STOP_DOLLARS,
    day_boundary_hour_for,
)
from nautilus.series import SeriesSpec

NS_PER_MINUTE = 60_000_000_000
NS_PER_HOUR = 3_600_000_000_000
NS_PER_DAY = 86_400_000_000_000
DAYS_PER_YEAR = 365.25
# Spec section 2.3: the three stop assumptions a 30-minute bar can support.
STOP_MODES = ("close_confirmed", "adverse_extreme", "none")
SIDE_LONG = 1
SIDE_SHORT = -1
# Spec section 2: one contract, no compounding, no position sizing.
CONTRACTS = 1
# The five datalake series are futures and equities, so the audit's 252-day convention applies.
ANNUALISATION = float(np.sqrt(252.0))


@dataclass(frozen=True)
class DayBoundary:
    """Where the trading day rolls: a wall-clock hour in an IANA zone."""

    tz: str = DAY_BOUNDARY_TZ
    hour: int = EQUITY_DAY_BOUNDARY_HOUR


@dataclass(frozen=True)
class RuleConfig:
    """Everything the rule needs that is not a price array."""

    lookback: int = LOOKBACK
    max_entries_per_day: int = MAX_ENTRIES_PER_DAY
    stop_dollars: float = STOP_DOLLARS
    dollars_per_point: float = 1.0
    stop_mode: str = "close_confirmed"
    day_boundary: DayBoundary = DayBoundary()


@dataclass(frozen=True)
class Trades:
    """One row per trade, as parallel arrays in bar order."""

    entry_bar: np.ndarray  # int64 index of the entry bar
    exit_bar: np.ndarray  # int64 index of the exit bar, always entry_bar + 1
    side: np.ndarray  # int8, SIDE_LONG or SIDE_SHORT
    entry_px: np.ndarray
    exit_px: np.ndarray
    stop_hit: np.ndarray  # bool
    session: np.ndarray  # int64 trading-day id of the entry bar

    def __len__(self) -> int:
        return len(self.entry_bar)

    @property
    def points(self) -> np.ndarray:
        return (self.exit_px - self.entry_px) * self.side


def config_for(spec: SeriesSpec, stop_mode: str = "close_confirmed") -> RuleConfig:
    """Bind the rule to one series' economics; every rule value still comes from nautilus.rule."""
    assert stop_mode in STOP_MODES, f"{spec.key}: stop_mode {stop_mode!r} is not one of {STOP_MODES}"
    return RuleConfig(
        stop_dollars=spec.stop_dollars,
        dollars_per_point=spec.dollars_per_point,
        stop_mode=stop_mode,
        day_boundary=DayBoundary(tz=spec.day_boundary_tz, hour=day_boundary_hour_for(spec.instrument_kind)),
    )


def _offset_ns(moment_ns: int, zone: ZoneInfo) -> int:
    moment = datetime.fromtimestamp(moment_ns // 1_000_000_000, tz=timezone.utc).astimezone(zone)
    offset = moment.utcoffset()
    assert offset is not None, f"{zone.key} has no UTC offset at {moment_ns} ns"
    return int(offset.total_seconds()) * 1_000_000_000


def _offset_steps(ts_ns: np.ndarray, tz: str) -> tuple[np.ndarray, np.ndarray]:
    """Breakpoints and values of the zone's UTC-offset step function over the frame's span.

    A zone's offset is piecewise constant, so it is enough to sample it once per UTC day and
    bisect the few days where it changes. That keeps the conversion vectorised without paying
    one `datetime` call per bar.
    """
    zone = ZoneInfo(tz)
    start = int(ts_ns.min()) // NS_PER_DAY * NS_PER_DAY
    stop = int(ts_ns.max()) // NS_PER_DAY * NS_PER_DAY + NS_PER_DAY
    days = np.arange(start, stop, NS_PER_DAY, dtype=np.int64)
    offsets = np.array([_offset_ns(int(day), zone) for day in days], dtype=np.int64)
    breakpoints = [start]
    values = [int(offsets[0])]
    for index in np.flatnonzero(np.diff(offsets)):
        low, high = int(days[index]), int(days[index + 1])
        # Invariant: offset(low) == offsets[index] and offset(high) == offsets[index + 1].
        while high - low > NS_PER_MINUTE:
            middle = low + (high - low) // NS_PER_MINUTE // 2 * NS_PER_MINUTE
            if middle <= low or middle >= high:
                break
            if _offset_ns(middle, zone) == offsets[index]:
                low = middle
            else:
                high = middle
        breakpoints.append(high)
        values.append(int(offsets[index + 1]))
    return np.array(breakpoints, dtype=np.int64), np.array(values, dtype=np.int64)


def session_ids(ts_ns: np.ndarray, boundary: DayBoundary) -> np.ndarray:
    """Trading-day id per bar: the local date of `ts - boundary.hour` hours, as an integer."""
    breakpoints, values = _offset_steps(ts_ns, boundary.tz)
    wall = ts_ns + values[np.searchsorted(breakpoints, ts_ns, side="right") - 1]
    return (wall - boundary.hour * NS_PER_HOUR) // NS_PER_DAY


def completed_extremes(high: np.ndarray, low: np.ndarray, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    """Highest high and lowest low of the `lookback` bars that close before bar `lookback + i`."""
    windows_high = np.lib.stride_tricks.sliding_window_view(high, lookback)
    windows_low = np.lib.stride_tricks.sliding_window_view(low, lookback)
    return windows_high.max(axis=1), windows_low.min(axis=1)


def simulate(
    ts_ns: np.ndarray,
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    config: RuleConfig,
    *,
    eligible: np.ndarray | None = None,
    levels: tuple[np.ndarray, np.ndarray] | None = None,
) -> Trades:
    """Every trade the spec produces on these bars, in bar order.

    The levels for bar `t` come from bars `t - lookback .. t - 1` only, so no unclosed bar ever
    contributes to a signal. Bar `t` then triggers on its own high or low and exits at
    `open[t + 1]`, exactly as `strategy/one_rule_one_bar.md` section 2 specifies.

    `eligible` is an optional per-bar mask that removes signal bars *before* the daily cap is
    applied, so a filtered-out bar does not consume one of the day's `max_entries_per_day`
    entries. `levels` replaces the completed-bar extremes with caller-supplied per-bar levels;
    `macro.ablation` passes the factor library's own levels through it. Both default to `None`,
    which is the behaviour `macro.verify_equivalence` proves against `audit/one_bar_audit.py`.
    """
    lookback = config.lookback
    empty = np.empty(0, dtype=np.int64)
    if len(open_) <= lookback + 1:
        return Trades(empty, empty, empty.astype(np.int8), np.empty(0), np.empty(0), np.empty(0, bool), empty)
    # The last bar has no next open to exit at, so it can never enter.
    bar = np.arange(lookback, len(open_) - 1)
    if levels is None:
        highest, lowest = completed_extremes(high, low, lookback)
        level_high = highest[bar - lookback]
        level_low = lowest[bar - lookback]
    else:
        level_high, level_low = levels[0][bar], levels[1][bar]
    bar_open, bar_high, bar_low, bar_close = open_[bar], high[bar], low[bar], close[bar]

    long_hit = bar_high >= level_high
    short_hit = bar_low <= level_low
    hit = long_hit | short_hit
    both = long_hit & short_hit
    long_first = np.where(both, np.abs(bar_open - level_high) <= np.abs(bar_open - level_low), long_hit)
    entry = np.where(long_first, np.maximum(bar_open, level_high), np.minimum(bar_open, level_low))
    exit_px = open_[bar + 1].copy()
    stop_hit = np.zeros(len(bar), dtype=bool)

    if config.stop_mode != "none":
        stop_points = config.stop_dollars / config.dollars_per_point
        beyond = np.where(long_first, bar_low <= entry - stop_points, bar_high >= entry + stop_points)
        confirmed = np.where(long_first, bar_close <= entry - stop_points, bar_close >= entry + stop_points)
        stop_hit = beyond if config.stop_mode == "adverse_extreme" else beyond & confirmed
        exit_px = np.where(stop_hit, np.where(long_first, entry - stop_points, entry + stop_points), exit_px)

    session = session_ids(ts_ns, config.day_boundary)[bar]
    assert np.all(np.diff(session) >= 0), "bars are not sorted by ts_event, so session ids are not monotonic"
    if eligible is not None:
        hit = hit & eligible[bar]
    # The cap is per trading day and entries do not depend on each other, so the trades are the
    # first `max_entries_per_day` hit bars of each session.
    candidate = np.flatnonzero(hit)
    candidate_session = session[candidate]
    rank = np.arange(len(candidate)) - np.searchsorted(candidate_session, candidate_session, side="left")
    kept = candidate[rank < config.max_entries_per_day]

    entry_bar = bar[kept]
    return Trades(
        entry_bar=entry_bar,
        exit_bar=entry_bar + 1,
        side=np.where(long_first[kept], SIDE_LONG, SIDE_SHORT).astype(np.int8),
        entry_px=entry[kept],
        exit_px=exit_px[kept],
        stop_hit=stop_hit[kept],
        session=session[kept],
    )


def metrics(trades: Trades, ts_ns: np.ndarray, config: RuleConfig) -> dict:
    """Summary of a zero-friction run: gross dollars are net dollars, there is nothing to deduct."""
    if not len(trades):
        return {"trades": 0, "sharpe": float("nan"), "calmar": float("nan"), "profit_factor": float("nan")}
    dollars = trades.points * config.dollars_per_point * CONTRACTS
    _, inverse = np.unique(trades.session, return_inverse=True)
    daily = np.bincount(inverse, weights=dollars)
    equity = np.cumsum(daily)
    drawdown = equity - np.maximum.accumulate(equity)
    years = (int(ts_ns[-1]) - int(ts_ns[0])) / NS_PER_DAY / DAYS_PER_YEAR
    mean = float(daily.mean())
    deviation = float(daily.std(ddof=1)) if len(daily) > 1 else 0.0
    wins = float(dollars[dollars > 0].sum())
    losses = float(-dollars[dollars < 0].sum())
    total = float(dollars.sum())
    annual = total / years if years > 0 else float("nan")
    max_dd = float(drawdown.min())
    return {
        "trades": len(trades),
        "sessions_with_trades": len(daily),
        "trades_per_session": len(trades) / len(daily),
        "win_rate": float((dollars > 0).mean()),
        "avg_trade": float(dollars.mean()),
        "total": total,
        "annual": annual,
        "max_dd": max_dd,
        "sharpe": mean / deviation * ANNUALISATION if deviation > 0 else float("nan"),
        "calmar": annual / abs(max_dd) if max_dd < 0 else float("nan"),
        "profit_factor": wins / losses if losses > 0 else float("nan"),
        "stop_hit_rate": float(trades.stop_hit.mean()),
        "long_share": float((trades.side == SIDE_LONG).mean()),
        "years": years,
    }
