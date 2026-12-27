# Autor: Brian Leschke — https://github.com/bleschke
"""DAPNET — a rede de paging de radioamadores (POCSAG numa faixa de amador, 439,9875 MHz por padrão).

É rádio amador: operadores licenciados se chamam por indicativo numa rede aberta, e a regra do serviço amador
proíbe ofuscar o conteúdo. Fica no mesmo grupo do APRS, do AIS e do ADS-B que a estação já decodifica — tudo
transmitido em claro em faixas feitas para serem recebidas por qualquer um. Não é um decodificador de pager
comercial: a frequência padrão é a de amador e os RICs são resolvidos para indicativos e canais de notícias
(rubricas) pela lista pública da DAPNET.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import decoders, obs, sdr, store

DEFAULT_FREQ_MHZ = 439.9875
SAMPLE_RATE = 22050
# RICs de rubrica (canais de notícias) da DAPNET: faixa baixa reservada; acima são indicativos
RUBRIC_MAX_RIC = 2000
CALLS_PATH = store.DATA / "dapnet_calls.json"

# POCSAG1200: Address:  1234567  Function: 3  Alpha:   texto   (Numeric: para dígitos)
_LINE = re.compile(r"POCSAG(\d+):\s*Address:\s*(\d+)\s*Function:\s*(\d+)\s*(Alpha|Numeric|Skyper):\s?(.*)", re.I)


def _calls() -> dict[str, Any]:
    try:
        return json.loads(CALLS_PATH.read_text())
    except (OSError, ValueError):
        return {}


def resolve(ric: int) -> dict[str, Any]:
    """RIC → {name, kind}. Usa a lista pública em cache (dapnet_calls.json); sem ela, mostra o RIC cru."""
    table = _calls()
    hit = table.get(str(ric))
    if isinstance(hit, dict) and hit.get("name"):
        return {"key": hit["name"], "kind": hit.get("kind") or "call"}
    if isinstance(hit, str):
        return {"key": hit, "kind": "call"}
    kind = "rubric" if ric <= RUBRIC_MAX_RIC else "call"
    return {"key": f"RIC {ric}", "kind": kind}


def parse_line(line: str) -> dict[str, Any] | None:
    m = _LINE.search(line)
    if not m:
        return None
    baud, ric, func, kind, text = m.groups()
    text = text.strip()
    if not text:
        return None
    info = resolve(int(ric))
    return {"ric": int(ric), "baud": int(baud), "function": int(func), "format": kind.lower(),
            "text": text, **info}


def ingest(line: str) -> bool:
    """Uma linha do multimon-ng. Guarda a página no banco de observações (fonte dapnet). Devolve se gravou."""
    p = parse_line(line)
    if p is None:
        return False
    try:
        obs.record("dapnet", p["key"], {"ric": p["ric"], "kind": p["kind"], "baud": p["baud"],
                                        "format": p["format"]}, text=p["text"][:600], keep_message=True)
    except Exception as e:
        decoders.log["dapnet"].append(f"api: {e}")
        return False
    return True


async def start(rt: sdr.Runtime, freq: float, gain: float) -> str:
    """rtl_fm (FM estreito) → multimon-ng, decodificando POCSAG em 512, 1200 e 2400 baud."""
    obs.start_session("dapnet")
    cmd = (f"rtl_fm {' '.join(sdr.device_args('rtl_fm', rt))} -f {round(freq * 1e6)} -M fm "
           f"-s {SAMPLE_RATE} -g {gain:g} - | "
           f"multimon-ng -a POCSAG512 -a POCSAG1200 -a POCSAG2400 -f alpha -t raw -")
    sink = decoders.log["dapnet"]

    def on_line(line: str) -> None:
        line = line.strip()
        if not ingest(line) and line and "POCSAG" not in line and "Enabled" not in line:
            sink.append(line[:200])

    await sdr.start_lines("dapnet", cmd, on_line, {"freq_mhz": freq, "gain": gain}, sink, "multimon-ng", rt=rt)
    return ""


def save_calls(table: dict[str, Any]) -> int:
    CALLS_PATH.write_text(json.dumps(table))
    return len(table)
