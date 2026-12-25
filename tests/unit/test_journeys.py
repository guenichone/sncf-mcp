import pytest

from sncf_mcp.errors import SncfError
from tests.fake_sncf import UCKANGE, add_update, late


async def ask(service, origin, destination, **changes):
    args = {
        "at": None,
        "arrive_by": False,
        "max_transfers": 3,
        "min_change_minutes": 5,
        "trains_only": False,
        "limit": 5,
    }
    return await service.journeys(origin, destination, **{**args, **changes})


def show(result):
    return [
        (f"{j.departure:%H:%M}", f"{j.arrival:%H:%M}", [leg.number for leg in j.legs])
        for j in result.journeys
    ]


async def test_direct(service):
    result = await ask(service, "Nancy", "Uckange", limit=2)
    assert show(result) == [("11:50", "12:50", ["88509"]), ("12:50", "13:50", ["88511"])]
    assert (result.journeys[0].transfers, result.journeys[0].duration_minutes) == (0, 60)


async def test_correspondance_avec_changement_de_gare_a_paris(service):
    result = await ask(service, "Metz", "Lyon", limit=1)
    assert show(result) == [("13:00", "18:00", ["2651", "6603"])]
    assert "Paris Est -> Paris Gare de Lyon, 95 min" in result.journeys[0].notes[0]


async def test_retard_qui_casse_la_correspondance(sncf, service):
    """Paris-Metz arrive à 12h05 ; avec 30 min de retard, le train de 12h33 est manqué."""
    at = "2026-12-25T10:00"
    assert show(await ask(service, "Paris", "Uckange", at=at, limit=1, trains_only=True)) == [
        ("10:40", "12:50", ["2650", "88509"])
    ]
    add_update(sncf.updates, "2650", late("2650", 30))
    service._realtime._next_check = 0
    result = await ask(service, "Paris", "Uckange", at=at, limit=1, trains_only=True)
    assert show(result) == [("11:10", "13:50", ["2650", "88511"])]
    assert result.journeys[0].legs[0].status == "delayed"


async def test_train_supprime_evite_et_annonce(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 0), cancelled=True)
    result = await ask(service, "Nancy", "Uckange", limit=1)
    assert show(result) == [("12:50", "13:50", ["88511"])]
    assert result.warnings == ["SUPPRIMÉ : train 88509 de 11:50 entre Nancy et Uckange."]


async def test_gare_d_arrivee_non_desservie(sncf, service):
    stops = late("88509", 0)
    stops[2] = (UCKANGE, "12:50", "12:51", 0, True)
    add_update(sncf.updates, "88509", stops)
    result = await ask(service, "Nancy", "Uckange", limit=1, trains_only=True)
    assert show(result) == [("12:50", "13:50", ["88511"])]
    assert "88509" in result.warnings[0]


async def test_arrivee_au_plus_tard(service):
    result = await ask(service, "Nancy", "Uckange", at="2026-12-25T13:55", arrive_by=True, limit=1)
    assert show(result) == [("12:50", "13:50", ["88511"])]


async def test_autocars_exclus_sur_demande(service):
    at = "2026-12-25T12:35"
    assert show(await ask(service, "Metz", "Uckange", at=at, limit=1)) == [
        ("12:40", "13:30", ["35001"])
    ]
    assert show(await ask(service, "Metz", "Uckange", at=at, limit=1, trains_only=True)) == [
        ("13:33", "13:50", ["88511"])
    ]


async def test_absence_de_trajet_expliquee(service):
    result = await ask(service, "Metz", "Lyon", max_transfers=0)
    assert result.journeys == []
    assert "augmentez max_transfers" in result.warnings[-1]
    result = await ask(service, "Lyon", "Metz")
    assert "Aucun trajet sur ces 36 heures" in result.warnings[-1]


async def test_correspondance_courte_signalee(sncf, service):
    add_update(sncf.updates, "2650", late("2650", 21))
    result = await ask(
        service, "Paris", "Uckange", at="2026-12-25T10:00", limit=1, trains_only=True
    )
    assert show(result)[0][2] == ["2650", "88509"]
    assert result.journeys[0].notes == ["Correspondance courte à Metz : 7 min."]


async def test_meme_gare_refusee(service):
    with pytest.raises(SncfError, match="même gare"):
        await ask(service, "Metz", "87192039")
