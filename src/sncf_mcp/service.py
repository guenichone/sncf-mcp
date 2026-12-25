"""Réponses aux questions : tableaux de gare, itinéraires, détail d'un train."""

import asyncio
import gc
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from sncf_mcp import cards as card_file
from sncf_mcp import routing, times
from sncf_mcp.booking import VendorIds, booking_url
from sncf_mcp.cache import CachedSource
from sncf_mcp.errors import SncfError, SourceError
from sncf_mcp.models import (
    Board,
    BoardTrain,
    Card,
    CardList,
    Connection,
    Destination,
    Destinations,
    DirectTrain,
    DisruptedTrain,
    Disruptions,
    FareRange,
    Journey,
    JourneyList,
    Leg,
    MeetingPoint,
    MeetingPoints,
    Prices,
    StationInfo,
    StationList,
    Status,
    Timetable,
    TrainDetails,
    TrainStop,
    Verdict,
)
from sncf_mcp.platforms import Platforms, PlatformStore
from sncf_mcp.prices import Fares
from sncf_mcp.realtime import Realtime, RealtimeStore
from sncf_mcp.schedule import Schedule, ScheduleStore
from sncf_mcp.stations import Place, StationIndex, normalize
from sncf_mcp.timetable import DayTimetable, Run, Stop, build_day

Direction = Literal["departures", "arrivals"]

DAY = 24 * 3600
SHORT_CHANGE = 10  # minutes
DAYS_IN_MEMORY = 6
PLATFORM_WINDOW = 6 * 3600  # au-delà, aucune voie n'est annoncée


@contextmanager
def _without_gc() -> Iterator[None]:
    """Les horaires sont des millions d'objets sans cycles : les réexaminer coûte des secondes."""
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@dataclass
class Data:
    """Photo cohérente des données, utilisée du début à la fin d'une réponse."""

    schedule: Schedule
    realtime: Realtime
    index: StationIndex
    walks: routing.Footpaths
    warnings: list[str]
    days: "OrderedDict[date, DayTimetable]"
    platforms: Platforms = field(default_factory=dict)

    def platform(self, run: Run, station: str, leaving: bool) -> str | None:
        found = self.platforms.get((run.number, run.day, station))
        if not found:
            return None
        return found.departure or found.arrival if leaving else found.arrival or found.departure

    def day(self, day: date) -> DayTimetable:
        if day not in self.days:
            with _without_gc():
                self.days[day] = build_day(self.schedule, self.realtime, day)
            gc.freeze()  # conservés longtemps : à ignorer lors des prochains passages
            while len(self.days) > DAYS_IN_MEMORY:
                self.days.popitem(last=False)
        self.days.move_to_end(day)
        return self.days[day]

    def name(self, station: str) -> str:
        found = self.schedule.stations.get(station)
        return found.name if found else f"gare {station}"

    def messages(self, run: Run) -> list[str]:
        start, end = run.stops[0].departure, run.stops[-1].arrival
        texts = [a.text for a in self.realtime.alerts.get(run.key, ()) if a.active(start, end)]
        if run.served:
            skipped = _skipped_only(run)
            if skipped:
                names = ", ".join(self.name(s) for s in skipped)
                texts.insert(0, f"Arrêts supprimés : {names}")
        return list(dict.fromkeys(texts))


class TrainService:
    def __init__(
        self,
        schedules: ScheduleStore,
        realtime: RealtimeStore,
        fares: Sequence[CachedSource[Fares]] = (),
        platforms: PlatformStore | None = None,
        vendors: CachedSource[VendorIds] | None = None,
        cards: CachedSource[list[Card]] | None = None,
        clock: Callable[[], datetime] = times.now,
    ) -> None:
        self._schedules = schedules
        self._realtime = realtime
        self._fares = fares
        self._platforms = platforms
        self._vendors = vendors
        self._cards = cards
        self._clock = clock
        self._data: Data | None = None

    async def warm_up(self) -> None:
        """Charge les horaires en avance pour que la première question soit rapide."""
        try:
            data = await self._load()
            await self._vendor_ids()
            now = int(self._clock().timestamp())
            for day in _days(now, now + DAY):
                await asyncio.to_thread(data.day, day)
        except SncfError:
            return  # L'erreur sera donnée à la première question.

    async def _load(self) -> Data:
        (schedule, problem), realtime = await asyncio.gather(
            self._schedules.get(), self._realtime.get()
        )
        warnings = [w for w in (problem, *realtime.warnings) if w]
        old = self._data
        if old and old.schedule is schedule and old.realtime is realtime:
            old.warnings = warnings
            return old
        same = old if old and old.schedule is schedule else None
        if same is None:
            gc.freeze()
        index = same.index if same else StationIndex(schedule.stations)
        walks = (
            same.walks if same else await asyncio.to_thread(routing.footpaths, schedule.stations)
        )
        # Seuls les jours touchés par le temps réel (ancien ou nouveau) sont à recalculer.
        changed = {u.day for r in (realtime, old.realtime if old else realtime) for u in r.updates}
        days = OrderedDict((d, t) for d, t in same.days.items() if d not in changed) if same else {}
        self._data = Data(schedule, realtime, index, walks, warnings, OrderedDict(days))
        return self._data

    async def _vendor_ids(self) -> tuple[VendorIds, list[str]]:
        """Le lien d'achat est un plus : sa panne ne doit jamais bloquer une réponse."""
        if self._vendors is None:
            return {}, []
        try:
            return (await self._vendors.get())[0], []
        except SourceError:
            return {}, ["Liens d'achat indisponibles pour le moment."]

    async def _card_list(self) -> list[Card]:
        if self._cards:
            try:
                return (await self._cards.get())[0]
            except SourceError:
                pass  # La copie livrée suffit.
        return card_file.bundled()

    async def discount_cards(
        self, age: int | None, region: str | None, query: str | None
    ) -> CardList:
        known = await self._card_list()
        found = card_file.select(known, age=age, region=region, query=query)
        today = self._clock().date()
        warnings = ["Fiches tenues à la main : vérifiez sur `url` avant d'acheter une carte."]
        old = [c.name for c in found if card_file.is_old(c, today)]
        if old:
            warnings.append(f"Fiches de plus de 6 mois, à vérifier : {', '.join(old)}.")
        regions = sorted({c.region for c in known} - {card_file.NATIONAL})
        if region and not any(
            c.region != card_file.NATIONAL for c in card_file.select(known, region=region)
        ):
            warnings.append(
                f"Aucune carte régionale pour « {region} ». Régions connues : {', '.join(regions)}."
            )
        if not found:
            warnings.append("Aucune carte connue pour ces critères.")
        return CardList(cards=found, warnings=warnings)

    async def _card_notes(self, names: list[str] | None) -> list[str]:
        if not names:
            return []
        notes = [
            f"À faire sur la page d'achat : ajouter « {', '.join(names)} » dans les cartes de "
            "réduction, car le lien ne peut pas la transmettre. Sans cela, le prix affiché est "
            "plein."
        ]
        known = await self._card_list()
        for name in names:
            card = card_file.find(known, name)
            if card is None:
                notes.append(
                    f"Carte « {name} » inconnue ou imprécise : voir sncf_list_discount_cards."
                )
                continue
            facts = (
                ("Réduction", card.discount),
                ("Trains", card.trains),
                ("Conditions", card.conditions),
            )
            rules = " ".join(f"{label} : {text.rstrip('.')}." for label, text in facts if text)
            notes.append(f"{card.name}. {rules} ({card.url})")
        return notes

    async def _load_platforms(self, data: Data, moment: datetime) -> None:
        """Le flux des voies est lourd : il n'est lu que pour une question proche de maintenant."""
        distance = abs(moment.timestamp() - self._clock().timestamp())
        if self._platforms is None or distance > PLATFORM_WINDOW:
            return
        data.platforms, problem = await self._platforms.get()
        if problem and problem not in data.warnings:
            data.warnings.append(problem)

    def _moment(self, value: str | None, data: Data) -> datetime:
        moment = times.parse_input(value) if value is not None else self._clock()
        _check_day(moment.date(), data.schedule)
        return moment

    # --- Gares ------------------------------------------------------------

    async def search_stations(self, query: str, limit: int) -> StationList:
        data = await self._load()
        found = data.index.search(query, limit)
        return StationList(stations=[StationInfo(id=s.id, name=s.name) for s in found])

    # --- Tableaux de gare -------------------------------------------------

    async def board(self, station: str, direction: Direction, at: str | None, limit: int) -> Board:
        data = await self._load()
        start = self._moment(at, data)
        place = data.index.resolve(station)
        await self._load_platforms(data, start)
        trains, more = await asyncio.to_thread(_board, data, place, direction, start, limit)
        warnings = list(data.warnings)
        if not trains:
            warnings.append("Aucun train dans les 24 heures suivantes.")
        return Board(
            place=_label(place),
            direction=direction,
            from_time=start,
            trains=trains,
            has_more=more,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=warnings,
        )

    # --- Itinéraires ------------------------------------------------------

    async def journeys(
        self,
        origin: str,
        destination: str,
        at: str | None,
        arrive_by: bool,
        max_transfers: int,
        min_change_minutes: int,
        trains_only: bool,
        limit: int,
        ages: list[int] | None = None,
        discount_cards: list[str] | None = None,
    ) -> JourneyList:
        data = await self._load()
        moment = self._moment(at, data)
        start, end = data.index.resolve(origin), data.index.resolve(destination)
        if start.ids & end.ids:
            raise SncfError("Le départ et l'arrivée désignent la même gare.")
        await self._load_platforms(data, moment)
        vendor_ids, problems = await self._vendor_ids()
        when = int(moment.timestamp())
        earliest, latest = (when - DAY, when) if arrive_by else (when, when + DAY + DAY // 2)

        def compute() -> tuple[list[Journey], list[str], bool]:
            runs = [
                run
                for day in _days(earliest, latest)
                for run in data.day(day).runs
                if not (trains_only and run.mode.startswith("Car"))
            ]
            with _without_gc():
                paths = routing.search(
                    runs,
                    start.ids,
                    end.ids,
                    earliest=earliest,
                    latest=latest,
                    max_transfers=max_transfers,
                    min_change=min_change_minutes * 60,
                    walks=data.walks,
                )
            chosen = paths[-limit:] if arrive_by else paths[:limit]
            found = [_journey(data, path, vendor_ids, ages) for path in chosen]
            until = int(found[-1].departure.timestamp()) if found else when + DAY
            since = int(found[0].departure.timestamp()) if found and arrive_by else earliest
            # Rien trouvé : est-ce le nombre de changements, ou l'offre elle-même ?
            reachable = not found and bool(
                end.ids
                & routing.earliest_arrivals(
                    runs, start.ids, earliest, latest, min_change_minutes * 60, data.walks
                ).keys()
            )
            cancelled = _cancelled_direct(data, runs, start, end, since, until)
            return found, cancelled, reachable

        found, cancelled, reachable = await asyncio.to_thread(compute)
        warnings = [*data.warnings, *cancelled, *problems, *await self._card_notes(discount_cards)]
        if not found:
            hours = (latest - earliest) // 3600
            warnings.append(
                f"Aucun trajet avec {max_transfers} correspondance(s) au plus, mais il en existe "
                "avec davantage : augmentez max_transfers."
                if reachable
                else f"Aucun trajet sur ces {hours} heures dans les horaires publiés par la SNCF "
                "(gare peu desservie, travaux ou dernier train passé) : essayez une autre date."
            )
        return JourneyList(
            origin=_label(start),
            destination=_label(end),
            journeys=found,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=warnings,
        )

    # --- Détail d'un train --------------------------------------------------

    async def train(self, number: str, day: str | None) -> TrainDetails:
        data = await self._load()
        wanted = self._day(day, data)
        if abs((wanted - self._clock().date()).days) <= 1:
            await self._load_platforms(data, self._clock())
        timetable = await asyncio.to_thread(data.day, wanted)
        run = next((r for r in timetable.runs if r.number == number), None)
        warnings = list(data.warnings)
        if run is None:
            # « Le train de 0 h 29 » est parti la veille au sens des horaires.
            start = int(
                datetime(wanted.year, wanted.month, wanted.day, tzinfo=times.PARIS).timestamp()
            )
            eve = await asyncio.to_thread(data.day, wanted - timedelta(days=1))
            run = next(
                (r for r in eve.runs if r.number == number and r.stops[-1].arrival >= start), None
            )
            if run:
                warnings.append("Ce train est parti la veille au soir.")
        if run is None:
            warnings.append(f"Aucun train n° {number} au départ le {wanted.isoformat()}.")
        details = TrainDetails(
            number=number,
            date=wanted,
            found=run is not None,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=warnings,
        )
        if run:
            _fill(details, data, run)
        return details

    # --- Fiche horaire ------------------------------------------------------

    async def timetable(
        self, origin: str, destination: str, day: str | None, trains_only: bool
    ) -> Timetable:
        data = await self._load()
        wanted = self._day(day, data)
        start, end = data.index.resolve(origin), data.index.resolve(destination)
        if start.ids & end.ids:
            raise SncfError("Le départ et l'arrivée désignent la même gare.")
        trains = await asyncio.to_thread(_direct, data, start, end, wanted, trains_only)
        running = [t for t in trains if t.status != "cancelled"]
        warnings = list(data.warnings)
        if not trains:
            warnings.append("Aucun train direct ce jour-là : essayez sncf_plan_journey.")
        return Timetable(
            origin=_label(start),
            destination=_label(end),
            date=wanted,
            first=running[0].departure if running else None,
            last=running[-1].departure if running else None,
            fastest_minutes=min((t.duration_minutes for t in running), default=None),
            trains=trains,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=warnings,
        )

    # --- Prix -----------------------------------------------------------------

    async def prices(
        self,
        origin: str,
        destination: str,
        at: str | None,
        travel_class: str | None,
        ages: list[int] | None = None,
        discount_cards: list[str] | None = None,
    ) -> Prices:
        data = await self._load()
        moment = self._moment(at, data)
        start, end = data.index.resolve(origin), data.index.resolve(destination)
        if start.ids & end.ids:
            raise SncfError("Le départ et l'arrivée désignent la même gare.")
        rows = []
        warnings = []
        results = await asyncio.gather(*(s.get() for s in self._fares), return_exceptions=True)
        for result in results:
            if isinstance(result, SourceError):
                warnings.append(str(result))
                continue
            if isinstance(result, BaseException):
                raise result
            fares, problem = result
            warnings += [problem] if problem else []
            rows += [
                FareRange(from_station=a.name, to_station=b.name, **fare._asdict())
                for a in start.stations
                for b in end.stations
                for fare in fares.get((a.id, b.id), ())
                if travel_class in (None, fare.travel_class)
            ]
        published = bool(rows)
        # Profils lus dans le fichier SNCF : « Carte Avantage Jeune » -> « Tarif Avantage ».
        wanted = {w for card in discount_cards or [] for w in _card_words(card)}
        rows = [r for r in rows if r.profile == "Tarif Normal" or wanted & _card_words(r.profile)]
        rows.sort(
            key=lambda r: (r.profile == "Tarif Normal", r.travel_class != "2", r.lowest_price)
        )
        if not published:
            warnings.append(
                "Pas de prix publié pour ce trajet (les TER n'y figurent pas) : voir booking_url."
            )
        elif wanted and all(r.profile == "Tarif Normal" for r in rows):
            warnings.append("Aucun tarif réduit publié pour cette carte : prix sans réduction.")
        if rows:
            warnings.append(
                "Fourchette de l'année, pas le prix de ce train : le plancher est rarement "
                "disponible. Le vrai prix est sur booking_url."
            )
        vendor_ids, problems = await self._vendor_ids()
        warnings += [*problems, *await self._card_notes(discount_cards)]
        return Prices(
            origin=_label(start),
            destination=_label(end),
            fares=rows,
            booking_url=booking_url(
                vendor_ids, start.stations[0].id, end.stations[0].id, moment, ages
            ),
            warnings=warnings,
        )

    # --- Correspondance -----------------------------------------------------

    async def connection(
        self,
        first: str,
        second: str,
        station: str,
        day: str | None,
        min_change_minutes: int,
        final_destination: str | None,
    ) -> Connection:
        data = await self._load()
        wanted = self._day(day, data)
        place = data.index.resolve(station)
        end = data.index.resolve(final_destination) if final_destination else None
        if abs((wanted - self._clock().date()).days) <= 1:
            await self._load_platforms(data, self._clock())
        inbound = _find(data, first, wanted)
        arriving = next((s for s in inbound.stops[1:] if s.station in place.ids), None)
        if arriving is None:
            raise SncfError(f"Le train {first} ne passe pas par {_label(place)} ce jour-là.")
        # Le second train peut partir le lendemain (nuit) : on prend le premier qui convient.
        options = [
            (run, stop)
            for d in (wanted, wanted + timedelta(days=1))
            for run in data.day(d).runs
            if run.number == second
            for stop in run.stops[:-1]
            if stop.station in place.ids and stop.planned_departure >= arriving.planned_arrival
        ]
        if not options:
            raise SncfError(
                f"Le train {second} ne part pas de {_label(place)} après l'arrivée du {first}."
            )
        outbound, leaving = min(options, key=lambda o: o[1].planned_departure)
        walk = dict(data.walks.get(arriving.station, ())).get(leaving.station, 0)
        needed = max(min_change_minutes, -(-walk // 60))
        margin = _minutes(leaving.departure, arriving.arrival)
        verdict: Verdict
        if arriving.skipped or leaving.skipped:
            verdict, margin_shown = "cancelled", None
        else:
            margin_shown = margin
            verdict = "missed" if margin < needed else "tight" if margin < needed + 5 else "ok"
        alternatives: list[Journey] = []
        if end and verdict != "ok" and not arriving.skipped:
            found = await self.journeys(
                arriving.station,
                final_destination or "",
                times.to_local(arriving.arrival).isoformat(),
                False,
                3,
                min_change_minutes,
                False,
                3,
            )
            ready = arriving.arrival + min_change_minutes * 60
            alternatives = [j for j in found.journeys if int(j.departure.timestamp()) >= ready]
        return Connection(
            station=data.name(leaving.station),
            verdict=verdict,
            margin_minutes=margin_shown,
            planned_margin_minutes=_minutes(leaving.planned_departure, arriving.planned_arrival),
            needed_minutes=needed,
            arrival=times.to_local(arriving.arrival),
            departure=times.to_local(leaving.departure),
            arrival_platform=(
                None if arriving.skipped else data.platform(inbound, arriving.station, False)
            ),
            departure_platform=(
                None if leaving.skipped else data.platform(outbound, leaving.station, True)
            ),
            first_status=_status(
                inbound, _minutes(arriving.arrival, arriving.planned_arrival), arriving.skipped
            ),
            second_status=_status(
                outbound, _minutes(leaving.departure, leaving.planned_departure), leaving.skipped
            ),
            alternatives=alternatives,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=list(data.warnings),
        )

    # --- Perturbations --------------------------------------------------------

    async def disruptions(self, station: str | None, min_delay: int, limit: int) -> Disruptions:
        data = await self._load()
        place = data.index.resolve(station) if station else None
        now = int(self._clock().timestamp())
        runs = [
            run
            for day in _days(now, now)
            for run in (await asyncio.to_thread(data.day, day)).runs
            if run.realtime
            and run.stops[-1].arrival >= now
            and (place is None or any(s.station in place.ids for s in run.stops))
        ]
        rows = []
        for run in runs:
            delay = max((_minutes(s.arrival, s.planned_arrival) for s in run.served), default=0)
            skipped = _skipped_only(run) if run.served else []
            if not run.cancelled and not skipped and delay < min_delay:
                continue
            first, last = _ends(run)
            rows.append(
                DisruptedTrain(
                    number=run.number,
                    mode=run.mode,
                    line=run.line,
                    origin=data.name(first),
                    destination=data.name(last),
                    departure=times.to_local(run.stops[0].planned_departure),
                    status=_status(run, delay, run.cancelled),
                    delay_minutes=delay,
                    skipped_stations=[data.name(s) for s in skipped],
                    messages=data.messages(run)[:3],
                )
            )
        rows.sort(key=lambda r: (r.status != "cancelled", -r.delay_minutes, r.departure))
        return Disruptions(
            place=_label(place) if place else "France entière",
            tracked=len(runs),
            cancelled=sum(r.status == "cancelled" for r in rows),
            delayed=sum(r.delay_minutes >= min_delay for r in rows),
            trains=rows[:limit],
            has_more=len(rows) > limit,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=list(data.warnings),
        )

    # --- Idées de destinations --------------------------------------------------

    async def destinations(
        self, origin: str, day: str | None, max_minutes: int, trains_only: bool, limit: int
    ) -> Destinations:
        data = await self._load()
        wanted = self._day(day, data)
        start = data.index.resolve(origin)
        rows = await asyncio.to_thread(_reachable, data, start, wanted, max_minutes, trains_only)
        return Destinations(
            origin=_label(start),
            date=wanted,
            destinations=rows[:limit],
            has_more=len(rows) > limit,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=list(data.warnings),
        )

    async def meeting_points(
        self, origins: list[str], at: str | None, trains_only: bool, limit: int
    ) -> MeetingPoints:
        data = await self._load()
        moment = self._moment(at, data)
        places = [data.index.resolve(o) for o in origins]
        if len({p.ids for p in places}) < 2:
            raise SncfError("Indiquez au moins deux gares de départ différentes.")
        start = int(moment.timestamp())

        def compute() -> list[MeetingPoint]:
            runs = [
                run
                for d in _days(start, start + DAY)
                for run in data.day(d).runs
                if not (trains_only and run.mode.startswith("Car"))
            ]
            reached = [
                routing.earliest_arrivals(runs, p.ids, start, start + DAY, 300, data.walks)
                for p in places
            ]
            common = set.intersection(*(set(r) for r in reached))
            # Petites haltes écartées : on propose des gares où il est facile de repartir.
            traffic = {s: data.schedule.stations[s].traffic for s in common if s in data.index}
            floor = sorted(traffic.values(), reverse=True)[:300][-1] if traffic else 0
            best = sorted(
                (s for s in traffic if traffic[s] >= floor),
                key=lambda s: (max(r[s] for r in reached), sum(r[s] for r in reached)),
            )
            return [
                MeetingPoint(
                    station=data.name(s),
                    id=s,
                    everyone_there=times.to_local(max(r[s] for r in reached)),
                    arrivals={
                        _label(p): times.to_local(r[s])
                        for p, r in zip(places, reached, strict=True)
                    },
                )
                for s in best[:limit]
            ]

        points = await asyncio.to_thread(compute)
        warnings = list(data.warnings)
        if not points:
            warnings.append("Aucune gare commune accessible dans les 24 heures.")
        return MeetingPoints(
            from_time=moment,
            points=points,
            schedule_version=data.schedule.version,
            realtime_at=_realtime_at(data),
            warnings=warnings,
        )

    def _day(self, value: str | None, data: Data) -> date:
        try:
            wanted = date.fromisoformat(value) if value else self._clock().date()
        except ValueError:
            raise SncfError(f"Date invalide : {value!r}. Format attendu : 2026-12-25.") from None
        _check_day(wanted, data.schedule)
        return wanted


# --- Calculs ---------------------------------------------------------------


def _check_day(day: date, schedule: Schedule) -> None:
    if not schedule.first_day <= day <= schedule.last_day:
        raise SncfError(
            f"Date hors des horaires publiés par la SNCF "
            f"(du {schedule.first_day:%d/%m/%Y} au {schedule.last_day:%d/%m/%Y})."
        )


def _days(earliest: int, latest: int) -> list[date]:
    """Jours de service à lire, dont la veille : ses trains de nuit roulent encore."""
    day = times.to_local(earliest).date() - timedelta(days=1)
    last = times.to_local(latest).date()
    days = []
    while day <= last:
        days.append(day)
        day += timedelta(days=1)
    return days


def _status(run: Run, delay: int, cancelled: bool = False) -> Status:
    if cancelled:
        return "cancelled"
    if not run.realtime:
        return "scheduled"
    return "delayed" if delay > 0 else "on_time"


def _minutes(actual: int, planned: int) -> int:
    return round((actual - planned) / 60)


def _skipped_only(run: Run) -> list[str]:
    """Gares sautées. Une gare peut figurer deux fois si seule son heure a changé."""
    served = {s.station for s in run.served}
    return [s.station for s in run.stops if s.skipped and s.station not in served]


def _ends(run: Run) -> tuple[str, str]:
    stops = run.served or run.stops
    return stops[0].station, stops[-1].station


def _board(
    data: Data, place: Place, direction: Direction, start: datetime, limit: int
) -> tuple[list[BoardTrain], bool]:
    begin = int(start.timestamp())
    end = begin + DAY
    leaving = direction == "departures"
    rows: list[tuple[int, BoardTrain]] = []
    for day in _days(begin, end):
        timetable = data.day(day)
        for station in place.ids:
            for run, stop in timetable.by_station.get(station, ()):
                shown = _passage(run, stop, leaving)
                if shown is None:
                    continue
                passage, cancelled = shown
                planned = passage.planned_departure if leaving else passage.planned_arrival
                actual = passage.departure if leaving else passage.arrival
                moment = planned if cancelled else actual
                if not begin <= moment < end:
                    continue
                delay = 0 if cancelled else _minutes(actual, planned)
                first, last = _ends(run)
                row = BoardTrain(
                    station=data.name(station),
                    number=run.number,
                    mode=run.mode,
                    line=run.line,
                    origin=data.name(first),
                    destination=data.name(last),
                    time=times.to_local(moment),
                    scheduled_time=times.to_local(planned),
                    delay_minutes=delay,
                    platform=None if cancelled else data.platform(run, station, leaving),
                    status=_status(run, delay, cancelled),
                    added=run.added,
                    messages=data.messages(run),
                )
                rows.append((moment, row))
    rows.sort(key=lambda r: (r[0], r[1].number))
    return [row for _, row in rows[:limit]], len(rows) > limit


def _passage(run: Run, stop: Stop, leaving: bool) -> tuple[Stop, bool] | None:
    """Le passage à afficher et s'il est supprimé, ou None s'il ne concerne pas ce tableau."""
    if stop.skipped:
        if any(s.station == stop.station for s in run.served):
            return None  # même gare desservie à une autre heure
        useful = stop is not run.stops[-1] if leaving else stop is not run.stops[0]
        allowed = stop.board if leaving else stop.alight
        return (stop, True) if useful and allowed else None
    served = next((s for s in run.served if s.station == stop.station), None)
    if served is None:
        return None
    if leaving and not served.board:
        # Terminus exceptionnel : le départ prévu d'ici n'aura pas lieu.
        lost = stop.board and stop is not run.stops[-1]
        return (stop, True) if lost else None
    if not leaving and not served.alight:
        lost = stop.alight and stop is not run.stops[0]
        return (stop, True) if lost else None
    return served, False


def _journey(
    data: Data, path: routing.Path, vendor_ids: VendorIds, ages: list[int] | None
) -> Journey:
    legs: list[Leg] = []
    notes: list[str] = []
    previous: Stop | None = None
    for ride in path:
        run = ride.run
        board, alight = run.served[ride.board], run.served[ride.alight]
        change = _minutes(board.departure, previous.arrival) if previous else None
        if previous and change is not None:
            here = data.name(board.station)
            if previous.station != board.station:
                notes.append(
                    f"Changement de gare : {data.name(previous.station)} -> {here}, {change} min "
                    "pour rejoindre l'autre gare par vos propres moyens."
                )
            elif change < SHORT_CHANGE:
                notes.append(f"Correspondance courte à {here} : {change} min.")
        late_start = _minutes(board.departure, board.planned_departure)
        late_end = _minutes(alight.arrival, alight.planned_arrival)
        legs.append(
            Leg(
                number=run.number,
                mode=run.mode,
                line=run.line,
                destination=data.name(run.served[-1].station),
                from_station=data.name(board.station),
                to_station=data.name(alight.station),
                departure=times.to_local(board.departure),
                arrival=times.to_local(alight.arrival),
                scheduled_departure=times.to_local(board.planned_departure),
                scheduled_arrival=times.to_local(alight.planned_arrival),
                departure_delay_minutes=late_start,
                arrival_delay_minutes=late_end,
                departure_platform=data.platform(run, board.station, True),
                arrival_platform=data.platform(run, alight.station, False),
                status=_status(run, max(late_start, late_end)),
                change_minutes=change,
                messages=data.messages(run),
            )
        )
        previous = alight
    first, last = path[0], path[-1]
    departure = first.run.served[first.board].departure
    arrival = last.run.served[last.alight].arrival
    return Journey(
        departure=times.to_local(departure),
        arrival=times.to_local(arrival),
        duration_minutes=_minutes(arrival, departure),
        transfers=len(path) - 1,
        legs=legs,
        booking_url=booking_url(
            vendor_ids,
            first.run.served[first.board].station,
            last.run.served[last.alight].station,
            legs[0].scheduled_departure,  # les vendeurs classent par heure prévue
            ages,
        ),
        notes=notes,
    )


def _cancelled_direct(
    data: Data, runs: list[Run], start: Place, end: Place, since: int, until: int
) -> list[str]:
    """Trains directs supprimés : l'itinéraire les évite, mais le voyageur doit le savoir."""
    found = []
    for run in runs:
        if not run.realtime:
            continue
        origin = next((i for i, s in enumerate(run.stops) if s.station in start.ids), None)
        if origin is None:
            continue
        leave = run.stops[origin]
        target = next((s for s in run.stops[origin + 1 :] if s.station in end.ids), None)
        if target is None or not since <= leave.planned_departure <= until:
            continue
        served = [s.station for s in run.served]
        if leave.station in served and target.station in served:
            continue
        found.append(
            (
                leave.planned_departure,
                f"SUPPRIMÉ : train {run.number} de {times.to_local(leave.planned_departure):%H:%M} "
                f"entre {data.name(leave.station)} et {data.name(target.station)}.",
            )
        )
    return [text for _, text in sorted(found)]


def _fill(details: TrainDetails, data: Data, run: Run) -> None:
    stops = []
    for index, stop in enumerate(run.stops):
        first, last = index == 0, index == len(run.stops) - 1
        delay = (
            _minutes(stop.departure, stop.planned_departure)
            if first
            else _minutes(stop.arrival, stop.planned_arrival)
        )
        stops.append(
            TrainStop(
                station=data.name(stop.station),
                arrival=None if first or stop.skipped else times.to_local(stop.arrival),
                departure=None if last or stop.skipped else times.to_local(stop.departure),
                scheduled_arrival=None if first else times.to_local(stop.planned_arrival),
                scheduled_departure=None if last else times.to_local(stop.planned_departure),
                delay_minutes=0 if stop.skipped else delay,
                platform=None if stop.skipped else data.platform(run, stop.station, not last),
                cancelled=stop.skipped,
            )
        )
    details.mode = run.mode
    details.line = run.line
    details.status = _status(run, max(s.delay_minutes for s in stops), run.cancelled)
    details.added = run.added
    details.stops = stops
    details.messages = data.messages(run)


def _find(data: Data, number: str, day: date) -> Run:
    run = next((r for r in data.day(day).runs if r.number == number), None)
    if run is None:
        raise SncfError(f"Aucun train n° {number} au départ le {day.isoformat()}.")
    return run


def _direct(
    data: Data, start: Place, end: Place, day: date, trains_only: bool
) -> list[DirectTrain]:
    """Tous les trains directs partant ce jour-là (jour civil, trains de nuit compris)."""
    rows = []
    for service_day in (day - timedelta(days=1), day):
        for run in data.day(service_day).runs:
            if trains_only and run.mode.startswith("Car"):
                continue
            pair = _pair(run, start.ids, end.ids)
            if pair is None:
                continue
            leave, reach, cancelled = pair
            if times.to_local(leave.planned_departure).date() != day:
                continue
            delay = 0 if cancelled else _minutes(leave.departure, leave.planned_departure)
            departure = leave.planned_departure if cancelled else leave.departure
            arrival = reach.planned_arrival if cancelled else reach.arrival
            rows.append(
                DirectTrain(
                    number=run.number,
                    mode=run.mode,
                    from_station=data.name(leave.station),
                    to_station=data.name(reach.station),
                    departure=times.to_local(departure),
                    arrival=times.to_local(arrival),
                    duration_minutes=_minutes(arrival, departure),
                    delay_minutes=delay,
                    status=_status(run, delay, cancelled),
                )
            )
    return sorted(rows, key=lambda r: (r.departure, r.arrival))


def _pair(
    run: Run, origins: frozenset[str], targets: frozenset[str]
) -> tuple[Stop, Stop, bool] | None:
    """Montée et descente possibles dans ce train ; True si l'une des deux est supprimée."""
    for stops, cancelled in ((run.served, False), (run.stops, True)):
        for i, leave in enumerate(stops[:-1]):
            if leave.station in origins and leave.board:
                reach = next((s for s in stops[i + 1 :] if s.station in targets and s.alight), None)
                if reach:
                    return leave, reach, cancelled
    return None


def _reachable(
    data: Data, start: Place, day: date, max_minutes: int, trains_only: bool
) -> list[Destination]:
    found: dict[str, list[tuple[int, int]]] = {}
    for run in data.day(day).runs:
        if trains_only and run.mode.startswith("Car"):
            continue
        i = next((i for i, s in enumerate(run.served) if s.station in start.ids and s.board), None)
        if i is None:
            continue
        leave = run.served[i].departure
        for stop in run.served[i + 1 :]:
            minutes = _minutes(stop.arrival, leave)
            if stop.alight and stop.station not in start.ids and minutes <= max_minutes:
                found.setdefault(stop.station, []).append((leave, minutes))
    rows = [
        (
            data.schedule.stations[station].traffic if station in data.index else 0,
            Destination(
                station=data.name(station),
                id=station,
                fastest_minutes=min(m for _, m in trips),
                trains=len(trips),
                first=times.to_local(min(d for d, _ in trips)),
                last=times.to_local(max(d for d, _ in trips)),
            ),
        )
        for station, trips in found.items()
    ]
    return [row for _, row in sorted(rows, key=lambda r: (-r[0], r[1].station))]


def _card_words(name: str) -> set[str]:
    """Mots distinctifs d'une carte ou d'un profil tarifaire."""
    generic = {"carte", "tarif", "abonnement", "normal", "sncf", "tgv", "inoui"}
    return {w for w in normalize(name).split() if len(w) >= 4 and w not in generic}


def _label(place: Place) -> str:
    if len(place.stations) == 1:
        return place.stations[0].name
    names = [s.name for s in place.stations]
    others = f"... +{len(names) - 3}" if len(names) > 3 else ""
    return f"{place.name} ({', '.join(names[:3])}{others})"


def _realtime_at(data: Data) -> datetime | None:
    return times.to_local(data.realtime.timestamp) if data.realtime.timestamp else None
