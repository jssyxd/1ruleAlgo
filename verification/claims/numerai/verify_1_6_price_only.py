"""Claim 1.6, second reading: the entry ladder with each rung charged at its own limit.

Two counterfactuals are run on the shipped entry-ladder scenario:

1. The session's own patch: every limit fill in the engine returns its own limit
   price instead of the better of the limit and the minute's open. This also
   changes the liquidity label and lets the opposing stop preempt a fill, so it
   is a change to the engine's fill rule, not only to a price.

2. A price-only counterfactual: the entry ladder's fill price is replaced by the
   rung's own limit price, and nothing else changes. The fill minute, the
   liquidity label and the stop precedence stay exactly as the engine decided
   them, so this isolates the price the claim is about. The exit is untouched.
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
        config=StrategyConfig(lookback=50, max_entries_per_trade_date=2, risk_dollars=1000.0),
        contract=ContractSpec("NQ", 20.0, 0.25),
        execution=row.execution,
        calendar=SessionCalendar(),
        filters=row.filters or (FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario="entry_ladder_4_rungs",
        samples=(FULL,),
    )

    def rep(tag, events):
        s = BacktestResult(spec=spec, bars=bars, events=events, final_state=None).summary(FULL)
        print(
            f"{tag:52s} trades={s.trades:5d} net=${s.net_dollars:12,.2f} "
            f"avg=${(s.avg_dollars or 0):9,.2f} pf={s.profit_factor} "
            f"rungs={dict(s.entry_ladder_rung_fills)} maker={s.maker_fills} taker={s.taker_fills} "
            f"violations={len(audit_log(events, spec))}"
        )
        return s

    _, ev = fold(bars, spec)
    rep("shipped", ev)

    # ---- 1. the session's patch of the fill rule
    original_limit_fill_raw = X.limit_fill_raw

    def strict(side, limit, ohl):
        o, h, l = ohl
        if side is X.Side.LONG:
            return limit if l <= limit else None
        return limit if h >= limit else None

    X.limit_fill_raw = strict
    try:
        _, ev2 = fold(bars, spec)
    finally:
        X.limit_fill_raw = original_limit_fill_raw
    rep("1. session patch: every limit fill at its own limit", ev2)

    # ---- 2. price only: the entry ladder's fill price becomes the rung's limit
    original_resolve = X._resolve_entry_ladder

    def resolve_priced_at_limit(order, side, touch_minute, path, contract, execution):
        outcome = original_resolve(order, side, touch_minute, path, contract, execution)
        if not isinstance(outcome, X.EntryFill) or outcome.rung is None:
            return outcome
        limit = next(
            (a.limit_price for a in outcome.rungs if a.rung == outcome.rung and a.limit_price is not None),
            None,
        )
        if limit is None or abs(limit - outcome.fill.raw_price) <= 1e-9:
            return outcome
        # keep the engine's fill minute, liquidity and walk; only the price changes
        return X._entry_fill(
            outcome.side,
            limit,
            outcome.fill.liquidity,
            outcome.fill.minute,
            outcome.touch_minute,
            outcome.walk,
            order,
            contract,
            execution,
            rung=outcome.rung,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
        )

    X._resolve_entry_ladder = resolve_priced_at_limit
    try:
        _, ev3 = fold(bars, spec)
    finally:
        X._resolve_entry_ladder = original_resolve
    rep("2. price only: entry rungs charged at their own limit", ev3)

    # ---- 3. price only, rung 1 and above only
    def resolve_priced_at_limit_rungs_1plus(order, side, touch_minute, path, contract, execution):
        outcome = original_resolve(order, side, touch_minute, path, contract, execution)
        if not isinstance(outcome, X.EntryFill) or outcome.rung is None or outcome.rung < 1:
            return outcome
        limit = next(
            (a.limit_price for a in outcome.rungs if a.rung == outcome.rung and a.limit_price is not None),
            None,
        )
        if limit is None or abs(limit - outcome.fill.raw_price) <= 1e-9:
            return outcome
        return X._entry_fill(
            outcome.side,
            limit,
            outcome.fill.liquidity,
            outcome.fill.minute,
            outcome.touch_minute,
            outcome.walk,
            order,
            contract,
            execution,
            rung=outcome.rung,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
        )

    X._resolve_entry_ladder = resolve_priced_at_limit_rungs_1plus
    try:
        _, ev4 = fold(bars, spec)
    finally:
        X._resolve_entry_ladder = original_resolve
    rep("3. price only: entry rungs 1+ charged at their own limit", ev4)


if __name__ == "__main__":
    main()
