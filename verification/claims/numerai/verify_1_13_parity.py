"""Claim 1.13: the macro layer reproduces the engine's 30-minute adverse-first variant.

Engine side: run_backtest.py's assumption variant "no_path_adverse_first" replaces
every bar's 1-minute path with None, so the engine falls back to the adverse-first
intrabar rule on 30-minute OHLC. That row is in results/matrix.json.

Macro side: onerule/macro.py run_macro on the same 30-minute bars with the same
rule parameters, the $1,000 stop (50 points at the NQ multiplier of 20) and the
NQ multiplier of 20.

Both sides are timed on the same machine, alternating, so the speedup ratio is
measured rather than quoted.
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
    ExecutionSpec,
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
from onerule.macro import MacroSpec, run_macro
from onerule.filters import KNOWN_FILTERS
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
DATA = "data/Dataset_NQ_1min_2022_2025.csv"


def engine_spec() -> RunSpec:
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
    return RunSpec(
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
        scenario="no_path_adverse_first",
    )


def main() -> None:
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)
    nopath = tuple(replace(bar, path=None) for bar in bars)
    spec = engine_spec()

    state, events = fold(nopath, spec)
    result = BacktestResult(spec=spec, bars=nopath, events=events, final_state=state)
    engine_summary = result.summary(FULL)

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
    macro_result = run_macro(macro_bars, macro_spec)

    # timing, alternating runs so drift favours neither side
    macro_times = []
    engine_times = []
    for _ in range(3):
        t0 = time.perf_counter()
        run_macro(macro_bars, macro_spec)
        macro_times.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        fold(nopath, spec)
        engine_times.append(time.perf_counter() - t0)

    print("ENGINE no-path adverse-first variant")
    print(
        f"  trades={engine_summary.trades} net_dollars={engine_summary.net_dollars:.2f} "
        f"avg={engine_summary.avg_dollars} win={engine_summary.win_rate}"
    )
    print("MACRO layer, same bars, $1,000 stop, multiplier 20")
    print(
        f"  trades={macro_result.trades} net_dollars={macro_result.net_dollars:.2f} "
        f"avg={macro_result.avg_dollars:.2f} win={macro_result.win_rate:.4f}"
    )
    print(
        f"  delta trades={macro_result.trades - engine_summary.trades} "
        f"delta net={macro_result.net_dollars - engine_summary.net_dollars:.2f}"
    )
    print()
    print(f"macro runtime ms: median={statistics.median(macro_times):.3f} runs={[round(t,3) for t in macro_times]}")
    print(
        f"engine runtime s: median={statistics.median(engine_times):.4f} "
        f"runs={[round(t,4) for t in engine_times]}"
    )
    ratio = statistics.median(engine_times) / (statistics.median(macro_times) / 1000.0)
    print(f"speedup = {ratio:.1f}x")


if __name__ == "__main__":
    main()
