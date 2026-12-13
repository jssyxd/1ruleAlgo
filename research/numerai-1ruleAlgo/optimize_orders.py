"""Search the order-placement space under the requested costs, then validate the winner.

The grid below is fixed before any run. Fees are the requested schedule, maker 0.02%
and taker 0.05% of notional. Slippage is 1 or 2 ticks per taker fill and none for a
maker fill. The winner is chosen on 2023 and 2024 and checked on 2025, so no
placement is picked from the window it is judged on.

Writes results/optimization.json.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from onerule import (
    BacktestResult,
    ContractSpec,
    EntryFilled,
    EntryPolicy,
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
    StrategyConfig,
    audit_log,
    fold,
    load_bars,
    load_strategy,
    to_domain_bars,
)

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
RESULTS = Path("results")
NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
FEES = FeeModel(maker_rate=0.0002, taker_rate=0.0005)
CAP = FilterRow("daily_entry_cap", {"max_entries": 2})
STRATEGY = load_strategy()
WINDOWS = (
    SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full"),
    SampleWindow(date(2022, 12, 27), date(2023, 12, 31), "2023"),
    SampleWindow(date(2024, 1, 1), date(2024, 12, 31), "2024"),
    SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "2025"),
)
CHOICE = (WINDOWS[1], WINDOWS[2])
HOLDOUT = WINDOWS[3]

# Pre-registered grid. Every entry shape is paired with every exit shape, at both
# slippage levels, so the ranking cannot be read off a cherry-picked pairing.
ENTRIES: tuple[tuple[str, EntryPolicy, int, int], ...] = (
    ("stop", EntryPolicy.STOP_AT_LEVEL, 4, 0),
    ("limit", EntryPolicy.LIMIT_AFTER_TOUCH, 4, 0),
    ("limit_better1", EntryPolicy.LIMIT_AFTER_TOUCH, 4, 1),
    ("ladder4", EntryPolicy.ENTRY_LADDER, 4, 0),
    ("ladder4_better1", EntryPolicy.ENTRY_LADDER, 4, 1),
)
EXITS: tuple[tuple[str, ExitPolicy, ExitReference | None], ...] = (
    ("next_open", ExitPolicy.MARKET_AT_NEXT_OPEN, None),
    ("next_close", ExitPolicy.MARKET_AT_NEXT_CLOSE, None),
    ("ladder_entry_price", ExitPolicy.LIMIT_LADDER, ExitReference.ENTRY_PRICE),
    ("ladder_bar_close", ExitPolicy.LIMIT_LADDER, ExitReference.FILL_BAR_CLOSE),
    ("ladder_next_open", ExitPolicy.LIMIT_LADDER, ExitReference.SUCCESSOR_OPEN),
)
SLIPPAGE = (1, 2)


def build_spec(
    entry: EntryPolicy,
    exit_policy: ExitPolicy,
    reference: ExitReference | None,
    entry_rungs: int,
    offset_ticks: int,
    taker_slippage: int,
    name: str,
) -> RunSpec:
    execution = ExecutionSpec(
        entry=entry,
        exit=exit_policy,
        exit_reference=reference,
        taker_slippage_ticks=taker_slippage,
        maker_slippage_ticks=0,
        fees=FEES,
        entry_rungs=entry_rungs,
        exit_rungs=3,
    )
    filters = [CAP]
    if offset_ticks:
        filters.append(FilterRow("entry_limit_offset_ticks", {"ticks": offset_ticks}))
    return RunSpec(
        config=StrategyConfig(
            lookback=STRATEGY.config.lookback,
            max_entries_per_trade_date=STRATEGY.config.max_entries_per_trade_date,
            risk_dollars=STRATEGY.config.risk_dollars,
            both_sides=STRATEGY.config.both_sides,
            allow_entry_in_exit_bar=STRATEGY.config.allow_entry_in_exit_bar,
        ),
        contract=NQ,
        execution=execution,
        calendar=SessionCalendar(),
        bar_seconds=STRATEGY.bar_seconds,
        samples=WINDOWS,
        filters=tuple(filters),
        scenario=name,
    )


def break_even_taker_rate(result: BacktestResult, maker_rate: float) -> float | None:
    """The taker rate, as a fraction of notional, at which this placement nets zero.

    Fees scale linearly with the rate, so one solve is enough: the gross dollars less
    the maker fees at the fixed maker rate, over the notional the taker fills traded.
    """
    multiplier = result.spec.contract.multiplier
    gross = sum(trade.points for trade in result.trades) * multiplier
    taker_notional = maker_notional = 0.0
    for event in result.events:
        if not isinstance(event, (EntryFilled, PositionExited)):
            continue
        notional = event.price * multiplier
        if event.liquidity is Liquidity.MAKER:
            maker_notional += notional
        else:
            taker_notional += notional
    if taker_notional <= 0:
        return None
    return (gross - maker_notional * maker_rate) / taker_notional


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    bars = to_domain_bars(load_bars(DATA).bars)
    rows: list[dict[str, object]] = []
    for entry_name, entry, entry_rungs, offset in ENTRIES:
        for exit_name, exit_policy, reference in EXITS:
            for slippage in SLIPPAGE:
                name = f"{entry_name}__{exit_name}__slip{slippage}"
                spec = build_spec(
                    entry, exit_policy, reference, entry_rungs, offset, slippage, name
                )
                state, events = fold(bars, spec)
                result = BacktestResult(spec=spec, bars=bars, events=events, final_state=state)
                violations = audit_log(events, spec)
                full = result.summary(WINDOWS[0])
                choice = [result.summary(window) for window in CHOICE]
                holdout = result.summary(HOLDOUT)
                rows.append(
                    {
                        "name": name,
                        "entry": entry_name,
                        "exit": exit_name,
                        "taker_slippage_ticks": slippage,
                        "violations": len(violations),
                        "full": full.as_row(),
                        "choice_net_dollars": sum(s.net_dollars for s in choice),
                        "choice_trades": sum(s.trades for s in choice),
                        "holdout": holdout.as_row(),
                        "maker_fills": full.maker_fills,
                        "taker_fills": full.taker_fills,
                        "break_even_taker_rate": break_even_taker_rate(result, FEES.maker_rate),
                    }
                )
                print(
                    f"{name:44s} full net={full.net_dollars:12.2f} "
                    f"choice={rows[-1]['choice_net_dollars']:12.2f} "
                    f"holdout={holdout.net_dollars:12.2f} v={len(violations)}"
                )
    rows.sort(key=lambda row: row["choice_net_dollars"], reverse=True)
    payload = {
        "strategy_fingerprint": STRATEGY.fingerprint,
        "fees": {"maker_rate": FEES.maker_rate, "taker_rate": FEES.taker_rate},
        "choice_windows": [window.label for window in CHOICE],
        "holdout_window": HOLDOUT.label,
        "rows": rows,
    }
    (RESULTS / "optimization.json").write_text(json.dumps(payload, indent=1) + "\n")
    print()
    print("top five by the choice windows:")
    for row in rows[:5]:
        print(
            f"  {row['name']:44s} choice={row['choice_net_dollars']:12.2f} "
            f"holdout={row['holdout']['net_dollars']:12.2f}"
        )


if __name__ == "__main__":
    main()
