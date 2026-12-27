# Autor: Brian Leschke — https://github.com/bleschke
"""Remote ID (ASTM F3411): parse das mensagens e de um message pack, e ingestão."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from app import obs, remoteid, store


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(store, "MARKERS_PATH", tmp_path / "markers.json")
    monkeypatch.setattr(obs, "DB_PATH", tmp_path / "decoders.db")
    monkeypatch.setattr(obs, "_conn", None, raising=False)
    obs.init()
    yield


def _basic(uas_id: str) -> bytes:
    m = bytes([0x02, (1 << 4) | 2]) + uas_id.encode().ljust(20, b"\x00")
    return m[:25].ljust(25, b"\x00")


def _loc(lat: float, lon: float, alt: float, heading: int, speed: float) -> bytes:
    m = bytearray(25)
    m[0] = 0x12
    m[1] = 0
    m[2] = heading
    m[3] = int(speed / 0.25)
    m[5:9] = struct.pack("<i", round(lat * 1e7))
    m[9:13] = struct.pack("<i", round(lon * 1e7))
    m[15:17] = struct.pack("<H", round((alt + 1000) / 0.5))
    return bytes(m)


def _system(op_lat: float, op_lon: float) -> bytes:
    m = bytearray(25)
    m[0] = 0x42
    m[2:6] = struct.pack("<i", round(op_lat * 1e7))
    m[6:10] = struct.pack("<i", round(op_lon * 1e7))
    return bytes(m)


def _pack(*msgs: bytes) -> bytes:
    return bytes([0xF0, 25, len(msgs)]) + b"".join(msgs)


def test_parse_messages():
    assert remoteid.parse_message(_basic("DRONE123"))["uas_id"] == "DRONE123"
    loc = remoteid.parse_message(_loc(39.5, -76.5, 120.0, 90, 12.0))
    assert abs(loc["lat"] - 39.5) < 1e-4 and abs(loc["lon"] + 76.5) < 1e-4
    assert abs(loc["alt"] - 120.0) < 1 and loc["heading"] == 90 and abs(loc["speed_ms"] - 12.0) < 0.3
    assert abs(remoteid.parse_message(_system(39.4, -76.4))["op_lat"] - 39.4) < 1e-4


def test_parse_pack_and_ingest():
    pack = _pack(_basic("SKY-9"), _loc(1.0, 2.0, 50.0, 10, 4.0), _system(1.1, 2.1))
    f = remoteid.parse_pack(pack)
    assert f["uas_id"] == "SKY-9" and f["op_lat"] == 1.1 and f["lat"] == 1.0
    assert remoteid.ingest(pack) is True
    o = obs.objects("remoteid")
    assert o[0]["key"] == "SKY-9" and o[0]["lat"] == 1.0
    assert o[0]["data"]["ua_type"] == "multirotor"


def test_ingest_json_feed():
    assert remoteid.ingest(json.dumps({"uas_id": "EXT-1", "lat": 5.0, "lon": 6.0, "alt": 30}).encode()) is True
    assert obs.objects("remoteid")[0]["key"] == "EXT-1"
    assert remoteid.ingest(b"\x00" * 25) is False  # sem id
