"""The frozen strategy file is the source of every parameter, so it gets its own tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from onerule import load_strategy
from onerule.strategy import DEFAULT_PATH


def test_the_frozen_strategy_carries_the_source_parameters():
    strategy = load_strategy()

    assert strategy.config.lookback == 50
    assert strategy.config.risk_dollars == 1000.0
    assert strategy.config.max_entries_per_trade_date == 2
    assert strategy.bar_seconds == 1800
    assert len(strategy.fingerprint) == 16
    assert strategy.source_url.startswith("https://breakouttradingacademy.com/")


def test_the_fingerprint_moves_when_the_file_moves(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["parameters"]["lookback_bars"] = 40
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(document), encoding="utf-8")

    assert load_strategy(changed).fingerprint != load_strategy().fingerprint
    assert load_strategy(changed).config.lookback == 40


def test_the_file_cannot_raise_a_hard_limit(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["parameters"]["risk_dollars"] = 2000.0
    too_risky = tmp_path / "risky.json"
    too_risky.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        load_strategy(too_risky)


def test_the_file_cannot_raise_the_daily_cap(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["parameters"]["max_entries_per_trade_date"] = 5
    too_many = tmp_path / "many.json"
    too_many.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        load_strategy(too_many)
