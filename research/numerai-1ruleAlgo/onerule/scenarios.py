"""The pre-registered execution matrix, parsed at the boundary.

Every row becomes an `ExecutionSpec` at load time, so an unknown policy or a
negative cost fails before a run starts instead of halfway through it. A row
may also name filter rows, which are bound at load time for the same reason.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping, Sequence

from .engine import fold
from .execute import EntryPolicy, ExecutionSpec, ExitPolicy, ExitReference
from .fees import FeeModel
from .filters import FilterRow, resolve
from .result import BacktestResult
from .spec import RunSpec
from .strategy import fingerprint_of
from .venues import Venue, VenueTable

DEFAULT_PATH = Path("strategy/execution_scenarios.json")

KNOWN_ENTRY = tuple(policy.value for policy in EntryPolicy)
KNOWN_EXIT = tuple(policy.value for policy in ExitPolicy if policy is not ExitPolicy.SESSION_CLOSE)


@dataclass(frozen=True, slots=True)
class ScenarioRow:
    name: str
    execution: ExecutionSpec
    note: str
    filters: tuple[FilterRow, ...] = ()


@dataclass(frozen=True, slots=True)
class ScenarioMatrix:
    contract_symbol: str
    contract_multiplier: float
    contract_tick: float
    scenarios: tuple[ScenarioRow, ...]
    fingerprint: str


def _filter_rows(
    row: Mapping[str, object], known_filters: Sequence[str]
) -> tuple[FilterRow, ...]:
    rows = tuple(
        FilterRow(name=str(entry["name"]), params=dict(entry.get("params", {})))
        for entry in row.get("filters", ())  # type: ignore[union-attr]
    )
    for filter_row in rows:
        if known_filters and filter_row.name not in known_filters:
            raise ValueError(f"scenario {row['name']} names unknown filter {filter_row.name}")
        resolve(filter_row)
    return rows


def load_scenarios(
    path: str | Path = DEFAULT_PATH,
    *,
    known_entry: Sequence[str] = (),
    known_exit: Sequence[str] = (),
    known_filters: Sequence[str] = (),
) -> ScenarioMatrix:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    fee_models: Mapping[str, FeeModel] = {
        name: FeeModel(
            maker_rate=float(values["maker_rate"]),
            taker_rate=float(values["taker_rate"]),
            maker_per_contract=float(values["maker_per_contract"]),
            taker_per_contract=float(values["taker_per_contract"]),
        )
        for name, values in document["fee_models"].items()
    }
    rows: list[ScenarioRow] = []
    for row in document["scenarios"]:
        fee_name = row["fees"]
        if fee_name not in fee_models:
            raise ValueError(f"scenario {row['name']} names unknown fee model {fee_name}")
        if known_entry and row["entry"] not in known_entry:
            raise ValueError(f"scenario {row['name']} names unknown entry policy {row['entry']}")
        if known_exit and row["exit"] not in known_exit:
            raise ValueError(f"scenario {row['name']} names unknown exit policy {row['exit']}")
        if row["taker_slippage_ticks"] < 0 or row["maker_slippage_ticks"] < 0:
            raise ValueError(f"scenario {row['name']} has negative slippage")
        for field in ("taker_slippage_ticks", "maker_slippage_ticks"):
            if int(row[field]) != row[field]:
                raise ValueError(f"scenario {row['name']} has a non-integer {field}")
        reference = row["exit_reference"]
        rows.append(
            ScenarioRow(
                name=str(row["name"]),
                execution=ExecutionSpec(
                    entry=EntryPolicy(row["entry"]),
                    exit=ExitPolicy(row["exit"]),
                    exit_reference=None if reference is None else ExitReference(reference),
                    taker_slippage_ticks=int(row["taker_slippage_ticks"]),
                    maker_slippage_ticks=int(row["maker_slippage_ticks"]),
                    fees=fee_models[fee_name],
                    entry_rungs=int(row.get("entry_rungs", 4)),
                    exit_rungs=int(row.get("exit_rungs", 3)),
                    maker_place_delay_ms=int(row.get("maker_place_delay_ms", 0)),
                    taker_place_delay_ms=int(row.get("taker_place_delay_ms", 0)),
                    cancel_delay_ms=int(row.get("cancel_delay_ms", 0)),
                ),
                note=str(row.get("note", "")),
                filters=_filter_rows(row, known_filters),
            )
        )
    contract = document["contract"]
    return ScenarioMatrix(
        contract_symbol=str(contract["symbol"]),
        contract_multiplier=float(contract["multiplier"]),
        contract_tick=float(contract["tick"]),
        scenarios=tuple(rows),
        fingerprint=fingerprint_of(document),
    )


def venue_rows(table: VenueTable) -> tuple[ScenarioRow, ...]:
    """Two rows per published venue: a stop entry with a market exit, and all-limit.

    Both carry that venue's own fee schedule and its three published delays, so
    a row is traceable to the table it came from.
    """
    rows: list[ScenarioRow] = []
    for venue in table.venues.values():
        rows.append(_venue_row(venue, "market"))
        rows.append(_venue_row(venue, "all_limit"))
    return tuple(rows)


def _venue_row(venue: Venue, shape: str) -> ScenarioRow:
    if shape == "market":
        execution = ExecutionSpec(
            entry=EntryPolicy.STOP_AT_LEVEL,
            exit=ExitPolicy.MARKET_AT_NEXT_OPEN,
            taker_slippage_ticks=1,
            fees=venue.fees,
            maker_place_delay_ms=venue.maker_place_delay_ms,
            taker_place_delay_ms=venue.taker_place_delay_ms,
            cancel_delay_ms=venue.cancel_delay_ms,
        )
        note = f"{venue.name}: stop entry, market exit at the next open"
    else:
        execution = ExecutionSpec(
            entry=EntryPolicy.ENTRY_LADDER,
            exit=ExitPolicy.LIMIT_LADDER,
            exit_reference=ExitReference.FILL_BAR_CLOSE,
            taker_slippage_ticks=1,
            fees=venue.fees,
            maker_place_delay_ms=venue.maker_place_delay_ms,
            taker_place_delay_ms=venue.taker_place_delay_ms,
            cancel_delay_ms=venue.cancel_delay_ms,
        )
        note = f"{venue.name}: entry ladder, exit ladder at the fill bar's close"
    return ScenarioRow(name=f"venue_{venue.name}_{shape}", execution=execution, note=note)


def run_matrix(
    bars: Sequence,
    base: RunSpec,
    matrix: ScenarioMatrix | None = None,
) -> dict[str, BacktestResult]:
    """One fold per scenario row. Only `execution`, the filters and the name move.

    A row that omits its filters inherits the daily cap the frozen strategy
    states, so no row can run without the hard limit in force.
    """
    if matrix is None:
        matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
    bars = tuple(bars)
    cap = FilterRow("daily_entry_cap", {"max_entries": base.config.max_entries_per_trade_date})
    results: dict[str, BacktestResult] = {}
    for row in matrix.scenarios:
        spec = replace(
            base,
            execution=row.execution,
            filters=row.filters or (cap,),
            scenario=row.name,
        )
        state, events = fold(bars, spec)
        results[row.name] = BacktestResult(spec=spec, bars=bars, events=events, final_state=state)
    return results
