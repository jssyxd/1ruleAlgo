"""Pre-registered holding-period variants: hold 1 (the spec), 2 and 3 bars, judged out of sample.

Run:  python3 -m macro.hold_variants --preregister --out results/hold_variants
      python3 -m macro.hold_variants --out results/hold_variants

The question is narrow: does holding 2 or 3 bars instead of 1 raise **gross** profit. This
module answers it on the zero-friction macro layer, so gross dollars are net dollars and no
microstructure layer can reach them. Nothing here is tuned after a result: every constant
below is fixed before the first run, `--preregister` writes them out without reading a single
bar, and the verdict is computed from out-of-sample rows only.

Two pre-registered variants, both always reported:

* `hold_2` — exit at `open[entry_bar + 2]`
* `hold_3` — exit at `open[entry_bar + 3]`

against the baseline `hold_1`, which is the spec's own `open[t + 1]` exit. Picking the better
of the two on the full sample would be selection bias, so the decision rule below reads
out-of-sample rows only, and both variants are reported whatever the outcome.

The three rules a hold longer than one bar needs, as constants:

* `EXIT_RULE` — a position entered on bar `t` exits at `open[t + HOLD]`.
* `MAX_CONCURRENT_POSITIONS = 1` — a signal bar that falls inside a position already open is
  skipped. A position is open from its entry bar up to its exit bar, and the exit fills at
  that bar's *open*, so an entry on the exit bar itself does not overlap: the new entry fills
  later, inside the bar. That is why `hold_1` reproduces the spec exactly, back-to-back
  entries included, and the overlap rule is not a second strategy hiding inside the variants.
* `DAILY_CAP` — `nautilus.rule.MAX_ENTRIES_PER_DAY` still applies and counts entries actually
  taken; a bar skipped for overlap does not consume one of the day's entries.

The stop is off (`macro.rule` stop mode `none`, the same baseline `macro.ablation` uses). A
fixed-dollar stop over a multi-bar hold is not defined by the spec and would need its own
intrabar decision, which would be a second question on top of this one.

The sample split, the bootstrap draws and the seed come from `macro.ablation`, so the variants
run on exactly the split the component ablation runs on.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from macro.ablation import (
    BOOTSTRAP_DRAWS,
    BOOTSTRAP_SEED,
    CI_LOW_QUANTILE,
    MIN_AGREEING_SHARE,
    PERIODS,
    SPLIT_DATE,
    FrameCache,
    daily_on_calendar,
    period_calendar,
    period_metrics,
)
from macro.rule import RuleConfig, Trades, simulate
from nautilus.rule import MAX_ENTRIES_PER_DAY
from nautilus.series import SERIES

# --------------------------------------------------------------------------------------------
# The variants. `hold_1` is the spec's own rule and is the baseline, not a candidate.
# --------------------------------------------------------------------------------------------
BASELINE_HOLD = 1
HOLD_PERIODS = (1, 2, 3)
VARIANTS = tuple(hold for hold in HOLD_PERIODS if hold != BASELINE_HOLD)
EXIT_RULE = "a position entered on bar t exits at open[t + hold]"
MAX_CONCURRENT_POSITIONS = 1
# Overlap: a signal bar is skipped while a position is open. The open span is
# [entry_bar, exit_bar] and the exit fills at exit_bar's open, so an entry whose bar is
# exit_bar is not blocked; an entry whose bar is below exit_bar is.
OVERLAP_RULE = "skip an entry bar that is strictly before the previous position's exit bar"
DAILY_CAP = MAX_ENTRIES_PER_DAY
# The cap is lifted only to read every signal bar out of `macro.rule.simulate`; the real cap is
# applied by `select`, which is the only place a hold variant may drop a signal.
UNLIMITED_ENTRIES = 10**9

# --------------------------------------------------------------------------------------------
# Decision rule, fixed before the first run. Out-of-sample rows only, gross dollars as the
# metric. It mirrors R1-R3 of `macro.ablation.RETENTION_RULE` with total gross dollars in place
# of Sharpe, because the question asked here is gross profit, not risk-adjusted return.
# --------------------------------------------------------------------------------------------
DECISION_METRIC = "total"  # gross dollars over the period; zero friction, so gross == net
DECISION_PERIOD = "out_of_sample"
DECISION_RULE = (
    "D1 the median out-of-sample gross-dollar delta across the series is above zero",
    "D2 the 5th percentile of the bootstrapped median delta is above zero",
    f"D3 at least {MIN_AGREEING_SHARE:.0%} of the series have a positive out-of-sample delta",
)
# Reported next to the verdict, never part of it: a longer hold necessarily trades less, and
# the operator's question is gross profit, not turnover.
INFORMATION_COLUMNS = ("trades", "sharpe", "calmar", "profit_factor", "max_dd", "win_rate")


def preregistration() -> dict:
    """Every constant this experiment is fixed on, as JSON, readable without loading a bar."""
    return {
        "question": "does holding 2 or 3 bars instead of 1 raise gross profit",
        "layer": "zero-friction macro layer; gross dollars are net dollars",
        "baseline_hold_bars": BASELINE_HOLD,
        "variants_hold_bars": list(VARIANTS),
        "exit_rule": EXIT_RULE,
        "max_concurrent_positions": MAX_CONCURRENT_POSITIONS,
        "overlap_rule": OVERLAP_RULE,
        "daily_cap": DAILY_CAP,
        "stop": "none (macro.rule stop mode none, the macro.ablation baseline)",
        "split_date_utc": SPLIT_DATE,
        "split_owner": "macro.ablation.SPLIT_DATE",
        "decision_period": DECISION_PERIOD,
        "decision_metric": DECISION_METRIC,
        "decision_rule": list(DECISION_RULE),
        "bootstrap_draws": BOOTSTRAP_DRAWS,
        "bootstrap_seed": BOOTSTRAP_SEED,
        "ci_low_quantile": CI_LOW_QUANTILE,
        "min_agreeing_share": MIN_AGREEING_SHARE,
        "reported_always": list(VARIANTS),
    }


def signal_bars(frame) -> Trades:
    """Every signal bar with its entry price and side, before any cap or overlap rule.

    `macro.rule.simulate` applies the daily cap itself, so the cap is lifted here and applied
    again by `select`. Nothing else about the signal changes, which is what keeps the variants
    on the spec's own entries.
    """
    config: RuleConfig = replace(frame.config, max_entries_per_day=UNLIMITED_ENTRIES)
    bars = frame.bars
    return simulate(bars.ts_ns, bars.open, bars.high, bars.low, bars.close, config)


def select(signals: Trades, frame, hold_bars: int) -> Trades:
    """Apply the overlap rule and the daily cap to the signal bars, then set the exit.

    Sequential by construction: a position blocks later signal bars, so the accepted set cannot
    be computed bar-independently the way `macro.rule.simulate` does it.
    """
    rows = frame.rows
    last_bar = rows - 1
    bars = frame.bars
    kept: list[int] = []
    taken: dict[int, int] = {}
    last_exit = -1
    for index in range(len(signals)):
        entry_bar = int(signals.entry_bar[index])
        exit_bar = entry_bar + hold_bars
        if exit_bar > last_bar:
            # No open to exit at, so the bar cannot enter.
            continue
        if entry_bar < last_exit:
            continue
        session = int(signals.session[index])
        if taken.get(session, 0) >= DAILY_CAP:
            continue
        taken[session] = taken.get(session, 0) + 1
        last_exit = exit_bar
        kept.append(index)
    kept_index = np.array(kept, dtype=np.int64)
    entry_bar = signals.entry_bar[kept_index]
    exit_bar = entry_bar + hold_bars
    return Trades(
        entry_bar=entry_bar,
        exit_bar=exit_bar,
        side=signals.side[kept_index],
        entry_px=signals.entry_px[kept_index],
        exit_px=bars.open[exit_bar],
        stop_hit=np.zeros(len(kept_index), dtype=bool),
        session=signals.session[kept_index],
    )


def hold_trades(frame, hold_bars: int) -> Trades:
    return select(signal_bars(frame), frame, hold_bars)


def fmt(value: object, digits: int = 3) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    return f"{float(value):.{digits}f}"


def self_checks(frames: FrameCache, series: tuple[str, ...]) -> dict[str, object]:
    """Prove the plumbing before any number is read."""
    report: dict[str, object] = {}
    for key in series:
        frame = frames.get(key, "spec")
        signals = signal_bars(frame)
        reference = simulate(
            frame.bars.ts_ns,
            frame.bars.open,
            frame.bars.high,
            frame.bars.low,
            frame.bars.close,
            frame.config,
        )
        base = hold_trades(frame, BASELINE_HOLD)
        same_as_spec = (
            len(base) == len(reference)
            and np.array_equal(base.entry_bar, reference.entry_bar)
            and np.array_equal(base.exit_bar, reference.exit_bar)
            and np.array_equal(base.side, reference.side)
            and np.array_equal(base.entry_px, reference.entry_px)
            and np.array_equal(base.exit_px, reference.exit_px)
        )
        assert same_as_spec, f"{key}: hold_1 does not reproduce macro.rule.simulate"

        per_hold: dict[str, dict] = {}
        for hold in HOLD_PERIODS:
            trades = hold_trades(frame, hold)
            assert np.array_equal(trades.exit_bar, trades.entry_bar + hold), f"{key}/hold_{hold}: wrong exit bar"
            assert np.array_equal(trades.exit_px, frame.bars.open[trades.exit_bar]), f"{key}/hold_{hold}: wrong exit px"
            assert np.all(trades.exit_bar <= frame.rows - 1), f"{key}/hold_{hold}: exit beyond the frame"
            if len(trades) > 1:
                assert np.all(trades.entry_bar[1:] >= trades.exit_bar[:-1]), f"{key}/hold_{hold}: overlapping positions"
            _, counts = np.unique(trades.session, return_counts=True)
            if len(counts):
                assert counts.max() <= DAILY_CAP, f"{key}/hold_{hold}: daily cap exceeded"
            per_hold[f"hold_{hold}"] = {
                "trades": len(trades),
                "entries_from_signal_bars": len(signals),
                "max_entries_per_session": int(counts.max()) if len(counts) else 0,
            }
        # The signal set does not depend on the hold, so every variant starts from the same bars.
        for hold in HOLD_PERIODS:
            trades = hold_trades(frame, hold)
            assert np.all(np.isin(trades.entry_bar, signals.entry_bar)), f"{key}/hold_{hold}: entry outside the signals"
        report[key] = {"hold_1_matches_spec": bool(same_as_spec), "bars": frame.rows, **per_hold}
    return report


def scan(frames: FrameCache, series: tuple[str, ...]) -> list[dict]:
    rows: list[dict] = []
    for hold in HOLD_PERIODS:
        for key in series:
            frame = frames.get(key, "spec")
            trades = hold_trades(frame, hold)
            for period in PERIODS:
                metrics = period_metrics(frame, trades, period)
                rows.append(
                    {
                        "hold_bars": hold,
                        "config": f"hold_{hold}",
                        "series": key,
                        "period": period,
                        **{name: metrics.get(name) for name in INFORMATION_COLUMNS},
                        "total": metrics.get("total"),
                        "avg_trade": metrics.get("avg_trade"),
                        "years": metrics.get("years"),
                    }
                )
    return rows


def pick(rows: list[dict], hold: int, series: str, period: str) -> dict:
    matches = [row for row in rows if row["hold_bars"] == hold and row["series"] == series and row["period"] == period]
    assert len(matches) == 1, f"expected one row for hold_{hold}/{series}/{period}, got {len(matches)}"
    return matches[0]


def bootstrap_total(daily: np.ndarray, draws: np.ndarray) -> np.ndarray:
    """Total gross dollars of `daily` under each row of `draws`, an index matrix of sessions."""
    return daily[draws].sum(axis=1)


def verdict(frames: FrameCache, rows: list[dict], series: tuple[str, ...], hold: int) -> dict:
    """`DECISION_RULE` applied to one variant, out-of-sample rows only."""
    oos = np.array(
        [
            pick(rows, hold, key, DECISION_PERIOD)[DECISION_METRIC]
            - pick(rows, BASELINE_HOLD, key, DECISION_PERIOD)[DECISION_METRIC]
            for key in series
        ],
        dtype=np.float64,
    )
    ins = np.array(
        [
            pick(rows, hold, key, "in_sample")[DECISION_METRIC]
            - pick(rows, BASELINE_HOLD, key, "in_sample")[DECISION_METRIC]
            for key in series
        ],
        dtype=np.float64,
    )
    median_oos = float(np.median(oos))
    median_ins = float(np.median(ins))

    rng = np.random.default_rng(BOOTSTRAP_SEED)
    boot = np.empty((BOOTSTRAP_DRAWS, len(series)), dtype=np.float64)
    for index, key in enumerate(series):
        frame = frames.get(key, "spec")
        calendar = period_calendar(frame, DECISION_PERIOD)
        base_daily = daily_on_calendar(calendar, frame, hold_trades(frame, BASELINE_HOLD), DECISION_PERIOD)
        variant_daily = daily_on_calendar(calendar, frame, hold_trades(frame, hold), DECISION_PERIOD)
        draws = rng.integers(0, len(calendar), size=(BOOTSTRAP_DRAWS, len(calendar)))
        boot[:, index] = bootstrap_total(variant_daily, draws) - bootstrap_total(base_daily, draws)
    ci_low = float(np.nanquantile(np.median(boot, axis=1), CI_LOW_QUANTILE))

    agreeing = int((oos > 0).sum())
    needed = math.ceil(MIN_AGREEING_SHARE * len(series))
    trades_ratio = float(
        np.median(
            [
                pick(rows, hold, key, DECISION_PERIOD)["trades"]
                / max(pick(rows, BASELINE_HOLD, key, DECISION_PERIOD)["trades"], 1)
                for key in series
            ]
        )
    )
    failed: list[str] = []
    if not median_oos > 0:
        failed.append(f"D1 median out-of-sample gross-dollar delta {fmt(median_oos, 0)} is not above zero")
    if not ci_low > 0:
        failed.append(f"D2 bootstrapped 5th percentile {fmt(ci_low, 0)} is not above zero")
    if agreeing < needed:
        failed.append(f"D3 only {agreeing} of {len(series)} series improve, {needed} needed")
    return {
        "variant": f"hold_{hold}",
        "hold_bars": hold,
        "decision_period": DECISION_PERIOD,
        "decision_metric": DECISION_METRIC,
        "median_out_of_sample_delta": median_oos,
        "median_in_sample_delta": median_ins,
        "ci_low": ci_low,
        "agreeing": agreeing,
        "agreeing_needed": needed,
        "median_trades_ratio": trades_ratio,
        "per_series_out_of_sample_delta": {key: float(value) for key, value in zip(series, oos)},
        "verdict": "RAISES_GROSS_PROFIT" if not failed else "DOES_NOT_RAISE_GROSS_PROFIT",
        "failed": failed,
        "reason": "every clause holds" if not failed else "; ".join(failed),
    }


def print_table(rows: list[dict], series: tuple[str, ...]) -> None:
    print("\n=== holding period, zero friction, spec entries (baseline = hold_1) ===")
    print(f"{'series':<7}{'period':<14}{'hold':>5}{'trades':>8}{'total$':>13}{'sharpe':>9}{'pf':>8}{'max_dd$':>13}")
    for key in series:
        for period in PERIODS:
            for hold in HOLD_PERIODS:
                row = pick(rows, hold, key, period)
                print(
                    f"{key:<7}{period:<14}{hold:>5}{row['trades']:>8}{fmt(row['total'], 0):>13}"
                    f"{fmt(row['sharpe']):>9}{fmt(row['profit_factor']):>8}{fmt(row['max_dd'], 0):>13}"
                )


def print_verdicts(verdicts: list[dict]) -> None:
    print("\n=== decision rule (out of sample only) ===")
    for rule in DECISION_RULE:
        print(f"  {rule}")
    print(
        f"\n{'variant':<10}{'d_oos$':>13}{'ci_low$':>13}{'d_is$':>13}{'agree':>7}{'tr_ratio':>10}  verdict"
    )
    for item in verdicts:
        agree = f"{item['agreeing']}/{item['agreeing_needed']}"
        print(
            f"{item['variant']:<10}{fmt(item['median_out_of_sample_delta'], 0):>13}{fmt(item['ci_low'], 0):>13}"
            f"{fmt(item['median_in_sample_delta'], 0):>13}{agree:>7}{fmt(item['median_trades_ratio']):>10}"
            f"  {item['verdict']}"
        )
        for line in item["failed"]:
            print(f"{'':<10}  - {line}")
        print(f"{'':<10}  per series out-of-sample delta: " + ", ".join(
            f"{key} {fmt(value, 0)}" for key, value in item["per_series_out_of_sample_delta"].items()
        ))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--out", default="results/hold_variants")
    parser.add_argument(
        "--preregister",
        action="store_true",
        help="write the fixed constants to <out>/preregistration.json and exit without loading a bar",
    )
    args = parser.parse_args()
    series = tuple(args.series)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    (out / "preregistration.json").write_text(json.dumps(preregistration(), indent=2, default=str))
    if args.preregister:
        print(f"pre-registered {len(VARIANTS)} variants on split {SPLIT_DATE} (UTC); no bar was read")
        return

    frames = FrameCache(reuse=True)
    print(f"split date {SPLIT_DATE} (UTC); an entry bar on or after it is out of sample")
    started = time.perf_counter()
    checks = self_checks(frames, series)
    print("self-checks:")
    for key, values in checks.items():
        print(f"  {key}: {values}")

    rows = scan(frames, series)
    elapsed = time.perf_counter() - started
    pd.DataFrame(rows).to_csv(out / "metrics.csv", index=False)
    print_table(rows, series)

    verdicts = [verdict(frames, rows, series, hold) for hold in VARIANTS]
    print_verdicts(verdicts)
    (out / "verdicts.json").write_text(json.dumps(verdicts, indent=2, default=str))
    pd.DataFrame(
        [{key: value for key, value in item.items() if key not in ("failed", "per_series_out_of_sample_delta")} for item in verdicts]
    ).to_csv(out / "verdicts.csv", index=False)
    (out / "self_checks.json").write_text(json.dumps(checks, indent=2, default=str))
    print(
        f"\n{len(HOLD_PERIODS)} holds x {len(series)} series x {len(PERIODS)} periods in {elapsed:.2f}s "
        f"with {frames.prepares} prepares"
    )


if __name__ == "__main__":
    main()
