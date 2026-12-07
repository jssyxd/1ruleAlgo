"""Zero-friction macro run over the five datalake series: one row per trade, one row of metrics.

Run:  python3 -m macro.run --series ES EMD YM QQQ SPY --out results/macro

Commission, slippage, funding and capacity are all zero here, so gross dollars are net dollars
and the numbers are an upper bound that no microstructure layer can reach. `off_grid_fills`
says how much of that bound is unreachable for a second reason: the equity proxies declare a
grid 10,000 times finer than the real exchange tick.
"""

from __future__ import annotations

import argparse
import gc
import json
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from macro.frame import SeriesBars, load
from macro.rule import CONTRACTS, RuleConfig, Trades, config_for, metrics, simulate
from nautilus.series import SERIES

# `nautilus/prepare.py` guarantees that rounding to the declared grid moves no bar; it does not
# put prices on the grid the exchange actually quotes. These are the real ticks of the three
# equity proxies, and the declared 0.000001 increment is four orders of magnitude finer.
REAL_EXCHANGE_TICK = {"EMD": 0.01, "QQQ": 0.01, "SPY": 0.01}
# ES and YM are index CFDs. 0.01 is the CFD's own grid, and no exchange tick describes a CFD,
# so "is this fill on the real grid" has no answer for them; the row records that instead.
NO_REAL_TICK = "no exchange tick exists for an index CFD proxy"
# A price off the 0.01 grid differs from it by at least 1e-6, so this tolerance only absorbs
# float representation noise.
GRID_TOLERANCE = 1e-6


def off_grid_fills(prices: np.ndarray, tick: float) -> int:
    """Count prices that the real book could never quote at this tick size."""
    return int((np.abs(prices - np.round(prices / tick) * tick) > tick * GRID_TOLERANCE).sum())


def grid_report(key: str, trades: Trades) -> dict:
    """How many fills sit off the real exchange grid, or why that cannot be answered."""
    if key not in REAL_EXCHANGE_TICK:
        return {"real_tick": None, "off_grid_fills": None, "fills": 2 * len(trades), "grid_note": NO_REAL_TICK}
    tick = REAL_EXCHANGE_TICK[key]
    fills = np.concatenate([trades.entry_px, trades.exit_px])
    off_grid = off_grid_fills(fills, tick)
    return {
        "real_tick": tick,
        "off_grid_fills": off_grid,
        "fills": int(len(fills)),
        "off_grid_share": off_grid / len(fills) if len(fills) else float("nan"),
        "grid_note": f"declared increment {SERIES[key].price_increment} vs real tick {tick}",
    }


def trades_frame(bars: SeriesBars, trades: Trades, config: RuleConfig) -> pd.DataFrame:
    """One row per trade: the trading day, the two fills and what the trade made."""
    dollars = trades.points * config.dollars_per_point * CONTRACTS
    return pd.DataFrame(
        {
            "series": bars.key,
            "proxy": bars.spec.proxy,
            "session": trades.session.astype("datetime64[D]").astype(str),
            "side": np.where(trades.side > 0, "long", "short"),
            "entry_ts": pd.to_datetime(bars.ts_ns[trades.entry_bar], unit="ns", utc=True),
            "entry_px": trades.entry_px,
            "exit_ts": pd.to_datetime(bars.ts_ns[trades.exit_bar], unit="ns", utc=True),
            "exit_px": trades.exit_px,
            "points": trades.points,
            "dollars": dollars,
            "stop_hit": trades.stop_hit,
        }
    )


def run_series(key: str, out: Path, stop_mode: str) -> dict:
    bars = load(key)
    config = config_for(bars.spec, stop_mode)
    trades = simulate(bars.ts_ns, bars.open, bars.high, bars.low, bars.close, config)
    row = {
        "series": bars.key,
        "proxy": bars.spec.proxy,
        "bars": bars.rows,
        "stop_mode": stop_mode,
        "round_turn_cost": 0.0,
        **metrics(trades, bars.ts_ns, config),
        **grid_report(key, trades),
        "caveat": bars.spec.caveat,
    }
    trades_frame(bars, trades, config).to_csv(out / f"trades_{key}.csv", index=False)
    (out / f"{key}.json").write_text(json.dumps(row, indent=2, default=str))
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--out", default="results/macro")
    parser.add_argument(
        "--stop-mode", default="close_confirmed", choices=["close_confirmed", "adverse_extreme", "none"]
    )
    parser.add_argument("--jobs", type=int, default=0)
    args = parser.parse_args()
    jobs = args.jobs or min(len(args.series), os.cpu_count() or 1)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # fork, so the workers inherit the already-imported numpy, pandas and nautilus stack, and
    # freeze the heap first so the five forks copy as few pages as possible.
    gc.collect()
    gc.freeze()
    context = multiprocessing.get_context("fork")
    with ProcessPoolExecutor(max_workers=jobs, mp_context=context) as pool:
        rows = list(pool.map(run_series, args.series, [out] * len(args.series), [args.stop_mode] * len(args.series)))
    pd.DataFrame(rows).to_csv(out / "metrics.csv", index=False)
    for row in rows:
        grid = row["off_grid_fills"]
        print(
            f"{row['series']} ({row['proxy']}): trades={row['trades']} total={row.get('total')} "
            f"sharpe={row.get('sharpe')} calmar={row.get('calmar')} "
            f"profit_factor={row.get('profit_factor')} "
            f"off_grid_fills={grid if grid is not None else 'unanswerable'}"
        )


if __name__ == "__main__":
    main()
