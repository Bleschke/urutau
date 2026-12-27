"""Feeders: desligados por padrão, opções dos decodificadores, containers e troca do ultrafeeder. Sem rede."""
from __future__ import annotations

import pytest

from app import feeders, sdr, store, ufenv

POS = {"lat": -15.8, "lon": -47.9}


@pytest.fixture(autouse=True)
def _clean():
    feeders.PATH.unlink(missing_ok=True)
    feeders._runtime.clear()
    store.save_config({"lat": None, "lon": None, "receivers": []})
    yield
    feeders.PATH.unlink(missing_ok=True)
    store.save_config({"lat": None, "lon": None, "receivers": []})


def test_nada_sai_por_padrao():
    assert feeders.ultrafeeder_env() == {} and ufenv.desired() == {}
    assert all(feeders.decoder_args(m) == [] for m in ("ais", "acars", "vdl2"))
    assert feeders.sonde_settings() == {}
    assert not any(f["on"] for f in feeders.view(True)["feeders"])


def test_redes_abertas_sem_e_com_mlat():
    assert feeders.save({}, {"adsblol": {"on": True}, "adsbfi": {"on": True}}) == ""
    env = feeders.ultrafeeder_env()
    assert env["ULTRAFEEDER_CONFIG"] == ("adsb,in.adsb.lol,30004,beast_reduce_plus_out;"
                                         "adsb,feed.adsb.fi,30004,beast_reduce_plus_out")
    assert "READSB_LAT" not in env and len(env["UUID"]) == 36
    # MLAT manda a posição exata: precisa dela e do pedido explícito
    assert "MLAT" in feeders.save({"mlat": True}, {})
    store.save_config(POS)
    assert feeders.save({"mlat": True, "alt_m": 1100, "name": "minha estação"}, {"adsbfi": {"on": False}}) == ""
    e2 = feeders.ultrafeeder_env()
    assert e2["ULTRAFEEDER_CONFIG"].endswith(";mlat,in.adsb.lol,31090") and "adsb.fi" not in e2["ULTRAFEEDER_CONFIG"]
    assert e2["READSB_ALT"] == "1100m" and e2["MLAT_USER"] == "minha_esta__o" and e2["UUID"] == env["UUID"]
    # desligar tudo limpa o ambiente, em vez de deixar o último valor no container
    feeders.save({}, {"adsblol": {"on": False}})
    assert feeders.ultrafeeder_env() == {"ULTRAFEEDER_CONFIG": ""}


def test_campos_obrigatorios_e_localizacao():
    assert "obrigatórios" in feeders.save({}, {"fr24": {"on": True, "key": ""}})
    assert "localização" in feeders.save({}, {"planefinder": {"on": True, "key": "abc"}})
    assert "host:porta" in feeders.save({}, {"aisudp": {"on": True, "dest": "hub.shipxplorer.com"}})
    assert feeders.save({}, {"piaware": {"on": True}}) == ""  # sem chave: o programa cria uma


def test_opcoes_dos_decodificadores():
    err = feeders.save({}, {
        "aisudp": {"on": True, "dest": "5.9.207.224:1234, data.aishub.net:2345"},
        "aiscatcher": {"on": True, "key": "k1"}, "airframes": {"on": True, "ident": "XX-KBWI1"},
        "sondehub": {"on": True, "callsign": "W3 ABC|e;x", "antenna": "1/4 wave"}})
    assert err == ""
    assert feeders.decoder_args("ais") == ["-u", "5.9.207.224", "1234", "-u", "data.aishub.net", "2345", "-X", "k1"]
    assert feeders.decoder_args("acars") == ["-j", "feed.airframes.io:5550", "-i", "XX-KBWI1-ACARS"]
    assert "address=feed.airframes.io,port=5552" in feeders.decoder_args("vdl2")[1]
    s = feeders.sonde_settings()
    assert s["sondehub_enabled"] == "True" and s["uploader_callsign"] == "W3_ABCex"  # sem | ; ' que quebrariam o sed


def test_chaves_mascaradas_para_leitura_e_preservadas_ao_salvar():
    feeders.save({}, {"fr24": {"on": True, "key": "segredo"}})
    row = next(f for f in feeders.view(False)["feeders"] if f["id"] == "fr24")
    assert row["values"]["key"] == feeders.MASK and "segredo" not in str(feeders.view(False))
    feeders.save({}, {"fr24": {"on": True, "key": feeders.MASK}})
    assert feeders.load()["items"]["fr24"]["key"] == "segredo"
    assert feeders.PATH.stat().st_mode & 0o077 == 0
    assert "segredo" not in store.CONFIG_PATH.read_text()


class FakeCont:
    def __init__(self, name, env, logs=b""):
        self.name, self.env, self.log, self.status, self.removed = name, env, logs, "running", False
        self.labels: dict = {}

    def reload(self):
        pass

    def logs(self, tail=0):
        return self.log

    def remove(self, force=False):
        self.removed = True


class FakeCli:
    def __init__(self):
        self.conts: dict = {}
        self.log = b""
        self.containers = self.images = self

    def get(self, name):
        if name.startswith("ghcr"):
            return object()
        c = self.conts.get(name)
        if c is None or c.removed:
            raise KeyError(name)
        return c

    def run(self, image, name, environment, labels, **kw):
        c = self.conts[name] = FakeCont(name, environment, self.log)
        c.labels, c.kw = labels, kw
        return c


def _round(cli, fid):
    feeders._reconcile_one(cli, "net", feeders.BY_ID[fid], feeders.load())


def test_piaware_guarda_o_feeder_id_que_recebe():
    cli = FakeCli()
    cli.log = b"[piaware] my feeder ID is acbf1f88-09a4-3a47-a4a0-10ae138d0c1f\n"
    feeders.save({}, {"piaware": {"on": True}})
    _round(cli, "piaware")
    name = feeders.container_name("piaware")
    assert "FEEDER_ID" not in cli.conts[name].env
    _round(cli, "piaware")  # recria já com o ID, para não virar outra estação a cada reinício
    c = cli.conts[name]
    assert c.env["FEEDER_ID"] == "acbf1f88-09a4-3a47-a4a0-10ae138d0c1f" and c.env["BEASTHOST"] == "ultrafeeder"
    _round(cli, "piaware")
    assert cli.conts[name] is c  # nada mudou: não recria
    feeders.save({}, {"piaware": {"on": False}})
    _round(cli, "piaware")
    assert c.removed and "piaware" not in feeders._runtime


# ---------- ultrafeeder recriado ----------

ATTRS = {
    "Id": "abcdef1234567890",
    "Config": {"Image": "uf:latest", "Env": ["READSB_RTLSDR_DEVICE=0", "ULTRAFEEDER_CONFIG=", "TZ=X"], "Hostname": "ultrafeeder",
               "Labels": {"com.docker.compose.service": "ultrafeeder"}, "MacAddress": "aa"},
    "HostConfig": {"Binds": ["globe:/var/globe_history"], "DeviceCgroupRules": ["c 189:* rwm"]},
    "NetworkSettings": {"Networks": {"urutau_default": {"Aliases": ["ultrafeeder", "abcdef123456"], "IPAddress": "172.18.0.2"}}},
}


def test_clone_mantem_tudo_menos_o_ambiente():
    cfg = ufenv.clone_config(ATTRS, {"READSB_RTLSDR_DEVICE": "S1"})
    assert cfg["Env"] == ["READSB_RTLSDR_DEVICE=S1", "ULTRAFEEDER_CONFIG=", "TZ=X"]
    assert cfg["HostConfig"] == ATTRS["HostConfig"] and cfg["Labels"] == ATTRS["Config"]["Labels"]
    assert cfg["NetworkingConfig"]["EndpointsConfig"] == {"urutau_default": {"Aliases": ["ultrafeeder"]}}
    assert ATTRS["Config"]["Env"][0].endswith("=0")  # o original não muda


def test_falha_ao_recriar_devolve_o_antigo(monkeypatch):
    ops: list = []

    class C:
        name, status, attrs = "urutau-ultrafeeder", "running", ATTRS

        def stop(self, timeout=0):
            ops.append("stop")

        def start(self):
            ops.append("start")

        def rename(self, n):
            ops.append(n)

    c = C()
    c.client = FakeCli()
    c.client.api = type("A", (), {"create_container_from_config": lambda *a: (_ for _ in ()).throw(OSError("sem disco"))})()
    monkeypatch.setattr(ufenv, "desired", lambda: {"READSB_RTLSDR_DEVICE": "S1"})
    with pytest.raises(OSError):
        ufenv.sync(c)
    assert ops == ["stop", "urutau-ultrafeeder-anterior", "urutau-ultrafeeder", "start"]


def test_serial_do_adsb_vai_para_o_ultrafeeder():
    store.save_config({"receivers": [{"serial": "S1", "mode": "adsb"}, {"serial": "S2", "mode": "main"}]})
    assert ufenv.desired() == {"READSB_RTLSDR_DEVICE": "S1"}
    store.save_config({"receivers": [{"serial": "S2", "mode": "main"}, {"serial": "S3", "mode": "ais"}]})
    assert ufenv.desired() == {"READSB_RTLSDR_DEVICE": "S2"} and not sdr.dual()
