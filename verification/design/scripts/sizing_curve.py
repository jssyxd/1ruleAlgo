"""The PnL curve, as an SVG.

Two curves matter: the flat one-contract book and the sized book. They trade
the same 1,301 bars, so the difference between the curves is the sizing and
nothing else. The chart shows cumulative dollars over the full sample with the
2025 out-of-sample year marked, because the sized rule's edge over the flat
one is smaller inside the out-of-sample year than over the whole sample and a
reader should see that.

SVG, not PNG: the report is read as text in a terminal and as a document, and
an SVG stays sharp in both.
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

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/sizing")
OOS_START = date(2025, 1, 1)

RULES = {
    "flat": RiskPolicy(stop="none"),
    "sized": RiskPolicy(
        stop="none",
        size="budget",
        budget_dollars=1000.0,
        atr_multiple=1.0,
        atr_period=14,
        max_contracts=4,
    ),
}


def curve(result):
    equity = 0.0
    points = [(result.trades[0].trade_date, 0.0)]
    for trade in result.trades:
        equity += trade.dollars
        points.append((trade.trade_date, equity))
    return points


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(Path("data/Dataset_NQ_1min_2022_2025.csv")).bars)
    matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
    execution = next(row for row in matrix.scenarios if row.name == "reference_no_fees").execution

    curves = {}
    for label, risk in RULES.items():
        spec = replace(build_spec(execution), risk=risk)
        state, events = fold(bars, spec)
        result = BacktestResult(spec=spec, bars=bars, events=events, final_state=state)
        curves[label] = curve(result)

    width, height = 960, 420
    left, right, top, bottom = 70, 210, 40, 60
    plot_w = width - left - right
    plot_h = height - top - bottom

    all_dates = [p[0] for p in curves["flat"]]
    all_values = [v for points in curves.values() for _, v in points]
    x_min, x_max = all_dates[0], all_dates[-1]
    y_min, y_max = min(all_values + [0.0]), max(all_values + [0.0])
    span = max(y_max - y_min, 1.0)
    y_min -= span * 0.06
    y_max += span * 0.06

    def x_of(day):
        return left + (day - x_min).days / max((x_max - x_min).days, 1) * plot_w

    def y_of(value):
        return top + (y_max - value) / (y_max - y_min) * plot_h

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="DejaVu Sans, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="24" font-size="15" fill="#111111">'
        "NQ 30-minute one rule, one bar: cumulative dollars, flat one contract against the ATR-budget sized book</text>",
    ]

    # out-of-sample year shading
    oos_x = x_of(OOS_START)
    parts.append(
        f'<rect x="{oos_x:.1f}" y="{top}" width="{left + plot_w - oos_x:.1f}" height="{plot_h}" '
        f'fill="#f2f2f2"/>'
    )
    parts.append(
        f'<text x="{oos_x + 8:.1f}" y="{top + 18}" font-size="11" fill="#666666">'
        "2025 out-of-sample</text>"
    )

    # grid and axes
    for value in range(int(y_min // 20000) * 20000, int(y_max) + 20000, 20000):
        if value < y_min or value > y_max:
            continue
        y = y_of(value)
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" '
            f'stroke="#e6e6e6" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="11" fill="#555555" '
            f'text-anchor="end">{value:,.0f}</text>'
        )
    y_zero = y_of(0.0)
    parts.append(
        f'<line x1="{left}" y1="{y_zero:.1f}" x2="{left + plot_w}" y2="{y_zero:.1f}" '
        f'stroke="#999999" stroke-width="1.2"/>'
    )
    for year in (2023, 2024, 2025):
        day = date(year, 1, 1)
        if day < x_min or day > x_max:
            continue
        x = x_of(day)
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" '
            f'stroke="#dcdcdc" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top + plot_h + 22}" font-size="11" fill="#555555" '
            f'text-anchor="middle">{year}</text>'
        )
    parts.append(
        f'<text x="{left - 52}" y="{top + plot_h / 2:.1f}" font-size="12" fill="#333333" '
        f'transform="rotate(-90 {left - 52} {top + plot_h / 2:.1f})" text-anchor="middle">'
        "cumulative dollars</text>"
    )

    styles = {"flat": ("#1f77b4", 1.4, "flat, one contract"), "sized": ("#d62728", 1.8, "sized: $1,000 budget, 1x ATR(14)")}
    for label, (colour, width, _) in styles.items():
        points = curves[label]
        path = " ".join(
            ("M" if index == 0 else "L") + f"{x_of(day):.1f},{y_of(value):.1f}"
            for index, (day, value) in enumerate(points)
        )
        parts.append(f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="{width}"/>')

    # legend
    legend_y = top + 40
    for index, (label, (colour, _, text)) in enumerate(styles.items()):
        y = legend_y + index * 22
        parts.append(
            f'<line x1="{left + plot_w + 26}" y1="{y}" x2="{left + plot_w + 62}" y2="{y}" '
            f'stroke="{colour}" stroke-width="2.4"/>'
        )
        parts.append(
            f'<text x="{left + plot_w + 70}" y="{y + 4}" font-size="12" fill="#222222">{text}</text>'
        )

    final_flat = curves["flat"][-1][1]
    final_sized = curves["sized"][-1][1]
    parts.append(
        f'<text x="{left + plot_w + 26}" y="{legend_y + 66}" font-size="12" fill="#222222">'
        f"final: flat {final_flat:,.0f}</text>"
    )
    parts.append(
        f'<text x="{left + plot_w + 26}" y="{legend_y + 88}" font-size="12" fill="#222222">'
        f"final: sized {final_sized:,.0f}</text>"
    )
    parts.append(
        f'<text x="{left + plot_w + 26}" y="{legend_y + 110}" font-size="12" fill="#222222">'
        f"difference {final_sized - final_flat:,.0f}</text>"
    )
    parts.append(
        f'<text x="{left}" y="{height - 16}" font-size="11" fill="#666666">'
        "Same 1,301 trades, same entries and exits, no fees, no slippage. "
        "The difference between the curves is position size alone.</text>"
    )
    parts.append("</svg>")

    path = OUT / "pnl_curve.svg"
    path.write_text("\n".join(parts) + "\n")
    print(f"wrote {path}")
    print(f"  flat final  {final_flat:,.0f}")
    print(f"  sized final {final_sized:,.0f}")
    print(f"  difference  {final_sized - final_flat:,.0f}")

    (OUT / "curve_points.json").write_text(
        json.dumps({label: [[str(day), value] for day, value in points] for label, points in curves.items()}, indent=1)
        + "\n"
    )


if __name__ == "__main__":
    main()
