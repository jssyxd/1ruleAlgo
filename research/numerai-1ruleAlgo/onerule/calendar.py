"""The day boundary and the bar grid. Nothing else in the package decides them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

EXCHANGE_TZ = ZoneInfo("America/Chicago")
DEFAULT_SESSION_CLOSE = time(16, 0)


@dataclass(frozen=True, slots=True)
class SessionCalendar:
    """Trade-date rule and the regular session close, both fixed by the clock.

    A session opens at 17:00 exchange time and belongs to the next calendar date,
    so the overnight hours are the first part of that date. The regular close is
    a clock value, never a number read from the file, so "no entry in the last bar
    of a session" cannot depend on a bar that has not happened yet. A session that
    closes early, on a holiday, is not modelled here: an entry in its last bar is
    allowed and the position exits at that bar's close when the next bar belongs
    to a later trade date, which is the source's session-close safety net.
    """

    session_close: time = DEFAULT_SESSION_CLOSE
    tz: ZoneInfo = EXCHANGE_TZ

    def trade_date(self, start: datetime) -> date:
        """Trade date of a bar, from its start in exchange time."""
        return (start.astimezone(self.tz) + timedelta(hours=7)).date()

    def close_at(self, trade_date: date) -> datetime:
        return datetime.combine(trade_date, self.session_close, tzinfo=self.tz)

    def is_final_bar_of_session(self, start: datetime, bar_seconds: int) -> bool:
        """True when the bar that starts at `start` ends at or after the regular close."""
        end = start.astimezone(self.tz) + timedelta(seconds=bar_seconds)
        return end >= self.close_at(self.trade_date(start))
