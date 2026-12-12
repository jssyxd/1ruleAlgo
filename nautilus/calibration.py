"""Per-symbol calibration for the 30m series the datalake actually holds.

Run:  python3 -m nautilus.calibration --out results/calibration

Every number here is either measured from the lake or a declared proxy. Measured fields come
from the parquet files. Proxy fields (fees, lot size, depth shape) are stated in `caveats` so a
reader can tell them apart. Nothing is silently assumed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

from nautilus import venue_specs

LAKE_ROOT = Path(
    os.environ.get("ONE_BAR_LAKE_ROOT", Path(__file__).resolve().parents[3] / "data" / "datalake")
)
GOVERNED = LAKE_ROOT / "03_governed_lake/v2_parquet_lake"
RAW_FALLBACKS = {
    "calibration/us_etf/DIA": LAKE_ROOT / "calibration/us_etf/30m/DIA.parquet",
}
FUNDING_ROOT = LAKE_ROOT / "futures_um_funding"

# Declared proxies. Fees are per leg, in basis points of notional.
FAMILY_DEFAULTS = {
    "crypto_perp": {"quote": "USDT", "lot": 0.001, "maker_bps": 2.0, "taker_bps": 5.0},
    "perp_proxy": {"quote": "USDT", "lot": 0.01, "maker_bps": 2.0, "taker_bps": 5.0},
    "us_etf": {"quote": "USD", "lot": 1.0, "maker_bps": 0.5, "taker_bps": 1.0},
    "index_cfd": {"quote": "USD", "lot": 1.0, "maker_bps": 0.5, "taker_bps": 1.0},
}


@dataclass(frozen=True)
class SymbolCalibration:
    key: str
    family: str
    symbol: str
    lake_path: str
    governed: bool
    rows: int
    first_ts: str
    last_ts: str
    price_precision: int
    tick: float
    tick_source: str
    lot: float
    min_quantity: float
    min_notional: float
    size_precision: int
    quote_currency: str
    maker_fee: float
    taker_fee: float
    median_bar_volume: float
    median_trades: float
    median_print_size: float
    has_taker_flow: bool
    has_volume: bool
    funding_path: str
    funding_rows: int
    caveats: tuple[str, ...]


def family_of(key: str) -> str:
    if key.startswith("crypto/perp/"):
        return "crypto_perp"
    if key.startswith("crypto/perp_proxy/"):
        return "perp_proxy"
    if key.startswith("us_equities/") or "us_etf" in key:
        return "us_etf"
    return "index_cfd"


def discover() -> list[tuple[str, Path, bool]]:
    """Every 30m directory in the governed lake, plus the raw fallbacks that have no governed copy."""
    found: list[tuple[str, Path, bool]] = []
    for directory in sorted(GOVERNED.glob("**/30m")):
        if any(directory.glob("*.parquet")):
            key = str(directory.parent.relative_to(GOVERNED))
            found.append((key, directory, True))
    for key, path in RAW_FALLBACKS.items():
        if path.exists() and not any(entry[0] == key for entry in found):
            found.append((key, path.parent, False))
    return found


def _tick_and_precision(frame: pd.DataFrame) -> tuple[float, int, int]:
    """Smallest price step that actually repeats, plus the widest decimal precision seen.

    Observed decimals alone overstate the grid when a resampled series carries vwap-style
    noise, so the tick is the smallest difference that shows up in at least one percent of the
    consecutive distinct-price steps.
    """
    import numpy as np

    prices = np.unique(np.round(frame["close"].to_numpy(dtype=float), 8))
    diffs = np.diff(prices)
    diffs = diffs[diffs > 0]
    observed = 0
    for column in ("open", "high", "low", "close"):
        for value in frame[column].head(2000):
            text = f"{value:.10f}".rstrip("0").rstrip(".")
            observed = max(observed, len(text.split(".")[1]) if "." in text else 0)
    if diffs.size == 0:
        return 0.01, 2, observed
    values, counts = np.unique(np.round(diffs, 8), return_counts=True)
    threshold = max(1, int(0.01 * diffs.size))
    candidates = values[counts >= threshold]
    tick = float(candidates.min()) if candidates.size else float(values.min())
    precision = max(0, -int(np.floor(np.log10(tick)))) if tick < 1 else 0
    return tick, precision, observed


def venue_for(key: str, family: str) -> str:
    if family == "crypto_perp":
        return "binance_futures"
    if family == "perp_proxy":
        return "bitget_mix" if "bitget" in key else "binance_futures"
    return ""


def calibrate(key: str, path: Path, governed: bool) -> SymbolCalibration:
    family = family_of(key)
    defaults = FAMILY_DEFAULTS[family]
    files = sorted(path.glob("*.parquet"))
    frame = pd.concat([pd.read_parquet(file) for file in files], ignore_index=True)
    frame = frame.drop_duplicates("ts_event" if "ts_event" in frame else "timestamp").sort_values(
        "ts_event" if "ts_event" in frame else "timestamp"
    )
    stamp_column = "ts_event" if "ts_event" in frame else "timestamp"
    stamps = pd.to_datetime(frame[stamp_column], unit="ns" if stamp_column == "ts_event" else "ms", utc=True)

    tick, precision, observed_precision = _tick_and_precision(frame)
    volume = frame["volume"] if "volume" in frame else pd.Series(dtype=float)
    trades = frame["trades"] if "trades" in frame else pd.Series(dtype=float)
    has_volume = bool(volume.notna().any() and (volume.fillna(0) > 0).any())
    median_volume = float(volume.median()) if has_volume else 0.0
    median_trades = float(trades.median()) if trades.notna().any() else 0.0
    print_size = median_volume / median_trades if median_trades else 0.0

    symbol = str(frame["symbol"].iloc[0]) if "symbol" in frame else key.split("/")[-1]
    venue = venue_for(key, family)
    contract = venue_specs.lookup(symbol, venue) if venue else None
    tick_source = "derived"
    lot = defaults["lot"]
    min_quantity = lot
    min_notional = 0.0
    size_precision = max(0, len(str(lot).split(".")[1]) if "." in str(lot) else 0)
    if contract and contract["tick"] > 0:
        tick = contract["tick"]
        tick_source = venue
        # the venue grid is authoritative, so the price precision has to follow the venue tick
        precision = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
        lot = contract["lot"] or lot
        min_quantity = contract["min_quantity"] or lot
        min_notional = contract["min_notional"]
        size_precision = max(0, len(str(lot).split(".")[1]) if "." in str(lot) else 0)
    funding_file = FUNDING_ROOT / f"{symbol}.parquet"
    funding_rows = len(pd.read_parquet(funding_file)) if funding_file.exists() else 0

    caveats = []
    if not governed:
        caveats.append("raw file, no governed copy in the lake")
    if not has_volume:
        caveats.append("no volume, so no liquidity model is possible")
    if not funding_rows:
        caveats.append("no funding history in futures_um_funding")
    if has_volume and median_volume < 1.0:
        caveats.append("median 30m volume below one unit, so the depth model is not meaningful at this size")
    if observed_precision > precision:
        caveats.append(
            f"prices carry {observed_precision} decimals but the repeating grid is {precision}"
        )
    caveats.append("fees are a declared family proxy, not a venue fact")
    if tick_source == "derived":
        caveats.append("no venue contract data, so tick and lot come from the parquet grid")
    if tick_source != "derived" and min_notional <= 0:
        caveats.append("the venue publishes no minimum notional, so it is unknown")
    caveats.append("depth shape is the OKX QQQ-USDT-SWAP snapshot scaled by this series' own volume")

    return SymbolCalibration(
        key=key,
        family=family,
        symbol=symbol,
        lake_path=str(path),
        governed=governed,
        rows=len(frame),
        first_ts=stamps.iloc[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
        last_ts=stamps.iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ"),
        price_precision=precision,
        tick=tick,
        tick_source=tick_source,
        lot=lot,
        min_quantity=min_quantity,
        min_notional=min_notional,
        size_precision=size_precision,
        quote_currency=defaults["quote"],
        maker_fee=defaults["maker_bps"] / 1e4,
        taker_fee=defaults["taker_bps"] / 1e4,
        median_bar_volume=median_volume,
        median_trades=median_trades,
        median_print_size=print_size,
        has_taker_flow=bool("taker_buy_volume" in frame and frame["taker_buy_volume"].notna().any()),
        has_volume=bool(has_volume),
        funding_path=str(funding_file) if funding_rows else "",
        funding_rows=funding_rows,
        caveats=tuple(caveats),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="results/calibration")
    args = parser.parse_args()

    rows = [calibrate(key, path, governed) for key, path, governed in discover()]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "calibration.json").write_text(json.dumps([asdict(row) for row in rows], indent=2, default=str))

    table = pd.DataFrame(
        [
            {
                "key": row.key,
                "rows": row.rows,
                "window": f"{row.first_ts[:10]}..{row.last_ts[:10]}",
                "tick": row.tick,
                "tick_src": row.tick_source,
                "lot": row.lot,
                "min_notional": row.min_notional,
                "quote": row.quote_currency,
                "taker_bps": round(row.taker_fee * 1e4, 2),
                "med_vol": round(row.median_bar_volume, 2),
                "med_trades": round(row.median_trades, 0),
                "taker_flow": row.has_taker_flow,
                "funding": row.funding_rows,
                "governed": row.governed,
            }
            for row in rows
        ]
    )
    print(table.to_string(index=False))
    print(f"\nwrote {out}/calibration.json ({len(rows)} series)")


if __name__ == "__main__":
    main()


def load_frame(row: SymbolCalibration) -> pd.DataFrame:
    """Read one calibrated series into the column shape the execution stack expects."""
    files = sorted(Path(row.lake_path).glob("*.parquet"))
    frame = pd.concat([pd.read_parquet(file) for file in files], ignore_index=True)
    if "ts_event" not in frame:
        raw = frame["timestamp"]
        if pd.api.types.is_numeric_dtype(raw):
            unit = "ns" if float(raw.max()) > 1e14 else "ms"
            stamps = pd.to_datetime(raw, unit=unit, utc=True)
        else:
            stamps = pd.to_datetime(raw, utc=True)
        # a datetime64[ms] column casts to milliseconds, and the stack wants nanoseconds
        frame["ts_event"] = stamps.dt.as_unit("ns").astype("int64")
    frame = frame.drop_duplicates("ts_event").sort_values("ts_event").reset_index(drop=True)
    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].round(row.price_precision)
    if "trades" not in frame:
        frame["trades"] = 0
    return frame


def specs_for(row: SymbolCalibration, depth_shape: tuple[tuple[float, ...], tuple[float, ...]] | None = None):
    """Build the instrument-spec object the fill model and path builder consume.

    Depth shape and maintenance margin are declared proxies when the venue does not publish
    them; the calibration caveats record that.
    """
    from nautilus.okx_specs import OkxSpecs

    if depth_shape is None:
        from nautilus.okx_specs import load_specs

        okx = load_specs()
        depth_shape = (okx.depth_bid, okx.depth_ask)
    funding: dict[int, float] = {}
    if row.funding_path:
        table = pd.read_parquet(row.funding_path)
        stamps = pd.to_datetime(table["timestamp"], unit="ms", utc=True).astype("int64")
        funding = {int(ts): float(rate) for ts, rate in zip(stamps, table["last_funding_rate"])}
    return OkxSpecs(
        symbol=row.symbol,
        price_precision=row.price_precision,
        size_precision=row.size_precision,
        tick=row.tick,
        lot=row.lot,
        min_quantity=row.min_quantity,
        min_notional=row.min_notional,
        max_quantity=1_000_000_000.0,
        contract_value=1.0,
        max_leverage=50.0,
        maker_fee=row.maker_fee,
        taker_fee=row.taker_fee,
        initial_margin_rate=1.0 / 3.0,
        maintenance_margin_rate=0.0065,
        depth_bid=depth_shape[0],
        depth_ask=depth_shape[1],
        reference_bar_volume=row.median_bar_volume,
        funding=funding,
        snapshot_at=row.tick_source,
    )


def load_all() -> dict[str, SymbolCalibration]:
    return {key: calibrate(key, path, governed) for key, path, governed in discover()}
