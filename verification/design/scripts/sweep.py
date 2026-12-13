"""Three more measurements the design needs.

A. Stop distance: what a fixed-dollar stop does to the edge as its distance grows,
   on the correct point scale (the source's $1,000 is 50 points on NQ at $20/point).
   The point of a sweep is to find a plateau, not a peak: a parameter chosen from
   a flat region cannot be overfitted to the sample.

B. Filters and session rules, measured with the stop off, since the earlier
   ablation ran with the stop dominating the result.

C. Walk-forward honesty: an out-of-sample block re-folded from scratch, with its
   own warm-up, against the same block sliced out of a full-sample fold. If they
   differ, the split design has to say which one it means.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import numpy as np  # noqa: E402
from onerule import (  # noqa: E402
    BacktestResult,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.macro import MacroSpec, run_macro  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/out4")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
EXEC = reference.execution

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")
BOUNDARY = np.datetime64("2025-01-01", "ns")


def nq_bars():
    from macro_ablation import nq_bars as repo_nq

    return repo_nq()


def split_iso(bars, result):
    from macro_ablation import split

    return split(bars, result)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = nq_bars()

    print("=== A. stop distance on the correct point scale")
    print("    NQ: $20 per point, so the source's $1,000 stop is 50 points")
    print("    median 30m bar range on this sample: 73.25 points")
    rows = []
    for risk in (0.0, 500.0, 1000.0, 1500.0, 2000.0, 3000.0, 5000.0, 10000.0):
        spec = MacroSpec(
            lookback=50,
            stop="none" if risk == 0 else "points",
            risk_dollars=risk,
            regime="none",
            session="all",
            multiplier=20.0,
        )
        r = run_macro(bars, spec)
        is_, oos = split_iso(bars, r)
        pts = risk / 20.0 if risk else 0.0
        row = {
            "risk_dollars": risk,
            "stop_points": pts,
            "stop_in_median_bars": round(pts / 73.25, 3) if pts else None,
            "trades": r.trades,
            "full_dollars": round(float(r.pnl.sum()), 2),
            "avg_dollars": round(float(r.pnl.mean()), 3),
            "is_sharpe": is_["sharpe"],
            "oos_sharpe": oos["sharpe"],
            "win_rate": round(float((r.pnl > 0).mean()), 4),
        }
        rows.append(row)
        print(
            f"  risk=${risk:>8,.0f} ({pts:6.1f} pts) trades={r.trades:5d} "
            f"full=${float(r.pnl.sum()):12,.0f} avg=${float(r.pnl.mean()):8,.2f} "
            f"IS_sharpe={is_['sharpe']:7.3f} OOS_sharpe={oos['sharpe']:7.3f} win={row['win_rate']:.4f}"
        )
    (OUT / "stop_distance.json").write_text(json.dumps(rows, indent=1) + "\n")

    print("\n=== B. filters and session rules with the stop off")
    variants = [
        ("raw (no stop)", dict()),
        ("RTH only", dict(session="rth")),
        ("non-RTH only", dict(session="non_rth")),
        ("range above median 200", dict(regime="range_above_median")),
        ("both sides adverse-first", dict(both_sides="adverse_first")),
    ]
    rows = []
    for label, kw in variants:
        base = dict(lookback=50, stop="none", regime="none", session="all", multiplier=20.0)
        base.update(kw)
        spec = MacroSpec(**base)
        r = run_macro(bars, spec)
        is_, oos = split_iso(bars, r)
        row = {
            "variant": label,
            "trades": r.trades,
            "full": round(float(r.pnl.sum()), 2),
            "is_sharpe": is_["sharpe"],
            "oos_sharpe": oos["sharpe"],
            "is_net": round(float(is_["net_points"]), 2),
            "oos_net": round(float(oos["net_points"]), 2),
            "win_rate": round(float((r.pnl > 0).mean()), 4),
        }
        rows.append(row)
        print(
            f"  {label:26s} trades={r.trades:5d} full={row['full']:12,.0f} "
            f"IS_net={row['is_net']:11,.0f} OOS_net={row['oos_net']:11,.0f} "
            f"IS_sh={row['is_sharpe']:7.3f} OOS_sh={row['oos_sharpe']:7.3f}"
        )
    (OUT / "filters_nostop.json").write_text(json.dumps(rows, indent=1) + "\n")

    print("\n=== C. walk-forward honesty: OOS re-folded with its own warm-up")
    barset = load_bars(DATA)
    dom = to_domain_bars(barset.bars)

    def build_spec():
        from run_backtest import build_spec as rb

        return rb(EXEC)

    spec = build_spec()
    state, events = fold(dom, spec)
    full_res = BacktestResult(spec=spec, bars=dom, events=events, final_state=state)
    sliced = full_res.summary(OOS_W)
    print(
        f"  OOS 2025 sliced out of the full fold: trades={sliced.trades:5d} "
        f"net={sliced.net_dollars:12,.2f} avg={sliced.avg_dollars:8.2f}"
    )

    # Re-fold on the OOS bars only: the 50-bar window and the warm-up restart
    # inside the block, which is what a live start on 2025-01-01 would see.
    oos_bars = tuple(b for b in dom if b.trade_date >= date(2025, 1, 1))
    state2, events2 = fold(oos_bars, spec)
    oos_res = BacktestResult(spec=spec, bars=oos_bars, events=events2, final_state=state2)
    refold = oos_res.summary(SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "oos"))
    print(
        f"  OOS 2025 re-folded on its own bars:   trades={refold.trades:5d} "
        f"net={refold.net_dollars:12,.2f} avg={refold.avg_dollars:8.2f}"
    )
    print(
        f"  difference: {refold.net_dollars - sliced.net_dollars:+,.2f} dollars, "
        f"{refold.trades - sliced.trades:+d} trades"
    )
    warm = oos_res.summary(SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "oos")).suppressions
    print(f"  warm-up suppressions inside the re-folded block: {dict(warm)}")
    (OUT / "walkforward.json").write_text(
        json.dumps(
            {
                "oos_sliced": {
                    "trades": sliced.trades,
                    "net": round(sliced.net_dollars, 2),
                    "avg": round(sliced.avg_dollars or 0.0, 2),
                },
                "oos_refolded": {
                    "trades": refold.trades,
                    "net": round(refold.net_dollars, 2),
                    "avg": round(refold.avg_dollars or 0.0, 2),
                },
            },
            indent=1,
        )
        + "\n"
    )


if __name__ == "__main__":
    import numpy as np  # noqa: E402

    main()
