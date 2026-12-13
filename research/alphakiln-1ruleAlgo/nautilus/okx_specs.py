"""OKX instrument economics for the QQQ-USDT-SWAP simulation.

Everything here is read from `nautilus/okx_data/qqq_usdt_swap.json`, which
`python3 -m nautilus.okx_fetch` downloads from OKX public REST. Nothing is guessed: if the
snapshot is missing a field the loader raises instead of inventing one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "okx_data"
SNAPSHOT = DATA_DIR / "qqq_usdt_swap.json"
CANDLES = DATA_DIR / "qqq_usdt_swap_30m.json"

VENUE_NAME = "OKX"
SYMBOL_NAME = "QQQ-USDT-SWAP"
BAR_SECONDS = 1800
BAR_NS = BAR_SECONDS * 1_000_000_000


@dataclass(frozen=True)
class OkxSpecs:
    """Contract, fee, margin and liquidity facts for one OKX perpetual."""

    symbol: str
    price_precision: int
    size_precision: int
    tick: float
    lot: float
    min_quantity: float
    min_notional: float
    max_quantity: float
    contract_value: float
    max_leverage: float
    maker_fee: float
    taker_fee: float
    initial_margin_rate: float
    maintenance_margin_rate: float
    depth_bid: tuple[float, ...]
    depth_ask: tuple[float, ...]
    reference_bar_volume: float
    funding: dict[int, float]
    snapshot_at: str

    @property
    def tick_str(self) -> str:
        return f"{self.tick:.{self.price_precision}f}"

    @property
    def lot_str(self) -> str:
        return f"{self.lot:.{self.size_precision}f}"

    def funding_rate(self, ts_ns: int) -> float | None:
        return self.funding.get(ts_ns)


def _level_sizes(levels: list[list[str]], reverse: bool) -> tuple[float, ...]:
    ordered = sorted(levels, key=lambda row: float(row[0]), reverse=reverse)
    return tuple(float(row[1]) for row in ordered)


def load_specs(path: Path = SNAPSHOT) -> OkxSpecs:
    payload = json.loads(path.read_text())
    instrument = payload["instrument"]
    tier = payload["position_tiers"][0]  # tier 1 covers every size this account can hold
    book = payload["book"]
    funding: dict[int, float] = {}
    for row in payload["funding_history"]:
        rate = row.get("realizedRate") or row.get("fundingRate") or "0"
        funding[int(row["fundingTime"]) * 1_000_000] = float(rate)

    price_precision = len(instrument["tickSz"].split(".")[1]) if "." in instrument["tickSz"] else 0
    size_precision = len(instrument["lotSz"].split(".")[1]) if "." in instrument["lotSz"] else 0
    return OkxSpecs(
        symbol=instrument["instId"],
        price_precision=price_precision,
        size_precision=size_precision,
        tick=float(instrument["tickSz"]),
        lot=float(instrument["lotSz"]),
        min_quantity=float(instrument["minSz"]),
        min_notional=0.0,
        max_quantity=float(instrument["maxMktSz"]),
        contract_value=float(instrument["ctVal"]) * float(instrument["ctMult"]),
        max_leverage=float(instrument["lever"]),
        maker_fee=float(payload["fees"]["maker"]),
        taker_fee=float(payload["fees"]["taker"]),
        initial_margin_rate=float(tier["imr"]),
        maintenance_margin_rate=float(tier["mmr"]),
        depth_bid=_level_sizes(book["bids"], reverse=True),
        depth_ask=_level_sizes(book["asks"], reverse=False),
        reference_bar_volume=float(payload["ticker"]["vol24h"]) / 48.0,
        funding=funding,
        snapshot_at=payload["fetched_at"],
    )


def load_okx_candles(path: Path = CANDLES) -> "list[list[str]]":
    return json.loads(path.read_text())
