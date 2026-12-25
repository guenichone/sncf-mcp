"""Voies annoncées, lues dans le flux SIRI Lite de la SNCF."""

import asyncio
import re
import time
from datetime import date, datetime
from typing import NamedTuple
from xml.etree import ElementTree

from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError

NS = "{http://www.siri.org.uk/siri}"
REFRESH_EVERY = 60.0
STALE_AFTER = 900  # une voie périmée enverrait le voyageur au mauvais endroit
UNAVAILABLE = "Voies indisponibles pour le moment : fiez-vous aux écrans en gare."


class Platform(NamedTuple):
    arrival: str | None
    departure: str | None


# (numéro du train, jour de départ, gare)
Platforms = dict[tuple[str, date, str], Platform]


def parse(content: bytes) -> tuple[float, Platforms]:
    try:
        root = ElementTree.fromstring(content)
        stamp = datetime.fromisoformat(root.findtext(f".//{NS}ResponseTimestamp") or "")
        return stamp.timestamp(), _parse(root)
    except (ElementTree.ParseError, ValueError) as error:
        raise SourceError("flux des voies illisible") from error


def _parse(root: ElementTree.Element) -> Platforms:
    found: Platforms = {}
    for journey in root.iter(f"{NS}EstimatedVehicleJourney"):
        number = journey.findtext(f"{NS}TrainNumbers/{NS}TrainNumberRef")
        day = journey.findtext(f"{NS}FramedVehicleJourneyRef/{NS}DataFrameRef")
        if not number or not day:
            continue
        service_day = date.fromisoformat(day)
        for tag in ("RecordedCall", "EstimatedCall"):
            for call in journey.iter(f"{NS}{tag}"):
                station = re.search(r"\d{8}", call.findtext(f"{NS}StopPointRef") or "")
                platform = Platform(
                    call.findtext(f"{NS}ArrivalPlatformName") or None,
                    call.findtext(f"{NS}DeparturePlatformName") or None,
                )
                if station and any(platform):
                    found[number, service_day, station.group()] = platform
    return found


class PlatformStore:
    """Sans copie de secours : mieux vaut aucune voie qu'une voie fausse."""

    def __init__(self, downloader: Downloader, url: str) -> None:
        self._downloader = downloader
        self._url = url
        self._current: tuple[Platforms, str | None] = ({}, None)
        self._next_check = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> tuple[Platforms, str | None]:
        async with self._lock:
            if time.monotonic() >= self._next_check:
                self._current = await self._refresh()
                self._next_check = time.monotonic() + REFRESH_EVERY
            return self._current

    async def _refresh(self) -> tuple[Platforms, str | None]:
        try:
            found = await self._downloader.get(self._url)
            stamp, platforms = await asyncio.to_thread(parse, found.content if found else b"")
        except SourceError:
            return {}, UNAVAILABLE
        return ({}, UNAVAILABLE) if time.time() - stamp > STALE_AFTER else (platforms, None)
