# Autor: Matheus C. Pestana
"""Troca de modo num lugar só: usado pelo `POST /api/mode` e pela agenda automática (satélites, sondas)."""
from __future__ import annotations

import json
import shlex
from typing import Any

from . import datalink, decoders, feeders, flightlog, obs, sdr, store

# Modo escolhido pela pessoa, para a API voltar a ele depois de um reinício. A captura de satélite e o
# scan de espectro são passageiros e não entram; o que a agenda liga sozinha também não.
STATE_PATH = store.DATA / "state.json"
_PERSIST = {"idle", "adsb", "fm", "airband", "acars", "vdl2", "ais", "ism", "aprs", "sonde",
            "stdc", "aero", "orbcomm", "goes", "iridium", "dapnet", "gk2a", "elektro", "twotone", "beacon406", "wefax"}


def _remember(mode: str, freq: float | None, gain: float | None, freqs: list[float] | None) -> None:
    try:
        STATE_PATH.write_text(json.dumps({"mode": mode, "freq": freq, "gain": gain, "freqs": freqs}))
    except OSError as e:
        print(f"state: {e}", flush=True)


def remembered() -> dict[str, Any]:
    try:
        st = json.loads(STATE_PATH.read_text())
        if st.get("mode") in _PERSIST:
            return st
    except (OSError, ValueError):
        pass
    return {"mode": "adsb"}


async def restore() -> None:
    """Chamado no início da API: retoma o último modo escolhido (ADS-B na primeira vez)."""
    st = remembered()
    ok, err = await apply(st["mode"], st.get("freq"), st.get("gain"), st.get("freqs"), origin="retomado")
    if not ok and st["mode"] != "adsb":
        await apply("adsb", origin=f"retomado; {st['mode']} falhou: {err}")

def _detail(mode: str, p: dict[str, Any]) -> str:
    if p.get("freq_mhz"):
        return f" {p['freq_mhz']} MHz"
    if p.get("freqs"):
        return f" {len(p['freqs'])} canais"
    if p.get("sat"):
        return f" {p['sat']}"
    return ""


async def launch(rt: sdr.Runtime, mode: str, freq: float | None, gain: float | None, freqs: list[float] | None,
                 cfg: dict[str, Any], extra: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """Inicia um decodificador ou rádio num receptor. Devolve (erro, valores usados, para virarem padrão)."""
    def pick(value: Any, key: str, default: Any = None) -> float:
        return float(value if value is not None else cfg.get(key, default))

    if mode in ("fm", "airband"):
        await sdr.start_fm(pick(freq, f"{mode}_freq_mhz"), pick(gain, f"{mode}_gain"), am=mode == "airband", rt=rt)
        return "", {}
    if mode in sdr.DATALINK:
        fl = freqs or cfg.get(f"{mode}_freqs") or datalink.DEFAULT_FREQS[mode]
        g = pick(gain, "datalink_gain", 40.0)
        err = await sdr.start_datalink(mode, fl, g, rt=rt)
        return err, {} if err else {f"{mode}_freqs": rt.params["freqs"], "datalink_gain": g}
    if mode == "ais":
        g = pick(gain, "ais_gain")
        await sdr.start_lines(
            "ais", ["AIS-catcher", *sdr.device_args("ais", rt), "-gr", "TUNER", str(g), "RTLAGC", "off", "-o", "5",
                    *feeders.decoder_args("ais")],
            decoders.ais_line, {"freqs": [161.975, 162.025], "gain": g}, decoders.log["ais"], "AIS-catcher", rt=rt)
        return "", {"ais_gain": g}
    if mode == "ism":
        fl = sorted({round(float(x), 3) for x in (freqs or cfg["ism_freqs"])})
        g = pick(gain, "ism_gain")
        cmd = ["rtl_433", *sdr.device_args("rtl_433", rt), "-g", str(g), "-F", "json", "-M", "time:unix", "-M", "level"]
        for x in fl:
            cmd += ["-f", f"{x}M"]
        if len(fl) > 1:
            cmd += ["-H", str(int(cfg.get("ism_hop_s", 60)))]
        await sdr.start_lines("ism", cmd, decoders.ism_line, {"freqs": fl, "gain": g}, decoders.log["ism"], "rtl_433",
                              rt=rt)
        return "", {"ism_freqs": fl, "ism_gain": g}
    if mode == "aprs":
        f, g = pick(freq, "aprs_freq_mhz"), pick(gain, "aprs_gain")
        # NBFM a 22,05 kHz → multimon-ng AFSK1200; -A imprime cada pacote como "APRS: CALL>DEST,PATH:..."
        dev = " ".join(shlex.quote(x) for x in sdr.device_args("rtl_fm", rt))
        rtl = f"rtl_fm {dev} " if dev else "rtl_fm "
        cmd = f"{rtl}-f {f}M -M fm -s 22050 -g {g} -E dc - | multimon-ng -t raw -a AFSK1200 -A -"
        await sdr.start_lines("aprs", f"stdbuf -oL sh -c {shlex.quote(cmd)}", decoders.aprs_line,
                              {"freq_mhz": f, "gain": g}, decoders.log["aprs"], "rtl_fm|multimon-ng", rt=rt,
                              errors="surrogateescape")
        return "", {"aprs_freq_mhz": f, "aprs_gain": g}
    if mode == "sonde":
        if rt is sdr.state and sdr.runtime_for("sonde"):
            return "as radiossondas já estão em outro receptor", {}
        g = pick(gain, "sonde_gain")
        rx = store.receiver()
        if rx is None:
            return "defina a localização da estação em Config antes de procurar sondas", {}
        err = await sdr.start_sonde(rx[0], rx[1], g, float(cfg["sonde_min_mhz"]), float(cfg["sonde_max_mhz"]), rt=rt)
        return err, {} if err else {"sonde_gain": g}
    if mode in ("stdc", "aero", "orbcomm", "goes", "iridium", "gk2a", "elektro"):
        from . import satcom  # import tardio: satcom importa sdr e obs
        x = extra or {}
        g = pick(gain, "satcom_gain", 40.0)
        f = satcom.ORBCOMM_MHZ if mode == "orbcomm" else pick(freq, f"{mode}_freq_mhz")
        rate = int(x.get("rate") or cfg.get("aero_rate") or 1200)
        bias = bool(cfg.get("satcom_bias") if x.get("bias") is None else x["bias"])
        err = await satcom.start(rt, mode, f, g, rate, bias)
        used: dict[str, Any] = {"satcom_gain": g, "satcom_bias": bias}
        if mode != "orbcomm":
            used[f"{mode}_freq_mhz"] = f
        if mode == "aero":
            used["aero_rate"] = rate
        return err, {} if err else used
    if mode == "wefax":
        from . import wefax
        g = pick(gain, "wefax_gain", 40.0)
        f = pick(freq, "wefax_freq_mhz", 7880.0 / 1000)
        err = await wefax.start(rt, f, g)
        return err, {} if err else {"wefax_freq_mhz": f, "wefax_gain": g}
    if mode == "beacon406":
        from . import beacon406
        g = pick(gain, "beacon406_gain", 40.0)
        f = pick(freq, "beacon406_freq_mhz", beacon406.CENTER_MHZ)
        err = await beacon406.start(rt, f, g)
        return err, {} if err else {"beacon406_freq_mhz": f, "beacon406_gain": g}
    if mode == "twotone":
        from . import two_tone
        g = pick(gain, "two_tone_gain", 40.0)
        f = pick(freq, "two_tone_freq_mhz", two_tone.DEFAULT_FREQ_MHZ)
        err = await two_tone.start(rt, f, g)
        return err, {} if err else {"two_tone_freq_mhz": f, "two_tone_gain": g}
    if mode == "dapnet":
        from . import dapnet
        g = pick(gain, "dapnet_gain", 40.0)
        f = pick(freq, "dapnet_freq_mhz", dapnet.DEFAULT_FREQ_MHZ)
        err = await dapnet.start(rt, f, g)
        return err, {} if err else {"dapnet_freq_mhz": f, "dapnet_gain": g}
    if mode == "uat":
        return await sdr.start_uat(None if gain is None else float(gain), rt), {}
    if mode == "sat":
        from . import sats  # import tardio: sats importa modes
        return await sats.start_capture((extra or {}).get("sat") or "", (extra or {}).get("duration"), gain), {}
    if mode == "sstv":
        from . import sstv
        return await sstv.start_capture(freq, gain, extra), {}
    return f"modo inválido: {mode}", {}


async def apply(mode: str, freq: float | None = None, gain: float | None = None,
                freqs: list[float] | None = None, extra: dict[str, Any] | None = None,
                origin: str = "") -> tuple[bool, str]:
    """Troca o modo do receptor principal (Meteor e SSTV vão para o receptor de satélites, se houver um)."""
    cfg = store.load_config()
    mode = mode.lower().strip()
    if mode not in sdr.MODES:
        return False, f"modo inválido: {mode}"
    rt = sdr.capture_rt() if mode in ("sat", "sstv") else sdr.state
    if rt is sdr.state and not sdr.has_main() and mode != "idle" and not (mode == "adsb" and sdr.dual()):
        return False, sdr.NO_MAIN
    err = ""
    if mode == "idle":
        await sdr.start_idle()
    elif mode == "adsb":
        await sdr.start_adsb()
    elif mode == "spectrum":
        # scan é endpoint separado; aqui só libera o dongle
        await sdr.start_idle()
        sdr.state.mode = "spectrum"
    else:
        err, defaults = await launch(rt, mode, freq, gain, freqs, cfg, extra)
        if defaults:
            store.save_config(defaults)
    if err:
        return False, err
    if mode in ("ais", "ism", "aprs", "sonde"):
        obs.start_session(mode)
    if mode in _PERSIST and (not origin.startswith("agenda") or origin == "agenda: fim"):
        _remember(mode, freq, gain, freqs)
    flightlog.log_event("mode", mode + _detail(mode, rt.params) + (f" ({origin})" if origin else ""))
    return True, ""
