"""How much better than its own limit does each entry rung fill?

The session reported that the rungs after the first are marketable by
construction, so most of their fills happen at the minute's open and are better
than the rung's own limit. This measures that from the event log of a fresh
fold: per rung, the number of fills, the number that happened at their own
minute's open, and the mean improvement over the rung's own limit in dollars
per contract.
"""

from __future__ import annotations

import statistics
import sys
from datetime import date

sys.path.insert(0, ".")

from onerule import (
    ContractSpec,
    EntryFilled,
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
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")


def main() -> None:
    bars = to_domain_bars(load_bars("data/Dataset_NQ_1min_2022_2025.csv").bars)
    by_start = {bar.start: bar for bar in bars}
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    row = next(r for r in matrix.scenarios if r.name == "entry_ladder_4_rungs")
    spec = RunSpec(
        config=StrategyConfig(lookback=50, max_entries_per_trade_date=2, risk_dollars=1000.0),
        contract=NQ,
        execution=row.execution,
        calendar=SessionCalendar(),
        filters=row.filters or (FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario="entry_ladder_4_rungs",
        samples=(FULL,),
    )
    _, events = fold(bars, spec)

    per_rung: dict[int, list[float]] = {}
    at_open: dict[int, int] = {}
    for event in events:
        if not isinstance(event, EntryFilled) or event.rung is None:
            continue
        limit = next(
            (
                a.limit_price
                for a in event.rungs
                if a.rung == event.rung and a.limit_price is not None
            ),
            None,
        )
        if limit is None:
            continue
        raw = event.fill.raw_price
        improvement = (limit - raw) if event.side.name == "LONG" else (raw - limit)
        per_rung.setdefault(event.rung, []).append(improvement * NQ.multiplier)
        bar = by_start[event.bar_start]
        if bar.path is not None:
            open_ = float(bar.path[event.fill.minute][0])
            if abs(raw - open_) <= 1e-9:
                at_open[event.rung] = at_open.get(event.rung, 0) + 1

    for rung in sorted(per_rung):
        values = per_rung[rung]
        strictly_better = sum(1 for v in values if v > 1e-9)
        at_limit = sum(1 for v in values if abs(v) <= 1e-9)
        print(
            f"entry rung {rung}: fills={len(values):4d} at the open={at_open.get(rung, 0):4d} "
            f"({at_open.get(rung, 0)/len(values):.1%}) "
            f"mean improvement over its own limit={statistics.mean(values):8.2f} $/contract, "
            f"strictly better={strictly_better/len(values):.3f}, at the limit={at_limit/len(values):.3f}"
        )


if __name__ == "__main__":
    main()
