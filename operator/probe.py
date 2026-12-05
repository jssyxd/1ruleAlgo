"""Catalog probe: confirm one datalake series resolves to real 30-minute parquet bars.

Run as `python3 -m operator.probe --series <KEY>` from the project root. Prints one JSON
object on stdout and exits 0 on success, 2 when the series cannot be resolved.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402

from nautilus.series import LAKE_ROOT, SERIES  # noqa: E402

COLUMNS = ["timestamp", "datetime", "symbol", "timeframe", "bar_type", "ts_event", "volume"]


def probe(key: str) -> dict:
    spec = SERIES[key]
    root = Path(LAKE_ROOT) / spec.lake_path
    files = sorted(root.glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"no parquet files under {root}")
    frame = pd.concat([pd.read_parquet(path, columns=COLUMNS) for path in files], ignore_index=True)
    if frame.empty:
        raise ValueError(f"parquet files under {root} hold no rows")
    stamps = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    unique = frame["ts_event"].nunique()
    return {
        "series": key,
        "proxy": spec.proxy,
        "instrument_kind": spec.instrument_kind,
        "lake_root": str(LAKE_ROOT),
        "lake_path": spec.lake_path,
        "files": len(files),
        "rows": int(len(frame)),
        "unique_ts_event": int(unique),
        "duplicate_ts_event": int(len(frame) - unique),
        "first_timestamp_utc": stamps.min().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_timestamp_utc": stamps.max().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "symbol": str(frame["symbol"].iloc[0]),
        "bar_type": str(frame["bar_type"].iloc[0]),
        "timeframe": str(frame["timeframe"].iloc[0]),
        "volume_all_null": bool(frame["volume"].isna().all()),
        "caveat": spec.caveat,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", required=True, help="key in nautilus.series.SERIES")
    args = parser.parse_args()
    try:
        payload = probe(args.series)
    except Exception as exc:  # reported verbatim, the operator records the real text
        print(json.dumps({"series": args.series, "error": f"{type(exc).__name__}: {exc}"}))
        return 2
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
