"""Calmar check: repo uses the BAR-SPAN year count, not the trade-timestamp span.

The repo's metrics() computes years from the prepared bar frame's first/last ts_event,
while a recomputation from the trade CSVs naturally uses the first/last entry timestamp.
This script computes BOTH so the Calmar difference is explained rather than hand-waved.

Usage: python3 calmar_convention.py <results_dir>
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pandas as pd

from nautilus.prepare import prepare
from nautilus.series import SERIES


def main() -> None:
    out = Path(sys.argv[1])
    rows = []
    for key in ["ES", "EMD", "YM", "QQQ", "SPY"]:
        trades = pd.read_csv(out / f"trades_{key}.csv")
        net = trades["net_dollars"].to_numpy(dtype=float)
        daily = pd.Series(net).groupby(trades["session"].astype(str).to_numpy()).sum().sort_index()
        equity = daily.cumsum()
        max_dd = float((equity - equity.cummax()).min())
        total = float(net.sum())

        frame = prepare(SERIES[key]).frame
        bar_years = (frame["ts_event"].iloc[-1] - frame["ts_event"].iloc[0]) / 1e9 / 86400 / 365.25
        ts = pd.to_datetime(trades["entry_ts_ns"], unit="ns", utc=True)
        trade_years = (ts.max() - ts.min()).total_seconds() / 86400 / 365.25

        rows.append(
            {
                "series": key,
                "total_net": total,
                "max_dd": max_dd,
                "bar_span_years": bar_years,
                "trade_span_years": trade_years,
                "calmar_bar_span": total / bar_years / abs(max_dd),
                "calmar_trade_span": total / trade_years / abs(max_dd),
            }
        )
    print(pd.DataFrame(rows).to_string(index=False))
    pd.DataFrame(rows).to_csv("/tmp/verify_alphakiln/evidence/calmar_convention.csv", index=False)


if __name__ == "__main__":
    main()
