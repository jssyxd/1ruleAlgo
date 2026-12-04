"""Splits the published-rule trades by side and compares them with the market's own drift.

Run:  /tmp/ak-smoke/bin/python audit/side_breakdown.py
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from one_bar_audit import MARKETS, binance_30m, yahoo_30m

CACHE = Path("audit/cache")
OUT = Path("audit/results")


def main() -> None:
    rows = []
    for symbol, market in MARKETS.items():
        bars = (
            binance_30m(symbol, "2020-01", "2026-11", CACHE)
            if market.kind == "crypto"
            else yahoo_30m(symbol, CACHE)
        )
        trades = pd.read_csv(OUT / f"trades_{symbol.replace('=', '_')}.csv")
        trades["dollars"] = trades["points"] * market.multiplier
        drift_points = float(bars["close"].iloc[-1] - bars["open"].iloc[0])
        for side in ("long", "short"):
            part = trades[trades["side"] == side]
            rows.append(
                {
                    "symbol": symbol,
                    "side": side,
                    "trades": len(part),
                    "share_of_trades": len(part) / len(trades),
                    "avg_dollars": float(part["dollars"].mean()),
                    "total_dollars": float(part["dollars"].sum()),
                    "win_rate": float((part["dollars"] > 0).mean()),
                }
            )
        rows.append(
            {
                "symbol": symbol,
                "side": "market_drift_one_unit",
                "trades": 1,
                "share_of_trades": float("nan"),
                "avg_dollars": drift_points * market.multiplier,
                "total_dollars": drift_points * market.multiplier,
                "win_rate": float("nan"),
            }
        )
    frame = pd.DataFrame(rows)
    frame.to_csv(OUT / "side_breakdown.csv", index=False)
    print(frame.to_string(index=False))


if __name__ == "__main__":
    main()
