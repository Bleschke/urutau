# Autor: Brian Leschke — https://github.com/bleschke
"""Drone Remote ID (ASTM F3411 / ASD-STAN) — a identificação que os drones são obrigados a transmitir.

Não é interceptação: Remote ID é uma transmissão pública, feita para ser recebida, o equivalente do ADS-B para
drones; inclui a posição do drone e a do operador por exigência de transparência. O problema é só de hardware:
Remote ID vai por Wi-Fi e Bluetooth, não por uma frequência que o RTL-SDR capte. Então fica desligado até você
apontar o hardware: um adaptador Wi-Fi em modo monitor ou um Bluetooth LE. Qualquer receptor de Remote ID pode
mandar as mensagens decodificadas por UDP para a estação (bytes ASTM crus ou JSON); e, se a biblioteca estiver
presente, a estação também varre o Bluetooth LE sozinha.
"""
from __future__ import annotations

import json
import struct
from typing import Any

from . import decoders, obs, store

UDP_PORT = 41544
ID_TYPES = {0: "none", 1: "serial", 2: "CAA", 3: "UTM", 4: "specific"}
UA_TYPES = {0: "none", 1: "avião", 2: "multirotor", 3: "helicóptero", 4: "girocóptero", 5: "asa híbrida",
            6: "ornitóptero", 7: "planador", 8: "balão/dirigível", 9: "paraglider", 10: "kite", 14: "foguete"}


def _i32(b: bytes) -> int:
    return struct.unpack("<i", b)[0]


def _speed(enc: int, mult: bool) -> float:
    return enc * 0.75 + 255 * 0.25 if mult else enc * 0.25


def parse_message(msg: bytes) -> dict[str, Any]:
    """Uma mensagem Remote ID de 25 bytes → campos. Tipos: 0 Basic ID, 1 Location, 4 System, 5 Operator ID."""
    if len(msg) < 25:
        return {}
    mtype = msg[0] >> 4
    out: dict[str, Any] = {}
    if mtype == 0:  # Basic ID
        out["id_type"] = ID_TYPES.get(msg[1] >> 4, str(msg[1] >> 4))
        out["ua_type"] = UA_TYPES.get(msg[1] & 0xF, str(msg[1] & 0xF))
        out["uas_id"] = msg[2:22].split(b"\x00")[0].decode("ascii", "replace").strip() or None
    elif mtype == 1:  # Location / Vector
        status = msg[1]
        ew = bool(status & 0b10)
        mult = bool(status & 0b1)
        out["heading"] = msg[2] + (180 if ew else 0)
        out["speed_ms"] = round(_speed(msg[3], mult), 1)
        out["lat"] = round(_i32(msg[5:9]) / 1e7, 6)
        out["lon"] = round(_i32(msg[9:13]) / 1e7, 6)
        alt = struct.unpack("<H", msg[15:17])[0] * 0.5 - 1000
        out["alt"] = round(alt, 1)
    elif mtype == 4:  # System (operator location)
        out["op_lat"] = round(_i32(msg[2:6]) / 1e7, 6)
        out["op_lon"] = round(_i32(msg[6:10]) / 1e7, 6)
    elif mtype == 5:  # Operator ID
        out["operator_id"] = msg[3:23].split(b"\x00")[0].decode("ascii", "replace").strip() or None
    return out


def parse_pack(data: bytes) -> dict[str, Any]:
    """Um Message Pack (tipo 0xF) ou uma mensagem solta → campos reunidos de um drone."""
    if not data:
        return {}
    fields: dict[str, Any] = {}
    if data[0] >> 4 == 0xF:            # Message Pack: tamanho (25) + contagem + N mensagens
        size = data[1] or 25
        count = data[2]
        body = data[3:]
        for i in range(count):
            fields |= parse_message(body[i * size:i * size + 25])
    else:
        fields = parse_message(data)
    return fields


def ingest(data: bytes) -> bool:
    """Recebe bytes ASTM crus ou uma linha JSON de um receptor externo. Grava o drone (fonte remoteid)."""
    fields: dict[str, Any]
    if data[:1] in (b"{",):
        try:
            fields = json.loads(data)
        except ValueError:
            return False
    else:
        fields = parse_pack(data)
    key = fields.get("uas_id") or fields.get("operator_id")
    if not key:
        return False
    lat, lon = fields.get("lat"), fields.get("lon")
    keep = {k: v for k, v in fields.items() if v is not None}
    try:
        obs.record("remoteid", str(key), keep, lat=lat, lon=lon, alt=fields.get("alt"))
    except Exception as e:
        decoders.log["remoteid"].append(f"api: {e}")
        return False
    return True


def enabled() -> bool:
    return bool(store.load_config().get("remoteid_enabled"))


# ---------- serviço (não usa dongle) ----------

import asyncio  # noqa: E402

_transport: Any = None
_tasks: set[Any] = set()


class _UDP(asyncio.DatagramProtocol):
    def datagram_received(self, data: bytes, addr: Any) -> None:
        try:
            ingest(data)
        except Exception as e:
            decoders.log["remoteid"].append(f"api: {e}")


async def listen(port: int = UDP_PORT) -> None:
    """Porta UDP para um receptor externo de Remote ID (bytes ASTM ou JSON)."""
    global _transport
    loop = asyncio.get_running_loop()
    try:
        _transport, _ = await loop.create_datagram_endpoint(_UDP, local_addr=("0.0.0.0", port))
    except OSError as e:
        decoders.log["remoteid"].append(f"api: UDP {port} indisponível: {e}")


async def ble_loop() -> None:
    """Varre Bluetooth LE por anúncios Remote ID, se o `bleak` e o adaptador existirem. Sem eles, fica parado."""
    while True:
        if not (enabled() and store.load_config().get("remoteid_ble")):
            await asyncio.sleep(10)
            continue
        try:
            from bleak import BleakScanner  # import tardio: biblioteca opcional
        except Exception:
            decoders.log["remoteid"].append("api: Bluetooth LE indisponível (instale 'bleak' e tenha um adaptador)")
            await asyncio.sleep(60)
            continue

        def on_adv(_dev: Any, adv: Any) -> None:
            for uuid, payload in (getattr(adv, "service_data", {}) or {}).items():
                if "fffa" in str(uuid).lower() and len(payload) > 2:
                    ingest(bytes(payload[2:]))  # pula o código de app + contador

        try:
            scanner = BleakScanner(detection_callback=on_adv)
            await scanner.start()
            while enabled() and store.load_config().get("remoteid_ble"):
                await asyncio.sleep(5)
            await scanner.stop()
        except Exception as e:
            decoders.log["remoteid"].append(f"api: Bluetooth LE: {e}")
            await asyncio.sleep(30)


def close() -> None:
    if _transport is not None:
        _transport.close()
