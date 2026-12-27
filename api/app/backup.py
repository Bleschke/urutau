# Autor: Brian Leschke — https://github.com/bleschke
"""Backup e restauração: junta num .zip a configuração e os bancos dos decodificadores, para refazer a
estação depois de um reflash ou de um cartão SD morto. As imagens (satélites, GOES), as gravações e o cache
de mapa ficam de fora: são grandes e se refazem sozinhos.

Restaurar é destrutivo (sobrescreve config e bancos), então pede uma palavra de confirmação, como a retenção.
"""
from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any

from . import store

# arquivos no topo de /data que entram (os que existirem); tudo o mais é derivado ou grande demais
FILES = ("config.json", "markers.json", "state.json", "feeders.json", "tle.json", "health.json",
         "decoders.db", "datalink.db", "flights.db", "alerts.db", "experiments.db", "range.json",
         "dapnet_calls.json")
MANIFEST = "urutau-backup.json"
CONFIRM = "RESTAURAR"
MAX_BYTES = 200 * 1024 * 1024


def _safe(name: str) -> bool:
    return name in FILES


def make() -> bytes:
    """Monta o .zip em memória: só os arquivos conhecidos que existem, mais um manifesto."""
    buf = io.BytesIO()
    present: list[str] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            p = store.DATA / name
            if p.is_file():
                z.write(p, name)
                present.append(name)
        z.writestr(MANIFEST, json.dumps({"made": time.time(), "files": present, "app": "urutau"}, indent=1))
    return buf.getvalue()


def inspect(data: bytes) -> dict[str, Any]:
    """Lê o manifesto e a lista de arquivos de um .zip sem gravar nada."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n != MANIFEST]
        try:
            man = json.loads(z.read(MANIFEST))
        except (KeyError, ValueError):
            man = {}
    return {"files": [n for n in names if _safe(n)], "unknown": [n for n in names if not _safe(n)],
            "made": man.get("made"), "ok": man.get("app") == "urutau"}


def restore(data: bytes) -> dict[str, Any]:
    """Grava os arquivos conhecidos do .zip em /data, sobrescrevendo. Ignora nomes de fora da lista."""
    if len(data) > MAX_BYTES:
        raise ValueError("arquivo grande demais")
    written: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        bad = next((n for n in z.namelist() if n != MANIFEST and not _safe(n)), None)
        for name in z.namelist():
            if not _safe(name):
                continue
            info = z.getinfo(name)
            if info.file_size > MAX_BYTES:
                raise ValueError(f"{name} grande demais")
            store.DATA.mkdir(parents=True, exist_ok=True)
            (store.DATA / name).write_bytes(z.read(name))  # _safe garante nome simples, sem caminho
            written.append(name)
    return {"restored": sorted(written), "skipped": bad}
