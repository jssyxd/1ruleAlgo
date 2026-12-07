"""Run the AlphaKiln factor classes in `operator/factors/` and hand their values back as arrays.

Run:  python3 -m macro.factor_bridge --self-check

`operator/factors/breakout_50.py` and `operator/factors/breakout_50_levels.py` import
`utils.factor_base` from `vendor/alphakiln`, which needs DuckDB and the rest of the AlphaKiln
dependency set. The interpreter that runs `macro.ablation` has NautilusTrader but not DuckDB,
so the factors are computed in a second interpreter (`ALPHAKILN_PYTHON`, default
`/tmp/ak-smoke/bin/python`, the same override `operator/README.md` documents) and the values
come back as arrays.

Nothing here reimplements a factor: the classes are loaded from their own files and
`calculate_factor` is called on the Session grid built from the prepared frame.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = PROJECT_ROOT / "vendor" / "alphakiln"
ALPHAKILN_PYTHON = os.environ.get("ALPHAKILN_PYTHON", "/tmp/ak-smoke/bin/python")

# Every factor the ablation reads, as (module file, class name). The module files are the
# repo's own; the class names are the public surface of `operator/factors/`.
FACTOR_CLASSES: tuple[tuple[str, str], ...] = (
    ("operator/factors/breakout_50.py", "Breakout50Channel"),
    ("operator/factors/breakout_50_levels.py", "Breakout50High"),
    ("operator/factors/breakout_50_levels.py", "Breakout50Low"),
    ("operator/factors/breakout_50_levels.py", "Breakout50Width"),
)
# The grid `utils.contracts.factor_bridge.session_rolling` insists on before it will roll.
GRID_COLUMNS = ("timestamp_utc", "instrument_id", "session_id", "observed")
# AlphaKiln's own date format, which `FactorBase.__init__` validates.
FACTOR_START_DATE = "2000-01-01"
FACTOR_END_DATE = "2100-01-01"


def _load_class(module_file: str, class_name: str):
    import importlib.util

    path = PROJECT_ROOT / module_file
    spec = importlib.util.spec_from_file_location(f"_factor_{class_name}", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, class_name)


def compute_in_this_interpreter(
    ts_ns: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    session: np.ndarray,
    instrument_id: str,
) -> dict[str, np.ndarray]:
    """Build the Session grid and evaluate every `FACTOR_CLASSES` entry on it.

    Only reachable from the AlphaKiln interpreter; `factor_values` is the entry point for
    everyone else.
    """
    import pandas as pd

    data = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(ts_ns, unit="ns", utc=True),
            "instrument_id": instrument_id,
            "session_id": session,
            "observed": True,
            "open": close,
            "high": high,
            "low": low,
            "close": close,
        }
    )
    out: dict[str, np.ndarray] = {}
    for module_file, class_name in FACTOR_CLASSES:
        cls = _load_class(module_file, class_name)
        # `db_connection=None` is legal: `calculate_factor` reads only the frame it is handed,
        # and nothing in this path touches the database.
        factor = cls(None, class_name, FACTOR_START_DATE, FACTOR_END_DATE, stock_pool=[instrument_id])
        values = factor.calculate_factor(data)["factor_value"].to_numpy(dtype=np.float64)
        assert len(values) == len(ts_ns), f"{class_name}: {len(values)} values for {len(ts_ns)} bars"
        out[class_name] = values
    return out


def factor_values(
    ts_ns: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    session: np.ndarray,
    instrument_id: str,
) -> dict[str, np.ndarray]:
    """Evaluate the factor classes in `ALPHAKILN_PYTHON` and return their values per bar."""
    with tempfile.TemporaryDirectory(prefix="macro-factors-") as directory:
        request = Path(directory) / "request.npz"
        reply = Path(directory) / "reply.npz"
        np.savez(
            request,
            ts_ns=ts_ns,
            high=high,
            low=low,
            close=close,
            session=session,
            instrument_id=np.array(instrument_id),
        )
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(VENDOR_ROOT), str(PROJECT_ROOT), environment.get("PYTHONPATH", "")]
        ).rstrip(os.pathsep)
        completed = subprocess.run(
            [ALPHAKILN_PYTHON, "-m", "macro.factor_bridge", "--compute", str(request), str(reply)],
            cwd=PROJECT_ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"{ALPHAKILN_PYTHON} could not evaluate the factors "
                f"(exit {completed.returncode}):\n{completed.stdout}\n{completed.stderr}"
            )
        with np.load(reply) as loaded:
            return {name: loaded[name] for name in loaded.files}


def _compute_cli(request: Path, reply: Path) -> None:
    with np.load(request) as loaded:
        values = compute_in_this_interpreter(
            ts_ns=loaded["ts_ns"],
            high=loaded["high"],
            low=loaded["low"],
            close=loaded["close"],
            session=loaded["session"],
            instrument_id=str(loaded["instrument_id"]),
        )
    np.savez(reply, **values)


def _self_check() -> int:
    """Evaluate the factors on a deterministic random walk and print what came back."""
    rows = 400
    rng = np.random.default_rng(20261208)
    close = 100.0 + np.cumsum(rng.normal(0.0, 1.0, rows))
    high = close + np.abs(rng.normal(0.0, 0.8, rows))
    low = close - np.abs(rng.normal(0.0, 0.8, rows))
    ts_ns = 1_600_000_000_000_000_000 + np.arange(rows, dtype=np.int64) * 1_800_000_000_000
    session = np.arange(rows) // 13
    values = factor_values(ts_ns, high, low, close, session, "SYNTHETIC")
    print(json.dumps({name: float(np.nanmean(array)) for name, array in values.items()}, indent=2))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compute", nargs=2, metavar=("REQUEST", "REPLY"))
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    if args.compute:
        _compute_cli(Path(args.compute[0]), Path(args.compute[1]))
        return
    if args.self_check:
        sys.exit(_self_check())
    parser.error("pass --self-check, or --compute REQUEST REPLY from factor_values()")


if __name__ == "__main__":
    main()
