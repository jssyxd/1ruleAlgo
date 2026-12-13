"""Boundary layer: turn a vendor 1-minute CSV into validated 30-minute bars.

Everything here is parsing, validation and resampling. No strategy logic, no
look-ahead decisions. The engine consumes the output of `load_bars`.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

import pandas as pd

NY = ZoneInfo("America/New_York")
CT = ZoneInfo("America/Chicago")

# CME equity index futures: the Globex session opens at 17:00 CT and closes at
# 16:00 CT the next calendar day, with a one-hour maintenance break between.
SESSION_OPEN_CT = time(17, 0)
SESSION_CLOSE_CT = time(16, 0)

# NQ is listed quarterly. Trading ends at 09:30 ET on the third Friday of the
# contract month and CME's roll date is the Monday before it.
QUARTER_MONTHS = (3, 6, 9, 12)


def read_1min(path: str | Path) -> pd.DataFrame:
    """Read the vendor CSV. Timestamps are bar END times in US Eastern.

    The vendor labels the bar that covers 18:00:00-18:01:00 ET as 18:01, and the
    last bar before the maintenance break as 17:00, so labels are bar ends.
    """
    df = pd.read_csv(
        path,
        usecols=["timestamp ET", "open", "high", "low", "close", "volume"],
        dtype={"open": float, "high": float, "low": float, "close": float, "volume": float},
    )
    end = pd.to_datetime(df["timestamp ET"], format="%m/%d/%Y %H:%M", errors="raise")
    df = df.drop(columns=["timestamp ET"]).set_index(end.dt.tz_localize(NY))
    df.index.name = "end"
    _validate_1min(df)
    return df


def _validate_1min(df: pd.DataFrame) -> None:
    if not df.index.is_monotonic_increasing:
        raise ValueError("1-minute timestamps are not sorted ascending")
    if df.index.duplicated().any():
        raise ValueError("1-minute timestamps contain duplicates")
    if (df[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("1-minute bars contain non-positive prices")
    if (df["high"] < df[["open", "close"]].max(axis=1) - 1e-9).any():
        raise ValueError("1-minute high is below open or close")
    if (df["low"] > df[["open", "close"]].min(axis=1) + 1e-9).any():
        raise ValueError("1-minute low is above open or close")
    if (df["volume"] < 0).any():
        raise ValueError("1-minute bars contain negative volume")


def to_30min(df: pd.DataFrame, minutes: int = 30) -> pd.DataFrame:
    """Aggregate end-labelled 1-minute bars into end-labelled 30-minute bars.

    A bin holds the 1-minute bars labelled (T - 30min, T], so the bar that ends
    at T covers [T - 30min, T). `minutes` records how many 1-minute bars the bin
    actually contained, which is how partial bars stay visible downstream.
    """
    rule = f"{minutes}min"
    out = df.resample(rule, closed="right", label="right").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        minutes=("close", "size"),
    )
    out = out.dropna(subset=["open"])
    out["start"] = out.index - pd.Timedelta(minutes=minutes)
    return out


def assign_trade_date(df: pd.DataFrame) -> pd.Series:
    """CME trade date of each bar, from the bar START in exchange time.

    A bar that starts at or after 17:00 CT belongs to the next calendar date, so
    the overnight hours are the first part of the next trade date. This is a
    fixed clock rule, not a gap heuristic, so a mid-session halt cannot split a
    trade date.
    """
    start_ct = df["start"].dt.tz_convert(CT)
    return (start_ct + pd.Timedelta(hours=7)).dt.date.rename("trade_date")


def scheduled_roll_dates(first_year: int, last_year: int) -> list[date]:
    """CME equity index roll dates: the Monday before the third Friday."""
    out: list[date] = []
    for year in range(first_year, last_year + 1):
        for month in QUARTER_MONTHS:
            first = pd.Timestamp(year=year, month=month, day=1)
            third_friday = first + pd.Timedelta(days=((4 - first.weekday()) % 7) + 14)
            out.append((third_friday - pd.Timedelta(days=4)).date())
    return out


def assign_segment(df: pd.DataFrame, roll_dates: list[date]) -> pd.Series:
    """Index of the continuous-series segment each bar belongs to.

    The vendor series carries no contract identifier, so the segment boundary is
    the scheduled roll date, not an observed contract switch. A segment change
    is the engine's signal to reset its 50-bar window. The boundary sits at the
    start of the roll date's trade date, which is the earliest plausible vendor
    switch. A vendor that switches later only makes the reset early, and an
    early reset removes entries instead of inventing them.
    """
    rolls = sorted(roll_dates)
    return df["trade_date"].map(lambda d: bisect_right(rolls, d)).rename("segment")


def session_closes_from_1min(raw: pd.DataFrame) -> dict[date, time]:
    """Scheduled session close per trade date, taken from the last 1-minute print.

    The 30-minute frame cannot express a close that falls inside a bin, such as
    the 12:15 CT early close whose last 30-minute bar ends at 12:30 CT. The
    engine refuses an entry in any bar that ends at or after this time, so the
    calendar has to come from the finer frame. The value is data-derived and
    stands in for the exchange's published schedule, which is why the runner
    checks it against the known holiday early closes and why the engine reports
    any trade that still exits in a later trade date.
    """
    end_ct = raw.index.to_series().dt.tz_convert(CT)
    trade_date = (end_ct - pd.Timedelta(minutes=1) + pd.Timedelta(hours=7)).dt.date
    grouped = end_ct.groupby(trade_date).max()
    return {d: ts.time() for d, ts in grouped.items()}


def drop_truncated_tail(df: pd.DataFrame, min_fraction: float = 0.5) -> tuple[pd.DataFrame, date | None]:
    """Drop the final trade date when the file ends mid-session."""
    counts = df.groupby("trade_date").size()
    if len(counts) < 2:
        return df, None
    median = float(counts.median())
    last = counts.index[-1]
    if counts.iloc[-1] < min_fraction * median:
        return df[df["trade_date"] != last], last
    return df, None


@dataclass(frozen=True, slots=True)
class BarSet:
    """Validated 30-minute bars plus the facts derived with them.

    `observed_session_close` is what the file shows, not what the engine decides
    with. The engine's calendar is clock-only, so this mapping exists to report
    the sessions that closed early.
    """

    bars: pd.DataFrame
    observed_session_close: Mapping[date, time]
    facts: Mapping[str, object]


def to_domain_bars(bars: pd.DataFrame) -> tuple:
    """Convert the frame into the engine's bar type, in exchange time.

    A frame without a `path` column yields bars with no path, which puts the
    engine on the adverse-first rule for every bar.
    """
    from .domain import Bar

    start_ct = bars["start"].dt.tz_convert(CT)
    paths = bars["path"] if "path" in bars else [None] * len(bars)
    return tuple(
        Bar(
            start=start.to_pydatetime(),
            open=float(open_),
            high=float(high),
            low=float(low),
            close=float(close),
            volume=float(volume),
            trade_date=trade_date,
            segment=int(segment),
            minutes=int(minutes),
            path=path,
        )
        for start, open_, high, low, close, volume, trade_date, segment, minutes, path in zip(
            start_ct,
            bars["open"],
            bars["high"],
            bars["low"],
            bars["close"],
            bars["volume"],
            bars["trade_date"],
            bars["segment"],
            bars["minutes"],
            paths,
        )
    )


def attach_paths(bars: pd.DataFrame, raw: pd.DataFrame) -> pd.DataFrame:
    """Attach each bar's 1-minute path as an (k, 4) view of open, high, low, close.

    The views share one array, so the whole 1-minute history costs a single copy.
    A bar's path length has to equal its `minutes` count, which is the check that
    the two frames agree on which 1-minute bars belong to which 30-minute bar.
    """
    values = raw[["open", "high", "low", "close"]].to_numpy(dtype=float)
    ends = raw.index
    left = ends.searchsorted(bars["start"], side="right")
    right = ends.searchsorted(bars.index, side="right")
    paths = [values[start:stop] for start, stop in zip(left, right)]
    mismatched = int(sum(1 for path, minutes in zip(paths, bars["minutes"]) if len(path) != minutes))
    if mismatched:
        raise ValueError(f"{mismatched} bars disagree with their 1-minute path length")
    out = bars.copy()
    out["path"] = paths
    return out


def load_bars(
    path: str | Path,
    *,
    minutes: int = 30,
    roll_years: tuple[int, int] | None = None,
) -> BarSet:
    """Full boundary: read, validate, resample, label, and report what was found."""
    raw = read_1min(path)
    bars = to_30min(raw, minutes=minutes)
    bars["trade_date"] = assign_trade_date(bars)
    years = roll_years or (bars["trade_date"].iloc[0].year, bars["trade_date"].iloc[-1].year)
    rolls = scheduled_roll_dates(*years)
    bars["segment"] = assign_segment(bars, rolls)
    bars = attach_paths(bars, raw)
    bars, dropped = drop_truncated_tail(bars)
    session_close = session_closes_from_1min(raw)
    facts = {
        "source": str(path),
        "one_minute_rows": int(len(raw)),
        "bars": int(len(bars)),
        "first_bar_start": bars["start"].iloc[0].isoformat(),
        "last_bar_end": bars.index[-1].isoformat(),
        "trade_dates": int(bars["trade_date"].nunique()),
        "first_trade_date": bars["trade_date"].iloc[0].isoformat(),
        "last_trade_date": bars["trade_date"].iloc[-1].isoformat(),
        "dropped_truncated_trade_date": dropped.isoformat() if dropped else None,
        "partial_bars": int((bars["minutes"] < minutes).sum()),
        "min_minutes_in_a_bar": int(bars["minutes"].min()),
        "segments": int(bars["segment"].nunique()),
        "scheduled_roll_dates": [d.isoformat() for d in rolls],
    }
    return BarSet(bars=bars, observed_session_close=session_close, facts=facts)


def session_open_gaps(bars: pd.DataFrame, expected_minutes: int) -> pd.DataFrame:
    """Trade dates whose first bar starts later than the 17:00 CT session open.

    A hole that straddles a trade-date boundary is invisible to
    `intra_trade_date_gaps`, because that check only looks inside one trade date.
    This one compares each trade date's first bar against the session open, which
    is where a missing opening half hour shows up.
    """
    first = bars[~bars["trade_date"].duplicated()].copy()
    start_ct = first["start"].dt.tz_convert(CT)
    expected = pd.to_datetime(first["trade_date"]) - pd.Timedelta(days=1)
    expected = expected.dt.tz_localize(CT) + pd.Timedelta(hours=17)
    late = (start_ct - expected).dt.total_seconds() / 60
    mask = late > expected_minutes
    out = first.loc[mask, ["trade_date"]].copy()
    out["late_minutes"] = late[mask]
    out["first_bar_start"] = start_ct[mask]
    return out


def to_audit_csv(bars: pd.DataFrame, path: str | Path, symbol: str = "NQ") -> None:
    """Write the column layout the intraday data quality auditor expects.

    Timestamps go out in exchange time so the natural date of a bar lines up
    with the session split. Bars whose natural date precedes their trade date
    are labelled `overnight`, which is the label the auditor accepts for a
    night-session mapping. The auditor checks gaps inside one session group, so
    a hole that straddles the overnight and day groups is invisible to it.
    `intra_trade_date_gaps` is the check that sees those.
    """
    end_ct = bars.index.to_series().dt.tz_convert(CT)
    natural = end_ct.dt.date
    session = pd.Series(
        ["overnight" if n != td else "day" for n, td in zip(natural, bars["trade_date"])],
        index=bars.index,
    )
    out = pd.DataFrame(
        {
            "symbol": symbol,
            "trading_date": bars["trade_date"].astype(str),
            "session": session.to_numpy(),
            "timestamp": end_ct.map(lambda ts: ts.isoformat()).to_numpy(),
            "open": bars["open"],
            "high": bars["high"],
            "low": bars["low"],
            "close": bars["close"],
            "volume": bars["volume"],
        }
    )
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(path, index=False)


def intra_trade_date_gaps(bars: pd.DataFrame, expected_minutes: int) -> pd.DataFrame:
    """Bars whose predecessor in the same trade date is more than one bar away.

    The auditor's gap check is scoped to one session group, so a hole that
    straddles the overnight and day split escapes it. This check is scoped to
    the trade date, which is the unit the daily entry cap uses.
    """
    ends = bars.index.to_series()
    previous = ends.shift(1)
    gap_minutes = (ends - previous).dt.total_seconds() / 60
    same_trade_date = bars["trade_date"] == bars["trade_date"].shift(1)
    mask = same_trade_date & (gap_minutes > expected_minutes)
    out = bars.loc[mask, ["trade_date", "minutes"]].copy()
    out["gap_minutes"] = gap_minutes[mask]
    out["previous_bar_end"] = previous[mask]
    return out
