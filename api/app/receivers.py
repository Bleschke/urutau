# Autor: Brian Leschke — https://github.com/bleschke
"""Vários receptores ao mesmo tempo: um papel para cada RTL-SDR, identificado pelo serial.

- `adsb`: do ultrafeeder, o tempo todo.
- `main`: o receptor de sempre, que troca de modo pelo painel e atende a agenda.
- `sat`: fica livre à espera das passagens Meteor e SSTV; a agenda as grava nele sem interromper mais nada.
- qualquer outro modo: fixo naquele receptor. O supervisor abaixo o mantém rodando: religa se o processo cair,
  espera se o dongle sair do USB e tenta um reset de porta se ele travar.

Papéis em config.json, chave `receivers`. Lista vazia = instalação com um ou dois dongles, como antes.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

import docker

from . import datalink, feeders, flightlog, modes, obs, rtl_index, satcom, sdr, store, uat, ufenv, usbrecover

FIXED = ("acars", "vdl2", "ais", "ism", "aprs", "sonde", "fm", "airband", "uat",
         "stdc", "aero", "orbcomm", "goes", "iridium", "dapnet", "gk2a", "elektro", "twotone", "beacon406", "wefax")
ROLES = ("main", "adsb", "sat", *FIXED)
UNIQUE = ("main", "adsb", "sat", "sonde", "uat", *satcom.MODES)  # os demais modos podem se repetir (ISM em 433 e em 915, por exemplo)

# Espelha a sintonia de um receptor dedicado nas chaves globais por modo do config,
# que são de onde as abas dos decodificadores leem a frequência/ganho mostrados.
# Sem isso, uma aba de um dongle dedicado mostraria o padrão global (ex.: APRS 145,57)
# em vez da frequência real do receptor — e "Escutar" nesse padrão re-sintonizaria errado.
FREQ_KEY = {
    "fm": "fm_freq_mhz", "airband": "airband_freq_mhz", "aprs": "aprs_freq_mhz",
    "dapnet": "dapnet_freq_mhz", "twotone": "two_tone_freq_mhz",
    "beacon406": "beacon406_freq_mhz", "wefax": "wefax_freq_mhz",
    "stdc": "stdc_freq_mhz", "aero": "aero_freq_mhz", "goes": "goes_freq_mhz", "iridium": "iridium_freq_mhz",
    "gk2a": "gk2a_freq_mhz", "elektro": "elektro_freq_mhz",
}
GAIN_KEY = {
    "fm": "fm_gain", "airband": "airband_gain", "aprs": "aprs_gain",
    "dapnet": "dapnet_gain", "twotone": "two_tone_gain",
    "beacon406": "beacon406_gain", "wefax": "wefax_gain",
    "ais": "ais_gain", "ism": "ism_gain", "sonde": "sonde_gain",
    "acars": "datalink_gain", "vdl2": "datalink_gain",
    "stdc": "satcom_gain", "aero": "satcom_gain", "orbcomm": "satcom_gain",
    "goes": "satcom_gain", "iridium": "satcom_gain", "gk2a": "satcom_gain", "elektro": "satcom_gain",
}
MANYFREQ_KEY = {"acars": "acars_freqs", "vdl2": "vdl2_freqs", "ism": "ism_freqs"}


def _mirror_globals(clean: list[dict[str, Any]]) -> dict[str, Any]:
    """Chaves globais por modo a atualizar a partir dos receptores dedicados."""
    out: dict[str, Any] = {}
    for e in clean:
        mode, freq, gain, freqs = e.get("mode"), e.get("freq"), e.get("gain"), e.get("freqs")
        if freq is not None and mode in FREQ_KEY:
            out[FREQ_KEY[mode]] = freq
        if gain is not None and mode in GAIN_KEY:
            out[GAIN_KEY[mode]] = gain
        if freqs and mode in MANYFREQ_KEY:
            out[MANYFREQ_KEY[mode]] = freqs
    return out
TICK_S = 3.0
STABLE_S = 120.0  # rodou isso sem cair: zera a contagem de falhas
BACKOFF_MAX_S = 60.0
# modos que rodam em container próprio
IMAGES = {"sonde": sdr.SONDE_IMAGE, "uat": uat.IMAGE}
SERIAL_RE = re.compile(r"[A-Za-z0-9_.\-]{1,32}")


@dataclass
class Worker:
    entry: dict[str, Any]
    rt: sdr.Runtime
    spec: str
    state: str = "starting"  # starting | running | standby | waiting | missing
    was_running: bool = False
    fails: int = 0
    retry_at: float = 0.0
    absent: int = 0


workers: dict[str, Worker] = {}
applying = False
_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()


# ---------- configuração ----------

def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def validate(items: list[dict[str, Any]], bus: list[str] | None = None) -> tuple[list[dict[str, Any]], str]:
    """Lista limpa e "" ou a mensagem de erro. `bus`: seriais no USB agora, para recusar os repetidos."""
    out: list[dict[str, Any]] = []
    dup = {s for s, n in Counter(bus or []).items() if n > 1}
    for it in items:
        mode = str(it.get("mode") or "off")
        if mode == "off":
            continue
        serial = str(it.get("serial") or "").strip()
        if mode not in ROLES:
            return [], "modo inválido para um receptor"
        if not SERIAL_RE.fullmatch(serial):
            return [], "serial vazio ou com caracteres não aceitos: grave outro com rtl_eeprom"
        if serial in dup:
            return [], "há receptores com o mesmo serial: grave um serial diferente em cada um"
        if any(e["serial"] == serial for e in out):
            return [], "o mesmo receptor aparece duas vezes"
        if mode in UNIQUE and any(e["mode"] == mode for e in out):
            return [], "este papel só pode ficar em um receptor"
        e: dict[str, Any] = {"serial": serial, "name": str(it.get("name") or "").strip()[:40], "mode": mode,
                             "freq": None, "freqs": None, "gain": None}
        gain = _num(it.get("gain"))
        if gain is not None:
            if not 0 <= gain <= 60:
                return [], "ganho fora de 0 a 60 dB"
            e["gain"] = gain
        if mode == "wefax":
            e["freq"] = _num(it.get("freq"))  # HF (amostragem direta) ou áudio externo: sem a faixa do RTL
        if mode in ("dapnet", "twotone", "beacon406"):
            f = _num(it.get("freq"))
            if f is not None and not 24 <= f <= 1766:
                return [], "frequência fora do alcance do RTL-SDR (24 a 1766 MHz)"
            e["freq"] = f
        if mode in ("fm", "airband", "aprs"):
            f = _num(it.get("freq"))
            if f is not None and not 24 <= f <= 1766:
                return [], "frequência fora do alcance do RTL-SDR (24 a 1766 MHz)"
            e["freq"] = f
        if mode in satcom.MODES:
            f, rate = _num(it.get("freq")), it.get("rate")
            if err := satcom.check(mode, f, rate):
                return [], err
            e |= {"freq": f, "rate": rate if mode == "aero" else None, "bias": bool(it.get("bias"))}
        if mode in ("acars", "vdl2", "ism") and it.get("freqs"):
            fl = sorted({round(x, 3) for x in map(_num, it["freqs"]) if x is not None})
            if any(not 24 <= x <= 1766 for x in fl):
                return [], "frequência fora do alcance do RTL-SDR (24 a 1766 MHz)"
            if mode != "ism" and fl and (err := datalink.check_freqs(mode, fl)):
                return [], err
            e["freqs"] = fl or None
        if mode == "sonde" and store.receiver() is None:
            return [], "defina a localização da estação em Config antes de procurar sondas"
        out.append(e)
    modes_in = {e["mode"] for e in out}
    if "uat" in modes_in and "adsb" not in modes_in:
        return [], "o UAT precisa de outro receptor no ADS-B, que mostra os aviões dos dois"
    return out, ""


def _spec(e: dict[str, Any]) -> str:
    return repr([e.get(k) for k in ("mode", "freq", "freqs", "gain", "rate", "bias")]) + feeders.fingerprint(e["mode"])


def legacy_roles() -> dict[str, str]:
    """Papéis equivalentes à configuração antiga, para o formulário já abrir preenchido."""
    a, s = sdr.adsb_serial(), sdr.sdr_serial()
    return {a: "adsb", s: "main"} if sdr.dual() else {}


def view() -> dict[str, Any]:
    dongles = usbrecover.find_dongles()
    seen = [d["serial"] for d in dongles]
    dup = sorted({s for s, n in Counter(seen).items() if n > 1})
    entries = sdr.configured_receivers()
    old = {} if entries else legacy_roles()
    items = [dict(e) for e in entries]
    for s in dict.fromkeys(seen):
        if s and not any(e["serial"] == s for e in items):
            guess = old.get(s) or ("main" if not entries and len(dongles) == 1 else "off")
            items.append({"serial": s, "name": "", "mode": guess, "freq": None, "freqs": None, "gain": None})
    for it in items:
        it["present"] = it["serial"] in seen
        n = rtl_index.as_number(it["serial"])
        # o readsb lê "1" como índice; com zero à esquerda, procura o serial primeiro
        it["ambiguous"] = n is not None and n < 32 and not it["serial"].startswith("0")
        w = workers.get(it["serial"])
        it["log"] = [] if not w else uat.logs() if w.entry["mode"] == "uat" else list(w.rt.log)[-12:]
    return {"items": items, "status": summary(), "duplicates": dup, "blank": seen.count(""), "count": len(dongles),
            "configured": bool(entries), "applying": applying,
            "low_usb_memory_mb": usbrecover.low_usb_memory(len(dongles))}


def summary() -> list[dict[str, Any]]:
    """Estado de cada receptor com papel salvo, para o /api/status."""
    out = []
    for e in sdr.configured_receivers():
        base = {"serial": e["serial"], "name": e.get("name") or "", "role": e["mode"]}
        w = workers.get(e["serial"])
        if w:
            rt = w.rt
            out.append(base | {"mode": rt.mode, "state": w.state, "params": rt.params, "started_at": rt.started_at,
                               "last_error": rt.last_error, "listeners": len(rt.audio_queues),
                               "rds": {k: rt.rds[k] for k in ("ps", "radiotext") if k in rt.rds}})
        elif e["mode"] == "main":
            out.append(base | {"mode": sdr.state.mode, "state": "running" if sdr.state.mode != "idle" else "standby",
                               "params": sdr.state.params, "started_at": sdr.state.started_at,
                               "last_error": sdr.state.last_error, "listeners": len(sdr.state.audio_queues), "rds": {}})
        else:
            out.append(base | {"mode": e["mode"], "state": "adsb" if e["mode"] == "adsb" else "starting", "params": {},
                               "started_at": 0.0, "last_error": "", "listeners": 0, "rds": {}})
    return out


# ---------- supervisor ----------

def _backoff(fails: int) -> float:
    return min(BACKOFF_MAX_S, 5.0 * 2 ** max(0, fails - 1))


async def _stop(serial: str) -> None:
    w = workers.pop(serial, None)
    if w:
        await sdr.stop_proc(w.rt)
        await sdr.drain_audio(w.rt)
        w.rt.mode, w.rt.params = "idle", {}
    sdr.dedicated.pop(serial, None)


async def _sync_workers() -> None:
    """Deixa um Worker por receptor dedicado; os que mudaram param e recomeçam."""
    want = {e["serial"]: e for e in sdr.configured_receivers() if e["mode"] not in ("main", "adsb")}
    for serial, w in list(workers.items()):
        e = want.get(serial)
        if e is None or e["mode"] != w.entry["mode"]:
            await _stop(serial)
        elif w.spec != _spec(e):  # mesma função, outra sintonia: quem está ouvindo continua conectado
            await sdr.stop_proc(w.rt)
            w.rt.mode, w.rt.params, w.rt.last_error = "idle", {}, ""
            workers[serial] = Worker(entry=e, rt=w.rt, spec=_spec(e))
    for serial, e in want.items():
        if serial in workers:
            workers[serial].entry = e
            continue
        rt = sdr.Runtime(serial=serial, role=e["mode"])
        sdr.dedicated[serial] = rt
        workers[serial] = Worker(entry=e, rt=rt, spec=_spec(e))


async def _reset_port(serial: str) -> None:
    d = next((d for d in usbrecover.find_dongles() if d["serial"] == serial), None)
    if d is None:
        return
    try:
        await asyncio.to_thread(usbrecover.reset_node, d["bus"], d["dev"])
        flightlog.log_event("usb", f"receptor {serial}: reset de porta")
    except OSError as e:
        flightlog.log_event("usb", f"receptor {serial}: reset falhou: {e}")


async def _failed(w: Worker, now: float) -> None:
    w.fails += 1
    w.was_running = False
    w.retry_at = now + _backoff(w.fails)
    w.state = "waiting"
    if w.fails in (2, 5) and usbrecover.is_drop(w.rt.last_error):
        await _reset_port(w.entry["serial"])


_pulls: dict[str, asyncio.Task] = {}


async def _image_ready(w: Worker, image: str, now: float) -> bool:
    """Baixa a imagem à parte na primeira vez: leva minutos e não pode parar os outros receptores."""
    task = _pulls.get(image)
    if task is None:
        def missing() -> bool:
            try:
                sdr._docker().images.get(image)
                return False
            except docker.errors.ImageNotFound:
                return True
        if not await asyncio.to_thread(missing):
            return True
        task = _pulls[image] = asyncio.create_task(
            asyncio.to_thread(lambda: sdr._docker().images.pull(*image.rsplit(":", 1))))
    if not task.done():
        w.state = "pulling"
        return False
    _pulls.pop(image)
    task.result()  # erro de rede: sobe para o tick, que conta a falha e tenta de novo
    return True


async def _step(serial: str, w: Worker, present: set[str], now: float) -> None:
    rt, mode = w.rt, w.entry["mode"]
    w.absent = 0 if serial in present else w.absent + 1
    if w.absent:
        if w.absent >= 2:  # uma leitura vazia do barramento não derruba nada
            if rt.procs or rt.mode in IMAGES:
                await sdr.stop_proc(rt)
            rt.mode, rt.params = "idle", {}
            w.state, w.was_running, w.fails, w.retry_at = "missing", False, 0, 0.0
        return
    if mode == "sat":
        w.state = "running" if rt.mode != "idle" else "standby"
        return
    if rt.mode == mode:
        if mode == "sonde":
            st = await asyncio.to_thread(sdr.sonde_status)
            if not st["running"]:
                logs = await asyncio.to_thread(sdr.sonde_logs, 6)
                await sdr.stop_proc(rt)
                rt.mode, rt.last_error = "idle", f"radiosonde: {' | '.join(logs[-4:])}"[:500]
                await _failed(w, now)
                return
        if mode == "uat":
            st = await asyncio.to_thread(uat.status)
            if not st["running"]:
                rt.last_error = f"dump978: {' | '.join((await asyncio.to_thread(uat.logs))[-4:])}"[:500]
                await sdr.stop_proc(rt)
                rt.mode = "idle"
                await _failed(w, now)
                return
            rt.params["aircraft"] = await uat.aircraft()
        w.state, w.was_running = "running", True
        if now - rt.started_at > STABLE_S:
            w.fails = 0
        return
    if w.was_running:  # caiu desde a última volta
        await _failed(w, now)
        return
    if now < w.retry_at:
        return
    e = w.entry
    if mode in IMAGES and not await _image_ready(w, IMAGES[mode], now):
        return
    w.was_running = True  # se morrer antes da próxima volta, conta como queda
    err, _ = await modes.launch(rt, mode, e.get("freq"), e.get("gain"), e.get("freqs"), store.load_config(),
                                {"rate": e.get("rate"), "bias": e.get("bias")})
    if err:
        rt.last_error = err
        await _failed(w, now)
        return
    w.state = "running"
    if w.fails == 0:
        if mode in ("ais", "ism", "aprs", "sonde"):
            obs.start_session(mode)
        flightlog.log_event("mode", f"{mode} (receptor {e.get('name') or serial})")


async def tick(now: float | None = None) -> None:
    if not workers:
        return
    async with _lock:
        t = time.time() if now is None else now
        present = {d["serial"] for d in await asyncio.to_thread(usbrecover.find_dongles)}
        for serial, w in list(workers.items()):
            try:
                await _step(serial, w, present, t)
            except Exception as e:  # um receptor com problema não para os outros
                w.rt.last_error = str(e)[:500]
                await _failed(w, t)


# ---------- aplicar mudanças ----------

async def _apply(main_changed: bool) -> None:
    """Ordem importa: solta os dongles que mudam de dono antes de alguém abri-los de novo."""
    await _sync_workers()
    if main_changed:
        await sdr.stop_proc()
        sdr.state.mode, sdr.state.params, sdr.state.last_error = "idle", {}, ""
    if sdr.dual():
        await sdr.set_ultrafeeder(True)  # recria com o serial novo, se mudou
    elif main_changed:
        await sdr.set_ultrafeeder(False)
    if main_changed:
        await modes.restore()


async def boot() -> None:
    """No início da API, antes de qualquer modo: o compose pode ter ligado o ultrafeeder no dongle de outro."""
    async with _lock:
        if sdr.configured_receivers():
            await asyncio.to_thread(uat.stop)  # sobra de um desligamento brusco seguraria o dongle
            await sdr.set_ultrafeeder(sdr.dual())
    await modes.restore()
    async with _lock:
        await _sync_workers()


def save(items: list[dict[str, Any]]) -> str:
    """Valida, grava e aplica em segundo plano (recriar o ultrafeeder leva dezenas de segundos)."""
    global applying
    clean, err = validate(items, [d["serial"] for d in usbrecover.find_dongles()])
    if err:
        return err
    before = (sdr.has_main(), sdr.sdr_serial(), sdr.dual(), sdr.adsb_serial())
    store.save_config({"receivers": clean, **_mirror_globals(clean)})
    changed = (sdr.has_main(), sdr.sdr_serial(), sdr.dual(), sdr.adsb_serial()) != before
    applying = True

    async def run() -> None:
        global applying
        try:
            async with _lock:
                await _apply(changed)
        except Exception as e:
            sdr.state.last_error = f"receptores: {e}"[:500]
        finally:
            applying = False

    _spawn(run())
    return ""


def _spawn(coro: Any) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def feeders_changed(before: dict[str, str]) -> None:
    """Depois de salvar feeders: reinicia só os decodificadores cujas opções mudaram, e o ultrafeeder."""
    async def run() -> None:
        async with _lock:
            await _sync_workers()
            await resync_ultrafeeder()
            m = sdr.state.mode
            if m in before and before[m] != feeders.fingerprint(m):
                p = sdr.state.params
                await modes.apply(m, None, p.get("gain"), p.get("freqs"), origin="feeders")

    _spawn(run())


async def resync_ultrafeeder() -> None:
    """Recria o ultrafeeder se o ambiente dele não é o pedido (feeder novo, ou `docker compose up` por fora)."""
    if not ufenv.desired() and not sdr.configured_receivers():
        return
    try:
        c = await asyncio.to_thread(lambda: sdr._docker().containers.get(sdr.UF_NAME))
        if c.status == "running" and ufenv.outdated(c):
            await sdr.set_ultrafeeder(True)
    except Exception as e:
        sdr.state.last_error = f"ultrafeeder: {e}"[:500]


async def retry(serial: str) -> bool:
    w = workers.get(serial)
    if w is None:
        return False
    if w.entry["mode"] == "sat":
        from . import schedule  # parada à mão: a agenda não recomeça a mesma passagem
        schedule.suppressed["rx_sat"] = float(schedule.sat_job.get("until") or 0)
    async with _lock:
        await sdr.stop_proc(w.rt)
        w.rt.mode, w.rt.params, w.rt.last_error = "idle", {}, ""
        w.fails, w.retry_at, w.was_running, w.state = 0, 0.0, False, "starting"
    return True


def update_fixed(mode: str, freq: float | None, gain: float | None, freqs: list[float] | None,
                 rate: int | None = None, bias: bool | None = None) -> tuple[bool, str]:
    """"Ligar" de um painel cujo modo tem receptor próprio: muda a sintonia dele, não a do principal."""
    entries = sdr.configured_receivers()
    e = next((e for e in entries if e["mode"] == mode), None)
    if e is None:
        return False, "modo sem receptor próprio"
    e |= {k: v for k, v in (("freq", freq), ("gain", gain), ("freqs", freqs), ("rate", rate), ("bias", bias)) if v is not None}
    w = workers.get(e["serial"])
    same = w is not None and w.spec == _spec(e)
    err = save(entries)
    if not err and same:  # "Reiniciar" sem mudar nada
        _spawn(retry(e["serial"]))
    return not err, err


async def loop() -> None:
    n = 0
    while True:
        await asyncio.sleep(TICK_S)
        try:
            await tick()
            n += 1
            if n % 20 == 0:  # ~1 min
                async with _lock:
                    await resync_ultrafeeder()
        except Exception as e:
            print(f"receivers: {e}", flush=True)


async def shutdown() -> None:
    for serial in list(workers):
        await _stop(serial)
