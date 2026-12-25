"""Circulations réelles d'un jour : horaire théorique corrigé par le temps réel."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date

from sncf_mcp import times
from sncf_mcp.realtime import Realtime, StopUpdate, TripUpdate
from sncf_mcp.schedule import Schedule, Trip, trip_key, trip_number


@dataclass(frozen=True, slots=True)
class Stop:
    """Passage d'un train. Heures epoch ; `planned_*` est None pour un arrêt ajouté."""

    station: str
    arrival: int
    departure: int
    planned_arrival: int
    planned_departure: int
    board: bool
    alight: bool
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class Run:
    """Un train un jour donné."""

    key: str
    number: str
    mode: str
    line: str
    day: date
    stops: tuple[Stop, ...]  # tous les arrêts, y compris supprimés
    served: tuple[Stop, ...]  # arrêts réellement desservis, vide si le train est supprimé
    realtime: bool = False
    cancelled: bool = False
    added: bool = False


@dataclass(frozen=True)
class DayTimetable:
    runs: list[Run]
    by_station: dict[str, list[tuple[Run, Stop]]]


def build_day(schedule: Schedule, realtime: Realtime, day: date) -> DayTimetable:
    updates = {trip_key(u.trip_id): u for u in realtime.updates if u.day == day}
    start = times.service_day_start(day)
    runs = [
        _merge(run, updates.pop(run.key, None))
        for run in (_planned(trip, day, start) for trip in schedule.trips_by_day.get(day, ()))
    ]
    # Restent les trains ajoutés, ou supprimés assez tôt pour avoir quitté l'horaire.
    runs += [run for update in updates.values() if (run := _unplanned(update))]
    by_station: dict[str, list[tuple[Run, Stop]]] = defaultdict(list)
    for run in runs:
        for stop in run.stops:
            by_station[stop.station].append((run, stop))
    return DayTimetable(runs, dict(by_station))


def _planned(trip: Trip, day: date, start: int) -> Run:
    stops = tuple(
        Stop(
            station=c.station,
            arrival=start + c.arrival,
            departure=start + c.departure,
            planned_arrival=start + c.arrival,
            planned_departure=start + c.departure,
            board=c.board,
            alight=c.alight,
        )
        for c in trip.calls
    )
    return Run(trip_key(trip.id), trip.number, trip.mode, trip.line, day, stops, _served(stops))


def _merge(run: Run, update: TripUpdate | None) -> Run:
    if update is None:
        return run
    if update.cancelled:
        stops = tuple(replace(s, skipped=True) for s in run.stops)
        return replace(run, stops=stops, served=(), realtime=True, cancelled=True)
    flags = {s.station: (s.board, s.alight) for s in run.stops}
    if {s.station for s in run.stops} <= {u.station for u in update.stops}:
        # Cas SNCF : la liste temps réel est complète et fait foi.
        stops = _from_updates(update.stops, flags)
    else:
        stops = _propagate(run.stops, update.stops)
    served = _served(stops)
    return replace(run, stops=stops, served=served, realtime=True, cancelled=not served)


def _unplanned(update: TripUpdate) -> Run | None:
    stops = _from_updates(update.stops, {})
    if update.cancelled:
        stops = tuple(replace(s, skipped=True) for s in stops)
    served = _served(stops)
    if len(stops) < 2:
        return None
    return Run(
        key=trip_key(update.trip_id),
        number=trip_number(update.trip_id),
        mode="",
        line="",
        day=update.day,
        stops=stops,
        served=served,
        realtime=True,
        cancelled=not served,
        added=not update.cancelled,
    )


def _from_updates(
    updates: tuple[StopUpdate, ...], flags: dict[str, tuple[bool, bool]]
) -> tuple[Stop, ...]:
    stops = []
    clock = 0
    for index, update in enumerate(updates):
        arrival = update.arrival if update.arrival is not None else update.departure
        departure = update.departure if update.departure is not None else update.arrival
        if arrival is None or departure is None:
            continue
        planned_arrival = arrival - (
            update.arrival_delay if update.arrival is not None else update.departure_delay
        )
        planned_departure = departure - (
            update.departure_delay if update.departure is not None else update.arrival_delay
        )
        if not update.skipped:
            # Un train ne remonte pas le temps : protège le calcul d'itinéraires.
            arrival = max(arrival, clock)
            departure = max(departure, arrival)
            clock = departure
        board, alight = flags.get(update.station, (index < len(updates) - 1, index > 0))
        stops.append(
            Stop(
                update.station,
                arrival,
                departure,
                planned_arrival,
                planned_departure,
                board,
                alight,
                update.skipped,
            )
        )
    return tuple(stops)


def _propagate(planned: tuple[Stop, ...], updates: tuple[StopUpdate, ...]) -> tuple[Stop, ...]:
    """Liste partielle (norme GTFS-RT) : un arrêt sans information garde le retard précédent."""
    by_station = {u.station: u for u in updates}
    delay = clock = 0
    stops = []
    for stop in planned:
        update = by_station.get(stop.station)
        arrival_delay = update.arrival_delay if update and update.arrival is not None else delay
        delay = arrival_delay
        if update and update.departure is not None:
            delay = update.departure_delay
        arrival = max(stop.arrival + arrival_delay, clock)
        departure = max(stop.departure + delay, arrival)
        clock = departure
        skipped = bool(update and update.skipped)
        stops.append(replace(stop, arrival=arrival, departure=departure, skipped=skipped))
    return tuple(stops)


def _served(stops: tuple[Stop, ...]) -> tuple[Stop, ...]:
    """Arrêts desservis. Un train limité ou raccourci change d'origine ou de terminus."""
    kept = [s for s in stops if not s.skipped]
    if len(kept) < 2:
        return ()
    kept[0] = replace(kept[0], alight=False, board=True)
    kept[-1] = replace(kept[-1], board=False, alight=True)
    return tuple(kept)
