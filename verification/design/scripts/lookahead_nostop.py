"""Look-ahead proof for both variants: truncation and perturbation invariance.

The perturbation rewrites every bar after a cut to price 1.0 with no minute path,
so the tail's trades must change and the earlier ones must not.
"""
import sys
from dataclasses import replace
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from onerule import BacktestResult, fold, load_bars, load_scenarios, to_domain_bars
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT
import onerule.execute as ex

m = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
ref = next(r for r in m.scenarios if r.name == "reference_no_fees")
from run_backtest import build_spec
bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)
spec = build_spec(ref.execution)


def run(bs, nostop):
    o = ex._watch_stop
    if nostop:
        ex._watch_stop = lambda *a, **k: None
    try:
        st, ev = fold(bs, spec)
    finally:
        ex._watch_stop = o
    return BacktestResult(spec=spec, bars=bs, events=ev, final_state=st)


for nostop in (False, True):
    label = "no stop" if nostop else "with stop"
    full = run(bars, nostop).trades
    fmap = {(t.trade_date, t.entry_bar_start): t for t in full}
    print(f"--- {label}: {len(full)} trades")
    for cut in (20000, 26000, 32000):
        sub = run(bars[:cut], nostop).trades
        smap = {(t.trade_date, t.entry_bar_start): t for t in sub}
        common = set(smap) & set(fmap)
        bad = [k for k in common
               if (smap[k].entry_price, smap[k].exit_price, smap[k].points)
               != (fmap[k].entry_price, fmap[k].exit_price, fmap[k].points)]
        print(f"   truncate {cut:6d}: {len(common):5d} common trades, {len(bad):3d} differ")
    for cut in (20000, 26000, 32000):
        tampered = [b if i < cut else replace(b, open=1.0, high=1.0, low=1.0, close=1.0, path=None)
                    for i, b in enumerate(bars)]
        cut_bar = bars[cut].start
        tmap = {(t.trade_date, t.entry_bar_start): t
                for t in run(tampered, nostop).trades if t.entry_bar_start < cut_bar}
        fpre = {(t.trade_date, t.entry_bar_start): t for t in full if t.entry_bar_start < cut_bar}
        common = set(tmap) & set(fpre)
        bad = [k for k in common
               if (tmap[k].entry_price, tmap[k].exit_price, tmap[k].points)
               != (fpre[k].entry_price, fpre[k].exit_price, fpre[k].points)]
        print(f"   scramble after {cut:6d}: {len(fpre):5d} earlier entries, {len(common):5d} common, {len(bad):3d} differ")
