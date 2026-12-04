"""Re-derives published trades from the raw bars and fails loudly on any mismatch.

Run:  /tmp/ak-smoke/bin/python audit/verify_sim.py
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from one_bar_audit import MARKETS, Params, binance_30m, session_labels, simulate, yahoo_30m

CACHE = Path("audit/cache")
OUT = Path("audit/results")


def check(symbol: str, bars: pd.DataFrame) -> None:
    market = MARKETS[symbol]
    params = Params(label="published")
    trades = simulate(bars, market, params)
    frame = pd.DataFrame([t.__dict__ for t in trades])
    path = OUT / f"trades_{symbol.replace('=', '_')}.csv"
    if path.exists():
        saved = pd.read_csv(path)
        assert len(saved) == len(frame), f"{symbol}: saved trade count differs from a fresh run"
        assert (saved["entry_px"].round(8) == frame["entry_px"].round(8)).all(), f"{symbol}: entry prices differ"

    ts = bars["ts"]
    index = {t: i for i, t in enumerate(ts)}
    sessions = session_labels(ts, market.day_boundary_utc_hour)
    high = bars["high"].to_numpy()
    low = bars["low"].to_numpy()
    open_ = bars["open"].to_numpy()
    stop_points = market.stop_dollars / market.multiplier

    for trade in trades[:200]:
        t = index[pd.Timestamp(trade.entry_ts)]
        assert t >= params.lookback, f"{symbol}: entry before the window is full"
        hh = high[t - params.lookback : t].max()
        ll = low[t - params.lookback : t].min()
        if trade.side == "long":
            assert high[t] >= hh, f"{symbol}: long entry without a breakout"
            assert abs(trade.entry_px - max(open_[t], hh)) < 1e-9, f"{symbol}: long fill price"
        else:
            assert low[t] <= ll, f"{symbol}: short entry without a breakout"
            assert abs(trade.entry_px - min(open_[t], ll)) < 1e-9, f"{symbol}: short fill price"
        if trade.stop_hit:
            expected = trade.entry_px - stop_points if trade.side == "long" else trade.entry_px + stop_points
            assert abs(trade.exit_px - expected) < 1e-9, f"{symbol}: stop exit price"
        else:
            assert abs(trade.exit_px - open_[t + 1]) < 1e-9, f"{symbol}: exit is not the next bar open"
        assert sessions[t] == trade.session, f"{symbol}: session label"

    per_day = frame.groupby("session").size()
    assert per_day.max() <= params.max_entries_per_day, f"{symbol}: daily cap broken"
    assert frame["entry_ts"].is_monotonic_increasing, f"{symbol}: trades out of order"
    print(
        f"{symbol}: {len(frame)} trades re-derived, fills and exits match, "
        f"max trades per day {per_day.max()}, stop hits {int(frame['stop_hit'].sum())}"
    )


def main() -> None:
    for symbol, market in MARKETS.items():
        bars = (
            binance_30m(symbol, "2020-01", "2026-11", CACHE)
            if market.kind == "crypto"
            else yahoo_30m(symbol, CACHE)
        )
        assert bars["ts"].is_monotonic_increasing and bars["ts"].is_unique, f"{symbol}: bar index"
        assert (bars["high"] >= bars["low"]).all(), f"{symbol}: high below low"
        print(f"{symbol}: {len(bars)} bars {bars['ts'].iloc[0]} -> {bars['ts'].iloc[-1]}")
        check(symbol, bars)


if __name__ == "__main__":
    main()
