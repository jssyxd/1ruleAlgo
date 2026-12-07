"""One owner for the rule parameters: lookback, daily entry cap, stop dollars, day boundary.

Run:  python3 -m tools.check_rule_params

Every strategy, runner, model and verifier in `nautilus/` reads these values from here.
`tools/check_rule_params.py` fails the build when one of them is written as a literal
anywhere else, because the copies drifted before: the lookback and the cap lived in seven
places, so changing the rule meant editing seven files and missing one.
"""

from __future__ import annotations

from dataclasses import dataclass

LOOKBACK = 50
MAX_ENTRIES_PER_DAY = 2
STOP_DOLLARS = 1000.0
DAY_BOUNDARY_TZ = "America/New_York"
# Futures roll the trading day at the Globex settlement hour; equities roll at local midnight.
FUTURES_DAY_BOUNDARY_HOUR = 17
EQUITY_DAY_BOUNDARY_HOUR = 0
# A 24/7 market has no exchange session to roll on, so its trading day is the UTC calendar day,
# which is also where the venue's own daily candle and funding settlement sit.
UTC_DAY_BOUNDARY_TZ = "UTC"
UTC_DAY_BOUNDARY_HOUR = 0
DEFAULT_EXIT_MODE = "entry_bar_close"
EXIT_MODES = ("entry_bar_close", "next_bar_close")


@dataclass(frozen=True)
class RuleParams:
    lookback: int = LOOKBACK
    max_entries_per_day: int = MAX_ENTRIES_PER_DAY
    stop_dollars: float = STOP_DOLLARS
    day_boundary_tz: str = DAY_BOUNDARY_TZ
    day_boundary_hour: int = EQUITY_DAY_BOUNDARY_HOUR
    exit_mode: str = DEFAULT_EXIT_MODE


def day_boundary_hour_for(instrument_kind: str) -> int:
    if instrument_kind == "futures":
        return FUTURES_DAY_BOUNDARY_HOUR
    if instrument_kind == "equity":
        return EQUITY_DAY_BOUNDARY_HOUR
    raise ValueError(f"unknown instrument kind {instrument_kind!r}; expected futures or equity")
