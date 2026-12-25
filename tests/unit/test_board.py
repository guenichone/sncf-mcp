import pytest

from sncf_mcp.errors import SncfError
from tests.fake_sncf import LUX, METZ, NANCY, UCKANGE, add_alert, add_update, epoch, late


async def board(service, direction="departures", station="Uckange", at=None, limit=10):
    return await service.board(station, direction, at, limit)


def show(result):
    return [(t.number, f"{t.time:%H:%M}", t.status, t.delay_minutes) for t in result.trains]


async def test_sans_donnee_temps_reel_le_train_est_dit_theorique(service):
    result = await board(service, "arrivals", limit=2)
    assert show(result) == [("88734", "12:07", "scheduled", 0), ("88509", "12:50", "scheduled", 0)]
    assert result.has_more
    assert result.warnings == []


async def test_a_l_heure_et_en_retard(sncf, service):
    add_update(sncf.updates, "88734", late("88734", 0))
    add_update(sncf.updates, "88509", late("88509", 25))
    result = await board(service, "arrivals", limit=2)
    assert show(result) == [("88734", "12:07", "on_time", 0), ("88509", "13:15", "delayed", 25)]
    assert result.trains[1].time.isoformat() == "2026-12-25T13:15:00+01:00"
    assert f"{result.trains[1].scheduled_time:%H:%M}" == "12:50"


async def test_train_prevu_avant_mais_en_retard_encore_affiche(sncf, service):
    add_update(sncf.updates, "88734", late("88734", 40))
    result = await board(service, "arrivals", at="2026-12-25T12:30", limit=1)
    assert show(result) == [("88734", "12:47", "delayed", 40)]


async def test_provenance_et_destination(service):
    [_, train] = (await board(service, "arrivals", limit=2)).trains
    assert (train.origin, train.destination, train.mode) == ("Nancy", "Luxembourg", "Train TER")


async def test_train_supprime_reste_affiche_a_son_heure(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 0), cancelled=True)
    add_alert(sncf.alerts, "88509", "Grève")
    [train] = (await board(service, limit=1)).trains
    assert (train.number, train.status, f"{train.time:%H:%M}") == ("88509", "cancelled", "12:51")
    assert train.messages == ["Grève"]


async def test_train_supprime_deja_retire_de_l_horaire(sncf, service):
    stops = [(METZ, None, "12:15", 0, True), (UCKANGE, "12:35", None, 0, True)]
    add_update(sncf.updates, "99999", stops, cancelled=True, short=True)
    result = await board(service, "arrivals", limit=2)
    assert show(result)[1] == ("99999", "12:35", "cancelled", 0)


async def test_train_ajoute(sncf, service):
    stops = [(METZ, None, "12:15", 0, False), (UCKANGE, "12:35", None, 0, False)]
    add_update(sncf.updates, "99998", stops, short=True)
    train = (await board(service, "arrivals", limit=2)).trains[1]
    assert (train.number, train.added, train.status, train.origin) == (
        "99998",
        True,
        "on_time",
        "Metz",
    )


async def test_identifiant_raccourci_ne_cree_pas_de_doublon(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 5), short=True)
    result = await board(service, "arrivals")
    [train] = [t for t in result.trains if t.number == "88509" and t.time.day == 25]
    assert (train.delay_minutes, train.added) == (5, False)


async def test_arret_supprime_dans_cette_gare(sncf, service):
    stops = late("88509", 0)
    stops[2] = (UCKANGE, "12:50", "12:51", 0, True)
    add_update(sncf.updates, "88509", stops)
    here = (await board(service, limit=1)).trains[0]
    elsewhere = (await board(service, station="Metz", at="2026-12-25T12:30", limit=1)).trains[0]
    assert (here.number, here.status) == ("88509", "cancelled")
    assert (elsewhere.number, elsewhere.status) == ("88509", "on_time")
    assert elsewhere.messages == ["Arrêts supprimés : Uckange"]


async def test_train_raccourci_terminus_et_depart_corriges(sncf, service):
    """Le train s'arrête à Uckange : il y arrive, mais n'en repart pas."""
    stops = late("88509", 0)
    stops[3] = (LUX, "13:20", None, 0, True)
    add_update(sncf.updates, "88509", stops)
    arriving = (await board(service, "arrivals", limit=2)).trains[1]
    leaving = (await board(service, limit=1)).trains[0]
    assert (arriving.destination, arriving.status) == ("Uckange", "on_time")
    assert (leaving.number, leaving.status) == ("88509", "cancelled")


async def test_arret_ajoute_par_un_detour(sncf, service):
    stops = late("88734", 0)
    stops.insert(1, (NANCY, "11:55", "11:56", 0, False))
    add_update(sncf.updates, "88734", stops)
    assert "88734" in [t.number for t in (await board(service, station="Nancy")).trains]


async def test_meme_gare_citee_deux_fois_heure_modifiee(sncf, service):
    """Cas réel : l'ancien passage est supprimé et un nouveau est donné pour la même gare."""
    stops = [(METZ, None, "11:44", 0, True), (METZ, None, "11:50", 0, False), late("88734", 0)[1]]
    add_update(sncf.updates, "88734", stops)
    trains = [t for t in (await board(service, station="Metz")).trains if t.number == "88734"]
    assert [(f"{t.time:%d %H:%M}", t.status) for t in trains if t.time.day == 25] == [
        ("25 11:50", "on_time")
    ]


async def test_terminus_absent_des_departs_et_origine_absente_des_arrivees(service):
    assert "88734" not in [t.number for t in (await board(service)).trains]
    assert "88734" not in [
        t.number for t in (await board(service, "arrivals", station="Metz")).trains
    ]


async def test_train_de_nuit_de_la_veille(service):
    result = await board(service, station="Metz", at="2026-12-26T00:30", limit=1)
    assert [(t.number, f"{t.time:%d %H:%M}") for t in result.trains] == [("5781", "26 00:45")]


async def test_retard_de_la_veille_non_applique_a_demain(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 25))
    result = await board(service, "arrivals", at="2026-12-26T12:30", limit=1)
    assert show(result) == [("88509", "12:50", "scheduled", 0)]


async def test_message_hors_periode_ignore(sncf, service):
    add_alert(sncf.alerts, "88734", "Hier", epoch("00:00") - 86400, epoch("00:00") - 3600)
    add_alert(sncf.alerts, "88734", "Maintenant", epoch("11:00"), epoch("13:00"))
    [train] = (await board(service, "arrivals", limit=1)).trains
    assert train.messages == ["Maintenant"]


async def test_temps_reel_en_panne_horaires_donnes_avec_avertissement(sncf, service):
    sncf.updates = 503
    result = await board(service, limit=1)
    assert result.trains[0].status == "scheduled"
    assert result.realtime_at is None
    assert "TEMPS RÉEL INDISPONIBLE" in result.warnings[0]


async def test_ville_entiere_precise_la_gare(service):
    result = await board(service, station="Paris", at="2026-12-25T10:00")
    assert {t.station for t in result.trains} == {"Paris Est", "Paris Gare de Lyon"}


async def test_date_hors_periode(service):
    with pytest.raises(SncfError, match="Date hors des horaires publiés"):
        await board(service, at="2030-01-01T10:00")


async def test_aucun_train(service):
    result = await board(service, station="Uckange", at="2026-12-26T23:00")
    assert result.trains == []
    assert "Aucun train" in result.warnings[0]


async def test_liste_partielle_retard_propage(sncf, service):
    """Norme GTFS-RT : sans information, un arrêt garde le retard du précédent."""
    add_update(sncf.updates, "88509", late("88509", 10)[:1])
    result = await board(service, "arrivals", limit=2)
    assert show(result)[1] == ("88509", "13:00", "delayed", 10)


async def test_suppression_sans_liste_d_arrets(sncf, service):
    add_update(sncf.updates, "88509", cancelled=True)
    [train] = (await board(service, limit=1)).trains
    assert (train.number, train.status) == ("88509", "cancelled")


async def test_arret_supprime_affiche_a_l_heure_prevue_et_non_retardee(sncf, service):
    stops = late("88509", 40)
    stops[2] = (UCKANGE, "12:50", "12:51", 40, True)
    add_update(sncf.updates, "88509", stops)
    assert show(await board(service, limit=1)) == [("88509", "12:51", "cancelled", 0)]
