"""Authoritative contract specs for the venues the lake's 30m series come from.

Run:  python3 -m nautilus.venue_specs   (refreshes nautilus/okx_data/venue_specs.json)

Binance futures and Bitget mix publish tick size, lot step, minimum quantity and minimum
notional. The lake's derived price grid is not always the venue grid, so a calibration that
only reads the parquet can understate the spread. The snapshot is committed so runs stay
reproducible offline.
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

SNAPSHOT = Path(__file__).resolve().parent / "okx_data" / "venue_specs.json"


def _get(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch() -> dict:
    specs: dict[str, dict] = {}
    futures = _get("https://fapi.binance.com/fapi/v1/exchangeInfo")
    for row in futures["symbols"]:
        filters = {item["filterType"]: item for item in row["filters"]}
        price = filters.get("PRICE_FILTER", {})
        lot = filters.get("LOT_SIZE", {})
        notional = filters.get("MIN_NOTIONAL", {})
        specs[f"binance_futures:{row['symbol']}"] = {
            "venue": "binance_futures",
            "symbol": row["symbol"],
            "tick": float(price.get("tickSize", 0) or 0),
            "lot": float(lot.get("stepSize", 0) or 0),
            "min_quantity": float(lot.get("minQty", 0) or 0),
            "min_notional": float(notional.get("notional", 0) or 0),
            "quote_currency": row.get("quoteAsset", ""),
            "contract_type": row.get("contractType", ""),
        }
    time.sleep(0.2)
    mix = _get("https://api.bitget.com/api/v2/mix/market/contracts?productType=USDT-FUTURES")
    for row in mix["data"]:
        place = int(row.get("pricePlace", 0) or 0)
        end_step = float(row.get("priceEndStep", 1) or 1)
        specs[f"bitget_mix:{row['symbol']}"] = {
            "venue": "bitget_mix",
            "symbol": row["symbol"],
            "tick": end_step * 10.0**-place,
            "lot": float(row.get("sizeMultiplier", 0) or 0),
            "min_quantity": float(row.get("minTradeNum", 0) or 0),
            "min_notional": 0.0,
            "quote_currency": row.get("quoteCoin", ""),
            "contract_type": row.get("symbolType", ""),
        }
    payload = {"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "specs": specs}
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(payload, indent=1))
    return payload


def load() -> dict:
    if not SNAPSHOT.exists():
        return {"fetched_at": "", "specs": {}}
    return json.loads(SNAPSHOT.read_text())


def lookup(symbol: str, venue: str) -> dict | None:
    return load()["specs"].get(f"{venue}:{symbol}")


if __name__ == "__main__":
    payload = fetch()
    print(f"wrote {SNAPSHOT} with {len(payload['specs'])} contracts at {payload['fetched_at']}")
