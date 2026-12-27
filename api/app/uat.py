# Autor: Brian Leschke — https://github.com/bleschke
"""UAT em 978 MHz (só nos EUA): dump978 num container próprio, com um receptor só para ele.

O ultrafeeder lê a saída dele (`uat_in`, ver ufenv.py): os aviões de 978 aparecem no mesmo mapa, no registro e nos
feeders que os de 1090. O dump978 procura o dongle pelo serial exato.
"""
from __future__ import annotations

import os
import re
from typing import Any

import httpx

from . import store

IMAGE = "ghcr.io/sdr-enthusiasts/docker-dump978:latest"
NAME = "urutau-dump978"
RAW_PORT = 30978


def _container() -> Any:
    from . import sdr
    return sdr._docker().containers.get(NAME)


def status() -> dict[str, Any]:
    try:
        c = _container()
        return {"running": c.status == "running", "status": c.status}
    except Exception:
        return {"running": False, "status": "ausente"}


def logs(n: int = 12) -> list[str]:
    try:
        text = _container().logs(tail=n).decode(errors="replace")
    except Exception:
        return []
    return [ln[:300] for ln in re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines() if ln.strip()]


def stop() -> None:
    try:
        _container().remove(force=True)
    except Exception:
        pass


def start(serial: str, gain: float | None) -> None:
    from . import sdr
    stop()
    env = {"TZ": os.environ.get("TZ", "UTC"), "DUMP978_RTLSDR_DEVICE": serial,
           "DUMP978_SDR_GAIN": "autogain" if gain is None else f"{gain:g}"}
    pos = store.receiver()
    if pos:
        env |= {"LAT": str(pos[0]), "LON": str(pos[1])}
    net = next(iter(sdr._self_container().attrs["NetworkSettings"]["Networks"]))
    sdr._docker().containers.run(
        IMAGE, name=NAME, hostname=NAME, detach=True, network=net, environment=env,
        volumes={"/dev/bus/usb": {"bind": "/dev/bus/usb", "mode": "rw"},
                 "urutau_dump978": {"bind": "/var/globe_history", "mode": "rw"}},  # guarda o ganho automático
        device_cgroup_rules=["c 189:* rwm"], tmpfs={"/run": "exec,size=64M", "/tmp": "size=64M", "/var/log": "size=32M"},
        labels={"urutau": "dump978"},
        log_config={"type": "json-file", "config": {"max-size": "5m", "max-file": "1"}})


async def aircraft() -> int | None:
    """Quantas aeronaves o dump978 vê agora; None se ele ainda não responde."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as c:
            r = await c.get(f"http://{NAME}/skyaware978/data/aircraft.json")
            r.raise_for_status()
            return len(r.json().get("aircraft") or [])
    except Exception:
        return None
