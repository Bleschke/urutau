"""UAT 978 MHz e gateway APRS-IS: regras de repasse, sessão com um servidor falso e ligação ao ultrafeeder."""
from __future__ import annotations

import asyncio

import pytest

from app import aprsis, decoders, feeders, receivers, sdr, store, uat, ufenv

ON = {"on": True, "callsign": "n0call-10", "passcode": "13023"}


@pytest.fixture(autouse=True)
def _clean():
    def reset():
        feeders.PATH.unlink(missing_ok=True)
        store.save_config({"lat": None, "lon": None, "receivers": []})
        sdr.dedicated.clear()
        aprsis.status.update(state="off", sent=0, skipped=0)
        aprsis._loop = None
    reset()
    yield
    reset()


@pytest.mark.parametrize("raw,out", [
    (b"W3ABC-9>APRS,WIDE1-1,WIDE2-1:!3910.80N/07640.20W>oi\n", b"W3ABC-9>APRS,WIDE1-1,WIDE2-1,qAO,N0CALL-10:!3910.80N/07640.20W>oi"),
    # Mic-E: bytes fora de ASCII e espaço no fim passam intactos
    (b"W3ABC-9>SY1P8R:`e\x1c\xffl \x1c>/ \n", b"W3ABC-9>SY1P8R,qAO,N0CALL-10:`e\x1c\xffl \x1c>/ "),
    # só o último repetidor usado leva o *
    (b"W3ABC>APRS,A1AA*,B1BB*,WIDE2-1:>x", b"W3ABC>APRS,A1AA,B1BB*,WIDE2-1,qAO,N0CALL-10:>x"),
    # terceiro que não veio da internet: sai o cabeçalho do rádio
    (b"W3ABC>APRS,WIDE1-1:}K3XYZ>APRS,NET*:>y", b"K3XYZ>APRS,NET*,qAO,N0CALL-10:>y"),
    (b"W3ABC>APRS,WIDE1-1:}K3XYZ>APRS,TCPIP,W3ABC*:>y", None),
    (b"W3ABC>APRS,TCPIP*:>x", None),
    (b"W3ABC>APRS,NOGATE:>x", None),
    (b"W3ABC>APRS,WIDE1-1,RFONLY:>x", None),
    (b"W3ABC>APRS:?APRS?", None),
    (b"NOCALL>APRS:>x", None),
    (b"lixo", None),
    (b"W3ABC>APRS:", None),
])
def test_regras_de_repasse(raw, out):
    assert aprsis.gate(raw, b"N0CALL-10") == out


def test_passcode_e_validacao():
    assert aprsis.passcode("N0CALL") == aprsis.passcode("n0call-10") == 13023
    assert feeders.save({}, {"aprsis": ON}) == ""
    assert "passcode" in feeders.save({}, {"aprsis": ON | {"passcode": "1"}})
    assert "indicativo" in feeders.save({}, {"aprsis": ON | {"callsign": "BRIAN"}})
    assert "servidor" in feeders.save({}, {"aprsis": ON | {"server": "a b"}})
    assert "localização" in feeders.save({}, {"aprsis": ON | {"beacon": "RX"}})


def test_beacon():
    assert aprsis.beacon(b"N0CALL-10", 39.18, -76.67, "oi") == b"N0CALL-10>APZURU,TCPIP*:!3910.80NR07640.20W&oi"
    assert b"!4000.00SR01000.00E&" in aprsis.beacon(b"N", -39.99999, 9.99999, "")


def test_sessao_completa_com_servidor_falso():
    """Do texto do multimon-ng até o servidor: login, espera a confirmação, repassa bytes intactos."""
    async def go():
        got: list[bytes] = []
        ready = asyncio.Event()

        async def server(r, w):
            w.write(b"# falso\r\n")
            got.append(await r.readline())
            w.write(b"# logresp N0CALL-10 verified, server T2TEST\r\n")
            ready.set()
            while line := await r.readline():
                got.append(line)
        srv = await asyncio.start_server(server, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        assert feeders.save({}, {"aprsis": ON | {"server": f"127.0.0.1:{port}"}}) == ""
        task = asyncio.create_task(aprsis.loop())
        await asyncio.to_thread(decoders.aprs_line, "APRS: W3ABC>APRS:>antes do login\n")
        await ready.wait()
        await asyncio.sleep(0.1)
        assert aprsis.status["state"] == "connected"
        mic_e = b"APRS: W3ABC-9>SY1P8R,WIDE1-1:`e\x1c\xffl \x1c>/\n".decode(errors="surrogateescape")
        await asyncio.to_thread(decoders.aprs_line, mic_e)
        await asyncio.to_thread(decoders.aprs_line, "APRS: W3ABC>APRS,NOGATE:>nao\n")
        await asyncio.sleep(0.2)
        assert got[0].startswith(b"user N0CALL-10 pass 13023 vers Urutau ")
        assert got[1:] == [b"W3ABC-9>SY1P8R,WIDE1-1,qAO,N0CALL-10:`e\x1c\xffl \x1c>/\r\n"]
        assert (aprsis.status["sent"], aprsis.status["skipped"]) == (1, 1)
        task.cancel()
        srv.close()
    decoders.obs.init()
    asyncio.run(go())


def test_login_recusado_nao_envia():
    async def go():
        async def server(r, w):
            await r.readline()
            w.write(b"# logresp N0CALL-10 unverified, server T2TEST\r\n")
            await r.readline()
        srv = await asyncio.start_server(server, "127.0.0.1", 0)
        row = ON | {"server": f"127.0.0.1:{srv.sockets[0].getsockname()[1]}"}
        assert await aprsis._session(row) == 600
        assert aprsis.status["state"] == "error" and "unverified" in aprsis.status["detail"]
        srv.close()
    asyncio.run(go())


# ---------- UAT ----------

UAT = [{"serial": "S1", "mode": "adsb"}, {"serial": "S7", "mode": "uat"}]


def test_uat_exige_adsb():
    assert "UAT" in receivers.validate([{"serial": "S7", "mode": "uat"}])[1]
    assert receivers.validate(UAT[::-1])[1] == ""


def test_ultrafeeder_recebe_o_978_e_larga_depois():
    store.save_config({"receivers": UAT})
    d = ufenv.desired()
    assert d["ULTRAFEEDER_CONFIG"] == "adsb,urutau-dump978,30978,uat_in" and d["ENABLE_978"] == "yes"
    feeders.save({}, {"adsblol": {"on": True}})
    both = ufenv.desired()["ULTRAFEEDER_CONFIG"]
    assert both == "adsb,urutau-dump978,30978,uat_in;adsb,in.adsb.lol,30004,beast_reduce_plus_out"
    feeders.PATH.unlink()
    store.save_config({"receivers": UAT[:1]})
    # sem UAT: sai só o que é nosso; o que a pessoa pôs no compose fica
    w = ufenv.wanted({"ULTRAFEEDER_CONFIG": "adsb,urutau-dump978,30978,uat_in;adsb,meu,1,beast_in"})
    assert w["ULTRAFEEDER_CONFIG"] == "adsb,meu,1,beast_in" and w["ENABLE_978"] == "no"
    assert "ULTRAFEEDER_CONFIG" not in ufenv.wanted({"ULTRAFEEDER_CONFIG": "adsb,meu,1,beast_in"})


def test_feeders_com_programa_proprio_recebem_o_uat():
    row = {"on": True, "key": "k", "uat": "k2"}
    spec = lambda fid: feeders.container_spec(feeders.BY_ID[fid], row, {})["environment"]  # noqa: E731
    assert "UATHOST" not in spec("fr24") and "UAT_RECEIVER_HOST" not in spec("piaware")
    store.save_config({"receivers": UAT})
    assert spec("fr24")["FR24KEY_UAT"] == "k2" and spec("fr24")["UATHOST"] == uat.NAME
    assert spec("piaware")["UAT_RECEIVER_TYPE"] == "relay"
