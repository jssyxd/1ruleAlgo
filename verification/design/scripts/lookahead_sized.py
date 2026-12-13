"""Look-ahead proof for the sized rule.

The earlier proof only covered entry and exit prices. The sized rule adds a
second channel for the future to leak through: the contract count, which is
computed from the ATR of the bars before the entry. So the invariance check
here covers the size as well as the prices:

  truncation   - cutting the data short must leave every earlier trade, and
                 its size, untouched.
  scrambling   - rewriting every bar after a cut to a flat price must change
                 the tail's trades and leave the earlier ones, size included,
                 untouched.

If either fails, the sizing is reading something from the future.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# The scripts live beside the repositories, not inside one, so the repository
# that holds `onerule` is found from this file: upwards first, then into the
# `research` directory that sits beside them.
_HERE = Path(__file__).resolve().parent
_CANDIDATES: list[Path] = []
for _LEVEL in _HERE.parents:
    _CANDIDATES.append(_LEVEL)
    _CANDIDATES.extend(sorted(_LEVEL.glob("research/*")))
for _CANDIDATE in _CANDIDATES:
    if (_CANDIDATE / "onerule" / "spec.py").exists():
        sys.path.insert(0, str(_CANDIDATE))
        break

from onerule import BacktestResult, fold, load_bars, load_scenarios, to_domain_bars  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402

import onerule.execute as ex  # noqa: E402
from run_backtest import build_spec  # noqa: E402

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
ref = next(r for r in matrix.scenarios if r.name == "reference_no_fees")
bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)

SIZED = RiskPolicy(
    stop="none",
    size="budget",
    budget_dollars=1000.0,
    atr_multiple=1.0,
    atr_period=14,
    max_contracts=8,
)
spec = build_spec(ref.execution)
spec = replace(spec, risk=SIZED)


def run(bs):
    original = ex._watch_stop
    ex._watch_stop = lambda *a, **k: None
    try:
        state, events = fold(bs, spec)
    finally:
        ex._watch_stop = original
    return BacktestResult(spec=spec, bars=bs, events=events, final_state=state)


def key(trade):
    return (trade.trade_date, trade.entry_bar_start)


def fingerprint(trade):
    return (trade.entry_price, trade.exit_price, trade.points, trade.contracts)


full = run(bars).trades
full_map = {key(t): fingerprint(t) for t in full}
print(f"--- sized rule: {len(full)} trades")
print(f"--- contract counts: {sorted({t.contracts for t in full})}")

failures = 0
for cut in (20000, 26000, 32000, 40000):
    sub = run(bars[:cut]).trades
    sub_map = {key(t): fingerprint(t) for t in sub}
    common = set(sub_map) & set(full_map)
    bad = [k for k in common if sub_map[k] != full_map[k]]
    failures += len(bad)
    print(
        f"   truncate {cut:6d}: {len(common):5d} common trades, {len(bad):3d} differ "
        f"(size included)"
    )

for cut in (20000, 26000, 32000, 40000):
    tampered = [
        b if i < cut else replace(b, open=1.0, high=1.0, low=1.0, close=1.0, path=None)
        for i, b in enumerate(bars)
    ]
    cut_bar = bars[min(cut, len(bars) - 1)].start
    after = run(tampered).trades
    tmap = {key(t): fingerprint(t) for t in after if t.entry_bar_start < cut_bar}
    fpre = {key(t): fingerprint(t) for t in full if t.entry_bar_start < cut_bar}
    common = set(tmap) & set(fpre)
    bad = [k for k in common if tmap[k] != fpre[k]]
    failures += len(bad)
    print(
        f"   scramble after {cut:6d}: {len(fpre):5d} earlier entries, {len(common):5d} common, "
        f"{len(bad):3d} differ (size included)"
    )

print(f"\nlook-ahead invariance: {'FAIL' if failures else 'PASS'} ({failures} differences)")
sys.exit(1 if failures else 0)
