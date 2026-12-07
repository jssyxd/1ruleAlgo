"""Load one datalake series through `nautilus.prepare`, the only owner of the lake.

Run:  python3 -m macro.frame --series ES EMD YM QQQ SPY

Nothing here reads parquet. `nautilus.prepare.prepare` loads, rounds to the declared grid,
applies the session filter and asserts both, so the macro layer sees exactly the frame the
engine and the crosscheck see.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass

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

    @property
    def rows(self) -> int:
        return len(self.ts_ns)


def load(key: str) -> SeriesBars:
    """Prepare one series and hand back its bars as arrays."""
    prepared = prepare(SERIES[key])
    frame = prepared.frame
    return SeriesBars(
        key=key,
        spec=prepared.spec,
        ts_ns=frame["ts_event"].to_numpy(dtype=np.int64),
        **{column: frame[column].to_numpy(dtype=np.float64) for column in OHLC},
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--series", nargs="+", default=list(SERIES))
    args = parser.parse_args()
    for key in args.series:
        bars = load(key)
        print(
            f"{key} ({bars.spec.proxy}): bars={bars.rows} "
            f"first={bars.ts_ns[0]} last={bars.ts_ns[-1]} "
            f"price_increment={bars.spec.price_increment}"
        )


if __name__ == "__main__":
    main()
