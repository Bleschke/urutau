# Autor: Brian Leschke — https://github.com/bleschke
"""Detecção de two-tone (Motorola Quick Call II) — o toque que aciona os pagers dos bombeiros/ SAMU.

Isto detecta o despacho de uma corporação: qual par de tons soou e quando, como um scanner mostra. Não lê
mensagens endereçadas a uma pessoa — um two-tone chama uma estação inteira, e o que vem depois é o áudio de
despacho, que nos EUA é aberto e monitorado por norma. Opcionalmente grava esse áudio depois do toque; vem
desligado, porque gravar depende das regras locais.

O par (tom A longo, tom B longo) identifica a corporação; a lista tom→nome fica na configuração.
"""
from __future__ import annotations

import json
from typing import Any

import numpy as np

from . import decoders, obs, sdr, store

SAMPLE_RATE = 22050
DEFAULT_FREQ_MHZ = 154.265  # VHF de despacho é comum nos EUA; cada região tem a sua
WINDOW = 4410                # 200 ms: resolução fina o bastante para separar tons vizinhos
A_MIN_S = 0.6                # tom A ("longo") ~1 s
B_MIN_S = 0.8                # tom B ~3 s
MAX_GAP_S = 0.5             # A e B quase coladas
DOMINANCE = 6.0             # energia do tom / mediana das candidatas
TOL_HZ = 0.015              # 1,5 % (metade do espaçamento) para casar com um tom padrão

# Tons Motorola Quick Call II (grupos A/B), Hz
TONES = [
    288.5, 296.5, 304.7, 313.0, 321.7, 330.5, 339.6, 349.0, 358.6, 368.5, 378.6, 389.0, 399.8, 410.8,
    422.1, 433.7, 445.7, 457.9, 470.5, 483.5, 496.8, 510.5, 524.6, 539.0, 553.9, 569.1, 584.8, 600.9,
    617.4, 634.5, 651.9, 669.9, 688.3, 707.3, 726.8, 746.8, 767.4, 788.5, 810.2, 832.5, 855.5, 879.0,
    903.2, 928.1, 953.7, 979.9, 1006.9, 1034.7, 1063.2, 1092.4, 1122.5, 1153.4, 1185.2, 1217.8, 1251.4,
    1285.8, 1321.2, 1357.6, 1395.0, 1433.4, 1472.9, 1513.5, 1555.2, 1598.0, 1642.0, 1687.2, 1733.7,
    1781.5, 1830.5, 1881.0, 1930.2, 1981.1, 2043.8, 2094.5, 2155.6, 2212.2, 2271.7, 2334.6, 2401.0,
]


_TONES = np.array(TONES)
_CW = 2 * np.cos(2 * np.pi * _TONES / SAMPLE_RATE)  # Goertzel generalizado: na frequência exata do tom


def powers(block: Any) -> Any:
    """Energia de todos os tons de uma vez num bloco (Goertzel vetorizado em numpy)."""
    s1 = np.zeros(len(TONES))
    s2 = np.zeros(len(TONES))
    for x in np.asarray(block, dtype=float):
        s0 = x + _CW * s1 - s2
        s2, s1 = s1, s0
    return (s1 * s1 + s2 * s2 - _CW * s1 * s2) / WINDOW


def snap(freq: float) -> float | None:
    """Casa uma frequência detectada com o tom padrão mais próximo (dentro de TOL_HZ)."""
    best = min(TONES, key=lambda t: abs(t - freq))
    return best if abs(best - freq) <= best * TOL_HZ else None


class Detector:
    """Alimente com blocos de amostras (-1..1). Devolve os pares (A, B) detectados."""

    def __init__(self) -> None:
        self._cur: float | None = None
        self._len = 0.0
        self._pending_a: float | None = None
        self._gap = 0.0

    def feed(self, samples: Any) -> list[dict[str, float]]:
        out: list[dict[str, float]] = []
        for i in range(0, len(samples) - WINDOW + 1, WINDOW):
            tone = self._dominant(samples[i:i + WINDOW])
            out += self._step(tone, WINDOW / SAMPLE_RATE)
        return out

    def _dominant(self, block: Any) -> float | None:
        p = powers(block)
        med = float(np.median(p)) or 1e-12
        j = int(np.argmax(p))
        return float(TONES[j]) if p[j] > DOMINANCE * med else None

    def _step(self, tone: float | None, dt: float) -> list[dict[str, float]]:
        out: list[dict[str, float]] = []
        if tone == self._cur:
            self._len += dt
            return out
        # o tom mudou: "fecha" o segmento anterior
        if self._cur is not None and self._len >= A_MIN_S:
            if (self._pending_a is not None and self._cur != self._pending_a
                    and self._len >= B_MIN_S and self._gap <= MAX_GAP_S):
                out.append({"a": self._pending_a, "b": self._cur})
                self._pending_a = None
            else:
                self._pending_a, self._gap = self._cur, 0.0
        if tone is None and self._pending_a is not None:
            self._gap += self._len  # silêncio curto entre A e B é tolerado
            if self._gap > MAX_GAP_S:
                self._pending_a = None
        self._cur, self._len = tone, dt
        return out


def _pairs(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return cfg.get("two_tone_pairs") or []


def label_for(a: float, b: float, cfg: dict[str, Any] | None = None) -> str:
    """Nome da corporação para o par de tons, da configuração; senão, os próprios tons."""
    cfg = cfg or store.load_config()
    for p in _pairs(cfg):
        try:
            if abs(float(p["a"]) - a) <= 3 and abs(float(p["b"]) - b) <= 3:
                return str(p.get("label") or f"{a:.0f}/{b:.0f}")
        except (KeyError, TypeError, ValueError):
            continue
    return f"{a:.0f}/{b:.0f} Hz"


def ingest(line: str) -> bool:
    """Linha JSON do detector: {"a":Hz,"b":Hz}. Grava o toque como evento (fonte twotone)."""
    try:
        o = json.loads(line)
        a, b = float(o["a"]), float(o["b"])
    except (ValueError, KeyError, TypeError):
        return False
    label = label_for(a, b)
    obs.record("twotone", label, {"a": round(a, 1), "b": round(b, 1)},
               text=f"{label} · {a:.1f}/{b:.1f} Hz", keep_message=True)
    return True


async def start(rt: sdr.Runtime, freq: float, gain: float) -> str:
    """rtl_fm (FM) → detector Python, que imprime uma linha por toque detectado."""
    obs.start_session("twotone")
    rec = "--record" if store.load_config().get("two_tone_record") else ""
    cmd = (f"rtl_fm {' '.join(sdr.device_args('rtl_fm', rt))} -f {round(freq * 1e6)} -M fm "
           f"-s {SAMPLE_RATE} -g {gain:g} - | python3 -u -m app.two_tone_rx {rec}")
    sink = decoders.log["twotone"]

    def on_line(line: str) -> None:
        line = line.strip()
        if not ingest(line) and line and not line.startswith("{"):
            sink.append(line[:200])

    await sdr.start_lines("twotone", cmd, on_line, {"freq_mhz": freq, "gain": gain}, sink, "two-tone", rt=rt)
    return ""
