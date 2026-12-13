"""One consolidated table of every measured number for claims 1.1 to 1.22.

Everything printed here comes from a fresh run of the repo's runners plus the
counterfactual scripts in this directory. Nothing is copied from a committed
results file except the byte-identity check at the end.

The results this reads are regenerable and are not committed, so the engine has
to run first. From the engine root:

    python3 run_backtest.py          # results/summary.json, results/matrix.json
    python3 optimize_orders.py       # results/optimization.json
    python3 macro_ablation.py        # results/macro_ablation.json
    python3 macro_hold.py            # results/macro_hold.json
    python3 macro_stress.py          # results/macro_stress.json
    python3 <this script>
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

RESULTS = Path("results")
REQUIRED = (
    "summary.json",
    "matrix.json",
    "optimization.json",
    "macro_ablation.json",
    "macro_hold.json",
    "macro_stress.json",
)

# The committed artifacts this compares against live in the archive commit, not
# in the working tree: the cleanup moved them out of the tree and the archive
# keeps them reachable.
REPO_ROOT = Path(__file__).resolve().parents[3]
ARCHIVE_COMMIT = "072d33c"
ARCHIVE_PREFIX = "research/numerai-1ruleAlgo/results"


def committed_digest(name: str) -> str | None:
    """The md5 of the artifact as it was committed, or None if it is not there."""
    out = subprocess.run(
        [
            "git",
            "-C",
            str(REPO_ROOT),
            "cat-file",
            "blob",
            f"{ARCHIVE_COMMIT}:{ARCHIVE_PREFIX}/{name}",
        ],
        capture_output=True,
    )
    if out.returncode != 0:
        return None
    return hashlib.md5(out.stdout).hexdigest()


def file_digest(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def main() -> None:
    missing = [name for name in REQUIRED if not (RESULTS / name).exists()]
    if missing:
        raise SystemExit(
            "missing results: "
            + ", ".join(missing)
            + "\nrun the five engine scripts listed in this file's docstring first"
        )
    summary = json.loads((RESULTS / "summary.json").read_text())
    matrix = json.loads((RESULTS / "matrix.json").read_text())
    optimization = json.loads((RESULTS / "optimization.json").read_text())
    ablation = json.loads((RESULTS / "macro_ablation.json").read_text())
    hold = json.loads((RESULTS / "macro_hold.json").read_text())
    stress = json.loads((RESULTS / "macro_stress.json").read_text())

    print("== 1.1 baseline (summary.json, full window)")
    full = summary["summaries"][0]
    for key in (
        "bars",
        "trades",
        "longs",
        "shorts",
        "net_dollars",
        "avg_dollars",
        "win_rate",
        "max_drawdown_dollars",
        "worst_trade_dollars",
    ):
        print(f"   {key:24s} {full[key]}")
    print(f"   bar audit {summary['bar_audit_status']}, roll ledger {summary['roll_ledger_status']}")
    print(f"   log violations {summary['log_violations']}")

    print()
    print("== 1.2 / 1.3 assumption variants (matrix.json)")
    for name, blob in matrix["assumption_variants"].items():
        row = blob["full"]
        print(
            f"   {name:26s} trades={row['trades']:5d} net={row['net_dollars']:12.2f} "
            f"avg={row['avg_dollars']:8.2f} violations={len(blob['violations'])}"
        )

    print()
    print("== 1.4 Lighter Standard venue rows")
    for name in ("venue_lighter_standard_market", "venue_lighter_standard_all_limit"):
        row = matrix["venue_rows"][name]["full"]
        print(f"   {name:36s} trades={row['trades']:5d} net={row['net_dollars']:11.2f}")

    print()
    print("== 1.5 / 1.22 entry ladder (matrix.json)")
    row = matrix["scenarios"]["entry_ladder_4_rungs"]["full"]
    print(
        f"   trades={row['trades']} net={row['net_dollars']:.2f} maker={row['maker_fills']} "
        f"taker={row['taker_fills']} rung fills={row['entry_ladder_rung_fills']}"
    )

    print()
    print("== 1.7 the 50 combinations (optimization.json)")
    rows = optimization["rows"]
    best = max(rows, key=lambda r: r["full"]["net_dollars"])
    worst = min(rows, key=lambda r: r["full"]["net_dollars"])
    print(f"   rows={len(rows)} all negative={all(r['full']['net_dollars'] < 0 for r in rows)}")
    print(
        f"   best {best['name']}: net={best['full']['net_dollars']:.2f} "
        f"trades={best['full']['trades']} maker={best['maker_fills']}"
    )
    print(
        f"   worst {worst['name']}: net={worst['full']['net_dollars']:.2f} "
        f"trades={worst['full']['trades']}"
    )

    print()
    print("== 1.11 the ranking flip (matrix.json)")
    for name in ("all_limit_pct", "all_limit_per_contract", "ladder_bar_close_pct", "ladder_bar_close_per_contract"):
        row = matrix["scenarios"][name]["full"]
        print(f"   {name:32s} trades={row['trades']:5d} net={row['net_dollars']:12.2f}")

    print()
    print("== 1.12 per-year average trade (summary.json, no costs)")
    for row in summary["summaries"][1:]:
        print(f"   {row['label']} trades={row['trades']:5d} net={row['net_dollars']:10.2f} avg={row['avg_dollars']}")

    print()
    print("== 1.14 / 1.15 zero-friction macro, OOS Sharpe (macro_ablation.json)")
    for symbol, blob in ablation["instruments"].items():
        by_name = {r["name"]: r for r in blob["ablation"]}
        print(
            f"   {symbol:12s} raw OOS={by_name['raw']['out_of_sample']['sharpe']:7.3f} "
            f"stop_fraction OOS={by_name['stop_fraction']['out_of_sample']['sharpe']:8.3f}"
        )

    print()
    print("== 1.16 hold 1/2/3 gross points (macro_hold.json)")
    for symbol, blob in hold["instruments"].items():
        by_key = {(r["hold"], r["stop"]): r for r in blob["rows"]}
        points = [by_key[(h, "none")]["net_points"] for h in (1, 2, 3)]
        print(f"   {symbol:12s} hold1={points[0]:12.2f} hold2={points[1]:12.2f} hold3={points[2]:12.2f}")

    print()
    print("== 1.18 / 1.19 / 1.20 stress cases (macro_stress.json)")
    for symbol, profiles in stress["instruments"].items():
        venue = {r["case"]: r for r in profiles["venue"]["cases"]}
        lighter = {r["case"]: r for r in profiles["lighter"]["cases"]}
        print(
            f"   {symbol:12s} venue: base_ret={venue['base']['retention']:7.3f} "
            f"adverse_sharpe={venue['adverse']['sharpe']:8.3f} verdict={profiles['venue']['verdict']} | "
            f"lighter: base_ret={lighter['base']['retention']:7.3f} "
            f"adverse_sharpe={lighter['adverse']['sharpe']:8.3f} verdict={profiles['lighter']['verdict']}"
        )

    print()
    print("== committed artifacts vs the fresh run")
    for name in (
        "summary.json",
        "matrix.json",
        "optimization.json",
        "macro_ablation.json",
        "macro_hold.json",
        "macro_stress.json",
        "qa_bars.json",
        "roll_ledger.json",
    ):
        a = committed_digest(name)
        b = file_digest(RESULTS / name) if (RESULTS / name).exists() else None
        if a is None:
            verdict = "NOT IN THE ARCHIVE"
        elif b is None:
            verdict = "NOT REGENERATED"
        else:
            verdict = "IDENTICAL" if a == b else "DIFFERS"
        print(f"   {name:24s} {verdict}")


if __name__ == "__main__":
    main()
