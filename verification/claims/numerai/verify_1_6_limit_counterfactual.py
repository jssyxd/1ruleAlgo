"""Claim 1.6: the entry ladder with each limit charged at its own limit price.

This is the counterfactual the 12-05 session ran: patch the engine's limit fill
rule so a limit always fills at its own price instead of at the better of its
limit and the minute's open, then re-run the shipped entry-ladder scenario.

The script is the session's own measurement, re-run against the repo as it
stands now, so the number can be compared like for like.
"""

from __future__ import annotations

import sys
from datetime import date

sys.path.insert(0, ".")

import onerule.execute as X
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
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")


def main() -> None:
    bars = to_domain_bars(load_bars("data/Dataset_NQ_1min_2022_2025.csv").bars)
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    row = next(r for r in matrix.scenarios if r.name == "entry_ladder_4_rungs")
    spec = RunSpec(
        config=StrategyConfig(
            lookback=50, max_entries_per_trade_date=2, risk_dollars=1000.0
        ),
        contract=ContractSpec("NQ", 20.0, 0.25),
        execution=row.execution,
        calendar=SessionCalendar(),
        filters=row.filters or (FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario="x",
        samples=(FULL,),
    )

    def rep(tag, events):
        s = BacktestResult(spec=spec, bars=bars, events=events, final_state=None).summary(FULL)
        print(
            f"{tag:48s} trades={s.trades:5d} net=${s.net_dollars:12,.0f} pf={s.profit_factor} "
            f"rungs={dict(s.entry_ladder_rung_fills)} maker={s.maker_fills} taker={s.taker_fills} "
            f"violations={len(audit_log(events, spec))}"
        )
        return s

    _, ev = fold(bars, spec)
    rep("shipped", ev)

    orig_fill = X.limit_fill_raw

    def strict(side, limit, ohl):
        o, h, l = ohl
        if side is X.Side.LONG:
            return limit if l <= limit else None
        return limit if h >= limit else None

    X.limit_fill_raw = strict
    try:
        _, ev2 = fold(bars, spec)
    finally:
        X.limit_fill_raw = orig_fill
    rep("limit fills charged at the limit (no improvement)", ev2)


if __name__ == "__main__":
    main()
