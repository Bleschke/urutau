# Autor: Brian Leschke — https://github.com/bleschke
"""Acha o desvio de frequência de um canal Inmarsat numa gravação curta de IQ.

O cristal do SDR erra alguns kHz em 1,5 GHz e o demodulador só aceita uns ±300 Hz. Elevado ao quadrado, um sinal
BPSK vira linhas finas no dobro do desvio, separadas pela taxa de símbolos: a posição dá o desvio e a separação
diz que é mesmo o canal procurado (uma portadora qualquer não tem as linhas laterais).
"""
from __future__ import annotations

import numpy as np

RATE = 240_000
LIMIT_HZ = 24_000
_SEG = 1 << 17  # 0,55 s: 1,8 Hz por raia
# distâncias das linhas ao dobro do desvio, por serviço/taxa
LINES: dict[str, tuple[int, ...]] = {"stdc": (0, 1200, -1200), "600": (300, -300), "1200": (600, -600),
                                     "10500": (5250, -5250)}
_WIDTH = {"stdc": 2000, "600": 900, "1200": 1700, "10500": 10500}


def find(iq: bytes, center_hz: int, kind: str, limit: int = 6) -> list[int]:
    """Desvios em Hz, do mais perto do canal ao mais longe. `center_hz`: onde o canal deveria estar na gravação."""
    raw = np.frombuffer(iq[: len(iq) // (2 * _SEG) * (2 * _SEG)], np.uint8)
    if raw.size == 0:
        return []
    z = (raw[0::2].astype(np.float32) - 127.4) + 1j * (raw[1::2].astype(np.float32) - 127.4)
    t = np.arange(_SEG)
    down = (np.hanning(_SEG) * np.exp(-2j * np.pi * center_hz / RATE * t)).astype(np.complex64)
    # filtra em fatias da largura do canal: o quadrado da faixa inteira somaria ruído demais
    half = _WIDTH[kind] / 2 + 600
    step = 1200
    segs = z.reshape(-1, _SEG)
    spec = [np.fft.fft(s * down) for s in segs]
    found: list[tuple[float, float]] = []
    for c in range(-LIMIT_HZ, LIMIT_HZ + 1, step):
        k0 = round(c * _SEG / RATE)
        n = 1 << int(np.ceil(np.log2(4 * half * _SEG / RATE)))
        fs = n * RATE / _SEG
        idx = np.arange(-n // 2, n // 2)
        keep = np.abs(idx * RATE / _SEG) <= half
        power = np.zeros(n)
        for s in spec:
            band = np.where(keep, s[(k0 + idx) % _SEG], 0)
            x = np.fft.ifft(np.fft.ifftshift(band))
            power += np.abs(np.fft.fft(x * x)) ** 2
        power /= np.median(power) + 1e-9
        m = round(step / 2 * 2 * n / fs)  # raias de 2·desvio dentro desta fatia
        k = np.arange(-m, m + 1)
        near = [np.maximum.reduce([power[(k + round(d * n / fs) + j) % n] for j in (-1, 0, 1)]) for d in LINES[kind]]
        score = np.minimum.reduce(near)
        b = int(np.argmax(score))
        found.append((float(score[b]), c + k[b] * fs / n / 2))
    noise = float(np.median([s for s, _ in found]))
    good = sorted((x for x in found if x[0] > max(12.0, 4 * noise)), reverse=True)
    out: list[float] = []
    for _, hz in good:
        if all(abs(hz - o) > 400 for o in out):
            out.append(hz)
    return [round(h) for h in sorted(out[:limit], key=abs)]
