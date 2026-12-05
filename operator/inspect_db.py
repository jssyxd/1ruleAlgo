"""Read-only inspection of one AlphaKiln MarketDB: bar catalog and quality status counts.

Run with the interpreter that has duckdb, for example
`/tmp/ak-smoke/bin/python operator/inspect_db.py --db results/operator/marketdb/QQQ/QQQ.db`.
Prints one JSON object on stdout; exits 2 when the database cannot be read.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def inspect(db: Path) -> dict:
    import duckdb

    with duckdb.connect(str(db), read_only=True) as connection:
        tables = {name for (name,) in connection.execute("SHOW TABLES").fetchall()}
        payload: dict = {"database": str(db), "tables": sorted(tables)}
        if "bar_catalog" in tables:
            rows = connection.execute(
                "SELECT frequency, table_name, instrument_id, bucket_strategy, quality_status,"
                " coverage_start, coverage_end FROM bar_catalog ORDER BY frequency, instrument_id"
            ).fetchall()
            payload["catalog"] = [
                {
                    "frequency": row[0],
                    "table_name": row[1],
                    "instrument_id": row[2],
                    "bucket_strategy": row[3],
                    "quality_status": row[4],
                    "coverage_start": row[5],
                    "coverage_end": row[6],
                }
                for row in rows
            ]
        if "bar_quality" in tables:
            counts = connection.execute(
                "SELECT status, COUNT(*) FROM bar_quality GROUP BY status ORDER BY status"
            ).fetchall()
            payload["quality_status_counts"] = {status: int(count) for status, count in counts}
            payload["quality_sessions"] = int(
                connection.execute("SELECT COUNT(*) FROM bar_quality").fetchone()[0]
            )
            payload["expected_bars"] = int(
                connection.execute("SELECT COALESCE(SUM(n_expected_bars), 0) FROM bar_quality").fetchone()[0]
            )
            payload["actual_bars"] = int(
                connection.execute("SELECT COALESCE(SUM(n_actual_bars), 0) FROM bar_quality").fetchone()[0]
            )
        if "instrument_metadata" in tables:
            payload["instruments"] = [
                row[0] for row in connection.execute(
                    "SELECT instrument_id FROM instrument_metadata ORDER BY instrument_id"
                ).fetchall()
            ]
        for entry in payload.get("catalog", []):
            table = entry["table_name"]
            if table in tables:
                entry["rows"] = int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="MarketDB DuckDB file")
    args = parser.parse_args()
    try:
        payload = inspect(Path(args.db).expanduser())
    except Exception as exc:  # reported verbatim, the operator records the real text
        print(json.dumps({"database": args.db, "error": f"{type(exc).__name__}: {exc}"}))
        return 2
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
