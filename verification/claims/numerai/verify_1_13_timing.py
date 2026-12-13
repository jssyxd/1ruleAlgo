"""Timing side of claim 1.13: the macro layer against the event engine.

The audit quotes 12.7 ms for the macro layer and about 8 s for the engine, a 630x
ratio. Two engine runs are timed on the same 34,959 NQ bars:

* the engine with the 1-minute paths intact (the reference scenario), which is
  the walk the audit describes, and
* the engine on the same bars with the paths removed, which is the variant the
  macro layer reproduces trade for trade.

Both are timed alternating with the macro run so drift favours neither side.
"""

from __future__ import annotations

import statistics
import sys
import time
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

NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
DATA = "data/Dataset_NQ_1min_2022_2025.csv"


def main() -> None:
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)
    nopath = tuple(replace(bar, path=None) for bar in bars)
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
    spec = RunSpec(
        config=StrategyConfig(
            lookback=50,
            max_entries_per_trade_date=2,
            risk_dollars=1000.0,
            both_sides="skip",
            allow_entry_in_exit_bar=False,
        ),
        contract=NQ,
        execution=reference.execution,
        calendar=SessionCalendar(),
        bar_seconds=1800,
        samples=(FULL,),
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario="timing",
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

    macro_ms: list[float] = []
    engine_path_s: list[float] = []
    engine_nopath_s: list[float] = []
    for _ in range(3):
        t0 = time.perf_counter()
        run_macro(macro_bars, macro_spec)
        macro_ms.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        fold(bars, spec)
        engine_path_s.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        fold(nopath, spec)
        engine_nopath_s.append(time.perf_counter() - t0)

    m = statistics.median(macro_ms)
    p = statistics.median(engine_path_s)
    n = statistics.median(engine_nopath_s)
    print(f"macro runtime ms   median={m:.3f} runs={[round(t,3) for t in macro_ms]}")
    print(f"engine with paths s median={p:.4f} runs={[round(t,4) for t in engine_path_s]}")
    print(f"engine no path    s median={n:.4f} runs={[round(t,4) for t in engine_nopath_s]}")
    print(f"speedup vs engine with 1-minute paths = {p/(m/1000):.1f}x")
    print(f"speedup vs engine on the same no-path bars = {n/(m/1000):.1f}x")
    print(f"ratio implied by the claim (12.7 ms vs 8 s) = {8.0/0.0127:.0f}x")


if __name__ == "__main__":
    main()
