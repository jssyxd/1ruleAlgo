"""Macro economics with no execution: the raw rule on 30-minute OHLC, vectorised.

This layer knows nothing about order books, fills, fees or slippage. It answers one
question: does the rule have positive expectancy before any of that? The event-driven
engine in `execute.py` answers the other question, what the fills cost.

The intrabar rule here is the adverse-first one: a reachable stop is taken inside the
fill bar, and the exit is the open of the bar after the fill bar. A bar that carries a
1-minute path belongs to the micro layer, not here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

BARS_PER_YEAR_30M = 252 * 48


@dataclass(frozen=True, slots=True)
class MacroBars:
    """One instrument's bars, already aligned and sorted. The boundary is the caller's job."""

    symbol: str
    start: np.ndarray  # datetime64[ns], UTC, the bar's start
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    trade_date: np.ndarray  # int64 day numbers, the caller's session rule
    final_bar: np.ndarray  # bool, the last bar of the session
    rth: np.ndarray  # bool, the bar sits inside the US regular session
    segment: np.ndarray  # int64 contract or session segment, the window restarts on a change

    def __len__(self) -> int:
        return len(self.open)


@dataclass(frozen=True, slots=True)
class MacroSpec:
    """The rule's parameters and the ablation switches. No execution fields belong here."""

    lookback: int = 50
    hold_bars: int = 1
    risk_dollars: float = 1000.0
    multiplier: float = 1.0
    max_entries_per_day: int = 2
    stop: str = "points"  # "none" | "points" | "fraction" | "atr"
    stop_fraction: float = 0.0025  # the NQ ratio: $1,000 on a 20,000 index
    atr_period: int = 14
    atr_multiple: float = 2.0
    session: str = "all"  # "all" | "rth" | "non_rth"
    regime: str = "none"  # "none" | "range_above_median"
    regime_history: int = 200
    both_sides: str = "skip"  # "skip" | "adverse_first"
    # the friction model. Zero in every macro run; the stress cases set it.
    slippage_bps: float = 0.0  # per fill, adverse, in basis points of the fill price
    fee_bps: float = 0.0  # per fill, in basis points of the fill price
    reject_every: int = 0  # every k-th candidate is refused, 0 for none
    gap_through_stop: bool = False  # a stop that gaps fills at the bar's open, not at the stop
    adverse_selection: bool = False  # an entry fills only when the breakout fails inside the bar
    delay_ms: float = 0.0  # the venue's forced placement and cancel delay


@dataclass(frozen=True, slots=True)
class MacroResult:
    """What one run produced, in dollars per contract."""

    spec: MacroSpec
    trades: int
    longs: int
    shorts: int
    net_dollars: float
    avg_dollars: float
    win_rate: float
    profit_factor: float
    sharpe: float
    calmar: float
    max_drawdown_dollars: float
    worst_trade_dollars: float
    exposure: float  # the share of bars that carried a position
    entry_index: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int64))
    entry_side: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int8))
    pnl: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=float))

    def as_row(self) -> dict[str, object]:
        return {
            "trades": self.trades,
            "longs": self.longs,
            "shorts": self.shorts,
            "net_dollars": round(self.net_dollars, 2),
            "avg_dollars": round(self.avg_dollars, 2),
            "win_rate": round(self.win_rate, 4),
            "profit_factor": round(self.profit_factor, 3),
            "sharpe": round(self.sharpe, 3),
            "calmar": round(self.calmar, 3),
            "max_drawdown_dollars": round(self.max_drawdown_dollars, 2),
            "worst_trade_dollars": round(self.worst_trade_dollars, 2),
            "exposure": round(self.exposure, 4),
        }


def _rolling_max(values: np.ndarray, window: int) -> np.ndarray:
    """max over the `window` values ending at each index, NaN before the window fills."""
    out = np.full(len(values), np.nan)
    if len(values) >= window:
        view = np.lib.stride_tricks.sliding_window_view(values, window)
        out[window - 1 :] = view.max(axis=1)
    return out


def _rolling_min(values: np.ndarray, window: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if len(values) >= window:
        view = np.lib.stride_tricks.sliding_window_view(values, window)
        out[window - 1 :] = view.min(axis=1)
    return out


def _true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    previous = np.roll(close, 1)
    previous[0] = close[0]
    return np.maximum(high - low, np.maximum(np.abs(high - previous), np.abs(low - previous)))


def levels(bars: MacroBars, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    """The highest high and lowest low of the completed bars before each bar.

    The in-progress bar never enters the window: the rolling window is shifted by one.
    """
    high = np.roll(_rolling_max(bars.high, lookback), 1)
    low = np.roll(_rolling_min(bars.low, lookback), 1)
    high[0] = np.nan
    low[0] = np.nan
    return high, low


def run_macro(bars: MacroBars, spec: MacroSpec) -> MacroResult:
    """Price the raw rule on one instrument with no fees and no slippage."""
    count = len(bars)
    if count <= spec.lookback + spec.hold_bars:
        return _empty(spec)
    highest, lowest = levels(bars, spec.lookback)
    long_touch = bars.high >= highest
    short_touch = bars.low <= lowest
    both = long_touch & short_touch
    # a bar whose open already sits beyond a level fills that side first, so it is not ambiguous
    gap_long = bars.open >= highest
    gap_short = bars.open <= lowest

    allowed = np.ones(count, dtype=bool)
    if spec.session == "rth":
        allowed &= bars.rth
    elif spec.session == "non_rth":
        allowed &= ~bars.rth
    if spec.regime == "range_above_median":
        allowed &= _range_above_median(highest, lowest, spec.regime_history)
    allowed &= ~bars.final_bar
    allowed &= _window_full(bars.segment, spec.lookback)
    allowed[count - spec.hold_bars :] = False  # no exit bar exists

    atr = None
    if spec.stop == "atr":
        atr = pd.Series(_true_range(bars.high, bars.low, bars.close)).rolling(
            spec.atr_period, min_periods=spec.atr_period
        ).mean().to_numpy()
    delay_bps = delay_slippage_bps(bars, spec.delay_ms)

    long_ok = long_touch & allowed & ~np.isnan(highest)
    short_ok = short_touch & allowed & ~np.isnan(lowest)
    if spec.both_sides == "skip":
        ambiguous = both & ~gap_long & ~gap_short
        long_ok &= ~ambiguous
        short_ok &= ~ambiguous
        long_ok |= both & gap_long
        short_ok &= ~(both & gap_long)
        short_ok |= both & gap_short
        long_ok &= ~(both & gap_short)
    candidates = np.flatnonzero(long_ok | short_ok)

    # the cap and the one-position rule are the only sequential part
    entry_index: list[int] = []
    entry_side: list[int] = []
    fills: list[float] = []
    exits: list[float] = []
    costs: list[float] = []
    per_day: dict[int, int] = {}
    last_exit = -1
    refused = 0
    for index in candidates:
        if index <= last_exit:
            continue
        day = int(bars.trade_date[index])
        if per_day.get(day, 0) >= spec.max_entries_per_day:
            continue
        if spec.reject_every and refused % spec.reject_every == spec.reject_every - 1:
            refused += 1
            continue
        refused += 1
        side = 1 if long_ok[index] else -1
        if spec.both_sides == "adverse_first" and both[index]:
            long_excursion = bars.high[index] - highest[index]
            short_excursion = lowest[index] - bars.low[index]
            side = 1 if long_excursion >= short_excursion else -1
        fill = max(highest[index], bars.open[index]) if side == 1 else min(lowest[index], bars.open[index])
        if spec.adverse_selection:
            # the order only fills when the breakout fails inside the bar, which is the
            # unfavourable half of every touch
            if side == 1 and bars.close[index] >= fill:
                continue
            if side == -1 and bars.close[index] <= fill:
                continue
        if spec.stop == "points":
            stop = spec.risk_dollars / spec.multiplier
        elif spec.stop == "fraction":
            stop = spec.stop_fraction * fill
        elif spec.stop == "atr":
            stop = float(atr[index]) * spec.atr_multiple
        else:
            stop = 0.0
        exit_price = float(bars.open[index + spec.hold_bars])
        exit_bar = index + spec.hold_bars
        if stop > 0:
            # the stop rests from the fill minute to the last held bar, which is the bar before
            # the exit bar. Inside the fill bar it fills at its own price, because the entry
            # already happened there and the open is behind it. In a later held bar it fills at
            # the open when that bar gapped through it.
            for held in range(index, index + spec.hold_bars):
                if held >= count:
                    break
                if side == 1 and bars.low[held] <= fill - stop:
                    exit_price, exit_bar = fill - stop, held
                    if held > index and spec.gap_through_stop:
                        exit_price = min(exit_price, float(bars.open[held]))
                    break
                if side == -1 and bars.high[held] >= fill + stop:
                    exit_price, exit_bar = fill + stop, held
                    if held > index and spec.gap_through_stop:
                        exit_price = max(exit_price, float(bars.open[held]))
                    break
        # friction: every fill pays slippage on the adverse side, and both fills pay the fee
        adverse = (spec.slippage_bps + delay_bps) / 10_000.0
        fill = fill * (1.0 + adverse * side)
        exit_price = exit_price * (1.0 - adverse * side)
        cost = (fill + exit_price) * spec.fee_bps / 10_000.0
        entry_index.append(int(index))
        entry_side.append(side)
        fills.append(float(fill))
        exits.append(float(exit_price))
        costs.append(float(cost))
        per_day[day] = per_day.get(day, 0) + 1
        last_exit = exit_bar

    if not entry_index:
        return _empty(spec)
    side_array = np.array(entry_side, dtype=np.int8)
    entry_array = np.array(entry_index, dtype=np.int64)
    fill_array = np.array(fills)
    exit_array = np.array(exits)
    cost_array = np.array(costs)
    pnl = ((exit_array - fill_array) * side_array - cost_array) * spec.multiplier
    daily = pd.Series(pnl).groupby(bars.trade_date[entry_array]).sum()
    return MacroResult(
        spec=spec,
        trades=len(pnl),
        longs=int((side_array == 1).sum()),
        shorts=int((side_array == -1).sum()),
        net_dollars=float(pnl.sum()),
        avg_dollars=float(pnl.mean()),
        win_rate=float((pnl > 0).mean()),
        profit_factor=_profit_factor(pnl),
        sharpe=_sharpe(daily),
        calmar=_calmar(daily),
        max_drawdown_dollars=_max_drawdown(daily),
        worst_trade_dollars=float(pnl.min()),
        exposure=float(len(pnl) * (spec.hold_bars + 1) / count),
        entry_index=entry_array,
        entry_side=side_array,
        pnl=pnl,
    )


def delay_slippage_bps(bars: MacroBars, delay_ms: float) -> float:
    """What a forced placement delay costs per fill, from the instrument's own bar range.

    A delay of `delay_ms` lets the price move before the order lands. The move scales with
    the square root of time, so the cost is the bar's own range scaled down by the ratio of
    the delay to the bar. The 0.5 factor converts a range to one standard deviation.
    """
    if delay_ms <= 0 or not len(bars):
        return 0.0
    span = (bars.high - bars.low) / bars.close
    range_bps = float(np.median(span[span > 0])) * 10_000.0
    return float(np.sqrt(delay_ms / 1000.0 / 1800.0) * range_bps * 0.5)


def _window_full(segment: np.ndarray, lookback: int) -> np.ndarray:
    """False for the bars whose lookback window would reach across a segment change."""
    if not len(segment):
        return np.zeros(0, dtype=bool)
    changes = np.flatnonzero(np.diff(segment) != 0) + 1
    start = np.zeros(len(segment), dtype=np.int64)
    start[changes] = changes
    np.maximum.accumulate(start, out=start)
    return (np.arange(len(segment)) - start) >= lookback


def _range_above_median(highest: np.ndarray, lowest: np.ndarray, history: int) -> np.ndarray:
    """The current window's range against the median of the ranges before it."""
    span = highest - lowest
    median = pd.Series(span).shift(1).rolling(history, min_periods=history).median().to_numpy()
    return span > median


def metrics_for(
    result: MacroResult, trade_date: np.ndarray, mask: np.ndarray
) -> dict[str, object]:
    """The summary metrics for a subset of a run's trades, selected by trade date."""
    pnl = result.pnl[mask]
    side = result.entry_side[mask]
    dates = trade_date[mask]
    if not len(pnl):
        return {
            "trades": 0,
            "longs": 0,
            "shorts": 0,
            "net_points": 0.0,
            "avg_points": 0.0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "sharpe": 0.0,
            "calmar": 0.0,
            "max_drawdown_points": 0.0,
            "worst_trade_points": 0.0,
        }
    daily = pd.Series(pnl).groupby(dates).sum()
    return {
        "trades": int(len(pnl)),
        "longs": int((side == 1).sum()),
        "shorts": int((side == -1).sum()),
        "net_points": float(pnl.sum()),
        "avg_points": float(pnl.mean()),
        "win_rate": float((pnl > 0).mean()),
        "profit_factor": _profit_factor(pnl),
        "sharpe": _sharpe(daily),
        "calmar": _calmar(daily),
        "max_drawdown_points": _max_drawdown(daily),
        "worst_trade_points": float(pnl.min()),
    }


def _profit_factor(pnl: np.ndarray) -> float:
    losses = pnl[pnl < 0].sum()
    return float(pnl[pnl > 0].sum() / abs(losses)) if losses < 0 else float("inf")


def _max_drawdown(daily: pd.Series) -> float:
    curve = daily.cumsum().to_numpy()
    if not len(curve):
        return 0.0
    peak = np.maximum.accumulate(curve)
    return float((curve - peak).min())


def _periods_per_year(daily: pd.Series) -> float:
    """How many of these daily buckets fall in a year, read from the trade dates themselves."""
    if len(daily) < 2:
        return 252.0
    days = float(daily.index.max() - daily.index.min())  # the index is a day number, not seconds
    return len(daily) / (days / 365.25) if days > 0 else 252.0


def _sharpe(daily: pd.Series) -> float:
    if len(daily) < 2 or daily.std() == 0:
        return 0.0
    return float(daily.mean() / daily.std() * np.sqrt(_periods_per_year(daily)))


def _calmar(daily: pd.Series) -> float:
    drawdown = _max_drawdown(daily)
    if drawdown == 0:
        return 0.0
    return float(daily.mean() * _periods_per_year(daily) / abs(drawdown))


def _empty(spec: MacroSpec) -> MacroResult:
    return MacroResult(
        spec=spec,
        trades=0,
        longs=0,
        shorts=0,
        net_dollars=0.0,
        avg_dollars=0.0,
        win_rate=0.0,
        profit_factor=0.0,
        sharpe=0.0,
        calmar=0.0,
        max_drawdown_dollars=0.0,
        worst_trade_dollars=0.0,
        exposure=0.0,
    )


# ------------------------------------------------------------------ the boundary


def lake_bars(path: str, symbol: str, *, multiplier: float = 1.0) -> MacroBars:
    """Read one datalake parquet into the macro layer, applying the caller's session rule.

    The lake's `timestamp` is the bar's start in UTC. The trade date is the UTC date
    for a 24-hour instrument and the America/New_York date for a US session one, and
    the regular-session flag is the 09:30 to 16:00 New York window.
    """
    frame = pd.read_parquet(path)
    frame = frame.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    start = frame["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
    open_ = frame["open"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    close = frame["close"].to_numpy(dtype=float)
    valid = (open_ > 0) & (high > 0) & (low > 0) & (close > 0) & (high >= low)
    start, open_, high, low, close = start[valid], open_[valid], high[valid], low[valid], close[valid]
    local = pd.DatetimeIndex(start).tz_localize("UTC").tz_convert("America/New_York")
    clock = np.asarray(local.time)
    rth = (clock >= time(9, 30)) & (clock < time(16, 0))
    trade_date = np.asarray(local.asi8 // 86400_000_000_000, dtype=np.int64)
    final_bar = _final_bar_of_day(trade_date, start)
    return MacroBars(
        symbol=symbol,
        start=start,
        open=open_,
        high=high,
        low=low,
        close=close,
        trade_date=trade_date,
        final_bar=final_bar,
        rth=rth,
        segment=np.zeros(len(start), dtype=np.int64),  # the lake carries no contract identifier
    )


def _final_bar_of_day(trade_date: np.ndarray, start: np.ndarray) -> np.ndarray:
    """The last bar of each trade date, so no entry opens a position that cannot exit."""
    final = np.zeros(len(start), dtype=bool)
    if len(start):
        final[:-1] = trade_date[:-1] != trade_date[1:]
        final[-1] = True
    return final
