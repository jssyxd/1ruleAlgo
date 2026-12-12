"""Turn 30m datalake bars into a synthetic OKX quote stream.

The datalake holds 30m OHLCV only, so the intrabar path is a declared assumption, not data.
Each bar becomes `open -> near extreme -> far extreme -> close`, where "near" is the extreme
closer to the open (the rule the strategy spec already uses to order a two-sided touch).
`path_order="far_first"` flips it and is run as a sensitivity variant.

Quote construction: the path price is the last trade price; the bid is `spread_ticks` ticks
below the ask, and the ask sits on the path price. With the observed OKX 1-tick spread that
means a long entry pays the path price and a long exit receives one tick less.

Time is allocated along the path at constant speed (time proportional to price distance), so
the first quote of a bar carries the bar's open timestamp and the last quote stays inside the
bar.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity

from nautilus.okx_specs import BAR_NS, OkxSpecs

LAKE_ROOT = (
    Path(os.environ.get("ONE_BAR_LAKE_ROOT", Path(__file__).resolve().parents[3] / "data" / "datalake"))
    / "03_governed_lake/v2_parquet_lake"
)
QQQUSDT_LAKE = LAKE_ROOT / "crypto/perp_proxy/binance_futures_QQQUSDT/30m"


@dataclass(frozen=True)
class PathSpec:
    path_order: str = "near_first"  # near_first | far_first
    spread_ticks: int = 1
    tick_step: int = 1
    max_quotes_per_bar: int = 1000  # caps the synthetic print count on fine-tick symbols


@dataclass(frozen=True)
class BarPath:
    ts_open: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: int
    prices: tuple[float, ...]
    weights: tuple[float, ...]  # volume share of each printed price
    ts: tuple[int, ...]
    step: float = 0.0  # effective price step between prints

    @property
    def avg_trade_size(self) -> float:
        return self.volume / self.trades if self.trades else 0.0

    @property
    def print_count(self) -> int:
        return len(self.prices)


def load_bars() -> pd.DataFrame:
    """Read the governed 30m QQQUSDT proxy series, deduplicated and sorted."""
    files = sorted(QQQUSDT_LAKE.glob("*.parquet"))
    frame = pd.concat([pd.read_parquet(path) for path in files], ignore_index=True)
    frame = frame.drop_duplicates("ts_event").sort_values("ts_event").reset_index(drop=True)
    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].round(2)
    return frame


def _leg_prices(start: float, end: float, step: float, precision: int) -> list[float]:
    """Prints from `start` to `end`, always landing exactly on `end`."""
    distance = abs(end - start)
    if distance == 0:
        return []
    steps = max(1, int(math.ceil(distance / step - 1e-9)))
    direction = 1 if end > start else -1
    return [round(start + direction * distance * k / steps, precision) for k in range(1, steps + 1)]


def bar_prices(
    open_: float, high: float, low: float, close: float, spec: PathSpec, tick: float, precision: int
) -> tuple[list[float], float]:
    if abs(open_ - high) <= abs(open_ - low):
        near, far = high, low
    else:
        near, far = low, high
    if spec.path_order == "far_first":
        near, far = far, near
    step = tick * spec.tick_step
    span = max(high - low, tick)
    if span / step > spec.max_quotes_per_bar:
        step = math.ceil(span / spec.max_quotes_per_bar / tick) * tick
    prices = [round(open_, precision)]
    for start, end in ((open_, near), (near, far), (far, close)):
        prices.extend(_leg_prices(start, end, step, precision))
    deduped = [prices[0]]
    for price in prices[1:]:
        if price != deduped[-1]:
            deduped.append(price)
    if deduped[-1] != round(close, precision):
        deduped.append(round(close, precision))
    return deduped, step


def build_paths(frame: pd.DataFrame, spec: PathSpec, tick: float, precision: int = 2) -> list[BarPath]:
    paths: list[BarPath] = []
    for row in frame.itertuples(index=False):
        prices, step = bar_prices(row.open, row.high, row.low, row.close, spec, tick, precision)
        distances = [0.0] + [abs(b - a) for a, b in zip(prices, prices[1:])]
        weights = [distance + tick for distance in distances]
        total = sum(weights)
        shares = tuple(weight / total for weight in weights)
        span = BAR_NS - 2  # the last print lands before the close-stamped bar event
        total_distance = sum(distances[1:])
        cumulative = 0.0
        stamps: list[int] = [int(row.ts_event)]
        for index, distance in enumerate(distances[1:], start=1):
            cumulative += distance
            if total_distance > 0:
                offset = int(span * cumulative / total_distance)
            else:
                offset = int(span * index / len(distances))
            stamp = min(max(int(row.ts_event) + offset, stamps[-1] + 1), int(row.ts_event) + span)
            stamps.append(stamp)
        paths.append(
            BarPath(
                ts_open=int(row.ts_event),
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
                trades=int(row.trades),
                prices=tuple(prices),
                weights=shares,
                ts=tuple(stamps),
                step=step,
            )
        )
    return paths


def bar_quotes(paths: list[BarPath], specs: OkxSpecs, spec: PathSpec) -> dict[int, list[tuple[float, float]]]:
    """(bid, ask) per bar, on the instrument's tick grid.

    The path price is a trade print, so the quote around it follows the print's direction
    (Lee-Ready): an up-tick prints at the ask, a down-tick at the bid. With a 1-tick spread that
    keeps the bid and the ask on the tick grid and makes the spread cost symmetric between
    longs and shorts.
    """
    tick = specs.tick
    spread = tick * spec.spread_ticks
    rows: dict[int, list[tuple[float, float]]] = {}
    previous = paths[0].prices[0] if paths else 0.0
    at_ask = True
    for bar in paths:
        bar_rows: list[tuple[float, float]] = []
        for price in bar.prices:
            if price > previous:
                at_ask = True
            elif price < previous:
                at_ask = False
            previous = price
            if at_ask:
                ask = round(price, specs.price_precision)
                bid = round(ask - spread, specs.price_precision)
            else:
                bid = round(price, specs.price_precision)
                ask = round(bid + spread, specs.price_precision)
            bar_rows.append((bid, ask))
        rows[bar.ts_open] = bar_rows
    return rows


def build_quotes(
    paths: list[BarPath],
    instrument_id: InstrumentId,
    specs: OkxSpecs,
    spec: PathSpec,
) -> list[QuoteTick]:
    """Expand bar paths into quote ticks, one per printed price.

    Quote depth is scaled by the previous closed bar's volume, never by the bar being quoted.
    A live book cannot know the volume of the bar it is inside.
    """
    rows = bar_quotes(paths, specs, spec)
    top_bid = specs.depth_bid[0]
    top_ask = specs.depth_ask[0]
    quotes: list[QuoteTick] = []
    for index, bar in enumerate(paths):
        known_volume = paths[index - 1].volume if index else specs.reference_bar_volume
        scale = known_volume / specs.reference_bar_volume if specs.reference_bar_volume else 1.0
        bid_size = Quantity.from_str(f"{max(top_bid * scale, specs.lot):.{specs.size_precision}f}")
        ask_size = Quantity.from_str(f"{max(top_ask * scale, specs.lot):.{specs.size_precision}f}")
        for (bid, ask), stamp in zip(rows[bar.ts_open], bar.ts):
            quotes.append(
                QuoteTick(
                    instrument_id=instrument_id,
                    bid_price=Price.from_str(f"{bid:.{specs.price_precision}f}"),
                    ask_price=Price.from_str(f"{ask:.{specs.price_precision}f}"),
                    bid_size=bid_size,
                    ask_size=ask_size,
                    ts_event=stamp,
                    ts_init=stamp,
                )
            )
    return quotes


def maker_send_index(
    rows: list[tuple[float, float]], level: float, side: str, delay: int = 1
) -> int | None:
    """Quote index at which the strategy sends the resting limit.

    `delay` is how many consecutive quotes must touch the level before the order is sent;
    with `delay=1` the order goes out on the touching quote itself, so the engine can fill it
    against that same print.
    """
    streak = 0
    for index, (bid, ask) in enumerate(rows):
        triggered = (ask >= level) if side == "BUY" else (bid <= level)
        streak = streak + 1 if triggered else 0
        if streak >= delay:
            return index
    return None


def build_bars(frame: pd.DataFrame, bar_type: BarType, specs: OkxSpecs) -> list[Bar]:
    """Bars delivered at their close, so the next bar's levels exist before its first quote."""
    bars: list[Bar] = []
    for row in frame.itertuples(index=False):
        stamp = int(row.ts_event) + BAR_NS - 1
        bars.append(
            Bar(
                bar_type=bar_type,
                open=Price.from_str(f"{row.open:.{specs.price_precision}f}"),
                high=Price.from_str(f"{row.high:.{specs.price_precision}f}"),
                low=Price.from_str(f"{row.low:.{specs.price_precision}f}"),
                close=Price.from_str(f"{row.close:.{specs.price_precision}f}"),
                volume=Quantity.from_str(f"{max(row.volume, specs.lot):.{specs.size_precision}f}"),
                ts_event=stamp,
                ts_init=stamp,
            )
        )
    return bars
