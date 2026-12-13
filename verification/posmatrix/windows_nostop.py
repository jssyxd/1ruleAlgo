"""Compute in-sample (2023+2024) and out-of-sample (2025) splits for every matrix
cell that produced a positive net result.

Runs the repository's own engine on the same NQ data and the same frozen inputs.
Nothing here is chosen from the results: the window boundaries are the pre-registered
calendar years already used by run_backtest.py, and the IS window is the union of the
two years used as the choice window by optimize_orders.py.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from onerule import (  # noqa: E402
    BacktestResult,
    ContractSpec,
    FilterRow,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    StrategyConfig,
    audit_log,
    fold,
    load_bars,
    load_scenarios,
    load_strategy,
    load_venues,
    KNOWN_FILTERS,
    run_matrix,
    to_domain_bars,
)
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT, venue_rows  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/posmatrix")
NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)

STRATEGY = load_strategy()
BASE_CONFIG = dict(
    lookback=STRATEGY.config.lookback,
    max_entries_per_trade_date=STRATEGY.config.max_entries_per_trade_date,
    risk_dollars=STRATEGY.config.risk_dollars,
    both_sides=STRATEGY.config.both_sides,
    allow_entry_in_exit_bar=STRATEGY.config.allow_entry_in_exit_bar,
)
CAP_ROW = FilterRow("daily_entry_cap", {"max_entries": 2})

WINDOWS = {
    "full": SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full"),
    "IS_2023_2024": SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023+2024"),
    "OOS_2025": SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025"),
    "2023": SampleWindow(date(2022, 12, 27), date(2023, 12, 31), "2023"),
    "2024": SampleWindow(date(2024, 1, 1), date(2024, 12, 31), "2024"),
}


def _no_stop(spec):
    import onerule.execute as ex
    ex._watch_stop = lambda *a, **k: None
    return spec


def build_spec(execution, filters=None, **overrides) -> RunSpec:
    config = {**BASE_CONFIG, **overrides}
    return RunSpec(
        config=StrategyConfig(**config),
        contract=NQ,
        execution=execution,
        calendar=SessionCalendar(),
        bar_seconds=STRATEGY.bar_seconds,
        samples=tuple(WINDOWS.values()),
        filters=filters or (CAP_ROW,),
    )


def row_for(result, window):
    r = result.summary(window).as_row()
    return {
        "trades": r["trades"],
        "net_dollars": r["net_dollars"],
        "avg_dollars": r["avg_dollars"],
        "win_rate": r["win_rate"],
        "max_drawdown_dollars": r["max_drawdown_dollars"],
        "profit_factor": r["profit_factor"],
        "maker_fills": r.get("maker_fills"),
        "taker_fills": r.get("taker_fills"),
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    import onerule.execute as ex
    original = ex._watch_stop
    ex._watch_stop = lambda *a, **k: None   # the $1,000 stop disabled for this screen
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)

    matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS)
    reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
    scen_results = run_matrix(bars, build_spec(reference.execution), matrix)

    venues = load_venues()
    venue_matrix = matrix.__class__(
        contract_symbol=matrix.contract_symbol,
        contract_multiplier=matrix.contract_multiplier,
        contract_tick=matrix.contract_tick,
        scenarios=venue_rows(venues),
        fingerprint=venues.fingerprint,
    )
    venue_results = run_matrix(bars, build_spec(reference.execution), venue_matrix)

    out = {"scenarios": {}, "venues": {}}
    for name, result in scen_results.items():
        out["scenarios"][name] = {
            "violations": len(list(audit_log(result.events, result.spec))),
            **{w: row_for(result, win) for w, win in WINDOWS.items()},
        }
    for name, result in venue_results.items():
        out["venues"][name] = {
            "violations": len(list(audit_log(result.events, result.spec))),
            **{w: row_for(result, win) for w, win in WINDOWS.items()},
        }

    ex._watch_stop = original
    (OUT / "windows.json").write_text(json.dumps(out, indent=1) + "\n")

    print("=== positive cells (net > 0 in any window) ===")
    for group in ("scenarios", "venues"):
        for name, row in out[group].items():
            if any(row[w]["net_dollars"] > 0 for w in WINDOWS):
                full = row["full"]
                is_ = row["IS_2023_2024"]
                oos = row["OOS_2025"]
                print(
                    f"{group[:3]} {name:42s} full {full['net_dollars']:>12,.0f} "
                    f"IS {is_['net_dollars']:>12,.0f} ({is_['trades']:5d}) "
                    f"OOS {oos['net_dollars']:>11,.0f} ({oos['trades']:5d}) "
                    f"avg_full {full['avg_dollars']:>8.2f} win {full['win_rate']:.4f}"
                )

    print()
    print("=== all scenario cells, full + IS + OOS ===")
    for name, row in out["scenarios"].items():
        print(
            f"{name:34s} full {row['full']['net_dollars']:>12,.0f} "
            f"IS {row['IS_2023_2024']['net_dollars']:>12,.0f} "
            f"OOS {row['OOS_2025']['net_dollars']:>11,.0f}"
        )


if __name__ == "__main__":
    main()
