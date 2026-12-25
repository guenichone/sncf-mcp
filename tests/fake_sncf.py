"""Fausses sources SNCF : un petit GTFS et des flux temps réel, servis en vrai HTTP.

Les formats reproduisent ceux observés dans les vrais fichiers (identifiants, arrêts
supprimés, trains ajoutés avec un identifiant raccourci...).
"""

import io
import socket
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

import uvicorn
from google.transit import gtfs_realtime_pb2 as rt
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from sncf_mcp.times import PARIS, service_day_start

DAY = date(2026, 12, 25)

NANCY, METZ, UCKANGE, LUX = "87141002", "87192039", "87191130", "82001000"
PARIS_EST, PARIS_LYON, LYON = "87113001", "87686006", "87723197"

STATIONS = {
    NANCY: ("Nancy", 48.6898, 6.1745),
    METZ: ("Metz", 49.1097, 6.1772),
    "87192070": ("Metz Nord", 49.1330, 6.1650),
    UCKANGE: ("Uckange", 49.3034, 6.1566),
    LUX: ("Luxembourg", 49.6000, 6.1342),
    PARIS_EST: ("Paris Est", 48.8768, 2.3592),
    PARIS_LYON: ("Paris Gare de Lyon", 48.8443, 2.3743),
    LYON: ("Lyon Part Dieu", 45.7605, 4.8596),
    "87286005": ("Lille Flandres", 50.6363, 3.0702),
    "87223263": ("Lille Europe", 50.6390, 3.0757),
    "87000001": ("Saint-Louis", 47.5900, 7.5550),
    "87000002": ("Saint-Malo", 48.6470, -2.0040),
}

# (numéro, mode, [(gare, arrivée, départ)])
TRAINS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    (
        "88509",
        "Train TER",
        [
            (NANCY, "11:50", "11:50"),
            (METZ, "12:28", "12:33"),
            (UCKANGE, "12:50", "12:51"),
            (LUX, "13:20", "13:20"),
        ],
    ),
    (
        "88511",
        "Train TER",
        [
            (NANCY, "12:50", "12:50"),
            (METZ, "13:28", "13:33"),
            (UCKANGE, "13:50", "13:51"),
            (LUX, "14:20", "14:20"),
        ],
    ),
    ("88734", "Train TER", [(METZ, "11:44", "11:44"), (UCKANGE, "12:07", "12:07")]),
    ("2650", "TGV INOUI", [(PARIS_EST, "10:40", "10:40"), (METZ, "12:05", "12:05")]),
    ("2651", "TGV INOUI", [(METZ, "13:00", "13:00"), (PARIS_EST, "14:25", "14:25")]),
    ("6601", "TGV INOUI", [(PARIS_LYON, "15:00", "15:00"), (LYON, "17:00", "17:00")]),
    ("6603", "TGV INOUI", [(PARIS_LYON, "16:00", "16:00"), (LYON, "18:00", "18:00")]),
    ("35001", "Car TER", [(METZ, "12:40", "12:40"), (UCKANGE, "13:30", "13:30")]),
    (
        "5781",
        "INTERCITES de nuit",
        [(LUX, "23:30", "23:30"), (METZ, "24:40", "24:45"), (NANCY, "25:30", "25:30")],
    ),
    ("7001", "TGV INOUI", [("87286005", "09:00", "09:00"), ("87000001", "14:00", "14:00")]),
    ("7002", "TGV INOUI", [("87223263", "09:30", "09:30"), ("87000002", "14:30", "14:30")]),
]


def trip_id(number: str, mode: str = "TER") -> str:
    return f"OCESN{number}F1187_F:{mode}:FR:Line::X::1:2:3:1200:20270530"


TGV_FARES = (
    "transporteur;gare_origine;gare_origine_code_uic;gare_destination;gare_destination_code_uic;"
    "classe;profil_tarifaire;prix_minimum;prix_maximum\r\n"
    f"TGV INOUI;METZ VILLE;{METZ};PARIS EST;{PARIS_EST};1;Tarif Normal;24.5;152.0\r\n"
    f"TGV INOUI;METZ VILLE;{METZ};PARIS EST;{PARIS_EST};2;Tarif Avantage;14.3;63.0\r\n"
    f"TGV INOUI;METZ VILLE;{METZ};PARIS EST;{PARIS_EST};2;Tarif Normal;20.5;90.0\r\n"
    f"OUIGO;METZ VILLE;{METZ};PARIS EST;{PARIS_EST};2;Tarif Normal;16.0;85.0\r\n"
).encode("utf-8-sig")
INTERCITES_FARES = (
    "transporteur;origine;origine_uic8;destination;destination_uic8;classe;profil_tarifaire;"
    "type_place;prix_min;prix_max\r\n"
    f"Intercités;NANCY;{NANCY};LYON;{LYON};2;Tarif Normal;assise;15.0;45.5\r\n"
).encode("utf-8-sig")


VENDOR_IDS = (
    "id;uic;uic8_sncf;is_suggestable\n"
    f"815;8719113;{UCKANGE};t\n2312;8714100;{NANCY};t\n114;8719203;{METZ};t\n"
    f"4919;8711300;{PARIS_EST};t\n4676;8772319;{LYON};t\n8604;8200100;;t\n9;8768600;;f\n"
).encode()


def _csv(header: str, rows: list[str]) -> str:
    return "\r\n".join([header, *rows, ""])


def gtfs(days: list[date] | None = None, trains: Any = None, version: str = "v1") -> bytes:
    days = days or [DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)]
    trains = TRAINS if trains is None else trains
    stops, times, trips = [], [], []
    for uic, (name, lat, lon) in STATIONS.items():
        stops.append(f"StopArea:OCE{uic},{name},,{lat},{lon},,,1,")
    for number, mode, calls in trains:
        trips.append(f"R1,000001,{trip_id(number)},{number},0,1,")
        for i, (uic, arrival, departure) in enumerate(calls):
            last = i == len(calls) - 1
            times.append(
                f"{trip_id(number)},{arrival}:00,{departure}:00,StopPoint:OCE{mode}-{uic},{i},,"
                f"{int(last)},{int(i == 0)},"
            )
    files = {
        "routes.txt": _csv(
            "route_id,agency_id,route_short_name,route_long_name,route_desc,route_type",
            ["R1,1187,L1,Nancy - Luxembourg,,2"],
        ),
        "stops.txt": _csv(
            "stop_id,stop_name,stop_desc,stop_lat,stop_lon,zone_id,stop_url,location_type,"
            "parent_station",
            stops,
        ),
        "stop_times.txt": _csv(
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,"
            "pickup_type,drop_off_type,shape_dist_traveled",
            times,
        ),
        "trips.txt": _csv(
            "route_id,service_id,trip_id,trip_headsign,direction_id,block_id,shape_id", trips
        ),
        "calendar_dates.txt": _csv(
            "service_id,date,exception_type", [f"000001,{d:%Y%m%d},1" for d in days]
        ),
        "feed_info.txt": _csv(
            "feed_id,feed_publisher_name,feed_publisher_url,feed_lang,feed_version",
            [f"0,SNCF,http://www.sncf.com,fr,{version}"],
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, "\ufeff" + content)
    return buffer.getvalue()


def epoch(clock: str, day: date = DAY) -> int:
    hours, minutes = clock.split(":")
    return service_day_start(day) + int(hours) * 3600 + int(minutes) * 60


def feed(age: int = 0) -> rt.FeedMessage:
    message = rt.FeedMessage()
    message.header.gtfs_realtime_version = "1.0"
    message.header.timestamp = int(time.time()) - age
    return message


def add_update(
    message: rt.FeedMessage,
    number: str,
    stops: list[tuple[str, str | None, str | None, int, bool]] | None = None,
    *,
    cancelled: bool = False,
    short: bool = False,
    day: date = DAY,
) -> None:
    """`stops` : (gare, arrivée prévue, départ prévu, retard en minutes, supprimé)."""
    entity = message.entity.add(id=number)
    trip = entity.trip_update.trip
    trip.trip_id = f"OCESN{number}F" if short else trip_id(number)
    trip.start_date = f"{day:%Y%m%d}"
    if cancelled:
        trip.schedule_relationship = rt.TripDescriptor.CANCELED
    elif short:
        trip.schedule_relationship = rt.TripDescriptor.ADDED
    for uic, arrival, departure, late, skipped in stops or []:
        update = entity.trip_update.stop_time_update.add(stop_id=f"StopArea:OCE{uic}")
        for event, clock in ((update.arrival, arrival), (update.departure, departure)):
            if clock:
                event.time = epoch(clock, day) + late * 60
                event.delay = late * 60
        if skipped or cancelled:
            update.schedule_relationship = rt.TripUpdate.StopTimeUpdate.SKIPPED


def late(number: str, minutes: int) -> list[tuple[str, str | None, str | None, int, bool]]:
    """Tous les arrêts d'un train de TRAINS avec le même retard."""
    calls = next(c for n, _, c in TRAINS if n == number)
    return [
        (uic, a if i else None, d if i < len(calls) - 1 else None, minutes, False)
        for i, (uic, a, d) in enumerate(calls)
    ]


def add_alert(
    message: rt.FeedMessage, number: str, text: str, start: int = 0, end: int = 0
) -> None:
    alert = message.entity.add(id=f"alert-{number}-{text[:5]}").alert
    if start or end:
        alert.active_period.add(start=start, end=end)
    alert.informed_entity.add().trip.trip_id = f"OCESN{number}F"
    alert.header_text.translation.add(text="English text", language="en")
    alert.header_text.translation.add(text=text, language="fr")


def siri(
    calls: list[tuple[str, str, str | None, str | None]] | None = None,
    age: int = 0,
    day: date = DAY,
) -> bytes:
    """`calls` : (numéro, gare, voie d'arrivée, voie de départ)."""
    stamp = datetime.fromtimestamp(time.time() - age, PARIS).isoformat()
    journeys = ""
    for number, uic, arrival, departure in calls or []:
        platforms = "".join(
            f"<{side}PlatformName>{name}</{side}PlatformName>"
            for side, name in (("Arrival", arrival), ("Departure", departure))
            if name
        )
        journeys += (
            "<EstimatedVehicleJourney><FramedVehicleJourneyRef>"
            f"<DataFrameRef>{day}</DataFrameRef></FramedVehicleJourneyRef>"
            f"<TrainNumbers><TrainNumberRef>{number}</TrainNumberRef></TrainNumbers>"
            "<EstimatedCalls><EstimatedCall>"
            f"<StopPointRef>FR:ScheduledStopPoint::{uic}</StopPointRef>{platforms}"
            "</EstimatedCall></EstimatedCalls></EstimatedVehicleJourney>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Siri xmlns="http://www.siri.org.uk/siri">'
        f"<ServiceDelivery><ResponseTimestamp>{stamp}</ResponseTimestamp>{journeys}"
        "</ServiceDelivery></Siri>"
    ).encode()


class FakeSncf:
    """Sources modifiables pendant un test. Un code HTTP peut remplacer un contenu."""

    def __init__(self) -> None:
        self.url = ""
        self.gtfs: bytes | int = gtfs()
        self.updates: rt.FeedMessage | bytes | int = feed()
        self.alerts: rt.FeedMessage | bytes | int = feed()
        self.platforms: bytes | int = siri()
        self.vendor_ids: bytes | int = VENDOR_IDS
        self.cards: bytes | int = 404
        self.tgv_fares: bytes | int = TGV_FARES
        self.intercites_fares: bytes | int = INTERCITES_FARES
        self.requests: list[tuple[str, int]] = []

    async def handle(self, request: Request) -> Response:
        name = request.path_params["name"]
        value = getattr(self, name)
        response = self._respond(value, request)
        self.requests.append((name, response.status_code))
        return response

    @staticmethod
    def _respond(value: Any, request: Request) -> Response:
        if isinstance(value, int):
            return Response(status_code=value)
        content = value if isinstance(value, bytes) else value.SerializeToString()
        etag = f'"{hash(content)}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304)
        return Response(content, headers={"ETag": etag})

    def count(self, name: str, status: int = 200) -> int:
        return self.requests.count((name, status))


@contextmanager
def serve(fake: FakeSncf) -> Iterator[FakeSncf]:
    app = Starlette(routes=[Route("/{name}", fake.handle)])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        fake.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started:
            assert time.monotonic() < deadline, "le faux serveur n'a pas démarré"
            time.sleep(0.01)
        yield fake
        server.should_exit = True
        thread.join(5)


def noon() -> datetime:
    return datetime(2026, 12, 25, 11, 42, tzinfo=PARIS)
