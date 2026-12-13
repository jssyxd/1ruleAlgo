"""The two measurements that decide the design.

A. Stability of the rule over contiguous trade-date blocks, with the $1,000 stop
   on and off. A strategy that only works in some blocks is not stable, so the
   answer has to be a distribution over blocks.

B. Sensitivity to the one assumption that is not measured by the data: the order
   of events inside a 30-minute bar. The engine resolves it from the 1-minute
   paths in the vendor file; the fallback is the adverse-first rule. If the edge
   flips sign between them, the edge is an assumption, not a measurement.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from onerule import (  # noqa: E402
    BacktestResult,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/out3")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
EXEC = reference.execution

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")


def build_spec(**overrides):
    from run_backtest import build_spec as rb

    return rb(EXEC, **overrides)


def run(bars, no_stop=False, both_sides=None, drop_paths=False):
    spec = build_spec()
    if both_sides is not None:
        spec = replace(spec, config=replace(spec.config, both_sides=both_sides))
    used = bars
    if drop_paths:
        used = tuple(replace(b, path=None) for b in bars)
    import onerule.execute as ex

    original = ex._watch_stop
    if no_stop:
        ex._watch_stop = lambda *a, **k: None
    try:
        state, events = fold(used, spec)
    finally:
        ex._watch_stop = original
    return BacktestResult(spec=spec, bars=used, events=events, final_state=state)


def block_rows(res, size):
    trades = res.trades
    dates = sorted({t.trade_date for t in trades})
    rows = []
    for i in range(0, len(dates), size):
        chunk = dates[i : i + size]
        w = SampleWindow(chunk[0], chunk[-1], f"b{i//size+1}")
        sm = res.summary(w)
        rows.append(
            {
                "block": i // size + 1,
                "start": str(chunk[0]),
                "end": str(chunk[-1]),
                "trade_dates": len(chunk),
                "trades": sm.trades,
                "net_dollars": round(sm.net_dollars, 2),
                "avg_dollars": round(sm.avg_dollars or 0.0, 2),
                "win_rate": sm.win_rate,
                "max_drawdown_dollars": round(sm.max_drawdown_dollars, 2),
            }
        )
    return rows


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)

    variants = {
        "with $1,000 stop": run(bars),
        "without stop": run(bars, no_stop=True),
    }

    print("=== A. stability over contiguous trade-date blocks")
    out = {}
    for label, res in variants.items():
        print(f"  -- {label}")
        for size in (96, 64):
            rows = block_rows(res, size)
            pos = sum(1 for r in rows if r["net_dollars"] > 0)
            avgs = sorted(r["avg_dollars"] for r in rows)
            print(
                f"     {size:3d}-date blocks: {pos:2d}/{len(rows):2d} positive | "
                f"avg-trade min {avgs[0]:8.2f} median {avgs[len(avgs)//2]:8.2f} max {avgs[-1]:8.2f} | "
                f"worst block net {min(r['net_dollars'] for r in rows):10,.0f}"
            )
            out[f"{label}|{size}"] = rows
            if label == "without stop" and size == 96:
                for r in rows:
                    print(
                        f"        block {r['block']:2d} {r['start']}..{r['end']} trades={r['trades']:5d} "
                        f"net={r['net_dollars']:11,.0f} avg={r['avg_dollars']:8.2f} win={r['win_rate']:.4f}"
                    )
    (OUT / "blocks.json").write_text(json.dumps(out, indent=1) + "\n")

    print("\n=== B. intrabar-order sensitivity (the assumption that is not measured)")
    cases = [
        ("1-minute paths (measured), stop on", run(bars)),
        ("1-minute paths (measured), no stop", run(bars, no_stop=True)),
        ("adverse-first (assumed), stop on", run(bars, drop_paths=True)),
        ("adverse-first (assumed), no stop", run(bars, no_stop=True, drop_paths=True)),
    ]
    rows = []
    for label, res in cases:
        f, i_, o = res.summary(FULL), res.summary(IS_W), res.summary(OOS_W)
        rows.append(
            {
                "case": label,
                "trades": f.trades,
                "full": round(f.net_dollars, 2),
                "is": round(i_.net_dollars, 2),
                "oos": round(o.net_dollars, 2),
                "avg": round(f.avg_dollars or 0.0, 2),
                "win": f.win_rate,
                "dd": round(f.max_drawdown_dollars, 2),
            }
        )
        print(
            f"  {label:38s} trades={f.trades:5d} full={f.net_dollars:12,.0f} "
            f"IS={i_.net_dollars:11,.0f} OOS={o.net_dollars:11,.0f} avg={f.avg_dollars:8.2f} "
            f"win={f.win_rate:.4f} dd={f.max_drawdown_dollars:11,.0f}"
        )
    (OUT / "intrabar.json").write_text(json.dumps(rows, indent=1) + "\n")

    print("\n=== C. what the edge is made of, no-stop run, per exit reason")
    res = variants["without stop"]
    from collections import defaultdict

    by = defaultdict(list)
    for t in res.trades:
        by[t.exit_reason.value].append(t)
    for reason, ts in sorted(by.items()):
        gross = sum(t.points * 20.0 for t in ts)
        print(
            f"  {reason:20s} n={len(ts):5d} gross={gross:12,.0f} avg={gross/len(ts):9,.2f} "
            f"wins={sum(1 for t in ts if t.points > 0)}"
        )

    print("\n=== D. per-year, no stop")
    for y in (2023, 2024, 2025):
        w = SampleWindow(
            date(2022, 12, 27) if y == 2023 else date(y, 1, 1),
            date(2023, 12, 31) if y == 2023 else date(y, 12, 11),
            str(y),
        )
        sm = res.summary(w)
        print(
            f"  {y}: trades={sm.trades:5d} net={sm.net_dollars:12,.0f} avg={sm.avg_dollars:8.2f} "
            f"win={sm.win_rate:.4f} dd={sm.max_drawdown_dollars:11,.0f}"
        )


if __name__ == "__main__":
    main()
