"""Check the run against the definition of done, from the artifacts on disk.

Run:  python3 -m nautilus.dod_check

Each predicate reads the artifact that is supposed to prove it. A predicate with no artifact is
INCONCLUSIVE, which is not a pass.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"


def _load(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def lookahead() -> tuple[str, str]:
    data = _load(RESULTS / "lookahead" / "after_u2.json")
    if not data:
        return "INCONCLUSIVE", "no results/lookahead/after_u2.json"
    bad = [row for row in data if row["verdict"] != "VERIFIED"]
    variants = sorted({row["variant"] for row in data})
    if bad:
        return "NOT VERIFIED", f"{len(bad)} of {len(data)} probes failed on {variants}"
    return "VERIFIED", f"{len(data)} probes across {variants}"


def verifier() -> tuple[str, str]:
    data = _load(RESULTS / "okx" / "verify.json")
    if not data:
        return "INCONCLUSIVE", "no results/okx/verify.json"
    bad = [row for row in data if row["checked"] != row["trades"]]
    empty = [row["variant"] for row in data if row["trades"] == 0]
    if bad:
        return "NOT VERIFIED", f"{len(bad)} variants did not re-derive every fill"
    if empty:
        return "INCONCLUSIVE", f"{len(empty)} variants have no trades, so their pass is vacuous"
    return "VERIFIED", f"{len(data)} variants, {sum(row['trades'] for row in data)} trades re-derived"


def causal_gate() -> tuple[str, str]:
    gates = sorted((RESULTS / "operator" / "calibrated").glob("*/causal_gate.json"))
    if not gates:
        return "INCONCLUSIVE", "no results/operator/calibrated/*/causal_gate.json"
    rows = [_load(path) for path in gates]
    failed = [row for row in rows if not row.get("causal_gate", {}).get("causal_passed")]
    symbols = [row["symbol"] for row in rows]
    if failed:
        return "NOT VERIFIED", f"{len(failed)} of {len(rows)} symbols failed the gate"
    return "VERIFIED", f"{len(rows)} symbols: {', '.join(symbols)}"


def coverage() -> tuple[str, str]:
    calibration = _load(RESULTS / "calibration" / "calibration.json")
    if not calibration:
        return "INCONCLUSIVE", "no results/calibration/calibration.json"
    with_volume = [row["symbol"] for row in calibration if row["has_volume"]]
    metrics = _load(RESULTS / "okx" / "metrics.json") or []
    traded = sorted({row["variant"] for row in metrics if row.get("trades")})
    if not with_volume:
        return "INCONCLUSIVE", "calibration lists no series with volume"
    return (
        "NOT VERIFIED",
        f"{len(with_volume)} series have volume and only one symbol has a full-length backtest "
        f"({len(traded)} variants under results/okx); per-symbol artifacts live under "
        "results/lookahead/slice_u2 and results/operator/calibrated",
    )


def recalibration() -> tuple[str, str]:
    before_path = RESULTS / "okx" / "metrics_pre_u2.json"
    after_path = RESULTS / "okx" / "metrics.json"
    before = _load(before_path)
    after = _load(after_path)
    if not before or not after:
        return "INCONCLUSIVE", "missing results/okx/metrics_pre_u2.json or metrics.json"
    if after_path.stat().st_mtime <= before_path.stat().st_mtime:
        return "INCONCLUSIVE", "metrics.json is not newer than the pre-fix snapshot"
    old = {row["variant"]: row for row in before}
    moved = [
        row["variant"]
        for row in after
        if row["variant"] in old
        and (
            old[row["variant"]].get("trades") != row.get("trades")
            or old[row["variant"]].get("avg_net_bps") != row.get("avg_net_bps")
        )
    ]
    if not moved:
        return "NOT VERIFIED", "no variant changed its trade count or net bps"
    return "VERIFIED", f"{len(moved)} of {len(after)} variants moved: {', '.join(moved)}"


def main() -> None:
    rows = [
        ("lookahead probes", *lookahead()),
        ("engine-free verifier", *verifier()),
        ("AlphaKiln causal gate", *causal_gate()),
        ("calibrated symbols backtested", *coverage()),
        ("20 USDT 3x recalibration", *recalibration()),
    ]
    width = max(len(name) for name, *_ in rows)
    for name, verdict, detail in rows:
        print(f"{name:<{width}}  {verdict:<13}  {detail}")


if __name__ == "__main__":
    main()
