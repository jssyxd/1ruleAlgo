"""Everything that must be fixed before a run. The hard limits are checked here."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from .calendar import SessionCalendar
from .domain import BAR_SECONDS, MAX_ENTRIES_PER_TRADE_DATE, ContractSpec
from .execute import EntryPolicy, ExecutionSpec
from .filters import FilterRow, resolve

MAX_RISK_DOLLARS = 1000.0
MAX_RISK_BUDGET_DOLLARS = 100000.0


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    """How one trade's risk is expressed.

    The two questions are separate, and a rule answers them separately:
    whether the trade carries a price stop, and how many contracts it holds.

    `stop` is where that stop sits:

    * `fixed_dollars` is the source's rule: a resting stop `risk_dollars` from
      the fill. On NQ that is 50 points, inside the median bar's own range, so
      ordinary movement reaches it rather than a loss, and DESIGN.md puts its
      cost at $48,030 over the sample.
    * `atr` is the same distance scaled by the market's own volatility: a
      number of average true ranges from the fill, so the stop sits outside
      ordinary movement in every regime instead of inside it in one.
    * `none` is no price stop at all.

    `size` is how many contracts the trade holds:

    * `fixed` is a number the trader sets by hand.
    * `budget` derives the count from a dollar budget and the volatility: one
      contract carries `atr_multiple` average true ranges of risk, which in
      dollars is `atr_multiple * atr_points * multiplier`, and the budget
      divided by that is the count. A larger ATR means fewer contracts, so the
      dollars one trade carries stay near the budget instead of tracking the
      instrument's volatility.

    `min_contracts` is 1 because a rule that drops trades is a filter, and the
    filters measured in this project did not survive out of sample. The size
    varies; the set of trades does not.
    """

    stop: Literal["fixed_dollars", "atr", "none"] = "fixed_dollars"
    size: Literal["fixed", "budget"] = "fixed"
    fixed_contracts: int = 1
    budget_dollars: float = 1000.0
    atr_multiple: float = 1.0
    atr_period: int = 14
    min_contracts: int = 1
    max_contracts: int = 8

    def __post_init__(self) -> None:
        if not 0 < self.budget_dollars <= MAX_RISK_BUDGET_DOLLARS:
            raise ValueError(
                "budget_dollars must be above 0 and at most %d" % MAX_RISK_BUDGET_DOLLARS
            )
        if self.fixed_contracts < 1:
            raise ValueError("fixed_contracts must be at least 1 contract")
        if self.atr_multiple <= 0:
            raise ValueError("atr_multiple must be above 0")
        if self.atr_period < 1:
            raise ValueError("atr_period must be at least 1 bar")
        if self.min_contracts < 1:
            raise ValueError("min_contracts must be at least 1 contract")
        if self.max_contracts < self.min_contracts:
            raise ValueError("max_contracts must be at least min_contracts")

    @property
    def has_stop(self) -> bool:
        return self.stop != "none"

    @property
    def is_sized(self) -> bool:
        return self.size == "budget"

    def stop_distance_points(self, atr_points: float | None, fixed_points: float) -> float | None:
        """How far the stop sits from the fill, in points, or None when there is none.

        A `fixed_dollars` stop is the same distance in every regime, because
        the source states it in dollars. An `atr` stop needs the ATR of the
        bars that have already closed, so it is None until that ATR exists.
        """
        if self.stop == "none":
            return None
        if self.stop == "atr":
            if atr_points is None or atr_points <= 0:
                return None
            return self.atr_multiple * atr_points
        return fixed_points

    def contracts_for(self, atr_points: float | None, multiplier: float) -> int:
        """How many contracts the trade holds.

        A fixed count is the trader's own number. A budget count divides the
        budget by what one contract risks, which is `atr_multiple` average true
        ranges of the market in dollars.
        """
        if self.size == "fixed":
            return self.fixed_contracts
        if atr_points is None or atr_points <= 0:
            return self.min_contracts
        risk_per_contract = self.atr_multiple * atr_points * multiplier
        if risk_per_contract <= 0:
            return self.min_contracts
        count = int(self.budget_dollars // risk_per_contract)
        return max(self.min_contracts, min(self.max_contracts, count))


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    """The source's parameters, with its hard limits enforced as invariants."""

    lookback: int = 50
    max_entries_per_trade_date: int = MAX_ENTRIES_PER_TRADE_DATE
    risk_dollars: float = 1000.0
    both_sides: Literal["skip", "adverse_first"] = "skip"
    allow_entry_in_exit_bar: bool = False

    def __post_init__(self) -> None:
        if self.lookback < 1:
            raise ValueError("lookback must be at least 1 bar")
        if not 1 <= self.max_entries_per_trade_date <= MAX_ENTRIES_PER_TRADE_DATE:
            raise ValueError("max_entries_per_trade_date must be 1..%d" % MAX_ENTRIES_PER_TRADE_DATE)
        if not 0 < self.risk_dollars <= MAX_RISK_DOLLARS:
            raise ValueError("risk_dollars must be above 0 and at most %d" % MAX_RISK_DOLLARS)


@dataclass(frozen=True, slots=True)
class SampleWindow:
    """Inclusive trade-date range a summary is computed over. No defaults."""

    start: date
    end: date
    label: str

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("sample window ends before it starts")

    def contains(self, trade_date: date) -> bool:
        return self.start <= trade_date <= self.end


@dataclass(frozen=True, slots=True)
class RunSpec:
    config: StrategyConfig
    contract: ContractSpec
    execution: ExecutionSpec
    calendar: SessionCalendar
    risk: RiskPolicy = RiskPolicy()
    filters: tuple[FilterRow, ...] = ()
    bar_seconds: int = BAR_SECONDS
    samples: tuple[SampleWindow, ...] = field(default_factory=tuple)
    scenario: str = "custom"

    def __post_init__(self) -> None:
        """At most 2 entries per trade date is a property of the rows, not a branch."""
        for row in self.filters:
            resolve(row)
        caps = [row for row in self.filters if row.name == "daily_entry_cap"]
        if len(caps) != 1:
            raise ValueError("a run needs exactly one daily_entry_cap filter row")
        offsets = [row for row in self.filters if row.name == "entry_limit_offset_ticks"]
        if len(offsets) > 1:
            raise ValueError("only one entry_limit_offset_ticks row can apply to a bar")
        if offsets and self.execution.entry is EntryPolicy.STOP_AT_LEVEL:
            raise ValueError("only a resting entry limit can be offset")

    @property
    def cap_row(self) -> FilterRow:
        return next(row for row in self.filters if row.name == "daily_entry_cap")

    @property
    def max_entries(self) -> int:
        """The cap the source states, read from the row that enforces it."""
        return int(self.cap_row.params["max_entries"])

    @property
    def offset_ticks(self) -> int:
        for row in self.filters:
            if row.name == "entry_limit_offset_ticks":
                return int(row.params["ticks"])
        return 0

    @property
    def range_history(self) -> int:
        """How many earlier ranges the volatility row needs, 0 when no row reads them."""
        return max(
            (
                int(row.params["history"])
                for row in self.filters
                if row.name == "range_above_median"
            ),
            default=0,
        )
