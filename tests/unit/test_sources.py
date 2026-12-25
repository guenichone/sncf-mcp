"""Téléchargement, cache et pannes des sources."""

import asyncio

import pytest

from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError
from sncf_mcp.realtime import KEEP_ON_FAILURE
from sncf_mcp.schedule import ScheduleStore, parse, trip_key
from tests.fake_sncf import DAY, METZ, add_alert, add_update, feed, gtfs


def test_lecture_du_gtfs():
    schedule = parse(gtfs())
    [train] = [t for t in schedule.trips_by_day[DAY] if t.number == "88509"]
    assert (train.mode, train.line) == ("Train TER", "Nancy - Luxembourg")
    assert [c.departure // 60 for c in train.calls] == [710, 753, 771, 800]
    assert (train.calls[0].alight, train.calls[-1].board) == (False, False)
    assert schedule.stations[METZ].name == "Metz"


@pytest.mark.parametrize("content", [b"pas un zip", b"", gtfs(trains=[])])
def test_gtfs_abime_refuse(content):
    with pytest.raises(SourceError, match="illisible"):
        parse(content)


def test_identifiants_longs_et_courts_reconnus_comme_le_meme_train():
    assert trip_key("OCESN88509F1187_F:TER:FR:Line::X") == trip_key("OCESN88509F")
    assert trip_key("OCEBO893908F5733_F:TER") == "OCEBO893908F"


async def test_horaire_en_memoire_puis_verifie_par_etag(sncf, schedules):
    await schedules.get()
    await schedules.get()
    assert sncf.requests == [("gtfs", 200)]
    schedules._next_check = 0
    await schedules.get()
    assert sncf.requests == [("gtfs", 200), ("gtfs", 304)]


async def test_nouvelle_version_prise_en_compte(sncf, schedules):
    await schedules.get()
    sncf.gtfs = gtfs(version="v2")
    schedules._next_check = 0
    assert (await schedules.get())[0].version == "v2"


async def test_cache_disque_evite_un_telechargement_au_redemarrage(
    sncf, schedules, downloader, tmp_path
):
    await schedules.get()
    restarted = ScheduleStore(downloader, f"{sncf.url}/gtfs", tmp_path)
    assert (await restarted.get())[0].version == "v1"
    assert sncf.count("gtfs", 304) == 1


@pytest.mark.parametrize("broken", [503, b"<html>maintenance</html>"])
async def test_source_en_panne_ancien_horaire_avec_avertissement(
    sncf, schedules, downloader, tmp_path, broken
):
    await schedules.get()
    sncf.gtfs = broken
    restarted = ScheduleStore(downloader, f"{sncf.url}/gtfs", tmp_path)
    schedule, problem = await restarted.get()
    assert schedule.version == "v1"
    assert "Mise à jour impossible (Horaires SNCF" in problem


async def test_cache_disque_abime_ignore(sncf, schedules, tmp_path):
    (tmp_path / "gtfs.zip").write_bytes(b"coupure")
    (tmp_path / "gtfs.etag").write_text('"x"')
    assert (await schedules.get())[0].version == "v1"


async def test_sans_horaire_ni_cache_erreur_claire(sncf, schedules):
    sncf.gtfs = 503
    with pytest.raises(SourceError, match="indisponibles"):
        await schedules.get()
    assert sncf.count("gtfs", 503) == 3


async def test_erreur_definitive_non_reessayee(sncf, schedules):
    sncf.gtfs = 404
    with pytest.raises(SourceError, match="404"):
        await schedules.get()
    assert sncf.count("gtfs", 404) == 1


async def test_temps_reel_telecharge_une_fois_par_minute(sncf, realtimes):
    await asyncio.gather(*(realtimes.get() for _ in range(5)))
    assert sncf.count("updates") == 1


async def test_temps_reel_absent_clairement_annonce(sncf, realtimes):
    sncf.updates = 503
    found = await realtimes.get()
    assert found.timestamp is None
    assert "TEMPS RÉEL INDISPONIBLE" in found.warnings[0]


@pytest.mark.parametrize("content", [b"\xff\xff\xff", b""])
async def test_temps_reel_illisible_traite_comme_absent(sncf, realtimes, content):
    sncf.updates = content
    assert (await realtimes.get()).timestamp is None


async def test_temps_reel_fige_signale(sncf, realtimes):
    sncf.updates = feed(age=3600)
    assert "figé depuis 60 min" in (await realtimes.get()).warnings[0]


async def test_coupure_breve_derniere_copie_puis_abandon(sncf, realtimes):
    sncf.updates = message = feed()
    add_update(message, "88509")
    await realtimes.get()
    sncf.updates = 503
    realtimes._next_check = 0
    recent = await realtimes.get()
    assert len(recent.updates) == 1
    assert "non rafraîchi" in recent.warnings[0]
    realtimes._next_check = 0
    realtimes._loaded_at -= KEEP_ON_FAILURE
    assert (await realtimes.get()).timestamp is None


async def test_messages_en_panne_les_retards_restent(sncf, realtimes):
    add_update(sncf.updates, "88509")
    sncf.alerts = 503
    found = await realtimes.get()
    assert len(found.updates) == 1
    assert "Messages d'information indisponibles" in found.warnings[0]


async def test_message_en_francais_sans_html(sncf, realtimes):
    add_alert(sncf.alerts, "88509", "<p>Panne &amp; travaux</p>")
    [alert] = (await realtimes.get()).alerts["OCESN88509F"]
    assert alert.text == "Panne & travaux"


async def test_serveur_trop_lent_ne_bloque_pas():
    async def silent(_reader, writer):
        await asyncio.sleep(1)
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    client = Downloader(timeout=0.1, attempts=2, backoff=0.01)
    with pytest.raises(SourceError, match="délai dépassé"):
        await client.get(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/")
    await client.aclose()
    server.close()
