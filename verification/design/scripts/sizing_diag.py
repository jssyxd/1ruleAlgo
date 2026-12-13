"""Why the sized rule makes money, and what it would take to break it.

Three questions the sizing measurement has to answer before it can be
recommended:

1. Is the gain from the volatility scaling, or would simply holding more
   contracts do the same? The fixed-count rows answer that: if a flat two
   contracts matches the sized rule, the scaling adds nothing.

2. The sized rule holds more contracts where the ATR is low. That only pays
   if the edge per unit of risk is better in those regimes. So the edge-to-loss
   ratio is measured by ATR regime, in sample and out of sample separately. If
   it only holds in sample, the gain is a fitted regime, and the rule should
   not be recommended on it.

3. Is the result knife-edge in the ATR period and multiple? The sensitivity
   table is a diagnostic, not a search: the pre-registered configuration is
   budget $1,000, ATR(14), one ATR, and it is reported whatever it does.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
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

import numpy as np  # noqa: E402
from onerule import SampleWindow, fold, load_bars, load_scenarios, to_domain_bars  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing-diag")

IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
EXEC = next(row for row in matrix.scenarios if row.name == "reference_no_fees").execution


def build_spec(risk: RiskPolicy):
    from run_backtest import build_spec as rb

    return replace(rb(EXEC), risk=risk)


def run(bars, risk: RiskPolicy):
    spec = build_spec(risk)
    state, events = fold(bars, spec)
    from onerule import BacktestResult

    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(DATA).bars)

    print("=== 1. flat size against volatility size")
    rows = []
    variants = [
        ("B   no stop, 1 contract", RiskPolicy(stop="none")),
        ("B2  no stop, 2 contracts", RiskPolicy(stop="none", fixed_contracts=2)),
        ("B3  no stop, 3 contracts", RiskPolicy(stop="none", fixed_contracts=3)),
        (
            "C   sized: $1,000 budget, 1x ATR(14)",
            RiskPolicy(stop="none", size="budget", budget_dollars=1000.0, atr_multiple=1.0, atr_period=14, max_contracts=8),
        ),
        (
            "C2  sized: $2,000 budget, 1x ATR(14)",
            RiskPolicy(stop="none", size="budget", budget_dollars=2000.0, atr_multiple=1.0, atr_period=14, max_contracts=8),
        ),
    ]
    results = {}
    for label, risk in variants:
        result = run(bars, risk)
        results[label] = result
        trades = result.trades
        dollars = [t.dollars for t in trades]
        mean = sum(dollars) / len(dollars)
        variance = sum((v - mean) ** 2 for v in dollars) / (len(dollars) - 1)
        sharpe = mean / (variance**0.5) if variance > 0 else 0.0
        equity = 0.0
        peak = 0.0
        drawdown = 0.0
        for value in dollars:
            equity += value
            peak = max(peak, equity)
            drawdown = min(drawdown, equity - peak)
        row = {
            "rule": label,
            "trades": len(trades),
            "net_dollars": round(sum(dollars), 2),
            "avg_dollars": round(mean, 2),
            "sharpe": round(sharpe, 4),
            "max_drawdown_dollars": round(drawdown, 2),
            "win_rate": round(sum(1 for t in trades if t.dollars > 0) / len(trades), 4),
        }
        rows.append(row)
        print(
            f"  {label:36s} trades={row['trades']:5d} net={row['net_dollars']:11,.0f} "
            f"avg={row['avg_dollars']:8.2f} sharpe={row['sharpe']:7.4f} "
            f"DD={row['max_drawdown_dollars']:10,.0f} win={row['win_rate']:.3f}"
        )

    print("\n=== 2. edge per unit of risk, by ATR regime, in sample and out of sample")
    sized = results["C   sized: $1,000 budget, 1x ATR(14)"]
    atr_by_bar = {}
    from onerule.domain import EntryFilled

    for event in sized.events:
        if isinstance(event, EntryFilled):
            atr_by_bar[event.bar_start] = event.atr_points
    flat = results["B   no stop, 1 contract"]
    rows_atr = []
    for trade, base in zip(sized.trades, flat.trades):
        atr = atr_by_bar.get(trade.entry_bar_start)
        if atr is None:
            continue
        rows_atr.append((atr, base.points, IS_W.contains(base.trade_date)))
    quantiles = np.quantile([r[0] for r in rows_atr], [0, 0.2, 0.4, 0.6, 0.8, 1.0])
    print("  ATR14 quintile | IS n | IS edge pts | IS loss pts | IS edge/|loss| | OOS n | OOS edge pts | OOS loss pts | OOS edge/|loss|")
    regime_rows = []
    for index in range(5):
        low, high = quantiles[index], quantiles[index + 1]
        bucket = [
            r for r in rows_atr if (low <= r[0] < high) or (index == 4 and r[0] >= high)
        ]
        cells = []
        for is_flag in (True, False):
            side = [r for r in bucket if r[2] is is_flag]
            if not side:
                cells.append((0, 0.0, 0.0, 0.0))
                continue
            edge = sum(r[1] for r in side) / len(side)
            losses = [r[1] for r in side if r[1] < 0]
            loss = abs(sum(losses) / len(losses)) if losses else 0.0
            cells.append((len(side), edge, loss, edge / loss if loss else 0.0))
        (n_is, edge_is, loss_is, ratio_is), (n_oos, edge_oos, loss_oos, ratio_oos) = cells
        regime_rows.append(
            {
                "quintile": index + 1,
                "atr_low": round(float(low), 2),
                "atr_high": round(float(high), 2),
                "is_n": n_is,
                "is_edge_points": round(edge_is, 3),
                "is_loss_points": round(loss_is, 3),
                "is_ratio": round(ratio_is, 4),
                "oos_n": n_oos,
                "oos_edge_points": round(edge_oos, 3),
                "oos_loss_points": round(loss_oos, 3),
                "oos_ratio": round(ratio_oos, 4),
            }
        )
        print(
            f"  Q{index + 1} [{low:6.1f},{high:6.1f}) | {n_is:4d} | {edge_is:11.2f} | "
            f"{loss_is:10.2f} | {ratio_is:13.3f} | {n_oos:4d} | {edge_oos:11.2f} | "
            f"{loss_oos:10.2f} | {ratio_oos:13.3f}"
        )

    print("\n=== 3. sensitivity of the sizing rule to its own parameters")
    print("    a diagnostic, not a search: the pre-registered row is marked")
    sensitivity = []
    for period in (10, 14, 20):
        for multiple in (0.5, 1.0, 2.0):
            risk = RiskPolicy(
                stop="none",
                size="budget",
                budget_dollars=1000.0,
                atr_multiple=multiple,
                atr_period=period,
                max_contracts=8,
            )
            result = run(bars, risk)
            trades = result.trades
            dollars = [t.dollars for t in trades]
            mean = sum(dollars) / len(dollars)
            variance = sum((v - mean) ** 2 for v in dollars) / (len(dollars) - 1)
            sharpe = mean / (variance**0.5) if variance > 0 else 0.0
            equity = 0.0
            peak = 0.0
            drawdown = 0.0
            for value in dollars:
                equity += value
                peak = max(peak, equity)
                drawdown = min(drawdown, equity - peak)
            marked = " <- pre-registered" if (period == 14 and multiple == 1.0) else ""
            row = {
                "atr_period": period,
                "atr_multiple": multiple,
                "net_dollars": round(sum(dollars), 2),
                "sharpe": round(sharpe, 4),
                "max_drawdown_dollars": round(drawdown, 2),
            }
            sensitivity.append(row)
            print(
                f"  ATR({period:2d}) x {multiple:3.1f}: net={row['net_dollars']:11,.0f} "
                f"sharpe={row['sharpe']:7.4f} DD={row['max_drawdown_dollars']:10,.0f}{marked}"
            )

    (OUT / "diagnostics.json").write_text(
        json.dumps(
            {"rules": rows, "regimes": regime_rows, "sensitivity": sensitivity}, indent=1
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
