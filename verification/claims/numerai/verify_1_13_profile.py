"""What limits the macro layer's runtime, and what limits the engine's.

A perf claim needs the limiter, not just the number. This profiles one macro
run and one engine fold with cProfile and prints the top functions by
cumulative time, so the report can say what each side is actually spending
time on.
"""

from __future__ import annotations

import cProfile
import io
import pstats
import sys
from dataclasses import replace
from datetime import date

sys.path.insert(0, ".")

from macro_ablation import nq_bars
from onerule import (
    ContractSpec,
    FilterRow,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    StrategyConfig,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.filters import KNOWN_FILTERS
from onerule.macro import MacroSpec, run_macro
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")


def top(title: str, func, count: int = 8) -> None:
    profiler = cProfile.Profile()
    profiler.enable()
    func()
    profiler.disable()
    stream = io.StringIO()
    pstats.Stats(profiler, stream=stream).sort_stats("cumulative").print_stats(count)
    print(f"=== {title}")
    print("\n".join(stream.getvalue().splitlines()[4 : 4 + count + 6]))
    print()


def main() -> None:
    bars = to_domain_bars(load_bars("data/Dataset_NQ_1min_2022_2025.csv").bars)
    nopath = tuple(replace(bar, path=None) for bar in bars)
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
    spec = RunSpec(
        config=StrategyConfig(
            lookback=50, max_entries_per_trade_date=2, risk_dollars=1000.0
        ),
        contract=ContractSpec("NQ", 20.0, 0.25),
        execution=reference.execution,
        calendar=SessionCalendar(),
        bar_seconds=1800,
        samples=(FULL,),
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario="profile",
    )
    macro_bars = nq_bars()
    macro_spec = MacroSpec(
        lookback=50,
        hold_bars=1,
        risk_dollars=1000.0,
        multiplier=20.0,
        max_entries_per_day=2,
        stop="points",
        session="all",
        regime="none",
        both_sides="skip",
    )
    top("macro layer, one run", lambda: run_macro(macro_bars, macro_spec))
    top("engine fold, 30-minute bars only", lambda: fold(nopath, spec))


if __name__ == "__main__":
    main()
