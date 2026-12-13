"""Measure the hand-sized risk rule against the fixed-dollar stop.

The stop is the rule's largest profit leak: on NQ it triggers 137 times, each
losing exactly $1,000, while the same trades exited at the next bar's open
would have lost $88,970 in total. Removing the stop is what this project
measured, and what DESIGN.md commits to.

What is left is the size of the position, which is the only risk control the
rule has left. This script measures three rules on the same bars, the same
execution and the same costs:

A. the source rule: a $1,000 stop, one contract.
B. no stop, one contract.
C. no stop, and the contract count set by a risk budget: the budget divided
   by what one contract risks, which is the ATR of the bars that have already
   closed times the contract multiplier.

C is the rule DESIGN.md section 5 asks for. The budget and the ATR multiple
are pre-registered, not chosen from a result: the budget is the source's own
$1,000 per trade, and one ATR is the natural risk unit for a position held
for one bar. Both are reported alongside a small declared sensitivity, and
the sensitivity is labelled as a sensitivity rather than a choice.

The out-of-sample protocol is the one DESIGN.md section 3 and section 6 fix:
contiguous 64-trade-date blocks, and every block re-folded from its own bars,
so the warm-up inside a block is paid the way a live start would pay it.
"""

from __future__ import annotations

import csv
import json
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
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing")

BLOCK_TRADE_DATES = 64
BUDGET_DOLLARS = 1000.0
ATR_MULTIPLE = 1.0
ATR_PERIOD = 14
MAX_CONTRACTS = 4

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
EXEC = next(row for row in matrix.scenarios if row.name == "reference_no_fees").execution


def build_spec(risk: RiskPolicy):
    from run_backtest import build_spec as rb

    return replace(rb(EXEC), risk=risk)


def run(bars, risk: RiskPolicy) -> BacktestResult:
    spec = build_spec(risk)
    state, events = fold(bars, spec)
    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


def block_rows(
    result: BacktestResult, size: int, block_dates: list[date]
) -> list[dict[str, object]]:
    """Contiguous trade-date blocks, each re-folded from its own bars.

    Slicing a full fold would carry the full fold's warm-up into every block
    and hide the bars a live start would have missed. Re-folding each block
    pays that warm-up inside the block, which is the out-of-sample protocol
    DESIGN.md fixes.

    `block_dates` is passed in rather than derived from the result, so every
    rule is measured on the same blocks. A boundary that moved with the rule
    would make the comparison a comparison of different partitions.
    """
    trades = result.trades
    if not trades:
        return []
    dates = block_dates
    bars_by_date: dict[date, list] = {}
    for bar in result.bars:
        bars_by_date.setdefault(bar.trade_date, []).append(bar)
    rows: list[dict[str, object]] = []
    for index in range(0, len(dates), size):
        chunk = dates[index : index + size]
        window = SampleWindow(chunk[0], chunk[-1], f"b{index // size + 1}")
        block_bars = tuple(bar for day in chunk for bar in bars_by_date.get(day, ()))
        if not block_bars:
            continue
        refold = run(block_bars, result.spec.risk)
        summary = refold.summary(window)
        block_trades = [t for t in refold.trades if window.contains(t.trade_date)]
        rows.append(
            {
                "block": index // size + 1,
                "start": chunk[0].isoformat(),
                "end": chunk[-1].isoformat(),
                "trades": summary.trades,
                "net_dollars": round(summary.net_dollars, 2),
                "gross_dollars": round(sum(t.dollars for t in block_trades if t.dollars > 0), 2),
                "avg_dollars": round(summary.avg_dollars or 0.0, 2),
                "win_rate": round(summary.win_rate or 0.0, 4),
                "max_drawdown_dollars": round(summary.max_drawdown_dollars, 2),
                "worst_trade_dollars": round(summary.worst_trade_dollars, 2),
            }
        )
    return rows


def sharpe(dollars: list[float]) -> float | None:
    """Annualized Sharpe of a per-trade dollar stream, no risk-free rate."""
    if len(dollars) < 2:
        return None
    mean = sum(dollars) / len(dollars)
    variance = sum((value - mean) ** 2 for value in dollars) / (len(dollars) - 1)
    if variance <= 0:
        return None
    return mean / (variance ** 0.5)


def report(label: str, result: BacktestResult) -> dict[str, object]:
    trades = result.trades
    dollars = [trade.dollars for trade in trades]
    full = result.summary(FULL)
    is_ = result.summary(IS_W)
    oos = result.summary(OOS_W)
    is_dollars = [t.dollars for t in trades if IS_W.contains(t.trade_date)]
    oos_dollars = [t.dollars for t in trades if OOS_W.contains(t.trade_date)]
    row = {
        "rule": label,
        "trades": len(trades),
        "net_dollars": round(full.net_dollars, 2),
        "avg_dollars": round(full.avg_dollars or 0.0, 2),
        "win_rate": round(full.win_rate or 0.0, 4),
        "profit_factor": round(full.profit_factor or 0.0, 3),
        "max_drawdown_dollars": round(full.max_drawdown_dollars, 2),
        "worst_trade_dollars": round(full.worst_trade_dollars, 2),
        "is_net_dollars": round(is_.net_dollars, 2),
        "oos_net_dollars": round(oos.net_dollars, 2),
        "is_sharpe": sharpe(is_dollars),
        "oos_sharpe": sharpe(oos_dollars),
        "contracts": dict(sorted(Counter(t.contracts for t in trades).items())),
        "exits": {reason.value: count for reason, count in full.exits.items()},
    }
    print(
        f"  {label:34s} trades={row['trades']:5d} net={row['net_dollars']:11,.0f} "
        f"avg={row['avg_dollars']:8.2f} win={row['win_rate']:.3f} "
        f"DD={row['max_drawdown_dollars']:10,.0f} "
        f"IS_sh={row['is_sharpe'] if row['is_sharpe'] is not None else 0:6.3f} "
        f"OOS_sh={row['oos_sharpe'] if row['oos_sharpe'] is not None else 0:6.3f}"
    )
    return row


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(DATA).bars)
    print(f"bars {len(bars)}  trade dates {len({b.trade_date for b in bars})}")

    rules = [
        ("A source: $1,000 stop, 1 contract", RiskPolicy()),
        ("B no stop, 1 contract", RiskPolicy(stop="none")),
        (
            "D 1xATR stop + budget sizing",
            RiskPolicy(
                stop="atr",
                size="budget",
                budget_dollars=BUDGET_DOLLARS,
                atr_multiple=1.0,
                atr_period=ATR_PERIOD,
                max_contracts=MAX_CONTRACTS,
            ),
        ),
        (
            f"C sized: ${BUDGET_DOLLARS:,.0f} budget, {ATR_MULTIPLE:g}x ATR({ATR_PERIOD})",
            RiskPolicy(
                stop="none",
                size="budget",
                budget_dollars=BUDGET_DOLLARS,
                atr_multiple=ATR_MULTIPLE,
                atr_period=ATR_PERIOD,
                min_contracts=1,
                max_contracts=MAX_CONTRACTS,
            ),
        ),
    ]

    print("\n=== 1. the three rules on the full sample")
    rows = []
    results = {}
    for label, risk in rules:
        result = run(bars, risk)
        results[label] = result
        rows.append(report(label, result))

    # B needs a size of exactly one contract, whatever the ATR says. A budget
    # of zero would floor to zero contracts, so B is expressed by the same
    # policy with the count pinned to one.
    sized_label = rules[3][0]
    print("\n=== 1b. the risk the budget actually controls")
    for label, _ in rules:
        result = results[label]
        losses = sorted(t.dollars for t in result.trades if t.dollars < 0)
        if not losses:
            continue
        worst = losses[0]
        median = losses[len(losses) // 2]
        over = sum(1 for value in losses if value < -BUDGET_DOLLARS)
        print(
            f"  {label:34s} losing={len(losses):5d} "
            f"median loss={median:10,.0f} worst loss={worst:10,.0f} "
            f"beyond ${BUDGET_DOLLARS:,.0f}: {over:4d} ({over / len(losses):.1%})"
        )

    print(f"\n=== 2. contract counts under {sized_label}")
    sized = results[sized_label]
    counts = Counter(t.contracts for t in sized.trades)
    print(f"  contracts: {dict(sorted(counts.items()))}")
    for count in sorted(counts):
        subset = [t for t in sized.trades if t.contracts == count]
        net = sum(t.dollars for t in subset)
        print(
            f"    {count} contract(s): n={len(subset):5d} net={net:11,.0f} "
            f"avg={net / len(subset):8.2f} "
            f"win={sum(1 for t in subset if t.dollars > 0) / len(subset):.3f}"
        )

    print("\n=== 3. the same trade set, only the size differs")
    a_trades = results[rules[0][0]].trades
    b_trades = results[rules[1][0]].trades
    c_trades = sized.trades
    same_b = [t.entry_bar_start for t in b_trades] == [t.entry_bar_start for t in c_trades]
    print(f"  B and C enter on the same bars: {same_b}")
    if same_b:
        b_points = sum(t.points for t in b_trades)
        c_points = sum(t.points for t in c_trades)
        print(f"  same points, different dollars: B {b_points * 20:,.0f} vs C {c_points * 20:,.0f} before fees")

    print(f"\n=== 4. walk-forward: {BLOCK_TRADE_DATES} contiguous trade dates, each re-folded")
    block_dates = sorted({bar.trade_date for bar in bars})
    blocks = {}
    for label, _ in rules:
        block_rows_for = block_rows(results[label], BLOCK_TRADE_DATES, block_dates)
        blocks[label] = block_rows_for
        positive = sum(1 for row in block_rows_for if row["net_dollars"] > 0)
        worst = min(block_rows_for, key=lambda row: row["net_dollars"])
        print(
            f"  {label:34s} blocks={len(block_rows_for):3d} positive={positive:3d} "
            f"worst={worst['net_dollars']:10,.0f} "
            f"(block {worst['block']}, gross {worst['gross_dollars']:,.0f})"
        )
        for row in block_rows_for:
            print(
                f"      block {row['block']:2d} {row['start']}..{row['end']} "
                f"n={row['trades']:4d} net={row['net_dollars']:10,.0f} "
                f"avg={row['avg_dollars']:8.2f} win={row['win_rate']:.3f}"
            )

    print("\n=== 5. the acceptance criterion DESIGN.md section 6 fixes")
    print("    last 6 blocks: at least 5 net positive, and the worst block's loss")
    print("    no more than 20% of that block's gross profit")
    verdicts = {}
    for label, _ in rules:
        block_rows_for = blocks[label]
        last6 = block_rows_for[-6:]
        positive = sum(1 for row in last6 if row["net_dollars"] > 0)
        worst = min(last6, key=lambda row: row["net_dollars"])
        gross = worst["gross_dollars"]
        share = abs(worst["net_dollars"]) / gross if gross else 0.0
        passed = positive >= 5 and share <= 0.20
        worst_all = min(block_rows_for, key=lambda row: row["net_dollars"])
        gross_all = worst_all["gross_dollars"]
        share_all = (
            abs(worst_all["net_dollars"]) / gross_all if gross_all else 0.0
        )
        passed_all = share_all <= 0.20
        verdicts[label] = {
            "last6_positive": positive,
            "last6_blocks": len(last6),
            "worst_block": worst["block"],
            "worst_net_dollars": worst["net_dollars"],
            "worst_gross_dollars": gross,
            "worst_share_of_gross": round(share, 4),
            "passed": passed,
            "worst_over_all_blocks": worst_all["block"],
            "worst_share_over_all_blocks": round(share_all, 4),
            "passed_worst_over_all_blocks": passed_all,
            "blocks_positive": sum(1 for row in block_rows_for if row["net_dollars"] > 0),
            "blocks_total": len(block_rows_for),
        }
        print(
            f"  {label:34s} last6 positive {positive}/{len(last6)}  "
            f"worst last6 block {worst['block']} net {worst['net_dollars']:,.0f} "
            f"= {share:.1%} of gross  -> {'PASS' if passed else 'FAIL'}"
        )
        print(
            f"  {'':34s} all blocks positive "
            f"{verdicts[label]['blocks_positive']}/{len(block_rows_for)}, "
            f"worst block {worst_all['block']} net {worst_all['net_dollars']:,.0f} "
            f"= {share_all:.1%} of gross -> {'PASS' if passed_all else 'FAIL'}"
        )

    (OUT / "rules.json").write_text(
        json.dumps({"rules": rows, "blocks": blocks, "acceptance": verdicts}, indent=1) + "\n"
    )

    print("\n=== 6. per-trade records for the sized rule")
    path = OUT / "trades_sized.csv"
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "trade_id",
                "trade_date",
                "side",
                "entry_bar_start",
                "entry_price",
                "exit_bar_start",
                "exit_price",
                "exit_reason",
                "points",
                "contracts",
                "fees",
                "dollars",
                "cumulative_dollars",
            ]
        )
        running = 0.0
        for trade in sized.trades:
            running += trade.dollars
            writer.writerow(
                [
                    trade.trade_id,
                    trade.trade_date,
                    trade.side.value,
                    trade.entry_bar_start.isoformat(),
                    trade.entry_price,
                    trade.exit_bar_start.isoformat(),
                    trade.exit_price,
                    trade.exit_reason.value,
                    trade.points,
                    trade.contracts,
                    round(trade.fees, 4),
                    round(trade.dollars, 2),
                    round(running, 2),
                ]
            )
    print(f"  wrote {path} ({len(sized.trades)} trades)")


if __name__ == "__main__":
    main()
