"""Independent pandas model of the same semantics, compared trade by trade with the engine.

Run:  python3 -m nautilus.crosscheck --series ES EMD YM QQQ SPY

The model encodes what the Nautilus engine actually does in a bar-only run, so a match
means the engine produced the fills the rule asks for, not that two copies of one mistake
agree. The published rule's own semantics are different in two places, documented in
nautilus/one_bar_breakout.py.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from nautilus.prepare import prepare
from nautilus.rule import DEFAULT_EXIT_MODE, EXIT_MODES, RuleParams
from nautilus.series import SERIES, SeriesSpec


def session_key(ts_ns: int, spec: SeriesSpec) -> str:
    tz = ZoneInfo(spec.day_boundary_tz)
    local = datetime.fromtimestamp(ts_ns / 1e9, tz=tz) - timedelta(hours=spec.day_boundary_hour)
    return local.strftime("%Y-%m-%d")


def simulate(frame: pd.DataFrame, spec: SeriesSpec, params: RuleParams | None = None) -> pd.DataFrame:
    params = params or RuleParams()
    hold_bars = 1 if params.exit_mode == "entry_bar_close" else 2
    high = frame["high"].to_numpy()
    low = frame["low"].to_numpy()
    close = frame["close"].to_numpy()
    ts = frame["ts_event"].to_numpy()
    rows = []
    session = None
    entries_today = 0
    busy_bar = -1
    for t in range(params.lookback - 1, len(frame) - hold_bars):
        key = session_key(int(ts[t]), spec)
        if key != session:
            session = key
            entries_today = 0
        if busy_bar and t <= busy_bar:
            if t == busy_bar:
                busy_bar = -1
            continue
        capacity = params.max_entries_per_day - entries_today
        if capacity <= 0:
            continue
        window_high = float(high[t - params.lookback + 1 : t + 1].max())
        window_low = float(low[t - params.lookback + 1 : t + 1].min())
        sides = [("long", window_high), ("short", window_low)]
        if capacity == 1:
            sides = [min(sides, key=lambda item: abs(item[1] - float(close[t])))]
        # The engine only sends levels still ahead of the market, so a level the signal bar
        # already reached produces no order at all.
        sides = [
            (side, level)
            for side, level in sides
            if (side == "long" and level > float(close[t])) or (side == "short" and level < float(close[t]))
        ]
        filled = False
        for side, level in sides:
            touched = high[t + 1] >= level if side == "long" else low[t + 1] <= level
            if not touched:
                continue
            exit_index = t + hold_bars
            exit_px = float(close[exit_index])
            points = exit_px - level if side == "long" else level - exit_px
            rows.append(
                {
                    "side": side,
                    "entry_ts": int(ts[t + 1]),
                    "entry_px": level,
                    "exit_ts": int(ts[exit_index]),
                    "exit_px": exit_px,
                    "points": points,
                    "dollars": points * spec.dollars_per_point * spec.trade_quantity,
                    "session": session,
                }
            )
            entries_today += 1
            filled = True
        if filled:
            busy_bar = t + hold_bars
    return pd.DataFrame(rows)


def compare(key: str, results: Path, params: RuleParams | None = None) -> dict:
    spec = SERIES[key]
    model = simulate(prepare(spec).frame, spec, params)
    path = results / f"trades_{key}.csv"
    if not path.exists():
        return {"series": key, "status": "no engine output"}
    engine = pd.read_csv(path)
    merged = len(model), len(engine)
    model_keys = {(row.side, int(row.entry_ts)): row for row in model.itertuples()}
    engine_keys = {(row.side, int(row.entry_ts_ns)): row for row in engine.itertuples()}
    mismatch = len(set(model_keys) ^ set(engine_keys))
    for trade_key in set(model_keys) & set(engine_keys):
        left, right = model_keys[trade_key], engine_keys[trade_key]
        if (
            abs(left.entry_px - right.entry_fill_price) > 1e-9
            or abs(left.exit_px - right.exit_fill_price) > 1e-9
            or int(left.exit_ts) != int(right.exit_ts_ns)
        ):
            mismatch += 1
    model_net = float(model["dollars"].sum()) if len(model) else 0.0
    engine_gross = float(engine["gross_dollars"].sum()) if len(engine) else 0.0
    return {
        "series": key,
        "model_trades": merged[0],
        "engine_trades": merged[1],
        "mismatched_trades": mismatch,
        "model_gross_dollars": model_net,
        "engine_gross_dollars": engine_gross,
        "status": "match" if merged[0] == merged[1] and mismatch == 0 else "MISMATCH",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--results", default="results/nautilus")
    parser.add_argument("--exit-mode", default=DEFAULT_EXIT_MODE, choices=list(EXIT_MODES))
    args = parser.parse_args()
    params = RuleParams(exit_mode=args.exit_mode)
    rows = [compare(key, Path(args.results), params) for key in args.series]
    frame = pd.DataFrame(rows)
    frame.to_csv(Path(args.results) / "crosscheck.csv", index=False)
    print(frame.to_string(index=False))


if __name__ == "__main__":
    main()
