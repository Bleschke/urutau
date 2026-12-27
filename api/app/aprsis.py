# Autor: Brian Leschke — https://github.com/bleschke
"""Gateway APRS-IS (IGate) só de recepção: o que o receptor de APRS decodifica vai para a rede mundial.

O RTL-SDR não transmite, então nada volta da internet para o rádio; por isso o construtor é `qAO` e não `qAR`.
Regras de aprs-is.net/IGateDetails.aspx: o pacote segue byte a byte, sem repassar o que veio da internet, consultas
genéricas nem o que pede para não ser repassado; a rede cuida das cópias repetidas.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from . import __version__, feeders, store

DEFAULT_SERVER = "rotate.aprs2.net:14580"
TOCALL = "APZURU"  # APZ: programas sem identificador registrado
BLOCK = {b"TCPIP", b"TCPXX", b"NOGATE", b"RFONLY"}
BOGUS = re.compile(rb"(?:WIDE|RELAY|TRACE|TCPIP|TCPXX|NOCALL|N0CALL)", re.I)
CALL_RE = re.compile(r"[A-Z0-9]{3,6}(?:-(?:[1-9]|1[0-5]))?")
IDLE_S = 120.0  # o servidor manda um comentário a cada ~20 s
BEACON_S = 1800.0

status: dict[str, Any] = {"state": "off", "detail": "", "server": "", "sent": 0, "skipped": 0}
_writer: asyncio.StreamWriter | None = None
_loop: asyncio.AbstractEventLoop | None = None
_call = b""


def passcode(call: str) -> int:
    h = 0x73E2
    for i, ch in enumerate(call.upper().split("-")[0]):
        h ^= ord(ch) << (0 if i % 2 else 8)
    return h & 0x7FFF


def check(row: dict[str, Any]) -> str:
    """Erro de preenchimento, ou ""."""
    call = row.get("callsign", "").upper()
    if not CALL_RE.fullmatch(call) or not re.search(r"\d", call):
        return "indicativo inválido: use algo como W3ABC-10"
    if row.get("passcode", "").lstrip("0") != str(passcode(call)):
        return "o passcode do APRS-IS não é o deste indicativo"
    if row.get("server") and feeders.parse_dest(_server(row)) is None:
        return "servidor APRS-IS inválido"
    if row.get("beacon") and store.receiver() is None:
        return "para anunciar o gateway no mapa, defina a localização em Config"
    return ""


def _server(row: dict[str, Any]) -> str:
    s = (row.get("server") or "").strip() or DEFAULT_SERVER
    return s if ":" in s else f"{s}:14580"


def gate(raw: bytes, call: bytes) -> bytes | None:
    """Linha TNC2 ouvida no rádio → linha para o APRS-IS, ou None se não deve ser repassada."""
    line = re.split(rb"[\r\n\0]", raw, maxsplit=1)[0]
    for _ in range(3):
        head, sep, body = line.partition(b":")
        src, gt, path = head.partition(b">")
        if not sep or not gt or not src or not path or not body:
            return None
        hops = path.split(b",")
        if BOGUS.match(src) or any(h.rstrip(b"*").upper() in BLOCK for h in hops[1:]):
            return None
        if body[:1] == b"?":
            return None
        if body[:1] != b"}":
            break
        line = body[1:]  # pacote de terceiro: sai o cabeçalho do rádio e vale o de dentro
    else:
        return None
    # o multimon-ng marca com * todo repetidor já usado; no formato TNC2 só o último leva a marca
    used = [i for i, h in enumerate(hops) if h.endswith(b"*")]
    hops = [h.rstrip(b"*") + (b"*" if used and i == used[-1] else b"") for i, h in enumerate(hops)]
    out = src + b">" + b",".join(hops) + b",qAO," + call + b":" + body
    return out if len(out) <= 510 else None


def beacon(call: bytes, lat: float, lon: float, comment: str) -> bytes:
    """Posição do gateway, com o símbolo de IGate só de recepção (R&)."""
    def dm(v: float, width: int) -> str:
        cents = round(abs(v) * 6000)  # centésimos de minuto, para 59,999' virar o grau seguinte
        return f"{cents // 6000:0{width}d}{cents % 6000 // 100:02d}.{cents % 100:02d}"
    pos = f"!{dm(lat, 2)}{'N' if lat >= 0 else 'S'}R{dm(lon, 3)}{'E' if lon >= 0 else 'W'}&{comment[:40]}"
    return call + f">{TOCALL},TCPIP*:".encode() + pos.encode()


def _write(line: bytes) -> None:
    if _writer is not None and not _writer.is_closing():
        _writer.write(line + b"\r\n")
        status["sent"] += 1


def heard(raw: bytes) -> None:
    """Chamado pelo decodificador (noutra thread) a cada pacote. Sem conexão, descarta: posição velha engana."""
    if status["state"] != "connected" or _loop is None:
        return
    line = gate(raw, _call)
    if line is None:
        status["skipped"] += 1
        return
    _loop.call_soon_threadsafe(_write, line)


def _decoding() -> bool:
    from . import sdr
    return sdr.state.mode == "aprs" or any(rt.mode == "aprs" for rt in sdr.dedicated.values())


def _row() -> dict[str, Any] | None:
    return feeders._on(feeders.load(), "aprsis")


async def _session(row: dict[str, Any]) -> float:
    """Uma conexão, até cair ou a configuração mudar. Devolve quanto esperar antes da próxima."""
    global _writer, _call
    call = row["callsign"].upper()
    host, port = (feeders.parse_dest(_server(row)) or [("", 0)])[0]
    status.update(state="connecting", detail="", server=f"{host}:{port}")
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 20)
    try:
        writer.write(f"user {call} pass {row['passcode']} vers Urutau {__version__}\r\n".encode())
        await writer.drain()
        last_rx, next_beacon = time.monotonic(), 0.0
        pending: asyncio.Task | None = None
        try:
            while True:
                pending = pending or asyncio.create_task(reader.readline())
                done, _ = await asyncio.wait({pending}, timeout=5)
                if done:
                    line, pending = pending.result().decode(errors="replace").strip(), None
                    if not line:
                        if reader.at_eof():
                            status.update(state="error", detail="o servidor encerrou a conexão")
                            return 30
                        continue
                    last_rx = time.monotonic()
                    if "logresp" in line:
                        if " verified" not in line:
                            status.update(state="error", detail=line[:200])
                            return 600
                        _writer, _call = writer, call.encode()
                        status.update(state="connected", detail=line[:200])
                if time.monotonic() - last_rx > IDLE_S:
                    status.update(state="error", detail="o servidor parou de responder")
                    return 15
                if _row() != row:
                    return 0
                pos = store.receiver()
                if row.get("beacon") and pos and status["state"] == "connected" and time.monotonic() >= next_beacon \
                        and _decoding():
                    _write(beacon(call.encode(), pos[0], pos[1], row["beacon"]))
                    next_beacon = time.monotonic() + BEACON_S
        finally:
            if pending:
                pending.cancel()
    finally:
        _writer = None
        writer.close()


async def loop() -> None:
    global _loop
    _loop = asyncio.get_running_loop()
    while True:
        row = _row()
        if row is None:
            status.update(state="off", detail="", server="", sent=0, skipped=0)
            await asyncio.sleep(3)
            continue
        try:
            wait = await _session(row)
        except Exception as e:
            status.update(state="error", detail=f"{type(e).__name__}: {e}"[:200])
            wait = 30
        t0 = time.monotonic()
        while time.monotonic() - t0 < wait and _row() == row:
            await asyncio.sleep(1)
