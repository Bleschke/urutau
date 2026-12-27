# Autor: Brian Leschke — https://github.com/bleschke
"""Lê áudio FM cru (s16le mono 22050 Hz) da entrada padrão, detecta two-tones e imprime uma linha JSON por
toque. Com --record, grava os ~30 s de áudio seguintes (o despacho) num WAV em /data/twotone/.

Roda no fim de um cano: `rtl_fm ... | python3 -m app.two_tone_rx [--record]`.
"""
from __future__ import annotations

import json
import sys
import time
import wave
from typing import Any

import numpy as np

from app import two_tone
from app.store import DATA

REC_SECONDS = 30
REC_DIR = DATA / "twotone"
CHUNK = two_tone.WINDOW * 25  # ~0.5 s por leitura


def _record(first: bytes, stdin: Any) -> str:
    REC_DIR.mkdir(parents=True, exist_ok=True)
    path = REC_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}.wav"
    need = REC_SECONDS * two_tone.SAMPLE_RATE * 2
    buf = bytearray(first)
    while len(buf) < need:
        b = stdin.read(need - len(buf))
        if not b:
            break
        buf += b
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(two_tone.SAMPLE_RATE)
        w.writeframes(bytes(buf))
    return path.name


def main() -> None:
    record = "--record" in sys.argv[1:]
    det = two_tone.Detector()
    stdin = sys.stdin.buffer
    buf = bytearray()
    step = two_tone.WINDOW * 2  # bytes por janela (s16le); as janelas têm de ficar contíguas entre leituras
    while True:
        raw = stdin.read(CHUNK * 2)
        if not raw:
            break
        buf += raw
        usable = (len(buf) // step) * step
        if not usable:
            continue
        samples = np.frombuffer(bytes(buf[:usable]), dtype="<i2").astype(np.float32) / 32768.0
        del buf[:usable]
        for ev in det.feed(samples):
            line = {"a": round(ev["a"], 1), "b": round(ev["b"], 1)}
            if record:
                line["wav"] = _record(b"", stdin)
            print(json.dumps(line), flush=True)


if __name__ == "__main__":
    main()
