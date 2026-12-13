"""Where does the engine's quoted 8 s go?

The audit says the event engine takes about 8 s for the NQ sample and the macro
layer 12.7 ms, a 630x ratio. On this machine the fold alone is far faster, so
every stage of the engine run is timed separately: the fold, the audit, the
projection and the summary. That shows what the 8 s can and cannot be.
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
    BacktestResult,
    ContractSpec,
    FilterRow,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    StrategyConfig,
    audit_log,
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

    macro_ms, fold_s, audit_s, project_s, summary_s, nopath_fold_s = [], [], [], [], [], []
    for _ in range(3):
        t0 = time.perf_counter()
        run_macro(macro_bars, macro_spec)
        macro_ms.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        state, events = fold(bars, spec)
        fold_s.append(time.perf_counter() - t0)

        t0 = time.perf_counter()
        violations = audit_log(events, spec)
        audit_s.append(time.perf_counter() - t0)

        t0 = time.perf_counter()
        result = BacktestResult(spec=spec, bars=bars, events=events, final_state=state)
        trades = result.trades
        project_s.append(time.perf_counter() - t0)

        t0 = time.perf_counter()
        summary = result.summary(FULL)
        summary_s.append(time.perf_counter() - t0)

        t0 = time.perf_counter()
        fold(nopath, spec)
        nopath_fold_s.append(time.perf_counter() - t0)

    m = statistics.median(macro_ms)
    print(f"macro layer             ms {statistics.median(macro_ms):8.3f}  {[round(t,3) for t in macro_ms]}")
    print(f"engine fold (paths)      s {statistics.median(fold_s):8.4f}  {[round(t,4) for t in fold_s]}")
    print(f"engine audit_log         s {statistics.median(audit_s):8.4f}  {[round(t,4) for t in audit_s]}")
    print(f"engine trade projection  s {statistics.median(project_s):8.4f}  {[round(t,4) for t in project_s]}")
    print(f"engine summary           s {statistics.median(summary_s):8.4f}  {[round(t,4) for t in summary_s]}")
    print(f"engine fold (no path)    s {statistics.median(nopath_fold_s):8.4f}  {[round(t,4) for t in nopath_fold_s]}")
    total = statistics.median(fold_s) + statistics.median(audit_s)
    print()
    print(f"engine full run (fold+audit) s {total:.4f} -> speedup vs macro {total/(m/1000):.1f}x")
    print(f"engine fold only              s {statistics.median(fold_s):.4f} -> speedup vs macro {statistics.median(fold_s)/(m/1000):.1f}x")
    print(f"quoted 8 s / 12.7 ms ratio = {8.0/0.0127:.0f}x")


if __name__ == "__main__":
    main()
