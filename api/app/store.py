# Autor: Matheus C. Pestana
"""Persistência simples de config e marcadores em JSON."""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("URUTAU_DATA", "/data"))  # volume api_data; os testes apontam para uma pasta temporária
CONFIG_PATH = DATA / "config.json"
MARKERS_PATH = DATA / "markers.json"



def _env_float(name: str) -> float | None:
    try:
        v = float(os.environ.get(name, "").strip())
    except ValueError:
        return None
    return v if v == v else None  # descarta NaN


DEFAULT_CONFIG: dict[str, Any] = {
    # localização do receptor: vem do .env (READSB_LAT/READSB_LON) até ser mudada no painel; sem ela,
    # alcance, distâncias, passagens de satélite e sondas ficam desligados
    "lat": _env_float("READSB_LAT"),
    "lon": _env_float("READSB_LON"),
    "address": "",
    "fm_freq_mhz": 90.3,
    "fm_gain": 40.0,
    "airband_freq_mhz": 119.3,
    "airband_gain": 45.0,
    "spectrum_start_mhz": 88.0,
    "spectrum_end_mhz": 108.0,
    "spectrum_bin_khz": 50.0,
    "spectrum_gain": 40.0,
    "adsb_url": "http://ultrafeeder",
    "tar1090_public": "",  # vazio = mesmo endereço do painel, porta 8089 (funciona pela rede local e Tailscale)
    "acars_freqs": [131.550, 131.725, 131.825, 131.450, 131.125, 130.450, 130.425, 130.025],
    "vdl2_freqs": [136.975, 136.925, 136.875, 136.825, 136.775, 136.725],
    "datalink_gain": 40.0,
    "ais_gain": 40.0,
    "ism_freqs": [433.92],
    "ism_gain": 0.0,  # 0 = AGC no rtl_433
    "ism_hop_s": 60,
    "aprs_freq_mhz": 144.390,  # APRS primário na América do Norte (144,800 Europa, 145,570 Brasil, 145,825 ISS)
    "aprs_gain": 40.0,
    "sonde_gain": 40.0,
    "sonde_min_mhz": 400.05,
    "sonde_max_mhz": 406.0,
    "sonde_auto": False,
    # as estações do INMET/DECEA soltam sondas por volta de 00Z e 12Z → 21h e 9h em Brasília, com ~45 min de antecedência
    "sonde_windows": ["08:00-10:30", "20:00-22:30"],
    # estudo de alcance: suavização do contorno e vista (smooth | raw | both); ver range_study.py
    "range_median_deg": 4,
    "range_sigma_deg": 2.0,
    "range_gap_deg": 45,
    "range_view": "smooth",
    # torre com um dongle: alterna ADS-B e ACARS (ver tower_cycle.py); desligado por padrão
    "tower_cycle": False,
    "tower_adsb_s": 180.0,
    "tower_acars_s": 60.0,
    "tower_min_rssi": -30.0,
    "sat_auto": False,
    "sat_min_el": 20.0,
    # só filtra a lista de passagens na tela (elev. máx); o cálculo de AOS/LOS segue a 5°
    "sat_list_min_el": 5.0,
    "sat_gain": 40.0,
    "sat_pipeline": "auto",  # auto | 72k | 80k
    # máscara de horizonte: [{az_from, az_to, el}], céu tapado até `el` de az_from a az_to (horário);
    # com máscara, a agenda pula passagem com menos de sat_min_clear_s de céu livre (ver sats.py)
    "sat_horizon_mask": [],
    "sat_min_clear_s": 120.0,
    # SatDump: pasta "MSU-MR (Filled)" com linhas perdidas interpoladas; projeção regional (satdump_cfg.py)
    "sat_fill_missing": True,
    "sat_project": True,
    # 3 s de rtl_power em 137,9 MHz antes de cada captura: piso de ruído da passagem (sats._noise_probe)
    "sat_noise_probe": True,
    # SSTV da ISS: eventos da ARISS raspados de ariss.org (sstv_events.py) + eventos manuais
    # [{title, start, end (epoch ou ISO UTC), freq_mhz, mode?, norad?}]; a agenda grava as passagens boas
    "sstv_auto": True,
    "sstv_min_el": 15.0,
    "sstv_list_min_el": 5.0,
    "sstv_gain": 40.0,
    "sstv_min_clear_s": 60.0,
    "sstv_manual_events": [],
    # satélites que ficam no ar (satcom.py). 1537,70 = Inmarsat-C das Américas; bias tee desligado: num SDR com
    # antena passiva ou em curto, os 4,5 V podem fazer estrago
    "stdc_freq_mhz": 1537.7,
    "aero_freq_mhz": 1545.125,
    "aero_rate": 1200,
    "goes_freq_mhz": 1694.1,
    "gk2a_freq_mhz": 1692.14,   # GK-2A LRIT (Coreia, Ásia-Pacífico)
    "elektro_freq_mhz": 1691.0,  # Elektro-L LRIT (Rússia, Europa/Ásia)
    "iridium_freq_mhz": 1625.4,  # 2,4 MHz com o canal de ring alert (1626,27) dentro
    "satcom_gain": 40.0,
    "satcom_bias": False,
    "satcom_offsets": {},  # desvio do cristal achado em cada serviço, em Hz
    # DAPNET: paging de radioamador (dapnet.py). 439,9875 MHz é a frequência mundial da rede
    "dapnet_freq_mhz": 439.9875,
    "dapnet_gain": 40.0,
    # two-tone (Quick Call II): despacho de bombeiros/SAMU. Grava o áudio do despacho só se ligado
    "two_tone_freq_mhz": 154.265,
    "two_tone_gain": 40.0,
    "two_tone_record": False,
    "two_tone_pairs": [],  # [{a, b, label}] para nomear a corporação de cada par de tons
    # balizas de emergência 406 MHz (COSPAS-SARSAT). Não é um sistema de SAR
    "beacon406_freq_mhz": 406.0625,
    "beacon406_gain": 40.0,
    # WEFAX / radiofax HF. source: rtlsdr (amostragem direta) ou audio (receptor SSB externo, ex. X6100)
    "wefax_freq_mhz": 7.880,
    "wefax_gain": 40.0,
    "wefax_source": "rtlsdr",
    "wefax_sideband": "usb",
    "wefax_lpm": 120,
    "wefax_ioc": 576,
    # Drone Remote ID (remoteid.py): não usa dongle. Wi-Fi/BLE, ou um receptor externo mandando por UDP
    "remoteid_enabled": False,
    "remoteid_ble": False,
    "default_lang": "pt",  # idioma que o painel abre para quem ainda não escolheu um no navegador
    "gnss_thresh": 7,       # NIC/NACp abaixo disto = navegação degradada (jamming/spoofing provável)
    "gnss_min_alt_ft": 10000,  # só conta aeronaves em cruzeiro acima desta altitude
    "goes_keep_h": 48,
    "goes_max_gb": 5.0,
    "rec_max_gb": 2.0,  # gravações em /data/rec; apaga as mais antigas ao estourar
    "tiles_max_mb": 512.0,  # cache de blocos de mapa em /data/tiles; descarte do mais antigo
    # dois dongles: vazios = comportamento de um só; o .env (URUTAU_*_SERIAL) é o padrão
    "adsb_serial": "",
    "sdr_serial": "",
    # um papel por receptor: [{serial, name, mode, freq, freqs, gain}] (receivers.py); vazio = regra acima
    "receivers": [],
    # alertas só no navegador (ver api/app/alerts.py); sem Telegram/e-mail
    "alerts": {},
    # retenção: None/0 = nunca; ver api/app/retention.py
    "retention": {
        "sightings": None,
        "positions": None,
        "range": None,
        "events": 365,
        "datalink": 365,
        "ais": 180,
        "aprs": 180,
        "ism": 90,
        "sonde": 365,
        "stdc": 180,
        "orbcomm": 30,
        "iridium": 30,
        "dapnet": 180,
        "twotone": 365,
        "beacon406": 3650,
        "remoteid": 7,
        "alerts": 90,
        "health": 365,
        "sat_empty": 7,
    },
    # se ligado, consulta o GitHub 1×/dia (User-Agent urutau-update-check); nunca atualiza sozinho
    "update_check": False,
}


def _ensure() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, indent=2))
    if not MARKERS_PATH.exists():
        MARKERS_PATH.write_text("[]")


def load_config() -> dict[str, Any]:
    _ensure()
    cfg = DEFAULT_CONFIG | json.loads(CONFIG_PATH.read_text())
    return cfg


def receiver() -> tuple[float, float] | None:
    """(lat, lon) do receptor, ou None se ainda não foi definida."""
    cfg = load_config()
    try:
        lat, lon = float(cfg["lat"]), float(cfg["lon"])
    except (TypeError, ValueError, KeyError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return lat, lon


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    _ensure()
    merged = load_config() | cfg
    CONFIG_PATH.write_text(json.dumps(merged, indent=2))
    return merged


def load_markers() -> list[dict[str, Any]]:
    _ensure()
    return json.loads(MARKERS_PATH.read_text())


def save_markers(markers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    _ensure()
    MARKERS_PATH.write_text(json.dumps(markers, indent=2))
    return markers


def add_marker(payload: dict[str, Any]) -> dict[str, Any]:
    markers = load_markers()
    item = {
        "id": str(uuid.uuid4()),
        "title": payload.get("title") or "Marcador",
        "kind": payload.get("kind") or "note",
        "freq_mhz": payload.get("freq_mhz"),
        "lat": payload.get("lat"),
        "lon": payload.get("lon"),
        "note": payload.get("note") or "",
        "color": payload.get("color") or "#e8a838",
    }
    markers.append(item)
    save_markers(markers)
    return item


def delete_marker(marker_id: str) -> bool:
    markers = load_markers()
    nxt = [m for m in markers if m["id"] != marker_id]
    if len(nxt) == len(markers):
        return False
    save_markers(nxt)
    return True
