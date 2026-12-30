"""Vários receptores: papéis, seletor de dongle, supervisor e faixa própria dos satélites. Sem hardware."""
from __future__ import annotations

import asyncio
import time

import pytest

from app import datalink, modes, receivers, rtl_index, schedule, sdr, store, usbrecover


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("URUTAU_ADSB_SERIAL", raising=False)
    monkeypatch.delenv("URUTAU_SDR_SERIAL", raising=False)
    store.save_config({"receivers": [], "adsb_serial": "", "sdr_serial": ""})
    receivers.workers.clear()
    sdr.dedicated.clear()
    schedule.job.clear()
    schedule.sat_job.clear()
    datalink.sessions.clear()
    yield
    store.save_config({"receivers": [], "adsb_serial": "", "sdr_serial": ""})
    receivers.workers.clear()
    sdr.dedicated.clear()
    schedule.sat_job.clear()
    datalink.sessions.clear()
    sdr.state.mode = "idle"


def _bus(monkeypatch, *serials):
    monkeypatch.setattr(usbrecover, "find_dongles",
                        lambda *a: [{"serial": s, "bus": 1, "dev": i + 2, "bus_path": f"1-{i}"} for i, s in enumerate(serials)])


SIX = [{"serial": "S1", "mode": "adsb"}, {"serial": "S2", "mode": "main"}, {"serial": "S3", "mode": "ais"},
       {"serial": "S4", "mode": "ism", "freqs": [915.0]}, {"serial": "S5", "mode": "acars"}, {"serial": "S6", "mode": "sat"}]


def test_seis_papeis():
    clean, err = receivers.validate(SIX)
    assert err == "" and len(clean) == 6
    store.save_config({"receivers": clean})
    assert sdr.dual() and sdr.has_main()
    assert (sdr.adsb_serial(), sdr.sdr_serial()) == ("S1", "S2")


@pytest.mark.parametrize("items,trecho", [
    ([{"serial": "A", "mode": "adsb"}, {"serial": "B", "mode": "adsb"}], "este papel"),
    ([{"serial": "A", "mode": "ais"}, {"serial": "A", "mode": "ism"}], "duas vezes"),
    ([{"serial": "", "mode": "ais"}], "serial vazio"),
    ([{"serial": "x;rm -rf", "mode": "aprs"}], "serial vazio"),
    ([{"serial": "A", "mode": "acars", "freqs": [129.1, 136.9]}], "enxerga"),
    ([{"serial": "A", "mode": "fm", "freq": 5000}], "alcance"),
    ([{"serial": "A", "mode": "fm", "gain": 99}], "ganho"),
    ([{"serial": "A", "mode": "sonde"}], "localização"),
])
def test_validacao(items, trecho):
    assert trecho in receivers.validate(items)[1]


def test_serial_repetido_no_usb():
    assert "mesmo serial" in receivers.validate([{"serial": "00000001", "mode": "ais"}], ["00000001", "00000001"])[1]
    assert receivers.validate([{"serial": "00000001", "mode": "off"}], ["00000001", "00000001"]) == ([], "")


def test_modo_repetivel():
    assert receivers.validate([{"serial": "A", "mode": "ism"}, {"serial": "B", "mode": "ism", "freqs": [915]}])[1] == ""


# ---------- serial lido como índice ----------

@pytest.mark.parametrize("serial,n", [("00000002", 2), ("0", 0), ("2", 2), ("00000010", 8), ("00000009", None),
                                      ("0x3", 3), ("ADSB", None), ("2A", None), ("", None)])
def test_as_number_como_strtol(serial, n):
    assert rtl_index.as_number(serial) == n


def test_selector_troca_serial_ambiguo_pelo_indice(monkeypatch):
    bus = ["00000003", "00000001", "00000002", "77777777"]
    monkeypatch.setattr(rtl_index, "count", lambda: len(bus))
    monkeypatch.setattr(rtl_index, "index_of", lambda s: bus.index(s) if s in bus else None)
    assert rtl_index.selector("00000001") == "1"
    assert rtl_index.selector("00000002") == "2"
    assert rtl_index.selector("00000003") == "0"  # `-d 00000003` abriria o 77777777
    assert rtl_index.selector("77777777") == "77777777"
    assert rtl_index.selector("00000000").startswith("ausente")  # nunca cai num dongle alheio
    rt = sdr.Runtime(serial="00000003", role="aprs")
    assert sdr.device_args("rtl_fm", rt) == ["-d", "0"]
    # estes procuram o serial exato: continuam com ele
    assert sdr.device_args("ais", rt) == ["-d", "00000003"]
    assert sdr.device_args("rtl_433", rt) == ["-d", ":00000003"]
    assert sdr.device_args("satdump", rt) == ["--source_id", "00000003"]
    assert sdr.device_args("dumpvdl2", rt) == ["--rtlsdr", "00000003"]


# ---------- supervisor ----------

def _fake_launch(monkeypatch, calls):
    async def launch(rt, mode, freq, gain, freqs, cfg, extra=None):
        calls.append((rt.serial, mode, freqs))
        rt.mode, rt.started_at = mode, time.time()
        return "", {}
    monkeypatch.setattr(modes, "launch", launch)


def _setup(items):
    clean, err = receivers.validate(items)
    assert not err
    store.save_config({"receivers": clean})
    asyncio.run(receivers._sync_workers())


def test_supervisor_liga_todos_e_religa_o_que_cai(monkeypatch):
    _bus(monkeypatch, "S1", "S2", "S3", "S4", "S5", "S6")
    calls: list = []
    _fake_launch(monkeypatch, calls)
    _setup(SIX)
    assert set(receivers.workers) == {"S3", "S4", "S5", "S6"}
    asyncio.run(receivers.tick(1000))
    assert sorted(c[:2] for c in calls) == [("S3", "ais"), ("S4", "ism"), ("S5", "acars")]
    assert receivers.workers["S6"].state == "standby"
    # o processo do AIS morre: espera 5 s, religa, e os outros nem percebem
    w = receivers.workers["S3"]
    w.rt.mode, w.rt.last_error = "idle", "AIS-catcher terminou (código 1): boom"
    asyncio.run(receivers.tick(1010))
    assert w.state == "waiting" and w.fails == 1 and len(calls) == 3
    asyncio.run(receivers.tick(1012))
    assert len(calls) == 3
    asyncio.run(receivers.tick(1016))
    assert calls[-1][:2] == ("S3", "ais") and len(calls) == 4


def test_queda_repetida_espera_cada_vez_mais_e_reseta(monkeypatch):
    _bus(monkeypatch, "S3")
    calls: list = []
    resets: list = []
    _fake_launch(monkeypatch, calls)
    monkeypatch.setattr(usbrecover, "reset_node", lambda b, d: resets.append((b, d)))
    monkeypatch.setattr(receivers.flightlog, "log_event", lambda *a: None)
    _setup([{"serial": "S3", "mode": "ais"}])
    w, t, waits = receivers.workers["S3"], 1000.0, []
    for _ in range(6):
        asyncio.run(receivers.tick(t))
        w.rt.mode, w.rt.last_error = "idle", "usb_open error -4"
        t += 1
        asyncio.run(receivers.tick(t))
        waits.append(w.retry_at - t)
        t = w.retry_at + 0.1
    assert waits == [5, 10, 20, 40, 60, 60]
    assert resets == [(1, 2), (1, 2)]


def test_dongle_fora_do_usb_espera_sem_contar_falha(monkeypatch):
    calls: list = []
    _fake_launch(monkeypatch, calls)
    _bus(monkeypatch)
    _setup([{"serial": "S3", "mode": "ais"}])
    asyncio.run(receivers.tick(1))
    asyncio.run(receivers.tick(2))
    assert receivers.workers["S3"].state == "missing" and not calls
    _bus(monkeypatch, "S3")
    asyncio.run(receivers.tick(3))
    assert calls and receivers.workers["S3"].state == "running"


def test_mudar_sintonia_mantem_ouvintes_e_nao_mexe_nos_outros(monkeypatch):
    _bus(monkeypatch, "A", "B")
    _fake_launch(monkeypatch, [])
    _setup([{"serial": "A", "mode": "airband", "freq": 118.3}, {"serial": "B", "mode": "ais"}])
    asyncio.run(receivers.tick(1))
    a, b = receivers.workers["A"], receivers.workers["B"]
    a.rt.audio_queues.add("ouvinte")
    _setup([{"serial": "A", "mode": "airband", "freq": 121.5}, {"serial": "B", "mode": "ais"}])
    assert receivers.workers["B"] is b
    assert receivers.workers["A"].rt is a.rt and "ouvinte" in a.rt.audio_queues
    assert receivers.workers["A"].entry["freq"] == 121.5


def test_sem_principal_recusa_modo_mas_aceita_adsb(monkeypatch):
    _setup([{"serial": "S1", "mode": "adsb"}, {"serial": "S3", "mode": "ais"}])
    ok, err = asyncio.run(modes.apply("fm"))
    assert not ok and err == sdr.NO_MAIN
    assert asyncio.run(sdr.run_spectrum(88, 108, 50, 40)) == []


def test_morte_de_um_processo_so_afeta_o_proprio_receptor(monkeypatch):
    """Processo de verdade (sh) num receptor dedicado, com o principal em outro modo."""
    async def go():
        rt = sdr.Runtime(serial="S3", role="ais")
        sdr.state.mode = "fm"
        got: list = []
        await sdr.start_lines("ais", ["sh", "-c", "echo um; echo falhou >&2; exit 3"], got.append, {}, [], "teste", rt=rt)
        assert rt.mode == "ais" and sdr.state.mode == "fm"
        for _ in range(50):
            await asyncio.sleep(0.05)
            if rt.mode == "idle":
                break
        assert got == ["um\n"]
        assert rt.mode == "idle" and "código 3" in rt.last_error and "falhou" in rt.last_error
        assert sdr.state.mode == "fm" and sdr.state.last_error == ""
    sdr.state.last_error = ""
    asyncio.run(go())


def test_acars_e_vdl2_juntos():
    datalink.reset_live("acars")
    datalink.reset_live("vdl2")
    datalink.ingest_line("vdl2", '{"vdl2": {"freq": 136975000, "avlc": {}}}')
    s = datalink.session()
    assert s["source"] == "acars+vdl2" and s["count"] == 1
    assert [f["freq_mhz"] for f in datalink.stats()["freqs"]] == [136.975]
    datalink.end_live("vdl2")
    assert datalink.session()["source"] == "acars"


# ---------- satélites no receptor deles ----------

def _seg(kind, start, end, pri):
    return schedule.Segment(id=f"{kind}:{start}", start=start, end=end, kind=kind, label=kind, priority=pri, mode=kind)


def test_satelite_no_proprio_receptor_nao_toca_no_principal(monkeypatch):
    _setup([{"serial": "S2", "mode": "main"}, {"serial": "S6", "mode": "sat"}])
    sdr.state.mode = "fm"  # escuta manual: antes a agenda não capturava nada nessa hora
    started: list = []

    async def fake(seg, prev, paused=None, target=None):
        started.append(seg.kind)
        target.clear()
        target.update(schedule._job_from_segment(seg, prev))
        sdr.capture_rt().mode = seg.mode
        return True
    monkeypatch.setattr(schedule, "_start_segment", fake)
    segs = [_seg("sat", 0, 100, 2)]
    asyncio.run(schedule._tick_sat(10, segs))
    assert started == ["sat"] and sdr.state.mode == "fm" and not schedule.job
    # SSTV preempta o Meteor nesse receptor
    asyncio.run(schedule._tick_sat(20, [*segs, _seg("sstv", 15, 90, 1)]))
    assert started == ["sat", "sstv"]
    # processo terminou sozinho: libera sem mexer no principal
    sdr.capture_rt().mode = "idle"
    asyncio.run(schedule._tick_sat(95, []))
    assert not schedule.sat_job and sdr.state.mode == "fm"


def test_conflitos_ignoram_satelite_com_receptor_proprio():
    a = _seg("sat", 0, 100, 2).to_dict()
    b = _seg("daily", 50, 150, 4).to_dict()
    c = _seg("sstv", 60, 90, 1).to_dict()
    assert len(schedule.overlaps([a, b, c])) == 3
    assert [(x["first"], x["second"]) for x in schedule.overlaps([a, b, c], sat_apart=True)] == [("sstv", "sat")]


def test_oito_receptores_e_memoria_usb(monkeypatch, tmp_path):
    names = [f"SDR-{i}" for i in range(1, 9)]
    roles = ["adsb", "uat", "main", "sat", "ais", "acars", "vdl2", "aprs"]
    _bus(monkeypatch, *names)
    calls: list = []
    _fake_launch(monkeypatch, calls)
    _setup([{"serial": s, "mode": m} for s, m in zip(names, roles, strict=True)])
    monkeypatch.setitem(receivers.IMAGES, "uat", "x")

    async def ready(*a):
        return True
    monkeypatch.setattr(receivers, "_image_ready", ready)
    asyncio.run(receivers.tick(1))
    assert {c[1] for c in calls} == {"uat", "ais", "acars", "vdl2", "aprs"}
    f = tmp_path / "mb"
    f.write_text("16\n")
    assert usbrecover.low_usb_memory(8, str(f)) == 16 and usbrecover.low_usb_memory(2, str(f)) is None
    for ok in ("128", "0"):  # 0 = sem limite
        f.write_text(ok)
        assert usbrecover.low_usb_memory(8, str(f)) is None


def test_mirror_globals_sincroniza_config_por_modo():
    # a sintonia de um receptor dedicado deve espelhar nas chaves globais que as abas leem
    clean = [
        {"serial": "A", "mode": "adsb"},
        {"serial": "B", "mode": "aprs", "freq": 144.39, "gain": 42.0},
        {"serial": "C", "mode": "ism", "freqs": [433.92, 915.0], "gain": 38.0},
        {"serial": "D", "mode": "aero", "freq": 1545.0},  # satcom → satcom_gain, aero_freq_mhz
    ]
    g = receivers._mirror_globals(clean)
    assert g["aprs_freq_mhz"] == 144.39
    assert g["aprs_gain"] == 42.0
    assert g["ism_freqs"] == [433.92, 915.0]
    assert g["ism_gain"] == 38.0
    assert g["aero_freq_mhz"] == 1545.0
    # serviços de imagem satcom também espelham (antes faltavam no mapa)
    g2 = receivers._mirror_globals([{"serial": "E", "mode": "gk2a", "freq": 1692.14, "gain": 41.0},
                                    {"serial": "F", "mode": "elektro", "freq": 1691.0}])
    assert g2["gk2a_freq_mhz"] == 1692.14 and g2["elektro_freq_mhz"] == 1691.0
    assert g2["satcom_gain"] == 41.0
    # adsb não tem chave de frequência global; não deve aparecer
    assert "adsb_freq_mhz" not in g
