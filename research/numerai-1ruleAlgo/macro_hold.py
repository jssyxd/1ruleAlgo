"""Hold length against the stop, and a zero-fee venue with a forced delay.

The brief asked two questions: does holding two or three bars instead of one raise the
gross, and what does a venue with no maker or taker fee and a forced 300 ms placement
delay do to the same rule. Both are answered at zero friction first, then with the
delay's cost added.

Writes results/macro_hold.json.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import numpy as np

from macro_ablation import LAKE_SYMBOLS, nq_bars
from onerule.macro import MacroBars, MacroSpec, delay_slippage_bps, lake_bars, metrics_for, run_macro

LAKE = Path(
    os.environ.get("ONE_BAR_LAKE_ROOT", Path(__file__).resolve().parents[2] / "data" / "datalake")
)
RESULTS = Path("results")
BOUNDARY = np.datetime64("2025-01-01T00:00:00", "ns")
HOLDS = (1, 2, 3)
STOPS = ("none", "points", "fraction", "atr")
BASE = MacroSpec(lookback=50, stop="none", regime="none", session="all", multiplier=1.0)
LIGHTER_DELAY_MS = 300.0


def windows(bars: MacroBars, result) -> tuple[dict[str, object], dict[str, object]]:
    dates = bars.start[result.entry_index]
    before = dates < BOUNDARY
    return (
        metrics_for(result, bars.trade_date[result.entry_index], before),
        metrics_for(result, bars.trade_date[result.entry_index], ~before),
    )


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    bars_by_symbol: dict[str, MacroBars] = {"NQ": nq_bars()}
    for symbol, relative, _ in LAKE_SYMBOLS:
        path = LAKE / relative
        if path.exists():
            bars_by_symbol[symbol] = lake_bars(str(path), symbol)

    payload: dict[str, object] = {"holds": HOLDS, "stops": STOPS, "instruments": {}}
    for symbol, bars in bars_by_symbol.items():
        rows = []
        for hold in HOLDS:
            for stop in STOPS:
                spec = replace(BASE, hold_bars=hold, stop=stop, risk_dollars=1000.0)
                result = run_macro(bars, spec)
                if not len(result.pnl):
                    continue
                insample, outofsample = windows(bars, result)
                rows.append(
                    {
                        "hold": hold,
                        "stop": stop,
                        "trades": int(len(result.pnl)),
                        "net_points": round(float(result.pnl.sum()), 2),
                        "avg_points": round(float(result.pnl.mean()), 3),
                        "win_rate": round(float((result.pnl > 0).mean()), 4),
                        "worst_trade_points": round(float(result.pnl.min()), 2),
                        "max_drawdown_points": round(result.max_drawdown_dollars, 2),
                        "in_sample_sharpe": round(insample["sharpe"], 3),
                        "out_of_sample_sharpe": round(outofsample["sharpe"], 3),
                    }
                )
        best = max(rows, key=lambda row: row["out_of_sample_sharpe"]) if rows else None
        delay_bps = delay_slippage_bps(bars, LIGHTER_DELAY_MS)
        lighter = None
        if best is not None:
            spec = replace(
                BASE,
                hold_bars=best["hold"],
                stop=best["stop"],
                risk_dollars=1000.0,
                delay_ms=LIGHTER_DELAY_MS,
                fee_bps=0.0,
                slippage_bps=0.0,
            )
            result = run_macro(bars, spec)
            insample, outofsample = windows(bars, result)
            lighter = {
                "hold": best["hold"],
                "stop": best["stop"],
                "delay_bps": round(delay_bps, 4),
                "trades": int(len(result.pnl)),
                "net_points": round(float(result.pnl.sum()), 2),
                "out_of_sample_sharpe": round(outofsample["sharpe"], 3),
                "retention": round(
                    float(result.pnl.sum()) / best["net_points"], 3
                ) if best["net_points"] else None,
            }
        print(f"\n=== {symbol} ({len(bars)} bars) ===")
        print(f"{'hold':>5s} {'stop':>9s} {'trades':>7s} {'net points':>13s} {'avg':>9s} {'win':>6s} {'worst':>10s} {'OOS sharpe':>11s}")
        for row in rows:
            print(
                f"{row['hold']:5d} {row['stop']:>9s} {row['trades']:7d} {row['net_points']:13.2f} "
                f"{row['avg_points']:9.3f} {row['win_rate']:6.3f} {row['worst_trade_points']:10.2f} "
                f"{row['out_of_sample_sharpe']:11.3f}"
            )
        if best is not None:
            print(f"  best out of sample: hold {best['hold']} stop {best['stop']}")
        if lighter is not None:
            print(
                f"  zero-fee venue, {LIGHTER_DELAY_MS:.0f} ms delay costs {lighter['delay_bps']} bps a fill: "
                f"net {lighter['net_points']} vs {best['net_points']} frictionless, "
                f"retention {lighter['retention']}"
            )
        payload["instruments"][symbol] = {
            "bars": len(bars),
            "rows": rows,
            "best_out_of_sample": best,
            "zero_fee_venue": lighter,
        }
    (RESULTS / "macro_hold.json").write_text(json.dumps(payload, indent=1) + "\n")
    print(f"\nwrote {RESULTS / 'macro_hold.json'}")


if __name__ == "__main__":
    main()
