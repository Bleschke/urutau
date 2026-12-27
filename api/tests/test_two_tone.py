# Autor: Brian Leschke — https://github.com/bleschke
"""Detector de two-tone (Quick Call II): acha o par A/B num áudio sintético e nomeia a corporação."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from app import obs, store, two_tone


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(store, "MARKERS_PATH", tmp_path / "markers.json")
    monkeypatch.setattr(obs, "DB_PATH", tmp_path / "decoders.db")
    monkeypatch.setattr(obs, "_conn", None, raising=False)
    obs.init()
    yield


def _tone(freq: float, secs: float) -> np.ndarray:
    t = np.arange(int(secs * two_tone.SAMPLE_RATE)) / two_tone.SAMPLE_RATE
    return 0.6 * np.sin(2 * np.pi * freq * t)


def _silence(secs: float) -> np.ndarray:
    return np.zeros(int(secs * two_tone.SAMPLE_RATE))


def test_detects_pair():
    a, b = two_tone.TONES[10], two_tone.TONES[40]  # 378.6, 707.3
    rng = np.random.default_rng(0)
    audio = np.concatenate([_silence(0.5), _tone(a, 1.0), _tone(b, 3.0), _silence(0.5)])
    audio = audio + 0.02 * rng.standard_normal(len(audio))
    events = two_tone.Detector().feed(audio)
    assert len(events) == 1
    assert two_tone.snap(events[0]["a"]) == a and two_tone.snap(events[0]["b"]) == b


def test_single_long_tone_is_not_a_pair():
    audio = np.concatenate([_silence(0.3), _tone(two_tone.TONES[5], 4.0), _silence(0.3)])
    assert two_tone.Detector().feed(audio) == []


def test_noise_only():
    rng = np.random.default_rng(1)
    assert two_tone.Detector().feed(0.3 * rng.standard_normal(5 * two_tone.SAMPLE_RATE)) == []


def test_snap_and_label():
    assert two_tone.snap(707.0) == 707.3
    assert two_tone.snap(3000.0) is None  # longe de qualquer tom padrão
    store.save_config({"two_tone_pairs": [{"a": 378.6, "b": 707.3, "label": "Estação 12"}]})
    assert two_tone.label_for(378.6, 707.3) == "Estação 12"
    assert two_tone.label_for(288.5, 296.5).endswith("Hz")


def test_ingest_stores_event():
    assert two_tone.ingest(json.dumps({"a": 378.6, "b": 707.3})) is True
    assert two_tone.ingest("rtl_fm noise line") is False
    m = obs.messages("twotone", 0, None, None, 10)
    assert len(m) == 1 and "378" in m[0]["text"]
