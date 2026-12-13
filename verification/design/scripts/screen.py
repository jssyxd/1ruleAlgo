"""Instrument screen: gross edge per trade against the cost of a round trip.

Every instrument's edge is measured in its own points, then converted with that
instrument's own contract multiplier, and the round trip is priced with that
instrument's own published cost. The point of the screen is the ratio: how much
of the gross edge survives the cost, which is what decides whether the
instrument is tradable at all.

The stop is off for this measurement, because the screen is about the rule's
gross edge and the stop's cost is a separate question measured on the engine.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from onerule.macro import MacroSpec, lake_bars, run_macro  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/design/screen")
LAKE = Path("data/datalake")

# symbol, relative path, dollars per point, and the round-trip cost to charge.
# Costs are the venue's own published schedule, in dollars per round trip:
# crypto perps 0.02% maker / 0.05% taker on notional, priced at the fill;
# index CFDs and ETFs are quoted per contract in the venue matrix, so the
# per-contract schedule is used for them.
# cost per round trip, in dollars, each instrument's own schedule
SPECS = [
    ("NQ", "vendor-csv", 20.0, "CME future, $2.10 per side = $4.20", 4.20),
    ("BTCUSDT", "crypto_perp/30m/BTCUSDT.parquet", 1.0, "perp taker 0.05% per side on notional", "pct"),
    ("ETHUSDT", "crypto_perp/30m/ETHUSDT.parquet", 1.0, "perp taker 0.05% per side on notional", "pct"),
    ("SOLUSDT", "crypto_perp/30m/SOLUSDT.parquet", 1.0, "perp taker 0.05% per side on notional", "pct"),
    ("BNBUSDT", "crypto_perp/30m/BNBUSDT.parquet", 1.0, "perp taker 0.05% per side on notional", "pct"),
    ("SPY", "us_etf/30m/SPY.parquet", 100.0, "ETF, $0.005 per share x 100 x 2 sides", 1.00),
    ("QQQ", "us_etf/30m/QQQ.parquet", 100.0, "ETF, $0.005 per share x 100 x 2 sides", 1.00),
    ("MDY", "us_etf/30m/MDY.parquet", 100.0, "ETF, $0.005 per share x 100 x 2 sides", 1.00),
    ("US500", "us_index_cfd/30m/US500.parquet", 5.0, "index CFD, $2.10 per side = $4.20", 4.20),
    ("USTEC", "us_index_cfd/30m/USTEC.parquet", 20.0, "index CFD (NDX proxy), $2.10 per side = $4.20", 4.20),
    ("US30", "us_index_cfd/30m/US30.parquet", 5.0, "index CFD, $2.10 per side = $4.20", 4.20),
    ("QQQUSDT", "perp_proxy/30m/binance_futures_QQQUSDT.parquet", 1.0, "perp proxy, taker 0.05% per side on notional", "pct"),
    ("SPYUSDT", "perp_proxy/30m/binance_futures_SPYUSDT.parquet", 1.0, "perp proxy, taker 0.05% per side on notional", "pct"),
    ("NDX100USDT", "perp_proxy/30m/bitget_futures_NDX100USDT.parquet", 1.0, "perp proxy, taker 0.05% per side on notional", "pct"),
    ("SP500USDT", "perp_proxy/30m/bitget_futures_SP500USDT.parquet", 1.0, "perp proxy, taker 0.05% per side on notional", "pct"),
]

# percentage cost per round trip, charged on notional at the fill price
PCT_ROUND_TRIP = 0.0005 + 0.0005  # taker + taker, one entry and one exit


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for symbol, rel, mult, note, fixed_cost in SPECS:
        if rel == "vendor-csv":
            from macro_ablation import nq_bars

            bars = nq_bars()
        else:
            path = LAKE / rel
            if not path.exists():
                print(f"missing {path}")
                continue
            bars = lake_bars(str(path), symbol)

        spec = MacroSpec(
            lookback=50,
            stop="none",
            regime="none",
            session="all",
            multiplier=mult,
        )
        r = run_macro(bars, spec)
        if r.trades == 0:
            continue
        avg_points = float(r.pnl.mean())
        # in-sample / out-of-sample on the same 2025-01-01 boundary the
        # ablation uses, so the instrument ranking is a stability ranking
        from macro_ablation import split as ab_split

        ins, oos = ab_split(bars, r)

        # The dollar cost of a round trip at the instrument's own price.
        # Notional is the fill price times the multiplier; the macro layer's pnl is
        # already in dollars, so the cost per trade is the fraction times notional.
        price = float(bars.close.mean())
        notional = price * mult
        if fixed_cost == "pct":
            cost_per_trade = PCT_ROUND_TRIP * notional
            cost_note = f"{note} (${notional:,.0f} notional)"
        else:
            cost_per_trade = float(fixed_cost)
            cost_note = f"{note} (fixed)"

        row = {
            "symbol": symbol,
            "is_net": round(float(ins["net_points"]), 2),
            "oos_net": round(float(oos["net_points"]), 2),
            "is_sharpe": ins["sharpe"],
            "oos_sharpe": oos["sharpe"],
            "bars": len(bars),
            "trades": r.trades,
            "avg_gross_dollars": round(avg_points, 4),
            "win_rate": round(float((r.pnl > 0).mean()), 4),
            "profit_factor": round(r.profit_factor, 4),
            "notional_estimate": round(notional, 2),
            "round_trip_cost_dollars": round(cost_per_trade, 4),
            "cost_note": cost_note,
            "edge_after_cost_dollars": round(avg_points - cost_per_trade, 4),
            "survival_ratio": (
                round((avg_points - cost_per_trade) / avg_points, 4) if avg_points > 0 else None
            ),
            "break_even_cost_per_side": round(avg_points / 2.0, 4),
            "cost_covers_break_even": bool(cost_per_trade <= avg_points / 2.0),
        }
        rows.append(row)
        surv = row["survival_ratio"]
        print(
            f"  {symbol:11s} trades={r.trades:6d} avg_gross=${avg_points:9,.3f} "
            f"cost=${cost_per_trade:8,.3f} after=${row['edge_after_cost_dollars']:9,.3f} "
            f"BE_side=${row['break_even_cost_per_side']:9,.3f} "
            f"IS_sh={row['is_sharpe']:7.3f} OOS_sh={row['oos_sharpe']:7.3f} win={row['win_rate']:.4f}"
        )

    rows.sort(key=lambda r: -(r["edge_after_cost_dollars"] or -1e9))
    (OUT / "instrument_screen.json").write_text(json.dumps(rows, indent=1) + "\n")
    print("\n=== ranked by edge after a round trip of cost")
    for r in rows:
        print(
            f"  {r['symbol']:11s} after-cost ${r['edge_after_cost_dollars']:9,.3f}/trade "
            f"survival {r['survival_ratio'] if r['survival_ratio'] is not None else float('nan'):7.3f} "
            f"BE/side ${r['break_even_cost_per_side']:9,.3f} "
            f"IS_sh {r['is_sharpe']:7.3f} OOS_sh {r['oos_sharpe']:7.3f}  {r['cost_note']}"
        )


if __name__ == "__main__":
    main()
