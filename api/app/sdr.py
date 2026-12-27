# Autor: Matheus C. Pestana
"""Controle do dongle: modos, processos rtl_* e decodificadores, containers ultrafeeder e radiosonde.

Toda troca de modo: `stop_proc()` (mata o grupo de processos e para a sonda) → `drain_audio()` →
ultrafeeder ligado/desligado → inicia o novo modo. Os processos nascem em sessão própria
(`start_new_session`), então um pipeline em shell (`rtl_fm | multimon-ng`) morre inteiro.

Com dois dongles (`URUTAU_ADSB_SERIAL` ≠ `URUTAU_SDR_SERIAL`), o ultrafeeder fica sempre ligado no
dongle de ADS-B e a API só mexe no de decodificadores.

Com mais receptores (`receivers.py`), cada um tem o próprio `Runtime`. As funções aqui recebem `rt`; sem ele,
agem no receptor principal (`state`), o que troca de modo pelo painel e pela agenda.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
import time
import wave
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import docker
import httpx

from . import datalink, decoders, rtl_index, uat, usbrecover

MODES = ("idle", "adsb", "fm", "airband", "spectrum", "acars", "vdl2", "ais", "ism", "aprs", "sonde", "sat", "sstv",
         "stdc", "aero", "orbcomm", "goes", "iridium", "dapnet", "gk2a", "elektro", "twotone", "beacon406", "wefax")
DATALINK = ("acars", "vdl2")
# modos em que a API (ou a sonda) segura o USB: o ultrafeeder tem de ficar parado (exceto dual)
HOLDS_DONGLE = ("fm", "airband", "spectrum", "acars", "vdl2", "ais", "ism", "aprs", "sonde", "sat", "sstv",
                "stdc", "aero", "orbcomm", "goes", "iridium", "dapnet", "gk2a", "elektro", "twotone", "beacon406", "wefax")

SONDE_IMAGE = "ghcr.io/projecthorus/radiosonde_auto_rx:latest"
SONDE_NAME = os.environ.get("SONDE_CONTAINER", "urutau-radiosonde")
UF_NAME = os.environ.get("ULTRAFEEDER_CONTAINER", "urutau-ultrafeeder")
BIND = os.environ.get("URUTAU_BIND", "127.0.0.1")  # interface onde a UI do auto_rx (:5000) é publicada


@dataclass
class Runtime:
    mode: str = "idle"
    proc: asyncio.subprocess.Process | None = None  # processo principal (o que "segura" o modo)
    procs: list = field(default_factory=list)  # todos, para matar juntos
    # uma fila por ouvinte do WebSocket: o áudio é replicado (antes, uma fila só dividia os pedaços entre eles)
    audio_queues: set = field(default_factory=set)
    spectrum: list[dict[str, float]] = field(default_factory=list)
    spectrum_meta: dict[str, Any] = field(default_factory=dict)
    last_error: str = ""
    started_at: float = 0.0
    params: dict[str, Any] = field(default_factory=dict)
    # receptor dedicado: serial fixo e papel ("ais", "sat"…). None = principal, que usa sdr_serial()
    serial: str | None = None
    role: str = "main"
    log: deque = field(default_factory=lambda: deque(maxlen=60))  # saída dos processos deste receptor
    rds: dict[str, Any] = field(default_factory=dict)


state = Runtime()
dedicated: dict[str, Runtime] = {}  # serial → receptor dedicado; quem cria e supervisiona é receivers.py


def runtime_for(role: str) -> Runtime | None:
    return next((rt for rt in dedicated.values() if rt.role == role), None)


def capture_rt() -> Runtime:
    """Onde rodam Meteor e SSTV: o receptor reservado para satélites, se houver; senão o principal."""
    return runtime_for("sat") or state


def configured_receivers() -> list[dict[str, Any]]:
    """Papéis salvos no painel. Vazio = instalação antiga, com um ou dois dongles pelo .env."""
    try:
        from . import store
        v = store.load_config().get("receivers")
        return [e for e in v if isinstance(e, dict)] if isinstance(v, list) else []
    except Exception:
        return []


def _role_serial(role: str) -> str:
    return next((str(e.get("serial") or "") for e in configured_receivers() if e.get("mode") == role), "")


def has_main() -> bool:
    """Há um receptor livre para trocar de modo? Sem papéis salvos, sempre há."""
    return not configured_receivers() or bool(_role_serial("main"))


NO_MAIN = "nenhum receptor está como principal"


def _cfg_serial(key: str, env: str) -> str:
    """Serial do config.json, se houver; senão a variável de ambiente. Ambos vazios = dongle único."""
    try:
        from . import store
        v = store.load_config().get(key)
        if v is not None and str(v).strip():
            return str(v).strip()
    except Exception:
        pass
    return os.environ.get(env, "").strip()


def adsb_serial() -> str:
    if configured_receivers():
        return _role_serial("adsb")
    return _cfg_serial("adsb_serial", "URUTAU_ADSB_SERIAL")


def sdr_serial() -> str:
    if configured_receivers():
        return _role_serial("main")
    return _cfg_serial("sdr_serial", "URUTAU_SDR_SERIAL")


def dual() -> bool:
    """O ADS-B tem um dongle só dele."""
    if configured_receivers():
        return bool(adsb_serial())
    a, s = adsb_serial(), sdr_serial()
    return bool(a and s and a != s)


def device_args(tool: str, rt: Runtime | None = None) -> list[str]:
    """Argumentos de seleção do dongle de decodificadores.

    Sintaxe confirmada no container (vazio / sem serial = índice 0, comportamento atual):
    - rtl_fm / rtl_power: ``-d SERIAL`` (librtlsdr aceita índice ou serial)
    - rtl_433: ``-d :SERIAL`` (dois args; o valor começa com ``:``)
    - AIS-catcher: ``-d:0`` = índice; ``-d SERIAL`` = serial (``-d:0`` com serial literal
      "0" seria índice — por isso o formulário com espaço quando há serial)
    - acarsdec: ``-r SERIAL`` (número ou S/N)
    - dumpvdl2: ``--rtlsdr SERIAL``
    - satdump: ``--source_id SERIAL``
    - sonde: um único elemento, o valor de ``device_idx`` na config do auto_rx

    rtl_fm, rtl_power, acarsdec e auto_rx leem um serial como ``00000002`` primeiro como índice: com três ou
    mais dongles abririam o errado. `rtl_index.selector` troca o serial pelo índice certo nesses casos.
    """
    serial = rt.serial if rt is not None and rt.serial else sdr_serial()
    if tool in ("rtl_fm", "rtl_power", "acarsdec", "sonde") or (tool == "dumpvdl2" and len(serial) != 8):
        serial = rtl_index.selector(serial)
    if tool in ("rtl_fm", "rtl_power"):
        return ["-d", serial] if serial else []
    if tool == "rtl_433":
        return ["-d", f":{serial}"] if serial else ["-d", "0"]
    if tool == "ais":
        return ["-d", serial] if serial else ["-d:0"]
    if tool == "acarsdec":
        return ["-r", serial or "0"]
    if tool == "dumpvdl2":
        return ["--rtlsdr", serial or "0"]
    if tool == "satdump":
        return ["--source_id", serial] if serial else []
    if tool == "sonde":
        return [serial or "0"]
    raise ValueError(f"ferramenta desconhecida para device_args: {tool}")


def _docker() -> docker.DockerClient:
    return docker.from_env()


def ultrafeeder_status() -> dict[str, Any]:
    try:
        c = _docker().containers.get(UF_NAME)
        return {"running": c.status == "running", "status": c.status}
    except Exception as e:
        return {"running": False, "status": "missing", "error": str(e)}


async def set_ultrafeeder(running: bool) -> None:
    # em dual o ADS-B nunca cede o dongle: ignorar pedido de parar
    if dual() and not running:
        return
    try:
        c = _docker().containers.get(UF_NAME)
    except Exception as e:
        state.last_error = f"docker: {e}"
        return
    if running:
        from . import ufenv
        try:
            c = await asyncio.to_thread(ufenv.sync, c)
        except Exception as e:
            state.last_error = f"ultrafeeder: {e}"
        if c.status != "running":
            await asyncio.to_thread(c.start)
            # espera API JSON
            for _ in range(30):
                try:
                    async with httpx.AsyncClient(timeout=2.0) as client:
                        r = await client.get("http://ultrafeeder/data/aircraft.json")
                        if r.status_code == 200:
                            break
                except Exception:
                    pass
                await asyncio.sleep(1)
    else:
        if c.status == "running":
            await asyncio.to_thread(c.stop, timeout=20)


# ---------- processos ----------

async def _spawn(*argv: str, stdin: Any = None, shell: bool = False,
                 rt: Runtime | None = None) -> asyncio.subprocess.Process:
    kw: dict[str, Any] = dict(stdin=stdin, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                              start_new_session=True, limit=1 << 20)
    if shell:
        proc = await asyncio.create_subprocess_shell(argv[0], **kw)
    else:
        proc = await asyncio.create_subprocess_exec(*argv, **kw)
    (rt or state).procs.append(proc)
    return proc


async def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


async def stop_proc(rt: Runtime | None = None) -> None:
    rt = rt or state
    if rt.mode in (*DATALINK, "aero", "iridium"):
        datalink.end_live(rt.mode)
    if rt.mode == "sonde":
        await stop_sonde()
    if rt.mode == "uat":
        await asyncio.to_thread(uat.stop)
    procs, rt.procs, rt.proc = rt.procs, [], None
    await asyncio.gather(*(_kill(p) for p in procs))
    if rt.params.get("bias"):  # o SDR continua alimentando o cabo depois de fechado; o próximo modo não espera isso
        from . import satcom
        rt.params = {**rt.params, "bias": False}
        try:
            p = await asyncio.create_subprocess_exec(*satcom.biast_cmd(False, rt), stdout=asyncio.subprocess.DEVNULL,
                                                     stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(p.wait(), timeout=5)
        except (OSError, TimeoutError):
            pass


async def drain_audio(rt: Runtime | None = None) -> None:
    for q in list((rt or state).audio_queues):
        while not q.empty():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                break


def _fanout_audio(chunk: bytes, rt: Runtime | None = None) -> None:
    for q in list((rt or state).audio_queues):
        if q.full():  # ouvinte lento: descarta o pedaço mais antigo, nunca trava o rtl_fm
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(chunk)
        except asyncio.QueueFull:
            pass


async def _pump_audio(proc: asyncio.subprocess.Process, rt: Runtime | None = None) -> None:
    assert proc.stdout
    while True:
        chunk = await proc.stdout.read(4096)
        if not chunk:
            break
        _fanout_audio(chunk, rt)


async def _pump_log(proc: asyncio.subprocess.Process, sink: Any, rt: Runtime | None = None) -> None:
    """stderr → deque da UI. Também guarda o fim do texto para o caso de o processo morrer."""
    if not proc.stderr:
        return
    while True:
        line = await proc.stderr.readline()
        if not line:
            break
        text = re.sub(r"\x1b\[[0-9;]*m", "", line.decode(errors="replace")).strip()  # SatDump colore o log
        if text and "noninteger number of samples" not in text:  # aviso inofensivo do multimon-ng
            sink.append(text[:300])
            if rt is not None:
                rt.log.append(text[:300])


async def _watch_exit(proc: asyncio.subprocess.Process, label: str, sink: Any, ok_exit: bool = False,
                      after_ok: Callable[[], Awaitable[None]] | None = None, rt: Runtime | None = None) -> None:
    """Se o processo principal morre sozinho (não por troca de modo), o modo vira idle com o erro.
    `ok_exit`: sair com código 0 é o fim normal (captura de satélite com --timeout); `after_ok` roda em seguida.
    Num receptor dedicado, quem religa e cuida de queda de USB é o supervisor (`receivers.py`)."""
    rt = rt or state
    await proc.wait()
    if rt.proc is proc and ok_exit and proc.returncode == 0:
        await stop_proc(rt)
        rt.mode = "idle"
        rt.params = {}
        sink.append(f"api: {label} terminou normalmente")
        if after_ok is not None:
            try:
                await after_ok()
            except Exception as e:  # o fim da captura nunca derruba o vigia
                sink.append(f"api: depois de {label}: {e}")
        return
    if rt.proc is proc:
        tail = " | ".join(list(sink if rt is state else rt.log)[-4:])
        await stop_proc(rt)
        rt.mode = "idle"
        rt.params = {}
        rt.last_error = f"{label} terminou (código {proc.returncode}): {tail}"[:500]
        if rt is state and usbrecover.is_drop(tail):
            _spawn_recovery(f"{label}: {tail}")


def _begin(mode: str, params: dict[str, Any], rt: Runtime | None = None) -> None:
    rt = rt or state
    rt.mode = mode
    rt.started_at = time.time()
    rt.params = params
    rt.last_error = ""


async def _release_for(mode: str, rt: Runtime | None = None) -> None:
    rt = rt or state
    await stop_proc(rt)
    await drain_audio(rt)
    if rt is state:
        await set_ultrafeeder(False)
    else:
        rt.log.clear()


# ---------- FM / airband ----------

async def start_fm(freq_mhz: float, gain: float, am: bool = False, rt: Runtime | None = None) -> None:
    rt = rt or state
    await _release_for("airband" if am else "fm", rt)
    rds_store = decoders.rds if rt is state else rt.rds
    rds_store.clear()
    dev = device_args("rtl_fm", rt)
    if am:
        # airband AM → 12 kHz
        proc = await _spawn("rtl_fm", *dev, "-f", f"{freq_mhz}M", "-M", "am", "-s", "12k", "-g", str(gain), "-",
                            rt=rt)
        rt.proc = proc
        _begin("airband", {"freq_mhz": freq_mhz, "gain": gain, "sample_rate": 12000, "am": True}, rt)
        asyncio.create_task(_pump_audio(proc, rt))
        asyncio.create_task(_pump_log(proc, decoders.log["rds"], rt))
        asyncio.create_task(_watch_exit(proc, "rtl_fm", decoders.log["rds"], rt=rt))
        return

    # WBFM: o rtl_fm entrega o MPX cru a 171 kHz (com piloto e subportadora RDS em 57 kHz).
    # A API divide: redsea decodifica o RDS; o sox filtra 15 kHz, aplica de-ênfase de 75 µs
    # (padrão das Américas; polo único em 2122 Hz) e reamostra para 48 kHz de áudio.
    rtl = await _spawn("rtl_fm", *dev, "-M", "fm", "-l", "0", "-A", "std", "-p", "0", "-s", "171k",
                       "-g", str(gain), "-F", "9", "-f", f"{freq_mhz}M", "-", rt=rt)
    sox = await _spawn("sox", "-t", "raw", "-r", "171000", "-e", "signed", "-b", "16", "-c", "1", "-",
                       "-t", "raw", "-r", "48000", "-e", "signed", "-b", "16", "-c", "1", "-",
                       "lowpass", "15000", "lowpass", "-1", "2122", "vol", "2", stdin=asyncio.subprocess.PIPE, rt=rt)
    rds = await _spawn("redsea", "-r", "171000", "--show-partial", stdin=asyncio.subprocess.PIPE, rt=rt)
    rt.proc = rtl
    _begin("fm", {"freq_mhz": freq_mhz, "gain": gain, "sample_rate": 48000, "am": False, "rds": True}, rt)

    async def split() -> None:
        assert rtl.stdout
        while True:
            chunk = await rtl.stdout.read(8192)
            if not chunk:
                break
            for p in (sox, rds):
                if p.stdin and not p.stdin.is_closing():
                    try:
                        p.stdin.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
            try:
                await asyncio.wait_for(sox.stdin.drain(), timeout=2) if sox.stdin else None
            except Exception:
                pass
            # o redsea nunca pode segurar o áudio: se ele atrasar, os bytes ficam no buffer dele
        for p in (sox, rds):
            if p.stdin:
                p.stdin.close()

    async def rds_lines() -> None:
        assert rds.stdout
        while True:
            line = await rds.stdout.readline()
            if not line:
                break
            decoders.rds_line(line.decode(errors="replace"), rds_store)

    asyncio.create_task(split())
    asyncio.create_task(_pump_audio(sox, rt))
    asyncio.create_task(rds_lines())
    for p, sink in ((rtl, decoders.log["rds"]), (sox, decoders.log["rds"]), (rds, decoders.log["rds"])):
        asyncio.create_task(_pump_log(p, sink, rt))
    asyncio.create_task(_watch_exit(rtl, "rtl_fm", decoders.log["rds"], rt=rt))


# ---------- SSTV ----------

SSTV_RATE = 12000


def sstv_rx_script(freq_mhz: float, gain: float, dur: int, rt: Runtime | None = None) -> str:
    """rtl_fm (NBFM largo: o Doppler de ±10 kHz em 437 MHz vira DC, que o -E dc tira) → sox (300–3000 Hz,
    12 kHz). O `timeout` encerra no fim da passagem; o sox sai com 0 no fim do áudio."""
    rtl = ["rtl_fm", *device_args("rtl_fm", rt), "-M", "fm", "-s", "48k", "-E", "dc", "-g", str(gain),
           "-f", f"{freq_mhz}M", "-"]
    sox = ["sox", "-t", "raw", "-r", "48000", "-e", "signed", "-b", "16", "-c", "1", "-",
           "-t", "raw", "-r", str(SSTV_RATE), "-e", "signed", "-b", "16", "-c", "1", "-",
           "highpass", "300", "lowpass", "3000"]
    return (f"timeout {int(dur)} {' '.join(shlex.quote(x) for x in rtl)} | "
            f"{' '.join(shlex.quote(x) for x in sox)}")


async def start_sstv(freq_mhz: float, gain: float, out: Any, dur: int, on_line: Callable[[str], Any],
                     params: dict[str, Any], after_ok: Callable[[], Awaitable[None]] | None = None,
                     rt: Runtime | None = None) -> None:
    """Áudio do rádio → decodificador `urutau-sstv` + `audio.wav` na pasta da captura + player ao vivo.
    O processo vigiado é o decodificador: ele só sai depois de salvar a imagem incompleta do fim do áudio."""
    rt = rt or state
    await _release_for("sstv", rt)
    sink = decoders.log["sstv"]
    sink.clear()
    rx = await _spawn("sh", "-c", sstv_rx_script(freq_mhz, gain, dur, rt), rt=rt)
    dec = await _spawn("urutau-sstv", "--rate", str(SSTV_RATE), "--out", str(out),
                       stdin=asyncio.subprocess.PIPE, rt=rt)
    rt.proc = dec
    _begin("sstv", params | {"freq_mhz": freq_mhz, "gain": gain, "sample_rate": SSTV_RATE,
                             "until": time.time() + dur}, rt)

    async def split() -> None:
        assert rx.stdout
        wav = wave.open(str(out / "audio.wav"), "wb")
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SSTV_RATE)
        try:
            while True:
                chunk = await rx.stdout.read(4096)
                if not chunk:
                    break
                wav.writeframesraw(chunk)
                _fanout_audio(chunk, rt)
                if dec.stdin and not dec.stdin.is_closing():
                    try:
                        dec.stdin.write(chunk)
                        await asyncio.wait_for(dec.stdin.drain(), timeout=5)
                    except Exception:
                        pass
        finally:
            wav.close()
            if dec.stdin:
                dec.stdin.close()

    async def events() -> None:
        assert dec.stdout
        while True:
            line = await dec.stdout.readline()
            if not line:
                break
            try:
                on_line(line.decode(errors="replace"))
            except Exception as e:
                sink.append(f"api: {e}")

    asyncio.create_task(split())
    asyncio.create_task(events())
    asyncio.create_task(_pump_log(rx, sink, rt))
    asyncio.create_task(_pump_log(dec, sink, rt))
    asyncio.create_task(_watch_exit(dec, "urutau-sstv", sink, ok_exit=True, after_ok=after_ok, rt=rt))


# ---------- decodificadores de linha (um JSON/linha por mensagem) ----------

async def start_lines(mode: str, cmd: list[str] | str, on_line: Callable[[str], Any], params: dict[str, Any],
                      sink: Any, label: str, ok_exit: bool = False,
                      after_ok: Callable[[], Awaitable[None]] | None = None,
                      rt: Runtime | None = None, errors: str = "replace") -> None:
    """Roda `cmd` (lista = exec; str = shell, para pipelines) e entrega cada linha do stdout a `on_line`
    numa thread (o SQLite não pode travar o loop). stdbuf: sem TTY o stdout iria em blocos de 4 KB."""
    rt = rt or state
    await _release_for(mode, rt)
    sink.clear()
    if isinstance(cmd, str):
        proc = await _spawn(cmd, shell=True, rt=rt)
    else:
        proc = await _spawn("stdbuf", "-oL", "-eL", *cmd, rt=rt)
    rt.proc = proc
    _begin(mode, params, rt)

    async def pump() -> None:
        assert proc.stdout
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                await asyncio.to_thread(on_line, line.decode(errors=errors))
            except Exception as e:  # nunca derruba a leitura por causa de uma linha
                sink.append(f"api: {e}")

    asyncio.create_task(pump())
    asyncio.create_task(_pump_log(proc, sink, rt))
    asyncio.create_task(_watch_exit(proc, label, sink, ok_exit, after_ok, rt))


async def start_datalink(source: str, freqs: list[float], gain: float, rt: Runtime | None = None) -> str:
    """ACARS (acarsdec) ou VDL2 (dumpvdl2): uma linha JSON por mensagem no stdout → SQLite.
    Devolve "" ou a mensagem de erro (frequências que não cabem na janela do dongle)."""
    freqs = sorted({round(float(f), 3) for f in freqs})
    err = datalink.check_freqs(source, freqs)
    if err:
        return err
    from . import feeders
    share = feeders.decoder_args(source)
    if share and not await asyncio.to_thread(feeders.airframes_resolves):
        # o acarsdec sai com erro se não resolve o destino: sem internet, a recepção local continua
        share = []
        datalink.decoder_log.append("api: feed.airframes.io inacessível; recebendo sem enviar")
    if source == "acars":
        cmd = ["acarsdec", "-o", "4", "-g", str(gain), *share, *device_args("acarsdec", rt), *[f"{f:.3f}" for f in freqs]]
    else:
        cmd = ["dumpvdl2", "--output", "decoded:json:file:path=-", *share, *device_args("dumpvdl2", rt), "--gain", str(gain),
               *[f"{f:.3f}M" for f in freqs]]

    def on_line(line: str) -> None:
        datalink.ingest_line(source, line)

    await start_lines(source, cmd, on_line, {"freqs": freqs, "gain": gain}, datalink.decoder_log,
                      cmd[0], rt=rt)
    datalink.reset_live(source)
    return ""


async def start_uat(gain: float | None, rt: Runtime) -> str:
    await _release_for("uat", rt)
    try:
        await asyncio.to_thread(uat.start, rt.serial or "", gain)
    except Exception as e:
        rt.mode = "idle"
        return f"dump978: {e}"[:500]
    _begin("uat", {"freq_mhz": 978.0, "gain": gain}, rt)
    return ""


# ---------- radiossondas (container radiosonde_auto_rx) ----------

def _self_container() -> Any:
    return _docker().containers.get(os.environ.get("HOSTNAME", "urutau-api"))


def sonde_status() -> dict[str, Any]:
    try:
        c = _docker().containers.get(SONDE_NAME)
        return {"running": c.status == "running", "status": c.status}
    except Exception:
        return {"running": False, "status": "ausente"}


async def start_sonde(lat: float, lon: float, gain: float, min_mhz: float, max_mhz: float,
                      rt: Runtime | None = None) -> str:
    rt = rt or state
    await _release_for("sonde", rt)
    decoders.log["sonde"].clear()
    from . import feeders

    def run() -> str:
        cli = _docker()
        try:
            cli.containers.get(SONDE_NAME).remove(force=True)
        except Exception:
            pass
        me = _self_container()
        net = next(iter(me.attrs["NetworkSettings"]["Networks"]))
        api_host = me.attrs["Config"]["Hostname"]
        try:
            api_host = me.name
        except Exception:
            pass
        # a config do auto_rx é gerada a partir do exemplo da própria imagem.
        # SondeHub fica DESLIGADO, a não ser que a pessoa o ligue na aba Feeders (feeders.sonde_settings).
        # device_idx aceita índice ou serial; o exemplo traz [sdr_2] — apagamos para não disputar o ADS-B.
        idx = device_args("sonde", rt)[0]
        sets = {
            "station_lat": lat, "station_lon": lon, "station_alt": 20,
            "sondehub_enabled": "False", "uploader_callsign": "LOCAL",
            "min_freq": min_mhz, "max_freq": max_mhz, "gain": gain,
            "payload_summary_enabled": "True", "payload_summary_host": api_host,
            "payload_summary_port": 55673, "web_control": "False",
        }
        sets |= feeders.sonde_settings()
        sed = " ".join(f"-e 's|^{k} = .*|{k} = {v}|'" for k, v in sets.items())
        script = (
            f"cp station.cfg.example station.cfg && sed -i {sed} station.cfg && "
            f"sed -i '0,/^device_idx = .*/s//device_idx = {idx}/' station.cfg && "
            f"sed -i '/^\\[sdr_2\\]/,/^##############################/{{ /^##############################/!d; }}' station.cfg && "
            f"exec python3 auto_rx.py"
        )
        cli.containers.run(
            SONDE_IMAGE,
            name=SONDE_NAME,
            entrypoint=["/usr/bin/tini", "--", "sh", "-c", script],
            working_dir="/opt/auto_rx",
            detach=True,
            network=net,
            ports={"5000/tcp": (BIND, 5000)},
            volumes={"/dev/bus/usb": {"bind": "/dev/bus/usb", "mode": "rw"}},
            device_cgroup_rules=["c 189:* rwm"],
            labels={"urutau": "radiosonde"},
        )
        return ""

    try:
        err = await asyncio.to_thread(run)
    except Exception as e:
        err = f"radiosonde: {e}"
    if err:
        rt.mode = "idle"
        rt.last_error = err
        return err
    _begin("sonde", {"min_mhz": min_mhz, "max_mhz": max_mhz, "gain": gain}, rt)
    return ""


async def stop_sonde() -> None:
    def run() -> None:
        try:
            c = _docker().containers.get(SONDE_NAME)
        except Exception:
            return
        try:
            tail = c.logs(tail=30).decode(errors="replace").splitlines()
            decoders.log["sonde"].extend(t[:300] for t in tail)
        except Exception:
            pass
        c.remove(force=True)

    await asyncio.to_thread(run)


def sonde_logs(n: int = 30) -> list[str]:
    try:
        c = _docker().containers.get(SONDE_NAME)
        return [t[:300] for t in c.logs(tail=n).decode(errors="replace").splitlines()]
    except Exception:
        return list(decoders.log["sonde"])


# ---------- ADS-B / idle / espectro ----------

async def start_adsb() -> None:
    await stop_proc()
    await drain_audio()
    await set_ultrafeeder(True)
    _begin("adsb", {})


async def start_idle() -> None:
    await stop_proc()
    await drain_audio()
    await set_ultrafeeder(False)
    _begin("idle", {})


async def run_spectrum(start_mhz: float, end_mhz: float, bin_khz: float, gain: float, seconds: int = 12,
                       rt: Runtime | None = None) -> list[dict[str, float]]:
    rt = rt or state
    if rt is state and not has_main():
        state.last_error = NO_MAIN
        return []
    await stop_proc(rt)
    if rt is state:
        await set_ultrafeeder(False)
    # limpa os parâmetros do modo anterior (senão o status seguia mostrando a freq. do FM/airband)
    _begin("spectrum", {"start_mhz": start_mhz, "end_mhz": end_mhz}, rt)
    out = f"/tmp/spectrum_{time.time_ns()}.csv"
    bin_hz = int(bin_khz * 1000)
    proc = await asyncio.create_subprocess_exec(
        "rtl_power", *device_args("rtl_power", rt),
        "-f", f"{start_mhz}M:{end_mhz}M:{bin_hz}", "-g", str(gain), "-i", "1", "-e", f"{seconds}s", out,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    rt.proc = proc
    rt.procs = [proc]
    stderr = await proc.stderr.read() if proc.stderr else b""
    await proc.wait()
    rt.proc = None
    rt.procs = []
    if proc.returncode not in (0, -15) and not os.path.exists(out):
        rt.last_error = stderr.decode(errors="replace")[-400:]
        rt.mode = "idle"
        return []

    points: dict[float, list[float]] = {}
    with open(out) as f:
        for line in f:
            parts = line.strip().split(",")
            if len(parts) < 7:
                continue
            try:
                low = float(parts[2])
                step = float(parts[4])
                for i, v in enumerate(parts[6:]):
                    hz = low + i * step
                    points.setdefault(hz, []).append(float(v))
            except ValueError:
                continue
    try:
        os.remove(out)
    except OSError:
        pass
    series = [
        {"hz": hz, "mhz": hz / 1e6, "db": sum(vals) / len(vals)}
        for hz, vals in sorted(points.items())
    ]
    rt.spectrum = series
    rt.spectrum_meta = {
        "start_mhz": start_mhz,
        "end_mhz": end_mhz,
        "bin_khz": bin_khz,
        "gain": gain,
        "seconds": seconds,
        "points": len(series),
        "ts": time.time(),
    }
    rt.mode = "idle"
    rt.params = {}
    rt.last_error = ""
    return series


_bg_tasks: set[asyncio.Task] = set()


def _spawn_recovery(reason: str, serial: str = "") -> None:
    if _bg_tasks or usbrecover._lock.locked():
        return
    t = asyncio.create_task(usb_recover(reason, serial))
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


async def usb_recover(reason: str, serial: str = "") -> None:
    """Sinal de queda do USB: espera, reseta a porta e tenta de novo (política em `usbrecover`).
    Dá certo → volta ao que estava rodando; falha 3x → o dongle é tratado como desconectado."""
    from . import flightlog, modes  # import tardio: modes importa sdr
    if not serial and (dual() or configured_receivers()):
        serial = sdr_serial()
    if configured_receivers() and serial not in (adsb_serial(), sdr_serial()):
        return  # receptor dedicado: o supervisor cuida (receivers.py)
    if dual() and serial not in (adsb_serial(), sdr_serial()):
        return
    was_adsb = serial == adsb_serial() if dual() else state.mode == "adsb"
    held_by_us = not was_adsb and state.mode in HOLDS_DONGLE
    if held_by_us:
        await stop_proc()  # o handle do processo já é inútil depois da queda
        state.mode = "idle"
        state.params = {}
    # o dongle do ultrafeeder fica com ele: não dá para abrir para testar, basta voltar ao barramento
    probe = None if (was_adsb or (dual() and serial and serial == adsb_serial())) else usbrecover.probe_open
    flightlog.log_event("usb", f"queda detectada, tentando reset: {reason[:160]}")
    ok = await usbrecover.recover(serial, probe=probe, reason=reason)
    flightlog.log_event("usb", usbrecover.status["detail"] if ok else "dongle desconectado: " + usbrecover.status["detail"])
    if not ok:
        state.last_error = "dongle USB sem resposta depois de 3 tentativas de reset: parece desconectado"
        return
    state.last_error = ""
    if was_adsb:
        try:
            await asyncio.to_thread(_docker().containers.get(UF_NAME).restart)
        except Exception as e:
            state.last_error = f"docker: {e}"
    elif state.mode == "idle":
        st = modes.remembered()
        await modes.apply(st["mode"], st.get("freq"), st.get("gain"), st.get("freqs"), origin="usb: recuperado")


async def guard_loop() -> None:
    """Enquanto a API (ou a sonda) segura o dongle, o ultrafeeder tem de ficar parado.
    Um `docker compose up` de qualquer serviço o religa pela cadeia de depends_on, e aí o readsb
    disputa o USB. Este laço o derruba de novo. Em dual não age (cada um no seu dongle).
    Também percebe a sonda morrendo sozinha."""
    present: set[str] = set()
    missing: set[str] = set()
    while True:
        await asyncio.sleep(5)
        try:
            now = {d["serial"] for d in await asyncio.to_thread(usbrecover.find_dongles)}
            gone = present - now
            present = now
            gone -= set(dedicated)
            if gone and not _bg_tasks:
                missing = gone
                _spawn_recovery("dongle saiu do barramento USB", sorted(gone)[0])
            if missing and missing <= now and not _bg_tasks:
                missing.clear()
                if usbrecover.status["state"] == "disconnected":
                    usbrecover.status.update(state="ok", detail="USB reconectado")
                    if state.last_error.startswith("dongle USB"):
                        state.last_error = ""
            if state.mode in HOLDS_DONGLE and not dual():
                uf = await asyncio.to_thread(ultrafeeder_status)
                if uf.get("running"):
                    datalink.decoder_log.append("api: ultrafeeder religado por fora; parando para liberar o dongle")
                    decoders.log.get(state.mode, decoders.log["rds"]).append(
                        "api: ultrafeeder religado por fora; parando para liberar o dongle")
                    await set_ultrafeeder(False)
            if state.mode == "sonde":
                st = await asyncio.to_thread(sonde_status)
                if not st["running"]:
                    logs = await asyncio.to_thread(sonde_logs, 6)
                    await stop_proc()
                    state.mode = "idle"
                    state.last_error = f"radiosonde parou ({st['status']}): {' | '.join(logs[-4:])}"[:500]
        except Exception:
            pass


def status() -> dict[str, Any]:
    from . import receivers  # import tardio: receivers importa sdr
    is_dual = dual()
    return {
        "mode": state.mode,
        "params": state.params,
        "listeners": len(state.audio_queues),
        "started_at": state.started_at,
        "last_error": state.last_error,
        "ultrafeeder": ultrafeeder_status(),
        "spectrum_meta": state.spectrum_meta,
        "has_spectrum": bool(state.spectrum),
        "dual": is_dual,
        "usb_recovery": dict(usbrecover.status),
        "adsb_serial": adsb_serial(),
        "sdr_serial": sdr_serial(),
        "has_main": has_main(),
        "receivers": receivers.summary(),
        "dongle_hint": (
            "Papéis definidos na aba Receptores"
            if configured_receivers()
            else "Dois dongles: ADS-B permanente + decodificadores no outro"
            if is_dual
            else "RTL-SDR V4 via USB (um modo por vez)"
        ),
    }
