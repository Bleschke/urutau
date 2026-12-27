# Autor: Brian Leschke — https://github.com/bleschke
"""Satcom: filtro das mensagens, efemérides do Orbcomm, estado do Iridium, comandos, limpeza do GOES e papéis."""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import numpy as np
import pytest

from app import carrier, datalink, obs, receivers, satcom, sdr, store


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for mod, name in ((store, "CONFIG_PATH"), (store, "MARKERS_PATH")):
        monkeypatch.setattr(mod, name, tmp_path / name)
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(datalink, "DB_PATH", tmp_path / "dl.db")
    monkeypatch.setattr(obs, "DB_PATH", tmp_path / "obs.db")
    monkeypatch.setattr(datalink, "_conn", None, raising=False)
    monkeypatch.setattr(obs, "_conn", None, raising=False)
    monkeypatch.setattr(satcom, "GOES_DIR", tmp_path / "goes")
    datalink.init()
    obs.init()
    satcom._iri_seen.clear()
    satcom._orb_last.clear()
    satcom.live.clear()
    satcom._aero_last.clear()
    yield


def _egc(service: str, text: str = "NAVAREA IV 1/26", **kw) -> bytes:
    return json.dumps({"pkt_name": "EGC Message", "service_code_and_address_name": service, "priority": "Safety",
                       "message": text, "message_sequence_number": 7} | kw).encode()


def test_stdc_so_guarda_aviso_publico():
    satcom.live["stdc"] = {"frames": 0, "kept": 0, "dropped": 0, "last_frame": 0.0, "snr": None}
    assert satcom.ingest("stdc", _egc("SafetyNET, NAVAREA/METAREA warning"))
    assert satcom.ingest("stdc", _egc("System, All ships (general call)", "AVISO DO SISTEMA"))
    assert not satcom.ingest("stdc", _egc("FleetNET, group call", "SEGREDO DE EMPRESA"))
    assert not satcom.ingest("stdc", json.dumps({"pkt_name": "Full Message", "message": "CARTA PESSOAL"}).encode())
    assert not satcom.ingest("stdc", b"nao e json") and not satcom.ingest("stdc", b"[1]")
    saved = json.dumps(obs.messages("stdc", 0, None, None, 50))
    assert "NAVAREA IV" in saved and "SISTEMA" in saved
    assert "SEGREDO" not in saved and "PESSOAL" not in saved
    st = satcom.live["stdc"]
    assert (st["frames"], st["kept"], st["dropped"]) == (4, 2, 2)
    satcom.ingest("stdc", b'{"descriptor": {"type": 7}}')  # quadro da rede: é sinal, não descarte
    assert (st["frames"], st["dropped"]) == (5, 2)


def test_stdc_repetido_nao_vira_outra_mensagem():
    for text in ("AVISO  1", "AVISO 1\r\n", "AVISO 2"):
        satcom.ingest("stdc", _egc("SafetyNET, coastal warning", text))
    assert len(obs.messages("stdc", 0, None, None, 50)) == 2


def test_log_nao_mostra_texto_de_mensagem():
    assert satcom.log_line("[12:00:01 - 01/01/2026] (I) Progress inf%%, SNR : 7.2dB, Peak SNR: 8dB") \
        == "[12:00:01 - 01/01/2026] (I) SNR : 7.2dB, Peak SNR: 8dB"
    assert satcom.log_line("[12:00:01 - 01/01/2026] (I) Full Message : CARTA PESSOAL error") is None
    assert satcom.log_line("CARTA PESSOAL (E) linha solta de uma mensagem error") is None


def test_aero_vai_para_o_datalink():
    pkt = {"msg_name": "ACARS", "plane_reg": ".N123AB", "label": "H1", "message": "OI", "timestamp": time.time(),
           "signal_unit": {"aes_id": 0xA1B2C3, "ges_id": 1}}
    assert satcom.ingest("aero", json.dumps(pkt).encode())
    assert not satcom.ingest("aero", json.dumps({"msg_name": "Call Progress"}).encode())
    m = datalink.query(source="aero")[0]
    assert (m["reg"], m["hex"], m["uplink"], m["text"]) == ("N123AB", "a1b2c3", 1, "OI")
    assert datalink.stats()["aero"] == 1


def _ephemeris(sat: int, lat: float, lon: float, alt_km: float = 720) -> bytes:
    r, full = 6371.0 + alt_km, 8378155.0
    la, lo = math.radians(lat), math.radians(lon)
    xyz = [r * math.cos(la) * math.cos(lo), r * math.cos(la) * math.sin(lo), r * math.sin(la)]
    x, y, z = (round((c * 1000 + full) * 1048576 / (2 * full)) for c in xyz)
    bits = 0
    for v in (0, 0, 0, z, y, x):
        bits = bits << 20 | v
    body = (b"\0" * 5 + bits.to_bytes(15, "big"))[::-1]
    head = bytes([0x1F, sat - 70]) + body
    for a in range(256):  # Fletcher: os dois últimos bytes zeram as somas
        for b in range(256):
            if satcom.fletcher_ok(head + bytes([a, b])):
                return head + bytes([a, b])
    raise AssertionError


def test_orbcomm_le_a_posicao(tmp_path: Path):
    pkt = _ephemeris(110, 39.0, -76.5)
    sat, lat, lon, alt = satcom.ephemeris(pkt)
    assert sat == 110 and abs(lat - 39.0) < 0.25 and abs(lon + 76.5) < 0.01 and abs(alt - 720) < 1
    assert satcom.ephemeris(pkt[:-1] + bytes([pkt[-1] ^ 1])) is None
    f = tmp_path / "x.frm"
    f.write_bytes(b"\x65" * 60 + pkt + b"\0" * (600 - 84) + b"\x1f" * 100)  # um quadro e um pedaço
    assert satcom.read_frames(f, 0) == 600
    assert satcom.read_frames(f, 600) == 600
    assert obs.objects("orbcomm")[0]["key"] == "ORBCOMM 110"


def test_iridium_ignora_telefones_e_pager():
    p = {"sat": 42, "lat": 39.1, "lon": -76.2, "alt": 780, "beam": 3, "pages": 1, "tmsi": 12345, "t": 100}
    state = {"ra": [p, p | {"lat": 10.0, "t": 90}, {"sat": 5, "lat": 0, "lon": 0, "alt": 0, "t": 1}],
             "mt": [{"lat": 1, "lon": 2, "alt": 0}]}
    assert satcom.iridium_state(state) == 1
    assert satcom.iridium_state(state) == 0  # a mesma posição não conta de novo
    rows = obs.objects("iridium")
    assert [r["key"] for r in rows] == ["IRIDIUM 42"] and rows[0]["lat"] == 39.1
    assert "tmsi" not in json.dumps(rows) and "12345" not in json.dumps(rows)


def test_iridium_acars():
    o = {"iridium": {"t": {"sec": int(time.time()), "usec": 0}, "freq": 1622000000, "sig_level": -20.5,
                     "acars": {"reg": ".N9", "mode": "2", "label": "H1", "blk_id": "5", "flight": "AA1",
                               "msg_num": "M1", "msg_text": "POS"}}}
    satcom.iridium_line(json.dumps(o))
    satcom.iridium_line("RAW: lixo")
    satcom.iridium_line('{"iridium": {}}')
    m = datalink.query(source="iridium")
    assert len(m) == 1 and m[0]["reg"] == "N9" and m[0]["uplink"] == 0 and m[0]["freq_mhz"] == 1622.0


def test_comandos():
    rt = sdr.Runtime(serial="SDR-7")
    c = satcom.command("stdc", 1537.7, 40, 0, True, 600, Path("/x"), rt)
    assert c[:4] == ["satdump", "live", "urutau_std_c", "/x"] and "--bias" in c
    hz, shift = int(c[c.index("--frequency") + 1]), int(c[c.index("--freq_shift") + 1])
    assert hz - shift == 1_537_700_600 and c[c.index("--source_id") + 1] == "SDR-7"
    g = satcom.command("goes", 1694.1, 40, 0, False, 0, Path("/x"), rt)
    assert "--bias" not in g and "--freq_shift" not in g and g[2] == "goes_hrit"
    i = satcom.iridium_command(1625.4, 40, False, rt)
    assert "-b 0" in i and "--acars-json" in i and "voice" not in i and "feed" not in i
    assert set(satcom.pipelines()) == {"urutau_std_c", "urutau_aero_6", "urutau_aero_12", "urutau_aero_105"}
    assert len({*satcom.OFFSETS_HZ}) == 17 and max(satcom.OFFSETS_HZ) == 4000


def test_papeis_satcom():
    ok, err = receivers.validate([{"serial": "A", "mode": "aero", "freq": 1545.125, "rate": 600, "bias": True},
                                  {"serial": "B", "mode": "orbcomm"}])
    assert not err and ok[0]["rate"] == 600 and ok[0]["bias"] is True and ok[1]["bias"] is False
    assert receivers.validate([{"serial": "A", "mode": "aero", "rate": 8400}])[1].startswith("taxa do Aero")
    assert receivers.validate([{"serial": "A", "mode": "goes", "freq": 137.5}])[1].startswith("frequência fora")
    assert receivers.validate([{"serial": "A", "mode": "stdc"}, {"serial": "B", "mode": "stdc"}])[1]
    a = receivers._spec(ok[0])
    assert a != receivers._spec(ok[0] | {"bias": False}) and a != receivers._spec(ok[0] | {"rate": 1200})


def test_goes_limpa_por_idade_e_tamanho(tmp_path: Path):
    d = tmp_path / "goes" / "IMAGES" / "GOES-19" / "Full Disk"
    d.mkdir(parents=True)
    now = time.time()
    for i, age_h in enumerate((100, 3, 2, 1)):
        f = d / f"{i}.png"
        f.write_bytes(b"x" * 1000)
        os.utime(f, (now - age_h * 3600,) * 2)
    store.save_config({"goes_keep_h": 48, "goes_max_gb": 2.5e-6})
    assert satcom.prune_goes(now) == 2
    assert sorted(p.name for p in d.iterdir()) == ["2.png", "3.png"]
    v = satcom.goes_images()
    assert v["total"] == 2 and v["images"][0]["name"] == "3" and v["images"][0]["group"] == "GOES-19/Full Disk"


def test_desvio_escolhido():
    assert satcom.pick_offset("stdc", [100, -2000, 3000], {}) == 100
    assert satcom.pick_offset("stdc", [100, -2000, 3000], {"satcom_offsets": {"stdc": -1900}}) == -2000
    satcom.tries["stdc"] = 1
    try:
        assert satcom.pick_offset("stdc", [100, -2000, 3000], {}) == -2000
        assert satcom.pick_offset("stdc", [], {"satcom_offsets": {"stdc": 50}}) == 550
    finally:
        satcom.tries.clear()


def test_mede_o_desvio_de_um_bpsk():
    rng = np.random.default_rng(1)
    n, sps = 5 * carrier.RATE, carrier.RATE // 1200
    pulse = np.hanning(2 * sps)
    syms = np.zeros(n)
    syms[::sps] = rng.integers(0, 2, n // sps) * 2 - 1
    x = np.convolve(syms, pulse, "same") * np.exp(2j * np.pi * (30_000 - 7_130) / carrier.RATE * np.arange(n))

    def iq(z: np.ndarray) -> bytes:
        out = np.empty(2 * n, np.uint8)
        out[0::2], out[1::2] = np.clip(z.real + 127.5, 0, 255), np.clip(z.imag + 127.5, 0, 255)
        return out.tobytes()

    noise = 25 * (rng.normal(size=n) + 1j * rng.normal(size=n))
    found = carrier.find(iq(6 * x + noise), 30_000, "stdc")
    assert found and abs(found[0] + 7130) <= 2
    assert carrier.find(iq(noise), 30_000, "stdc") == []
    assert carrier.find(b"", 30_000, "stdc") == []


def test_aero_nao_repete_a_mesma_mensagem():
    pkt = {"msg_name": "ACARS", "plane_reg": ".N1", "label": "H1", "message": "A", "timestamp": time.time(),
           "signal_unit": {"aes_id": 1}}
    assert satcom.ingest("aero", json.dumps(pkt).encode())
    assert not satcom.ingest("aero", json.dumps(pkt).encode())
    assert satcom.ingest("aero", json.dumps(pkt | {"message": "B"}).encode())


def test_stdc_aviso_curto_de_um_pacote():
    o = json.loads(_egc("SafetyNET, coastal warning", "CURTO"))
    del o["pkt_name"]
    assert satcom.egc(o | {"descriptor": {"type": 0x30}})["text"] == "CURTO"
    assert satcom.egc(o | {"descriptor": {"type": 0x31}}) is None


def test_image_services_command_and_dirs(tmp_path: Path, monkeypatch):
    for svc, (pipe, samp, freq) in {"gk2a": ("gk2a_lrit", 1_000_000, 1692.14),
                                    "elektro": ("elektro_lrit", 1_000_000, 1691.0),
                                    "goes": ("goes_hrit", 2_400_000, 1694.1)}.items():
        c = satcom.command(svc, freq, 40, 0, False, 0, Path("/x"))
        assert c[2] == pipe and c[c.index("--samplerate") + 1] == str(samp)
        assert "--freq_shift" not in c  # serviços de imagem não deslocam a portadora
    assert satcom.check("gk2a", 137.0)  # fora da banda L
    assert not satcom.check("gk2a", 1692.14)


def test_image_prune_and_listing_per_service(tmp_path: Path):
    for svc, age in (("gk2a", 1), ("elektro", 100)):
        d = satcom.img_dir(svc) / "IMAGES" / "FD"
        d.mkdir(parents=True)
        f = d / "x.png"
        f.write_bytes(b"y" * 1000)
        import os
        os.utime(f, (time.time() - age * 3600,) * 2)
    store.save_config({"goes_keep_h": 48, "goes_max_gb": 5})
    assert satcom.goes_images(service="gk2a")["total"] == 1
    assert satcom.goes_images(service="elektro")["total"] == 1
    assert satcom.prune_goes(service="elektro") == 1  # velho demais
    assert satcom.prune_goes(service="gk2a") == 0
    assert satcom.goes_images(service="elektro")["total"] == 0
