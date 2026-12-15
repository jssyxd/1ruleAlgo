"""Re-run the one-rule-one-bar rule in 对话.html on the longer datalake 30m data.

The 2026-12-04 audit (audit/one_bar_audit.py) used Binance spot 30m for crypto and
Yahoo 60-day 30m for futures/ETFs. This script applies the same `simulate` to the
datalake's 30m bars (crypto perps 2020-12..2026-12, index CFDs 2019-01..2026-10,
QQQ/SPY regular hours 2020-12..2026-12) and prints the stop-semantics and cost
sensitivity, so the "beautiful" numbers can be compared with a longer, cleaner sample.

Run from the workspace root:
    python3 verification/design/scripts/dialogue_rereun.py

Note: the 2026-12-04 audit set ES=F's multiplier to 5.0 ($5/point, the Micro E-mini
MES), while CME's E-mini S&P 500 (ES) is $50/point. US500 below is reported with
the corrected 50.0.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
AUDIT = ROOT / "research" / "alphakiln-1ruleAlgo" / "audit"
LAKE = ROOT / "data" / "datalake"
OUT = ROOT / "verification" / "design" / "output" / "dialogue_rereun.json"
sys.path.insert(0, str(AUDIT))

import one_bar_audit as ob  # noqa: E402


def load(path: Path, rth: bool) -> pd.DataFrame:
    df = pd.read_parquet(path).rename(columns={"timestamp": "ts"})
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    if rth:
        et = df["ts"].dt.tz_convert("America/New_York")
        mins = et.dt.hour * 60 + et.dt.minute
        df = df[(mins >= 570) & (mins < 960)]
    return (
        df[["ts", "open", "high", "low", "close"]]
        .dropna()
        .drop_duplicates("ts")
        .sort_values("ts")
        .reset_index(drop=True)
    )


SERIES = {
    "BTCUSDT-perp": (LAKE / "crypto_perp/30m/BTCUSDT.parquet", False,
                     ob.Market("BTCUSDT", "crypto", 1.0, math.sqrt(365), 0)),
    "ETHUSDT-perp": (LAKE / "crypto_perp/30m/ETHUSDT.parquet", False,
                     ob.Market("ETHUSDT", "crypto", 1.0, math.sqrt(365), 0)),
    "SOLUSDT-perp": (LAKE / "crypto_perp/30m/SOLUSDT.parquet", False,
                     ob.Market("SOLUSDT", "crypto", 1.0, math.sqrt(365), 0)),
    "USTEC-cfd": (LAKE / "us_index_cfd/30m/USTEC.parquet", False,
                  ob.Market("USTEC", "future", 20.0, math.sqrt(252), 22)),
    "US500-cfd": (LAKE / "us_index_cfd/30m/US500.parquet", False,
                  ob.Market("US500", "future", 50.0, math.sqrt(252), 22)),
    "US30-cfd": (LAKE / "us_index_cfd/30m/US30.parquet", False,
                 ob.Market("US30", "future", 5.0, math.sqrt(252), 22)),
    "QQQ-etf": (LAKE / "us_etf/30m/QQQ.parquet", True,
                ob.Market("QQQ", "etf", 100.0, math.sqrt(252), 14)),
    "SPY-etf": (LAKE / "us_etf/30m/SPY.parquet", True,
                ob.Market("SPY", "etf", 100.0, math.sqrt(252), 14)),
}

VARIANTS = [
    ob.Params(label="published_close_confirmed"),
    ob.Params(label="stop_none", stop_mode="none"),
    ob.Params(label="stop_adverse", stop_mode="adverse_extreme"),
    ob.Params(label="no_stop_cost_5bps", stop_mode="none", cost_bps=5.0),
    ob.Params(label="no_stop_cost_20bps", stop_mode="none", cost_bps=20.0),
    ob.Params(label="published_cost_4.20", cost_per_trade=4.20),
]


def main() -> None:
    rows = {}
    for name, (path, rth, market) in SERIES.items():
        bars = load(path, rth)
        span = bars["high"] - bars["low"]
        per = {
            "bars": len(bars),
            "first": str(bars["ts"].iloc[0]),
            "last": str(bars["ts"].iloc[-1]),
            "median_bar_range": float(span.median()),
        }
        for p in VARIANTS:
            m = ob.metrics(ob.simulate(bars, market, p), bars, market, p)
            if m.get("trades", 0):
                per[p.label] = {
                    "trades": m["trades"],
                    "win_rate": round(m["win_rate"], 4),
                    "avg_net": round(m["avg_trade_net"], 2),
                    "total_net": round(m["total_net"], 2),
                    "max_dd": round(m["max_dd"], 2),
                    "sharpe": round(m["sharpe"], 3),
                    "profit_factor": round(m["profit_factor"], 3),
                    "stop_hit_rate": round(m["stop_hit_rate"], 4),
                }
        rows[name] = per
    OUT.write_text(json.dumps(rows, indent=1) + "\n")
    for name, per in rows.items():
        p = per["published_close_confirmed"]
        n = per["stop_none"]
        a = per["stop_adverse"]
        print(f"{name:<14} {per['bars']:>6} bars  pub={p['total_net']:>12.2f} "
              f"(n={p['trades']}, dd={p['max_dd']:.0f})  "
              f"none={n['total_net']:>12.2f}  adverse={a['total_net']:>12.2f}")
    print("wrote", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
