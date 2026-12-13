"""What the costs do to the sized rule.

The sizing rule holds more contracts than the flat rule, so the same per-trade
cost is paid on more contracts. The published baseline is measured with no
fees at all, so a comparison that stops there would flatter the sized rule.

This measures both rules under every scenario in the frozen scenario file,
with the same bars and the same execution otherwise, so the cost effect and the
sizing effect can be told apart.
"""

from __future__ import annotations

import json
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

from onerule import (  # noqa: E402
    BacktestResult,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402
from run_backtest import build_spec  # noqa: E402

from datetime import date  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

RULES = {
    "B no stop, 1 contract": RiskPolicy(stop="none"),
    "C sized: $1,000 budget, 1x ATR(14)": RiskPolicy(
        stop="none",
        size="budget",
        budget_dollars=1000.0,
        atr_multiple=1.0,
        atr_period=14,
        max_contracts=4,
    ),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)
    matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)

    rows = []
    for scenario in matrix.scenarios:
        for label, risk in RULES.items():
            spec = replace(build_spec(scenario.execution), risk=risk)
            state, events = fold(bars, spec)
            result = BacktestResult(spec=spec, bars=bars, events=events, final_state=state)
            trades = result.trades
            dollars = [t.dollars for t in trades]
            fees = sum(t.fees for t in trades)
            contracts = sum(t.contracts for t in trades)
            is_ = [t.dollars for t in trades if IS_W.contains(t.trade_date)]
            oos = [t.dollars for t in trades if OOS_W.contains(t.trade_date)]
            row = {
                "scenario": scenario.name,
                "rule": label,
                "trades": len(trades),
                "contracts": contracts,
                "fees": round(fees, 2),
                "net_dollars": round(sum(dollars), 2),
                "is_dollars": round(sum(is_), 2),
                "oos_dollars": round(sum(oos), 2),
                "avg_dollars": round(sum(dollars) / len(dollars), 2) if dollars else 0.0,
                "win_rate": round(sum(1 for v in dollars if v > 0) / len(dollars), 4) if dollars else 0.0,
            }
            rows.append(row)
            print(
                f"  {scenario.name:28s} {label:34s} n={row['trades']:5d} "
                f"contracts={row['contracts']:6d} fees={row['fees']:10,.0f} "
                f"net={row['net_dollars']:11,.0f} IS={row['is_dollars']:10,.0f} "
                f"OOS={row['oos_dollars']:10,.0f} avg={row['avg_dollars']:8.2f} "
                f"win={row['win_rate']:.3f}"
            )

    (OUT / "costs.json").write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    main()
