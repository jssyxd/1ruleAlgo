"""How often a 30-minute bar is even wide enough to reach the published stop.

Run:  /tmp/ak-smoke/bin/python audit/stop_reachability.py
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from one_bar_audit import MARKETS, binance_30m, yahoo_30m

CACHE = Path("audit/cache")


def main() -> None:
    rows = []
    for symbol, market in MARKETS.items():
        bars = (
            binance_30m(symbol, "2020-01", "2026-11", CACHE)
            if market.kind == "crypto"
            else yahoo_30m(symbol, CACHE)
        )
        stop_points = market.stop_dollars / market.multiplier
        span = bars["high"] - bars["low"]
        rows.append(
            {
                "symbol": symbol,
                "stop_points": stop_points,
                "median_bar_range_points": float(span.median()),
                "p90_bar_range_points": float(span.quantile(0.9)),
                "bars_wider_than_stop": float((span >= stop_points).mean()),
                "stop_in_median_bars": stop_points / float(span.median()),
            }
        )
    frame = pd.DataFrame(rows)
    frame.to_csv(Path("audit/results/stop_reachability.csv"), index=False)
    print(frame.to_string(index=False))


if __name__ == "__main__":
    main()
