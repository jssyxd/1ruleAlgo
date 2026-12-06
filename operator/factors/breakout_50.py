"""The 50-bar breakout signal as an AlphaKiln fast-path FactorBase.

The Nautilus strategy in `nautilus/one_bar_breakout.py` submits stop-market orders at the
highest high and the lowest low of the trailing 50 bars, the current bar included. This
factor is the same channel expressed as one number per bar: where the close sits inside
that channel, 1.0 at the 50-bar high and 0.0 at the 50-bar low.

Only `high`, `low` and `close` of the current and earlier bars are read, so the factor is
causal by construction. The AlphaKiln causal gate is what proves it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from utils.factor_base import FactorBase

# The vendored harness loads this file by path with only `vendor/alphakiln` on `sys.path`, so the
# repo root is appended before the rule owner can be imported. Appending keeps every vendored
# and standard-library module ahead of this repo.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from nautilus.rule import LOOKBACK as RULE_LOOKBACK  # noqa: E402


class Breakout50Channel(FactorBase):
    CAUSAL_VECTORIZED = True
    LOOKBACK = RULE_LOOKBACK

    def calculate_factor(self, data: pd.DataFrame) -> pd.DataFrame:
        high = self.session_rolling(
            data, "high", self.LOOKBACK, min_periods=self.LOOKBACK,
            within_session=False, aggregation="max",
        )
        low = self.session_rolling(
            data, "low", self.LOOKBACK, min_periods=self.LOOKBACK,
            within_session=False, aggregation="min",
        )
        width = (high - low).replace(0.0, np.nan)
        values = (data["close"] - low) / width
        return data[["timestamp_utc", "instrument_id"]].assign(factor_value=values)

    def _get_cache_inputs(self) -> dict:
        return {"kind": "breakout_50_channel_position", "lookback": self.LOOKBACK}
