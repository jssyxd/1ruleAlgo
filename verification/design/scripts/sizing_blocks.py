"""Block-by-block comparison of the sized rule against the flat one.

The aggregate numbers can hide a rule that wins in one regime and loses in
another. This prints the per-block difference under the out-of-sample
protocol: 64 contiguous trade dates per block, each block re-folded from its
own bars, so no block's result depends on another block's data.

It also counts how many blocks the sized rule beats the flat one in, and
whether that holds in the out-of-sample year alone.
"""

from __future__ import annotations

import sys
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

from onerule import SampleWindow, fold, load_bars, load_scenarios, to_domain_bars  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402
from run_backtest import build_spec  # noqa: E402

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
ref = next(r for r in matrix.scenarios if r.name == "reference_no_fees")
bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)
EXEC = ref.execution

RULES = {
    "A source: $1,000 stop, 1 contract": RiskPolicy(stop="stop"),
    "B no stop, 1 contract": RiskPolicy(stop="none"),
    "C sized: $1,000 budget, 1x ATR(14)": RiskPolicy(
        stop="none",
        size="budget",
        budget_dollars=1000.0,
        atr_multiple=1.0,
        atr_period=14,
        max_contracts=4,
    ),
}

OOS_START = date(2025, 1, 1)


def run(bs, risk):
    from dataclasses import replace as dc_replace

    spec = dc_replace(build_spec(EXEC), risk=risk)
    state, events = fold(bs, spec)
    from onerule import BacktestResult

    return BacktestResult(spec=spec, bars=bs, events=events, final_state=state)


def block_rows(result, chunk_dates):
    rows = []
    for index in range(0, len(chunk_dates), 64):
        chunk = chunk_dates[index : index + 64]
        window = SampleWindow(chunk[0], chunk[-1], f"b{index // 64 + 1}")
        summary = result.summary(window)
        block_trades = [t for t in result.trades if window.contains(t.trade_date)]
        rows.append(
            {
                "block": index // 64 + 1,
                "start": chunk[0],
                "end": chunk[-1],
                "trades": len(block_trades),
                "net": summary.net_dollars,
                "gross": sum(t.dollars for t in block_trades if t.dollars > 0),
            }
        )
    return rows


def main() -> None:
    all_dates = sorted({bar.trade_date for bar in bars})
    chunks = [all_dates[i : i + 64] for i in range(0, len(all_dates), 64)]
    results = {label: run(bars, risk) for label, risk in RULES.items()}
    tables = {label: block_rows(result, all_dates) for label, result in results.items()}

    print(f"=== per-block, 64 trade dates per block, each block re-folded on its own bars")
    header = f"{'block':>5} {'dates':>23} " + " ".join(f"{label.split()[0]:>10}" for label in RULES)
    print(header)
    for index, chunk in enumerate(chunks):
        cells = []
        for label in RULES:
            row = tables[label][index]
            cells.append(f"{row['net']:10,.0f}")
        print(f"{index + 1:>5} {str(chunk[0]) + '..' + str(chunk[-1]):>23} " + " ".join(cells))

    print("\n=== how often does the sized rule beat the flat one, block by block")
    for flat_label in ("B no stop, 1 contract", "A source: $1,000 stop, 1 contract"):
        flat = tables[flat_label]
        sized = tables["C sized: $1,000 budget, 1x ATR(14)"]
        wins = sum(1 for f, s in zip(flat, sized) if s["net"] > f["net"])
        oos = [(f, s) for f, s in zip(flat, sized) if f["start"] >= OOS_START]
        oos_wins = sum(1 for f, s in oos if s["net"] > f["net"])
        print(
            f"  C beats {flat_label.split()[0]:>2}: {wins:2d}/{len(flat)} blocks overall, "
            f"{oos_wins}/{len(oos)} blocks in the 2025 out-of-sample year"
        )
        worst = min(
            (s["net"] - f["net"], f["block"]) for f, s in zip(flat, sized)
        )
        print(f"     largest per-block loss vs {flat_label.split()[0]}: {worst[0]:,.0f} in block {worst[1]}")

    print("\n=== the whole book, and the 2025 out-of-sample year")
    for label, result in results.items():
        trades = result.trades
        dollars = [t.dollars for t in trades]
        mean = sum(dollars) / len(dollars)
        variance = sum((v - mean) ** 2 for v in dollars) / (len(dollars) - 1)
        oos = [t.dollars for t in trades if t.trade_date >= OOS_START]
        oos_mean = sum(oos) / len(oos)
        oos_var = sum((v - oos_mean) ** 2 for v in oos) / (len(oos) - 1)
        print(
            f"  {label:36s} all: net={sum(dollars):11,.0f} sharpe={mean / variance**0.5:7.4f} | "
            f"2025: net={sum(oos):10,.0f} sharpe={oos_mean / oos_var**0.5:7.4f} n={len(oos)}"
        )


if __name__ == "__main__":
    main()
