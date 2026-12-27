# Autor: Brian Leschke — https://github.com/bleschke
"""WEFAX / radiofax em HF: as cartas meteorológicas que os serviços marítimos transmitem em ondas curtas.

É sinal aberto de órgão de governo, mas é HF (3–30 MHz), fora do alcance de um RTL-SDR comum. Há três caminhos,
escolhidos na configuração: um RTL-SDR com amostragem direta (modo HF do Blog V3/V4), um upconverter, ou o
áudio de um receptor SSB (ex.: o Xiegu X6100). O decodificador trabalha sobre o áudio; para a amostragem direta
ele mesmo faz a demodulação SSB.

O fax é F3C: a frequência do áudio vira tom de cinza (1500 Hz = preto, 2300 Hz = branco). IOC 576, 120 lpm.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from . import store

WEFAX_DIR = store.DATA / "wefax"
BLACK_HZ = 1500.0
WHITE_HZ = 2300.0
DEFAULT_LPM = 120
DEFAULT_IOC = 576
START_HZ = 300.0   # tom de partida (apito) que antecede a imagem
STOP_HZ = 450.0


def px_per_line(ioc: int = DEFAULT_IOC) -> int:
    return int(round(ioc * np.pi))


def instfreq(audio: np.ndarray, sr: int) -> np.ndarray:
    """Frequência instantânea do áudio (Hz), por diferença de fase do sinal analítico."""
    from numpy.fft import fft, ifft
    n = len(audio)
    f = fft(audio)
    h = np.zeros(n)
    h[0] = 1
    if n % 2 == 0:
        h[n // 2] = 1
        h[1:n // 2] = 2
    else:
        h[1:(n + 1) // 2] = 2
    analytic = ifft(f * h)
    phase = np.unwrap(np.angle(analytic))
    return np.concatenate([[0.0], np.diff(phase)]) * sr / (2 * np.pi)


def freq_to_gray(f: np.ndarray) -> np.ndarray:
    """1500 Hz → preto (0), 2300 Hz → branco (255)."""
    g = (f - BLACK_HZ) / (WHITE_HZ - BLACK_HZ)
    return np.clip(g * 255.0, 0, 255).astype(np.uint8)


def decode(audio: np.ndarray, sr: int, lpm: int = DEFAULT_LPM, ioc: int = DEFAULT_IOC,
           offset: int = 0) -> np.ndarray:
    """Áudio → imagem (2D uint8). `offset`: amostra onde a primeira linha começa (fase)."""
    px = px_per_line(ioc)
    per_line = sr * 60.0 / lpm
    freq = instfreq(audio[offset:], sr)
    gray = freq_to_gray(freq)
    nlines = int(len(gray) / per_line)
    if nlines < 1:
        return np.zeros((0, px), np.uint8)
    img = np.zeros((nlines, px), np.uint8)
    xp = np.linspace(0, per_line, px, endpoint=False)
    for i in range(nlines):
        a = int(i * per_line)
        seg = gray[a:a + int(per_line) + 1]
        img[i] = np.interp(xp, np.arange(len(seg)), seg).astype(np.uint8)
    return img


def find_phasing(audio: np.ndarray, sr: int, lpm: int = DEFAULT_LPM) -> int:
    """Acha o começo de uma linha pelo sinal de fase (pulso branco curto por linha). Devolve a amostra."""
    per_line = int(sr * 60.0 / lpm)
    freq = instfreq(audio, sr)
    white = freq > (BLACK_HZ + WHITE_HZ) / 2
    # correlaciona um período com o padrão esperado da fase (um pulso branco de ~5% no fim/começo da linha)
    if len(white) < 2 * per_line:
        return 0
    window = white[:per_line].astype(float)
    best, score = 0, -1.0
    for shift in range(0, per_line, max(1, per_line // 200)):
        rolled = np.roll(window, shift)
        s = float(rolled[: int(per_line * 0.06)].sum() - rolled[int(per_line * 0.06):].sum())
        if s > score:
            best, score = shift, s
    return best


def save_image(img: np.ndarray) -> str | None:
    """Grava a imagem como PNG em /data/wefax/. Devolve o nome do arquivo."""
    if img.shape[0] < 16:
        return None
    try:
        from PIL import Image
        WEFAX_DIR.mkdir(parents=True, exist_ok=True)
        name = f"{time.strftime('%Y%m%d_%H%M%S')}.png"
        Image.fromarray(img, "L").save(WEFAX_DIR / name)
        return name
    except Exception:
        return None


def images(limit: int = 60) -> dict[str, Any]:
    files = sorted(WEFAX_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True) \
        if WEFAX_DIR.is_dir() else []
    return {"images": [{"path": p.name, "name": p.stem, "ts": p.stat().st_mtime} for p in files[:limit]],
            "total": len(files)}


async def start(rt, freq: float, gain: float) -> str:  # noqa: ANN001 (sdr.Runtime; import tardio evita ciclo)
    from . import decoders, sdr
    cfg = store.load_config()
    source = str(cfg.get("wefax_source") or "rtlsdr")
    sb = str(cfg.get("wefax_sideband") or "usb")
    lpm = int(cfg.get("wefax_lpm") or DEFAULT_LPM)
    ioc = int(cfg.get("wefax_ioc") or DEFAULT_IOC)
    rx = f"python3 -u -m app.wefax_rx --lpm {lpm} --ioc {ioc} --sideband {sb}"
    if source == "audio":
        # receptor SSB externo (ex.: X6100) por uma placa de som; o dispositivo é do sistema
        cmd = f"arecord -q -f S16_LE -r 12000 -c 1 -t raw | {rx} --audio --rate 12000"
    else:
        # RTL-SDR em amostragem direta (modo HF do Blog V3/V4): decodifica SSB no wefax_rx (experimental)
        sr = 250000
        cmd = (f"rtl_sdr -D 2 {' '.join(sdr.device_args('rtl_fm', rt))} -f {round(freq * 1e6)} "
               f"-s {sr} -g {gain:g} - | {rx} --iq --rate {sr}")
    sink = decoders.log["wefax"]

    def on_line(line: str) -> None:
        line = line.strip()
        if line and not line.startswith("{"):
            sink.append(line[:200])

    await sdr.start_lines("wefax", cmd, on_line, {"freq_mhz": freq, "gain": gain, "source": source},
                          sink, "wefax", rt=rt)
    return ""
