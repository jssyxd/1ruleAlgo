"""The 50-bar breakout levels as AlphaKiln factors, so the causal gate can prove them.

`Breakout50High` is the long trigger level and `Breakout50Low` the short one. Both use only
`high`/`low` of the current and earlier bars on the expected Session grid, which is what the
Nautilus strategy reads at each bar close. The gate in `operator/calibrated_e2e.py` loads every
`FactorBase` subclass in this file and gates each one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from utils.factor_base import FactorBase

# The vendored harness loads this file by path with only `vendor/alphakiln` on `sys.path`, so the
# repo root is appended before the rule owner can be imported. Appending keeps every vendored
# and standard-library module ahead of this repo.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from nautilus.rule import LOOKBACK as RULE_LOOKBACK  # noqa: E402


class Breakout50High(FactorBase):
    CAUSAL_VECTORIZED = True
    LOOKBACK = RULE_LOOKBACK

    def calculate_factor(self, data):
        high = self.session_rolling(
            data,
            "high",
            self.LOOKBACK,
            min_periods=self.LOOKBACK,
            within_session=False,
            aggregation="max",
        )
        return data[["timestamp_utc", "instrument_id"]].assign(factor_value=high)

    def _get_cache_inputs(self) -> dict:
        return {"kind": "breakout_50_high", "lookback": self.LOOKBACK}


class Breakout50Low(FactorBase):
    CAUSAL_VECTORIZED = True
    LOOKBACK = RULE_LOOKBACK

    def calculate_factor(self, data):
        low = self.session_rolling(
            data,
            "low",
            self.LOOKBACK,
            min_periods=self.LOOKBACK,
            within_session=False,
            aggregation="min",
        )
        return data[["timestamp_utc", "instrument_id"]].assign(factor_value=low)

    def _get_cache_inputs(self) -> dict:
        return {"kind": "breakout_50_low", "lookback": self.LOOKBACK}


class Breakout50Width(FactorBase):
    """Channel width, kept so a zero-width channel is visible in the factor store."""

    CAUSAL_VECTORIZED = True
    LOOKBACK = RULE_LOOKBACK

    def calculate_factor(self, data):
        high = self.session_rolling(
            data, "high", self.LOOKBACK, min_periods=self.LOOKBACK, within_session=False, aggregation="max"
        )
        low = self.session_rolling(
            data, "low", self.LOOKBACK, min_periods=self.LOOKBACK, within_session=False, aggregation="min"
        )
        width = (high - low).replace(0.0, np.nan)
        return data[["timestamp_utc", "instrument_id"]].assign(factor_value=width)

    def _get_cache_inputs(self) -> dict:
        return {"kind": "breakout_50_width", "lookback": self.LOOKBACK}
