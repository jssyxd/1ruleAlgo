"""Macro ablation and the entry/exit search, with an in-sample and out-of-sample split.

Everything here is zero friction: no fees, no slippage, no order book. The question is
whether the rule has positive expectancy before any of that. The execution layer answers
the other question, what the fills cost.

The grid is fixed before the run. The winner is chosen on the bars before 2025 and
reported on 2025 onward, so no configuration is judged on the window it was picked from.

Writes results/macro_ablation.json.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import date, datetime, time, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from onerule import load_bars, to_domain_bars
from onerule.macro import MacroBars, MacroSpec, lake_bars, metrics_for, run_macro

LAKE = Path(
    os.environ.get("ONE_BAR_LAKE_ROOT", Path(__file__).resolve().parents[2] / "data" / "datalake")
)
RESULTS = Path("results")
NQ_CSV = Path("data/Dataset_NQ_1min_2022_2025.csv")
BOUNDARY = np.datetime64("2025-01-01T00:00:00", "ns")

LAKE_SYMBOLS: tuple[tuple[str, str, float], ...] = (
    ("BTCUSDT", "crypto_perp/30m/BTCUSDT.parquet", 1.0),
    ("ETHUSDT", "crypto_perp/30m/ETHUSDT.parquet", 1.0),
    ("SOLUSDT", "crypto_perp/30m/SOLUSDT.parquet", 1.0),
    ("BNBUSDT", "crypto_perp/30m/BNBUSDT.parquet", 1.0),
    ("SPY", "us_etf/30m/SPY.parquet", 1.0),
    ("QQQ", "us_etf/30m/QQQ.parquet", 1.0),
    ("MDY", "us_etf/30m/MDY.parquet", 1.0),
    ("US500", "us_index_cfd/30m/US500.parquet", 1.0),
    ("USTEC", "us_index_cfd/30m/USTEC.parquet", 1.0),
    ("US30", "us_index_cfd/30m/US30.parquet", 1.0),
    ("QQQUSDT", "perp_proxy/30m/binance_futures_QQQUSDT.parquet", 1.0),
    ("SPYUSDT", "perp_proxy/30m/binance_futures_SPYUSDT.parquet", 1.0),
    ("NDX100USDT", "perp_proxy/30m/bitget_futures_NDX100USDT.parquet", 1.0),
    ("SP500USDT", "perp_proxy/30m/bitget_futures_SP500USDT.parquet", 1.0),
)

# the raw rule, with nothing added
RAW = MacroSpec(lookback=50, stop="none", regime="none", session="all", multiplier=1.0)

# one dimension at a time, so each component's marginal contribution is visible
ABLATION: tuple[tuple[str, MacroSpec], ...] = (
    ("raw", RAW),
    ("stop_points", replace(RAW, stop="points", risk_dollars=1000.0, multiplier=1.0)),
    ("stop_fraction", replace(RAW, stop="fraction")),
    ("stop_atr2", replace(RAW, stop="atr", atr_multiple=2.0)),
    ("regime_range", replace(RAW, regime="range_above_median")),
    ("session_rth", replace(RAW, session="rth")),
    ("session_non_rth", replace(RAW, session="non_rth")),
)

# the search space for the entry and exit conditions
GRID: tuple[MacroSpec, ...] = tuple(
    replace(
        RAW,
        lookback=lookback,
        stop=stop,
        regime=regime,
        session=session,
        risk_dollars=1000.0,
    )
    for lookback in (20, 50, 100)
    for stop in ("none", "fraction", "atr")
    for regime in ("none", "range_above_median")
    for session in ("all", "rth", "non_rth")
)


def nq_bars() -> MacroBars:
    """The NQ bars the engine already uses, so the macro layer can be checked against it."""
    bars = to_domain_bars(load_bars(NQ_CSV).bars)
    start = np.array(
        [bar.start.astimezone(timezone.utc).replace(tzinfo=None) for bar in bars],
        dtype="datetime64[ns]",
    )
    local = pd.DatetimeIndex(start).tz_localize("UTC").tz_convert("America/New_York")
    clock = np.asarray(local.time)
    return MacroBars(
        symbol="NQ",
        start=start,
        open=np.array([bar.open for bar in bars]),
        high=np.array([bar.high for bar in bars]),
        low=np.array([bar.low for bar in bars]),
        close=np.array([bar.close for bar in bars]),
        trade_date=np.array([bar.trade_date.toordinal() for bar in bars], dtype=np.int64),
        final_bar=_final(bars),
        rth=(clock >= time(9, 30)) & (clock < time(16, 0)),
        segment=np.array([bar.segment for bar in bars], dtype=np.int64),
    )


def _final(bars) -> np.ndarray:
    dates = np.array([bar.trade_date.toordinal() for bar in bars], dtype=np.int64)
    final = np.zeros(len(bars), dtype=bool)
    final[:-1] = dates[:-1] != dates[1:]
    final[-1] = True
    return final


def split(bars: MacroBars, result) -> tuple[dict[str, object], dict[str, object]]:
    """The run's metrics before and after the boundary, selected by the entry bar's date."""
    entry_dates = bars.start[result.entry_index]
    before = entry_dates < BOUNDARY
    return metrics_for(result, bars.trade_date[result.entry_index], before), metrics_for(
        result, bars.trade_date[result.entry_index], ~before
    )


def describe(spec: MacroSpec) -> str:
    return (
        f"lookback={spec.lookback} stop={spec.stop} regime={spec.regime} session={spec.session}"
    )


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    payload: dict[str, object] = {
        "boundary": "2025-01-01",
        "raw": describe(RAW),
        "grid_size": len(GRID),
        "instruments": {},
    }
    bars_by_symbol: dict[str, MacroBars] = {"NQ": nq_bars()}
    for symbol, relative, _ in LAKE_SYMBOLS:
        path = LAKE / relative
        if not path.exists():
            print(f"missing {path}")
            continue
        bars_by_symbol[symbol] = lake_bars(str(path), symbol)

    for symbol, bars in bars_by_symbol.items():
        print(f"\n=== {symbol}: {len(bars)} bars, RTH share {bars.rth.mean():.3f} ===")
        ablation_rows = []
        for name, spec in ABLATION:
            result = run_macro(bars, spec)
            insample, outofsample = split(bars, result)
            ablation_rows.append({"name": name, "in_sample": insample, "out_of_sample": outofsample})
            print(
                f"  {name:16s} IS trades={insample['trades']:5d} sharpe={insample['sharpe']:7.3f} "
                f"win={insample['win_rate']:.3f} net={insample['net_points']:12.1f} | "
                f"OOS trades={outofsample['trades']:5d} sharpe={outofsample['sharpe']:7.3f} "
                f"win={outofsample['win_rate']:.3f} net={outofsample['net_points']:12.1f}"
            )
        grid_rows = []
        for spec in GRID:
            result = run_macro(bars, spec)
            insample, outofsample = split(bars, result)
            grid_rows.append(
                {
                    "spec": describe(spec),
                    "in_sample": insample,
                    "out_of_sample": outofsample,
                }
            )
        grid_rows.sort(key=lambda row: row["in_sample"]["sharpe"], reverse=True)
        best = grid_rows[0]
        if best["in_sample"]["trades"] == 0:
            print("  no in-sample data, so no configuration is selected")
        else:
            print(
                f"  best in sample: {best['spec']} sharpe={best['in_sample']['sharpe']:.3f} "
                f"-> out of sample sharpe={best['out_of_sample']['sharpe']:.3f} "
                f"avg={best['out_of_sample']['avg_points']:.3f}"
            )
        payload["instruments"][symbol] = {
            "bars": len(bars),
            "rth_share": float(bars.rth.mean()),
            "ablation": ablation_rows,
            "grid_top5": grid_rows[:5],
            "grid_worst": grid_rows[-1],
        }
    (RESULTS / "macro_ablation.json").write_text(json.dumps(payload, indent=1) + "\n")
    print(f"\nwrote {RESULTS / 'macro_ablation.json'}")


if __name__ == "__main__":
    main()
