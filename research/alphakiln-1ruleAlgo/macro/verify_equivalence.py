"""Prove the vectorised rule equals `audit/one_bar_audit.py`'s `simulate()`, trade by trade.

Run:  python3 -m macro.verify_equivalence --series ES EMD YM QQQ SPY

`audit/` is the reference implementation of `strategy/one_rule_one_bar.md`, so this compares
entry time, entry price, exit time, exit price, side, session and stop flag for every trade on
the same prepared frame, for all three stop assumptions and for two day boundaries:

* `local` — the macro default: `day_boundary_hour` in `day_boundary_tz`. `simulate()` can only
  express a fixed UTC hour, so the reference is handed the frame's wall clock re-labelled as
  UTC and its timestamps are compared in that same wall clock.
* `utc` — a fixed UTC hour, which `simulate()` expresses directly, so the reference reads the
  untouched UTC frame and the comparison is in UTC.

Both directions are checked; a mismatch is a bug in `macro/rule.py` until proven otherwise.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import replace

import numpy as np
import pandas as pd

from audit.one_bar_audit import Market, Params, Trade, simulate as reference_simulate
from macro.frame import SeriesBars, load
from macro.rule import (
    NS_PER_DAY,
    NS_PER_HOUR,
    STOP_MODES,
    DayBoundary,
    RuleConfig,
    Trades,
    config_for,
    session_ids,
    simulate,
)
from nautilus.rule import LOOKBACK, MAX_ENTRIES_PER_DAY, day_boundary_hour_for
from nautilus.series import SERIES

KIND = {"futures": "future", "equity": "etf"}
# `simulate()` can only express a fixed UTC hour. This is `audit/one_bar_audit.py`'s own futures
# convention and a fixture for the second equivalence variant, not a parameter of the rule.
UTC_BOUNDARY_HOUR = 22
SYNTHETIC_ROWS = 20_000
SYNTHETIC_SEED = 20261207
SYNTHETIC_PRICE = 100.0
SYNTHETIC_START_NS = 1_600_000_000_000_000_000  # 2020-09-13T12:26:40Z, in nanoseconds
SYNTHETIC_DOLLARS_PER_POINT = 1.0
# A fixture, not the rule's stop: tight enough that a 30-minute bar reaches it. The rule's own
# $1,000 stop does bind on YM (measured in results/ablation/components.csv: 2.7% of in-sample
# and 6.3% of out-of-sample trades), so this fixture is needed for the other four series.
SYNTHETIC_STOP_DOLLARS = 2.0


def wall_clock_ns(ts_ns: np.ndarray, tz: str) -> np.ndarray:
    """The frame's timestamps as wall-clock nanoseconds in `tz`, which `simulate()` reads as UTC."""
    local = pd.to_datetime(ts_ns, unit="ns", utc=True).tz_convert(tz).tz_localize(None)
    return local.asi8


def reference_frame(bars: SeriesBars, ts_ns: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ts": pd.to_datetime(ts_ns, unit="ns", utc=True),
            "open": bars.open,
            "high": bars.high,
            "low": bars.low,
            "close": bars.close,
        }
    )


def reference_market(spec, boundary_hour: int) -> Market:
    return Market(
        symbol=spec.key,
        kind=KIND[spec.instrument_kind],
        multiplier=spec.dollars_per_point,
        ann_factor=math.sqrt(252),
        day_boundary_utc_hour=boundary_hour,
        stop_dollars=spec.stop_dollars,
    )


def assert_same_trades(
    label: str, expected: list[Trade], actual: Trades, entry_ts: np.ndarray, exit_ts: np.ndarray
) -> None:
    assert len(expected) == len(actual), f"{label}: reference has {len(expected)} trades, macro has {len(actual)}"
    if not expected:
        return
    reference = {
        "entry time": pd.DatetimeIndex([trade.entry_ts for trade in expected]).asi8,
        "exit time": pd.DatetimeIndex([trade.exit_ts for trade in expected]).asi8,
        "entry price": np.array([trade.entry_px for trade in expected], dtype=np.float64),
        "exit price": np.array([trade.exit_px for trade in expected], dtype=np.float64),
        "points": np.array([trade.points for trade in expected], dtype=np.float64),
        "side": np.array([trade.side == "long" for trade in expected]),
        "stop flag": np.array([trade.stop_hit for trade in expected]),
        "session": np.array([trade.session for trade in expected]),
    }
    macro = {
        "entry time": entry_ts,
        "exit time": exit_ts,
        "entry price": actual.entry_px,
        "exit price": actual.exit_px,
        "points": actual.points,
        "side": actual.side > 0,
        "stop flag": actual.stop_hit,
        "session": actual.session.astype("datetime64[D]").astype(str),
    }
    for name, want in reference.items():
        got = macro[name]
        differing = np.flatnonzero(want != got)
        assert len(differing) == 0, (
            f"{label}: {len(differing)} of {len(want)} trades differ in {name}; "
            f"first at trade {differing[0]}: reference {want[differing[0]]} != macro {got[differing[0]]}"
        )


def check_series(key: str, stop_modes: tuple[str, ...]) -> int:
    bars = load(key)
    spec = bars.spec
    local_hour = day_boundary_hour_for(spec.instrument_kind)
    checked = 0
    for boundary_name, boundary, reference_ts, macro_ts in (
        (
            "local",
            DayBoundary(tz=spec.day_boundary_tz, hour=local_hour),
            wall_clock_ns(bars.ts_ns, spec.day_boundary_tz),
            wall_clock_ns(bars.ts_ns, spec.day_boundary_tz),
        ),
        (
            "utc",
            DayBoundary(tz="UTC", hour=UTC_BOUNDARY_HOUR),
            bars.ts_ns,
            bars.ts_ns,
        ),
    ):
        shifted = pd.to_datetime(bars.ts_ns, unit="ns", utc=True).tz_convert(boundary.tz)
        expected_sessions = (shifted - pd.Timedelta(hours=boundary.hour)).tz_localize(None).asi8 // NS_PER_DAY
        assert np.array_equal(session_ids(bars.ts_ns, boundary), expected_sessions), (
            f"{key}/{boundary_name}: macro session ids disagree with the pandas wall-clock conversion"
        )
        for stop_mode in stop_modes:
            config: RuleConfig = replace(config_for(spec, stop_mode), day_boundary=boundary)
            actual = simulate(bars.ts_ns, bars.open, bars.high, bars.low, bars.close, config)
            expected = reference_simulate(
                reference_frame(bars, reference_ts),
                reference_market(spec, boundary.hour),
                Params(lookback=LOOKBACK, max_entries_per_day=MAX_ENTRIES_PER_DAY, stop_mode=stop_mode),
            )
            label = f"{key}/{boundary_name}/{stop_mode}"
            assert_same_trades(label, expected, actual, macro_ts[actual.entry_bar], macro_ts[actual.exit_bar])
            checked += len(expected)
            print(f"{label}: {len(expected)} trades identical")
    return checked


def synthetic_bars(rows: int = SYNTHETIC_ROWS) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """A deterministic random walk whose bars straddle the stop, so the stop branch is exercised."""
    rng = np.random.default_rng(SYNTHETIC_SEED)
    close = SYNTHETIC_PRICE + np.cumsum(rng.normal(0.0, 1.0, rows))
    open_ = np.concatenate([[SYNTHETIC_PRICE], close[:-1]])
    wick = np.abs(rng.normal(0.0, 0.8, rows))
    high = np.maximum(open_, close) + wick
    low = np.minimum(open_, close) - wick
    ts_ns = SYNTHETIC_START_NS + np.arange(rows, dtype=np.int64) * NS_PER_HOUR // 2
    return ts_ns, open_, high, low, close


def check_synthetic(stop_modes: tuple[str, ...]) -> int:
    """The lake reaches a $1,000 stop only on YM, so prove that branch separately."""
    ts_ns, open_, high, low, close = synthetic_bars()
    boundary = DayBoundary(tz="UTC", hour=0)
    market = Market(
        symbol="SYNTHETIC",
        kind="etf",
        multiplier=SYNTHETIC_DOLLARS_PER_POINT,
        ann_factor=math.sqrt(252),
        day_boundary_utc_hour=boundary.hour,
        stop_dollars=SYNTHETIC_STOP_DOLLARS,
    )
    frame = pd.DataFrame(
        {
            "ts": pd.to_datetime(ts_ns, unit="ns", utc=True),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
        }
    )
    checked = 0
    for stop_mode in stop_modes:
        config = RuleConfig(
            stop_dollars=SYNTHETIC_STOP_DOLLARS,
            dollars_per_point=SYNTHETIC_DOLLARS_PER_POINT,
            stop_mode=stop_mode,
            day_boundary=boundary,
        )
        actual = simulate(ts_ns, open_, high, low, close, config)
        expected = reference_simulate(
            frame,
            market,
            Params(lookback=LOOKBACK, max_entries_per_day=MAX_ENTRIES_PER_DAY, stop_mode=stop_mode),
        )
        label = f"synthetic/{stop_mode}"
        assert_same_trades(label, expected, actual, ts_ns[actual.entry_bar], ts_ns[actual.exit_bar])
        if stop_mode != "none":
            stops = int(actual.stop_hit.sum())
            assert stops > 0, f"{label}: no stop bound, so the stop branch was never compared"
            print(f"{label}: {len(expected)} trades identical, {stops} stopped")
        else:
            print(f"{label}: {len(expected)} trades identical")
        checked += len(expected)
    return checked


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--stop-modes", nargs="+", default=list(STOP_MODES))
    parser.add_argument("--skip-synthetic", action="store_true")
    args = parser.parse_args()
    total = 0
    for key in args.series:
        total += check_series(key, tuple(args.stop_modes))
    if not args.skip_synthetic:
        total += check_synthetic(tuple(args.stop_modes))
    print(f"equivalence: {total} trades compared, 0 differences")


if __name__ == "__main__":
    main()
