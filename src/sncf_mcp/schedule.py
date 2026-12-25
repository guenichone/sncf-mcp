"""Horaires théoriques : lecture du GTFS publié chaque jour par la SNCF."""

import csv
import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import NamedTuple

from sncf_mcp.cache import CachedSource
from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError

CHECK_EVERY = 3600.0

_TRIP_KEY = re.compile(r"OCE[A-Z]+(\d+)[A-Z]")


class Call(NamedTuple):
    """Passage théorique. Heures en secondes depuis le début du jour de service."""

    station: str
    arrival: int
    departure: int
    board: bool
    alight: bool


@dataclass(frozen=True, slots=True)
class Trip:
    id: str
    number: str
    mode: str
    line: str
    calls: tuple[Call, ...]


@dataclass(frozen=True, slots=True)
class Station:
    id: str  # code UIC à 8 chiffres
    name: str
    lat: float
    lon: float
    traffic: int  # nombre de passages dans le fichier, pour classer les résultats


@dataclass(frozen=True)
class Schedule:
    version: str
    first_day: date
    last_day: date
    stations: dict[str, Station]
    trips_by_day: dict[date, list[Trip]] = field(repr=False)


def trip_key(trip_id: str) -> str:
    """Partie stable d'un identifiant : 'OCESN88509F1187_F:TER...' -> 'OCESN88509F'."""
    match = _TRIP_KEY.match(trip_id)
    return match.group() if match else trip_id


def trip_number(trip_id: str) -> str:
    match = _TRIP_KEY.match(trip_id)
    return match.group(1) if match else ""


def station_id(stop_id: str) -> str:
    """'StopPoint:OCETrain TER-87191130' et 'StopArea:OCE87191130' -> '87191130'."""
    return stop_id[-8:]


def _mode(stop_id: str) -> str:
    return stop_id.partition(":OCE")[2].rpartition("-")[0]


def _seconds(value: str) -> int:
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def _day(value: str) -> date:
    return date(int(value[:4]), int(value[4:6]), int(value[6:8]))


def parse(content: bytes) -> Schedule:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            return _parse(archive)
    except (zipfile.BadZipFile, KeyError, ValueError, IndexError) as error:
        raise SourceError(f"fichier d'horaires illisible ({type(error).__name__})") from error


def _parse(archive: zipfile.ZipFile) -> Schedule:
    def rows(name: str) -> Iterator[dict[str, str]]:
        with archive.open(name) as raw:
            yield from csv.DictReader(io.TextIOWrapper(raw, "utf-8-sig", newline=""))

    lines = {
        r["route_id"]: r["route_long_name"] or r["route_short_name"] for r in rows("routes.txt")
    }
    calls: dict[str, list[tuple[int, Call]]] = defaultdict(list)
    modes: dict[str, str] = {}
    traffic: dict[str, int] = defaultdict(int)
    for r in rows("stop_times.txt"):
        station = station_id(r["stop_id"])
        traffic[station] += 1
        modes.setdefault(r["trip_id"], _mode(r["stop_id"]))
        call = Call(
            station,
            _seconds(r["arrival_time"]),
            _seconds(r["departure_time"]),
            r["pickup_type"] != "1",
            r["drop_off_type"] != "1",
        )
        calls[r["trip_id"]].append((int(r["stop_sequence"]), call))

    trips_by_service: dict[str, list[Trip]] = defaultdict(list)
    for r in rows("trips.txt"):
        ordered = tuple(c for _, c in sorted(calls.get(r["trip_id"], []), key=lambda x: x[0]))
        if len(ordered) >= 2:
            trips_by_service[r["service_id"]].append(
                Trip(
                    id=r["trip_id"],
                    number=r["trip_headsign"] or trip_number(r["trip_id"]),
                    mode=modes[r["trip_id"]],
                    line=lines.get(r["route_id"], ""),
                    calls=ordered,
                )
            )

    trips_by_day: dict[date, list[Trip]] = defaultdict(list)
    for r in rows("calendar_dates.txt"):
        # La SNCF n'utilise que des ajouts (1). Un retrait (2) n'a rien à retirer ici.
        if r["exception_type"] == "1":
            trips_by_day[_day(r["date"])].extend(trips_by_service.get(r["service_id"], ()))
    if not any(trips_by_day.values()):
        raise ValueError("aucune circulation")

    stations: dict[str, Station] = {}
    for r in rows("stops.txt"):
        uic = station_id(r["stop_id"])
        if uic in traffic:
            stations[uic] = Station(
                uic, r["stop_name"], float(r["stop_lat"]), float(r["stop_lon"]), traffic[uic]
            )
    info = next(rows("feed_info.txt"))
    return Schedule(
        version=info["feed_version"],
        first_day=min(trips_by_day),
        last_day=max(trips_by_day),
        stations=stations,
        trips_by_day=dict(trips_by_day),
    )


class ScheduleStore(CachedSource[Schedule]):
    def __init__(self, downloader: Downloader, url: str, cache_dir: Path) -> None:
        super().__init__(
            downloader,
            url,
            cache_dir / "gtfs.zip",
            parse,
            label="Horaires SNCF",
            check_every=CHECK_EVERY,
            describe=lambda schedule: f"version du {schedule.version}",
        )
