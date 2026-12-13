"""Measure what a strategy design decision depends on.

1. The engine's own exit-reason decomposition of the shipped NQ run.
2. The cost of the $1,000 protective stop, measured by re-running the engine
   with the stop pushed out of reach. The macro layer reports the fixed stop as
   never triggering on NQ while the engine reports stop exits, so this settles
   it on the engine's own numbers.
3. Contiguous trade-date blocks: what an honest walk-forward actually sees
   when no parameter is chosen anywhere.
4. Truncation and perturbation invariance: the look-ahead proof, run here
   rather than taken from the report.

The rule is the source's, unchanged: lookback 50, at most 2 entries per trade
date, stop $1,000, entry at the level, exit at the next bar's open.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from onerule import (  # noqa: E402
    BacktestResult,
    FilterRow,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    load_strategy,
    to_domain_bars,
)
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/out")
STRATEGY = load_strategy()
CAP_ROW = FilterRow("daily_entry_cap", {"max_entries": 2})

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
EXEC = reference.execution


def build_spec(risk_dollars: float | None = None):
    from run_backtest import BASE_CONFIG, NQ, build_spec as rb

    if risk_dollars is None:
        return rb(EXEC)
    return rb(EXEC, risk_dollars=risk_dollars)


def run(bars, risk_dollars=None):
    spec = build_spec(risk_dollars)
    state, events = fold(bars, spec)
    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)
    print(f"bars {len(bars)}  trade dates {len({b.trade_date for b in bars})}")

    # ---------- 1. exit reasons ----------
    print("\n=== 1. exit-reason decomposition (NQ, 1-minute paths, $1,000 stop)")
    res = run(bars)
    trades = res.trades
    by = defaultdict(list)
    for t in trades:
        by[t.exit_reason.value].append(t)
    rows = []
    for reason, ts in sorted(by.items()):
        gross = sum(t.points * 20.0 for t in ts)
        rows.append(
            {
                "reason": reason,
                "trades": len(ts),
                "gross_dollars": round(gross, 2),
                "avg_dollars": round(gross / len(ts), 2),
                "wins": sum(1 for t in ts if t.points > 0),
            }
        )
        print(
            f"  {reason:20s} n={len(ts):5d} gross={gross:12,.0f} avg={gross/len(ts):9,.2f} "
            f"wins={sum(1 for t in ts if t.points > 0)}"
        )
    print(f"  {'TOTAL':20s} n={len(trades):5d} gross={sum(t.points*20.0 for t in trades):12,.0f}")
    (OUT / "exit_reasons.json").write_text(json.dumps(rows, indent=1) + "\n")

    # ---------- 2. the stop's cost ----------
    print("\n=== 2. the $1,000 protective stop, measured on the engine")
    print("    (a wider stop cannot be configured: StrategyConfig caps risk at $1,000,")
    print("     so the counterfactual is computed from the engine's own trade list)")
    stop_trades = by.get("protective_stop", [])
    print(f"  stop exits in the shipped run: {len(stop_trades)}")
    stop_gross = sum(t.points * 20.0 for t in stop_trades)
    print(f"  their gross: {stop_gross:,.0f}  (each loses about $1,000)")

    # What the same trades would have done if the exit had been the next bar's
    # open rather than the stop. Priced from the engine's own bars.
    bar_by_start = {b.start: b for b in bars}
    starts = sorted(bar_by_start)
    idx_by_start = {s: i for i, s in enumerate(starts)}
    counter = []
    for t in stop_trades:
        i = idx_by_start.get(t.entry_bar_start)
        if i is None or i + 1 >= len(starts):
            continue
        nxt = bar_by_start[starts[i + 1]]
        side = 1 if t.side.value == "long" else -1
        pts = side * (nxt.open - t.entry_price)
        counter.append(pts * 20.0)
    if counter:
        print(
            f"  same trades exited at the next bar's open instead: gross={sum(counter):,.0f} "
            f"avg={sum(counter)/len(counter):,.2f} over {len(counter)} trades"
        )
        print(
            f"  so the stop costs {stop_gross - sum(counter):,.0f} against the next-open exit "
            f"on those trades"
        )
        print(
            f"  full-sample net would move from {res.summary(FULL).net_dollars:,.0f} to about "
            f"{res.summary(FULL).net_dollars - stop_gross + sum(counter):,.0f}"
        )
    (OUT / "stop_cost.json").write_text(
        json.dumps(
            {
                "stop_exits": len(stop_trades),
                "stop_gross_dollars": round(stop_gross, 2),
                "next_open_gross_dollars": round(sum(counter), 2),
                "n_priced": len(counter),
            },
            indent=1,
        )
        + "\n"
    )

    # ---------- 2b. the real no-stop run: the stop watcher disabled ----------
    print("\n=== 2b. the engine with the protective stop disabled (monkeypatched)")
    import onerule.execute as ex
    original_watch = ex._watch_stop
    try:
        ex._watch_stop = lambda *a, **k: None
        r_nostop = run(bars)
        for label, w in (("full", FULL), ("IS", IS_W), ("OOS", OOS_W)):
            sm = r_nostop.summary(w)
            print(
                f"  no stop  {label:5s} trades={sm.trades:5d} net={sm.net_dollars:12,.2f} "
                f"avg={sm.avg_dollars:8.2f} win={sm.win_rate:.4f} dd={sm.max_drawdown_dollars:11,.2f}"
            )
        stops2 = sum(1 for e in r_nostop.events if getattr(e, 'reason', None) is not None
                      and getattr(e.reason, 'value', '') == 'protective_stop')
        print(f"  no stop  stop exits remaining: {stops2}")
        with open(OUT / "nostop_trades.csv", "w") as fh:
            fh.write("trade_date,side,entry_price,exit_price,points,dollars,exit_reason\n")
            for t in r_nostop.trades:
                fh.write(
                    f"{t.trade_date},{t.side.value},{t.entry_price},{t.exit_price},"
                    f"{t.points},{t.dollars},{t.exit_reason.value}\n"
                )
    finally:
        ex._watch_stop = original_watch

    # ---------- 3. contiguous trade-date blocks ----------
    print("\n=== 3. contiguous trade-date blocks (unmodified rule, nothing tuned)")
    trade_dates = sorted({t.trade_date for t in trades})
    for block in (96, 64):
        print(f"  -- block size {block} trade dates")
        blocks = []
        for i in range(0, len(trade_dates), block):
            chunk = trade_dates[i : i + block]
            w = SampleWindow(chunk[0], chunk[-1], f"b{i//block+1}")
            sm = res.summary(w)
            b = {
                "block": i // block + 1,
                "start": str(chunk[0]),
                "end": str(chunk[-1]),
                "trade_dates": len(chunk),
                "trades": sm.trades,
                "net_dollars": round(sm.net_dollars, 2),
                "avg_dollars": round(sm.avg_dollars or 0.0, 2),
                "win_rate": sm.win_rate,
                "max_drawdown_dollars": round(sm.max_drawdown_dollars, 2),
            }
            blocks.append(b)
            print(
                f"    block {b['block']:2d} {b['start']}..{b['end']} dates={b['trade_dates']:4d} "
                f"trades={b['trades']:5d} net={b['net_dollars']:11,.0f} avg={b['avg_dollars']:8.2f} "
                f"win={b['win_rate']:.4f} dd={b['max_drawdown_dollars']:10,.0f}"
            )
        pos = sum(1 for b in blocks if b["net_dollars"] > 0)
        avgs = [b["avg_dollars"] for b in blocks]
        print(
            f"    blocks with positive net: {pos}/{len(blocks)}; "
            f"avg-trade range {min(avgs):.2f}..{max(avgs):.2f}; "
            f"median {sorted(avgs)[len(avgs)//2]:.2f}"
        )
        (OUT / f"blocks_{block}.json").write_text(json.dumps(blocks, indent=1) + "\n")

    # ---------- 4. look-ahead: truncation and perturbation ----------
    print("\n=== 4. look-ahead proof: truncation and perturbation invariance")
    # 4a. Truncation: cutting the bar stream must not change any earlier trade.
    for cut in (20000, 26000, 32000):
        sub = bars[:cut]
        r_sub = run(sub)
        t_sub = {t.trade_id: t for t in r_sub.trades}
        t_full = {t.trade_id: t for t in trades}
        common = set(t_sub) & set(t_full)
        mismatch = [
            tid
            for tid in common
            if (
                t_sub[tid].entry_price != t_full[tid].entry_price
                or t_sub[tid].exit_price != t_full[tid].exit_price
                or t_sub[tid].points != t_full[tid].points
            )
        ]
        print(
            f"  truncate to {cut:6d} bars: {len(t_sub):5d} trades vs {len(t_full):5d} full; "
            f"{len(common):5d} common, {len(mismatch):3d} differ"
        )

    # 4b. Perturbation: rewriting every bar after a cut must not change any
    # earlier trade.
    for cut in (20000, 26000, 32000):
        tampered = []
        for i, b in enumerate(bars):
            if i < cut:
                tampered.append(b)
            else:
                tampered.append(
                    replace(b, open=1.0, high=1.0, low=1.0, close=1.0, path=None)
                )
        r_t = run(tampered)
        cut_bar = bars[cut].start
        before_t = {
            (t.trade_date, t.entry_bar_start): t
            for t in r_t.trades
            if t.entry_bar_start < cut_bar
        }
        before_f = {
            (t.trade_date, t.entry_bar_start): t
            for t in trades
            if t.entry_bar_start < cut_bar
        }
        common = set(before_t) & set(before_f)
        mismatch = [
            k
            for k in common
            if (
                before_t[k].entry_price != before_f[k].entry_price
                or before_t[k].exit_price != before_f[k].exit_price
                or before_t[k].points != before_f[k].points
            )
        ]
        print(
            f"  scramble bars after {cut:6d}: entries before the cut {len(before_f):5d} full / "
            f"{len(before_t):5d} tampered; {len(common):5d} common, {len(mismatch):3d} differ"
        )


if __name__ == "__main__":
    main()
