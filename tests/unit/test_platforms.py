from datetime import timedelta

import pytest

from tests.fake_sncf import DAY, METZ, UCKANGE, add_update, late, siri

VOIES = [("88509", UCKANGE, "2", "2"), ("88509", METZ, "3", "5"), ("2650", METZ, "1", None)]


async def test_voie_au_depart_et_a_l_arrivee(sncf, service):
    sncf.platforms = siri(VOIES)
    [leaving] = (await service.board("Metz", "departures", "2026-12-25T12:30", 1)).trains
    arriving = (await service.board("Metz", "arrivals", "2026-12-25T12:20", 1)).trains[0]
    assert (leaving.number, leaving.platform) == ("88509", "5")
    assert (arriving.number, arriving.platform) == ("88509", "3")


async def test_voie_inconnue_laissee_vide(service):
    [train] = (await service.board("Uckange", "departures", None, 1)).trains
    assert train.platform is None


async def test_voie_dans_itineraire_detail_et_correspondance(sncf, service):
    sncf.platforms = siri(VOIES)
    [leg] = (
        (await service.journeys("Metz", "Uckange", "2026-12-25T12:30", False, 0, 5, True, 1))
        .journeys[0]
        .legs
    )
    assert (leg.departure_platform, leg.arrival_platform) == ("5", "2")
    stops = (await service.train("88509", None)).stops
    assert [s.platform for s in stops] == [None, "5", "2", None]
    found = await service.connection("2650", "88509", "Metz", None, 5, None)
    assert (found.arrival_platform, found.departure_platform) == ("1", "5")


async def test_pas_de_voie_pour_un_train_supprime(sncf, service):
    sncf.platforms = siri(VOIES)
    add_update(sncf.updates, "88509", late("88509", 0), cancelled=True)
    [train] = (await service.board("Uckange", "departures", None, 1)).trains
    assert (train.status, train.platform) == ("cancelled", None)


async def test_voie_d_un_autre_jour_non_reprise(sncf, service):
    sncf.platforms = siri(VOIES, day=DAY - timedelta(days=1))
    [train] = (await service.board("Uckange", "departures", None, 1)).trains
    assert train.platform is None


@pytest.mark.parametrize("broken", [503, b"<Siri", siri(VOIES, age=3600)])
async def test_panne_ou_voies_perimees_rien_plutot_que_faux(sncf, service, broken):
    sncf.platforms = broken
    result = await service.board("Uckange", "departures", None, 1)
    assert result.trains[0].number == "88509"
    assert result.trains[0].platform is None
    assert "Voies indisponibles" in result.warnings[0]


async def test_flux_lourd_non_telecharge_pour_une_date_lointaine(sncf, service):
    await service.board("Uckange", "departures", "2026-12-26T12:00", 1)
    assert sncf.count("platforms") == 0
