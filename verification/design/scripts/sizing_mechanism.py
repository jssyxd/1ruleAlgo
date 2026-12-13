"""Whether the sized rule's gain is risk management or an artifact.

The sized rule gave a bigger book and a better Sharpe. Two things have to be
settled before that can be called risk management, and both are decided here by
measurement rather than by argument.

First, a flat book scaled up is not a comparison. Doubling every trade scales
the mean and the deviation of the per-trade stream by the same factor, so a
two-contract book's Sharpe is identical to a one-contract book's by
construction. The sized rule has to beat that identity: it must show a better
Sharpe at the same or lower drawdown than the flat book it is compared with.

Second, the sized rule's gain must come from the volatility ordering. If the
contract counts were shuffled across the same trades, so that the calm trades
got the calm-market sizes and the wild trades got the wild-market sizes, the
result would be the same as the rule's. If the result improves when the sizes
are handed out in the opposite order, then the rule is not doing what it says
and the gain is an artifact of mixing sizes. If the gain vanishes when the
sizes are shuffled at random, the ordering is what carries it.

The ATR of every entry is recorded on the fill event, so the counterfactuals
are computed from the same trades and the same prices: only the number of
contracts changes, which is exactly the question.

A third measurement explains why the out-of-sample year behaves the way it
does: the rule only bites when the budget buys more than one contract, so how
often that happens depends on the year's volatility. That is reported for
every year of the sample.
"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# The scripts live beside the repositories, not inside one, so the repository
# that holds `onerule` is found from this file: upwards first, then into the
# `research` directory that sits beside them.
_HERE = Path(__file__).resolve().parent
_CANDIDATES: list[Path] = []
for _LEVEL in _HERE.parents:
    _CANDIDATES.append(_LEVEL)
    _CANDIDATES.extend(sorted(_LEVEL.glob("research/*")))
for _CANDIDATE in _CANDIDATES:
    if (_CANDIDATE / "onerule" / "spec.py").exists():
        sys.path.insert(0, str(_CANDIDATE))
        break

from onerule import (  # noqa: E402
    BacktestResult,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.domain import EntryFilled  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402
from run_backtest import build_spec  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing")
MULTIPLIER = 20.0
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
EXEC = next(row for row in matrix.scenarios if row.name == "reference_no_fees").execution

FLAT = RiskPolicy(stop="none")
SIZED = RiskPolicy(
    stop="none",
    size="budget",
    budget_dollars=1000.0,
    atr_multiple=1.0,
    atr_period=14,
    max_contracts=4,
)


def run(bars, risk):
    spec = replace(build_spec(EXEC), risk=risk)
    state, events = fold(bars, spec)
    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


def book_stats(dollars):
    if len(dollars) < 2:
        return {"net": sum(dollars), "sharpe": 0.0, "max_dd": 0.0}
    mean = sum(dollars) / len(dollars)
    variance = sum((v - mean) ** 2 for v in dollars) / (len(dollars) - 1)
    equity = peak = drawdown = 0.0
    for value in dollars:
        equity += value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity - peak)
    return {
        "net": round(sum(dollars), 2),
        "sharpe": round(mean / variance**0.5, 4) if variance > 0 else 0.0,
        "max_dd": round(drawdown, 2),
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)

    flat = run(bars, FLAT)
    sized = run(bars, SIZED)

    atr_by_bar = {}
    for event in sized.events:
        if isinstance(event, EntryFilled) and event.atr_points is not None:
            atr_by_bar[event.bar_start] = event.atr_points

    # The same trade set, three contract-count assignments.
    trades = sized.trades
    points = {t.entry_bar_start: t.points for t in trades}
    atrs = []
    missing = 0
    for trade in trades:
        atr = atr_by_bar.get(trade.entry_bar_start)
        if atr is None:
            missing += 1
            atr = 0.0
        atrs.append(atr)
    if missing:
        print(f"  note: {missing} trades had no ATR on the fill event; treated as 0")

    def dollars_for(counts):
        return [points[t.entry_bar_start] * MULTIPLIER * c for t, c in zip(trades, counts)]

    rule_counts = [t.contracts for t in trades]
    order_by_atr = sorted(range(len(trades)), key=lambda i: atrs[i])
    reversed_counts = [0] * len(trades)
    for rank, index in enumerate(order_by_atr):
        reversed_counts[index] = rule_counts[order_by_atr[len(order_by_atr) - 1 - rank]]

    print("=== 1. the same trades, four ways of handing out the contract counts")
    books = {
        "flat: 1 contract everywhere": [1] * len(trades),
        "the rule: budget / volatility": rule_counts,
        "the reverse: sizes handed out the wrong way round": reversed_counts,
    }
    for label, counts in books.items():
        s = book_stats(dollars_for(counts))
        print(
            f"  {label:48s} net={s['net']:11,.0f} sharpe={s['sharpe']:7.4f} "
            f"maxDD={s['max_dd']:9,.0f}"
        )

    print("\n  the same contract counts, shuffled at random across the same trades:")
    random.seed(7)
    random_books = []
    for _ in range(500):
        shuffled = rule_counts[:]
        random.shuffle(shuffled)
        random_books.append(book_stats(dollars_for(shuffled)))
    net_values = sorted(b["net"] for b in random_books)
    sharpe_values = sorted(b["sharpe"] for b in random_books)
    dd_values = sorted(b["max_dd"] for b in random_books)
    rule = book_stats(dollars_for(rule_counts))
    print(
        f"    500 shuffles: net from {net_values[0]:,.0f} to {net_values[-1]:,.0f} "
        f"(median {net_values[len(net_values) // 2]:,.0f}), "
        f"Sharpe from {sharpe_values[0]:.4f} to {sharpe_values[-1]:.4f} "
        f"(median {sharpe_values[len(sharpe_values) // 2]:.4f}), "
        f"maxDD from {dd_values[0]:,.0f} to {dd_values[-1]:,.0f}"
    )
    print(
        f"    the rule scores net={rule['net']:,.0f} sharpe={rule['sharpe']:.4f} "
        f"maxDD={rule['max_dd']:,.0f}"
    )
    print(
        f"    shuffles with a higher net: {sum(1 for v in net_values if v > rule['net'])} of 500; "
        f"with a higher Sharpe: {sum(1 for v in sharpe_values if v > rule['sharpe'])} of 500; "
        f"with a lower maxDD: {sum(1 for v in dd_values if v < rule['max_dd'])} of 500"
    )
    same_risk = [b for b in random_books if abs(b["max_dd"] - rule["max_dd"]) <= 0.02 * abs(rule["max_dd"])]
    print(f"    shuffles whose maxDD lands within 2% of the rule's: {len(same_risk)} of 500")
    if same_risk:
        best_net = max(same_risk, key=lambda b: b["net"])
        best_sharpe = max(same_risk, key=lambda b: b["sharpe"])
        print(
            f"      best net at that risk: {best_net['net']:,.0f} sharpe={best_net['sharpe']:.4f}; "
            f"best Sharpe at that risk: {best_sharpe['net']:,.0f} sharpe={best_sharpe['sharpe']:.4f}"
        )

    print("\n=== 2. the flat book scaled up, for the identity it has to beat")
    for count in (1, 2, 3):
        dollars = [t.points * MULTIPLIER * count for t in trades]
        s = book_stats(dollars)
        print(
            f"  flat {count} contract(s): net={s['net']:11,.0f} sharpe={s['sharpe']:7.4f} "
            f"maxDD={s['max_dd']:9,.0f}"
        )

    print("\n=== 3. how often the rule bit, by year")
    for year in (2023, 2024, 2025):
        year_trades = [t for t in trades if t.trade_date.year == year]
        counts = [t.contracts for t in year_trades]
        bigger = sum(1 for c in counts if c > 1)
        atr_values = [atr_by_bar.get(t.entry_bar_start, 0.0) for t in year_trades]
        print(
            f"  {year}: n={len(year_trades):4d} above 1 contract={bigger:4d} ({bigger / len(year_trades):5.1%}) "
            f"avg size={sum(counts) / len(counts):.3f} "
            f"median ATR={sorted(atr_values)[len(atr_values) // 2]:5.1f}"
        )

    print("\n=== 4. in sample against out of sample")
    for label, counts in books.items():
        dollars = dollars_for(counts)
        is_ = [d for d, t in zip(dollars, trades) if IS_W.contains(t.trade_date)]
        oos = [d for d, t in zip(dollars, trades) if OOS_W.contains(t.trade_date)]
        s_is, s_oos = book_stats(is_), book_stats(oos)
        print(
            f"  {label:48s} IS net={s_is['net']:10,.0f} sharpe={s_is['sharpe']:7.4f} | "
            f"OOS net={s_oos['net']:10,.0f} sharpe={s_oos['sharpe']:7.4f}"
        )

    print("\n=== 5. the contract counts the rule actually used")
    counts = Counter(rule_counts)
    for count in sorted(counts):
        subset = [t for t in trades if t.contracts == count]
        net = sum(t.points * MULTIPLIER * count for t in subset)
        print(
            f"  {count} contract(s): n={len(subset):4d} net={net:10,.0f} "
            f"avg={net / len(subset):9,.2f} "
            f"median ATR={sorted(atr_by_bar.get(t.entry_bar_start, 0.0) for t in subset)[len(subset) // 2]:5.1f}"
        )

    (OUT / "mechanism.json").write_text(
        json.dumps(
            {
                "rule": book_stats(dollars_for(rule_counts)),
                "flat1": book_stats(dollars_for([1] * len(trades))),
                "reversed": book_stats(dollars_for(reversed_counts)),
                "random_net_range": [net_values[0], net_values[-1]],
                "random_sharpe_range": [sharpe_values[0], sharpe_values[-1]],
                "random_net_median": net_values[len(net_values) // 2],
                "random_sharpe_median": sharpe_values[len(sharpe_values) // 2],
                "random_maxdd_range": [dd_values[0], dd_values[-1]],
                "random_draws": len(random_books),
                "random_higher_net": sum(1 for v in net_values if v > rule["net"]),
                "random_higher_sharpe": sum(1 for v in sharpe_values if v > rule["sharpe"]),
                "random_lower_maxdd": sum(1 for v in dd_values if v < rule["max_dd"]),
                "random_within_2pct_drawdown": len(same_risk),
            },
            indent=1,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
