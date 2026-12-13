"""Load one datalake series through `nautilus.prepare`, the only owner of the lake.

Run:  python3 -m macro.frame --series ES EMD YM QQQ SPY

Nothing here reads parquet. `nautilus.prepare.prepare` loads, rounds to the declared grid,
applies the session filter and asserts both, so the macro layer sees exactly the frame the
engine and the crosscheck see. `session_filter` lets a caller ask for the other filter on the
same lake path, which is how `macro.ablation` measures the session filter's own contribution.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace

import numpy as np

from nautilus.prepare import prepare
from nautilus.series import SERIES, SeriesSpec

OHLC = ("open", "high", "low", "close")


@dataclass(frozen=True)
class SeriesBars:
    """The prepared frame as contiguous arrays, plus the spec that says what the series is."""

    key: str
    spec: SeriesSpec
    ts_ns: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray  # NaN where the lake holds no volume, which is every bar of an index CFD

    @property
    def rows(self) -> int:
        return len(self.ts_ns)


def load(key: str, session_filter: str | None = None) -> SeriesBars:
    """Prepare one series and hand back its bars as arrays.

    `session_filter` overrides `SeriesSpec.session_filter` for this load only; `None` keeps the
    series' own value. The override still goes through `nautilus.prepare`, so the same rounding
    and the same "the filter really ran" assertion apply.
    """
    spec = SERIES[key] if session_filter is None else replace(SERIES[key], session_filter=session_filter)
    prepared = prepare(spec)
    frame = prepared.frame
    return SeriesBars(
        key=key,
        spec=prepared.spec,
        ts_ns=frame["ts_event"].to_numpy(dtype=np.int64),
        **{column: frame[column].to_numpy(dtype=np.float64) for column in OHLC},
        volume=frame["volume"].to_numpy(dtype=np.float64),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    parser.add_argument("--session-filter", default=None, choices=["all", "rth"])
    args = parser.parse_args()
    for key in args.series:
        bars = load(key, args.session_filter)
        print(
            f"{key} ({bars.spec.proxy}): bars={bars.rows} session_filter={bars.spec.session_filter} "
            f"first={bars.ts_ns[0]} last={bars.ts_ns[-1]} "
            f"price_increment={bars.spec.price_increment}"
        )


if __name__ == "__main__":
    main()
