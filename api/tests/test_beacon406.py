# Autor: Brian Leschke — https://github.com/bleschke
"""Balizas 406 COSPAS-SARSAT: BCH, parse dos campos, posição aproximada e demod de um sinal sintético."""
from __future__ import annotations

import numpy as np

from app import beacon406 as b


def test_bch_parity_roundtrip():
    bits = [1, 0, 1, 1, 0, 0, 1] * 8 + [0, 1, 0, 1, 0]
    par = b.bch_parity(bits, b.BCH1_GEN)
    assert len(par) == 21
    assert b.bch_parity(bits, b.BCH1_GEN) == par  # determinístico
    assert b.bch_parity(bits + par, b.BCH1_GEN) == [0] * 21  # síndrome zero no código completo


def test_encode_parse_fields():
    ident = [int(x) for x in f"{0xABCD12:024b}"]
    frame = b.encode(710, 0b0010, ident, test=False)  # Brasil, EPIRB
    p = b.parse(frame)
    assert p["country"] == 710 and p["country_name"] == "Brasil"
    assert p["protocol"].startswith("EPIRB") and p["bch_ok"] and not p["test"]
    assert len(p["hex_id"]) == 15
    assert "lat" not in p  # sem posição neste quadro


def test_encode_parse_position_and_test_flag():
    frame = b.encode(338, 0b0110, [1] * 24, test=True, lat=39.25, lon=-76.5)  # EUA, PLB, teste
    p = b.parse(frame)
    assert p["test"] and p["protocol"].startswith("PLB")
    assert abs(p["lat"] - 39.25) < 0.3 and abs(p["lon"] + 76.5) < 0.3
    assert p["pos_coarse"]


def _modulate(frame: list[int], rate: int, offset_hz: float, snr_db: float) -> bytes:
    sps = rate / (b.BIT_RATE * 2)
    half = []
    for bit in frame:
        half += [1, 0] if bit else [0, 1]  # biphase-L
    pre = np.ones(int(rate * 0.16))  # 160 ms de portadora pura
    phase = np.concatenate([np.zeros(len(pre))] + [np.full(int(sps), 1.1 if h else -1.1) for h in half])
    z = np.exp(1j * phase)
    z = np.concatenate([np.zeros(int(rate * 0.05)), z, np.zeros(int(rate * 0.05))])  # silêncio em volta
    z = z * np.exp(2j * np.pi * offset_hz / rate * np.arange(z.size))
    rng = np.random.default_rng(0)
    nv = 10 ** (-snr_db / 10)
    z = z + np.sqrt(nv / 2) * (rng.standard_normal(z.size) + 1j * rng.standard_normal(z.size))
    z = z / np.abs(z).max() * 110
    iq = np.empty(2 * z.size, np.uint8)
    iq[0::2] = np.clip(z.real + 127.5, 0, 255)
    iq[1::2] = np.clip(z.imag + 127.5, 0, 255)
    return iq.tobytes()


def test_demod_synthetic():
    frame = b.encode(710, 0b0010, [int(x) for x in f"{0x5A5A5A:024b}"], lat=12.5, lon=-45.0)
    iq = _modulate(frame, b.RATE, offset_hz=1500, snr_db=25)
    got = b.demod(iq)
    assert got, "nenhuma baliza decodificada"
    p = got[0]
    assert p["country"] == 710 and p["protocol"].startswith("EPIRB") and p["bch_ok"]
    assert abs(p["lat"] - 12.5) < 0.3 and abs(p["lon"] + 45.0) < 0.3


def test_demod_noise_only():
    rng = np.random.default_rng(2)
    z = (rng.standard_normal(b.RATE) + 1j * rng.standard_normal(b.RATE)) * 30
    iq = np.empty(2 * z.size, np.uint8)
    iq[0::2] = np.clip(z.real + 127.5, 0, 255)
    iq[1::2] = np.clip(z.imag + 127.5, 0, 255)
    assert b.demod(iq.tobytes()) == []
