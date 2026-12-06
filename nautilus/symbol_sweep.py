"""Full-length backtests for every calibrated lake series that has volume.

Run:  python3 -m nautilus.symbol_sweep --out results/symbols

Each symbol runs on its own out directory with a per-symbol synthetic print cap, chosen so the
quote stream stays inside a memory budget while the price step stays close to the venue tick.
The plan is printed before anything runs, so the resolution cost of each symbol is visible.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd

from nautilus.calibration import load_all, load_frame, specs_for
from nautilus.okx_backtest import VARIANTS, run_variant
from nautilus.okx_specs import BAR_NS
from nautilus.okx_verify import verify_variant

QUOTE_BUDGET = 4_000_000
MAX_CAP = 1000
MIN_CAP = 50


def plan(row, frame, specs, budget: int = QUOTE_BUDGET) -> dict:
    """Largest print cap that fits the budget, or the longest window that does."""
    span = float((frame["high"] - frame["low"]).median())
    price = float(frame["close"].median())
    for cap in range(MAX_CAP, MIN_CAP - 1, -50):
        step = max(specs.tick, math.ceil(span / cap / specs.tick) * specs.tick)
        per_bar = 2 * min(cap, span / specs.tick)
        if per_bar * len(frame) <= budget:
            return {
                "cap": cap,
                "bars": len(frame),
                "step": step,
                "step_bps": step / price * 1e4,
                "price": price,
                "quotes": int(per_bar * len(frame)),
            }
    cap = MIN_CAP
    step = max(specs.tick, math.ceil(span / cap / specs.tick) * specs.tick)
    per_bar = 2 * min(cap, span / specs.tick)
    bars = max(2000, int(budget / per_bar))
    return {
        "cap": cap,
        "bars": min(bars, len(frame)),
        "step": step,
        "step_bps": step / price * 1e4,
        "price": price,
        "quotes": int(per_bar * min(bars, len(frame))),
    }


def collect(out: Path) -> None:
    """Rebuild the sweep table from the per-symbol metrics files."""
    rows = []
    for path in sorted(out.glob("*/metrics_*.json")):
        rows.append(json.loads(path.read_text()))
    if not rows:
        print(f"no metrics under {out}")
        return
    table = pd.DataFrame(rows)
    table.to_csv(out / "sweep.csv", index=False)
    (out / "sweep.json").write_text(json.dumps(rows, indent=2, default=str))
    columns = [
        "symbol",
        "family",
        "trades",
        "entry_fill_rate",
        "avg_gross_bps",
        "avg_fee_bps",
        "avg_net_bps",
        "total_net",
        "final_equity",
        "max_drawdown",
        "win_rate",
        "below_min_size",
        "verified",
    ]
    present = [column for column in columns if column in table]
    ordered = table.sort_values(by="total_net", ascending=False, na_position="last")
    print(ordered[present].to_string(index=False))
    print(f"\n{len(rows)} rows, wrote {out}/sweep.csv")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", nargs="+", default=["taker_stop"])
    parser.add_argument("--out", default="results/symbols")
    parser.add_argument("--budget", type=int, default=QUOTE_BUDGET)
    parser.add_argument("--only", nargs="*", default=None, help="calibration keys to run")
    parser.add_argument("--collect", action="store_true", help="rebuild the table from per-symbol artifacts")
    args = parser.parse_args()

    if args.collect:
        return collect(Path(args.out))

    rows = load_all()
    keys = [key for key, row in rows.items() if row.has_volume]
    if args.only:
        keys = [key for key in keys if key in args.only]

    results = []
    for key in keys:
        row = rows[key]
        frame = load_frame(row)
        specs = specs_for(row)
        settings = plan(row, frame, specs, args.budget)
        window = frame.tail(settings["bars"]).reset_index(drop=True)
        out = Path(args.out) / row.symbol
        out.mkdir(parents=True, exist_ok=True)
        from nautilus_trader.model.objects import Currency

        currency = Currency.from_str(row.quote_currency)
        print(
            f"\n{key}: bars={settings['bars']} cap={settings['cap']} step={settings['step']:g} "
            f"({settings['step_bps']:.2f} bp) quotes~{settings['quotes']}"
        )
        for name in args.variants:
            variant = VARIANTS[name]
            metrics = run_variant(variant, window, specs, out, currency, settings["cap"])
            check = verify_variant(name, out, window, specs, settings["cap"], strict=False)
            metrics["symbol"] = row.symbol
            metrics["key"] = key
            metrics["family"] = row.family
            metrics["plan"] = settings
            metrics["verified"] = f"{check['checked']}/{check['trades']}"
            metrics["verify_failures"] = check.get("failures", [])
            results.append(metrics)
            print(
                f"  {name}: trades={metrics.get('trades', 0)} net={metrics.get('total_net')} "
                f"avg_net_bps={metrics.get('avg_net_bps')} equity={metrics.get('final_equity')} "
                f"verified={metrics['verified']}"
            )
            (out / f"metrics_{name}.json").write_text(json.dumps(metrics, indent=2, default=str))

    table = pd.DataFrame(results)
    Path(args.out).mkdir(parents=True, exist_ok=True)
    table.to_csv(Path(args.out) / "sweep.csv", index=False)
    (Path(args.out) / "sweep.json").write_text(json.dumps(results, indent=2, default=str))
    print(f"\nwrote {args.out}/sweep.csv with {len(results)} rows")


if __name__ == "__main__":
    main()
