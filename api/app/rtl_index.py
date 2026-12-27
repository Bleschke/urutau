# Autor: Brian Leschke — https://github.com/bleschke
"""Serial → índice do librtlsdr.

O `-d` do rtl_fm, do rtl_power e do acarsdec tenta ler o valor como número antes de procurar o serial
(strtol com base 0). Os RTL-SDR Blog saem de fábrica com serial 00000001: com vários dongles numerados
00000001…00000006, `-d 00000002` abre o de índice 2, que pode ser outro. Aqui o serial vira o índice
certo, perguntando à própria biblioteca que esses programas usam.
"""
from __future__ import annotations

import ctypes
import re
from functools import lru_cache
from typing import Any

# o que strtol(s, &fim, 0) consome por inteiro: decimal, octal (0…) ou hexadecimal
_NUMBER = re.compile(r"(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9]\d*)\Z")


@lru_cache(maxsize=1)
def _lib() -> Any:
    for name in ("librtlsdr.so.0", "librtlsdr.so.2", "librtlsdr.so"):
        try:
            return ctypes.CDLL(name)
        except OSError:
            continue
    return None


def as_number(serial: str) -> int | None:
    """O índice que o librtlsdr entenderia ao ler este serial, ou None se não parece um número."""
    if not _NUMBER.match(serial):
        return None
    base = 16 if serial[:2].lower() == "0x" else 8 if serial.startswith("0") else 10
    return int(serial, base)


def count() -> int | None:
    lib = _lib()
    return None if lib is None else int(lib.rtlsdr_get_device_count())


def index_of(serial: str) -> int | None:
    """Índice do dongle com exatamente este serial; None se não achou ou se a biblioteca não existe."""
    lib = _lib()
    if lib is None or not serial:
        return None
    i = int(lib.rtlsdr_get_index_by_serial(serial.encode()))
    return i if i >= 0 else None


def selector(serial: str) -> str:
    """Valor seguro para o `-d`: o próprio serial, ou o índice quando o serial seria lido como índice."""
    n = as_number(serial)
    total = count() if n is not None else None
    if n is None or total is None or n >= total:
        return serial
    i = index_of(serial)
    # dongle ausente: um valor que não casa com nada, para o programa sair com erro em vez de abrir outro
    return str(i) if i is not None else f"ausente-{serial}"
