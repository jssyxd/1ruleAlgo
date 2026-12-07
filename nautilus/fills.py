"""The fill contract: a fill cannot arrive without a declared role and a declared reference price.

An order's role and the price it is expected to fill at are recorded when the order is submitted,
and a declaration is never removed. A resting stop that the strategy has already cancelled can
still fill, so the role of a fill has to come from what was declared at submission and never from
a collection that cancelling is allowed to mutate.

A bar whose simulated book cannot cover an order prints that order more than once, so a strategy
has to recognise the second print as another piece of the leg the first print opened rather than
as a fill of some other role.

Run:  python3 -m nautilus.fills_check [--results results/nautilus]
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pandas as pd

from nautilus.series import SERIES

TOLERANCE_TICKS = 1
# Prices are compared as floats; every tick in this repo is at least 1e-4, so this only absorbs
# the representation error of a difference that is exactly one tick.
PRICE_EPSILON = 1e-9

# (leg, column holding the declared reference, column holding the fill price)
TRADE_LEGS = (
    ("entry", "entry_trigger_price", "entry_fill_price"),
    ("exit", "exit_reference_price", "exit_fill_price"),
)

# Diagnostics that count a print of an order whose leg was already recorded and finalised; such a
# print is a fill no recorded leg accounts for.
REPEAT_PRINT_COUNTERS = ("entry_prints_after_record", "exit_prints_after_record")


class OrderRole(str, Enum):
    ENTRY = "entry"
    EXIT = "exit"


class FillContractError(RuntimeError):
    """A fill that the declared contract cannot account for."""


class UndeclaredFillError(FillContractError):
    """A fill arrived for an order whose role and reference price were never declared."""


class OffReferenceFillError(FillContractError):
    """A fill landed further from its declared reference price than the tolerance allows."""


class UnexpectedFillRoleError(FillContractError):
    """A fill's declared role contradicts the position state the strategy holds."""


class MissingFillPriceError(FillContractError):
    """A recorded leg carries no fill price, so how far it landed from its reference is unknown."""


class OverfillError(FillContractError):
    """The prints of an order add up to more than the quantity the order was submitted for."""


@dataclass(frozen=True)
class DeclaredFill:
    role: OrderRole
    reference_price: float
    bar_ts: int


class FillContract:
    """Client order id to the role and reference price declared when the order was submitted.

    There is deliberately no way to remove a declaration. Cancelling an order says nothing about
    whether the venue will still fill it, so a cancel must not be able to change what a later fill
    means.
    """

    def __init__(self) -> None:
        self._declared: dict[str, DeclaredFill] = {}

    def declare(self, client_order_id: str, role: OrderRole, reference_price: float, bar_ts: int) -> None:
        if client_order_id in self._declared:
            raise FillContractError(f"{client_order_id} is already declared as an {self._declared[client_order_id].role.value}")
        self._declared[client_order_id] = DeclaredFill(role, reference_price, bar_ts)

    def declared(self, client_order_id: str) -> DeclaredFill:
        try:
            return self._declared[client_order_id]
        except KeyError:
            raise UndeclaredFillError(
                f"fill for {client_order_id} with no declared role or reference price"
            ) from None


def require_within_ticks(
    fill_price: float,
    reference_price: float,
    tick: float,
    label: str,
    tolerance_ticks: int = TOLERANCE_TICKS,
) -> None:
    """Fail unless `fill_price` is within `tolerance_ticks` of the reference declared for it."""
    deviation = abs(fill_price - reference_price)
    if deviation > tolerance_ticks * tick + PRICE_EPSILON:
        raise OffReferenceFillError(
            f"{label} filled at {fill_price}, {deviation / tick:.1f} ticks from its declared "
            f"reference {reference_price}"
        )


def guard_trade_frame(frame: pd.DataFrame, tick: float) -> int:
    """Fail unless every leg in a per-trade frame filled within one tick of its declared reference.

    Returns the number of legs checked.
    """
    checked = 0
    for leg, reference_column, fill_column in TRADE_LEGS:
        for column in (reference_column, fill_column):
            if column not in frame.columns:
                raise FillContractError(f"trade frame has no {column} column")
        reference = frame[reference_column]
        missing = reference.isna()
        if missing.any():
            raise UndeclaredFillError(f"{int(missing.sum())} {leg} legs carry no declared reference price")
        fill = frame[fill_column]
        unfilled = fill.isna()
        if unfilled.any():
            # `NaN > threshold` is False, so an absent fill price would otherwise count as a leg
            # that filled within tolerance.
            raise MissingFillPriceError(f"{int(unfilled.sum())} {leg} legs carry no fill price")
        deviation = (fill - reference).abs()
        breaches = deviation[deviation > TOLERANCE_TICKS * tick + PRICE_EPSILON]
        if not breaches.empty:
            worst = breaches.idxmax()
            raise OffReferenceFillError(
                f"{len(breaches)} of {len(frame)} {leg} legs filled more than {TOLERANCE_TICKS} tick from "
                f"their declared reference; worst {fill[worst]} against "
                f"{reference[worst]} ({breaches[worst] / tick:.1f} ticks)"
            )
        checked += len(frame)
    return checked


def guard_repeat_prints(diagnostics: Mapping[str, int]) -> int:
    """Fail unless every print of an order was accounted for by a recorded leg.

    A strategy that counts a print arriving after its leg was already recorded has dropped a fill
    the contract cannot account for, so the counters are read here rather than only written.
    Returns the number of prints that were dropped, which is always zero when this returns.
    """
    dropped = {name: int(diagnostics[name]) for name in REPEAT_PRINT_COUNTERS if diagnostics.get(name)}
    if dropped:
        raise FillContractError(f"prints arrived after their leg was recorded and were not accounted for: {dropped}")
    return 0


def guard_results_dir(directory: Path) -> int:
    """Guard every `trades_<KEY>.csv` in a results directory; returns the number of legs checked."""
    paths = sorted(directory.glob("trades_*.csv"))
    if not paths:
        raise FillContractError(f"{directory} holds no trades_*.csv")
    checked = 0
    for path in paths:
        key = path.stem.removeprefix("trades_")
        checked += guard_trade_frame(pd.read_csv(path), float(SERIES[key].price_increment))
    return checked
