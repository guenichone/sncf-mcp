from collections.abc import AsyncIterator, Iterator

import pytest

from sncf_mcp.booking import vendor_store
from sncf_mcp.cards import card_store
from sncf_mcp.download import Downloader
from sncf_mcp.platforms import PlatformStore
from sncf_mcp.prices import fare_store
from sncf_mcp.realtime import RealtimeStore
from sncf_mcp.schedule import ScheduleStore
from sncf_mcp.service import TrainService
from tests.fake_sncf import FakeSncf, noon, serve


@pytest.fixture
def sncf() -> Iterator[FakeSncf]:
    with serve(FakeSncf()) as fake:
        yield fake


@pytest.fixture
async def downloader() -> AsyncIterator[Downloader]:
    client = Downloader(timeout=1, backoff=0.01)
    yield client
    await client.aclose()


@pytest.fixture
def schedules(sncf, downloader, tmp_path) -> ScheduleStore:
    return ScheduleStore(downloader, f"{sncf.url}/gtfs", tmp_path)


@pytest.fixture
def realtimes(sncf, downloader) -> RealtimeStore:
    return RealtimeStore(downloader, f"{sncf.url}/updates", f"{sncf.url}/alerts")


@pytest.fixture
def service(sncf, downloader, tmp_path, schedules, realtimes) -> TrainService:
    """Service complet, comme si on était le 25/12/2026 à 11h42."""
    fares = [
        fare_store(downloader, f"{sncf.url}/{name}", tmp_path / f"{name}.csv")
        for name in ("tgv_fares", "intercites_fares")
    ]
    platforms = PlatformStore(downloader, f"{sncf.url}/platforms")
    vendors = vendor_store(downloader, f"{sncf.url}/vendor_ids", tmp_path / "gares.csv")
    cards = card_store(downloader, f"{sncf.url}/cards", tmp_path / "cartes.toml")
    return TrainService(schedules, realtimes, fares, platforms, vendors, cards, clock=noon)
