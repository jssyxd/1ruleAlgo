"""Boundary tests. The frame the engine consumes has to follow the exchange's own definitions."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from onerule.data import (
    assign_trade_date,
    drop_truncated_tail,
    intra_trade_date_gaps,
    read_1min,
    scheduled_roll_dates,
    session_closes_from_1min,
    to_30min,
    to_domain_bars,
)
from onerule.qa import run_bar_audit

CT = ZoneInfo("America/Chicago")
NY = ZoneInfo("America/New_York")


def write_1min(path: Path, labels: list[str], price: float = 100.0) -> None:
    rows = [
        {
            "timestamp ET": label,
            "open": price + index,
            "high": price + index + 1,
            "low": price + index - 1,
            "close": price + index + 0.5,
            "volume": 1.0,
        }
        for index, label in enumerate(labels)
    ]
    pd.DataFrame(rows).to_csv(path, index=False)


def frame_from(starts: list[pd.Timestamp], minutes: int = 30) -> pd.DataFrame:
    ends = [start + pd.Timedelta(minutes=minutes) for start in starts]
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0, "minutes": minutes},
        index=pd.DatetimeIndex(ends, name="end"),
    )
    frame["start"] = pd.DatetimeIndex(starts)
    frame["trade_date"] = assign_trade_date(frame)
    return frame


def test_a_bar_at_or_after_1700_ct_belongs_to_the_next_trade_date():
    starts = pd.DatetimeIndex(
        [
            pd.Timestamp("2024-01-03 16:30", tz=CT),
            pd.Timestamp("2024-01-03 17:00", tz=CT),
            pd.Timestamp("2024-01-04 15:30", tz=CT),
        ]
    )
    frame = pd.DataFrame({"start": starts})

    assert list(assign_trade_date(frame)) == [date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 4)]


def test_thirty_minute_bars_are_labelled_at_their_end(tmp_path: Path):
    labels = [f"01/03/2024 18:{minute:02d}" for minute in range(1, 31)]
    path = tmp_path / "one.csv"
    write_1min(path, labels)

    bars = to_30min(read_1min(path))

    assert len(bars) == 1
    assert bars.index[0] == pd.Timestamp("2024-01-03 18:30", tz=NY)
    assert bars["start"].iloc[0] == pd.Timestamp("2024-01-03 18:00", tz=NY)
    assert bars["minutes"].iloc[0] == 30
    assert bars["open"].iloc[0] == 100.0
    assert bars["close"].iloc[0] == 129.5
    assert bars["high"].iloc[0] == 130.0
    assert bars["low"].iloc[0] == 99.0


def test_a_truncated_final_trade_date_is_dropped():
    starts = [pd.Timestamp("2024-01-03 17:00", tz=CT) + pd.Timedelta(minutes=30 * i) for i in range(46)]
    starts += [pd.Timestamp("2024-01-04 17:00", tz=CT) + pd.Timedelta(minutes=30 * i) for i in range(4)]
    frame = frame_from(starts)

    kept, dropped = drop_truncated_tail(frame)

    assert dropped == date(2024, 1, 5)
    assert set(kept["trade_date"]) == {date(2024, 1, 4)}


def test_a_hole_inside_a_trade_date_is_reported():
    starts = [pd.Timestamp("2024-01-03 17:00", tz=CT) + pd.Timedelta(minutes=30 * i) for i in range(4)]
    starts.append(pd.Timestamp("2024-01-03 22:00", tz=CT))
    frame = frame_from(starts)

    gaps = intra_trade_date_gaps(frame, 30)

    assert len(gaps) == 1
    assert gaps["gap_minutes"].iloc[0] == 210.0


def test_roll_dates_are_the_monday_before_the_third_friday():
    rolls = scheduled_roll_dates(2024, 2024)

    assert rolls == [date(2024, 3, 11), date(2024, 6, 17), date(2024, 9, 16), date(2024, 12, 16)]
    assert all(roll.weekday() == 0 for roll in rolls)


def test_the_session_close_comes_from_the_last_one_minute_print(tmp_path: Path):
    labels = ["01/03/2024 12:14", "01/03/2024 12:15"]
    path = tmp_path / "close.csv"
    write_1min(path, labels)

    closes = session_closes_from_1min(read_1min(path))

    assert closes == {date(2024, 1, 3): time(11, 15)}


def test_domain_bars_carry_minutes_and_segment():
    starts = [pd.Timestamp("2024-01-03 17:00", tz=CT)]
    frame = frame_from(starts)
    frame["segment"] = 3

    bars = to_domain_bars(frame)

    assert len(bars) == 1
    assert bars[0].minutes == 30
    assert bars[0].segment == 3
    assert bars[0].start == pd.Timestamp("2024-01-03 17:00", tz=CT).to_pydatetime()


def test_the_bar_audit_refuses_a_report_built_from_other_rows(tmp_path: Path):
    path = tmp_path / "audit.csv"
    pd.DataFrame(
        [
            {
                "symbol": "NQ",
                "trading_date": "2024-01-03",
                "session": "day",
                "timestamp": "2024-01-03T10:00:00-06:00",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 1.0,
            }
        ]
    ).to_csv(path, index=False)

    with pytest.raises(RuntimeError, match="expected 999"):
        run_bar_audit(path, 1800, rows=999)
