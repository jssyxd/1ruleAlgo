"""Confidence interval on the baseline rule's own out-of-sample performance.

Run:  python3 -m macro.baseline_ci --out results/ablation
      python3 -m macro.baseline_ci --series QQQ --period in_sample --out /tmp/baseline_ci

`macro.ablation` bootstraps the *delta* between the baseline and one switched-on component. This
module bootstraps the baseline itself, so the rule's own out-of-sample number carries an interval
instead of a bare point. It reuses the ablation's split (`SPLIT_DATE`), its baseline configuration
(`BASELINE`), its resampling unit (one trading session) and its seed, so the two intervals are read
off one procedure and no second convention is introduced.

Two choices worth stating, both inherited rather than made here:

* **What is resampled.** A trading session that carried at least one baseline trade in the period.
  That is the array `macro.rule.metrics` reduces, so the point estimate here is the number
  `macro.ablation` reports for the baseline and the interval sits around that number rather than
  around a different statistic. Sessions with no trade are not resampled; `macro.ablation`'s
  delta bootstrap uses the full calendar because a component and the baseline sit on different
  frames, which is not the case here.
* **Which bounds.** The 5th percentile the retention rule reads (`CI_LOW_QUANTILE`) and its mirror
  at the 95th, i.e. a two-sided 90% percentile interval.

This module measures and reports. It applies no threshold, compares nothing against zero, names no
component and writes no verdict; `macro/verdict.py` (M3) is the only place a decision is taken.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from macro.ablation import (
    BASELINE,
    BOOTSTRAP_DRAWS,
    BOOTSTRAP_SEED,
    CI_LOW_QUANTILE,
    EXIT_MODES,
    PERIODS,
    SPLIT_DATE,
    FrameCache,
    bootstrap_sharpe,
    evaluate,
    fmt,
    period_mask,
    period_metrics,
    subset,
    trade_dollars,
)
from macro.rule import ANNUALISATION
from nautilus.series import SERIES

# Every metric is a function of the per-session dollars array, so one resample serves all of them.
METRICS = ("sharpe", "mean_session", "total")
CI_QUANTILES = (CI_LOW_QUANTILE, 1.0 - CI_LOW_QUANTILE)
# The row that pools the five series; the per-series rows are named by their `SERIES` key.
POOLED = "median_across_series"


@dataclass(frozen=True)
class IntervalRow:
    """One metric of one series in one period, with its percentile interval."""

    series: str
    exit_mode: str
    period: str
    metric: str
    point: float
    ci_low: float
    ci_high: float
    se: float
    sessions: int
    trades: int
    draws: int
    seed: int


def session_dollars(frame, trades, period: str) -> np.ndarray:
    """Dollars per trading session that carried at least one baseline trade in `period`."""
    selected = subset(trades, period_mask(frame, trades, period))
    if not len(selected):
        return np.empty(0, dtype=np.float64)
    dollars = trade_dollars(selected, frame.config)
    _, inverse = np.unique(selected.session, return_inverse=True)
    return np.bincount(inverse, weights=dollars)


def point_stats(daily: np.ndarray) -> dict[str, float]:
    """The same reductions `macro.rule.metrics` applies, on the array it reduces."""
    mean = float(daily.mean())
    deviation = float(daily.std(ddof=1)) if len(daily) > 1 else 0.0
    return {
        "sharpe": mean / deviation * ANNUALISATION if deviation > 0 else float("nan"),
        "mean_session": mean,
        "total": float(daily.sum()),
    }


def draw_stats(daily: np.ndarray, draws: np.ndarray) -> dict[str, np.ndarray]:
    """Each metric under each row of `draws`, an index matrix of resampled sessions.

    The Sharpe uses `macro.ablation.bootstrap_sharpe`, the same function the retention rule's
    bound comes from, so a baseline interval and a component delta interval cannot drift apart
    through two implementations of one statistic.
    """
    sample = daily[draws]
    return {
        "sharpe": bootstrap_sharpe(daily, draws),
        "mean_session": sample.mean(axis=1),
        "total": sample.sum(axis=1),
    }


def interval(point: float, statistic: np.ndarray) -> tuple[float, float, float]:
    """Percentile bounds and the bootstrap standard error of one metric."""
    low, high = np.nanquantile(statistic, CI_QUANTILES)
    return float(low), float(high), float(np.nanstd(statistic, ddof=1))


def rows_for(
    frames: FrameCache,
    series: tuple[str, ...],
    exit_modes: tuple[str, ...],
    period: str,
) -> list[IntervalRow]:
    """Intervals for every (exit mode, series, metric), plus the pooled median across series."""
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    rows: list[IntervalRow] = []
    for exit_mode in exit_modes:
        points: dict[str, dict[str, float]] = {}
        statistics: dict[str, dict[str, np.ndarray]] = {}
        counts: dict[str, tuple[int, int]] = {}
        for key in series:
            frame = frames.get(key, "spec")
            trades = evaluate(frame, BASELINE, exit_mode)
            daily = session_dollars(frame, trades, period)
            assert len(daily) > 1, f"{key}/{period}: fewer than two sessions carry a baseline trade"
            point = point_stats(daily)
            reference = period_metrics(frame, trades, period)
            # The interval is only useful if it is centred on the number the shared context
            # already publishes, so the two are tied here rather than assumed equal.
            assert math.isclose(
                point["sharpe"], float(reference["sharpe"]), rel_tol=1e-12, abs_tol=1e-12
            ), f"{key}/{period}: Sharpe {point['sharpe']} disagrees with macro.ablation {reference['sharpe']}"
            assert math.isclose(
                point["total"], float(reference["total"]), rel_tol=1e-9, abs_tol=1e-9
            ), f"{key}/{period}: total {point['total']} disagrees with macro.ablation {reference['total']}"

            draws = rng.integers(0, len(daily), size=(BOOTSTRAP_DRAWS, len(daily)))
            points[key] = point
            statistics[key] = draw_stats(daily, draws)
            counts[key] = (len(daily), int(reference["trades"]))
            for metric in METRICS:
                low, high, se = interval(point[metric], statistics[key][metric])
                rows.append(
                    IntervalRow(
                        series=key,
                        exit_mode=exit_mode,
                        period=period,
                        metric=metric,
                        point=point[metric],
                        ci_low=low,
                        ci_high=high,
                        se=se,
                        sessions=len(daily),
                        trades=int(reference["trades"]),
                        draws=BOOTSTRAP_DRAWS,
                        seed=BOOTSTRAP_SEED,
                    )
                )
        if len(series) > 1:
            for metric in METRICS:
                # One joint resample: the median is taken across series inside each draw, the
                # same shape `macro.ablation.retention` gives its median delta.
                stacked = np.vstack([statistics[key][metric] for key in series])
                low, high, se = interval(
                    float(np.median([points[key][metric] for key in series])), np.median(stacked, axis=0)
                )
                rows.append(
                    IntervalRow(
                        series=POOLED,
                        exit_mode=exit_mode,
                        period=period,
                        metric=metric,
                        point=float(np.median([points[key][metric] for key in series])),
                        ci_low=low,
                        ci_high=high,
                        se=se,
                        sessions=int(sum(counts[key][0] for key in series)),
                        trades=int(sum(counts[key][1] for key in series)),
                        draws=BOOTSTRAP_DRAWS,
                        seed=BOOTSTRAP_SEED,
                    )
                )
    return rows


def print_rows(rows: list[IntervalRow]) -> None:
    print(
        f"\nbaseline rule, {rows[0].period}; split date {SPLIT_DATE} (UTC); "
        f"{BOOTSTRAP_DRAWS} bootstrap draws, seed {BOOTSTRAP_SEED}, "
        f"percentiles {CI_QUANTILES[0]:.2f}/{CI_QUANTILES[1]:.2f}"
    )
    print(f"{'exit_mode':<17}{'series':<22}{'metric':<14}{'point':>12}{'ci_low':>12}{'ci_high':>12}{'se':>10}")
    for row in rows:
        print(
            f"{row.exit_mode:<17}{row.series:<22}{row.metric:<14}{fmt(row.point):>12}"
            f"{fmt(row.ci_low):>12}{fmt(row.ci_high):>12}{fmt(row.se):>10}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--out", default="results/ablation")
    parser.add_argument("--period", default="out_of_sample", choices=list(PERIODS))
    parser.add_argument("--exit-modes", nargs="+", default=list(EXIT_MODES), choices=list(EXIT_MODES))
    args = parser.parse_args()
    series = tuple(args.series)
    exit_modes = tuple(args.exit_modes)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    frames = FrameCache(reuse=True)
    rows = rows_for(frames, series, exit_modes, args.period)
    print_rows(rows)

    pd.DataFrame([row.__dict__ for row in rows]).to_csv(out / "baseline_ci.csv", index=False)
    (out / "baseline_ci.json").write_text(
        json.dumps(
            {
                "split_date": SPLIT_DATE,
                "period": args.period,
                "series": list(series),
                "exit_modes": list(exit_modes),
                "baseline": BASELINE.name,
                "resampling_unit": "trading session carrying at least one baseline trade",
                "bootstrap_draws": BOOTSTRAP_DRAWS,
                "bootstrap_seed": BOOTSTRAP_SEED,
                "ci_quantiles": list(CI_QUANTILES),
                "note": "measurement only: no threshold is applied and no verdict is written",
                "rows": [row.__dict__ for row in rows],
            },
            indent=2,
            default=str,
        )
    )
    print(f"\nwrote {out / 'baseline_ci.csv'} and {out / 'baseline_ci.json'}")


if __name__ == "__main__":
    main()
