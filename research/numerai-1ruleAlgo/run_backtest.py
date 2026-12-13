"""Run the one rule, one bar backtest on the local NQ file and write results and plots.

Every window, parameter and cost below is fixed before the run. The execution
assumptions come from the pre-registered matrix, so nothing here was chosen after
seeing a result.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import plot_matrix

from onerule import (
    BacktestResult,
    ContractSpec,
    ExecutionSpec,
    FilterRow,
    KNOWN_FILTERS,
    RunSpec,
    SampleWindow,
    SessionCalendar,
    StrategyConfig,
    audit_log,
    equity_curve,
    fold,
    intra_trade_date_gaps,
    load_bars,
    load_scenarios,
    load_strategy,
    load_venues,
    roll_ledger,
    run_bar_audit,
    run_matrix,
    session_open_gaps,
    to_audit_csv,
    to_domain_bars,
)
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT, ScenarioMatrix, venue_rows

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
RESULTS = Path("results")
NQ = ContractSpec(symbol="NQ", multiplier=20.0, tick=0.25)
REFERENCE = "reference_no_fees"

# The strategy is frozen in a file. Every parameter below comes from it, so a run
# cannot silently drift from the frozen contract.
STRATEGY = load_strategy()
BASE_CONFIG = dict(
    lookback=STRATEGY.config.lookback,
    max_entries_per_trade_date=STRATEGY.config.max_entries_per_trade_date,
    risk_dollars=STRATEGY.config.risk_dollars,
    both_sides=STRATEGY.config.both_sides,
    allow_entry_in_exit_bar=STRATEGY.config.allow_entry_in_exit_bar,
)

# Pre-registered windows, fixed before the first run. Calendar years, because the
# source claims the average trade rose with recent volatility and a year split
# tests that claim without choosing a boundary from the results.
WINDOWS = (
    SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full"),
    SampleWindow(date(2022, 12, 27), date(2023, 12, 31), "2023"),
    SampleWindow(date(2024, 1, 1), date(2024, 12, 31), "2024"),
    SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "2025"),
)

# The source's own parameters. No sweep is run, so no parameter was tuned.
BASE_CONFIG = dict(lookback=50, max_entries_per_trade_date=2, risk_dollars=1000.0)


CAP_ROW = FilterRow("daily_entry_cap", {"max_entries": 2})


def build_spec(
    execution: ExecutionSpec,
    filters: tuple[FilterRow, ...] | None = None,
    **overrides: object,
) -> RunSpec:
    config = {**BASE_CONFIG, **overrides}
    return RunSpec(
        config=StrategyConfig(**config),
        contract=NQ,
        execution=execution,
        calendar=SessionCalendar(),
        bar_seconds=STRATEGY.bar_seconds,
        samples=WINDOWS,
        filters=filters or (CAP_ROW,),
    )


def plot_equity(result: BacktestResult, path: Path) -> None:
    curve = equity_curve(result.trades)
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot([point[0] for point in curve], [point[1] for point in curve], linewidth=1.2)
    ax.axhline(0.0, color="grey", linewidth=0.8)
    ax.set_title("NQ 30-minute one rule, one bar: cumulative dollars, one contract, no costs")
    ax.set_xlabel("trade date")
    ax.set_ylabel("cumulative dollars")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def plot_yearly(rows: list[dict[str, object]], path: Path) -> None:
    years = [row for row in rows if row["label"] in {"2023", "2024", "2025"}]
    fig, ax = plt.subplots(figsize=(7, 4.2))
    ax.bar([str(row["label"]) for row in years], [row["avg_dollars"] or 0.0 for row in years])
    ax.axhline(0.0, color="grey", linewidth=0.8)
    ax.set_title("Average dollars per trade by calendar year, no costs")
    ax.set_xlabel("year")
    ax.set_ylabel("dollars per trade")
    ax.grid(alpha=0.3, axis="y")
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    barset = load_bars(DATA)
    bars = to_domain_bars(barset.bars)
    gaps = intra_trade_date_gaps(barset.bars, 30)

    audit_csv = Path("data/nq_30min_audit.csv")
    to_audit_csv(barset.bars, audit_csv)
    bar_report = run_bar_audit(audit_csv, 1800, rows=len(barset.bars), out=RESULTS / "qa_bars.json")
    ledger = roll_ledger(bars)
    (RESULTS / "roll_ledger.json").write_text(json.dumps(ledger, indent=1) + "\n")

    matrix = load_scenarios(
        known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT, known_filters=KNOWN_FILTERS
    )
    reference = next(row for row in matrix.scenarios if row.name == REFERENCE)
    results = run_matrix(bars, build_spec(reference.execution), matrix)

    base = results[REFERENCE]
    violations = audit_log(base.events, base.spec)
    rows = [base.summary(window).as_row() for window in WINDOWS]

    matrix_payload = {
        "strategy_fingerprint": STRATEGY.fingerprint,
        "fingerprint": matrix.fingerprint,
        "scenarios": {
            name: {
                "violations": list(audit_log(result.events, result.spec)),
                "full": result.summary(WINDOWS[0]).as_row(),
            }
            for name, result in results.items()
        },
    }

    # Every published venue, twice: a stop entry with a market exit, and all limit.
    # The rows carry that venue's own fee schedule and its three published delays.
    venues = load_venues()
    venue_matrix = ScenarioMatrix(
        contract_symbol=matrix.contract_symbol,
        contract_multiplier=matrix.contract_multiplier,
        contract_tick=matrix.contract_tick,
        scenarios=venue_rows(venues),
        fingerprint=venues.fingerprint,
    )
    venue_results = run_matrix(bars, build_spec(reference.execution), venue_matrix)
    matrix_payload["venue_fingerprint"] = venues.fingerprint
    matrix_payload["venue_read_on"] = venues.read_on
    matrix_payload["venue_rows"] = {
        name: {
            "violations": list(audit_log(result.events, result.spec)),
            "full": result.summary(WINDOWS[0]).as_row(),
        }
        for name, result in venue_results.items()
    }

    # Assumption variants change a strategy field or the data, not the order model.
    # They carry no fees and no slippage beyond the named one, so they isolate the
    # assumption they name.
    assumption_variants = (
        ("no_path_adverse_first", tuple(replace(bar, path=None) for bar in bars), reference.execution, {}),
        ("both_sides_adverse_first", bars, reference.execution, {"both_sides": "adverse_first"}),
        ("entry_in_exit_bar", bars, reference.execution, {"allow_entry_in_exit_bar": True}),
        ("slippage_1_tick", bars, replace(reference.execution, taker_slippage_ticks=1), {}),
        ("slippage_2_tick", bars, replace(reference.execution, taker_slippage_ticks=2), {}),
    )
    matrix_payload["assumption_variants"] = {}
    for name, variant_bars, execution, overrides in assumption_variants:
        spec = build_spec(execution, **overrides)
        state, events = fold(variant_bars, spec)
        result = BacktestResult(spec=spec, bars=variant_bars, events=events, final_state=state)
        matrix_payload["assumption_variants"][name] = {
            "violations": list(audit_log(result.events, spec)),
            "full": result.summary(WINDOWS[0]).as_row(),
        }
    (RESULTS / "matrix.json").write_text(json.dumps(matrix_payload, indent=1) + "\n")

    plot_equity(base, RESULTS / "equity.png")
    plot_yearly(rows, RESULTS / "avg_trade_by_year.png")
    plot_matrix.main()

    payload = {
        "strategy_fingerprint": STRATEGY.fingerprint,
        "facts": dict(barset.facts),
        "early_session_closes": {
            str(trade_date): close.isoformat()
            for trade_date, close in sorted(barset.observed_session_close.items())
            if close != time(16, 0)
            and str(trade_date) != barset.facts["dropped_truncated_trade_date"]
        },
        "intra_trade_date_gaps": [
            {
                "trade_date": str(row.trade_date),
                "gap_minutes": float(row.gap_minutes),
                "previous_bar_end": row.previous_bar_end.isoformat(),
            }
            for row in gaps.itertuples()
        ],
        "session_open_gaps": [
            {
                "trade_date": str(row.trade_date),
                "late_minutes": float(row.late_minutes),
                "first_bar_start": row.first_bar_start.isoformat(),
            }
            for row in session_open_gaps(barset.bars, 30).itertuples()
        ],
        "bar_audit_status": bar_report.get("status"),
        "roll_ledger_status": ledger["status"],
        "log_violations": list(violations),
        "summaries": rows,
        "suppressions": {reason.value: count for reason, count in base.summary(WINDOWS[0]).suppressions.items()},
        "exits": {reason.value: count for reason, count in base.summary(WINDOWS[0]).exits.items()},
    }
    (RESULTS / "summary.json").write_text(json.dumps(payload, indent=1) + "\n")

    print("facts:", json.dumps(payload["facts"], indent=1))
    print("bar audit:", bar_report.get("status"), "| roll ledger:", ledger["status"])
    print("log violations:", violations or "none")
    print("sessions that closed before 16:00 CT:", len(payload["early_session_closes"]))
    print("intra-trade-date gaps:", payload["intra_trade_date_gaps"])
    print("exits:", payload["exits"])
    print("suppressions:", payload["suppressions"])
    print()
    header = ["label", "sample", "bars", "trades", "longs", "shorts", "net_dollars", "avg_dollars", "win_rate", "max_drawdown_dollars", "worst_trade_dollars", "trades_over_risk_dollars", "unclosed_positions"]
    print(" | ".join(header))
    for row in rows:
        print(" | ".join(str(row[key]) for key in header))
    print()
    for name, scenario in matrix_payload["scenarios"].items():
        row = scenario["full"]
        print(
            f"{name:32s} trades={row['trades']:4d} net={row['net_dollars']:11.2f} "
            f"avg={row['avg_dollars']} worst={row['worst_trade_dollars']} "
            f"maker={row['maker_fills']} taker={row['taker_fills']} "
            f"violations={scenario['violations'] or 'none'}"
        )
    print()
    print(f"venue rows, read {venues.read_on}, fingerprint {venues.fingerprint}:")
    for name, venue_row in matrix_payload["venue_rows"].items():
        row = venue_row["full"]
        print(
            f"{name:40s} trades={row['trades']:4d} net={row['net_dollars']:11.2f} "
            f"avg={row['avg_dollars']} maker={row['maker_fills']} taker={row['taker_fills']} "
            f"violations={venue_row['violations'] or 'none'}"
        )


if __name__ == "__main__":
    main()
