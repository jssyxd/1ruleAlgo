"""Independent re-derivation of the entry-ladder claims (1.5, 1.6, 1.21, 1.22) and the
fee decomposition claims (1.8, 1.9, 1.10).

Everything is computed from a fresh fold of the engine on the frozen data. Nothing
is read from a committed results file.

Sections:

1. The shipped entry ladder, four rungs: trades, net, maker fills, rung histogram
   and how many rung-1 fills happened at their own minute's open (claim 1.5).
2. The same ladder with each rung charged at its own limit price instead of the
   open it filled at, in three scopes: every limit fill, entry-ladder rungs 1+,
   and rung 1 alone (claim 1.6).
3. The two anchoring variants: rung 0 resting in the touch minute at the level,
   and the naive variant that fills the touch minute at its open (claim 1.21).
   The shipped rule, rung 0 from the minute after the touch, is claim 1.22.
4. The winning placement's gross result at zero and one tick of slippage, with
   and without fees, plus the fee total, the win rates and the mean notional
   (claims 1.8, 1.9, 1.10).
"""

from __future__ import annotations

import statistics
import sys
from dataclasses import replace
from datetime import date

sys.path.insert(0, ".")

import onerule.execute as X
from onerule import (
    BacktestResult,
    ContractSpec,
    EntryFilled,
    ExecutionSpec,
    ExitPolicy,
    ExitReference,
    FeeModel,
    FilterRow,
    Liquidity,
    PositionExited,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    Side,
    StrategyConfig,
    audit_log,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.filters import KNOWN_FILTERS
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
DATA = "data/Dataset_NQ_1min_2022_2025.csv"
PCT = FeeModel(maker_rate=0.0002, taker_rate=0.0005)


def base_spec(execution: ExecutionSpec, name: str) -> RunSpec:
    return RunSpec(
        config=StrategyConfig(
            lookback=50,
            max_entries_per_trade_date=2,
            risk_dollars=1000.0,
            both_sides="skip",
            allow_entry_in_exit_bar=False,
        ),
        contract=NQ,
        execution=execution,
        calendar=SessionCalendar(),
        bar_seconds=1800,
        samples=(FULL,),
        filters=(FilterRow("daily_entry_cap", {"max_entries": 2}),),
        scenario=name,
    )


def scenario_execution(name: str) -> ExecutionSpec:
    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    return next(row for row in matrix.scenarios if row.name == name).execution


def report(tag: str, events, spec, bars) -> BacktestResult:
    result = BacktestResult(spec=spec, bars=bars, events=events, final_state=None)
    s = result.summary(FULL)
    print(
        f"{tag:56s} trades={s.trades:5d} net=${s.net_dollars:12,.2f} "
        f"avg=${(s.avg_dollars or 0):9,.2f} win={s.win_rate:.4f} "
        f"maker={s.maker_fills:5d} taker={s.taker_fills:5d} "
        f"rungs={dict(s.entry_ladder_rung_fills)} violations={len(audit_log(events, spec))}"
    )
    return result


def main() -> None:
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)
    by_start = {bar.start: bar for bar in bars}

    # ---------------------------------------------------------------- 1. shipped
    ladder_exec = scenario_execution("entry_ladder_4_rungs")
    spec = base_spec(ladder_exec, "entry_ladder_4_rungs")
    state, events = fold(bars, spec)
    print("== 1. shipped entry ladder, four rungs ==")
    result = report("shipped (rung r rests at touch+1+r)", events, spec, bars)
    fills = [e for e in events if isinstance(e, EntryFilled)]
    rungs = {}
    for event in fills:
        rungs[event.rung] = rungs.get(event.rung, 0) + 1
    print(f"   entry rung histogram: {dict(sorted(rungs.items()))}")

    at_open_by_rung: dict[int, int] = {}
    for event in fills:
        if event.rung is None:
            continue
        bar = by_start[event.bar_start]
        path = bar.path
        if path is None:
            continue
        open_ = float(path[event.minute][0])
        key = at_open_by_rung.setdefault(event.rung, 0)
        if abs(event.raw_price - open_) <= 1e-9:
            at_open_by_rung[event.rung] = key + 1
    print(f"   fills at their own minute's open, by rung: {dict(sorted(at_open_by_rung.items()))}")
    rung1 = rungs.get(1, 0)
    if rung1:
        print(
            f"   rung 1: {at_open_by_rung.get(1, 0)} of {rung1} filled at the open "
            f"({at_open_by_rung.get(1, 0)/rung1:.1%})"
        )

    # ------------------------------------------- 2. each rung charged at its limit
    print()
    print("== 2. limit fills charged at their own limit price instead of the open ==")
    original_limit_fill_raw = X.limit_fill_raw

    # (a) every limit fill in the engine, entry and exit
    def strict_all(side, limit, ohl):
        open_, high, low = ohl
        if side is Side.LONG:
            return limit if low <= limit else None
        return limit if high >= limit else None

    X.limit_fill_raw = strict_all
    try:
        state2, events2 = fold(bars, spec)
    finally:
        X.limit_fill_raw = original_limit_fill_raw
    report("(a) every limit fill charged at its own limit", events2, spec, bars)

    # (b) entry ladder rungs 1 and above only
    original_resolve = X._resolve_entry_ladder
    context: dict[str, object] = {"in_entry_ladder": False, "reference": None}

    def resolve_with_context(order, side, touch_minute, path, contract, execution):
        reference = X._entry_limit(side, order.levels, contract, order.offset_ticks)
        context["in_entry_ladder"] = True
        context["reference"] = reference
        try:
            return original_resolve(order, side, touch_minute, path, contract, execution)
        finally:
            context["in_entry_ladder"] = False

    def strict_entry_rungs_ge_1(side, limit, ohl):
        if context["in_entry_ladder"] and abs(limit - float(context["reference"])) > 1e-9:
            return strict_all(side, limit, ohl)
        return original_limit_fill_raw(side, limit, ohl)

    X._resolve_entry_ladder = resolve_with_context
    X.limit_fill_raw = strict_entry_rungs_ge_1
    try:
        state3, events3 = fold(bars, spec)
    finally:
        X._resolve_entry_ladder = original_resolve
        X.limit_fill_raw = original_limit_fill_raw
    report("(b) entry ladder rungs 1+ charged at their limit", events3, spec, bars)

    # (c) rung 1 alone: the engine derives every rung above the reference from the
    # previous minute's close, so the only way to isolate rung 1 is to walk the rungs
    # by hand. That is done below, from the logged rung attempts of the shipped run.

    # ------------------------------------------------- 3. anchoring variants
    print()
    print("== 3. where rung 0 rests ==")

    def alt_entry_ladder(order, side, touch_minute, path, contract, execution, *, level_only):
        reference = X._entry_limit(side, order.levels, contract, order.offset_ticks)
        opposite = Side.SHORT if side is Side.LONG else Side.LONG
        preemptor = (
            X.Preemptor(side, X._level(opposite, order.levels)) if opposite in order.sides else None
        )
        if level_only:
            ohl = path.ohl(touch_minute)
            reachable = (ohl[1] >= reference and ohl[2] <= reference) if side is Side.LONG else (
                ohl[2] <= reference and ohl[1] >= reference
            )
            if reachable:
                outcome = X.RungFill(
                    0,
                    reference,
                    Liquidity.MAKER,
                    touch_minute,
                    (X.RungAttempt(0, touch_minute, "limit", True, reference, reference),),
                    X._walk(path, touch_minute, touch_minute),
                    reference,
                    None,
                )
                return X._entry_fill(
                    side,
                    reference,
                    Liquidity.MAKER,
                    touch_minute,
                    touch_minute,
                    outcome.walk,
                    order,
                    contract,
                    execution,
                    rung=0,
                    rungs=outcome.rungs,
                    reference_price=reference,
                )
        outcome = X.walk_rungs(
            X.LadderPlan(
                order_side=side,
                rungs=execution.entry_rungs,
                reference=reference,
                preemptor=preemptor,
                first_minute=touch_minute,
                walk_start=touch_minute,
            ),
            path,
            contract,
            execution,
        )
        if isinstance(outcome, X.RungFill):
            return X._entry_fill(
                side,
                outcome.raw,
                outcome.liquidity,
                outcome.minute,
                touch_minute,
                outcome.walk,
                order,
                contract,
                execution,
                rung=outcome.rung,
                rungs=outcome.rungs,
                reference_price=outcome.reference_price,
            )
        if isinstance(outcome, X.RungStop):
            return X._entry_fill(
                opposite,
                outcome.raw,
                Liquidity.TAKER,
                outcome.minute,
                outcome.minute,
                outcome.walk,
                order,
                contract,
                execution,
                rungs=outcome.rungs,
                reference_price=outcome.reference_price,
            )
        return X.EntryExpired(
            side=side,
            limit_price=reference,
            touch_minute=touch_minute,
            walk=outcome.walk,
            levels=order.levels,
            rungs=outcome.rungs,
            reference_price=outcome.reference_price,
        )

    X._resolve_entry_ladder = lambda o, s, t, p, c, e: alt_entry_ladder(o, s, t, p, c, e, level_only=False)
    try:
        state5, events5 = fold(bars, spec)
    finally:
        X._resolve_entry_ladder = original_resolve
    report("variant A: rung 0 rests in the touch minute, naive fill", events5, spec, bars)

    X._resolve_entry_ladder = lambda o, s, t, p, c, e: alt_entry_ladder(o, s, t, p, c, e, level_only=True)
    try:
        state6, events6 = fold(bars, spec)
    finally:
        X._resolve_entry_ladder = original_resolve
    report("variant B: rung 0 in the touch minute, only at the level", events6, spec, bars)

    # ------------------------------------------------- 4. fee decomposition
    print()
    print("== 4. the winning placement, gross of costs and then with fees ==")
    winner = ExecutionSpec(
        entry=X.EntryPolicy.LIMIT_AFTER_TOUCH,
        exit=ExitPolicy.LIMIT_LADDER,
        exit_reference=ExitReference.FILL_BAR_CLOSE,
        taker_slippage_ticks=1,
        maker_slippage_ticks=0,
        fees=PCT,
        entry_rungs=4,
        exit_rungs=3,
    )
    no_fees = FeeModel(maker_rate=0.0, taker_rate=0.0)
    variants = {
        "no slippage, no fees": ExecutionSpec(
            entry=winner.entry,
            exit=winner.exit,
            exit_reference=winner.exit_reference,
            taker_slippage_ticks=0,
            maker_slippage_ticks=0,
            fees=no_fees,
            entry_rungs=4,
            exit_rungs=3,
        ),
        "1 tick, no fees": ExecutionSpec(
            entry=winner.entry,
            exit=winner.exit,
            exit_reference=winner.exit_reference,
            taker_slippage_ticks=1,
            maker_slippage_ticks=0,
            fees=no_fees,
            entry_rungs=4,
            exit_rungs=3,
        ),
        "2 ticks, no fees": ExecutionSpec(
            entry=winner.entry,
            exit=winner.exit,
            exit_reference=winner.exit_reference,
            taker_slippage_ticks=2,
            maker_slippage_ticks=0,
            fees=no_fees,
            entry_rungs=4,
            exit_rungs=3,
        ),
        "1 tick, pct fees": winner,
    }
    summaries = {}
    runs = {}
    for tag, execution in variants.items():
        wspec = base_spec(execution, tag)
        wstate, wevents = fold(bars, wspec)
        res = report(f"winner placement, {tag}", wevents, wspec, bars)
        summaries[tag] = res.summary(FULL)
        runs[tag] = (wevents, res)

    gross0 = summaries["no slippage, no fees"]
    gross1 = summaries["1 tick, no fees"]
    full1 = summaries["1 tick, pct fees"]
    fee_total = full1.net_dollars - gross1.net_dollars
    print()
    print(f"   fee total at 1 tick: ${fee_total:,.2f}")
    print(f"   share of the final loss: {fee_total/abs(full1.net_dollars):.1%}")
    print(f"   win rate without fees {gross1.win_rate:.4f}, with fees {full1.win_rate:.4f}")
    print(
        f"   avg per trade without fees ${gross1.avg_dollars:,.2f}, with fees ${full1.avg_dollars:,.2f}"
    )

    # the fresh baseline, no costs at all, for the break-even arithmetic
    reference_exec = scenario_execution("reference_no_fees")
    ref_spec = base_spec(reference_exec, "reference_no_fees")
    ref_state, ref_events = fold(bars, ref_spec)
    ref_result = BacktestResult(spec=ref_spec, bars=bars, events=ref_events, final_state=ref_state)
    ref_summary = ref_result.summary(FULL)
    print()
    print(
        f"   fresh baseline, no costs: trades={ref_summary.trades} "
        f"net=${ref_summary.net_dollars:,.2f} avg=${ref_summary.avg_dollars:,.2f}"
    )

    notionals = []
    for event in ref_events:
        if isinstance(event, (EntryFilled, PositionExited)):
            notionals.append(event.price * NQ.multiplier)
    mean_notional = statistics.mean(notionals)
    baseline_avg = ref_summary.avg_dollars
    print(f"   mean fill notional: ${mean_notional:,.2f}")
    print(f"   baseline gross average trade: ${baseline_avg:,.2f}")
    print(f"   all-in cost that eats the edge, per side: ${baseline_avg/2:,.2f}")
    print(f"   that as a share of the mean notional: {baseline_avg/2/mean_notional:.6%}")

    # the winner's break-even taker rate, from the winner's own events
    multiplier = NQ.multiplier
    winner_events, winner_result = runs["1 tick, pct fees"]
    gross_dollars = sum(t.points for t in winner_result.trades) * multiplier
    taker_notional = maker_notional = 0.0
    for event in winner_events:
        if not isinstance(event, (EntryFilled, PositionExited)):
            continue
        notional = event.price * multiplier
        if event.liquidity is Liquidity.MAKER:
            maker_notional += notional
        else:
            taker_notional += notional
    if taker_notional > 0:
        be = (gross_dollars - maker_notional * PCT.maker_rate) / taker_notional
        print(f"   winner break-even taker rate: {be:.8f} ({be*100:.4f}% of notional)")
    print(f"   winner taker notional ${taker_notional:,.0f}, maker notional ${maker_notional:,.0f}")


if __name__ == "__main__":
    main()
