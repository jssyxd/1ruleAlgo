"""Govern a calibrated lake series into a MarketDB and gate the breakout levels for causality.

Run:  python3 operator/calibrated_e2e.py --key crypto/perp/ETHUSDT --bars 3000

This reuses `operator/e2e.py` for the govern inputs, the harness argv and the slot writer, then
adds the two things the operator's own slot leaves out: `commission_bps` from the venue fee and
`slippage_bps` from the modelled taker cost. The causal gate runs against
`operator/factors/breakout_50_levels.py`, which carries the long and short trigger levels the
Nautilus strategy reads.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nautilus.calibration import load_all, load_frame  # noqa: E402


def load_e2e():
    """Import `operator/e2e.py` by path, because `operator` shadows the standard library."""
    spec = importlib.util.spec_from_file_location("operator_e2e", PROJECT_ROOT / "operator" / "e2e.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["operator_e2e"] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


FAMILY_DECLARATION = {
    "crypto_perp": ("crypto", "CME Globex Equity", "custom:operator_crypto"),
    "perp_proxy": ("crypto", "CME Globex Equity", "custom:operator_crypto"),
    "us_etf": ("etf", "NASDAQ", "custom:operator_equity"),
    "index_cfd": ("index_cfd", "CME Globex Equity", "custom:operator_cfd"),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True)
    parser.add_argument("--bars", type=int, default=0)
    parser.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    parser.add_argument("--out", default="results/operator/calibrated")
    args = parser.parse_args()

    e2e = load_e2e()
    row = load_all()[args.key]
    frame = load_frame(row)
    if args.bars:
        frame = frame.tail(args.bars).reset_index(drop=True)
    key = row.symbol
    asset_class, rth_calendar, market_domain = FAMILY_DECLARATION[row.family]

    e2e.SERIES[key] = e2e.SERIES["QQQ"].__class__(
        key=key,
        proxy=row.key,
        lake_path=row.lake_path,
        instrument_kind="equity",
        dollars_per_point=1.0,
        trade_quantity=1,
        price_precision=row.price_precision,
        price_increment=f"{row.tick:.{row.price_precision}f}",
        day_boundary_tz="UTC" if row.family != "us_etf" else "America/New_York",
        day_boundary_hour=0,
        stop_dollars=0.0,
        round_turn_cost=0.0,
        session_filter="all",
        caveat="calibrated lake series",
    )
    e2e.DECLARATIONS[key] = e2e.GovernDeclaration(asset_class, rth_calendar, market_domain)

    out_dir = PROJECT_ROOT / args.out / key
    harness_out = PROJECT_ROOT / "results" / "operator" / "harness"
    inputs = e2e.write_govern_inputs(key, frame, out_dir)
    db_path = inputs["db_path"]
    for stale in (db_path, Path(f"{db_path}.wal"), db_path.with_name(f"{db_path.name}.market_profile.json")):
        if stale.exists():
            stale.unlink()

    steps = []
    for name, argv, timeout in (
        (
            "market-db init",
            e2e.harness_argv(
                "market-db", "init", "--db", str(db_path), "--profile", str(inputs["paths"]["profile"]),
                "--run-id", f"{args.run_id}-{key}", "--output-root", str(harness_out),
            ),
            600,
        ),
        (
            "import-bars",
            e2e.harness_argv(
                "import-bars", "--db", str(db_path), "--bars", str(inputs["paths"]["bars"]),
                "--metadata", str(inputs["paths"]["metadata"]), "--bucket-strategy", e2e.BUCKET_STRATEGY,
                "--run-id", f"{args.run_id}-{key}", "--output-root", str(harness_out),
            ),
            1800,
        ),
        (
            "audit-bars",
            e2e.harness_argv(
                "audit-bars", "--db", str(db_path), "--bucket-strategy", e2e.BUCKET_STRATEGY,
                "--run-id", f"{args.run_id}-{key}", "--output-root", str(harness_out),
            ),
            1800,
        ),
    ):
        record = e2e.run_command(name, argv, cwd=e2e.VENDOR_ROOT, env=e2e.harness_env(), timeout=timeout)
        steps.append(record)
        print(f"{name}: {record.status} exit={record.exit_code}")
        if record.status != "succeeded":
            print(record.error or "")
            return 3

    inspection = e2e.run_command(
        "inspect-db",
        [e2e.HARNESS_PYTHON, str(e2e.INSPECT_SCRIPT), "--db", str(db_path)],
        cwd=PROJECT_ROOT,
        timeout=600,
    )
    print(f"inspect-db: {inspection.status}")
    table_name = ""
    if inspection.status == "succeeded":
        payload = json.loads(inspection.stdout_tail)
        for entry in payload.get("catalog", []):
            if entry.get("frequency") == e2e.FREQUENCY and entry.get("table_name"):
                table_name = entry["table_name"]
    if not table_name:
        print("no 30min bar table in the MarketDB catalog")
        return 3

    slot_path = e2e.write_slot(key, inputs, table_name, out_dir)
    slot = json.loads(slot_path.read_text())
    median_close = float(frame["close"].median())
    slot["execution_profile"]["commission_bps"] = round(row.taker_fee * 1e4, 4)
    slot["execution_profile"]["slippage_bps"] = round(2 * row.tick / median_close * 1e4, 4)
    slot_path.write_text(json.dumps(slot, indent=1))
    print(f"slot {slot_path} table={table_name} commission_bps={slot['execution_profile']['commission_bps']} "
          f"slippage_bps={slot['execution_profile']['slippage_bps']}")

    gate = e2e.run_command(
        "verify-factor-causality",
        e2e.harness_argv(
            "verify-factor-causality",
            "--factor", str(PROJECT_ROOT / "operator" / "factors" / "breakout_50_levels.py"),
            "--slot", str(slot_path),
            "--frequency", e2e.FREQUENCY,
            "--view", e2e.VIEW,
            "--instruments", inputs["instrument_id"],
            "--start-date", inputs["start_date"],
            "--end-date", inputs["end_date"],
            "--run-id", f"{args.run_id}-{key}",
            "--output-root", str(harness_out),
        ),
        cwd=e2e.VENDOR_ROOT,
        env=e2e.harness_env(),
        timeout=3600,
    )
    print(f"verify-factor-causality: {gate.status} exit={gate.exit_code}")
    result = {
        "key": args.key,
        "symbol": key,
        "instrument_id": inputs["instrument_id"],
        "bars": int(len(frame)),
        "window": [inputs["start_date"], inputs["end_date"]],
        "table": table_name,
        "execution_profile": slot["execution_profile"],
        "exit_code": gate.exit_code,
        "status": gate.status,
        "causal_gate": (gate.metrics or {}).get("causal_gate"),
        "causal_gates": (gate.metrics or {}).get("causal_gates"),
        "error": gate.error,
    }
    (out_dir / "causal_gate.json").write_text(json.dumps(result, indent=2, default=str))
    for report in (gate.metrics or {}).get("causal_gates", []) or []:
        print(
            f"  {report.get('factor_name')}: causal_passed={report.get('causal_passed')} "
            f"status={report.get('status')} mode={report.get('resolved_mode')}"
        )
    print(f"wrote {out_dir}/causal_gate.json")
    return 0 if gate.exit_code == 0 else gate.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
