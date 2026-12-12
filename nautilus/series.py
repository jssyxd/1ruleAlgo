"""Series registry: what the datalake actually holds for each requested market.

The user asked for ES, EMD, YM, QQQ and SPY. The lake has no CME futures data at all
(`manifest.json` records this as a known gap), so three of the five are proxies.
This module is the single place that says which proxy stands in for which market and
what economics the backtest applies to it. Loading, rounding and bar construction live in
`nautilus/prepare.py`, which refuses to round a bar: the equity series declare six decimals
because the lake holds a handful of six-decimal prices.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from nautilus.rule import (
    DAY_BOUNDARY_TZ,
    EQUITY_DAY_BOUNDARY_HOUR,
    FUTURES_DAY_BOUNDARY_HOUR,
    STOP_DOLLARS,
)

# The lake lives next to this repo, in the 1barAlgo folder: <root>/data/datalake.
# Override with ONE_BAR_LAKE_ROOT when the datalake sits elsewhere.
_DATALAKE = Path(
    os.environ.get(
        "ONE_BAR_LAKE_ROOT",
        Path(__file__).resolve().parents[3] / "data" / "datalake",
    )
)
LAKE_ROOT = str(_DATALAKE / "03_governed_lake/v2_parquet_lake")
RTH_START_MINUTES = 9 * 60 + 30
RTH_END_MINUTES = 16 * 60


@dataclass(frozen=True)
class SeriesSpec:
    key: str  # the market the user asked for
    proxy: str  # the instrument the lake actually holds
    lake_path: str  # directory of yearly parquet files, relative to LAKE_ROOT
    instrument_kind: str  # futures | equity
    dollars_per_point: float  # futures multiplier, or 1.0 for equities
    trade_quantity: int  # contracts, or shares for equities
    price_precision: int
    price_increment: str
    day_boundary_tz: str
    day_boundary_hour: int  # the trading day rolls at this local hour
    stop_dollars: float
    round_turn_cost: float  # dollars per trade, commission only
    session_filter: str  # all | rth
    caveat: str


SERIES: dict[str, SeriesSpec] = {
    "ES": SeriesSpec(
        key="ES",
        proxy="US500 index CFD",
        lake_path="global_futures/index_cfd/US500/30m",
        instrument_kind="futures",
        dollars_per_point=5.0,
        trade_quantity=1,
        price_precision=2,
        price_increment="0.01",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=FUTURES_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=4.50,
        session_filter="all",
        caveat=(
            "Not ES. US500 is an index CFD at S&P 500 level with a Globex-like session and no "
            "volume. ES economics ($5 per point) are applied to it, so dollar PnL is comparable, "
            "but the order book, the tick grid and the licence are not ES."
        ),
    ),
    "EMD": SeriesSpec(
        key="EMD",
        proxy="MDY ETF",
        lake_path="us_equities/MDY/30m",
        instrument_kind="equity",
        dollars_per_point=1.0,
        trade_quantity=100,
        price_precision=6,
        price_increment="0.000001",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=EQUITY_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=2.00,
        session_filter="rth",
        caveat=(
            "Not EMD. MDY tracks the S&P MidCap 400 but trades near $600, roughly a fifth of the "
            "index level, and the lake's MDY bars are effectively regular-hours only. Run with "
            "equity economics (100 shares), so dollar PnL is not comparable to an EMD contract."
        ),
    ),
    "YM": SeriesSpec(
        key="YM",
        proxy="US30 index CFD",
        lake_path="global_futures/index_cfd/US30/30m",
        instrument_kind="futures",
        dollars_per_point=5.0,
        trade_quantity=1,
        price_precision=2,
        price_increment="0.01",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=FUTURES_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=4.50,
        session_filter="all",
        caveat=(
            "Not YM. US30 is an index CFD at Dow level with a Globex-like session and no volume. "
            "YM economics ($5 per point) are applied to it."
        ),
    ),
    "QQQ": SeriesSpec(
        key="QQQ",
        proxy="QQQ ETF",
        lake_path="us_equities/QQQ/30m",
        instrument_kind="equity",
        dollars_per_point=1.0,
        trade_quantity=100,
        price_precision=6,
        price_increment="0.000001",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=EQUITY_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=2.00,
        session_filter="rth",
        caveat=(
            "Exact instrument, but the backtest keeps regular trading hours only. The lake also "
            "holds extended-hours bars, and on those illiquid bars the engine and the independent "
            "model disagree on fill prices."
        ),
    ),
    "SPY": SeriesSpec(
        key="SPY",
        proxy="SPY ETF",
        lake_path="us_equities/SPY/30m",
        instrument_kind="equity",
        dollars_per_point=1.0,
        trade_quantity=100,
        price_precision=6,
        price_increment="0.000001",
        day_boundary_tz=DAY_BOUNDARY_TZ,
        day_boundary_hour=EQUITY_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=2.00,
        session_filter="rth",
        caveat="Exact instrument, same regular-hours restriction as QQQ.",
    ),
}
