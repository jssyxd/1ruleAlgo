"""Series registry: what the datalake actually holds for each requested market.

The user asked for ES, EMD, YM, QQQ and SPY. The lake has no CME futures data at all
(`manifest.json` records this as a known gap), so three of the five are proxies.
This module is the single place that says which proxy stands in for which market and
what economics the backtest applies to it. Loading, rounding and bar construction live in
`nautilus/prepare.py`, which refuses to round a bar: the equity series declare six decimals
because the lake holds a handful of six-decimal prices.

BTC, ETH, SOL and BNB are the lake's Binance USDT-margined perpetuals. They declare zero
commission, so their dollar PnL carries no fee, funding or spread drag, and they roll the trading
day at 00:00 UTC because a 24/7 market has no exchange session to roll on.
"""

from __future__ import annotations

from dataclasses import dataclass

from nautilus.rule import (
    DAY_BOUNDARY_TZ,
    EQUITY_DAY_BOUNDARY_HOUR,
    FUTURES_DAY_BOUNDARY_HOUR,
    STOP_DOLLARS,
    UTC_DAY_BOUNDARY_HOUR,
    UTC_DAY_BOUNDARY_TZ,
)

LAKE_ROOT = "/home/da/桌面/datalake/03_governed_lake/v2_parquet_lake"
RTH_START_MINUTES = 9 * 60 + 30
RTH_END_MINUTES = 16 * 60
# One caveat for the four Binance USDT-margined perpetuals: they differ only in the instrument
# and in what one contract is.
CRYPTO_CAVEAT = (
    "Binance USDT-margined {instrument} perpetual, 30m klines. One contract is {unit} at $1 per "
    "point, quoted in USDT but run in USD, so dollar PnL is USDT PnL taken at par. "
    "round_turn_cost is 0, so commission, funding and spread are all absent from these numbers. "
    "The market trades 24/7 (session_filter all) and the trading day rolls at 00:00 UTC, not at "
    "the Globex 17:00 New York hour the other futures series use, because 00:00 UTC is the "
    "venue's own daily candle and funding boundary and a New York boundary would cut the crypto "
    "day inside its most active hours. The choice is a convention, not a tuning knob: against "
    "the New York boundary the four series move by at most 24 trades (0.7%) and Sharpe moves "
    "both ways, from 1.42 to 1.13 on BTC next_bar_close and from 1.76 to 2.11 on ETH "
    "entry_bar_close. instrument_kind is still futures, so nautilus.prepare builds the "
    "instrument as AssetClass.INDEX. Sharpe is annualised at 252 days like every other series, "
    "which understates a 365-day market."
)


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
    "BTC": SeriesSpec(
        key="BTC",
        proxy="BTCUSDT perpetual",
        lake_path="crypto/perp/BTCUSDT/30m",
        instrument_kind="futures",
        dollars_per_point=1.0,
        trade_quantity=1,
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz=UTC_DAY_BOUNDARY_TZ,
        day_boundary_hour=UTC_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=0.0,
        session_filter="all",
        caveat=CRYPTO_CAVEAT.format(instrument="BTCUSDT", unit="1 BTC"),
    ),
    "ETH": SeriesSpec(
        key="ETH",
        proxy="ETHUSDT perpetual",
        lake_path="crypto/perp/ETHUSDT/30m",
        instrument_kind="futures",
        dollars_per_point=1.0,
        trade_quantity=1,
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz=UTC_DAY_BOUNDARY_TZ,
        day_boundary_hour=UTC_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=0.0,
        session_filter="all",
        caveat=CRYPTO_CAVEAT.format(instrument="ETHUSDT", unit="1 ETH"),
    ),
    "SOL": SeriesSpec(
        key="SOL",
        proxy="SOLUSDT perpetual",
        lake_path="crypto/perp/SOLUSDT/30m",
        instrument_kind="futures",
        dollars_per_point=1.0,
        trade_quantity=1,
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz=UTC_DAY_BOUNDARY_TZ,
        day_boundary_hour=UTC_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=0.0,
        session_filter="all",
        caveat=CRYPTO_CAVEAT.format(instrument="SOLUSDT", unit="1 SOL"),
    ),
    "BNB": SeriesSpec(
        key="BNB",
        proxy="BNBUSDT perpetual",
        lake_path="crypto/perp/BNBUSDT/30m",
        instrument_kind="futures",
        dollars_per_point=1.0,
        trade_quantity=1,
        price_precision=4,
        price_increment="0.0001",
        day_boundary_tz=UTC_DAY_BOUNDARY_TZ,
        day_boundary_hour=UTC_DAY_BOUNDARY_HOUR,
        stop_dollars=STOP_DOLLARS,
        round_turn_cost=0.0,
        session_filter="all",
        caveat=CRYPTO_CAVEAT.format(instrument="BNBUSDT", unit="1 BNB"),
    ),
}
