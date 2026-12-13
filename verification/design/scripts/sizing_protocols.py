"""Both block protocols, side by side, so nothing is hidden by a change of method.

DESIGN.md section 3 reports the block stability of the no-stop rule as 9 of 11
blocks positive with a worst block of -$975. That table was produced by slicing
one full fold and cutting it at trade dates. Section 6 fixes a stricter
protocol for the out-of-sample reading: 64 contiguous trading days per block,
each block re-folded from its own bars so that the warm-up inside the block is
paid the way a live start pays it.

The two protocols disagree, and they disagree for two separate reasons:

  * the boundary set: section 3 cuts at the dates on which the rule happened to
    trade (696 dates, 11 blocks), section 6 cuts at every trading day (766
    dates, 12 blocks);
  * the fold: section 3 slices one fold, section 6 re-folds each block.

This script runs both, for every rule, so the report can state which numbers
belong to which protocol instead of quietly switching between them.
"""

from __future__ import annotations

import json
import sys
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
from run_backtest import build_spec  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing")
BLOCK = 64

IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
EXEC = next(row for row in matrix.scenarios if row.name == "reference_no_fees").execution

RULES = [
    ("A source: $1,000 stop, 1 contract", RiskPolicy(stop="stop")),
    ("B no stop, 1 contract", RiskPolicy(stop="none")),
    (
        "C sized: $1,000 budget, 1x ATR(14)",
        RiskPolicy(
            stop="none",
            size="budget",
            budget_dollars=1000.0,
            atr_multiple=1.0,
            atr_period=14,
            max_contracts=4,
        ),
    ),
    (
        "D 1xATR stop + budget sizing",
        RiskPolicy(
            stop="atr",
            size="budget",
            budget_dollars=1000.0,
            atr_multiple=1.0,
            atr_period=14,
            max_contracts=4,
        ),
    ),
]


def run(bars, risk):
    spec = replace(build_spec(EXEC), risk=risk)
    state, events = fold(bars, spec)
    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


def sliced_rows(result, dates):
    """Section 3's protocol: one full fold, cut at the rule's own trade dates."""
    rows = []
    for index in range(0, len(dates), BLOCK):
        chunk = dates[index : index + BLOCK]
        window = SampleWindow(chunk[0], chunk[-1], f"b{index // BLOCK + 1}")
        summary = result.summary(window)
        trades = [t for t in result.trades if window.contains(t.trade_date)]
        rows.append(
            {
                "block": index // BLOCK + 1,
                "start": chunk[0].isoformat(),
                "end": chunk[-1].isoformat(),
                "trades": summary.trades,
                "net": summary.net_dollars,
                "gross": sum(t.dollars for t in trades if t.dollars > 0),
            }
        )
    return rows


def refold_rows(result, bar_dates):
    """Section 6's protocol: every block re-folded from its own bars."""
    bars_by_date: dict[date, list] = {}
    for bar in result.bars:
        bars_by_date.setdefault(bar.trade_date, []).append(bar)
    rows = []
    for index in range(0, len(bar_dates), BLOCK):
        chunk = bar_dates[index : index + BLOCK]
        window = SampleWindow(chunk[0], chunk[-1], f"b{index // BLOCK + 1}")
        block_bars = tuple(bar for day in chunk for bar in bars_by_date.get(day, ()))
        if not block_bars:
            continue
        refold = run(block_bars, result.spec.risk)
        summary = refold.summary(window)
        trades = [t for t in refold.trades if window.contains(t.trade_date)]
        rows.append(
            {
                "block": index // BLOCK + 1,
                "start": chunk[0].isoformat(),
                "end": chunk[-1].isoformat(),
                "trades": summary.trades,
                "net": summary.net_dollars,
                "gross": sum(t.dollars for t in trades if t.dollars > 0),
            }
        )
    return rows


def verdict(rows):
    last6 = rows[-6:]
    positive = sum(1 for row in last6 if row["net"] > 0)
    worst = min(last6, key=lambda row: row["net"])
    share = abs(worst["net"]) / worst["gross"] if worst["gross"] else 0.0
    return {
        "blocks": len(rows),
        "positive": sum(1 for row in rows if row["net"] > 0),
        "worst_block": worst["block"],
        "worst_net": worst["net"],
        "last6_positive": positive,
        "last6_share_of_gross": round(share, 4),
        "passes_last6": positive >= 5 and share <= 0.20,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(DATA).bars)
    bar_dates = sorted({bar.trade_date for bar in bars})
    results = {label: run(bars, risk) for label, risk in RULES}

    print("=== protocol 1 (DESIGN section 3): one full fold, cut at the rule's own trade dates")
    sliced = {}
    for label, result in results.items():
        dates = sorted({t.trade_date for t in result.trades})
        sliced[label] = sliced_rows(result, dates)
        verdict_ = verdict(sliced[label])
        print(
            f"  {label:34s} blocks={verdict_['blocks']:3d} positive={verdict_['positive']:3d} "
            f"worst block {verdict_['worst_block']:2d} net={verdict_['worst_net']:10,.0f} "
            f"last6 {verdict_['last6_positive']}/6 share={verdict_['last6_share_of_gross']:.1%} "
            f"-> {'PASS' if verdict_['passes_last6'] else 'FAIL'}"
        )

    print("\n=== protocol 2 (DESIGN section 6): every block re-folded from its own bars")
    refold = {}
    for label, result in results.items():
        refold[label] = refold_rows(result, bar_dates)
        verdict_ = verdict(refold[label])
        print(
            f"  {label:34s} blocks={verdict_['blocks']:3d} positive={verdict_['positive']:3d} "
            f"worst block {verdict_['worst_block']:2d} net={verdict_['worst_net']:10,.0f} "
            f"last6 {verdict_['last6_positive']}/6 share={verdict_['last6_share_of_gross']:.1%} "
            f"-> {'PASS' if verdict_['passes_last6'] else 'FAIL'}"
        )

    print("\n=== protocol 3: DESIGN section 3's block boundaries (the rule's own trade dates) with section 6's re-fold")
    literal = {}
    for label, result in results.items():
        dates = sorted({t.trade_date for t in result.trades})
        literal[label] = refold_rows(result, dates)
        verdict_ = verdict(literal[label])
        print(
            f"  {label:34s} blocks={verdict_['blocks']:3d} positive={verdict_['positive']:3d} "
            f"worst block {verdict_['worst_block']:2d} net={verdict_['worst_net']:10,.0f} "
            f"last6 {verdict_['last6_positive']}/6 share={verdict_['last6_share_of_gross']:.1%} "
            f"-> {'PASS' if verdict_['passes_last6'] else 'FAIL'}"
        )

    print("\n=== protocol 3, block by block")
    labels = [label for label, _ in RULES]
    for index in range(len(literal[labels[0]])):
        cells = " ".join(f"{literal[label][index]['net']:10,.0f}" for label in labels)
        row = literal[labels[0]][index]
        print(f"{row['block']:>3} {row['start']:>11} {row['end']:>11} {cells}")

    print("\n=== does the sized rule beat the flat one, block by block, under protocol 3")
    flat3 = literal["B no stop, 1 contract"]
    sized3 = literal["C sized: $1,000 budget, 1x ATR(14)"]
    wins3 = sum(1 for f, s3 in zip(flat3, sized3) if s3["net"] > f["net"])
    oos3 = [(f, s3) for f, s3 in zip(flat3, sized3) if s3["start"] >= "2025-01-01"]
    print(
        f"  C beats B in {wins3}/{len(flat3)} blocks overall, "
        f"{sum(1 for f, s3 in oos3 if s3['net'] > f['net'])}/{len(oos3)} in the 2025 out-of-sample year"
    )

    print("\n=== protocol 4: one rule-independent boundary set (the reference rule's trade dates) with a re-fold")
    reference_dates = sorted({t.trade_date for t in results["B no stop, 1 contract"].trades})
    independent = {}
    for label, result in results.items():
        independent[label] = refold_rows(result, reference_dates)
        verdict_ = verdict(independent[label])
        print(
            f"  {label:34s} blocks={verdict_['blocks']:3d} positive={verdict_['positive']:3d} "
            f"worst block {verdict_['worst_block']:2d} net={verdict_['worst_net']:10,.0f} "
            f"last6 {verdict_['last6_positive']}/6 share={verdict_['last6_share_of_gross']:.1%} "
            f"-> {'PASS' if verdict_['passes_last6'] else 'FAIL'}"
        )
    print("\n  block by block")
    for index in range(len(independent[labels[0]])):
        cells = " ".join(f"{independent[label][index]['net']:10,.0f}" for label in labels)
        row = independent[labels[0]][index]
        print(f"{row['block']:>3} {row['start']:>11} {row['end']:>11} {cells}")
    flat4 = independent["B no stop, 1 contract"]
    sized4 = independent["C sized: $1,000 budget, 1x ATR(14)"]
    wins4 = sum(1 for f, s4 in zip(flat4, sized4) if s4["net"] > f["net"])
    oos4 = [(f, s4) for f, s4 in zip(flat4, sized4) if s4["start"] >= "2025-01-01"]
    print(
        f"\n  C beats B in {wins4}/{len(flat4)} blocks overall, "
        f"{sum(1 for f, s4 in oos4 if s4['net'] > f['net'])}/{len(oos4)} in the 2025 out-of-sample year"
    )

    print("\n=== protocol 2, block by block")
    labels = [label for label, _ in RULES]
    print(f"{'blk':>3} {'start':>11} {'end':>11} " + " ".join(f"{label.split()[0]:>10}" for label in labels))
    for index in range(len(refold[labels[0]])):
        cells = " ".join(f"{refold[label][index]['net']:10,.0f}" for label in labels)
        row = refold[labels[0]][index]
        print(f"{row['block']:>3} {row['start']:>11} {row['end']:>11} {cells}")

    print("\n=== does the sized rule beat the flat one, block by block, under protocol 2")
    flat = refold["B no stop, 1 contract"]
    sized = refold["C sized: $1,000 budget, 1x ATR(14)"]
    wins = sum(1 for f, s in zip(flat, sized) if s["net"] > f["net"])
    oos = [(f, s) for f, s in zip(flat, sized) if s["start"] >= "2025-01-01"]
    print(
        f"  C beats B in {wins}/{len(flat)} blocks overall, "
        f"{sum(1 for f, s in oos if s['net'] > f['net'])}/{len(oos)} in the 2025 out-of-sample year"
    )

    (OUT / "protocols.json").write_text(
        json.dumps(
            {
                "sliced": {label: sliced[label] for label in labels},
                "refold": {label: refold[label] for label in labels},
                "verdict_sliced": {label: verdict(sliced[label]) for label in labels},
                "verdict_refold": {label: verdict(refold[label]) for label in labels},
                "literal": {label: literal[label] for label in labels},
                "independent": {label: independent[label] for label in labels},
                "verdict_independent": {label: verdict(independent[label]) for label in labels},
                "verdict_literal": {label: verdict(literal[label]) for label in labels},
            },
            indent=1,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
