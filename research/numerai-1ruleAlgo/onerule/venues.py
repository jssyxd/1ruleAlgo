"""Published venue fee and latency rules, parsed at the boundary.

Every rate here is what a venue published on the read date in the file, at the
lowest tier a new account would pay. The fingerprint travels into the results, so
a row can be traced to the table it came from.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .fees import FeeModel
from .strategy import fingerprint_of

DEFAULT_PATH = Path("strategy/venues.json")


@dataclass(frozen=True, slots=True)
class Venue:
    name: str
    market: str
    fees: FeeModel
    maker_place_delay_ms: int
    taker_place_delay_ms: int
    cancel_delay_ms: int
    source: str
    note: str


@dataclass(frozen=True, slots=True)
class VenueTable:
    read_on: str
    venues: Mapping[str, Venue]
    fingerprint: str


def load_venues(path: str | Path = DEFAULT_PATH) -> VenueTable:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    venues: dict[str, Venue] = {}
    for name, values in document["venues"].items():
        fees = FeeModel(
            maker_rate=float(values["maker_rate"]),
            taker_rate=float(values["taker_rate"]),
            maker_per_contract=float(values["maker_per_contract"]),
            taker_per_contract=float(values["taker_per_contract"]),
        )
        delays = (
            int(values["maker_place_delay_ms"]),
            int(values["taker_place_delay_ms"]),
            int(values["cancel_delay_ms"]),
        )
        if min(delays) < 0:
            raise ValueError(f"venue {name} has a negative delay")
        source = str(values["source"])
        if not source:
            raise ValueError(f"venue {name} has no source")
        venues[name] = Venue(
            name=name,
            market=str(values["market"]),
            fees=fees,
            maker_place_delay_ms=delays[0],
            taker_place_delay_ms=delays[1],
            cancel_delay_ms=delays[2],
            source=source,
            note=str(values.get("note", "")),
        )
    return VenueTable(
        read_on=str(document["read_on"]),
        venues=venues,
        fingerprint=fingerprint_of(document),
    )
