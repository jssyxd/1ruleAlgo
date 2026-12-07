#!/usr/bin/env python3
"""AlphaKiln end-to-end operator for the one-rule-one-bar backtest.

The operator drives five stages in order and writes one strict JSON envelope:

    catalog    every requested series resolves to real 30-minute parquet bars
    govern     the bars are registered in an AlphaKiln MarketDB through the real harness
    causal     the 50-bar breakout factor passes the AlphaKiln causal gate
    backtest   the Nautilus runner produces metrics for every requested series
    report     results/operator/e2e.json

Every stage records the command it really ran, the exit code it really got and either the
parsed output or the real error text. A stage that cannot run is reported as `skipped`
with that text, and the operator keeps going.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402

from nautilus.prepare import prepare  # noqa: E402
from nautilus.series import LAKE_ROOT, SERIES, SeriesSpec  # noqa: E402

OPERATOR_DIR = PROJECT_ROOT / "operator"
RESULTS_DIR = PROJECT_ROOT / "results" / "operator"
MARKETDB_DIR = RESULTS_DIR / "marketdb"
HARNESS_OUT = RESULTS_DIR / "harness"
REPORT_PATH = RESULTS_DIR / "e2e.json"
VENDOR_ROOT = PROJECT_ROOT / "vendor" / "alphakiln"
FACTOR_MODULE = OPERATOR_DIR / "factors" / "breakout_50.py"
INSPECT_SCRIPT = OPERATOR_DIR / "inspect_db.py"

HARNESS_PYTHON = os.environ.get("ALPHAKILN_PYTHON", "/tmp/ak-smoke/bin/python")
BUCKET_STRATEGY = "session_clock"
FREQUENCY = "30min"
BAR_STEP_MINUTES = 30
VIEW = "ETH"

EXIT_SUCCESS = 0
EXIT_PRECONDITION = 2
EXIT_EXECUTION = 3
EXIT_QUALITY_GATE = 4


# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class CommandRecord:
    """One real subprocess the operator ran."""

    name: str
    argv: tuple[str, ...]
    exit_code: int
    status: str
    metrics: dict
    error: str | None = None
    summary_path: str | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""
    elapsed_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "command": list(self.argv),
            "exit_code": self.exit_code,
            "status": self.status,
            "metrics": self.metrics,
            "error": self.error,
            "summary_path": self.summary_path,
            "elapsed_sec": self.elapsed_sec,
        }


@dataclass(frozen=True)
class StageResult:
    """One stage outcome for one series (or for the run when `series` is None)."""

    stage: str
    series: str | None
    status: str
    command: tuple[str, ...] = ()
    exit_code: int | None = None
    metrics: dict = field(default_factory=dict)
    error: str | None = None
    warnings: tuple[str, ...] = ()
    steps: tuple[CommandRecord, ...] = ()
    started_at: str = ""
    finished_at: str = ""
    elapsed_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "series": self.series,
            "status": self.status,
            "command": list(self.command),
            "exit_code": self.exit_code,
            "metrics": self.metrics,
            "error": self.error,
            "warnings": list(self.warnings),
            "steps": [step.to_dict() for step in self.steps],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_sec": self.elapsed_sec,
        }


@dataclass(frozen=True)
class GovernDeclaration:
    """What the operator declares to AlphaKiln for one series.

    The instrument id and the exchange come from the lake bar type. The asset class and
    the RTH reference calendar are operator declarations: AlphaKiln has no index CFD class
    and no NYSE Arca calendar, so the closest PMC calendar is named explicitly.
    """

    asset_class: str
    rth_reference_calendar: str
    market_domain: str


DECLARATIONS: dict[str, GovernDeclaration] = {
    "ES": GovernDeclaration("index_cfd", "CME Globex Equity", "custom:operator_cfd"),
    "EMD": GovernDeclaration("etf", "XNYS", "custom:operator_equity"),
    "YM": GovernDeclaration("index_cfd", "CME Globex Equity", "custom:operator_cfd"),
    "QQQ": GovernDeclaration("etf", "NASDAQ", "custom:operator_equity"),
    "SPY": GovernDeclaration("etf", "XNYS", "custom:operator_equity"),
    # The four Binance perpetuals declare the same crypto class `operator/calibrated_e2e.py`
    # declares for the lake's crypto_perp family. AlphaKiln has no 24/7 reference calendar, so
    # the RTH reference is the same placeholder the calibrated operator uses.
    "BTC": GovernDeclaration("crypto", "CME Globex Equity", "custom:operator_crypto"),
    "ETH": GovernDeclaration("crypto", "CME Globex Equity", "custom:operator_crypto"),
    "SOL": GovernDeclaration("crypto", "CME Globex Equity", "custom:operator_crypto"),
    "BNB": GovernDeclaration("crypto", "CME Globex Equity", "custom:operator_crypto"),
}


@dataclass
class Governed:
    """A MarketDB the causal stage can read."""

    key: str
    db_path: Path
    slot_path: Path
    instrument_id: str
    start_date: str
    end_date: str


@dataclass
class Context:
    run_id: str
    argv: tuple[str, ...]
    series: tuple[str, ...]
    started_at: str = ""
    started_monotonic: float = 0.0
    exit_code: int | None = None
    error: dict | None = None
    results: list[StageResult] = field(default_factory=list)
    governed: dict[str, Governed] = field(default_factory=dict)
    govern_errors: dict[str, str] = field(default_factory=dict)
    artifacts: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    _frames: dict[str, pd.DataFrame] = field(default_factory=dict)

    def frame(self, key: str) -> pd.DataFrame:
        """The exact bar frame the Nautilus runner uses, loaded once per series."""
        if key not in self._frames:
            self._frames[key] = prepare(SERIES[key]).frame
        return self._frames[key]


@dataclass(frozen=True)
class Stage:
    name: str
    description: str
    run: Callable[[Context], list[StageResult]]


# --------------------------------------------------------------------------- helpers


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tail(text: str, limit: int = 4000) -> str:
    return text if len(text) <= limit else text[-limit:]


def _harness_error(payload: dict) -> str:
    error = payload.get("error") or {}
    details = error.get("details") or {}
    for candidate in (details.get("message"), payload.get("metrics", {}).get("message"),
                      error.get("message"), payload.get("summary", {}).get("reason")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return "harness reported no message"


def run_command(name: str, argv: Sequence[str] | list[str], *, cwd: Path | None = None,
                env: dict | None = None, timeout: int = 3600) -> CommandRecord:
    """Run one real command and turn its outcome into a CommandRecord."""
    argv = [str(item) for item in argv]
    started = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=env,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return CommandRecord(
            name=name, argv=tuple(argv), exit_code=124, status="failed", metrics={},
            error=f"timeout after {timeout}s: {exc}", elapsed_sec=time.monotonic() - started,
        )
    except OSError as exc:
        return CommandRecord(
            name=name, argv=tuple(argv), exit_code=127, status="failed", metrics={},
            error=f"{type(exc).__name__}: {exc}", elapsed_sec=time.monotonic() - started,
        )
    elapsed = time.monotonic() - started
    payload: dict = {}
    try:
        parsed = json.loads(proc.stdout)
        if isinstance(parsed, dict):
            payload = parsed
    except (ValueError, TypeError):
        payload = {}
    is_envelope = (isinstance(payload.get("ok"), bool)
                   and isinstance(payload.get("summary"), dict))
    if is_envelope:
        metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
        status = "succeeded" if payload["ok"] else "failed"
        error = None if payload["ok"] else _harness_error(payload)
        summary_path = payload["summary"].get("summary_path")
        exit_code = payload.get("exit_code", proc.returncode)
    else:
        metrics = {}
        status = "succeeded" if proc.returncode == 0 else "failed"
        if proc.returncode == 0:
            error = None
        elif isinstance(payload.get("error"), str):
            error = payload["error"]
        else:
            error = _tail(proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}")
        summary_path = None
        exit_code = proc.returncode
    return CommandRecord(
        name=name, argv=tuple(argv), exit_code=int(exit_code), status=status, metrics=metrics,
        error=error, summary_path=summary_path, stdout_tail=_tail(proc.stdout),
        stderr_tail=_tail(proc.stderr), elapsed_sec=elapsed,
    )


def harness_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(VENDOR_ROOT)
    return env


def harness_argv(command: str, *args: str) -> list[str]:
    return [HARNESS_PYTHON, "-m", "tools.agent_harness.cli", command, *args]


def _stage_from_steps(stage: str, series: str | None, steps: list[CommandRecord], *,
                      status: str, metrics: dict, error: str | None = None,
                      warnings: tuple[str, ...] = (), started_at: str, elapsed: float,
                      decisive: CommandRecord | None = None) -> StageResult:
    decisive = decisive or (steps[-1] if steps else None)
    return StageResult(
        stage=stage, series=series, status=status,
        command=decisive.argv if decisive else (),
        exit_code=decisive.exit_code if decisive else None,
        metrics=metrics, error=error, warnings=warnings, steps=tuple(steps),
        started_at=started_at, finished_at=_now(),
        elapsed_sec=elapsed,
    )


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def derive_session(frame: pd.DataFrame, tz_name: str) -> tuple[dict, dict]:
    """Declare the trading session the lake bars actually occupy.

    The window is the earliest and the latest observed local bar start plus one bar step.
    AlphaKiln then checks every bar against this declaration, so a bar outside it fails
    the import with a real error instead of being dropped here.
    """
    stamps = pd.to_datetime(frame["timestamp"], unit="ms", utc=True).dt.tz_convert(tz_name)
    minutes = stamps.dt.hour * 60 + stamps.dt.minute
    open_minutes = int(minutes.min())
    close_minutes = int(minutes.max()) + BAR_STEP_MINUTES
    weekdays = sorted({int(value) for value in stamps.dt.dayofweek.unique()})
    if close_minutes >= 24 * 60:
        close_minutes -= 24 * 60
        offsets = {"open_day_offset": 0, "close_day_offset": 1}
    else:
        offsets = {"open_day_offset": 0, "close_day_offset": 0}
    spec = {
        "timezone": tz_name,
        "weekdays": weekdays,
        "segments": [{"open": _hhmm(open_minutes), "close": _hhmm(close_minutes), **offsets}],
    }
    observed = {
        "session_open_local": _hhmm(open_minutes),
        "session_close_local": _hhmm(close_minutes),
        "session_weekdays": weekdays,
        "first_bar_local": stamps.min().isoformat(),
        "last_bar_local": stamps.max().isoformat(),
    }
    return spec, observed


def manifest_source(symbol: str) -> tuple[str, str]:
    """Return (source, data_version) for a symbol from the lake manifest, if readable."""
    path = Path(LAKE_ROOT) / "manifest" / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    version = manifest.get("version") if isinstance(manifest.get("version"), str) else ""

    def find(node: Any) -> str:
        if isinstance(node, dict):
            entry = node.get(symbol)
            if isinstance(entry, dict) and isinstance(entry.get("source"), str):
                return entry["source"]
            for value in node.values():
                found = find(value)
                if found:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = find(value)
                if found:
                    return found
        return ""

    return find(manifest), version or ""


def write_govern_inputs(key: str, frame: pd.DataFrame, out_dir: Path) -> dict:
    """Build the bars CSV, the instrument metadata and the MarketDB profile from the lake."""
    spec: SeriesSpec = SERIES[key]
    declaration = DECLARATIONS[key]
    out_dir.mkdir(parents=True, exist_ok=True)

    bar_type = str(frame["bar_type"].iloc[0])
    symbol = str(frame["symbol"].iloc[0])
    exchange = bar_type.split(".")[1].split("-")[0]
    instrument_id = f"{symbol}.{exchange}"
    tz_name = spec.day_boundary_tz
    session_spec, observed = derive_session(frame, tz_name)

    stamps = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    local_dates = stamps.dt.tz_convert(tz_name).dt.date
    coverage_start = (min(local_dates) - timedelta(days=1)).isoformat()
    coverage_end = (max(local_dates) + timedelta(days=7)).isoformat()
    start_date, end_date = min(local_dates).isoformat(), max(local_dates).isoformat()

    source, version = manifest_source(symbol)
    bars = pd.DataFrame({
        "instrument_id": instrument_id,
        "timestamp_utc": stamps.dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frequency": FREQUENCY,
        "open": frame["open"],
        "high": frame["high"],
        "low": frame["low"],
        "close": frame["close"],
        "volume": frame["volume"],
        "source": source or f"datalake v2_parquet_lake {spec.lake_path}",
        "data_version": version or "unknown",
    })
    bars_path = out_dir / "bars.csv"
    bars.to_csv(bars_path, index=False)

    calendar_id = f"operator_{key.lower()}_eth"
    metadata = [{
        "instrument_id": instrument_id,
        "asset_class": declaration.asset_class,
        "exchange": exchange,
        "timezone": tz_name,
        "contract_expiry": None,
        "price_adjustment": "none",
        "point_value": 1.0,
        "rth_reference_calendar": declaration.rth_reference_calendar,
        "calendar_id": calendar_id,
        "custom_sessions": json.dumps(session_spec, sort_keys=True),
    }]
    metadata_path = out_dir / "metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=1), encoding="utf-8")

    profile = {
        "schema_version": 1,
        "db_id": f"operator_{key.lower()}_v1",
        "market_domain": declaration.market_domain,
        "allowed_slot_providers": ["duckdb_table"],
        "asset_classes": [declaration.asset_class],
        "timezone": tz_name,
        "calendar_id": calendar_id,
        "calendar_source": "custom_sessions",
        "calendar_coverage": f"{coverage_start}..{coverage_end}",
        "exchanges": [exchange],
        "exchange_aliases": {},
        "instrument_id_pattern": rf"^[A-Z0-9]+\.{exchange}$",
        "currency": "USD",
        "frequencies": [FREQUENCY],
        "session_views": ["ETH", "RTH"],
        "market_rules": {"st_filter": False, "price_limit": False, "t_plus": 0},
        "default_execution_profile": "close_to_close",
        "created_at_utc": "2026-12-05T00:00:00Z",
    }
    profile_path = out_dir / "profile.json"
    profile_path.write_text(json.dumps(profile, indent=1), encoding="utf-8")

    return {
        "paths": {"bars": bars_path, "metadata": metadata_path, "profile": profile_path},
        "instrument_id": instrument_id,
        "exchange": exchange,
        "asset_class": declaration.asset_class,
        "calendar_id": calendar_id,
        "session": session_spec,
        "observed": observed,
        "coverage": profile["calendar_coverage"],
        "start_date": start_date,
        "end_date": end_date,
        "bars_written": int(len(bars)),
        "volume_all_null": bool(frame["volume"].isna().all()),
        "source": bars["source"].iloc[0],
        "data_version": bars["data_version"].iloc[0],
        "db_path": out_dir / f"{key}.db",
    }


def write_slot(key: str, inputs: dict, table_name: str, out_dir: Path) -> Path:
    """Declare the research slot the causal gate reads the MarketDB through."""
    slot = {
        "schema_version": 1,
        "slot_id": f"operator_{key.lower()}_{FREQUENCY}",
        "market_domain": DECLARATIONS[key].market_domain,
        "calendar": {
            "provider": "custom_sessions",
            "options": {
                "calendar_id": inputs["calendar_id"],
                "start": inputs["start_date"],
                "end": inputs["end_date"],
                "rth_reference_calendar": DECLARATIONS[key].rth_reference_calendar,
                "custom_sessions": inputs["session"],
            },
        },
        "bar_feed": {
            "provider": "duckdb_table",
            "options": {
                "path": str(inputs["db_path"]),
                "table": table_name,
                "frequency": FREQUENCY,
                "timestamp_anchor": "bar_start",
                "source_timezone": "UTC",
                "volume_mode": "interval",
                "data_version": inputs["data_version"],
                "column_mapping": {
                    "timestamp_utc": "timestamp",
                    "instrument_id": "instrument_id",
                    "open": "open",
                    "high": "high",
                    "low": "low",
                    "close": "close",
                    "volume": "volume",
                },
            },
        },
        "universe": {
            "provider": "static",
            "options": {
                "instruments": {
                    inputs["instrument_id"]: {
                        "asset_class": DECLARATIONS[key].asset_class,
                        "currency": "USD",
                    }
                },
                "universes": {"main": [inputs["instrument_id"]]},
            },
        },
        "aux_features": {"provider": "none"},
        "microstructure": {"provider": "open"},
        "execution_profile": {
            "entry_price_field": "close",
            "exit_price_field": "close",
            "min_entry_offset_bars": 0,
            "exit_adjustment": 0,
            "return_unit": "decimal",
            "gap_rule": "endpoints_only",
            "boundary_policy": "cross_session",
        },
    }
    slot_path = out_dir / "slot.json"
    slot_path.write_text(json.dumps(slot, indent=1), encoding="utf-8")
    return slot_path


def _collect_artifacts(ctx: Context, record: CommandRecord) -> None:
    if record.summary_path:
        ctx.artifacts.append({"artifact_type": "harness_summary", "path": record.summary_path})


# --------------------------------------------------------------------------- stages


def stage_catalog(ctx: Context) -> list[StageResult]:
    results = []
    for key in ctx.series:
        started_at, started = _now(), time.monotonic()
        record = run_command(
            "probe", [sys.executable, str(OPERATOR_DIR / "probe.py"), "--series", key],
            cwd=PROJECT_ROOT, timeout=600,
        )
        error = record.error
        metrics: dict = {}
        if not error:
            try:
                metrics = json.loads(record.stdout_tail)
            except ValueError:
                error = "probe printed no JSON payload"
        if not error and metrics.get("error"):
            error = str(metrics["error"])
        if not error and not metrics:
            error = "probe printed an empty JSON payload"
        results.append(_stage_from_steps(
            "catalog", key, [record],
            status="succeeded" if record.exit_code == 0 and not error else "failed",
            metrics=metrics if not error else {"message": error},
            error=error, started_at=started_at, elapsed=time.monotonic() - started,
        ))
    return results


def govern_series(ctx: Context, key: str) -> StageResult:
    started_at, started = _now(), time.monotonic()
    steps: list[CommandRecord] = []
    warnings: list[str] = []
    out_dir = MARKETDB_DIR / key
    try:
        frame = ctx.frame(key)
        inputs = write_govern_inputs(key, frame, out_dir)
    except Exception as exc:  # the real build failure is the stage error
        return _stage_from_steps(
            "govern", key, steps, status="failed", metrics={},
            error=f"{type(exc).__name__}: {exc}", started_at=started_at,
            elapsed=time.monotonic() - started,
        )

    db_path: Path = inputs["db_path"]
    removed = []
    for stale in (db_path, Path(f"{db_path}.wal"), db_path.with_name(f"{db_path.name}.market_profile.json")):
        if stale.exists():
            stale.unlink()
            removed.append(stale.name)
    metrics: dict[str, Any] = {
        "instrument_id": inputs["instrument_id"],
        "exchange": inputs["exchange"],
        "asset_class": inputs["asset_class"],
        "calendar_id": inputs["calendar_id"],
        "calendar_source": "custom_sessions",
        "declared_session": inputs["session"],
        "observed_session": inputs["observed"],
        "calendar_coverage": inputs["coverage"],
        "bars_written": inputs["bars_written"],
        "volume_all_null": inputs["volume_all_null"],
        "source": inputs["source"],
        "data_version": inputs["data_version"],
        "database_path": str(db_path),
        "removed_previous_database": removed,
    }
    warnings.append(
        "session window and weekdays are derived from the observed bar starts, so US market "
        "holidays are declared open and show up as missing-bar sessions in bar_quality"
    )

    init = run_command(
        "market-db init",
        harness_argv("market-db", "init", "--db", str(db_path), "--profile",
                     str(inputs["paths"]["profile"]), "--run-id", f"{ctx.run_id}-{key}",
                     "--output-root", str(HARNESS_OUT)),
        cwd=VENDOR_ROOT, env=harness_env(), timeout=600,
    )
    steps.append(init)
    _collect_artifacts(ctx, init)
    if init.status != "succeeded":
        metrics["init_metrics"] = init.metrics
        return _stage_from_steps(
            "govern", key, steps, status="failed", metrics=metrics, error=init.error,
            warnings=tuple(warnings), started_at=started_at, elapsed=time.monotonic() - started,
        )
    metrics["profile_hash"] = init.metrics.get("profile_hash")

    importer = run_command(
        "import-bars",
        harness_argv("import-bars", "--db", str(db_path), "--bars", str(inputs["paths"]["bars"]),
                     "--metadata", str(inputs["paths"]["metadata"]),
                     "--bucket-strategy", BUCKET_STRATEGY, "--run-id", f"{ctx.run_id}-{key}",
                     "--output-root", str(HARNESS_OUT)),
        cwd=VENDOR_ROOT, env=harness_env(), timeout=1800,
    )
    steps.append(importer)
    _collect_artifacts(ctx, importer)
    if importer.status != "succeeded":
        metrics["import_metrics"] = importer.metrics
        ctx.govern_errors[key] = importer.error or "import-bars failed"
        return _stage_from_steps(
            "govern", key, steps, status="skipped", metrics=metrics, error=importer.error,
            warnings=tuple(warnings), started_at=started_at, elapsed=time.monotonic() - started,
        )
    metrics["imported_bars"] = importer.metrics.get("imported_bars")

    audit = run_command(
        "audit-bars",
        harness_argv("audit-bars", "--db", str(db_path), "--bucket-strategy", BUCKET_STRATEGY,
                     "--run-id", f"{ctx.run_id}-{key}", "--output-root", str(HARNESS_OUT)),
        cwd=VENDOR_ROOT, env=harness_env(), timeout=1800,
    )
    steps.append(audit)
    _collect_artifacts(ctx, audit)
    metrics["audited_sessions"] = audit.metrics.get("audited_sessions")

    inspection = run_command(
        "inspect-db",
        [HARNESS_PYTHON, str(INSPECT_SCRIPT), "--db", str(db_path)],
        cwd=PROJECT_ROOT, timeout=600,
    )
    steps.append(inspection)
    table_name = ""
    if inspection.status == "succeeded":
        try:
            payload = json.loads(inspection.stdout_tail)
        except ValueError:
            payload = {}
        metrics["bar_catalog"] = payload.get("catalog", [])
        metrics["quality_status_counts"] = payload.get("quality_status_counts", {})
        metrics["expected_bars"] = payload.get("expected_bars")
        metrics["actual_bars"] = payload.get("actual_bars")
        metrics["instruments"] = payload.get("instruments", [])
        for entry in payload.get("catalog", []):
            if entry.get("frequency") == FREQUENCY and entry.get("table_name"):
                table_name = entry["table_name"]
                break
    if not table_name:
        error = inspection.error or "no 30min bar table found in the MarketDB catalog"
        ctx.govern_errors[key] = error
        return _stage_from_steps(
            "govern", key, steps, status="failed", metrics=metrics, error=error,
            warnings=tuple(warnings), started_at=started_at, elapsed=time.monotonic() - started,
            decisive=importer,
        )

    slot_path = write_slot(key, inputs, table_name, out_dir)
    metrics["bar_table"] = table_name
    metrics["slot_path"] = str(slot_path)
    ctx.governed[key] = Governed(
        key=key, db_path=db_path, slot_path=slot_path, instrument_id=inputs["instrument_id"],
        start_date=inputs["start_date"], end_date=inputs["end_date"],
    )
    ctx.artifacts.append({"artifact_type": "market_db", "path": str(db_path)})
    ctx.artifacts.append({"artifact_type": "bars_csv", "path": str(inputs["paths"]["bars"])})
    ctx.artifacts.append({"artifact_type": "instrument_metadata", "path": str(inputs["paths"]["metadata"])})
    ctx.artifacts.append({"artifact_type": "market_db_profile", "path": str(inputs["paths"]["profile"])})
    ctx.artifacts.append({"artifact_type": "slot_config", "path": str(slot_path)})

    if audit.status != "succeeded":
        return _stage_from_steps(
            "govern", key, steps, status="failed", metrics=metrics, error=audit.error,
            warnings=tuple(warnings), started_at=started_at, elapsed=time.monotonic() - started,
            decisive=audit,
        )
    return _stage_from_steps(
        "govern", key, steps, status="succeeded", metrics=metrics, error=None,
        warnings=tuple(warnings), started_at=started_at, elapsed=time.monotonic() - started,
        decisive=importer,
    )


def stage_govern(ctx: Context) -> list[StageResult]:
    return [govern_series(ctx, key) for key in ctx.series]


GATE_FIELDS = (
    "schema_version", "ok", "causal_passed", "status", "factor_name", "fast_path_requested",
    "fast_path_allowed", "requested_mode", "candidate_mode", "resolved_mode", "resolved_reason",
    "historical_revision", "historical_revision_reason", "checks_performed", "seed",
    "truncation_cutoffs", "pit_sample_cutoffs", "max_abs_diff", "nan_mismatch_count",
    "failure_reason", "mismatched_samples", "elapsed_sec",
)


def stage_causal(ctx: Context) -> list[StageResult]:
    results = []
    for key in ctx.series:
        started_at, started = _now(), time.monotonic()
        governed = ctx.governed.get(key)
        if governed is None:
            reason = ctx.govern_errors.get(key, "stage govern produced no usable MarketDB")
            results.append(StageResult(
                stage="causal", series=key, status="skipped", command=(), exit_code=None,
                metrics={"reason": "no usable MarketDB from stage govern"},
                error=reason, started_at=started_at, finished_at=_now(),
                elapsed_sec=time.monotonic() - started,
            ))
            continue
        argv = harness_argv(
            "verify-factor-causality", "--factor", str(FACTOR_MODULE), "--slot",
            str(governed.slot_path), "--frequency", FREQUENCY, "--view", VIEW,
            "--instruments", governed.instrument_id, "--start-date", governed.start_date,
            "--end-date", governed.end_date, "--run-id", f"{ctx.run_id}-{key}",
            "--output-root", str(HARNESS_OUT),
        )
        record = run_command("verify-factor-causality", argv, cwd=VENDOR_ROOT,
                             env=harness_env(), timeout=3600)
        _collect_artifacts(ctx, record)
        gate = record.metrics.get("causal_gate") if isinstance(record.metrics, dict) else None
        gate = gate if isinstance(gate, dict) else {}
        metrics = {
            "factor_module": str(FACTOR_MODULE.relative_to(PROJECT_ROOT)),
            "factor_name": gate.get("factor_name"),
            "slot_id": record.metrics.get("slot_id") if isinstance(record.metrics, dict) else None,
            "frequency": record.metrics.get("frequency") if isinstance(record.metrics, dict) else None,
            "start_date": governed.start_date,
            "end_date": governed.end_date,
            "instruments": record.metrics.get("instruments") if isinstance(record.metrics, dict) else None,
            "market_db": str(governed.db_path),
            "causal_gate": {name: gate.get(name) for name in GATE_FIELDS},
        }
        status = "succeeded" if record.status == "succeeded" else "failed"
        results.append(_stage_from_steps(
            "causal", key, [record], status=status, metrics=metrics, error=record.error,
            started_at=started_at, elapsed=time.monotonic() - started,
        ))
    return results


def stage_backtest(ctx: Context) -> list[StageResult]:
    started_at, started = _now(), time.monotonic()
    argv = [sys.executable, "-m", "nautilus.backtest", "--series", *ctx.series,
            "--out", "results/nautilus"]
    record = run_command("nautilus.backtest", argv, cwd=PROJECT_ROOT, timeout=3600)
    elapsed = time.monotonic() - started
    results = []
    for key in ctx.series:
        path = PROJECT_ROOT / "results" / "nautilus" / f"{key}.json"
        metrics: dict[str, Any] = {"metrics_path": str(path.relative_to(PROJECT_ROOT))}
        error = record.error
        if record.status == "succeeded":
            try:
                metrics["metrics"] = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                error = f"{type(exc).__name__}: {exc}"
        status = "succeeded" if record.status == "succeeded" and not error else "failed"
        if status == "succeeded":
            ctx.artifacts.append({
                "artifact_type": "backtest_metrics",
                "path": str(path.relative_to(PROJECT_ROOT)),
            })
        results.append(_stage_from_steps(
            "backtest", key, [record], status=status, metrics=metrics, error=error,
            started_at=started_at, elapsed=elapsed,
        ))
    return results


def build_envelope(ctx: Context, exit_code: int, error: dict | None) -> dict:
    ok = exit_code == EXIT_SUCCESS
    started = ctx.started_at or _now()
    envelope: dict[str, Any] = {
        "ok": ok,
        "command": {"name": "e2e", "argv": list(ctx.argv), "mode": "local", "run_id": ctx.run_id},
        "summary": {
            "action": "e2e",
            "status": "succeeded" if ok else "failed",
            "reason": "ok" if ok else (error or {}).get("code", "stage_failed"),
            "output_dir": str(RESULTS_DIR.relative_to(PROJECT_ROOT)),
            "summary_path": str(REPORT_PATH.relative_to(PROJECT_ROOT)),
            "started_at": started,
            "finished_at": _now(),
            "elapsed_sec": round(time.monotonic() - ctx.started_monotonic, 3)
            if ctx.started_monotonic else 0.0,
        },
        "artifacts": list(ctx.artifacts) + [
            {"artifact_type": "report", "path": str(REPORT_PATH.relative_to(PROJECT_ROOT))}
        ],
        "metrics": {
            "series": list(ctx.series),
            "stages": [item.to_dict() for item in ctx.results],
            "stage_status": _stage_status_index(ctx.results),
        },
        "warnings": list(dict.fromkeys(ctx.warnings)),
        "exit_code": exit_code,
        "next_actions": _next_actions(ctx) if ok else [],
        "error": None if ok else error,
    }
    return envelope


def _stage_status_index(results: list[StageResult]) -> dict:
    index: dict[str, dict[str, str]] = {}
    for item in results:
        index.setdefault(item.stage, {})[item.series or "run"] = item.status
    return index


def _next_actions(ctx: Context) -> list[str]:
    actions = [shlex.join(ctx.argv)]
    for item in ctx.results:
        if item.status != "skipped" or not item.command:
            continue
        actions.append(f"# {item.stage} {item.series} stopped at: {shlex.join(item.command)}")
    return actions


def stage_report(ctx: Context) -> list[StageResult]:
    """Close the run: classify the stage results and write the envelope."""
    started_at, started = _now(), time.monotonic()
    ctx.results.append(StageResult(
        stage="report", series=None, status="succeeded", command=ctx.argv, exit_code=EXIT_SUCCESS,
        metrics={"report_path": str(REPORT_PATH.relative_to(PROJECT_ROOT))},
        started_at=started_at, finished_at=_now(), elapsed_sec=time.monotonic() - started,
    ))
    for item in ctx.results:
        ctx.warnings.extend(item.warnings)
    ctx.exit_code, ctx.error = classify(ctx.results)
    envelope = build_envelope(ctx, ctx.exit_code, ctx.error)
    try:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"could not write {REPORT_PATH}: {exc}", file=sys.stderr)
        ctx.exit_code = EXIT_EXECUTION
    return []


STAGES: tuple[Stage, ...] = (
    Stage("catalog", "confirm every series resolves to real parquet bars", stage_catalog),
    Stage("govern", "register the bars in an AlphaKiln MarketDB", stage_govern),
    Stage("causal", "run the causal gate on the 50-bar breakout factor", stage_causal),
    Stage("backtest", "run the Nautilus backtest and parse its metrics", stage_backtest),
    Stage("report", "write results/operator/e2e.json", stage_report),
)


# --------------------------------------------------------------------------- driver


def classify(results: list[StageResult]) -> tuple[int, dict | None]:
    """Map the failed stages onto the harness exit convention."""
    precondition = [item for item in results if item.status == "failed" and item.exit_code == EXIT_PRECONDITION]
    execution = [item for item in results if item.status == "failed" and item.exit_code not in (
        EXIT_PRECONDITION, EXIT_QUALITY_GATE)]
    gate = [item for item in results if item.status == "failed" and item.exit_code == EXIT_QUALITY_GATE]
    for code, group, fix, retryable in (
        (EXIT_PRECONDITION, precondition,
         "fix the declared inputs, then rerun the failing command from the stage record", True),
        (EXIT_EXECUTION, execution,
         "read the stderr_tail of the failing step, then rerun the stage command", True),
        (EXIT_QUALITY_GATE, gate,
         "the factor is not causal on this data; fix the factor or accept pit_replay", False),
    ):
        if group:
            first = group[0]
            return code, {
                "code": f"{first.stage}_{first.status}",
                "message": first.error or f"{first.stage} failed for {first.series}",
                "fix": fix,
                "retryable": retryable,
                "details": {
                    "stage": first.stage,
                    "series": first.series,
                    "command": list(first.command),
                    "exit_code": first.exit_code,
                    "failed_stages": [
                        {"stage": item.stage, "series": item.series, "error": item.error}
                        for item in group
                    ],
                },
            }
    return EXIT_SUCCESS, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", nargs="+", default=list(SERIES), help="keys in nautilus.series.SERIES")
    parser.add_argument("--run-id", default=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    args = parser.parse_args(argv)
    invocation = tuple(["python3", "operator/e2e.py", *sys.argv[1:]] if argv is None else argv)

    unknown = [key for key in args.series if key not in SERIES]
    ctx = Context(run_id=args.run_id, argv=invocation, series=tuple(args.series),
                  started_at=_now(), started_monotonic=time.monotonic())
    if unknown:
        error = {
            "code": "unknown_series",
            "message": f"not in nautilus.series.SERIES: {', '.join(unknown)}",
            "fix": f"choose from {', '.join(SERIES)}",
            "retryable": False,
            "details": {"unknown": unknown},
        }
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(build_envelope(ctx, EXIT_PRECONDITION, error), indent=2),
                               encoding="utf-8")
        print(f"unknown series: {', '.join(unknown)}")
        return EXIT_PRECONDITION

    for stage in STAGES:
        ctx.results.extend(stage.run(ctx))
    exit_code = ctx.exit_code if ctx.exit_code is not None else EXIT_EXECUTION

    for item in ctx.results:
        label = f"{item.stage:<9} {item.series or 'run':<4} {item.status:<10} exit={item.exit_code}"
        if item.error:
            label += f"  {item.error}"
        print(label)
    print(f"report: {REPORT_PATH.relative_to(PROJECT_ROOT)}  exit_code={exit_code}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
