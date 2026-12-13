"""Where the engine's quoted 8 s comes from.

The audit says the event engine takes about 8 s for the NQ sample and the macro
layer 12.7 ms, a 630x ratio. This times every stage the engine run goes
through, including the CSV load the runner pays before any bar is walked, so
the 8 s can be located or not located.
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

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")


def main() -> None:
    load_s: list[float] = []
    bars = None
    for _ in range(3):
        t0 = time.perf_counter()
        barset = load_bars("data/Dataset_NQ_1min_2022_2025.csv")
        load_s.append(time.perf_counter() - t0)
    print(f"load the 1-minute CSV            s {statistics.median(load_s):8.4f}  {[round(t,3) for t in load_s]}")

    t0 = time.perf_counter()
    bars = to_domain_bars(barset.bars)
    convert_s = time.perf_counter() - t0
    print(f"convert to domain bars           s {convert_s:8.4f}")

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

    macro_ms, fold_s, fold_nopath_s = [], [], []
    for _ in range(3):
        t0 = time.perf_counter()
        run_macro(macro_bars, macro_spec)
        macro_ms.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        fold(bars, spec)
        fold_s.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        fold(nopath, spec)
        fold_nopath_s.append(time.perf_counter() - t0)

    m = statistics.median(macro_ms)
    p = statistics.median(fold_s)
    n = statistics.median(fold_nopath_s)
    print(f"macro layer                      ms {m:8.3f}  {[round(t,3) for t in macro_ms]}")
    print(f"engine fold, 1-minute paths      s {p:8.4f}  {[round(t,3) for t in fold_s]}")
    print(f"engine fold, 30-minute bars only s {n:8.4f}  {[round(t,3) for t in fold_nopath_s]}")
    print()
    print(f"macro layer with its CSV load would be {statistics.median(load_s) + m/1000:.4f} s")
    print(f"engine load + fold, 30m bars only: {statistics.median(load_s) + n:.4f} s")
    print(f"  -> ratio {(statistics.median(load_s) + n)/(m/1000):.1f}x")
    print(f"engine load + fold, 1-minute paths: {statistics.median(load_s) + p:.4f} s")
    print(f"  -> ratio {(statistics.median(load_s) + p)/(m/1000):.1f}x")
    print(f"fold only, 30m bars: {n/(m/1000):.1f}x, 1-minute paths: {p/(m/1000):.1f}x")


if __name__ == "__main__":
    main()
