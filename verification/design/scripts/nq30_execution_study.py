"""30-minute OHLCV execution study for the NQ One Rule, One Bar rule.

Answers four questions on the NQ 30m bars rebuilt from the 1-minute vendor file
(research/numerai-1ruleAlgo/data/nq_30min.parquet, 2022-12-27..2025-12-11):

1. The baseline rule (stop entry at the 50-bar extreme, $1,000 = 50-point stop,
   exit next bar open) under the two bar-only stop assumptions:
   `close_confirmed` and `adverse` (adverse-first, the 30m no-path convention).
2. What changes if the exit is a resting maker limit at the entry-bar close
   (+k ticks for a long, -k for a short) instead of a market order: fill rate,
   carry past the next bar, and the trades whose position is still open when a
   fresh breakout condition appears.
3. Count of the exit bar (the bar after entry) that itself meets a breakout
   condition; the frozen rule forbids an entry in that bar.
4. Stop-as-percent-of-margin is arithmetic on the external margin figure; the
   script prints the formula and the current CME exchange initial margin inputs.

Run from the workspace root:
    python3 verification/design/scripts/nq30_execution_study.py
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "research" / "numerai-1ruleAlgo" / "data" / "nq_30min.parquet"
OUT = ROOT / "verification" / "design" / "output" / "nq30_execution_study.json"

TICK = 0.25
MULT = 20.0
LOOKBACK = 50
CAP = 2
STOP_POINTS = 1000.0 / MULT


class Study:
    def __init__(self) -> None:
        df = pd.read_parquet(DATA).reset_index()
        df["ts"] = pd.to_datetime(df["end"], utc=True)
        df = df.sort_values("ts").reset_index(drop=True)
        self.high = df["high"].to_numpy(float)
        self.low = df["low"].to_numpy(float)
        self.open = df["open"].to_numpy(float)
        self.close = df["close"].to_numpy(float)
        self.td = df["trade_date"].astype(str).to_numpy()
        self.seg = df["segment"].to_numpy()
        end = pd.to_datetime(df["end"])
        # CME regular close 16:00 CT = 17:00 ET: no entry in a bar ending at/after it.
        self.blocked_end = ((end.dt.hour * 60 + end.dt.minute) >= 17 * 60).to_numpy()
        self.n = len(df)
        self.first, self.last = str(df.ts.iloc[0]), str(df.ts.iloc[-1])

    def levels(self, i: int):
        if i < LOOKBACK or self.seg[i - LOOKBACK] != self.seg[i]:
            return None
        return self.high[i - LOOKBACK:i].max(), self.low[i - LOOKBACK:i].min()

    def signal(self, i: int) -> bool:
        lv = self.levels(i)
        return lv is not None and (self.high[i] >= lv[0] or self.low[i] <= lv[1])

    def simulate(self, stop_mode: str, limit_k: int | None = None) -> pd.DataFrame:
        trades = []
        per_day: dict[str, int] = {}
        i = 0
        block: set[int] = set()
        while i < self.n - 1:
            lv = self.levels(i)
            if lv is None or per_day.get(self.td[i], 0) >= CAP or self.blocked_end[i] or i in block:
                i += 1
                continue
            hh, ll = lv
            lh = self.high[i] >= hh
            sh = self.low[i] <= ll
            if (lh and sh) or not (lh or sh):
                i += 1
                continue
            long = lh
            entry = max(self.open[i], hh) if long else min(self.open[i], ll)
            stop = entry - STOP_POINTS if long else entry + STOP_POINTS
            if stop_mode == "adverse":
                stop_hit = (self.low[i] <= stop) if long else (self.high[i] >= stop)
            elif stop_mode == "close_confirmed":
                stop_hit = ((self.low[i] <= stop and self.close[i] <= stop) if long
                            else (self.high[i] >= stop and self.close[i] >= stop))
            else:
                stop_hit = False
            exit_i, exit_px, how = i, stop, "stop"
            if not stop_hit:
                if limit_k is None:
                    if i + 1 < self.n and self.td[i + 1] == self.td[i]:
                        exit_i, exit_px, how = i + 1, self.open[i + 1], "next_open"
                    else:
                        exit_i, exit_px, how = i, self.close[i], "session"
                else:
                    exit_i = None
                    for j in range(i + 1, self.n):
                        if self.td[j] != self.td[i]:
                            exit_px, exit_i, how = self.close[j - 1], j - 1, "session"
                            break
                        limit = self.close[i] + limit_k * TICK if long else self.close[i] - limit_k * TICK
                        if long:
                            if self.open[j] >= limit:
                                exit_px, exit_i, how = self.open[j], j, "limit_open"
                                break
                            stopped = self.low[j] <= stop if stop_mode == "adverse" else (
                                self.low[j] <= stop and self.close[j] <= stop)
                            if stopped:
                                exit_px, exit_i, how = stop, j, "stop_later"
                                break
                            if self.high[j] >= limit:
                                exit_px, exit_i, how = limit, j, "limit"
                                break
                        else:
                            if self.open[j] <= limit:
                                exit_px, exit_i, how = self.open[j], j, "limit_open"
                                break
                            stopped = self.high[j] >= stop if stop_mode == "adverse" else (
                                self.high[j] >= stop and self.close[j] >= stop)
                            if stopped:
                                exit_px, exit_i, how = stop, j, "stop_later"
                                break
                            if self.low[j] <= limit:
                                exit_px, exit_i, how = limit, j, "limit"
                                break
                    if exit_i is None:
                        exit_px, exit_i, how = self.close[-1], self.n - 1, "eod"
            pts = (exit_px - entry) if long else (entry - exit_px)
            trades.append({"i": i, "exit_i": exit_i, "how": how, "long": long,
                           "entry": entry, "exit": exit_px, "pts": pts,
                           "stop": stop_hit})
            per_day[self.td[i]] = per_day.get(self.td[i], 0) + 1
            block = {exit_i}
            i += 1
        return pd.DataFrame(trades)


def summary(tr: pd.DataFrame) -> dict:
    return {"n": int(len(tr)), "win": round(float((tr.pts > 0).mean()), 4),
            "avg_dollars": round(float(tr.pts.mean() * MULT), 2),
            "total_dollars": round(float(tr.pts.sum() * MULT), 2)}


def main() -> None:
    s = Study()
    out: dict = {"data": str(DATA.relative_to(ROOT)), "bars": s.n,
                 "first": s.first, "last": s.last,
                 "tick": TICK, "multiplier": MULT, "stop_points": STOP_POINTS}

    baselines = {}
    for mode in ("none", "close_confirmed", "adverse"):
        tr = s.simulate(mode)
        d = summary(tr)
        # exit-bar signal count: the bar after the entry bar also meets the breakout condition
        exit_sig = 0
        for r in tr.itertuples():
            if r.exit_i == r.i + 1 and s.signal(int(r.exit_i)):
                exit_sig += 1
        d["exit_bar_breakout_signal"] = int(exit_sig)
        baselines[mode] = d
    out["baseline"] = baselines

    limits = {}
    for mode in ("close_confirmed", "adverse"):
        for k in (0, 1, 2):
            tr = s.simulate(mode, k)
            ns = tr[tr.how != "stop"]
            next_bar = ns[ns.exit_i == ns.i + 1]
            later = ns[ns.exit_i > ns.i + 1]
            carry = tr[tr.exit_i > tr.i + 1]
            carry_sig = 0
            for r in carry.itertuples():
                if any(s.signal(j) for j in range(int(r.i) + 1, int(r.exit_i) + 1)):
                    carry_sig += 1
            limit_filled_next = ns[(ns.how.isin(["limit", "limit_open"])) & (ns.exit_i == ns.i + 1)]
            exited_next = tr[tr.exit_i == tr.i + 1]
            limits[f"{mode}_k{k}"] = {
                **summary(tr),
                "entry_bar_stop": int((tr.how == "stop").sum()),
                "non_stop": int(len(ns)),
                "limit_filled_on_next_bar": int(len(limit_filled_next)),
                "filled_at_next_open": int(((ns.how == "limit_open") & (ns.exit_i == ns.i + 1)).sum()),
                "filled_intrabar_limit": int(((ns.how == "limit") & (ns.exit_i == ns.i + 1)).sum()),
                "exited_on_next_bar": int(len(exited_next)),
                "stop_later": int((tr.how == "stop_later").sum()),
                "held_past_next_bar": int(len(later)),
                "carried_past_next_bar_with_signal": int(carry_sig),
                "how": {k2: int(v) for k2, v in tr.how.value_counts().items()},
            }
    out["limit_exit"] = limits

    # Margin arithmetic: $1,000 stop vs external CME exchange initial margin (2026-12-14).
    margin = {
        "exchange_initial_long_non_hrp": 42114.00,
        "exchange_initial_short_non_hrp": 39719.00,
        "exchange_initial_long_hrp": 46325.40,
        "exchange_initial_short_hrp": 43690.90,
        "source": "goldencapitalpartners.com/futures-margin/nq (cached 2026-12-14 11:00 UTC)",
    }
    out["stop_pct_of_margin"] = {k: round(1000.0 / v * 100.0, 3) for k, v in margin.items() if isinstance(v, float)}

    OUT.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
