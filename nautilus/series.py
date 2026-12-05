"""Series registry: what the datalake actually holds for each requested market.

The user asked for ES, EMD, YM, QQQ and SPY. The lake has no CME futures data at all
(`manifest.json` records this as a known gap), so three of the five are proxies.
This module is the single place that says which proxy stands in for which market and
what economics the backtest applies to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

LAKE_ROOT = "/home/da/桌面/datalake/03_governed_lake/v2_parquet_lake"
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
        day_boundary_tz="America/New_York",
        day_boundary_hour=17,
        stop_dollars=1000.0,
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
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz="America/New_York",
        day_boundary_hour=0,
        stop_dollars=1000.0,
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
        day_boundary_tz="America/New_York",
        day_boundary_hour=17,
        stop_dollars=1000.0,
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
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz="America/New_York",
        day_boundary_hour=0,
        stop_dollars=1000.0,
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
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz="America/New_York",
        day_boundary_hour=0,
        stop_dollars=1000.0,
        round_turn_cost=2.00,
        session_filter="rth",
        caveat="Exact instrument, same regular-hours restriction as QQQ.",
    ),
}


def load_series(spec: SeriesSpec) -> pd.DataFrame:
    """Read one series from the lake, deduplicate, sort, round and apply the session filter."""
    files = sorted((Path(LAKE_ROOT) / spec.lake_path).glob("*.parquet"))
    frame = pd.concat([pd.read_parquet(path) for path in files], ignore_index=True)
    frame = frame.drop_duplicates("ts_event").sort_values("ts_event").reset_index(drop=True)
    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].round(spec.price_precision)
    if spec.session_filter == "rth":
        local = pd.to_datetime(frame["ts_event"], unit="ns", utc=True).dt.tz_convert("America/New_York")
        minutes = local.dt.hour * 60 + local.dt.minute
        frame = frame.loc[(minutes >= RTH_START_MINUTES) & (minutes < RTH_END_MINUTES)].reset_index(drop=True)
    return frame
