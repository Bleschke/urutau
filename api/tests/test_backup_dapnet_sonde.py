# Autor: Brian Leschke — https://github.com/bleschke
"""Backup/restauração, DAPNET (paging de amador) e previsão de pouso de sonda."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from app import backup, dapnet, obs, sonde_predict, store


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(store, "MARKERS_PATH", tmp_path / "markers.json")
    monkeypatch.setattr(obs, "DB_PATH", tmp_path / "decoders.db")
    monkeypatch.setattr(obs, "_conn", None, raising=False)
    monkeypatch.setattr(dapnet, "CALLS_PATH", tmp_path / "dapnet_calls.json")
    obs.init()
    yield


# ---------- backup ----------

def test_backup_roundtrip(tmp_path: Path):
    (tmp_path / "config.json").write_text('{"gain": 42}')
    (tmp_path / "markers.json").write_text("[1,2]")
    (tmp_path / "decoders.db").write_bytes(b"SQLitefake")
    (tmp_path / "huge.png").write_bytes(b"x" * 10)  # fora da lista: não entra
    data = backup.make()
    info = backup.inspect(data)
    assert info["ok"] and set(info["files"]) == {"config.json", "markers.json", "decoders.db"}
    assert "huge.png" not in info["files"]
    for n in ("config.json", "markers.json", "decoders.db"):
        (tmp_path / n).unlink()
    r = backup.restore(data)
    assert set(r["restored"]) == {"config.json", "markers.json", "decoders.db"}
    assert (tmp_path / "config.json").read_text() == '{"gain": 42}'


def test_restore_ignores_path_traversal_and_unknown(tmp_path: Path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("config.json", "{}")
        z.writestr("../../etc/evil", "pwned")
        z.writestr("random.txt", "nope")
    r = backup.restore(buf.getvalue())
    assert r["restored"] == ["config.json"]
    assert not (tmp_path.parent.parent / "etc" / "evil").exists()
    assert not (tmp_path / "random.txt").exists()


# ---------- DAPNET ----------

def test_dapnet_parses_and_stores():
    dapnet.save_calls({"1234567": {"name": "KB3ABC", "kind": "call"}, "8": {"name": "DL-News", "kind": "rubric"}})
    assert dapnet.ingest("POCSAG1200: Address: 1234567  Function: 3  Alpha:   Hello OM") is True
    assert dapnet.ingest("POCSAG512: Address: 8  Function: 0  Alpha:  DX de W1AW") is True
    assert dapnet.ingest("POCSAG1200: Address: 9999999  Function: 3  Alpha:  ") is False  # vazio
    assert dapnet.ingest("Enabled demodulators: POCSAG1200") is False
    msgs = obs.messages("dapnet", 0, None, None, 50)
    keys = {m["key"]: m for m in msgs}
    assert keys["KB3ABC"]["text"] == "Hello OM"
    assert keys["DL-News"]["data"]["kind"] == "rubric"


def test_dapnet_resolve_unknown_ric():
    dapnet.save_calls({})
    assert dapnet.resolve(500) == {"key": "RIC 500", "kind": "rubric"}
    assert dapnet.resolve(1234567) == {"key": "RIC 1234567", "kind": "call"}


# ---------- sonde prediction ----------

def test_sonde_predict_descending():
    p = sonde_predict.predict({"latitude": 39.0, "longitude": -76.0, "altitude": 10000,
                               "vel_v": -8.0, "vel_h": 15.0, "heading": 90.0})
    assert p and p["from_alt"] == 10000
    assert p["lon"] > -76.0 and abs(p["lat"] - 39.0) < 0.05  # arrastou para leste
    assert 0 < p["seconds"] < 3 * 3600


def test_sonde_predict_skips_ascending_or_incomplete():
    assert sonde_predict.predict({"latitude": 39, "longitude": -76, "altitude": 20000, "vel_v": 5}) is None
    assert sonde_predict.predict({"latitude": 39, "longitude": -76, "altitude": 0, "vel_v": -5}) is None
    assert sonde_predict.predict({"vel_v": -5}) is None
