"""Component ablation on the five datalake series, with a fixed in-sample / out-of-sample split.

Run:  python3 -m macro.ablation --out results/ablation
      python3 -m macro.ablation --out results/ablation --measure-naive

Every component is toggled alone against one baseline, on one prepared frame per
(series, session filter) that is built once and reused by every configuration. The baseline is
the spec's own rule: `strategy/one_rule_one_bar.md` exit (`open[t + 1]`), no stop, no timing,
no filter, no factor, and the session filter the series declares in `nautilus.series`.

Three decisions this module makes, each fixed here before any result was read:

* **Sample split.** `SPLIT_DATE` is one calendar date for all five series. It is not per-series
  and it is not a fraction, so no series can be given a friendlier cut.
* **Intrabar stop assumption.** `STOP_MODE` is `adverse_extreme`. Spec section 2.3 says the two
  intrabar assumptions give opposite signs on NQ, so a stop cannot be measured without choosing
  one. `adverse_extreme` is the assumption under which a stop is hit most often, so it is the
  one that cannot flatter the stop component; `close_confirmed` is reported as a sensitivity row
  and never feeds the retention rule.
* **What "timing" means.** `TIMING_WINDOW_BARS` restricts entries to the first bars of the
  trading day, so timing here is a clock window (时段), not a volatility or a trend regime.
  The filter list already contains a volatility quantile and a trend filter; a timing module
  conditioned on either would be a second copy of a filter and its marginal contribution could
  not be identified separately.

The retention rule in `RETENTION_RULE` is mechanical and its thresholds are constants. Nothing
in this module may be tuned after seeing a result.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from macro.factor_bridge import factor_values
from macro.frame import SeriesBars, load
from macro.rule import (
    ANNUALISATION,
    CONTRACTS,
    STOP_MODES,
    RuleConfig,
    Trades,
    completed_extremes,
    config_for,
    metrics,
    session_ids,
    simulate,
)
from nautilus.series import SERIES

# --------------------------------------------------------------------------------------------
# Sample split. One date for every series; an entry bar on or after it is out of sample.
# Chosen from the calendar, not from any result.
# --------------------------------------------------------------------------------------------
SPLIT_DATE = "2024-01-01"
SPLIT_NS = int(datetime.fromisoformat(SPLIT_DATE).replace(tzinfo=timezone.utc).timestamp() * 1_000_000_000)
PERIODS = ("in_sample", "out_of_sample")

# --------------------------------------------------------------------------------------------
# Components.
# --------------------------------------------------------------------------------------------
EXIT_MODES = ("next_bar_open", "entry_bar_close")
# The retention rule is decided under the spec's own exit semantics; the engine's semantics are
# reported next to it so a reader can see whether a component's value depends on that choice.
DECISION_EXIT_MODE = "next_bar_open"
STOP_VARIANTS = ("none", "fixed_dollars", "atr")
# Spec 2.3: the intrabar assumption under which a stop is measured. See the module docstring.
STOP_MODE = "adverse_extreme"
STOP_MODE_SENSITIVITY = "close_confirmed"
# ATR stop: the textbook 14-bar average true range at twice the range. Fixed, not fitted.
ATR_PERIOD = 14
ATR_MULTIPLE = 2.0
# Timing: the entry bar must be one of the first TIMING_WINDOW_BARS bars of its trading day.
TIMING_WINDOW_BARS = 2
# Filters: a signal bar qualifies when the completed bar before it is at or above the trailing
# median of the same quantity, or agrees with the trailing trend.
FILTER_QUANTILE_WINDOW = 252
TREND_WINDOW = 200
CHANNEL_FILTER_THRESHOLD = 0.5

# --------------------------------------------------------------------------------------------
# Retention rule. A component survives only when every clause holds.
# --------------------------------------------------------------------------------------------
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261208
# One-sided 90% bound: the 5th percentile of the bootstrapped median delta must be above zero.
CI_LOW_QUANTILE = 0.05
MIN_AGREEING_SHARE = 0.6
MIN_OOS_TO_IS_RATIO = 0.5
MIN_TRADES_RATIO = 0.5
RETENTION_RULE = (
    "R1 median out-of-sample Sharpe delta > 0",
    "R2 5th percentile of the bootstrapped median delta > 0",
    "R3 at least 60% of the evaluable series have a positive out-of-sample delta",
    "R4 the in-sample and out-of-sample deltas share a sign and the out-of-sample delta is at "
    "least half the in-sample one",
    "R5 the median out-of-sample trade count is at least half the baseline's",
)


@dataclass(frozen=True)
class AblationConfig:
    """One point in the scan: the baseline with exactly one component switched on."""

    name: str
    component: str = "baseline"
    stop_variant: str = "none"
    stop_mode: str = STOP_MODE
    session_filter: str = "spec"  # spec | all
    timing: bool = False
    vol_filter: bool = False
    volume_filter: bool = False
    trend_filter: bool = False
    factor_levels: bool = False
    factor_channel: bool = False


BASELINE = AblationConfig(name="baseline")
COMPONENTS: tuple[AblationConfig, ...] = (
    AblationConfig(name="session_all", component="session_filter", session_filter="all"),
    AblationConfig(name="stop_fixed", component="stop_fixed_dollars", stop_variant="fixed_dollars"),
    AblationConfig(name="stop_atr", component="stop_atr", stop_variant="atr"),
    AblationConfig(name="timing", component="timing", timing=True),
    AblationConfig(name="vol_filter", component="vol_quantile_filter", vol_filter=True),
    AblationConfig(name="volume_filter", component="volume_quantile_filter", volume_filter=True),
    AblationConfig(name="trend_filter", component="trend_filter", trend_filter=True),
    AblationConfig(name="factor_levels", component="factor_levels", factor_levels=True),
    AblationConfig(name="factor_channel", component="factor_channel", factor_channel=True),
)
# The intrabar sensitivity is reported but is not a component and never reaches the retention
# rule; it exists to show how much the intrabar choice alone moves the stop variants.
SENSITIVITY: tuple[AblationConfig, ...] = tuple(
    replace(config, name=f"{config.name}_close_confirmed", component="sensitivity", stop_mode=STOP_MODE_SENSITIVITY)
    for config in COMPONENTS
    if config.stop_variant != "none"
)


def shift(values: np.ndarray, fill: float | bool) -> np.ndarray:
    """`values` delayed by one bar, so a signal at bar `t` reads only bars up to `t - 1`."""
    dtype = bool if values.dtype == bool else np.float64
    out = np.empty(len(values), dtype=dtype)
    out[0] = fill
    out[1:] = values[:-1]
    return out


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    previous = shift(close, np.nan)
    spread = high - low
    reach = np.maximum(np.abs(high - previous), np.abs(low - previous))
    return np.where(np.isnan(reach), spread, np.maximum(spread, reach))


def rolling_median(values: np.ndarray, window: int) -> np.ndarray:
    return pd.Series(values).rolling(window, min_periods=window).median().to_numpy(dtype=np.float64)


def rolling_mean(values: np.ndarray, window: int) -> np.ndarray:
    return pd.Series(values).rolling(window, min_periods=window).mean().to_numpy(dtype=np.float64)


@dataclass
class PreparedFrame:
    """One prepared series plus every per-bar quantity the configurations read.

    Built once per (series, session filter). The scan holds at most ten of these, which is the
    whole point: the parquet read, the rounding, the session filter and the factor bridge all
    happen here and nowhere else.
    """

    key: str
    session_filter: str  # "spec" or "all"
    bars: SeriesBars
    config: RuleConfig
    session: np.ndarray
    position_in_session: np.ndarray
    atr: np.ndarray
    atr_prev: np.ndarray
    atr_median_prev: np.ndarray
    volume_prev: np.ndarray
    volume_median_prev: np.ndarray
    trend_up_prev: np.ndarray
    level_high: np.ndarray
    level_low: np.ndarray
    has_volume: bool
    factors: dict[str, np.ndarray] = field(default_factory=dict)
    factor_levels_agree: bool | None = None

    @property
    def rows(self) -> int:
        return self.bars.rows

    def factor(self, name: str) -> np.ndarray:
        if not self.factors:
            self.factors = factor_values(
                self.bars.ts_ns,
                self.bars.high,
                self.bars.low,
                self.bars.close,
                self.session,
                self.key,
            )
        return self.factors[name]


def build_prepared(bars: SeriesBars, session_filter: str) -> PreparedFrame:
    """Derive every per-bar quantity the scan reads from one prepared frame."""
    config = config_for(bars.spec, "none")
    n = bars.rows
    session = session_ids(bars.ts_ns, config.day_boundary)
    assert np.all(np.diff(session) >= 0), f"{bars.key}: session ids are not monotonic"
    position = np.arange(n) - np.searchsorted(session, session, side="left")

    atr = rolling_mean(true_range(bars.high, bars.low, bars.close), ATR_PERIOD)
    volume = bars.volume
    trend = bars.close > rolling_mean(bars.close, TREND_WINDOW)

    highest, lowest = completed_extremes(bars.high, bars.low, config.lookback)
    level_high = np.full(n, np.nan)
    level_low = np.full(n, np.nan)
    # `completed_extremes` returns one window per bar that has a full lookback, which is one more
    # than the bars that can carry a level; the last window belongs to no bar.
    usable = n - config.lookback
    level_high[config.lookback :] = highest[:usable]
    level_low[config.lookback :] = lowest[:usable]

    return PreparedFrame(
        key=bars.key,
        session_filter=session_filter,
        bars=bars,
        config=config,
        session=session,
        position_in_session=position,
        atr=atr,
        atr_prev=shift(atr, np.nan),
        atr_median_prev=shift(rolling_median(atr, FILTER_QUANTILE_WINDOW), np.nan),
        volume_prev=shift(volume, np.nan),
        volume_median_prev=shift(rolling_median(volume, FILTER_QUANTILE_WINDOW), np.nan),
        trend_up_prev=shift(trend, False),
        level_high=level_high,
        level_low=level_low,
        has_volume=bool(np.isfinite(volume).any()),
    )


class FrameCache:
    """Prepared frames, built on first use and reused by every later configuration."""

    def __init__(self, reuse: bool = True) -> None:
        self._reuse = reuse
        self._frames: dict[tuple[str, str], PreparedFrame] = {}
        self.prepares = 0

    def get(self, key: str, session_filter: str) -> PreparedFrame:
        cache_key = (key, session_filter)
        if self._reuse and cache_key in self._frames:
            return self._frames[cache_key]
        bars = load(key, None if session_filter == "spec" else session_filter)
        frame = build_prepared(bars, session_filter)
        self.prepares += 1
        if self._reuse:
            self._frames[cache_key] = frame
        return frame


def factor_levels(frame: PreparedFrame) -> tuple[np.ndarray, np.ndarray]:
    """The factor library's own breakout levels, read at the bar before the signal bar.

    `operator/factors/breakout_50_levels.py` rolls a window that includes the current bar, so
    its value at `t - 1` is the highest high and lowest low of bars `t - 50 .. t - 1`, which is
    exactly the level `strategy/one_rule_one_bar.md` section 2.1 asks for. Reading it at `t`
    instead would make every bar a trigger on both sides, which is why the shift is here and
    not optional.
    """
    high = shift(frame.factor("Breakout50High"), np.nan)
    low = shift(frame.factor("Breakout50Low"), np.nan)
    if frame.factor_levels_agree is None:
        start = frame.config.lookback
        frame.factor_levels_agree = bool(
            np.allclose(high[start:], frame.level_high[start:], rtol=0.0, atol=1e-9, equal_nan=True)
            and np.allclose(low[start:], frame.level_low[start:], rtol=0.0, atol=1e-9, equal_nan=True)
        )
    return high, low


def eligibility(frame: PreparedFrame, cfg: AblationConfig) -> np.ndarray | None:
    """Direction-agnostic conditions on a signal bar, applied before the daily entry cap."""
    if not (cfg.timing or cfg.vol_filter or cfg.volume_filter):
        return None
    keep = np.ones(frame.rows, dtype=bool)
    if cfg.timing:
        keep &= frame.position_in_session < TIMING_WINDOW_BARS
    if cfg.vol_filter:
        keep &= frame.atr_prev >= frame.atr_median_prev
    if cfg.volume_filter:
        keep &= frame.volume_prev >= frame.volume_median_prev
    return keep


def side_gates(frame: PreparedFrame, cfg: AblationConfig) -> tuple[np.ndarray, np.ndarray] | None:
    """Per-bar levels with the disallowed side pushed out of reach, or `None` for no gating."""
    if not (cfg.trend_filter or cfg.factor_channel):
        return None
    base_high, base_low = factor_levels(frame) if cfg.factor_levels else (frame.level_high, frame.level_low)
    allow_long = np.ones(frame.rows, dtype=bool)
    allow_short = np.ones(frame.rows, dtype=bool)
    if cfg.trend_filter:
        allow_long &= frame.trend_up_prev
        allow_short &= ~frame.trend_up_prev
    if cfg.factor_channel:
        channel = shift(frame.factor("Breakout50Channel"), np.nan)
        allow_long &= channel >= CHANNEL_FILTER_THRESHOLD
        allow_short &= channel <= CHANNEL_FILTER_THRESHOLD
    # A level the bar cannot reach is the same as no trigger on that side, and it leaves the
    # other side's entry price untouched.
    return np.where(allow_long, base_high, np.inf), np.where(allow_short, base_low, -np.inf)


def evaluate(frame: PreparedFrame, cfg: AblationConfig, exit_mode: str) -> Trades:
    """The trades one configuration produces on one prepared frame, under one exit semantics."""
    assert exit_mode in EXIT_MODES, f"unknown exit mode {exit_mode!r}"
    assert cfg.stop_variant in STOP_VARIANTS, f"unknown stop variant {cfg.stop_variant!r}"
    assert cfg.stop_mode in STOP_MODES, f"unknown stop mode {cfg.stop_mode!r}"
    levels = side_gates(frame, cfg)
    if levels is None and cfg.factor_levels:
        levels = factor_levels(frame)
    trades = simulate(
        frame.bars.ts_ns,
        frame.bars.open,
        frame.bars.high,
        frame.bars.low,
        frame.bars.close,
        frame.config,
        eligible=eligibility(frame, cfg),
        levels=levels,
    )
    if not len(trades):
        return trades

    entry_bar = trades.entry_bar
    long = trades.side > 0
    if exit_mode == "next_bar_open":
        exit_px = frame.bars.open[entry_bar + 1]
        exit_bar = entry_bar + 1
    else:
        exit_px = frame.bars.close[entry_bar]
        exit_bar = entry_bar

    stop_hit = np.zeros(len(trades), dtype=bool)
    if cfg.stop_variant == "fixed_dollars":
        stop_points = np.full(len(trades), frame.config.stop_dollars / frame.config.dollars_per_point)
    elif cfg.stop_variant == "atr":
        stop_points = ATR_MULTIPLE * frame.atr_prev[entry_bar]
    else:
        stop_points = None
    if stop_points is not None:
        bar_high = frame.bars.high[entry_bar]
        bar_low = frame.bars.low[entry_bar]
        bar_close = frame.bars.close[entry_bar]
        beyond = np.where(long, bar_low <= trades.entry_px - stop_points, bar_high >= trades.entry_px + stop_points)
        confirmed = np.where(
            long, bar_close <= trades.entry_px - stop_points, bar_close >= trades.entry_px + stop_points
        )
        stop_hit = beyond if cfg.stop_mode == "adverse_extreme" else beyond & confirmed
        exit_px = np.where(
            stop_hit, np.where(long, trades.entry_px - stop_points, trades.entry_px + stop_points), exit_px
        )
    return replace(trades, exit_bar=exit_bar, exit_px=exit_px, stop_hit=stop_hit)


def trade_dollars(trades: Trades, config: RuleConfig) -> np.ndarray:
    return trades.points * config.dollars_per_point * CONTRACTS


def subset(trades: Trades, mask: np.ndarray) -> Trades:
    return replace(
        trades,
        entry_bar=trades.entry_bar[mask],
        exit_bar=trades.exit_bar[mask],
        side=trades.side[mask],
        entry_px=trades.entry_px[mask],
        exit_px=trades.exit_px[mask],
        stop_hit=trades.stop_hit[mask],
        session=trades.session[mask],
    )


def period_mask(frame: PreparedFrame, trades: Trades, period: str) -> np.ndarray:
    """A trade belongs to the period of its entry bar."""
    entry_ts = frame.bars.ts_ns[trades.entry_bar]
    return entry_ts < SPLIT_NS if period == "in_sample" else entry_ts >= SPLIT_NS


def period_metrics(frame: PreparedFrame, trades: Trades, period: str) -> dict:
    """`macro.rule.metrics` restricted to one side of the split."""
    bars_ts = frame.bars.ts_ns
    span = bars_ts[bars_ts < SPLIT_NS] if period == "in_sample" else bars_ts[bars_ts >= SPLIT_NS]
    return metrics(subset(trades, period_mask(frame, trades, period)), span, frame.config)


def period_calendar(frame: PreparedFrame, period: str) -> np.ndarray:
    bars_mask = frame.bars.ts_ns < SPLIT_NS if period == "in_sample" else frame.bars.ts_ns >= SPLIT_NS
    return np.unique(frame.session[bars_mask])


def daily_on_calendar(calendar: np.ndarray, frame: PreparedFrame, trades: Trades, period: str) -> np.ndarray:
    """Dollars per session across `calendar`, zero on sessions with no trade."""
    selected = subset(trades, period_mask(frame, trades, period))
    if not len(selected):
        return np.zeros(len(calendar))
    position = np.searchsorted(calendar, selected.session)
    assert np.all(position < len(calendar)), f"{frame.key}/{period}: a trade falls outside the calendar"
    return np.bincount(position, weights=trade_dollars(selected, frame.config), minlength=len(calendar))


def bootstrap_sharpe(daily: np.ndarray, draws: np.ndarray) -> np.ndarray:
    """Sharpe of `daily` under each row of `draws`, an index matrix of resampled sessions."""
    sample = daily[draws]
    mean = sample.mean(axis=1)
    deviation = sample.std(axis=1, ddof=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return mean / deviation * ANNUALISATION


def evaluable(frame: PreparedFrame, cfg: AblationConfig) -> bool:
    """Whether a component can move this series at all."""
    if cfg.volume_filter and not frame.has_volume:
        return False
    # Compare against the filter the series declares, not against the frame's own override: a
    # series that already keeps every hour cannot show a session-filter effect.
    if cfg.session_filter == "all" and SERIES[frame.key].session_filter == "all":
        return False
    return True


@dataclass
class ScanRow:
    config: str
    component: str
    exit_mode: str
    series: str
    period: str
    evaluable: bool
    trades: int
    sharpe: float
    calmar: float
    profit_factor: float
    total: float
    max_dd: float
    stop_hit_rate: float


def scan(
    frames: FrameCache,
    series: tuple[str, ...],
    configs: tuple[AblationConfig, ...],
) -> list[ScanRow]:
    rows: list[ScanRow] = []
    for exit_mode in EXIT_MODES:
        for cfg in configs:
            for key in series:
                frame = frames.get(key, cfg.session_filter)
                trades = evaluate(frame, cfg, exit_mode)
                for period in PERIODS:
                    row = period_metrics(frame, trades, period)
                    rows.append(
                        ScanRow(
                            config=cfg.name,
                            component=cfg.component,
                            exit_mode=exit_mode,
                            series=key,
                            period=period,
                            evaluable=evaluable(frame, cfg),
                            trades=int(row["trades"]),
                            sharpe=float(row["sharpe"]),
                            calmar=float(row["calmar"]),
                            profit_factor=float(row["profit_factor"]),
                            total=float(row.get("total", float("nan"))),
                            max_dd=float(row.get("max_dd", float("nan"))),
                            stop_hit_rate=float(row.get("stop_hit_rate", float("nan"))),
                        )
                    )
    return rows


def fmt(value: object, digits: int = 3) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    return f"{float(value):.{digits}f}"


def pick(rows: list[ScanRow], config: str, series: str, period: str, exit_mode: str) -> ScanRow:
    matches = [
        row
        for row in rows
        if row.config == config and row.series == series and row.period == period and row.exit_mode == exit_mode
    ]
    assert len(matches) == 1, f"expected one row for {config}/{series}/{period}/{exit_mode}, got {len(matches)}"
    return matches[0]


def exit_table(rows: list[ScanRow], series: tuple[str, ...]) -> pd.DataFrame:
    """The baseline under both exit semantics, so the gap is a table and not a paragraph."""
    records = []
    for key in series:
        for period in PERIODS:
            spec = pick(rows, "baseline", key, period, "next_bar_open")
            engine = pick(rows, "baseline", key, period, "entry_bar_close")
            records.append(
                {
                    "series": key,
                    "period": period,
                    "trades": spec.trades,
                    "spec_sharpe": spec.sharpe,
                    "engine_sharpe": engine.sharpe,
                    "sharpe_delta": engine.sharpe - spec.sharpe,
                    "spec_calmar": spec.calmar,
                    "engine_calmar": engine.calmar,
                    "spec_profit_factor": spec.profit_factor,
                    "engine_profit_factor": engine.profit_factor,
                    "spec_total": spec.total,
                    "engine_total": engine.total,
                }
            )
    return pd.DataFrame(records)


def print_exit_table(rows: list[ScanRow], series: tuple[str, ...]) -> None:
    print("\n=== exit semantics: spec next-bar open vs engine entry-bar close (no stop, no filter) ===")
    print(f"{'series':<7}{'period':<14}{'exit_mode':<17}{'trades':>8}{'sharpe':>9}{'calmar':>9}{'pf':>8}{'total$':>12}")
    for key in series:
        for period in PERIODS:
            for mode in EXIT_MODES:
                row = pick(rows, "baseline", key, period, mode)
                print(
                    f"{row.series:<7}{row.period:<14}{row.exit_mode:<17}{row.trades:>8}"
                    f"{fmt(row.sharpe):>9}{fmt(row.calmar):>9}{fmt(row.profit_factor):>8}{fmt(row.total, 0):>12}"
                )
    print("\nheadline gap (engine entry-bar close minus spec next-bar open), out of sample:")
    for key in series:
        engine = pick(rows, "baseline", key, "out_of_sample", "entry_bar_close")
        spec = pick(rows, "baseline", key, "out_of_sample", "next_bar_open")
        print(
            f"  {key:<7} sharpe {fmt(spec.sharpe)} -> {fmt(engine.sharpe)} "
            f"(delta {fmt(engine.sharpe - spec.sharpe)}), "
            f"total ${fmt(spec.total, 0)} -> ${fmt(engine.total, 0)}"
        )


def print_component_table(rows: list[ScanRow], exit_mode: str) -> None:
    print(f"\n=== component ablation, exit mode {exit_mode} (baseline = spec, no stop, no filter) ===")
    print(f"{'config':<34}{'series':<7}{'period':<14}{'trades':>8}{'sharpe':>9}{'d_sharpe':>10}{'calmar':>9}{'pf':>8}")
    for row in rows:
        if row.exit_mode != exit_mode or row.config == "baseline":
            continue
        base = pick(rows, "baseline", row.series, row.period, exit_mode)
        flag = "" if row.evaluable else "  (not evaluable)"
        print(
            f"{row.config:<34}{row.series:<7}{row.period:<14}{row.trades:>8}"
            f"{fmt(row.sharpe):>9}{fmt(row.sharpe - base.sharpe):>10}"
            f"{fmt(row.calmar):>9}{fmt(row.profit_factor):>8}{flag}"
        )


def retention(
    frames: FrameCache,
    rows: list[ScanRow],
    series: tuple[str, ...],
    configs: tuple[AblationConfig, ...],
    exit_mode: str,
) -> list[dict]:
    """Apply `RETENTION_RULE` to every component, under one exit semantics."""
    verdicts: list[dict] = []
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    for cfg in configs:
        base_frame_of = {key: frames.get(key, "spec") for key in series}
        variant_frame_of = {key: frames.get(key, cfg.session_filter) for key in series}
        keys = [key for key in series if evaluable(variant_frame_of[key], cfg)]
        if not keys:
            verdicts.append(
                {
                    "component": cfg.component,
                    "config": cfg.name,
                    "exit_mode": exit_mode,
                    "evaluable_series": 0,
                    "verdict": "REJECT",
                    "failed": ["no series can evaluate this component"],
                    "reason": "not evaluable on any series",
                }
            )
            continue

        oos = np.array(
            [pick(rows, cfg.name, key, "out_of_sample", exit_mode).sharpe - pick(rows, "baseline", key, "out_of_sample", exit_mode).sharpe for key in keys],
            dtype=np.float64,
        )
        ins = np.array(
            [pick(rows, cfg.name, key, "in_sample", exit_mode).sharpe - pick(rows, "baseline", key, "in_sample", exit_mode).sharpe for key in keys],
            dtype=np.float64,
        )
        median_oos = float(np.median(oos))
        median_ins = float(np.median(ins))

        # Paired bootstrap over out-of-sample sessions: one resampled calendar per series is
        # used for the baseline and for the component, so the delta is a paired difference.
        # `session_all` puts the two variants on different frames, so the calendar is the union.
        boot = np.empty((BOOTSTRAP_DRAWS, len(keys)), dtype=np.float64)
        for index, key in enumerate(keys):
            base_frame, variant_frame = base_frame_of[key], variant_frame_of[key]
            calendar = np.union1d(
                period_calendar(base_frame, "out_of_sample"),
                period_calendar(variant_frame, "out_of_sample"),
            )
            base_daily = daily_on_calendar(
                calendar, base_frame, evaluate(base_frame, BASELINE, exit_mode), "out_of_sample"
            )
            variant_daily = daily_on_calendar(
                calendar, variant_frame, evaluate(variant_frame, cfg, exit_mode), "out_of_sample"
            )
            draws = rng.integers(0, len(calendar), size=(BOOTSTRAP_DRAWS, len(calendar)))
            boot[:, index] = bootstrap_sharpe(variant_daily, draws) - bootstrap_sharpe(base_daily, draws)
        ci_low = float(np.nanquantile(np.median(boot, axis=1), CI_LOW_QUANTILE))

        agreeing = int((oos > 0).sum())
        needed = math.ceil(MIN_AGREEING_SHARE * len(keys))
        trades_ratio = float(
            np.median(
                [
                    pick(rows, cfg.name, key, "out_of_sample", exit_mode).trades
                    / max(pick(rows, "baseline", key, "out_of_sample", exit_mode).trades, 1)
                    for key in keys
                ]
            )
        )

        failed: list[str] = []
        if not median_oos > 0:
            failed.append(f"R1 median out-of-sample delta {fmt(median_oos)} is not above zero")
        if not ci_low > 0:
            failed.append(f"R2 bootstrapped 5th percentile {fmt(ci_low)} is not above zero")
        if agreeing < needed:
            failed.append(f"R3 only {agreeing} of {len(keys)} series improve, {needed} needed")
        if median_ins == 0.0:
            failed.append("R4 the in-sample delta is exactly zero, so there is no increment to survive")
        elif (median_oos > 0) != (median_ins > 0):
            failed.append(f"R4 in-sample {fmt(median_ins)} and out-of-sample {fmt(median_oos)} disagree in sign")
        elif abs(median_oos) < MIN_OOS_TO_IS_RATIO * abs(median_ins):
            failed.append(f"R4 out-of-sample {fmt(median_oos)} is under half the in-sample {fmt(median_ins)}")
        if trades_ratio < MIN_TRADES_RATIO:
            failed.append(f"R5 median out-of-sample trade ratio {fmt(trades_ratio)} is under {MIN_TRADES_RATIO}")

        verdicts.append(
            {
                "component": cfg.component,
                "config": cfg.name,
                "exit_mode": exit_mode,
                "evaluable_series": len(keys),
                "median_in_sample_delta": median_ins,
                "median_out_of_sample_delta": median_oos,
                "ci_low": ci_low,
                "agreeing": agreeing,
                "agreeing_needed": needed,
                "median_trades_ratio": trades_ratio,
                "per_series_out_of_sample_delta": {key: float(value) for key, value in zip(keys, oos)},
                "verdict": "KEEP" if not failed else "REJECT",
                "failed": failed,
                "reason": "every clause holds" if not failed else "; ".join(failed),
            }
        )
    return verdicts


def print_retention(verdicts: list[dict]) -> None:
    print("\n=== retention rule ===")
    for rule in RETENTION_RULE:
        print(f"  {rule}")
    print(
        f"\n{'component':<24}{'exit':<17}{'n':>3}{'d_is':>9}{'d_oos':>9}{'ci_low':>9}"
        f"{'agree':>7}{'tr_ratio':>10}  verdict"
    )
    for verdict in verdicts:
        agree = f"{verdict.get('agreeing', '-')}/{verdict.get('agreeing_needed', '-')}"
        print(
            f"{verdict['component']:<24}{verdict['exit_mode']:<17}{verdict['evaluable_series']:>3}"
            f"{fmt(verdict.get('median_in_sample_delta')):>9}{fmt(verdict.get('median_out_of_sample_delta')):>9}"
            f"{fmt(verdict.get('ci_low')):>9}{agree:>7}{fmt(verdict.get('median_trades_ratio')):>10}"
            f"  {verdict['verdict']}"
        )
        for line in verdict["failed"]:
            print(f"{'':<24}  - {line}")


def self_checks(frames: FrameCache, series: tuple[str, ...]) -> dict[str, object]:
    """Prove the ablation's own plumbing before any number is reported."""
    report: dict[str, object] = {}
    for key in series:
        frame = frames.get(key, "spec")
        # 1. Passing the rule's own levels through `levels=` reproduces the untouched baseline.
        base = evaluate(frame, BASELINE, "next_bar_open")
        via_levels = simulate(
            frame.bars.ts_ns,
            frame.bars.open,
            frame.bars.high,
            frame.bars.low,
            frame.bars.close,
            frame.config,
            levels=(frame.level_high, frame.level_low),
        )
        same_levels = (
            len(base) == len(via_levels)
            and np.array_equal(base.entry_bar, via_levels.entry_bar)
            and np.array_equal(base.entry_px, via_levels.entry_px)
            and np.array_equal(base.exit_px, via_levels.exit_px)
        )
        # 2. The stop overlay reproduces `macro.rule.simulate`'s own stop branch, trade by trade.
        stop_checks: dict[str, bool] = {}
        for mode in ("adverse_extreme", "close_confirmed"):
            reference = simulate(
                frame.bars.ts_ns,
                frame.bars.open,
                frame.bars.high,
                frame.bars.low,
                frame.bars.close,
                config_for(frame.bars.spec, mode),
            )
            overlay = evaluate(
                frame, AblationConfig(name="check", stop_variant="fixed_dollars", stop_mode=mode), "next_bar_open"
            )
            stop_checks[mode] = (
                len(reference) == len(overlay)
                and np.array_equal(reference.entry_bar, overlay.entry_bar)
                and np.array_equal(reference.exit_px, overlay.exit_px)
                and np.array_equal(reference.stop_hit, overlay.stop_hit)
            )
        # 3. The factor library, read one bar back, is the rule's own level.
        factor_levels(frame)
        report[key] = {
            "levels_plumbing_identical": bool(same_levels),
            "stop_overlay_identical": stop_checks,
            "factor_levels_match_rule": frame.factor_levels_agree,
            "bars": frame.rows,
            "has_volume": frame.has_volume,
        }
        assert same_levels, f"{key}: passing the rule's own levels changed the trades"
        assert all(stop_checks.values()), f"{key}: the stop overlay disagrees with macro.rule.simulate"
        assert frame.factor_levels_agree, f"{key}: the factor library's levels differ from the rule's"
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--out", default="results/ablation")
    parser.add_argument(
        "--measure-naive",
        action="store_true",
        help="re-prepare the frame for every configuration, to time the shared-frame scan against it",
    )
    parser.add_argument("--skip-bootstrap", action="store_true", help="report metrics without the retention rule")
    args = parser.parse_args()
    series = tuple(args.series)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    configs = (BASELINE,) + COMPONENTS + SENSITIVITY

    reuse = not args.measure_naive
    frames = FrameCache(reuse=reuse)
    print(f"split date {SPLIT_DATE} (UTC); an entry bar on or after it is out of sample")
    started = time.perf_counter()
    checks = self_checks(frames, series)
    print("self-checks:")
    for key, values in checks.items():
        print(f"  {key}: {values}")

    rows = scan(frames, series, configs)
    elapsed = time.perf_counter() - started
    prepares = frames.prepares

    pd.DataFrame([row.__dict__ for row in rows]).to_csv(out / "components.csv", index=False)
    exit_table(rows, series).to_csv(out / "exit_semantics.csv", index=False)
    print_exit_table(rows, series)
    for mode in EXIT_MODES:
        print_component_table(rows, mode)

    if not args.skip_bootstrap:
        verdicts = [verdict for mode in EXIT_MODES for verdict in retention(frames, rows, series, COMPONENTS, mode)]
        print_retention(verdicts)
        (out / "retention.json").write_text(json.dumps(verdicts, indent=2, default=str))
        pd.DataFrame(
            [
                {key: value for key, value in verdict.items() if key not in ("failed", "per_series_out_of_sample_delta")}
                for verdict in verdicts
            ]
        ).to_csv(out / "retention.csv", index=False)
        decided = {verdict["component"]: verdict for verdict in verdicts if verdict["exit_mode"] == DECISION_EXIT_MODE}
        print(f"\ndecision under the spec exit semantics ({DECISION_EXIT_MODE}):")
        for component, verdict in decided.items():
            print(f"  {component:<24} {verdict['verdict']:<7} {verdict['reason']}")

    (out / "self_checks.json").write_text(json.dumps(checks, indent=2, default=str))
    print(
        f"\nscan: {len(configs)} configurations x {len(EXIT_MODES)} exit modes x {len(series)} series "
        f"x {len(PERIODS)} periods in {elapsed:.2f}s with {prepares} prepares "
        f"({'shared frame cache' if reuse else 're-prepared per configuration'})"
    )
    if args.measure_naive:
        shared = FrameCache(reuse=True)
        started = time.perf_counter()
        self_checks(shared, series)
        scan(shared, series, configs)
        shared_elapsed = time.perf_counter() - started
        print(
            f"shared-frame scan: {shared_elapsed:.2f}s with {shared.prepares} prepares; "
            f"per-configuration prepare: {elapsed:.2f}s with {prepares} prepares; "
            f"ratio {elapsed / shared_elapsed:.2f}x"
        )


if __name__ == "__main__":
    main()
