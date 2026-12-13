"""Independent recomputation of metrics from per-trade CSVs.

Recomputes trade count, win rate, avg net, total net, max drawdown (daily equity),
Sharpe, Calmar, profit factor, trades-per-active-day, stop breach rate, slippage stats,
and the CSV row-count / final-equity invariants. Deliberately does NOT import the repo's
metrics() so a bug in it cannot hide behind itself.

Usage: python3 recompute.py <results_dir> [<results_dir> ...]
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

SPEC = {  # dollars per point and quantity, from nautilus/series.py
    "ES": (5.0, 1),
    "EMD": (1.0, 100),
    "YM": (5.0, 1),
    "QQQ": (1.0, 100),
    "SPY": (1.0, 100),
}
TICK = {"ES": 0.01, "EMD": 1e-6, "YM": 0.01, "QQQ": 1e-6, "SPY": 1e-6}


def compute(path: Path) -> dict:
    trades = pd.read_csv(path)
    key = path.stem.replace("trades_", "")
    dpp, qty = SPEC[key]
    net = trades["net_dollars"].to_numpy(dtype=float)
    gross = trades["gross_dollars"].to_numpy(dtype=float)
    session = trades["session"].astype(str)
    daily = pd.Series(net).groupby(session.to_numpy()).sum().sort_index()
    equity = daily.cumsum()
    drawdown = equity - equity.cummax()
    returns = daily.to_numpy(dtype=float)
    std = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    mean = float(returns.mean())
    wins = float(net[net > 0].sum())
    losses = float(-net[net < 0].sum())
    # years: span of the trade timestamps (entry), same convention as the repo metrics()
    ts = pd.to_datetime(trades["entry_ts_ns"], unit="ns", utc=True)
    years = (ts.max() - ts.min()).total_seconds() / 86400 / 365.25
    annual = float(net.sum()) / years if years > 0 else float("nan")
    max_dd = float(drawdown.min())
    size = dpp * qty
    return {
        "series": key,
        "csv_rows": int(len(trades)),
        "trades": len(trades),
        "active_days": int(daily.index.nunique()),
        "trades_per_active_day": len(trades) / max(daily.index.nunique(), 1),
        "win_rate": float((net > 0).mean()),
        "avg_trade_net": float(net.mean()),
        "avg_trade_gross": float(gross.mean()),
        "total_net": float(net.sum()),
        "total_gross": float(gross.sum()),
        "max_dd": max_dd,
        "sharpe": mean / std * math.sqrt(252) if std > 0 else float("nan"),
        "calmar": annual / abs(max_dd) if max_dd < 0 else float("nan"),
        "profit_factor": wins / losses if losses > 0 else float("nan"),
        "stop_breach_rate": float(trades["stop_breached"].astype(str).str.lower().eq("true").mean()),
        "years": years,
        "final_equity_after": float(trades["equity_after"].iloc[-1]),
        "equity_after_equals_total_net": bool(abs(float(trades["equity_after"].iloc[-1]) - float(net.sum())) < 1e-6),
        "max_abs_slippage_ticks": float(trades["slippage_ticks"].abs().max()),
        "mean_slippage_ticks": float(trades["slippage_ticks"].mean()),
        "mean_slippage_dollars": float(trades["slippage_dollars"].mean()),
        "abs_mean_slippage_dollars": float(trades["slippage_dollars"].abs().mean()),
        "tick_value_dollars": TICK[key] * size,
    }


def main() -> None:
    out = {}
    for raw in sys.argv[1:]:
        d = Path(raw)
        rows = []
        for path in sorted(d.glob("trades_*.csv")):
            rows.append(compute(path))
        meta = {}
        for path in sorted(d.glob("*.json")):
            meta[path.stem] = json.loads(path.read_text())
        out[d.name] = {"recomputed": rows, "repo_json": meta}
        print(f"== {d}")
        for r in rows:
            print(json.dumps(r, indent=2))
    Path("/tmp/verify_alphakiln/recomputed.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
