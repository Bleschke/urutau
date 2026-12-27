# Autor: Brian Leschke — https://github.com/bleschke
"""Balizas de emergência COSPAS-SARSAT em 406 MHz (EPIRB marítima, ELT de aeronave, PLB pessoal).

É um sinal de socorro, feito para ser recebido (pelos satélites e pelo serviço de busca e salvamento). Isto
decodifica a transmissão: tipo da baliza, país, o "15 Hex ID", teste ou ativação real e, nos protocolos de
localização, uma posição aproximada. NÃO resolve o ID para o dono/embarcação — esse cadastro é restrito às
autoridades de SAR, de propósito, para proteger quem está em perigo. E NÃO é um sistema de busca e salvamento:
se você decodificar uma ativação real (não um teste), ligue para a Guarda Costeira ou o AFRCC.

O quadro longo tem 144 bits a 400 bps, codificados em biphase-L e modulados em fase (±1,1 rad) na portadora.
A decodificação de posição é do protocolo de localização padrão (resolução grosseira de 15') e vem marcada como
aproximada; valide com uma baliza de teste de posição conhecida.
"""
from __future__ import annotations

import json
from typing import Any

import numpy as np

CENTER_MHZ = 406.0625       # cobre 406,025–406,100 numa amostragem só
RATE = 240_000
BIT_RATE = 400
PREAMBLE = [1] * 15         # sincronismo de bit: quinze "1"
FRAME_SYNC_NORMAL = [0, 0, 0, 1, 0, 1, 1, 1, 1]
FRAME_SYNC_TEST = [0, 1, 1, 0, 1, 0, 0, 0, 0]
MSG_BITS = 144
# geradores BCH do C/S T.001: BCH-1 protege os bits 25–85 (21 de paridade), BCH-2 os bits 107–132 (12)
BCH1_GEN = [1, 0, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 1, 1]
BCH2_GEN = [1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 1, 0, 1]

# alguns códigos de país (MID). Fora da lista, mostra o número.
COUNTRIES = {201: "Albânia", 224: "Espanha", 227: "França", 232: "Reino Unido", 244: "Países Baixos",
             247: "Itália", 255: "Portugal", 257: "Noruega", 266: "Suécia", 303: "Alasca (EUA)",
             316: "Canadá", 338: "EUA", 366: "EUA", 368: "EUA", 710: "Brasil", 725: "Chile",
             0: ""}
PROTOCOLS = {0b0010: "EPIRB (marítima)", 0b0100: "ELT (aeronave)", 0b0110: "PLB (pessoal)"}


def bch_parity(bits: list[int], gen: list[int]) -> list[int]:
    """Resto da divisão polinomial (LFSR): a paridade BCH de `bits` com o gerador `gen`."""
    reg = bits + [0] * (len(gen) - 1)
    for i in range(len(bits)):
        if reg[i]:
            for j in range(len(gen)):
                reg[i + j] ^= gen[j]
    return reg[len(bits):]


def _bits_to_int(bits: list[int]) -> int:
    n = 0
    for b in bits:
        n = n << 1 | (b & 1)
    return n


def _hex(bits: list[int]) -> str:
    return "".join(f"{_bits_to_int(bits[i:i + 4]):X}" for i in range(0, len(bits), 4))


def encode(country: int, protocol: int, ident: list[int], *, long: bool = True, test: bool = False,
           lat: float | None = None, lon: float | None = None) -> list[int]:
    """Monta um quadro de 144 bits (para os testes e para gerar sinais sintéticos)."""
    msg = [1 if long else 0, 0]  # 25 formato, 26 flag de protocolo (0 = localização/padrão)
    msg += [int(x) for x in f"{country:010b}"]          # 27–36 país
    msg += [int(x) for x in f"{protocol:04b}"]          # 37–40 protocolo
    data = list(ident[:24]) + [0] * (24 - len(ident[:24]))  # 41–64 identificação (24)
    pos = [0] * 21
    if lat is not None and lon is not None:              # 65–85 posição grosseira (15')
        la = min(360, round(abs(lat) * 4))
        lo = min(720, round(abs(lon) * 4))
        pos = ([1 if lat < 0 else 0] + [int(x) for x in f"{la:09b}"]
               + [1 if lon < 0 else 0] + [int(x) for x in f"{lo:010b}"])
    pdf1 = data + pos                                    # 41–85 (45 bits)
    body = msg + pdf1                                    # 25–85 (61 bits)
    body += bch_parity(body, BCH1_GEN)                  # 86–106
    pdf2 = [0] * 26                                      # 107–132
    pdf2 += bch_parity(pdf2, BCH2_GEN)                  # 133–144
    sync = PREAMBLE + (FRAME_SYNC_TEST if test else FRAME_SYNC_NORMAL)
    return sync + body + pdf2


def parse(bits: list[int]) -> dict[str, Any] | None:
    """Decodifica um quadro de 144 bits já sincronizado (começa no sincronismo de bit)."""
    if len(bits) < MSG_BITS:
        return None
    fsync = bits[15:24]
    if fsync not in (FRAME_SYNC_NORMAL, FRAME_SYNC_TEST):
        return None
    test = fsync == FRAME_SYNC_TEST
    body = bits[24:85]                                   # 25–85
    bch1_ok = bch_parity(body, BCH1_GEN) == bits[85:106]
    country = _bits_to_int(bits[26:36])
    protocol = _bits_to_int(bits[36:40])
    hex_id = _hex(bits[25:85])                           # "15 Hex ID" = bits 26–85
    out: dict[str, Any] = {
        "test": test, "bch_ok": bch1_ok, "country": country,
        "country_name": COUNTRIES.get(country) or f"país {country}",
        "protocol": PROTOCOLS.get(protocol) or f"protocolo {protocol:04b}",
        "hex_id": hex_id, "long": bits[24] == 1,
    }
    pos = bits[64:85]                                    # 65–85
    if any(pos):
        la = _bits_to_int(pos[1:10]) / 4.0
        lo = _bits_to_int(pos[11:21]) / 4.0
        out["lat"] = round(-la if pos[0] else la, 3)
        out["lon"] = round(-lo if pos[10] else lo, 3)
        out["pos_coarse"] = True                         # ~15' (aprox.); valide com baliza de teste
    return out


# ---------- demodulação ----------

def _find_sync(halfbits: list[int]) -> int:
    """Posição onde começa o quadro (biphase-L: cada bit são dois meios-bits opostos; 1→10, 0→01)."""
    want = []
    for b in PREAMBLE + FRAME_SYNC_NORMAL:
        want += [1, 0] if b else [0, 1]
    for i in range(len(halfbits) - len(want)):
        if halfbits[i:i + len(want)] == want:
            return i
    return -1


def _manchester(halfbits: list[int]) -> list[int]:
    bits = []
    for i in range(0, len(halfbits) - 1, 2):
        bits.append(1 if (halfbits[i], halfbits[i + 1]) == (1, 0) else 0)
    return bits


def demod(iq: bytes, rate: int = RATE) -> list[dict[str, Any]]:
    """Acha a rajada, tira a portadora pela parte não modulada, lê a fase e devolve as balizas decodificadas."""
    raw = np.frombuffer(iq, np.uint8).astype(np.float32) - 127.4
    if raw.size < 4:
        return []
    z = raw[0::2] + 1j * raw[1::2]
    mag = np.abs(z)
    thr = mag.max() * 0.4
    on = mag > thr
    if on.sum() < rate * 0.3:            # sem rajada longa o bastante
        return []
    start = int(np.argmax(on))
    z = z[start:start + int(rate * 0.6)]
    # portadora: pico do espectro (o preâmbulo de 160 ms é portadora pura)
    sp = np.fft.fftshift(np.fft.fft(z[: 1 << 14] if z.size >= 1 << 14 else z))
    freqs = np.fft.fftshift(np.fft.fftfreq(sp.size, 1 / rate))
    f0 = freqs[int(np.argmax(np.abs(sp)))]
    z = z * np.exp(-2j * np.pi * f0 / rate * np.arange(z.size))
    # a resolução da FFT deixa alguns Hz de resto, que giram a fase ao longo da rajada: mede o resto pela
    # inclinação da fase no preâmbulo (portadora pura, ~160 ms) e corrige
    pre = np.unwrap(np.angle(z[: int(rate * 0.15)]))
    tpre = np.arange(pre.size)
    slope = np.polyfit(tpre, pre, 1)[0]
    z = z * np.exp(-1j * slope * np.arange(z.size))
    phase = np.unwrap(np.angle(z))
    phase = phase - np.median(phase[: int(rate * 0.12)])  # referência: preâmbulo
    sps = rate / (BIT_RATE * 2)          # amostras por meio-bit
    n = int(z.size / sps)
    halfbits = [1 if phase[min(int((i + 0.5) * sps), phase.size - 1)] > 0 else 0 for i in range(n)]
    pos = _find_sync(halfbits)
    if pos < 0:
        return []
    bits = _manchester(halfbits[pos:pos + MSG_BITS * 2])
    p = parse(bits)
    return [p] if p else []


# ---------- integração ----------

def ingest(line: str) -> bool:
    """Linha JSON de uma baliza decodificada → banco de observações (fonte beacon406)."""
    from . import obs
    try:
        o = json.loads(line)
        hex_id = str(o["hex_id"])
    except (ValueError, KeyError, TypeError):
        return False
    kind = "TESTE" if o.get("test") else "ATIVA"
    txt = f"{kind} · {o.get('protocol', '')} · {o.get('country_name', '')}"
    obs.record("beacon406", hex_id, {k: o.get(k) for k in ("test", "protocol", "country_name", "bch_ok",
               "pos_coarse")}, lat=o.get("lat"), lon=o.get("lon"), text=txt, keep_message=True)
    return True


async def start(rt, freq: float, gain: float) -> str:  # noqa: ANN001 (sdr.Runtime; import tardio evita ciclo)
    from . import decoders, obs, sdr
    obs.start_session("beacon406")
    cmd = (f"rtl_sdr {' '.join(sdr.device_args('rtl_fm', rt))} -f {round(freq * 1e6)} "
           f"-s {RATE} -g {gain:g} - | python3 -u -m app.beacon406_rx")
    sink = decoders.log["beacon406"]

    def on_line(line: str) -> None:
        line = line.strip()
        if not ingest(line) and line and not line.startswith("{"):
            sink.append(line[:200])

    await sdr.start_lines("beacon406", cmd, on_line, {"freq_mhz": freq, "gain": gain}, sink, "beacon406", rt=rt)
    return ""
