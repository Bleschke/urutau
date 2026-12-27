# Autor: Brian Leschke — https://github.com/bleschke
"""Ajusta o container do ultrafeeder ao que o painel pede: dongle do ADS-B e redes que recebem os dados.

O ultrafeeder só lê a configuração do ambiente, e o ambiente de um container não muda: é preciso recriá-lo.
O novo é uma cópia do atual (imagem, volumes, rede, rótulos do compose) com as variáveis trocadas; o antigo só
é apagado depois que o novo existe. Quem não usa receptores nem feeders pelo painel fica com o do compose.
"""
from __future__ import annotations

import copy
from typing import Any

from . import feeders, sdr, uat

UAT_IN = f"adsb,{uat.NAME},{uat.RAW_PORT},uat_in"


def desired() -> dict[str, str]:
    """Só as variáveis que o painel administra; vazio = não mexer no container."""
    env: dict[str, str] = {}
    if sdr.configured_receivers():
        dev = sdr.adsb_serial() or sdr.sdr_serial()
        if dev:
            env["READSB_RTLSDR_DEVICE"] = dev
    env |= feeders.ultrafeeder_env()
    if sdr._role_serial("uat"):
        env["ULTRAFEEDER_CONFIG"] = ";".join(filter(None, (UAT_IN, env.get("ULTRAFEEDER_CONFIG"))))
        env |= {"ENABLE_978": "yes", "URL_978": f"http://{uat.NAME}/skyaware978"}
    return env


def wanted(current: dict[str, str]) -> dict[str, str]:
    """`desired()` mais a limpeza do UAT que ficou no container depois que o receptor dele mudou de função."""
    env = desired()
    if not sdr._role_serial("uat") and UAT_IN in current.get("ULTRAFEEDER_CONFIG", ""):
        env.setdefault("ULTRAFEEDER_CONFIG",
                       ";".join(p for p in current["ULTRAFEEDER_CONFIG"].split(";") if p and p != UAT_IN))
        env |= {"ENABLE_978": "no", "URL_978": ""}
    return env


def env_dict(container: Any) -> dict[str, str]:
    return dict(e.split("=", 1) for e in container.attrs["Config"].get("Env") or [] if "=" in e)


def outdated(container: Any) -> bool:
    env = env_dict(container)
    return any(env.get(k, "") != v for k, v in wanted(env).items())


def clone_config(attrs: dict[str, Any], changes: dict[str, str]) -> dict[str, Any]:
    """Corpo do POST /containers/create a partir do inspect do container atual."""
    cfg = copy.deepcopy(attrs["Config"])
    env = dict(e.split("=", 1) for e in cfg.get("Env") or [] if "=" in e) | changes
    cfg["Env"] = [f"{k}={v}" for k, v in env.items()]
    cfg.pop("MacAddress", None)
    cfg["HostConfig"] = copy.deepcopy(attrs["HostConfig"])
    short = attrs["Id"][:12]
    nets = {}
    for name, ep in (attrs["NetworkSettings"].get("Networks") or {}).items():
        aliases = [a for a in ep.get("Aliases") or [] if a != short]
        if "ultrafeeder" not in aliases:
            aliases.append("ultrafeeder")  # nome pelo qual a API, o nginx e os feeders o encontram
        nets[name] = {k: ep[k] for k in ("IPAMConfig", "Links", "DriverOpts") if ep.get(k)} | {"Aliases": aliases}
    cfg["NetworkingConfig"] = {"EndpointsConfig": nets}
    return cfg


def sync(container: Any) -> Any:
    """Devolve o container com o ambiente em dia, recriado (e parado) se foi preciso. Síncrono: use to_thread."""
    if not outdated(container):
        return container
    cli = container.client
    name, was_running = container.name, container.status == "running"
    old_name = f"{name}-anterior"
    try:
        cli.containers.get(old_name).remove(force=True)  # sobra de uma troca interrompida
    except Exception:
        pass
    config = clone_config(container.attrs, wanted(env_dict(container)))
    if was_running:
        container.stop(timeout=20)
    container.rename(old_name)
    try:
        new_id = cli.api.create_container_from_config(config, name)["Id"]
    except Exception:
        container.rename(name)
        if was_running:
            container.start()
        raise
    container.remove(v=False, force=True)
    return cli.containers.get(new_id)
