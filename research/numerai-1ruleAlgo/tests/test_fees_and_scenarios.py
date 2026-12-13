"""Fees and the pre-registered matrix. Both are boundary code, so both get tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from onerule import EntryPolicy, Liquidity, load_scenarios
from onerule.fees import FeeModel
from onerule.scenarios import DEFAULT_PATH, KNOWN_ENTRY, KNOWN_EXIT


def test_a_maker_fill_pays_the_maker_rate_on_its_own_notional():
    fees = FeeModel(maker_rate=0.0002, taker_rate=0.0005)

    assert fees.fee(Liquidity.MAKER, 20000.0, 20.0) == pytest.approx(80.0)
    assert fees.fee(Liquidity.TAKER, 20000.0, 20.0) == pytest.approx(200.0)


def test_a_per_contract_commission_adds_to_the_rate():
    fees = FeeModel(maker_per_contract=2.1, taker_per_contract=2.1)

    assert fees.fee(Liquidity.TAKER, 20000.0, 20.0) == pytest.approx(2.1)
    assert fees.fee(Liquidity.MAKER, 20010.0, 20.0) == pytest.approx(2.1)


def test_a_negative_fee_component_is_refused():
    with pytest.raises(ValueError):
        FeeModel(taker_rate=-0.0001)


def test_the_matrix_loads_with_the_policies_the_engine_implements():
    matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)

    assert matrix.contract_symbol == "NQ"
    assert matrix.contract_multiplier == 20.0
    assert len(matrix.scenarios) >= 10
    assert len(matrix.fingerprint) == 16
    reference = next(row for row in matrix.scenarios if row.name == "reference_no_fees")
    assert reference.execution.fees.taker_rate == 0.0
    assert reference.execution.taker_slippage_ticks == 0
    assert reference.execution.entry is EntryPolicy.STOP_AT_LEVEL


def test_the_matrix_fingerprint_moves_when_the_file_moves(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["scenarios"][0]["taker_slippage_ticks"] = 3
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(document), encoding="utf-8")

    assert load_scenarios(changed).fingerprint != load_scenarios().fingerprint


def test_an_unknown_policy_fails_at_load_time():
    with pytest.raises(ValueError, match="unknown entry policy"):
        load_scenarios(known_entry=("stop_at_level",))


def test_an_unknown_fee_model_fails_at_load_time(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["scenarios"][0]["fees"] = "does_not_exist"
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown fee model"):
        load_scenarios(broken)
