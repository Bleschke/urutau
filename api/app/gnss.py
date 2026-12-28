# Autor: Brian Leschke — https://github.com/bleschke
"""Zonas de interferência de GNSS derivadas da qualidade de posição do ADS-B.

Aeronaves transmitem, via ADS-B, campos de integridade/precisão de navegação
(NIC e NACp). Quando o GPS está sendo interferido (jamming) ou falsificado
(spoofing), esses valores despencam. Agregando, por célula de grade, a fração
de aeronaves com navegação degradada obtém-se um mapa de prováveis zonas de
interferência — a mesma técnica usada pelo gpsjam.org.

Isto é um indicador estatístico, não uma prova de jamming: uma única célula
com poucas aeronaves é ruído. Conta-se cada aeronave uma única vez por célula
por dia (uma aeronave parada não infla a contagem).
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any

from . import store
from .traffic import traffic

DB_PATH = store.DATA / "gnss.db"

# Tamanho da célula em graus (~0,25° ≈ 27 km em latitude).
CELL_DEG = 0.25
# Abaixo deste NIC/NACp a posição é considerada degradada (jamming/spoofing provável).
# NACp/NIC vão de 0 a 11; aeronaves saudáveis em cruzeiro reportam ~8–10.
DEFAULT_THRESH = 7
# Só conta aeronaves em cruzeiro: perto do solo valores baixos são normais.
DEFAULT_MIN_ALT_FT = 10000
# Posição precisa ser recente (segundos desde o último fix recebido).
SEEN_MAX_S = 20.0
# Período do laço de amostragem.
POLL_S = 15.0
# Retém histórico por tantos dias.
KEEP_DAYS = 30

_conn: sqlite3.Connection | None = None


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS gnss("
            " day INTEGER, clat INTEGER, clon INTEGER, hex TEXT,"
            " bad INTEGER, last_ts REAL,"
            " PRIMARY KEY(day, clat, clon, hex))"
        )
        _conn.execute("CREATE INDEX IF NOT EXISTS gnss_day ON gnss(day)")
        _conn.commit()
    return _conn


def _cfg_int(key: str, default: int) -> int:
    try:
        return int(store.load_config().get(key) or default)
    except (TypeError, ValueError):
        return default


def _nav_value(a: dict[str, Any]) -> int | None:
    """Pior entre NACp e NIC, se algum presente (readsb usa nac_p / nic)."""
    vals = []
    for k in ("nac_p", "nacp", "nic"):
        v = a.get(k)
        if isinstance(v, (int, float)):
            vals.append(int(v))
    return min(vals) if vals else None


def _airborne_ft(a: dict[str, Any]) -> float | None:
    alt = a.get("alt_baro")
    if alt is None:
        alt = a.get("alt_geom")
    if isinstance(alt, (int, float)):
        return float(alt)
    return None  # "ground" ou ausente


def classify(a: dict[str, Any], min_alt_ft: int, thresh: int) -> tuple[int, int, int, bool] | None:
    """Devolve (clat, clon, bad, ok) ou None se a aeronave não qualifica.

    bad=1 se a navegação está degradada; ok indica que a aeronave foi contada.
    """
    lat, lon = a.get("lat"), a.get("lon")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    seen = a.get("seen_pos")
    if isinstance(seen, (int, float)) and seen > SEEN_MAX_S:
        return None
    alt = _airborne_ft(a)
    if alt is None or alt < min_alt_ft:
        return None
    val = _nav_value(a)
    if val is None:
        return None
    clat = round(lat / CELL_DEG)
    clon = round(lon / CELL_DEG)
    bad = 1 if val < thresh else 0
    return clat, clon, bad, True


def ingest(snapshot: dict[str, Any], now: float | None = None) -> int:
    """Processa um snapshot do tráfego; devolve nº de aeronaves contadas."""
    t = now if now is not None else time.time()
    day = int(t // 86400)
    min_alt = _cfg_int("gnss_min_alt_ft", DEFAULT_MIN_ALT_FT)
    thresh = _cfg_int("gnss_thresh", DEFAULT_THRESH)
    rows = []
    for a in snapshot.get("aircraft") or []:
        hx = a.get("hex")
        if not hx:
            continue
        r = classify(a, min_alt, thresh)
        if r is None:
            continue
        clat, clon, bad, _ = r
        rows.append((day, clat, clon, str(hx), bad, t))
    if not rows:
        return 0
    db = _db()
    # Uma aeronave por célula por dia; se em algum momento esteve degradada, fica bad.
    db.executemany(
        "INSERT INTO gnss(day, clat, clon, hex, bad, last_ts) VALUES(?,?,?,?,?,?)"
        " ON CONFLICT(day, clat, clon, hex) DO UPDATE SET"
        "  bad=MAX(bad, excluded.bad), last_ts=excluded.last_ts",
        rows,
    )
    db.commit()
    return len(rows)


def prune(now: float | None = None) -> int:
    t = now if now is not None else time.time()
    cutoff = int(t // 86400) - KEEP_DAYS
    db = _db()
    cur = db.execute("DELETE FROM gnss WHERE day < ?", (cutoff,))
    db.commit()
    return cur.rowcount or 0


def cells(hours: float = 24.0, min_aircraft: int = 3, now: float | None = None) -> dict[str, Any]:
    """Células agregadas na janela: cada aeronave conta uma vez por célula/dia.

    frac = aeronaves degradadas / total. Só devolve células com >= min_aircraft.
    """
    t = now if now is not None else time.time()
    day_min = int((t - hours * 3600) // 86400)
    db = _db()
    rows = db.execute(
        "SELECT clat, clon, COUNT(*) total, SUM(bad) bad, MAX(last_ts) last"
        " FROM gnss WHERE day >= ? GROUP BY clat, clon"
        " HAVING total >= ? ORDER BY (CAST(SUM(bad) AS REAL)/COUNT(*)) DESC, total DESC",
        (day_min, int(min_aircraft)),
    ).fetchall()
    out = []
    worst = 0.0
    bad_cells = 0
    total_ac = 0
    for clat, clon, total, bad, last in rows:
        bad = int(bad or 0)
        frac = (bad / total) if total else 0.0
        worst = max(worst, frac)
        total_ac += total
        if frac >= 0.3:
            bad_cells += 1
        out.append(
            {
                "lat": round(clat * CELL_DEG, 4),
                "lon": round(clon * CELL_DEG, 4),
                "total": total,
                "bad": bad,
                "frac": round(frac, 3),
                "last_ts": round(float(last or 0), 1),
            }
        )
    return {
        "cell_deg": CELL_DEG,
        "hours": hours,
        "min_aircraft": int(min_aircraft),
        "thresh": _cfg_int("gnss_thresh", DEFAULT_THRESH),
        "min_alt_ft": _cfg_int("gnss_min_alt_ft", DEFAULT_MIN_ALT_FT),
        "cells": out,
        "summary": {
            "cells": len(out),
            "degraded_cells": bad_cells,
            "worst_frac": round(worst, 3),
            "aircraft_samples": total_ac,
        },
    }


async def loop() -> None:
    """Laço de fundo: amostra o tráfego, agrega e poda periodicamente."""
    last_prune = 0.0
    while True:
        try:
            snap = await traffic.snapshot()
            ingest(snap)
            now = time.time()
            if now - last_prune > 3600:
                prune(now)
                last_prune = now
        except Exception:
            pass
        await asyncio.sleep(POLL_S)
