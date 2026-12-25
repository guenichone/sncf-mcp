"""Train, fiche horaire, correspondance, perturbations, destinations, rendez-vous."""

from datetime import date

import pytest

from sncf_mcp.errors import SncfError
from tests.fake_sncf import UCKANGE, add_update, late


async def test_detail_d_un_train(sncf, service):
    stops = late("88509", 10)
    stops[2] = (UCKANGE, "12:50", "12:51", 0, True)
    add_update(sncf.updates, "88509", stops)
    found = await service.train("88509", None)
    assert (found.status, found.mode) == ("delayed", "Train TER")
    assert [(s.station, s.delay_minutes, s.cancelled) for s in found.stops] == [
        ("Nancy", 10, False),
        ("Metz", 10, False),
        ("Uckange", 0, True),
        ("Luxembourg", 10, False),
    ]
    assert found.stops[0].arrival is None
    assert found.stops[2].arrival is None
    assert f"{found.stops[2].scheduled_arrival:%H:%M}" == "12:50"
    assert found.messages == ["Arrêts supprimés : Uckange"]


async def test_train_entierement_supprime(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 0), cancelled=True)
    found = await service.train("88509", None)
    assert found.status == "cancelled"
    assert all(s.cancelled for s in found.stops)


async def test_train_inconnu_et_date_invalide(service):
    found = await service.train("1", None)
    assert not found.found
    assert "Aucun train n° 1" in found.warnings[0]
    with pytest.raises(SncfError, match="Date invalide"):
        await service.train("1", "25/12")


async def test_fiche_horaire_premier_et_dernier(sncf, service):
    add_update(sncf.updates, "88511", late("88511", 0), cancelled=True)
    found = await service.timetable("Metz", "Uckange", None, True)
    assert [(t.number, t.status) for t in found.trains] == [
        ("88734", "scheduled"),
        ("88509", "scheduled"),
        ("88511", "cancelled"),
    ]
    assert f"{found.first:%H:%M} {found.last:%H:%M}" == "11:44 12:33"
    assert found.fastest_minutes == 17


async def test_fiche_horaire_train_parti_apres_minuit_range_au_bon_jour(service):
    found = await service.timetable("Metz", "Nancy", "2026-12-26", False)
    assert [f"{t.departure:%d %H:%M}" for t in found.trains] == ["26 00:45"]


async def test_fiche_horaire_sans_direct(service):
    found = await service.timetable("Metz", "Lyon", None, False)
    assert found.first is None
    assert "Aucun train direct" in found.warnings[0]


@pytest.mark.parametrize(
    ("delay", "verdict", "margin"),
    [(0, "ok", 28), (19, "tight", 9), (23, "tight", 5), (24, "missed", 4), (40, "missed", -12)],
)
async def test_correspondance(sncf, service, delay, verdict, margin):
    add_update(sncf.updates, "2650", late("2650", delay))
    found = await service.connection("2650", "88509", "Metz", None, 5, "Uckange")
    assert (found.verdict, found.margin_minutes) == (verdict, margin)
    assert found.planned_margin_minutes == 28
    if verdict == "missed":
        assert found.alternatives[0].legs[0].number in {"35001", "88511"}


async def test_correspondance_avec_train_supprime(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 0), cancelled=True)
    found = await service.connection("2650", "88509", "Metz", None, 5, "Uckange")
    assert (found.verdict, found.margin_minutes) == ("cancelled", None)
    assert [leg.number for leg in found.alternatives[0].legs] == ["35001"]


async def test_correspondance_impossible_expliquee(service):
    with pytest.raises(SncfError, match="ne passe pas par Nancy"):
        await service.connection("2650", "88509", "Nancy", None, 5, None)
    with pytest.raises(SncfError, match="ne part pas de Metz"):
        await service.connection("2650", "6601", "Metz", None, 5, None)


async def test_perturbations(sncf, service):
    add_update(sncf.updates, "88509", late("88509", 25))
    add_update(sncf.updates, "88511", late("88511", 0), cancelled=True)
    add_update(sncf.updates, "88734", late("88734", 2))
    add_update(sncf.updates, "6601", late("6601", 60))
    france = await service.disruptions(None, 5, 10)
    assert (france.tracked, france.cancelled, france.delayed) == (4, 1, 2)
    assert [t.number for t in france.trains] == ["88511", "6601", "88509"]
    metz = await service.disruptions("Metz", 5, 10)
    assert [t.number for t in metz.trains] == ["88511", "88509"]


async def test_perturbations_terminees_ignorees(sncf, service):
    add_update(sncf.updates, "7001", [("87286005", None, "09:00", 20, False)])
    add_update(sncf.updates, "88734", late("88734", 9))
    assert (await service.disruptions(None, 5, 10)).tracked == 2
    service._clock = lambda: __import__("datetime").datetime.fromisoformat("2026-12-25T20:00+01:00")
    assert (await service.disruptions(None, 5, 10)).tracked == 0


async def test_destinations(service):
    found = await service.destinations("Metz", None, 60, True, 10)
    assert {(d.station, d.fastest_minutes, d.trains) for d in found.destinations} == {
        ("Uckange", 17, 3),
        ("Luxembourg", 47, 2),
        ("Nancy", 45, 1),
    }


async def test_point_de_rendez_vous(service):
    found = await service.meeting_points(["Nancy", "Paris Est"], "2026-12-25T10:30", True, 3)
    best = found.points[0]
    assert best.station == "Metz"
    assert f"{best.everyone_there:%H:%M}" == "12:28"
    assert {k: f"{v:%H:%M}" for k, v in best.arrivals.items()} == {
        "Nancy": "12:28",
        "Paris Est": "12:05",
    }


async def test_rendez_vous_demande_deux_gares(service):
    with pytest.raises(SncfError, match="deux gares"):
        await service.meeting_points(["Metz", "metz"], None, True, 3)


async def test_nouveau_temps_reel_pris_en_compte(sncf, service):
    assert (await service.train("88509", None)).status == "scheduled"
    add_update(sncf.updates, "88509", late("88509", 15))
    service._realtime._next_check = 0
    assert (await service.train("88509", None)).status == "delayed"
    del sncf.updates.entity[:]
    service._realtime._next_check = 0
    assert (await service.train("88509", None)).status == "scheduled"


async def test_train_de_nuit_retrouve_apres_minuit(service):
    """Le 5781 part le 26 au soir et roule encore le 27."""
    found = await service.train("5781", "2026-12-26")
    assert found.found
    assert f"{found.stops[0].departure:%d}" == "26"
    service._data.schedule.trips_by_day[date(2026, 12, 26)].clear()
    service._data.days.clear()
    found = await service.train("5781", "2026-12-26")
    assert f"{found.stops[0].departure:%d}" == "25"
    assert "parti la veille" in found.warnings[-1]
    assert not (await service.train("88509", "2026-12-26")).found
