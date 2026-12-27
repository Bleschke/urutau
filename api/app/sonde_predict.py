# Autor: Brian Leschke — https://github.com/bleschke
"""Previsão simples de onde uma radiossonda vai cair, para ir buscá-la.

Não é o preditor da CUSF/Tawhiri (que precisa de vento de modelo e de internet): depois do estouro, com a sonda
descendo, integra a descida com a velocidade de queda atual (ajustada pela densidade do ar, que aumenta a
queda lá em cima) e arrasta pela velocidade horizontal medida. É grosseiro no começo e vai apertando conforme
ela desce — o bastante para chegar perto no mapa e estimar o tempo de carro.
"""
from __future__ import annotations

import math
from typing import Any

EARTH_R = 6371000.0
# densidade do ar relativa ao nível do mar, por altitude (escala de ~7 km): a queda de paraquedas ~ 1/sqrt(rho)
SCALE_H = 7000.0
STEP_S = 5.0
MAX_FALL_S = 3 * 3600


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def predict(data: dict[str, Any]) -> dict[str, Any] | None:
    """Recebe o resumo do auto_rx (latitude, longitude, altitude, vel_v, vel_h, heading). Devolve o ponto
    previsto de pouso, ou None quando ainda sobe ou faltam dados."""
    lat, lon, alt = _num(data.get("latitude")), _num(data.get("longitude")), _num(data.get("altitude"))
    vv, vh = _num(data.get("vel_v")), _num(data.get("vel_h"))
    heading = _num(data.get("heading"))
    if None in (lat, lon, alt) or alt <= 0:
        return None
    if vv is None or vv > -1.0:  # subindo ou parada: ainda não dá para prever o pouso
        return None
    speed = vh if vh is not None and vh >= 0 else 0.0
    brng = math.radians(heading) if heading is not None else 0.0
    # queda terminal "equivalente ao nível do mar": v(h) = v_now * sqrt(rho(now)/rho(h))
    rho_now = math.exp(-alt / SCALE_H)
    v_sl = abs(vv) * math.sqrt(rho_now)
    h, t, dn, de = alt, 0.0, 0.0, 0.0
    while h > 0 and t < MAX_FALL_S:
        rho = math.exp(-h / SCALE_H)
        v = max(2.0, v_sl / math.sqrt(rho))  # nunca abaixo de ~2 m/s, senão a conta não termina
        h -= v * STEP_S
        dn += speed * math.cos(brng) * STEP_S
        de += speed * math.sin(brng) * STEP_S
        t += STEP_S
    dlat = dn / EARTH_R
    dlon = de / (EARTH_R * math.cos(math.radians(lat)))
    return {"lat": round(lat + math.degrees(dlat), 5), "lon": round(lon + math.degrees(dlon), 5),
            "seconds": round(t), "from_alt": round(alt)}
