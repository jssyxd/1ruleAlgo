"""Fetch the OKX public data the OKX simulation is calibrated from.

Run:  python3 -m nautilus.okx_fetch

Writes two files under `nautilus/okx_data/`:

* `qqq_usdt_swap.json`      instrument spec, fee schedule, position tiers, live ticker and
                            50-level order book snapshot, funding-rate history.
* `qqq_usdt_swap_30m.json`  OKX's own 30m candles, used only to measure the basis between the
                            OKX instrument and the Binance QQQUSDT proxy in the datalake.

Everything is public REST; no API key is used.
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

INSTRUMENT = "QQQ-USDT-SWAP"
BASE = "https://www.okx.com/api/v5"
DATA_DIR = Path(__file__).resolve().parent / "okx_data"

# OKX regular-user (LV1) USDT-margined perpetual schedule. Source: OKX fee page, checked
# 2026-11-04 (spot 0.08%/0.10%, perpetual 0.02%/0.05%).
MAKER_FEE = 0.0002
TAKER_FEE = 0.0005


def get(path: str, **params: object) -> list[dict]:
    query = "&".join(f"{key}={value}" for key, value in params.items())
    url = f"{BASE}{path}" + (f"?{query}" if query else "")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    if payload.get("code") != "0":
        raise RuntimeError(f"OKX error for {url}: {payload}")
    return payload["data"]


def fetch_funding(start_ms: int) -> list[dict]:
    rows: list[dict] = []
    after = ""
    while True:
        batch = get("/public/funding-rate-history", instId=INSTRUMENT, limit=100, **({"after": after} if after else {}))
        if not batch:
            break
        rows.extend(batch)
        after = batch[-1]["fundingTime"]
        if int(after) < start_ms:
            break
        time.sleep(0.15)
    return rows


def fetch_candles(start_ms: int) -> list[list[str]]:
    rows: list[list[str]] = []
    after = ""
    while True:
        batch = get(
            "/market/history-candles",
            instId=INSTRUMENT,
            bar="30m",
            limit=100,
            **({"after": after} if after else {}),
        )
        if not batch:
            break
        rows.extend(batch)
        after = batch[-1][0]
        if int(after) <= start_ms:
            break
        time.sleep(0.15)
    return rows


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    instruments = get("/public/instruments", instType="SWAP")
    instrument = next(row for row in instruments if row["instId"] == INSTRUMENT)
    tiers = get("/public/position-tiers", instType="SWAP", tdMode="cross", uly="QQQ-USDT")
    ticker = get("/market/ticker", instId=INSTRUMENT)[0]
    book = get("/market/books", instId=INSTRUMENT, sz=50)[0]
    funding = fetch_funding(start_ms=1786363200000)  # 2026-08-10T12:00Z, first datalake bar

    snapshot = {
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "instrument": instrument,
        "fees": {
            "maker": MAKER_FEE,
            "taker": TAKER_FEE,
            "source": "OKX regular user (LV1) USDT-margined perpetual schedule",
        },
        "position_tiers": tiers,
        "ticker": ticker,
        "book": book,
        "funding_history": funding,
    }
    (DATA_DIR / "qqq_usdt_swap.json").write_text(json.dumps(snapshot, indent=1))

    candles = fetch_candles(start_ms=1786363200000)
    (DATA_DIR / "qqq_usdt_swap_30m.json").write_text(json.dumps(candles))
    print(
        f"wrote {DATA_DIR}/qqq_usdt_swap.json ({len(funding)} funding rows) "
        f"and qqq_usdt_swap_30m.json ({len(candles)} candles)"
    )


if __name__ == "__main__":
    main()
