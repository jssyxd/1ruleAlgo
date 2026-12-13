"""Claim 1.17: the NQ one-bar hold with and without the $1,000 stop.

macro_hold.py prices the rule with multiplier 1, so its dollar stop becomes a
1,000-point stop on a 20,000-point index and never binds. The engine prices NQ
with multiplier 20, where $1,000 is 50 points, and that is where the loss comes
from. This script prices both readings:

* the macro layer in points with a 50-point stop, which is the NQ $1,000 stop,
* the macro layer in dollars with multiplier 20 and the $1,000 stop, which is
  the engine's own configuration.
"""

from __future__ import annotations

import sys
from dataclasses import replace

sys.path.insert(0, ".")

from macro_ablation import nq_bars
from onerule.macro import MacroSpec, run_macro

BASE = MacroSpec(lookback=50, stop="none", regime="none", session="all", multiplier=1.0)


def main() -> None:
    bars = nq_bars()

    no_stop = run_macro(bars, BASE)
    print(
        f"no stop, points (multiplier 1): trades={no_stop.trades} "
        f"net_points={no_stop.net_dollars:.2f}"
    )

    stop_50_points = run_macro(
        bars, replace(BASE, stop="points", risk_dollars=50.0, multiplier=1.0)
    )
    print(
        f"a 50-point stop (the NQ $1,000 stop), points (multiplier 1): "
        f"trades={stop_50_points.trades} net_points={stop_50_points.net_dollars:.2f}"
    )

    dollars = run_macro(
        bars, replace(BASE, stop="points", risk_dollars=1000.0, multiplier=20.0)
    )
    print(
        f"the $1,000 stop, dollars (multiplier 20, the engine's contract): "
        f"trades={dollars.trades} net_dollars={dollars.net_dollars:.2f}"
    )

    dollars_no_stop = run_macro(bars, replace(BASE, multiplier=20.0))
    print(
        f"no stop, dollars (multiplier 20): trades={dollars_no_stop.trades} "
        f"net_dollars={dollars_no_stop.net_dollars:.2f} "
        f"(= {dollars_no_stop.net_dollars/20.0:.2f} points)"
    )


if __name__ == "__main__":
    main()
