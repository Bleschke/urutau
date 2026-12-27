# Autor: Brian Leschke — https://github.com/bleschke
"""Serviços por satélite que ficam no ar o tempo todo. Todos, menos o Iridium, usam o SatDump que já vem na imagem.

- `stdc`: Inmarsat-C (EGC). Só entram os avisos públicos (SafetyNET e avisos do sistema). As mensagens de um navio
  para outro endereço e o FleetNET, que é por assinatura, são descartados sem gravar nem mostrar.
- `aero`: ACARS por satélite (canal P, solo → aeronave). Vai para o mesmo registro do ACARS e do VDL2. Voz, não.
- `orbcomm`: posição dos satélites, que eles mesmos transmitem. O conteúdo dos pacotes não é interpretado.
- `goes`: imagens e boletins do GOES (HRIT).
- `iridium`: posição dos satélites (ring alert) e ACARS, com o iridium-sniffer, que só entra na imagem se pedido
  (IRIDIUM=1, ver api/Dockerfile.local). Voz, pager e posição de telefones ficam de fora: são de terceiros.

Inmarsat e Aero são canais de 1 a 10 kHz: 1 ppm de erro do cristal em 1,5 GHz (1,5 kHz) já tira o sinal do alcance
do demodulador. Antes de cada tentativa uma gravação curta mede o desvio (carrier.py); sem quadros em 75 s,
passa ao candidato seguinte. O que funcionou fica guardado.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Any

from . import carrier, datalink, decoders, flightlog, obs, rtl_index, satdump_cfg, sdr, store

MODES = ("stdc", "aero", "orbcomm", "goes", "iridium", "gk2a", "elektro")
# satélites geoestacionários de imagem (LRIT/HRIT), recebidos como o GOES: antena parabólica e LNA de banda L.
# O GOES cobre as Américas; GK-2A a Ásia-Pacífico (Coreia) e o Elektro-L a Europa/Ásia (Rússia).
IMG_SERVICES = {
    "goes": {"dir": "goes", "pipeline": "goes_hrit", "samp": 2_400_000, "band": (1670.0, 1710.0), "freq": 1694.1},
    "gk2a": {"dir": "gk2a", "pipeline": "gk2a_lrit", "samp": 1_000_000, "band": (1690.0, 1695.0), "freq": 1692.14},
    "elektro": {"dir": "elektro", "pipeline": "elektro_lrit", "samp": 1_000_000, "band": (1690.0, 1693.0),
                "freq": 1691.0},
}
OUT = store.DATA / "satcom"
GOES_DIR = store.DATA / "goes"


def img_dir(service: str) -> Path:
    return store.DATA / IMG_SERVICES[service]["dir"]
UDP = {"stdc": 41541, "aero": 41542}
AERO_PIPES = {600: "inmarsat_aero_6", 1200: "inmarsat_aero_12", 10500: "inmarsat_aero_105"}
BANDS = {"stdc": (1525.0, 1559.0), "aero": (1525.0, 1559.0), "goes": (1670.0, 1710.0), "iridium": (1616.0, 1627.0),
         "gk2a": (1690.0, 1695.0), "elektro": (1690.0, 1693.0)}
ORBCOMM_MHZ = 137.5  # o pipeline cobre 137–138 MHz inteiros e acha os canais sozinho
# canal fora do centro: o RTL-SDR tem um pico em DC
SHIFT_HZ = 30_000
# sem medida do desvio, tenta em volta do último que funcionou; o demodulador aceita uns ±300 Hz
OFFSETS_HZ = [0] + [s * k * 500 for k in range(1, 9) for s in (1, -1)]
MEASURE_S = 5
MIN_FRAMES = 3  # um CRC certo por acaso não conta como sinal
SEARCH_S = 75.0
LOST_S = 1800.0  # sem quadros por isso, volta a procurar
FRM_MAX_BYTES = 200_000_000
IRIDIUM_WEB = 41543  # página de estado do iridium-sniffer, só dentro do container
IRIDIUM_RATE = 2_400_000
EGC_REPEAT_S = 2 * 86400.0  # os avisos são repetidos por dias
IMG_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif")

# estado de cada serviço enquanto roda (o painel mostra)
live: dict[str, dict[str, Any]] = {}
tries: dict[str, int] = {}  # tentativas de sintonia desde o último sinal
_transports: list[asyncio.DatagramTransport] = []
_tasks: set[asyncio.Task] = set()
_orb_last: dict[int, float] = {}
_iri_seen: dict[int, tuple] = {}
_aero_last: dict[Any, Any] = {}


# ---------- pipelines ----------

def pipelines_dir() -> Path:
    return satdump_cfg.SATDUMP_CFG.parent / "pipelines"


def _demod(mode: str, rate: int) -> tuple[str, dict[str, Any]]:
    if mode == "stdc":
        return "psk_demod", {"constellation": "bpsk", "agc_rate": 0.1, "symbolrate": 1200, "rrc_taps": 31,
                             "rrc_alpha": 0.6, "pll_bw": 0.03}
    if rate == 10500:
        return "psk_demod", {"constellation": "oqpsk", "agc_rate": 0.2, "symbolrate": 5250.0, "rrc_alpha": 1.0,
                             "pll_bw": 0.01}
    return "sdpsk_demod", {"symbolrate": rate, "rrc_alpha": 0.4}


def pipelines() -> dict[str, Any]:
    """Os pipelines Inmarsat de fábrica, com a saída por UDP local em vez de um arquivo JSON por pacote."""
    def pipe(name: str, demod: tuple[str, dict[str, Any]], dec: str, dec_p: dict[str, Any], parser: str, port: int):
        return {"name": name, "live": True, "live_cfg": [[1, 0], [2, 0], [3, 0]], "work": {
            "baseband": {}, "soft": {demod[0]: demod[1]}, "frm": {dec: dec_p},
            "msg": {parser: {"save_files": False, "station_id": "",
                             "udp_sinks": {"urutau": {"address": "127.0.0.1", "port": port}}}}}}

    fec = {600: (False, 0, 6, 3), 1200: (False, 0, 9, 2), 10500: (True, 178, 78, 1)}
    out = {"urutau_std_c": pipe("Urutau STD-C", _demod("stdc", 0), "inmarsat_stdc_decoder", {},
                                "inmarsat_stdc_parser", UDP["stdc"])}
    for rate, base in AERO_PIPES.items():
        oqpsk, dummy, cols, blocks = fec[rate]
        out[base.replace("inmarsat", "urutau")] = pipe(
            f"Urutau Aero {rate}", _demod("aero", rate), "inmarsat_aero_decoder",
            {"oqpsk": oqpsk, "dummy_bits": dummy, "inter_cols": cols, "inter_blocks": blocks},
            "inmarsat_aero_parser", UDP["aero"])
    return out


def install_pipelines() -> None:
    d = pipelines_dir()
    text = json.dumps(pipelines(), indent=1)
    f = d / "Urutau.json"
    if d.is_dir() and (not f.exists() or f.read_text() != text):
        f.write_text(text)


# ---------- início ----------

def check(mode: str, freq: float | None, rate: int | None = None) -> str:
    if mode in BANDS and freq is not None and not BANDS[mode][0] <= freq <= BANDS[mode][1]:
        return "frequência fora da faixa deste serviço"
    if mode == "aero" and rate is not None and rate not in AERO_PIPES:
        return "taxa do Aero inválida: use 600, 1200 ou 10500"
    return ""


def pick_offset(mode: str, found: list[int], cfg: dict[str, Any]) -> int:
    """O candidato medido mais perto do último desvio que funcionou; a cada tentativa, o seguinte."""
    base = int((cfg.get("satcom_offsets") or {}).get(mode) or 0)
    n = tries.get(mode, 0)
    if found:
        return sorted(found, key=lambda h: abs(h - base))[n % len(found)]
    return base + OFFSETS_HZ[n % len(OFFSETS_HZ)]


async def measure(mode: str, freq: float, gain: float, rate: int, bias: bool, rt: sdr.Runtime,
                  turn: float) -> list[int]:
    """Grava alguns segundos com o rtl_sdr e devolve os desvios possíveis do canal (vazio se não deu)."""
    path = OUT / f"{mode}.iq"
    hz = str(round(freq * 1e6) - SHIFT_HZ)
    cmd = [*sdr.device_args("rtl_fm", rt), "-f", hz, "-s", str(carrier.RATE), "-g", f"{gain:g}",
           "-n", str(MEASURE_S * carrier.RATE), str(path)]
    try:
        if bias:
            p = await sdr._spawn(*biast_cmd(True, rt), rt=rt)
            await asyncio.wait_for(p.communicate(), timeout=10)
        p = await sdr._spawn("rtl_sdr", *cmd, rt=rt)
        await asyncio.wait_for(p.communicate(), timeout=MEASURE_S + 15)
        iq = await asyncio.to_thread(path.read_bytes)
        kind = "stdc" if mode == "stdc" else str(rate)
        # o primeiro meio segundo tem o ganho e o sintonizador ainda se ajustando
        return await asyncio.to_thread(carrier.find, iq[carrier.RATE:], SHIFT_HZ, kind)
    except (OSError, TimeoutError, ValueError) as e:
        decoders.log[mode].append(f"api: não deu para medir o desvio: {e or type(e).__name__}")
        return []
    finally:
        path.unlink(missing_ok=True)
        if rt.started_at == turn:  # senão outro modo já assumiu este receptor
            procs, rt.procs = rt.procs, []
            await asyncio.gather(*(sdr._kill(p) for p in procs))


def biast_cmd(on: bool, rt: sdr.Runtime | None) -> list[str]:
    serial = rt.serial if rt is not None and rt.serial else sdr.sdr_serial()
    return ["rtl_biast", "-d", rtl_index.selector(serial) or "0", "-b", "1" if on else "0"]


def iridium_command(freq: float, gain: float, bias: bool, rt: sdr.Runtime | None = None) -> str:
    """Só os canais de texto que usamos: `--acars-json` no stdout e o estado na página local."""
    hz = str(round(freq * 1e6))
    src = ["rtl_sdr", *sdr.device_args("rtl_fm", rt), "-f", hz, "-s", str(IRIDIUM_RATE), "-g", f"{gain:g}", "-"]
    dec = ["stdbuf", "-oL", "iridium-sniffer", "-f", "/dev/stdin", "--format=cu8", "-c", hz, "-r", str(IRIDIUM_RATE),
           "--acars-json", f"--web={IRIDIUM_WEB}", "--status=10"]
    return f"{shlex.join(biast_cmd(bias, rt))} >/dev/null 2>&1; {shlex.join(src)} | {shlex.join(dec)}"


def command(mode: str, freq: float, gain: float, rate: int, bias: bool, offset: int, out: Path,
            rt: sdr.Runtime | None = None) -> list[str]:
    narrow = mode in UDP
    if mode in IMG_SERVICES:
        pipeline, samp = IMG_SERVICES[mode]["pipeline"], IMG_SERVICES[mode]["samp"]
    else:
        pipeline = {"stdc": "urutau_std_c", "orbcomm": "orbcomm_stx_auto"}.get(mode) \
            or AERO_PIPES[rate].replace("inmarsat", "urutau")
        samp = {"orbcomm": 1_024_000}.get(mode, 240_000)
    hz = round(freq * 1e6) + offset - (SHIFT_HZ if narrow else 0)
    cmd = ["satdump", "live", pipeline, str(out), "--source", "rtlsdr", *sdr.device_args("satdump", rt),
           "--samplerate", str(samp), "--frequency", str(hz), "--gain", f"{gain:g}"]
    if narrow:
        cmd += ["--freq_shift", str(-SHIFT_HZ)]
    if bias:
        cmd += ["--bias"]
    return cmd


async def start(rt: sdr.Runtime, mode: str, freq: float, gain: float, rate: int, bias: bool,
                keep: bool = False) -> str:
    """`keep`: nova tentativa de sintonia; o estado da tela continua."""
    if err := check(mode, freq, rate):
        return err
    if mode == "iridium" and not shutil.which("iridium-sniffer"):
        return "o decodificador do Iridium não está na imagem: ponha IRIDIUM=1 no .env e rode ./install.sh"
    out = img_dir(mode) if mode in IMG_SERVICES else OUT / mode
    if mode not in IMG_SERVICES:
        await asyncio.to_thread(shutil.rmtree, out, True)
    out.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(install_pipelines)
    except OSError as e:
        return f"satdump: {e}"
    if not keep:
        tries.pop(mode, None)
        live[mode] = {"frames": 0, "kept": 0, "dropped": 0, "last_frame": 0.0, "snr": None, "since": 0}
        if mode in ("aero", "iridium"):
            datalink.reset_live(mode)
        if mode in obs.SOURCES:
            obs.start_session(mode)
    off = 0
    session = datalink.sessions.get(mode)
    if mode in UDP:
        await sdr._release_for(mode, rt)
        sdr._begin(mode, {"freq_mhz": freq, "gain": gain, "bias": bias, "measuring": True}, rt)
        turn = rt.started_at
        found = await measure(mode, freq, gain, rate, bias, rt, turn)
        if rt.mode != mode or rt.started_at != turn:
            return "o modo mudou durante a medida do desvio"
        off = pick_offset(mode, found, store.load_config())
    live[mode] = live[mode] | {"tuned": time.time(), "since": 0, "snr": None}
    params: dict[str, Any] = {"freq_mhz": freq, "gain": gain, "bias": bias, "offset_hz": off}
    if mode == "aero":
        params["rate"] = rate
    sink = decoders.log[mode]
    if mode == "iridium":
        await sdr.start_lines(mode, iridium_command(freq, gain, bias, rt), iridium_line, params, sink,
                              "iridium-sniffer", rt=rt)
        _spawn(_watch(rt, mode, freq, gain, rate, bias, rt.proc))
        return ""
    # tudo passa pelo filtro: o SatDump escreve no log o texto das mensagens que descartamos
    cmd = "stdbuf -oL -eL " + shlex.join(command(mode, freq, gain, rate, bias, off, out, rt)) + " 2>&1"

    def on_line(line: str) -> None:
        if mode == "goes" and re.search(r"Writing file|Saving", line):
            _frame(mode, True)
        text = log_line(line)
        if text is None:
            return
        if m := re.search(r"SNR : (-?[\d.]+)dB", text):
            live[mode]["snr"] = round(float(m[1]), 1)
        sink.append(text)
        rt.log.append(text)

    await sdr.start_lines(mode, cmd, on_line, params, sink, "satdump", rt=rt)
    if session:  # trocar de processo encerra a sessão do datalink; numa nova tentativa ela continua
        datalink.sessions[mode] = session
    _spawn(_watch(rt, mode, freq, gain, rate, bias, rt.proc))
    return ""


def _spawn(coro: Any) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


_LOG_OK = re.compile(r"Progress|SNR|Lock|Device|RTL-SDR|Using input|Could not|Fatal|\((?:E|C)\)|[Ee]rror", re.A)


def log_line(line: str) -> str | None:
    """Linha do SatDump que pode aparecer na tela: andamento e erros, nunca o texto das mensagens."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    if not re.match(r"\[\d\d:\d\d:\d\d", text) or not _LOG_OK.search(text) or "essage" in text or "Invalid CRC" in text:
        return None
    text = re.sub(r"Progress (?:-?inf|-?nan|[\d.]+)%+,? ?", "", text)
    return None if text.endswith(")") else text[:300]


async def _watch(rt: sdr.Runtime, mode: str, freq: float, gain: float, rate: int, bias: bool, proc: Any) -> None:
    """Acompanha um processo: procura o desvio (Inmarsat) e lê os quadros do Orbcomm."""
    pos = 0

    async def again() -> None:
        from . import receivers  # import tardio: receivers importa satcom
        async with receivers._lock:  # ninguém troca o papel do receptor no meio
            if rt.proc is not proc or rt.mode != mode:
                return
            rt.params = {**rt.params, "bias": False}  # não corta a alimentação do LNA entre uma tentativa e outra
            await sdr.stop_proc(rt)
            if rt.mode != mode or rt.procs:  # trocaram de modo enquanto o processo fechava
                return
            if err := await start(rt, mode, freq, gain, rate, bias, keep=True):
                await sdr.stop_proc(rt)
                rt.mode, rt.params, rt.last_error = "idle", {}, err

    while rt.proc is proc and rt.mode == mode:
        await asyncio.sleep(5)
        if rt.proc is not proc or rt.mode != mode:
            return
        st, now = live[mode], time.time()
        if mode == "orbcomm":
            f = OUT / mode / "orbcomm_stx_auto.frm"
            pos = await asyncio.to_thread(read_frames, f, pos)
            if pos > FRM_MAX_BYTES:
                await again()
                return
        if mode == "iridium":
            await asyncio.to_thread(poll_iridium)
        if mode not in UDP:
            continue
        good = st["since"] >= MIN_FRAMES
        if good:
            await asyncio.to_thread(_save_offset, mode, rt.params.get("offset_hz", 0))
        if now - (st["last_frame"] if good else st["tuned"]) > (LOST_S if good else SEARCH_S):
            tries[mode] = tries.get(mode, 0) + 1
            await again()
            return


def _save_offset(mode: str, hz: int) -> None:
    saved = dict(store.load_config().get("satcom_offsets") or {})
    if saved.get(mode, 0) != hz:
        saved[mode] = hz
        store.save_config({"satcom_offsets": saved})
    tries[mode] = 0


# ---------- mensagens ----------

def _frame(mode: str, kept: bool | None) -> None:
    st = live.get(mode)
    if st is not None:
        st["frames"] += 1
        st["since"] = st.get("since", 0) + 1
        st["last_frame"] = time.time()
        if kept is not None:
            st["kept" if kept else "dropped"] += 1


def egc(o: dict[str, Any]) -> dict[str, Any] | None:
    """Aviso público completo (EGC SafetyNET ou do sistema), ou None. Decide pelo tipo, não pelo texto."""
    # 0x30 = aviso curto, num pacote só; os longos chegam em partes e o SatDump os junta em "EGC Message"
    if o.get("pkt_name") != "EGC Message" and (o.get("descriptor") or {}).get("type") != 0x30:
        return None
    service = str(o.get("service_code_and_address_name") or "")
    text = str(o.get("message") or "").replace("\r", "").strip()
    if not service.startswith(("SafetyNET", "System")) or not text:
        return None
    return {"service": service, "priority": str(o.get("priority") or ""), "text": text,
            "seq": o.get("message_sequence_number")}


def ingest(mode: str, data: bytes) -> bool:
    """Um datagrama do SatDump. Devolve se foi gravado."""
    try:
        o = json.loads(data)
    except ValueError:
        return False
    if not isinstance(o, dict):
        return False
    if mode == "aero":
        # o analisador do SatDump repete a última mensagem dividida de um avião quando chega outra dele
        same = _aero_last.get(o.get("plane_reg")) == o.get("message") and bool(o.get("message"))
        kept = o.get("msg_name") == "ACARS" and not same and datalink.ingest_line("aero", json.dumps(o)) is not None
        if kept:
            _aero_last[o.get("plane_reg")] = o.get("message")
            if len(_aero_last) > 2000:
                _aero_last.clear()
        _frame(mode, kept)
        return kept
    m = egc(o)
    # quadros de serviço da rede não são mensagens: contam como sinal, não como descarte
    _frame(mode, m is not None if o.get("pkt_name") else m is not None or None)
    if m is None:
        return False
    key = hashlib.sha1(re.sub(r"\s+", " ", m["text"]).encode()).hexdigest()[:12]
    new = not obs.seen_since("stdc", key, time.time() - EGC_REPEAT_S)
    obs.record("stdc", key, m, text=m["text"][:8000], keep_message=new)
    return True


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def datagram_received(self, data: bytes, addr: Any) -> None:
        _spawn(asyncio.to_thread(ingest, self.mode, data))


async def listen() -> None:
    loop = asyncio.get_running_loop()
    for mode, port in UDP.items():
        try:
            tr, _ = await loop.create_datagram_endpoint(lambda m=mode: _Listener(m), local_addr=("127.0.0.1", port))
            _transports.append(tr)
        except OSError as e:
            print(f"satcom {mode}: {e}", flush=True)


def close() -> None:
    while _transports:
        _transports.pop().close()


# ---------- Orbcomm ----------

def fletcher_ok(b: bytes) -> bool:
    c0 = c1 = 0
    for x in b:
        c0 = (c0 + x) & 0xFF
        c1 = (c1 + c0) & 0xFF
    return c0 == 0 and c1 == 0


def ephemeris(pkt: bytes) -> tuple[int, float, float, float] | None:
    """Pacote 0x1F (24 bytes): (satélite, lat, lon, altitude km). Posição ECEF em 20 bits por eixo."""
    if len(pkt) != 24 or pkt[0] != 0x1F or not fletcher_ok(pkt):
        return None
    body = pkt[2:22][::-1]
    bits = int.from_bytes(body[5:20], "big")
    v = [(bits >> (100 - 20 * i)) & 0xFFFFF for i in range(6)]
    r = 8378155.0
    x, y, z = ((2.0 * v[i] * r / 1048576.0 - r) / 1000.0 for i in (5, 4, 3))
    p = math.hypot(x, y)
    dist = math.hypot(p, z)
    if not 6900 < dist < 7500:  # órbita de ~700–800 km; fora disso o pacote veio com erro
        return None
    lat = math.degrees(math.atan2(z, p * (1 - 0.00669438 * 6378.137 / dist)))
    return pkt[1] + 70, round(lat, 3), round(math.degrees(math.atan2(y, x)), 3), round(dist - 6371.0, 1)


def read_frames(path: Path, pos: int) -> int:
    """Lê os quadros de 600 bytes novos desde `pos`; devolve a posição seguinte."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(pos)
            data = f.read(min(size - pos, 6_000_000))
    except (OSError, ValueError):
        return pos
    n = len(data) // 600
    for i in range(n):
        frame, good = data[i * 600:(i + 1) * 600], False
        for k in range(49):
            e = ephemeris(frame[k * 12:k * 12 + 24]) if frame[k * 12] == 0x1F else None
            if e is None:
                continue
            good = True
            sat, lat, lon, alt = e
            if time.time() - _orb_last.get(sat, 0) >= 10:
                _orb_last[sat] = time.time()
                obs.record("orbcomm", f"ORBCOMM {sat}", {"sat": sat, "alt_km": alt}, lat=lat, lon=lon, alt=alt * 1000)
        _frame("orbcomm", good)
    return pos + n * 600


# ---------- Iridium ----------

def iridium_line(line: str) -> None:
    """Uma mensagem ACARS em JSON; o resto da saída (quadros brutos) é ignorado."""
    if not line.startswith("{"):
        return
    try:
        o = json.loads(line)["iridium"]
        if not isinstance(o["acars"], dict):
            return
    except (ValueError, KeyError, TypeError):
        return
    kept = datalink.ingest_line("iridium", json.dumps(o)) is not None
    _frame("iridium", kept)


def iridium_state(state: dict[str, Any]) -> int:
    """Grava a posição mais nova de cada satélite. Não lê `mt` (telefones) nem os campos de pager."""
    n = 0
    done: set[int] = set()
    for p in state.get("ra") or []:  # mais novo primeiro
        try:
            sat, lat, lon, alt, t = int(p["sat"]), float(p["lat"]), float(p["lon"]), float(p["alt"]), p["t"]
        except (KeyError, TypeError, ValueError):
            continue
        if sat in done:
            continue
        done.add(sat)
        if not 600 < alt < 900 or abs(lat) > 90 or abs(lon) > 180 or _iri_seen.get(sat) == (t, lat, lon):
            continue
        _iri_seen[sat] = (t, lat, lon)
        obs.record("iridium", f"IRIDIUM {sat}", {"sat": sat, "alt_km": alt}, lat=lat, lon=lon, alt=alt * 1000)
        _frame("iridium", True)
        n += 1
    return n


def poll_iridium() -> None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{IRIDIUM_WEB}/api/state", timeout=3) as r:
            iridium_state(json.load(r))
    except (OSError, ValueError, AttributeError):
        pass


# ---------- GOES ----------

def goes_files(root: Path | None = None) -> list[Path]:
    base = (root or GOES_DIR) / "IMAGES"
    if not base.is_dir():
        return []
    out = []
    for d, _dirs, names in os.walk(base):
        out += [Path(d) / n for n in names if n.lower().endswith(IMG_SUFFIXES)]
    return out


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def goes_images(limit: int = 60, service: str = "goes") -> dict[str, Any]:
    root = img_dir(service)
    files = sorted(goes_files(root), key=_mtime, reverse=True)
    items = []
    for p in files[:limit]:
        rel = p.relative_to(root).as_posix()
        items.append({"path": rel, "name": p.stem, "group": "/".join(rel.split("/")[1:-1][:2]), "ts": _mtime(p)})
    texts = sorted((root / "EMWIN").glob("*.[tT][xX][tT]"), key=_mtime, reverse=True) if service == "goes" else []
    return {"images": items, "total": len(files), "bytes": _tree_bytes(root),
            "bulletins": [{"path": f"EMWIN/{p.name}", "name": p.stem, "ts": _mtime(p)} for p in texts[:40]]}


def _tree_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) if root.is_dir() else 0


def prune_goes(now: float | None = None, service: str = "goes") -> int:
    """Apaga o que passou do prazo e, se ainda passar do limite, o mais antigo. O GOES manda gigabytes por dia."""
    cfg = store.load_config()
    now = now or time.time()
    root = img_dir(service)
    max_bytes = float(cfg.get("goes_max_gb") or 5) * 1e9
    cut = now - float(cfg.get("goes_keep_h") or 48) * 3600
    files = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in root.rglob("*") if p.is_file()),
                   key=lambda x: x[0]) if root.is_dir() else []
    total, gone = sum(s for _, s, _ in files), 0
    for mt, size, p in files:
        if mt >= cut and total <= max_bytes:
            break
        try:
            p.unlink()
        except OSError:
            continue
        total -= size
        gone += 1
    return gone


async def loop() -> None:
    while True:
        try:
            n = sum(await asyncio.to_thread(prune_goes, None, s) for s in IMG_SERVICES)
            if n:
                flightlog.log_event("goes", f"{n} arquivos antigos apagados")
        except Exception as e:
            print(f"satcom: {e}", flush=True)
        await asyncio.sleep(600)


def view() -> dict[str, Any]:
    cfg = store.load_config()
    return {"live": live, "bias": bool(cfg.get("satcom_bias")), "gain": cfg.get("satcom_gain"),
            "stdc_freq_mhz": cfg.get("stdc_freq_mhz"), "aero_freq_mhz": cfg.get("aero_freq_mhz"),
            "aero_rate": cfg.get("aero_rate"), "goes_freq_mhz": cfg.get("goes_freq_mhz"),
            "iridium_freq_mhz": cfg.get("iridium_freq_mhz"), "iridium_ready": bool(shutil.which("iridium-sniffer")),
            "goes_keep_h": cfg.get("goes_keep_h"), "goes_max_gb": cfg.get("goes_max_gb"),
            "gk2a_freq_mhz": cfg.get("gk2a_freq_mhz"), "elektro_freq_mhz": cfg.get("elektro_freq_mhz"),
            "log": {m: list(decoders.log[m]) for m in MODES}}
