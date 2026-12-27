# Autor: Brian Leschke — https://github.com/bleschke
"""Recebe WEFAX e grava as cartas como PNG. Lê da entrada padrão áudio (s16le mono) de um receptor SSB, ou IQ
cru (cu8) de um RTL-SDR em amostragem direta — neste caso faz a demodulação SSB aqui (experimental, não testado
com sinal real).

Segmenta por tom: começa a carta no tom de partida (~300 Hz) e fecha no tom de parada (~450 Hz) ou no limite de
tempo; então alinha a fase e salva a imagem.

Uso: `... | python3 -m app.wefax_rx --audio --rate 12000`  ou  `rtl_sdr -D 2 ... | python3 -m app.wefax_rx --iq --rate 250000`.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import numpy as np

from app import wefax

AUDIO_SR = 12000
MAX_PAGE_S = 20 * 60
TONE_HOLD_S = 2.0


def goertzel_power(block: np.ndarray, freq: float, sr: int) -> float:
    k = int(0.5 + len(block) * freq / sr)
    w = 2 * np.pi * k / len(block)
    cw = 2 * np.cos(w)
    s1 = s2 = 0.0
    for x in block:
        s0 = x + cw * s1 - s2
        s2, s1 = s1, s0
    return s1 * s1 + s2 * s2 - cw * s1 * s2


def ssb_to_audio(iq: np.ndarray, sr: int, sideband: str, out_sr: int = AUDIO_SR) -> np.ndarray:
    """Demodula SSB de um IQ em banda base: usa o sinal analítico e decima para o áudio (experimental)."""
    step = max(1, sr // out_sr)
    a = iq[::step]
    audio = a.real if sideband == "usb" else a.imag
    return audio.astype(np.float32)


def read_block(stream: Any, n: int, iq: bool) -> np.ndarray | None:
    raw = stream.read(n * (2 if iq else 2))
    if not raw:
        return None
    if iq:
        u = np.frombuffer(raw, np.uint8).astype(np.float32) - 127.4
        return u[0::2] + 1j * u[1::2]
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", action="store_true")
    ap.add_argument("--iq", action="store_true")
    ap.add_argument("--rate", type=int, default=AUDIO_SR)
    ap.add_argument("--sideband", default="usb")
    ap.add_argument("--lpm", type=int, default=wefax.DEFAULT_LPM)
    ap.add_argument("--ioc", type=int, default=wefax.DEFAULT_IOC)
    a = ap.parse_args()
    iq = a.iq
    sr = AUDIO_SR if iq else a.rate
    stdin = sys.stdin.buffer
    page: list[np.ndarray] = []
    in_page = False
    hold = 0.0
    chunk = a.rate // 2  # ~0.5 s
    while True:
        blk = read_block(stdin, chunk, iq)
        if blk is None:
            break
        audio = ssb_to_audio(blk, a.rate, a.sideband) if iq else blk
        if len(audio) < 64:
            continue
        start = goertzel_power(audio, wefax.START_HZ, sr)
        stop = goertzel_power(audio, wefax.STOP_HZ, sr)
        base = goertzel_power(audio, 1900.0, sr) + 1e-9
        if not in_page and start > 3 * base:
            in_page, page, hold = True, [], 0.0
            continue
        if in_page:
            page.append(audio)
            secs = sum(len(p) for p in page) / sr
            hold = hold + len(audio) / sr if stop > 3 * base else 0.0
            if hold >= TONE_HOLD_S or secs >= MAX_PAGE_S:
                buf = np.concatenate(page)
                off = wefax.find_phasing(buf, sr, a.lpm)
                img = wefax.decode(buf, sr, a.lpm, a.ioc, offset=off)
                name = wefax.save_image(img)
                if name:
                    print(json.dumps({"img": name, "lines": int(img.shape[0])}), flush=True)
                in_page, page = False, []


if __name__ == "__main__":
    main()
