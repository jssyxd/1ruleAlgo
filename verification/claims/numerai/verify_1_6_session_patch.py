"""Claim 1.6, fifth reading: the session's patch with the liquidity rule of that day.

The 12-05 measurement patched the engine's limit fill rule so a limit always
fills at its own price. On the code as it stands now that patch also flips the
liquidity label, because a rung is taker only when its fill price equals the
minute's open, and a limit charged at its own price is no longer the open. The
fee saving then swamps the price effect.

At the time of the measurement the liquidity label came from the marketable
test: a limit the market opened at or beyond was taker, one the market had to
travel to was maker. This script reproduces the session's patch with that rule
restored, so the number can be compared like for like.

It also shows the effect of the stop-precedence change: with the patched fill
rule a rung that used to fill at the open no longer counts as at the open, so
the opposing stop can take the bar before the fill. Both are on or off here.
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
    Liquidity,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    Side,
    StrategyConfig,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.filters import KNOWN_FILTERS
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")


def walk_rungs_patched(plan, path, contract, execution, *, marketable_rule: bool, keep_at_open: bool):
    """The engine's walk with the limit rung's price changed to its own limit."""
    order_side, tick = plan.order_side, contract.tick
    reference = contract.round_to_tick(plan.reference)
    last = plan.rungs - 1
    attempts: list[X.RungAttempt] = []
    for rung in range(plan.rungs):
        minute = plan.first_minute + rung
        if minute >= len(path):
            break
        ohl = path.ohl(minute)
        open_ = ohl[0]
        if rung and execution.cancel_delay_ms > 0:
            outgoing = attempts[-1]
            raw = X.limit_fill_raw(order_side, outgoing.limit_price, ohl)
            if raw is not None and abs(raw - open_) <= 1e-9:
                attempts.append(
                    X.RungAttempt(
                        outgoing.rung,
                        minute,
                        "limit",
                        True,
                        outgoing.limit_price,
                        outgoing.derived_from,
                    )
                )
                return X.RungFill(
                    outgoing.rung,
                    open_,
                    Liquidity.TAKER,
                    minute,
                    tuple(attempts),
                    X._walk(path, plan.walk_first, minute),
                    reference,
                    plan.terminal_price,
                )
        market = rung == last
        delay = execution.taker_place_delay_ms if market else execution.maker_place_delay_ms
        if market:
            source = limit = None
        elif rung == 0:
            source, limit = plan.reference, reference
        else:
            source = contract.round_to_tick(path.close_before(minute))
            limit = source + tick if order_side is Side.LONG else source - limit
        if market:
            raw, at_open = (
                ((ohl[1] if order_side is Side.LONG else ohl[2]), False)
                if delay
                else (open_, True)
            )
        else:
            raw = X.limit_fill_raw(order_side, limit, ohl)
            at_open = raw is not None and abs(raw - open_) <= 1e-9
            if at_open and delay > 0:
                raw = limit if ohl[2] <= limit <= ohl[1] else None
                at_open = False
        if not at_open and plan.preemptor is not None:
            raw_stop = X.stop_fill_raw(
                plan.preemptor.side, plan.preemptor.price, ohl, at_fill_minute=False
            )
            if raw_stop is not None:
                attempts.append(
                    X.RungAttempt(
                        rung, minute, "market" if market else "limit", False, limit, source
                    )
                )
                return X.RungStop(
                    raw_stop,
                    minute,
                    tuple(attempts),
                    X._walk(path, plan.walk_first, minute),
                    reference,
                    plan.terminal_price,
                )
        if market:
            attempts.append(X.RungAttempt(rung, minute, "market", True, None, None))
            return X.RungFill(
                rung,
                raw,
                Liquidity.TAKER,
                minute,
                tuple(attempts),
                X._walk(path, plan.walk_first, minute),
                reference,
                plan.terminal_price,
            )
        attempts.append(X.RungAttempt(rung, minute, "limit", raw is not None, limit, source))
        if raw is not None:
            price = limit
            if marketable_rule:
                marketable = open_ <= limit if order_side is Side.LONG else open_ >= limit
                liquidity = Liquidity.TAKER if marketable else Liquidity.MAKER
            else:
                liquidity = Liquidity.TAKER if at_open else Liquidity.MAKER
            return X.RungFill(
                rung,
                price,
                liquidity,
                minute,
                tuple(attempts),
                X._walk(path, plan.walk_first, minute),
                reference,
                plan.terminal_price,
            )
    return X.RungDegraded(
        tuple(attempts),
        X._unfilled_walk(path, plan.walk_first, len(path) - 1),
        reference,
        plan.terminal_price,
    )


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
            f"{tag:58s} trades={s.trades:5d} net=${s.net_dollars:12,.2f} "
            f"avg=${(s.avg_dollars or 0):9,.2f} pf={s.profit_factor:.3f} "
            f"rungs={dict(s.entry_ladder_rung_fills)} maker={s.maker_fills} taker={s.taker_fills}"
        )

    _, ev = fold(bars, spec)
    rep("shipped", ev)

    original_walk = X.walk_rungs
    for tag, marketable in (
        ("limit at its own limit, marketable liquidity rule", True),
        ("limit at its own limit, today's at-open liquidity rule", False),
    ):
        def patched(plan, path, contract, execution, marketable=marketable):
            return walk_rungs_patched(
                plan,
                path,
                contract,
                execution,
                marketable_rule=marketable,
                keep_at_open=True,
            )

        X.walk_rungs = patched
        try:
            _, ev2 = fold(bars, spec)
        finally:
            X.walk_rungs = original_walk
        rep(tag, ev2)


if __name__ == "__main__":
    main()
