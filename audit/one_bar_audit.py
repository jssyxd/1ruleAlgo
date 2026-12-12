"""Independent test of the BTA "one rule, one bar" rule on free data.

Run:  /tmp/ak-smoke/bin/python audit/one_bar_audit.py --out audit/results

Rule under test, from breakouttradingacademy.com and the @onlybreakouts post:
  long entry  = buy stop at the highest high of the previous 50 completed 30-minute bars
  short entry = sell stop at the lowest low of the previous 50 completed 30-minute bars
  exit        = next bar at market open
  caps        = at most 2 entries per trading day, fixed stop loss per contract

ASSUMPTIONS lists every choice this script makes where the published rule is silent.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

ASSUMPTIONS = [
    "The 50-bar window uses completed bars only, so bar t never sees its own high or low.",
    "A stop order fills at the level, or at the bar open when the open is already beyond it.",
    "When one bar reaches both the long and the short level, the level closer to the bar open fills first.",
    "The fixed stop can only bind inside the entry bar, because the next bar exits at market open.",
    "A trading day resets at day_boundary_utc_hour, which stands in for the undefined session boundary.",
    "One contract per trade, no compounding, no position sizing.",
]

BINANCE_URL = "https://data.binance.vision/data/spot/monthly/klines/{sym}/30m/{sym}-30m-{ym}.zip"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=30m&range=60d"


@dataclass(frozen=True)
class Market:
    symbol: str
    kind: str  # crypto | future | etf
    multiplier: float  # dollars per one price point for one contract
    ann_factor: float  # Sharpe annualisation
    day_boundary_utc_hour: int
    stop_dollars: float = 1000.0


MARKETS = {
    "BTCUSDT": Market("BTCUSDT", "crypto", 1.0, math.sqrt(365), 0),
    "ETHUSDT": Market("ETHUSDT", "crypto", 1.0, math.sqrt(365), 0),
    "SOLUSDT": Market("SOLUSDT", "crypto", 1.0, math.sqrt(365), 0),
    "NQ=F": Market("NQ=F", "future", 20.0, math.sqrt(252), 22),
    "ES=F": Market("ES=F", "future", 5.0, math.sqrt(252), 22),
    "YM=F": Market("YM=F", "future", 5.0, math.sqrt(252), 22),
    "QQQ": Market("QQQ", "etf", 100.0, math.sqrt(252), 14),
    "SPY": Market("SPY", "etf", 100.0, math.sqrt(252), 14),
}


@dataclass(frozen=True)
class Params:
    label: str = "published"
    lookback: int = 50
    max_entries_per_day: int = 2
    stop_mode: str = "close_confirmed"  # close_confirmed | adverse_extreme | none
    cost_per_trade: float = 0.0  # dollars per round turn
    cost_bps: float = 0.0  # round-turn cost in basis points of entry notional
    budget_dollars: float = 1000.0  # per-trade risk budget, when the count is derived
    max_contracts: int = 8  # cap on the derived contract count


@dataclass
class Trade:
    symbol: str
    session: str
    side: str
    entry_ts: str
    entry_px: float
    exit_ts: str
    exit_px: float
    points: float
    stop_hit: bool


def fetch(url: str, cache: Path, attempts: int = 3) -> bytes:
    if cache.exists():
        return cache.read_bytes()
    cache.parent.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for _ in range(attempts):
        try:
            req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=60) as resp:
                payload = resp.read()
            cache.write_bytes(payload)
            return payload
        except Exception as exc:  # transient resets are common on this host
            last = exc
            time.sleep(2)
    raise RuntimeError(f"download failed: {url}") from last


def binance_30m(symbol: str, start: str, end: str, cache_dir: Path, workers: int = 8) -> pd.DataFrame:
    months = [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]
    targets = [(BINANCE_URL.format(sym=symbol, ym=ym), cache_dir / f"{symbol}-30m-{ym}.zip") for ym in months]

    def download(target: tuple[str, Path]) -> None:
        try:
            fetch(*target)
        except Exception as exc:  # a missing month is normal at the edges of a listing
            print(f"  skip {symbol} {target[1].stem}: {exc}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(download, targets))

    frames = []
    for _, path in targets:
        if not path.exists():
            continue
        with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
            raw = zf.read(zf.namelist()[0]).decode()
        frame = pd.read_csv(io.StringIO(raw), header=None)
        if str(frame.iloc[0, 0]) == "open_time":
            frame = frame.iloc[1:].reset_index(drop=True)
        frames.append(frame.iloc[:, :6])
    if not frames:
        raise RuntimeError(f"no Binance data for {symbol}")
    data = pd.concat(frames, ignore_index=True)
    data.columns = ["open_time", "open", "high", "low", "close", "volume"]
    raw_time = pd.to_numeric(data["open_time"]).astype("int64")
    # Binance switched some monthly archives from milliseconds to microseconds.
    data["ts"] = pd.to_datetime(np.where(raw_time > 1e14, raw_time // 1000, raw_time), unit="ms", utc=True)
    for col in ("open", "high", "low", "close"):
        data[col] = pd.to_numeric(data[col])
    return data[["ts", "open", "high", "low", "close"]].drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def yahoo_30m(symbol: str, cache_dir: Path) -> pd.DataFrame:
    safe = symbol.replace("=", "_")
    payload = json.loads(fetch(YAHOO_URL.format(sym=symbol), cache_dir / f"{safe}-30m.json"))
    result = payload["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    data = pd.DataFrame(
        {
            "ts": pd.to_datetime(result["timestamp"], unit="s", utc=True),
            "open": quote["open"],
            "high": quote["high"],
            "low": quote["low"],
            "close": quote["close"],
        }
    )
    return data.dropna().drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def session_labels(ts: pd.Series, boundary_hour: int) -> np.ndarray:
    return (ts - pd.Timedelta(hours=boundary_hour)).dt.strftime("%Y-%m-%d").to_numpy()


def simulate(bars: pd.DataFrame, market: Market, params: Params) -> list[Trade]:
    high = bars["high"].to_numpy()
    low = bars["low"].to_numpy()
    open_ = bars["open"].to_numpy()
    close = bars["close"].to_numpy()
    ts = bars["ts"]
    sessions = session_labels(ts, market.day_boundary_utc_hour)
    stop_points = market.stop_dollars / market.multiplier if params.stop_mode != "none" else None
    trades: list[Trade] = []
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
            # A 30-minute bar cannot say whether the adverse extreme came before or after the fill.
            # close_confirmed counts a stop only when the bar also closed beyond the level.
            if beyond and (params.stop_mode == "adverse_extreme" or confirmed):
                exit_px = entry - stop_points if side == "long" else entry + stop_points
                stop_hit = True
        points = exit_px - entry if side == "long" else entry - exit_px
        trades.append(
            Trade(
                symbol=market.symbol,
                session=session,
                side=side,
                entry_ts=str(ts.iloc[t]),
                entry_px=float(entry),
                exit_ts=str(ts.iloc[t + 1]),
                exit_px=float(exit_px),
                points=float(points),
                stop_hit=stop_hit,
            )
        )
        per_day[session] = per_day.get(session, 0) + 1
    return trades


def metrics(trades: list[Trade], bars: pd.DataFrame, market: Market, params: Params) -> dict:
    if not trades:
        return {"trades": 0}
    frame = pd.DataFrame([asdict(t) for t in trades])
    frame["gross"] = frame["points"] * market.multiplier
    frame["cost"] = params.cost_per_trade + params.cost_bps / 1e4 * frame["entry_px"] * market.multiplier
    frame["net"] = frame["gross"] - frame["cost"]
    daily = frame.groupby("session")["net"].sum().sort_index()
    equity = daily.cumsum()
    years = (bars["ts"].iloc[-1] - bars["ts"].iloc[0]).total_seconds() / 86400 / 365.25
    drawdown = equity - equity.cummax()
    max_dd = float(drawdown.min())
    returns = daily.to_numpy()
    std = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    downside = returns[returns < 0]
    down_std = math.sqrt(float((downside**2).mean())) if len(downside) else 0.0
    mean = float(returns.mean())
    wins = float(frame.loc[frame["net"] > 0, "net"].sum())
    losses = float(-frame.loc[frame["net"] < 0, "net"].sum())
    annual = float(frame["net"].sum()) / years if years > 0 else float("nan")
    return {
        "trades": len(frame),
        "trades_per_day": len(frame) / max(daily.index.nunique(), 1),
        "days_with_trades": int(daily.index.nunique()),
        "win_rate": float((frame["net"] > 0).mean()),
        "avg_trade_gross": float(frame["gross"].mean()),
        "avg_trade_net": float(frame["net"].mean()),
        "total_gross": float(frame["gross"].sum()),
        "total_net": float(frame["net"].sum()),
        "annual_net": annual,
        "max_dd": max_dd,
        "sharpe": mean / std * market.ann_factor if std > 0 else float("nan"),
        "sortino": mean / down_std * market.ann_factor if down_std > 0 else float("nan"),
        "calmar": annual / abs(max_dd) if max_dd < 0 else float("nan"),
        "profit_factor": wins / losses if losses > 0 else float("nan"),
        "stop_hit_rate": float(frame["stop_hit"].mean()),
        "long_share": float((frame["side"] == "long").mean()),
        "years": years,
        "first_trade": frame["entry_ts"].iloc[0],
        "last_trade": frame["entry_ts"].iloc[-1],
    }


def run_market(market: Market, bars: pd.DataFrame, variants: list[Params], out: Path) -> list[dict]:
    rows = []
    for params in variants:
        trades = simulate(bars, market, params)
        row = {
            "symbol": market.symbol,
            "kind": market.kind,
            "variant": params.label,
            "lookback": params.lookback,
            "max_entries_per_day": params.max_entries_per_day,
            "stop_mode": params.stop_mode,
        "cost_bps": params.cost_bps,
            "cost_per_trade": params.cost_per_trade,
        }
        row.update(metrics(trades, bars, market, params))
        rows.append(row)
        if params.label == "published":
            pd.DataFrame([asdict(t) for t in trades]).to_csv(
                out / f"trades_{market.symbol.replace('=', '_')}.csv", index=False
            )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="audit/results")
    parser.add_argument("--cache", default="audit/cache")
    parser.add_argument("--crypto-start", default="2020-01")
    parser.add_argument("--crypto-end", default="2026-11")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.cache)

    variants = [
        Params(label="published"),
        Params(label="stop_adverse_extreme", stop_mode="adverse_extreme"),
        Params(label="stop_none", stop_mode="none"),
        Params(label="lookback20", lookback=20),
        Params(label="lookback100", lookback=100),
        Params(label="no_daily_cap", max_entries_per_day=10_000),
        Params(label="cost5", cost_per_trade=5.0),
        Params(label="cost10", cost_per_trade=10.0),
        Params(label="cost15", cost_per_trade=15.0),
        Params(label="cost41", cost_per_trade=41.0),
        Params(label="cost_5bps", cost_bps=5.0),
        Params(label="cost_20bps", cost_bps=20.0),
    ]

    rows: list[dict] = []
    coverage: list[dict] = []
    for symbol, market in MARKETS.items():
        print(f"== {symbol}")
        bars = (
            binance_30m(symbol, args.crypto_start, args.crypto_end, cache)
            if market.kind == "crypto"
            else yahoo_30m(symbol, cache)
        )
        print(f"   bars={len(bars)} {bars['ts'].iloc[0]} -> {bars['ts'].iloc[-1]}")
        days = bars["ts"].dt.date.nunique()
        coverage.append(
            {
                "symbol": symbol,
                "bars": len(bars),
                "days": days,
                "bars_per_day": len(bars) / days,
                "hours_covered_utc": ",".join(str(h) for h in sorted(bars["ts"].dt.hour.unique())),
                "first_bar": str(bars["ts"].iloc[0]),
                "last_bar": str(bars["ts"].iloc[-1]),
            }
        )
        rows.extend(run_market(market, bars, variants, out))

    frame = pd.DataFrame(rows)
    frame.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(coverage).to_csv(out / "coverage.csv", index=False)
    (out / "assumptions.json").write_text(json.dumps(ASSUMPTIONS, indent=2))
    cols = [
        "symbol", "variant", "trades", "trades_per_day", "win_rate", "avg_trade_gross",
        "avg_trade_net", "total_net", "annual_net", "max_dd", "sharpe", "sortino",
        "calmar", "profit_factor", "stop_hit_rate",
    ]
    print(frame[cols].to_string(index=False))


if __name__ == "__main__":
    main()
