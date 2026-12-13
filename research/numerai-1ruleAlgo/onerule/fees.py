"""Fees. A fill pays the maker or the taker rate on its own notional.

The rate is a fraction of notional, where notional is the executed price times
the contract multiplier, plus an optional dollar amount per contract per side.
Both components exist because a percentage schedule and a futures commission are
different shapes of the same cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Liquidity(Enum):
    MAKER = "maker"
    TAKER = "taker"


@dataclass(frozen=True, slots=True)
class FeeModel:
    maker_rate: float = 0.0
    taker_rate: float = 0.0
    maker_per_contract: float = 0.0
    taker_per_contract: float = 0.0

    def __post_init__(self) -> None:
        if min(self.maker_rate, self.taker_rate, self.maker_per_contract, self.taker_per_contract) < 0:
            raise ValueError("fee components cannot be negative")

    def fee(self, liquidity: Liquidity, price: float, multiplier: float) -> float:
        """Dollars one fill costs on one contract."""
        maker = liquidity is Liquidity.MAKER
        rate = self.maker_rate if maker else self.taker_rate
        per_contract = self.maker_per_contract if maker else self.taker_per_contract
        return price * multiplier * rate + per_contract
