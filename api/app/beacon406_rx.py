# Autor: Brian Leschke — https://github.com/bleschke
"""Lê IQ cru (cu8) do rtl_sdr em 406 MHz, detecta a rajada de uma baliza COSPAS-SARSAT e imprime uma linha
JSON por decodificação. As balizas transmitem ~0,5 s a cada ~50 s.

Roda no fim de um cano: `rtl_sdr ... | python3 -m app.beacon406_rx`.
"""
from __future__ import annotations

import json
import sys
import time

from app import beacon406

WIN_S = 1.2            # janela de análise (uma rajada cabe folgada)
HOP_S = 0.6            # avanço entre janelas (sobreposição p/ não cortar a rajada)
DEDUP_S = 10.0         # a mesma baliza repete; não imprime duas vezes nesse intervalo


def main() -> None:
    win = int(beacon406.RATE * WIN_S) * 2
    hop = int(beacon406.RATE * HOP_S) * 2
    stdin = sys.stdin.buffer
    buf = bytearray()
    last: dict[str, float] = {}
    while True:
        raw = stdin.read(hop)
        if not raw:
            break
        buf += raw
        if len(buf) < win:
            continue
        for p in beacon406.demod(bytes(buf[:win])):
            hid = p.get("hex_id", "")
            if time.time() - last.get(hid, 0) < DEDUP_S:
                continue
            last[hid] = time.time()
            print(json.dumps(p), flush=True)
        del buf[: len(buf) - win + hop]  # mantém sobreposição


if __name__ == "__main__":
    main()
