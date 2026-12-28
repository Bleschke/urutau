# Autor: Brian Leschke — https://github.com/bleschke
"""Zonas de interferência de GNSS derivadas do NIC/NACp do ADS-B."""
from __future__ import annotations

from pathlib import Path

import pytest

from app import gnss, store


@pytest.fixture
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(gnss, "DB_PATH", tmp_path / "gnss.db")
    monkeypatch.setattr(gnss, "_conn", None, raising=False)
    (tmp_path / "config.json").write_text('{"gnss_thresh": 7, "gnss_min_alt_ft": 10000}')
    return tmp_path


def _ac(hex_, lat, lon, alt, nav, seen=2.0):
    return {"hex": hex_, "lat": lat, "lon": lon, "alt_baro": alt, "nac_p": nav, "seen_pos": seen}


def test_classify_filters(_data):
    # em cruzeiro, navegação boa -> contado, não degradado
    r = gnss.classify(_ac("a", 39.1, -76.6, 35000, 9), 10000, 7)
    assert r and r[2] == 0
    # navegação degradada
    r = gnss.classify(_ac("b", 39.1, -76.6, 35000, 2), 10000, 7)
    assert r and r[2] == 1
    # no solo -> ignorado
    assert gnss.classify({"hex": "g", "lat": 39.1, "lon": -76.6, "alt_baro": "ground", "nac_p": 2}, 10000, 7) is None
    # baixa altitude -> ignorado
    assert gnss.classify(_ac("l", 39.1, -76.6, 3000, 2), 10000, 7) is None
    # sem NIC/NACp -> ignorado
    assert gnss.classify({"hex": "n", "lat": 39.1, "lon": -76.6, "alt_baro": 35000}, 10000, 7) is None
    # posição velha -> ignorado
    assert gnss.classify(_ac("s", 39.1, -76.6, 35000, 2, seen=99), 10000, 7) is None


def test_ingest_dedups_per_aircraft_per_cell(_data):
    ac = [_ac(f"a{i}", 39.1, -76.6, 35000, 9 if i >= 4 else 2) for i in range(10)]
    assert gnss.ingest({"aircraft": ac}) == 10
    # reprocessar o mesmo quadro não duplica aeronaves
    gnss.ingest({"aircraft": ac})
    res = gnss.cells(hours=24, min_aircraft=3)
    assert len(res["cells"]) == 1
    c = res["cells"][0]
    assert c["total"] == 10 and c["bad"] == 4 and c["frac"] == 0.4
    assert res["summary"]["degraded_cells"] == 1
    assert res["summary"]["worst_frac"] == 0.4


def test_degraded_latches(_data):
    # uma aeronave vista boa e depois degradada no mesmo dia/célula fica degradada
    gnss.ingest({"aircraft": [_ac("x", 39.1, -76.6, 35000, 9)]})
    gnss.ingest({"aircraft": [_ac("x", 39.1, -76.6, 35000, 1)]})
    res = gnss.cells(hours=24, min_aircraft=1)
    assert res["cells"][0]["bad"] == 1


def test_min_aircraft_filters_noise(_data):
    gnss.ingest({"aircraft": [_ac("solo", 10.0, 20.0, 35000, 1)]})
    # uma só aeronave numa célula é ruído com o padrão min_aircraft=3
    assert gnss.cells(hours=24, min_aircraft=3)["cells"] == []
    assert len(gnss.cells(hours=24, min_aircraft=1)["cells"]) == 1


def test_prune_drops_old(_data):
    old = 100 * 86400.0  # dia 100
    gnss.ingest({"aircraft": [_ac("a", 39.1, -76.6, 35000, 2)]}, now=old)
    now = old + (gnss.KEEP_DAYS + 5) * 86400.0
    assert gnss.prune(now=now) >= 1
    assert gnss.cells(hours=24 * 400, min_aircraft=1, now=now)["cells"] == []
