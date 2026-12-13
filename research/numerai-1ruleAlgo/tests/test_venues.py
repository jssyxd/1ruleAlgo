"""The venue table is boundary data, so it gets its own tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from onerule.venues import DEFAULT_PATH, load_venues


def test_the_venue_table_loads_with_every_published_rate():
    table = load_venues()

    assert table.read_on == "2026-12-05"
    assert len(table.venues) >= 15
    assert len(table.fingerprint) == 16
    assert all(venue.source for venue in table.venues.values())


def test_a_venue_carries_its_rates_and_its_delays():
    table = load_venues()

    lighter = table.venues["lighter_standard"]
    assert lighter.fees.maker_rate == 0.0
    assert lighter.fees.taker_rate == 0.0
    assert lighter.maker_place_delay_ms == 0
    assert lighter.taker_place_delay_ms == 300
    assert lighter.cancel_delay_ms == 300
    assert "post-only" in lighter.note

    perp = table.venues["binance_perp"]
    assert perp.fees.maker_rate == pytest.approx(0.0002)
    assert perp.fees.taker_rate == pytest.approx(0.0005)
    assert perp.market == "perpetual"


def test_the_venue_fingerprint_moves_when_the_file_moves(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["venues"]["mexc_futures"]["taker_rate"] = 0.0003
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(document), encoding="utf-8")

    assert load_venues(changed).fingerprint != load_venues().fingerprint


def test_a_venue_without_a_source_is_refused(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["venues"]["mexc_futures"]["source"] = ""
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="no source"):
        load_venues(broken)


def test_a_venue_with_a_negative_delay_is_refused(tmp_path: Path):
    document = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    document["venues"]["lighter_standard"]["cancel_delay_ms"] = -1
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="negative delay"):
        load_venues(broken)
