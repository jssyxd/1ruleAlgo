"""Independent cross-check of the hand-sized risk rule, in the pandas layer.

The event engine measures the rule on one data set with one implementation.
This script measures the same rule on a different implementation, on data
from a different source, and on a different period, so that a mistake in the
engine cannot hide behind a matching mistake here.

The rule under test, from DESIGN.md section 6:

  no fixed dollar stop;
  a risk budget per trade, and the contract count derived from the volatility
  of the bars that had already closed: the budget divided by what one contract
  risks, which is one average true range in dollars.

Two things are checked:

  the direction  - does the sized book earn more than the flat one, and does it
                   do so with the same trades?
  the look-ahead - the volatility the count is derived from must not include
                   the bar being traded, and the count must not change when the
                   future is rewritten.

The audit layer's own session boundary and the engine's differ, so the dollar
figures are not comparable to the engine's. The comparison that matters is
inside this script: sized against flat, on the same trades.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from one_bar_audit import (
    ASSUMPTIONS,
    MARKETS,
    Params,
    Trade,
    binance_30m,
    session_labels,
    yahoo_30m,
)


@dataclass(frozen=True)
class SizedTrade:
    """A trade with the number of contracts it held."""

    trade: Trade
    contracts: int
    atr_points: float | None


def true_ranges(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    """The bar's own range, or the move from the previous close, whichever is larger."""
    previous = np.concatenate(([close[0]], close[:-1]))
    return np.maximum.reduce(
        [high - low, np.abs(high - previous), np.abs(low - previous)]
    )


def simulate_sized(
    bars: pd.DataFrame, market: object, params: Params, *, atr_period: int = 14
) -> list[SizedTrade]:
    """The same rule as the audit's `simulate`, with the count derived from risk.

    The volatility read at bar t is the mean true range of the `atr_period`
    bars that closed before t, so bar t is never part of it.
    """
    high = bars["high"].to_numpy()
    low = bars["low"].to_numpy()
    open_ = bars["open"].to_numpy()
    close = bars["close"].to_numpy()
    ts = bars["ts"]
    sessions = session_labels(ts, market.day_boundary_utc_hour)
    ranges = true_ranges(high, low, close)
    stop_points = market.stop_dollars / market.multiplier if params.stop_mode != "none" else None
    trades: list[SizedTrade] = []
    per_day: dict[str, int] = {}
    lookback = params.lookback

    for t in range(lookback, len(bars) - 1):
        session = sessions[t]
        if per_day.get(session, 0) >= params.max_entries_per_day:
            continue
        hh = high[t - lookback : t].max()
        ll = low[t - lookback : t].min()
        long_hit = high[t] >= hh
        short_hit = low[t] <= ll
        if not long_hit and not short_hit:
            continue
        if long_hit and short_hit:
            long_first = abs(open_[t] - hh) <= abs(open_[t] - ll)
        else:
            long_first = long_hit
        side = "long" if long_first else "short"
        entry = max(open_[t], hh) if side == "long" else min(open_[t], ll)
        exit_px = open_[t + 1]
        stop_hit = False
        if stop_points is not None:
            if side == "long":
                beyond = low[t] <= entry - stop_points
                confirmed = close[t] <= entry - stop_points
            else:
                beyond = high[t] >= entry + stop_points
                confirmed = close[t] >= entry + stop_points
            if beyond and (params.stop_mode == "adverse_extreme" or confirmed):
                exit_px = entry - stop_points if side == "long" else entry + stop_points
                stop_hit = True
        points = exit_px - entry if side == "long" else entry - exit_px

        # the volatility of the bars that closed before this one
        if t >= atr_period:
            atr = float(ranges[t - atr_period : t].mean())
        else:
            atr = None
        if atr is None or atr <= 0:
            contracts = 1
        else:
            risk_per_contract = atr * market.multiplier
            contracts = int(params.budget_dollars // risk_per_contract)
            contracts = max(1, min(params.max_contracts, contracts))

        trades.append(
            SizedTrade(
                trade=Trade(
                    symbol=market.symbol,
                    session=session,
                    side=side,
                    entry_ts=str(ts.iloc[t]),
                    entry_px=float(entry),
                    exit_ts=str(ts.iloc[t + 1]),
                    exit_px=float(exit_px),
                    points=float(points),
                    stop_hit=stop_hit,
                ),
                contracts=contracts,
                atr_points=atr,
            )
        )
        per_day[session] = per_day.get(session, 0) + 1
    return trades


def stats(sized: list[SizedTrade], market: object) -> dict:
    """The flat book and the sized book, on the same trades."""
    flat = [t.trade.points * market.multiplier for t in sized]
    with_contracts = [
        t.trade.points * market.multiplier * t.contracts for t in sized
    ]
    equity = peak = drawdown = 0.0
    for value in with_contracts:
        equity += value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity - peak)
    mean = float(np.mean(with_contracts)) if with_contracts else 0.0
    sd = float(np.std(with_contracts, ddof=1)) if len(with_contracts) > 1 else 0.0
    return {
        "trades": len(sized),
        "flat_net": round(float(np.sum(flat)), 2),
        "sized_net": round(float(np.sum(with_contracts)), 2),
        "flat_avg": round(float(np.mean(flat)), 2) if flat else 0.0,
        "sized_avg": round(mean, 2),
        "sized_sharpe_per_trade": round(mean / sd, 4) if sd > 0 else 0.0,
        "sized_max_drawdown": round(drawdown, 2),
        "contracts_total": sum(t.contracts for t in sized),
        "above_one_contract": sum(1 for t in sized if t.contracts > 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="audit/results")
    parser.add_argument("--cache", default="audit/cache")
    parser.add_argument("--symbol", default="NQ=F")
    parser.add_argument("--budget", type=float, default=1000.0)
    parser.add_argument("--start", default="2020-01")
    parser.add_argument("--end", default="2024-12")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    market = MARKETS[args.symbol]
    params = Params(
        label="sized_no_stop",
        stop_mode="none",
        budget_dollars=args.budget,
        max_contracts=8,
    )

    if market.kind == "crypto":
        bars = binance_30m(market.symbol, args.start, args.end, Path(args.cache))
    else:
        bars = yahoo_30m(market.symbol, Path(args.cache))
    sized = simulate_sized(bars, market, params)
    result = stats(sized, market)

    print(f"=== {market.symbol}: the sized rule against the flat one, same trades")
    print(f"    budget ${args.budget:,.0f} per trade, ATR period 14, multiplier {market.multiplier:g}")
    print(f"  trades={result['trades']} contracts={result['contracts_total']} "
          f"above one contract={result['above_one_contract']}")
    print(f"  flat  net={result['flat_net']:12,.0f} avg={result['flat_avg']:9,.2f}")
    print(f"  sized net={result['sized_net']:12,.0f} avg={result['sized_avg']:9,.2f} "
          f"sharpe/trade={result['sized_sharpe_per_trade']:.4f} "
          f"maxDD={result['sized_max_drawdown']:,.0f}")

    # the look-ahead check: rewriting the future must not change an earlier count
    tampered = bars.copy()
    cut = len(bars) // 2
    tampered.loc[cut:, ["open", "high", "low", "close"]] = 1.0
    after = simulate_sized(tampered, market, params)
    before_map = {(t.trade.entry_ts, t.trade.exit_ts): (t.contracts, t.atr_points) for t in sized}
    after_map = {(t.trade.entry_ts, t.trade.exit_ts): (t.contracts, t.atr_points) for t in after}
    cut_ts = str(tampered["ts"].iloc[cut])
    earlier = {k: v for k, v in after_map.items() if k[0] < cut_ts}
    common = set(earlier) & set(before_map)
    changed = [k for k in common if earlier[k] != before_map[k]]
    print(f"  look-ahead: rewriting everything after {cut_ts} left "
          f"{len(common)} earlier trades, {len(changed)} with a different count")

    payload = {
        "symbol": market.symbol,
        "budget_dollars": args.budget,
        "params": {**asdict(params), "atr_period": 14},
        "result": result,
        "lookahead_changed": len(changed),
        "lookahead_common": len(common),
        "assumptions": ASSUMPTIONS,
    }
    (out / f"sizing_{market.symbol.replace('=', '_')}.json").write_text(
        json.dumps(payload, indent=1) + "\n"
    )
    print(f"  wrote {out / f'sizing_{market.symbol.replace(chr(61), chr(95))}.json'}")


if __name__ == "__main__":
    main()
