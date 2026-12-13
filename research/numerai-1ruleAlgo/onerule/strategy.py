"""The frozen strategy file. Parse it at the boundary, then trust the types.

The fingerprint travels into every result, so a number can be traced to the exact
file it came from. Changing the file changes the fingerprint.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .spec import StrategyConfig

DEFAULT_PATH = Path("strategy/one_rule_one_bar.json")


@dataclass(frozen=True, slots=True)
class FrozenStrategy:
    name: str
    source_url: str
    published: str
    config: StrategyConfig
    bar_seconds: int
    fingerprint: str
    document: Mapping[str, object]


def fingerprint_of(document: Mapping[str, object]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def load_strategy(path: str | Path = DEFAULT_PATH) -> FrozenStrategy:
    """Read the frozen strategy. Every field is validated by the types it lands in."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    params = document["parameters"]
    config = StrategyConfig(
        lookback=int(params["lookback_bars"]),
        max_entries_per_trade_date=int(params["max_entries_per_trade_date"]),
        risk_dollars=float(params["risk_dollars"]),
        both_sides=params["both_sides"],
        allow_entry_in_exit_bar=bool(params["allow_entry_in_exit_bar"]),
    )
    source = document["source"]
    return FrozenStrategy(
        name=str(document["name"]),
        source_url=str(source["url"]),
        published=str(source["published"]),
        config=config,
        bar_seconds=int(params["bar_seconds"]),
        fingerprint=fingerprint_of(document),
        document=document,
    )
