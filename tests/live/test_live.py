"""Contrat avec les vraies données SNCF : uv run pytest -m live (internet requis, sans clé)."""

import pytest

from sncf_mcp.download import Downloader
from sncf_mcp.server import build_service
from sncf_mcp.times import now

pytestmark = pytest.mark.live


@pytest.fixture
async def service(tmp_path, monkeypatch):
    monkeypatch.setenv("SNCF_MCP_CACHE_DIR", str(tmp_path))
    downloader = Downloader(timeout=30)
    yield build_service(downloader)
    await downloader.aclose()


async def test_vraies_donnees(service):
    data = await service._load()
    assert data.warnings == []
    assert len(data.schedule.stations) > 2000
    assert len(data.schedule.trips_by_day[now().date()]) > 1000
    assert data.schedule.last_day > now().date()

    # Le temps réel doit se rattacher à l'horaire, sinon les retards seraient perdus.
    timetable = data.day(now().date())
    live = [r for r in timetable.runs if r.realtime]
    assert live
    assert sum(r.added for r in live) < len(live) / 2
    unknown = {s.station for r in live for s in r.stops} - set(data.schedule.stations)
    assert len(unknown) < 50

    # Numéros uniques par jour : sncf_get_train s'appuie dessus.
    numbers = [r.number for r in timetable.runs]
    assert len(numbers) - len(set(numbers)) < len(numbers) * 0.01

    trip = await service.journeys("Uckange", "Marseille", None, False, 3, 5, False, 3)
    assert trip.journeys
    for journey in trip.journeys:
        for one, two in zip(journey.legs, journey.legs[1:], strict=False):
            assert two.departure > one.arrival
    leg = trip.journeys[0].legs[0]
    details = await service.train(leg.number, leg.scheduled_departure.date().isoformat())
    assert details.found
    assert (await service.disruptions(None, 5, 5)).tracked > 0

    prices = await service.prices("Metz", "Paris", None, "2")
    assert len(prices.warnings) == 1  # rappel : fourchette, pas prix du jour
    assert all(0 < f.lowest_price <= f.highest_price < 1000 for f in prices.fares)
    assert {"TGV INOUI", "OUIGO"} & {f.carrier for f in prices.fares}

    platforms, problem = await service._platforms.get()
    assert problem is None
    known = {(r.number, r.day, s.station) for r in timetable.runs for s in r.stops}
    # Le flux couvre aussi les trains de banlieue, dont les gares sont absentes de nos horaires.
    ours = [key for key in platforms if key[2] in data.schedule.stations]
    assert len(ours) > 1000
    assert sum(key in known for key in ours) > len(ours) * 0.9
    assert "loc%3A114&" in prices.booking_url
    assert "loc%3A4919&" in (await service.prices("Metz", "Paris Est", None, "2")).booking_url
