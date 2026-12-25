"""Temps réel : retards, suppressions, trains ajoutés (GTFS-RT) et messages d'information."""

import asyncio
import html
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as gtfs_rt

from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError
from sncf_mcp.schedule import station_id, trip_key

REFRESH_EVERY = 60.0
KEEP_ON_FAILURE = 600.0  # au-delà, une ancienne copie serait trompeuse
STALE_AFTER = 900  # la SNCF annonce une mise à jour toutes les 2 minutes


@dataclass(frozen=True, slots=True)
class StopUpdate:
    station: str
    arrival: int | None  # epoch, retard inclus
    departure: int | None
    arrival_delay: int
    departure_delay: int
    skipped: bool


@dataclass(frozen=True, slots=True)
class TripUpdate:
    trip_id: str
    day: date
    cancelled: bool
    stops: tuple[StopUpdate, ...]


@dataclass(frozen=True, slots=True)
class Alert:
    text: str
    periods: tuple[tuple[int, int], ...]

    def active(self, start: int, end: int) -> bool:
        return not self.periods or any(s <= end and e >= start for s, e in self.periods)


@dataclass(frozen=True)
class Realtime:
    timestamp: int | None = None  # None : aucun temps réel disponible
    updates: tuple[TripUpdate, ...] = ()
    alerts: dict[str, list[Alert]] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


def _message(content: bytes) -> gtfs_rt.FeedMessage:
    message = gtfs_rt.FeedMessage()
    try:
        message.ParseFromString(content)
    except DecodeError as error:
        raise SourceError("flux temps réel illisible") from error
    if not message.header.timestamp:
        raise SourceError("flux temps réel sans horodatage")
    return message


def parse_updates(content: bytes) -> tuple[int, tuple[TripUpdate, ...]]:
    message = _message(content)
    updates = []
    for entity in message.entity:
        if not entity.HasField("trip_update"):
            continue
        trip = entity.trip_update.trip
        day = trip.start_date
        if len(day) != 8 or not day.isdigit():
            continue
        updates.append(
            TripUpdate(
                trip_id=trip.trip_id,
                day=date(int(day[:4]), int(day[4:6]), int(day[6:])),
                cancelled=trip.schedule_relationship == gtfs_rt.TripDescriptor.CANCELED,
                stops=tuple(_stop(s) for s in entity.trip_update.stop_time_update),
            )
        )
    return message.header.timestamp, tuple(updates)


def _stop(update: gtfs_rt.TripUpdate.StopTimeUpdate) -> StopUpdate:
    return StopUpdate(
        station=station_id(update.stop_id),
        arrival=update.arrival.time if update.arrival.HasField("time") else None,
        departure=update.departure.time if update.departure.HasField("time") else None,
        arrival_delay=update.arrival.delay,
        departure_delay=update.departure.delay,
        skipped=update.schedule_relationship == gtfs_rt.TripUpdate.StopTimeUpdate.SKIPPED,
    )


def parse_alerts(content: bytes) -> dict[str, list[Alert]]:
    alerts: dict[str, list[Alert]] = defaultdict(list)
    for entity in _message(content).entity:
        header = _french(entity.alert.header_text)
        description = _french(entity.alert.description_text)
        text = " : ".join(t for t in (header, description) if t)
        if not text:
            continue
        periods = tuple((p.start or 0, p.end or 2**62) for p in entity.alert.active_period)
        alert = Alert(text[:400], periods)
        keys = {trip_key(i.trip.trip_id) for i in entity.alert.informed_entity if i.trip.trip_id}
        for key in keys:
            alerts[key].append(alert)
    return dict(alerts)


def _french(text: gtfs_rt.TranslatedString) -> str:
    options = {t.language.lower()[:2]: t.text for t in text.translation}
    raw = options.get("fr") or next(iter(options.values()), "")
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", raw)).split()).strip(" :.")


class RealtimeStore:
    def __init__(self, downloader: Downloader, updates_url: str, alerts_url: str) -> None:
        self._downloader = downloader
        self._updates_url = updates_url
        self._alerts_url = alerts_url
        self._current = Realtime()
        self._loaded_at = float("-inf")
        self._next_check = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> Realtime:
        async with self._lock:
            if time.monotonic() >= self._next_check:
                self._current = await self._refresh()
                self._next_check = time.monotonic() + REFRESH_EVERY
            return self._current

    async def _refresh(self) -> Realtime:
        updates, alerts = await asyncio.gather(
            self._fetch(self._updates_url), self._fetch(self._alerts_url)
        )
        warnings = []
        try:
            if isinstance(updates, SourceError):
                raise updates
            timestamp, trips = parse_updates(updates)
        except SourceError as error:
            old = self._current
            if old.timestamp and time.monotonic() - self._loaded_at < KEEP_ON_FAILURE:
                return Realtime(old.timestamp, old.updates, old.alerts, (_OLD_COPY,))
            return Realtime(warnings=(NO_REALTIME.format(error),))
        self._loaded_at = time.monotonic()
        if time.time() - timestamp > STALE_AFTER:
            minutes = round((time.time() - timestamp) / 60)
            warnings.append(f"Temps réel figé depuis {minutes} min côté SNCF : retards incertains.")
        messages: dict[str, list[Alert]] = {}
        try:
            if isinstance(alerts, SourceError):
                raise alerts
            messages = parse_alerts(alerts)
        except SourceError:
            warnings.append("Messages d'information indisponibles (les retards restent à jour).")
        return Realtime(timestamp, trips, messages, tuple(warnings))

    async def _fetch(self, url: str) -> bytes | SourceError:
        try:
            found = await self._downloader.get(url)
        except SourceError as error:
            return error
        return found.content if found else b""


NO_REALTIME = (
    "TEMPS RÉEL INDISPONIBLE ({}) : horaires théoriques seulement, "
    "retards et suppressions inconnus."
)
_OLD_COPY = "Temps réel non rafraîchi (source injoignable) : dernière copie utilisée."
