"""The data → engine boundary: one place that loads a series, fixes its price grid and builds bars.

Run:  python3 -m nautilus.prepare --series ES EMD YM QQQ SPY

Nothing else in the repo may read the lake for the bar-driven stack, round a price, or build an
instrument or a bar. Both historical data bugs lived in the gap this module closes: an instrument
whose grid was coarser than the data, and a regular-hours filter applied in one place and
forgotten in another.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import Equity, FuturesContract
from nautilus_trader.model.objects import Price, Quantity

from nautilus.series import LAKE_ROOT, RTH_END_MINUTES, RTH_START_MINUTES, SERIES, SeriesSpec

BAR_STEP = "30-MINUTE-LAST-EXTERNAL"
OHLC = ("open", "high", "low", "close")
SESSION_FILTERS = ("all", "rth")
# A price that differs from its rounded value by less than this is float representation noise,
# not a price the grid cannot hold; every real sub-grid price differs by at least 1e-6.
ROUNDING_EPSILON = 1e-12


@dataclass(frozen=True)
class PreparedSeries:
    spec: SeriesSpec
    frame: pd.DataFrame  # what the engine and the independent model both read
    instrument_id: InstrumentId
    venue: Venue
    bar_type: BarType
    instrument: Equity | FuturesContract
    bars: list[Bar]
    rows_loaded: int
    rows_dropped_by_session: int


def _read_lake(spec: SeriesSpec) -> pd.DataFrame:
    files = sorted((Path(LAKE_ROOT) / spec.lake_path).glob("*.parquet"))
    frame = pd.concat([pd.read_parquet(path) for path in files], ignore_index=True)
    return frame.drop_duplicates("ts_event").sort_values("ts_event").reset_index(drop=True)


def _local_minutes(frame: pd.DataFrame) -> pd.Series:
    local = pd.to_datetime(frame["ts_event"], unit="ns", utc=True).dt.tz_convert("America/New_York")
    return local.dt.hour * 60 + local.dt.minute


def round_prices(frame: pd.DataFrame, spec: SeriesSpec) -> pd.DataFrame:
    """Put every OHLC value on the declared grid, refusing to move a single bar."""
    rounded = frame.assign(**{column: frame[column].round(spec.price_precision) for column in OHLC})
    changed = int(
        np.any(
            [np.abs(frame[column].to_numpy() - rounded[column].to_numpy()) > ROUNDING_EPSILON for column in OHLC],
            axis=0,
        ).sum()
    )
    assert changed == 0, (
        f"{spec.key}: {changed} of {len(frame)} bars change when rounded to {spec.price_precision} "
        f"decimals, so the declared grid cannot hold this data; raise price_precision and "
        f"price_increment in nautilus/series.py to the precision the lake actually holds"
    )
    return rounded


def apply_session_filter(frame: pd.DataFrame, spec: SeriesSpec) -> tuple[pd.DataFrame, int]:
    assert spec.session_filter in SESSION_FILTERS, (
        f"{spec.key}: session_filter {spec.session_filter!r} is not one of {SESSION_FILTERS}"
    )
    if spec.session_filter == "all":
        return frame, 0
    minutes = _local_minutes(frame)
    kept = frame.loc[(minutes >= RTH_START_MINUTES) & (minutes < RTH_END_MINUTES)].reset_index(drop=True)
    return kept, len(frame) - len(kept)


def assert_session_applied(frame: pd.DataFrame, spec: SeriesSpec) -> None:
    """Recompute the window on the prepared frame, so a filter that never ran is caught here."""
    if spec.session_filter != "rth":
        return
    minutes = _local_minutes(frame)
    outside = int(((minutes < RTH_START_MINUTES) | (minutes >= RTH_END_MINUTES)).sum())
    assert outside == 0, (
        f"{spec.key}: {outside} of {len(frame)} bars lie outside regular trading hours, so the "
        f"rth session filter was not applied to this frame"
    )


def instrument_for(spec: SeriesSpec, instrument_id: InstrumentId, venue: Venue) -> Equity | FuturesContract:
    price_increment = Price.from_str(spec.price_increment)
    assert price_increment.precision == spec.price_precision, (
        f"{spec.key}: price_increment {spec.price_increment} has precision {price_increment.precision} "
        f"but price_precision is {spec.price_precision}"
    )
    if spec.instrument_kind == "futures":
        return FuturesContract(
            instrument_id=instrument_id,
            raw_symbol=instrument_id.symbol,
            asset_class=AssetClass.INDEX,
            currency=USD,
            price_precision=spec.price_precision,
            price_increment=price_increment,
            multiplier=Quantity.from_int(int(spec.dollars_per_point)),
            lot_size=Quantity.from_int(1),
            underlying=instrument_id.symbol.value,
            activation_ns=0,
            expiration_ns=4 * 10**18,
            ts_event=0,
            ts_init=0,
            margin_init=0,
            margin_maint=0,
            maker_fee=0,
            taker_fee=0,
            exchange=venue.value,
        )
    return Equity(
        instrument_id=instrument_id,
        raw_symbol=instrument_id.symbol,
        currency=USD,
        price_precision=spec.price_precision,
        price_increment=price_increment,
        lot_size=Quantity.from_int(1),
        ts_event=0,
        ts_init=0,
        margin_init=0,
        margin_maint=0,
        maker_fee=0,
        taker_fee=0,
    )


def nautilus_bars(frame: pd.DataFrame, bar_type: BarType, spec: SeriesSpec) -> list[Bar]:
    volume = frame["volume"].fillna(0.0)
    bars = []
    for ts, o, h, l, c, v in zip(
        frame["ts_event"], frame["open"], frame["high"], frame["low"], frame["close"], volume
    ):
        ts = int(ts)
        bars.append(
            Bar(
                bar_type=bar_type,
                open=Price(float(o), spec.price_precision),
                high=Price(float(h), spec.price_precision),
                low=Price(float(l), spec.price_precision),
                close=Price(float(c), spec.price_precision),
                volume=Quantity.from_int(int(v)),
                ts_event=ts,
                ts_init=ts,
            )
        )
    return bars


def assert_bar_precision(bars: list[Bar], instrument: Equity | FuturesContract) -> None:
    precisions = {price.precision for bar in bars for price in (bar.open, bar.high, bar.low, bar.close)}
    assert precisions == {instrument.price_precision}, (
        f"bars carry price precisions {sorted(precisions)} but {instrument.id} is built at "
        f"{instrument.price_precision}; the engine would round the bars to its own grid"
    )


def prepare(
    spec: SeriesSpec, *, frame: pd.DataFrame | None = None, instrument_id: InstrumentId | None = None
) -> PreparedSeries:
    """Load a series (or take a caller-built frame), put it on the declared grid and build the bars.

    `frame` and `instrument_id` exist for synthetic series that never touch the lake, such as the
    hand-computed one in `nautilus/verify_semantics.py`; they go through the same assertions.
    """
    raw = _read_lake(spec) if frame is None else frame
    rows_loaded = len(raw)
    rounded = round_prices(raw, spec)
    kept, dropped = apply_session_filter(rounded, spec)
    assert_session_applied(kept, spec)
    if instrument_id is None:
        symbol = kept["symbol"].iloc[0]
        venue = Venue(kept["bar_type"].iloc[0].split(".")[1].split("-")[0])
        instrument_id = InstrumentId(Symbol(symbol), venue)
    venue = instrument_id.venue
    bar_type = BarType.from_str(f"{instrument_id}-{BAR_STEP}")
    instrument = instrument_for(spec, instrument_id, venue)
    bars = nautilus_bars(kept, bar_type, spec)
    assert_bar_precision(bars, instrument)
    return PreparedSeries(
        spec=spec,
        frame=kept,
        instrument_id=instrument_id,
        venue=venue,
        bar_type=bar_type,
        instrument=instrument,
        bars=bars,
        rows_loaded=rows_loaded,
        rows_dropped_by_session=dropped,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    args = parser.parse_args()
    for key in args.series:
        prepared = prepare(SERIES[key])
        print(
            f"{key}: rows_loaded={prepared.rows_loaded} "
            f"dropped_by_session={prepared.rows_dropped_by_session} bars={len(prepared.bars)} "
            f"price_precision={prepared.instrument.price_precision} "
            f"price_increment={prepared.spec.price_increment} instrument={prepared.instrument_id}"
        )


if __name__ == "__main__":
    main()
