# Autor: Brian Leschke — https://github.com/bleschke
"""WEFAX: mapeia frequência→cinza e reconstrói uma imagem a partir de um áudio de fax sintético."""
from __future__ import annotations

import numpy as np

from app import wefax


def test_freq_to_gray():
    g = wefax.freq_to_gray(np.array([1500.0, 2300.0, 1900.0]))
    assert g[0] == 0 and g[1] == 255 and 120 < g[2] < 135


def test_instfreq_constant_tone():
    sr = 8000
    t = np.arange(sr) / sr
    f = wefax.instfreq(np.sin(2 * np.pi * 1900 * t), sr)
    assert abs(np.median(f[100:-100]) - 1900) < 5


def _fax_audio(img: np.ndarray, sr: int, lpm: int, ioc: int) -> np.ndarray:
    """Gera o áudio F3C de uma imagem: cada pixel vira uma frequência 1500–2300 Hz."""
    per_line = int(sr * 60 / lpm)
    px = wefax.px_per_line(ioc)
    freqs = []
    for row in img:
        line = np.interp(np.linspace(0, px, per_line, endpoint=False), np.arange(px), row)
        freqs.append(wefax.BLACK_HZ + (line / 255.0) * (wefax.WHITE_HZ - wefax.BLACK_HZ))
    f = np.concatenate(freqs)
    phase = np.cumsum(2 * np.pi * f / sr)
    return np.sin(phase)


def test_decode_reconstructs_image():
    sr, lpm, ioc = 8000, 120, 576
    px = wefax.px_per_line(ioc)
    rng = np.random.default_rng(0)
    # imagem de teste: faixas verticais pretas/brancas
    src = np.zeros((20, px), np.uint8)
    src[:, px // 2:] = 255
    audio = _fax_audio(src, sr, lpm, ioc)
    audio = audio + 0.01 * rng.standard_normal(len(audio))
    img = wefax.decode(audio, sr, lpm, ioc)
    assert img.shape == (20, px)
    # a metade esquerda deve ficar escura e a direita clara
    assert img[:, : px // 2 - 20].mean() < 60
    assert img[:, px // 2 + 20:].mean() > 195


def test_find_phasing_locks_to_line():
    sr, lpm, ioc = 8000, 120, 576
    px = wefax.px_per_line(ioc)
    src = np.zeros((10, px), np.uint8)
    src[:, : int(px * 0.05)] = 255  # pulso de fase branco no início de cada linha
    audio = _fax_audio(src, sr, lpm, ioc)
    shift = wefax.find_phasing(audio, sr, lpm)
    assert 0 <= shift < int(sr * 60 / lpm)
