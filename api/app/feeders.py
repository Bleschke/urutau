# Autor: Brian Leschke — https://github.com/bleschke
"""Envio opcional dos dados da estação para redes públicas. Tudo desligado por padrão.

- ADS-B, redes abertas: o próprio ultrafeeder envia (ULTRAFEEDER_CONFIG, ver ufenv.py).
- ADS-B, redes com programa próprio (Flightradar24, FlightAware…): um container por rede, lendo o Beast do
  ultrafeeder na rede interna do compose.
- Radiossondas, AIS e ACARS/VDL2: opções a mais no decodificador que já está rodando.

As chaves ficam em /data/feeders.json, fora do config.json, que o painel mostra a quem só pode ler.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import socket
import threading
import time
import uuid
from typing import Any

from . import store, uat

PATH = store.DATA / "feeders.json"
REG = "ghcr.io/sdr-enthusiasts/"
MASK = "••••••"

# campos: (nome, rótulo, obrigatório, secreto)
Field = tuple[str, str, bool, bool]
KEY_AUTO: Field = ("key", "Chave (vazia = criar uma nova)", False, True)

CATALOG: list[dict[str, Any]] = [
    {"id": "fr24", "name": "Flightradar24", "group": "adsb", "url": "https://www.flightradar24.com/account/data-sharing",
     "fields": [("key", "Chave de compartilhamento", True, True), ("uat", "Chave UAT, só com 978 MHz (opcional)", False, True)],
     "image": REG + "docker-flightradar24:latest", "env": {"FR24KEY": "key"}, "fixed": {"MLAT": "no"},
     "signup": "docker run -it --rm --entrypoint /usr/bin/fr24feed ghcr.io/sdr-enthusiasts/docker-flightradar24:latest"
               " --signup --configfile=/tmp/config.txt"},
    {"id": "piaware", "name": "FlightAware (PiAware)", "group": "adsb", "url": "https://flightaware.com/adsb/piaware/claim",
     "fields": [KEY_AUTO], "image": REG + "docker-piaware:latest", "env": {"FEEDER_ID": "key"},
     "tmpfs": {"/run": "exec,size=64M", "/var/log": ""}, "auto_key": r"my feeder ID is ([0-9a-fA-F-]{36})"},
    {"id": "airnav", "name": "AirNav Radar", "group": "adsb", "url": "https://www.airnavradar.com/raspberry-pi/claim",
     "fields": [KEY_AUTO], "image": REG + "docker-airnavradar:latest", "env": {"SHARING_KEY": "key"},
     "location": True, "auto_key": r"Your new key is ([0-9a-zA-Z]{20,})"},
    {"id": "planefinder", "name": "Plane Finder", "group": "adsb", "url": "https://planefinder.net/sharing/create-sharecode",
     "fields": [("key", "Código de compartilhamento", True, True)],
     "image": REG + "docker-planefinder:latest", "env": {"SHARECODE": "key"}, "location": True},
    {"id": "opensky", "name": "OpenSky Network", "group": "adsb", "url": "https://opensky-network.org",
     "fields": [("user", "Usuário", True, False), KEY_AUTO],
     "image": REG + "docker-opensky-network:latest", "env": {"OPENSKY_USERNAME": "user", "OPENSKY_SERIAL": "key"},
     "location": True, "auto_key": r"Got a new serial number: (-?\d+)"},
    {"id": "adsblol", "name": "adsb.lol", "group": "adsb", "url": "https://adsb.lol", "fields": [],
     "beast": ("in.adsb.lol", 30004), "mlat": ("in.adsb.lol", 31090)},
    {"id": "adsbfi", "name": "adsb.fi", "group": "adsb", "url": "https://adsb.fi", "fields": [],
     "beast": ("feed.adsb.fi", 30004), "mlat": ("feed.adsb.fi", 31090)},
    {"id": "airplaneslive", "name": "airplanes.live", "group": "adsb", "url": "https://airplanes.live/myfeed", "fields": [],
     "beast": ("feed.airplanes.live", 30004), "mlat": ("feed.airplanes.live", 31090)},
    {"id": "adsbx", "name": "ADSBexchange", "group": "adsb", "url": "https://www.adsbexchange.com/myip/", "fields": [],
     "beast": ("feed1.adsbexchange.com", 30004), "mlat": ("feed.adsbexchange.com", 31090)},
    {"id": "planespotters", "name": "Planespotters.net", "group": "adsb", "url": "https://www.planespotters.net/feed/status",
     "fields": [], "beast": ("feed.planespotters.net", 30004), "mlat": ("mlat.planespotters.net", 31090)},
    {"id": "theairtraffic", "name": "TheAirTraffic", "group": "adsb", "url": "https://theairtraffic.com", "fields": [],
     "beast": ("feed.theairtraffic.com", 30004), "mlat": ("feed.theairtraffic.com", 31090)},
    {"id": "sondehub", "name": "SondeHub", "group": "sonde", "url": "https://sondehub.org",
     "fields": [("callsign", "Indicativo ou nome da estação", True, False), ("antenna", "Antena", False, False),
                ("email", "E-mail de contato", False, True)]},
    {"id": "aiscatcher", "name": "aiscatcher.org", "group": "ais", "url": "https://www.aiscatcher.org",
     "fields": [("key", "Chave (opcional)", False, True)]},
    {"id": "aisudp", "name": "MarineTraffic, AISHub, VesselFinder…", "group": "ais", "url": "",
     "fields": [("dest", "Destinos UDP (host:porta, separados por vírgula)", True, True)]},
    {"id": "aprsis", "name": "APRS-IS", "group": "aprs", "url": "https://aprs.fi",
     "fields": [("callsign", "Indicativo com SSID (ex.: W3ABC-10)", True, False), ("passcode", "Passcode do APRS-IS", True, True),
                ("server", "Servidor (vazio = rotate.aprs2.net)", False, False),
                ("beacon", "Texto do gateway no mapa (vazio = não enviar a posição)", False, False)]},
    {"id": "airframes", "name": "Airframes.io", "group": "datalink", "url": "https://app.airframes.io",
     "fields": [("ident", "Identificação da estação (ex.: XX-KBWI1)", True, False)]},
]
BY_ID = {c["id"]: c for c in CATALOG}
DECODER_FEEDERS = {"ais": ("aiscatcher", "aisudp"), "acars": ("airframes",), "vdl2": ("airframes",), "sonde": ("sondehub",)}

_file_lock = threading.Lock()
_wake = asyncio.Event()
_runtime: dict[str, dict[str, str]] = {}  # id → {state, detail} do container


# ---------- configuração ----------

def load() -> dict[str, Any]:
    try:
        d = json.loads(PATH.read_text())
        return {"station": dict(d.get("station") or {}), "items": dict(d.get("items") or {})}
    except (OSError, ValueError, AttributeError):
        return {"station": {}, "items": {}}


def _write(d: dict[str, Any]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(PATH)


def _text(v: Any, limit: int = 120) -> str:
    """Valores vão para sed, variáveis de ambiente e linha de comando: só caracteres sem significado ali."""
    return re.sub(r"[^\w @.,:+/\-]", "", str(v or ""), flags=re.UNICODE).strip()[:limit]


def parse_dest(text: str) -> list[tuple[str, int]] | None:
    """"host:porta, host:porta" → lista; None se algum destino é inválido."""
    out = []
    for part in filter(None, (p.strip() for p in str(text or "").split(","))):
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9.\-]*):(\d{1,5})", part)
        if not m or not 0 < int(m[2]) < 65536:
            return None
        out.append((m[1], int(m[2])))
    return out[:8]


def save(station: dict[str, Any], items: dict[str, dict[str, Any]]) -> str:
    """Grava o que veio do painel. Devolve "" ou a mensagem de erro."""
    from . import aprsis  # import tardio: aprsis importa feeders
    with _file_lock:
        cur = load()
        st = {
            "name": re.sub(r"[^A-Za-z0-9_-]", "_", _text(station.get("name"), 32)),
            "alt_m": station.get("alt_m"),
            "mlat": bool(station.get("mlat")),
            "uuid": cur["station"].get("uuid") or str(uuid.uuid4()),
        }
        if st["alt_m"] is not None:
            st["alt_m"] = float(st["alt_m"])
            if not -430 <= st["alt_m"] <= 9000:
                return "altitude da antena fora do intervalo"
        new: dict[str, Any] = {}
        for fid, c in BY_ID.items():
            old, got = cur["items"].get(fid) or {}, items.get(fid)
            if got is None:
                if old:
                    new[fid] = old
                continue
            row: dict[str, Any] = {"on": bool(got.get("on"))}
            for name, _label, required, _secret in c["fields"]:
                v = got.get(name)
                row[name] = old.get(name, "") if v == MASK or v is None else _text(v, 400)
                if row["on"] and required and not row[name]:
                    return "preencha os campos obrigatórios das redes ligadas"
            if fid == "aisudp" and row["on"] and not parse_dest(row["dest"]):
                return "destino AIS inválido: use host:porta"
            if fid == "aprsis" and row["on"] and (err := aprsis.check(row)):
                return err
            if row["on"] and c.get("location") and (store.receiver() is None or st["alt_m"] is None):
                return "esta rede precisa da localização (em Config) e da altitude da antena"
            new[fid] = row
        if st["mlat"] and (store.receiver() is None or st["alt_m"] is None):
            return "o MLAT precisa da localização (em Config) e da altitude da antena"
        _write({"station": st, "items": new})
    _wake.set()
    return ""


def _on(d: dict[str, Any], fid: str) -> dict[str, Any] | None:
    row = d["items"].get(fid) or {}
    return row if row.get("on") else None


def view(secrets: bool) -> dict[str, Any]:
    """Para o painel. Sem `secrets` (senha de leitura), as chaves saem mascaradas."""
    from . import aprsis
    d = load()
    out = []
    for c in CATALOG:
        row = d["items"].get(c["id"]) or {}
        vals = {n: (row.get(n) or "") for n, _l, _r, _s in c["fields"]}
        if not secrets:
            vals = {n: (MASK if v and s else v) for (n, _l, _r, s), v in zip(c["fields"], vals.values(), strict=True)}
        kind = "container" if "image" in c else "ultrafeeder" if "beast" in c else "service" if c["id"] == "aprsis" else "decoder"
        out.append({
            "id": c["id"], "name": c["name"], "group": c["group"], "url": c["url"], "kind": kind,
            "signup": c.get("signup", ""), "on": bool(row.get("on")), "values": vals,
            "fields": [{"name": n, "label": lb, "required": r, "secret": s} for n, lb, r, s in c["fields"]],
            "status": dict(_runtime.get(c["id"]) or {}) if kind == "container" else aprsis.status if kind == "service" else {},
        })
    st = d["station"]
    return {"station": {"name": st.get("name", ""), "alt_m": st.get("alt_m"), "mlat": bool(st.get("mlat"))},
            "feeders": out, "has_location": store.receiver() is not None}


# ---------- ultrafeeder ----------

def ultrafeeder_env() -> dict[str, str]:
    """Variáveis do ultrafeeder. Vazio se nunca se usou a aba Feeders: não pisa em quem editou o compose."""
    if not PATH.exists():
        return {}
    d = load()
    st = d["station"]
    pos = store.receiver()
    mlat = bool(st.get("mlat")) and pos is not None and st.get("alt_m") is not None
    parts = []
    for c in CATALOG:
        if "beast" not in c or not _on(d, c["id"]):
            continue
        parts.append("adsb,{},{},beast_reduce_plus_out".format(*c["beast"]))
        if mlat:
            parts.append("mlat,{},{}".format(*c["mlat"]))
    env = {"ULTRAFEEDER_CONFIG": ";".join(parts)}
    if parts:
        env["UUID"] = st.get("uuid") or ""
    if parts and mlat and pos:
        env |= {"READSB_LAT": str(pos[0]), "READSB_LON": str(pos[1]), "READSB_ALT": f"{st['alt_m']:g}m",
                "MLAT_USER": st.get("name") or "urutau"}
    return env


# ---------- decodificadores ----------

def decoder_args(mode: str) -> list[str]:
    """Opções a mais na linha de comando do decodificador."""
    d = load()
    if mode == "ais":
        out: list[str] = []
        for host, port in parse_dest((_on(d, "aisudp") or {}).get("dest", "")) or []:
            out += ["-u", host, str(port)]
        if c := _on(d, "aiscatcher"):
            out += ["-X", *([c["key"]] if c.get("key") else [])]
        return out
    if mode in ("acars", "vdl2") and (af := _on(d, "airframes")):
        ident = f"{af['ident']}-{mode.upper()}".replace(" ", "")
        if mode == "acars":
            return ["-j", "feed.airframes.io:5550", "-i", ident]
        return ["--output", "decoded:json:udp:address=feed.airframes.io,port=5552", "--station-id", ident]
    return []


def airframes_resolves() -> bool:
    try:
        return bool(socket.getaddrinfo("feed.airframes.io", 5550, type=socket.SOCK_DGRAM))
    except OSError:
        return False


def sonde_settings() -> dict[str, Any]:
    """Chaves da station.cfg do radiosonde_auto_rx para enviar ao SondeHub."""
    d = load()
    sh = _on(d, "sondehub")
    if not sh:
        return {}
    alt = d["station"].get("alt_m")
    return {"sondehub_enabled": "True", "uploader_callsign": sh["callsign"].replace(" ", "_"),
            "upload_listener_position": "True"} \
        | ({"uploader_antenna": sh["antenna"]} if sh.get("antenna") else {}) \
        | ({"sondehub_contact_email": sh["email"]} if sh.get("email") else {}) \
        | ({"station_alt": alt} if alt is not None else {})


def fingerprint(mode: str) -> str:
    """Muda quando o decodificador deste modo precisa reiniciar por causa dos feeders."""
    return json.dumps(sonde_settings() if mode == "sonde" else decoder_args(mode))


# ---------- containers ----------

def _uat_on() -> bool:
    from . import sdr
    return bool(sdr._role_serial("uat"))


def container_name(fid: str) -> str:
    return f"urutau-feed-{fid}"


def container_spec(c: dict[str, Any], row: dict[str, Any], st: dict[str, Any]) -> dict[str, Any]:
    env = {"BEASTHOST": "ultrafeeder", "TZ": os.environ.get("TZ", "UTC")} | c.get("fixed", {})
    env |= {k: row[f] for k, f in c["env"].items() if row.get(f)}
    if c["id"] == "piaware":
        env["ALLOW_MLAT"] = "yes" if st.get("mlat") else "no"
    if _uat_on():  # estas redes querem o 978 direto do dump978, separado do Beast
        env |= {"piaware": {"UAT_RECEIVER_TYPE": "relay", "UAT_RECEIVER_HOST": uat.NAME},
                "airnav": {"UAT_RECEIVER_HOST": uat.NAME},
                "fr24": {"FR24KEY_UAT": row["uat"], "UATHOST": uat.NAME} if row.get("uat") else {}}.get(c["id"], {})
    if c.get("location"):
        pos = store.receiver()
        if pos:
            env |= {"LAT": str(pos[0]), "LONG": str(pos[1]), "ALT": f"{st.get('alt_m') or 0:g}"}
    return {"image": c["image"], "environment": env, "tmpfs": c.get("tmpfs", {})}


def _set(fid: str, state: str, detail: str = "") -> None:
    _runtime[fid] = {"state": state, "detail": detail[:300]}


def _tail(cont: Any, n: int = 200) -> list[str]:
    try:
        return re.sub(r"\x1b\[[0-9;]*m", "", cont.logs(tail=n).decode(errors="replace")).splitlines()
    except Exception:
        return []


def _store_key(fid: str, key: str) -> None:
    with _file_lock:
        d = load()
        d["items"].setdefault(fid, {})["key"] = key
        _write(d)


def _reconcile_one(cli: Any, net: str, c: dict[str, Any], d: dict[str, Any]) -> None:
    fid, row = c["id"], _on(d, c["id"])
    try:
        cont = cli.containers.get(container_name(fid))
    except Exception:
        cont = None
    if row is None:
        if cont is not None:
            cont.remove(force=True)
        _runtime.pop(fid, None)
        return
    spec = container_spec(c, row, d["station"])
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]
    if cont is not None and cont.labels.get("urutau.spec") != digest:
        cont.remove(force=True)
        cont = None
    if cont is None:
        try:
            cli.images.get(spec["image"])
        except Exception:
            _set(fid, "pulling")
            cli.images.pull(*spec["image"].rsplit(":", 1))
        cont = cli.containers.run(
            spec["image"], name=container_name(fid), detach=True, network=net, environment=spec["environment"],
            tmpfs=spec["tmpfs"], restart_policy={"Name": "unless-stopped"}, dns_search=["."],
            labels={"urutau": "feeder", "urutau.spec": digest},
            log_config={"type": "json-file", "config": {"max-size": "5m", "max-file": "1"}})
    cont.reload()
    lines = _tail(cont)
    if c.get("auto_key") and not row.get("key"):
        found = re.findall(c["auto_key"], "\n".join(lines))
        if found:  # a próxima volta recria o container já com a chave: a rede reconhece a mesma estação
            _store_key(fid, found[-1])
            _set(fid, "running", "chave criada pela rede")
            _wake.set()
            return
    last = next((ln for ln in reversed(lines) if ln.strip()), "")
    _set(fid, cont.status if cont.status in ("running", "restarting") else "stopped", last)


def reconcile() -> None:
    from . import sdr
    d = load()
    cli = sdr._docker()
    net = next(iter(sdr._self_container().attrs["NetworkSettings"]["Networks"]))
    for c in CATALOG:
        if "image" not in c:
            continue
        try:
            _reconcile_one(cli, net, c, d)
        except Exception as e:
            _set(c["id"], "error", str(e))


def restart(fid: str) -> bool:
    """Apaga o container; o laço o recria em seguida."""
    from . import sdr
    if fid not in BY_ID or "image" not in BY_ID[fid]:
        return False
    try:
        sdr._docker().containers.get(container_name(fid)).remove(force=True)
    except Exception:
        pass
    _wake.set()
    return True


async def loop() -> None:
    while True:
        _wake.clear()
        try:
            if PATH.exists():
                await asyncio.to_thread(reconcile)
        except Exception as e:
            print(f"feeders: {e}", flush=True)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 30 and not _wake.is_set():
            await asyncio.sleep(1)
