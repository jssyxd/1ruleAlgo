"""Macro against micro: the stress matrix and the abandonment verdict.

The macro side is the zero-friction rule. The micro side here is a parametric friction
model, not an order book: the lake holds no L2 depth and no tick store, so a real
queue-position and impact test cannot run. Every number below is therefore a model
output, and the verdict is provisional until L2 data exists.

Writes results/macro_stress.json.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import numpy as np

from macro_ablation import LAKE_SYMBOLS, RAW, nq_bars
from onerule.macro import MacroBars, MacroSpec, lake_bars, metrics_for, run_macro

LAKE = Path(
    os.environ.get("ONE_BAR_LAKE_ROOT", Path(__file__).resolve().parents[2] / "data" / "datalake")
)
RESULTS = Path("results")
BOUNDARY = np.datetime64("2025-01-01T00:00:00", "ns")

# the venue's own taker cost per fill, in basis points of notional, from the frozen table
VENUE_FEE_BPS = {
    "BTCUSDT": 5.0, "ETHUSDT": 5.0, "SOLUSDT": 5.0, "BNBUSDT": 5.0,
    "SPY": 0.07, "QQQ": 0.07, "MDY": 0.07,
    "US500": 2.0, "USTEC": 2.0, "US30": 2.0,
    "QQQUSDT": 5.0, "SPYUSDT": 5.0, "NDX100USDT": 5.0, "SP500USDT": 5.0,
    "NQ": 0.105,
}

# One fill's slippage in basis points, from each instrument's own microstructure: one CME
# tick on NQ, one cent on an ETF, a typical perpetual spread on crypto. The lake holds no
# tick or depth data, so these are stated assumptions, not measurements.
BASE_SLIPPAGE_BPS = {
    "NQ": 0.125, "SPY": 0.014, "QQQ": 0.014, "MDY": 0.02,
    "US500": 0.3, "USTEC": 0.3, "US30": 0.3,
    "BTCUSDT": 0.5, "ETHUSDT": 0.5, "SOLUSDT": 0.5, "BNBUSDT": 0.5,
    "QQQUSDT": 0.5, "SPYUSDT": 0.5, "NDX100USDT": 0.5, "SP500USDT": 0.5,
}

# The three cases the brief names. Depth and latency are not observable here, so they
# enter as a slippage multiple and as a refusal rate, which is what they do to a fill.
CASES: tuple[tuple[str, float, dict[str, object]], ...] = (
    ("macro", 0.0, {"fee_bps": 0.0, "delay_ms": 0.0}),
    ("base", 1.0, {}),
    ("adverse", 2.5, {"reject_every": 5, "adverse_selection": True}),
    ("worst", 10.0, {"fee_bps": 2.0, "reject_every": 2, "adverse_selection": True,
                     "gap_through_stop": True}),
)

# Two cost profiles: the instrument's own venue, and a zero-fee venue that forces a
# 300 ms placement and cancel delay, which is the Lighter shape the brief named.
PROFILES: tuple[tuple[str, str, float], ...] = (
    ("venue", "own fee and spread", 0.0),
    ("lighter", "zero maker and taker fee, 300 ms forced delay", 300.0),
)


def verdict(base_retention: float, adverse_sharpe: float) -> str:
    """The brief's rule: a base retention below half, or a negative adverse-case Sharpe, abandons."""
    if adverse_sharpe <= 0:
        return "ABANDON"
    if base_retention < 0.5:
        return "ABANDON"
    return "SURVIVES"


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    bars_by_symbol: dict[str, MacroBars] = {"NQ": nq_bars()}
    for symbol, relative, _ in LAKE_SYMBOLS:
        path = LAKE / relative
        if path.exists():
            bars_by_symbol[symbol] = lake_bars(str(path), symbol)

    payload: dict[str, object] = {"cases": [name for name, _, _ in CASES], "instruments": {}}
    for symbol, bars in bars_by_symbol.items():
        venue_fee = VENUE_FEE_BPS.get(symbol, 5.0)
        slippage = BASE_SLIPPAGE_BPS.get(symbol, 0.5)
        profiles = {}
        for profile, label, delay in PROFILES:
            fee = 0.0 if profile == "lighter" else venue_fee
            base_slippage = 0.0 if profile == "lighter" else slippage
            rows = []
            macro_net = 0.0
            for name, multiple, overrides in CASES:
                params = {
                    "fee_bps": fee,
                    "slippage_bps": base_slippage * multiple,
                    "delay_ms": delay,
                    **overrides,
                }
                spec = replace(RAW, **params)
                result = run_macro(bars, spec)
                dates = bars.start[result.entry_index]
                before = dates < BOUNDARY
                insample = metrics_for(result, bars.trade_date[result.entry_index], before)
                outofsample = metrics_for(result, bars.trade_date[result.entry_index], ~before)
                net = float(result.pnl.sum())
                if name == "macro":
                    macro_net = net
                retention = net / macro_net if macro_net else 0.0
                rows.append(
                    {
                        "case": name,
                        "trades": int(len(result.pnl)),
                        "net_points": round(net, 2),
                        "avg_points": round(float(result.pnl.mean()), 3) if len(result.pnl) else 0.0,
                        "win_rate": round(float((result.pnl > 0).mean()), 4) if len(result.pnl) else 0.0,
                        "sharpe": round(outofsample["sharpe"], 3),
                        "in_sample_sharpe": round(insample["sharpe"], 3),
                        "retention": round(retention, 3),
                    }
                )
            decision = verdict(rows[1]["retention"], rows[2]["sharpe"])
            print(f"\n=== {symbol} on {profile}: {label} ===")
            print(f"{'case':10s} {'trades':>7s} {'net points':>13s} {'avg':>9s} {'win':>6s} {'OOS sharpe':>11s} {'retention':>10s}")
            for row in rows:
                print(
                    f"{row['case']:10s} {row['trades']:7d} {row['net_points']:13.2f} {row['avg_points']:9.3f} "
                    f"{row['win_rate']:6.3f} {row['sharpe']:11.3f} {row['retention']:10.3f}"
                )
            print(
                f"  verdict: {decision}  (base retention {rows[1]['retention']:.3f}, "
                f"adverse sharpe {rows[2]['sharpe']:.3f})"
            )
            profiles[profile] = {"fee_bps": fee, "slippage_bps": base_slippage,
                                 "delay_ms": delay, "cases": rows, "verdict": decision}
        payload["instruments"][symbol] = profiles
    (RESULTS / "macro_stress.json").write_text(json.dumps(payload, indent=1) + "\n")
    print(f"\nwrote {RESULTS / 'macro_stress.json'}")


if __name__ == "__main__":
    main()
