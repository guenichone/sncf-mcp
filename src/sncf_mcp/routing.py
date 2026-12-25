"""Calcul d'itinéraires : « Connection Scan » par horaires décroissants.

On lit les tronçons du dernier au premier. Pour chaque gare on tient le profil « en partant à
telle heure avec au plus n trains, arrivée au plus tôt à... ». Le résultat contient tous les
trajets optimaux (départ, arrivée, nombre de trains), pas seulement le plus rapide.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from sncf_mcp.schedule import Station
from sncf_mcp.stations import distance_km, normalize
from sncf_mcp.timetable import Run

WALK_MAX_KM = 1.0
PARIS_CROSSING = 60 * 60  # métro ou RER entre deux gares parisiennes, marge comprise


class Label(NamedTuple):
    """Un train à prendre, puis la suite du trajet."""

    arrival: int  # arrivée finale à destination
    departure: int
    run: Run
    board: int  # indices dans run.served
    alight: int
    next: "Label | None"


@dataclass(frozen=True)
class Ride:
    run: Run
    board: int
    alight: int


Path = tuple[Ride, ...]
Footpaths = dict[str, list[tuple[str, int]]]
Vector = tuple[Label | None, ...]


def footpaths(stations: dict[str, Station]) -> Footpaths:
    """Changements entre gares voisines à pied, et entre gares de Paris."""
    result: Footpaths = defaultdict(list)
    ordered = sorted(stations.values(), key=lambda s: s.lat)
    for index, a in enumerate(ordered):
        for b in ordered[index + 1 :]:
            if b.lat - a.lat > WALK_MAX_KM / 111:
                break
            km = distance_km(a, b)
            if km <= WALK_MAX_KM:
                # 5 min de marge, puis 4,5 km/h avec 30 % de détour.
                seconds = round(300 + km * 1.3 / 4.5 * 3600)
                result[a.id].append((b.id, seconds))
                result[b.id].append((a.id, seconds))
    paris = [s.id for s in ordered if normalize(s.name).startswith("paris ")]
    for a_id in paris:
        known = {b for b, _ in result[a_id]}
        result[a_id] += [(b, PARIS_CROSSING) for b in paris if b != a_id and b not in known]
    return dict(result)


def search(
    runs: Iterable[Run],
    origins: frozenset[str],
    targets: frozenset[str],
    *,
    earliest: int,
    latest: int,
    max_transfers: int,
    min_change: int,
    walks: Footpaths,
) -> list[Path]:
    """Trajets optimaux partant après `earliest` et arrivant avant `latest`, triés par départ."""
    connections = [
        (a.departure, i, run)
        for run in runs
        if run.served and run.served[0].departure <= latest and run.served[-1].arrival >= earliest
        for i, a in enumerate(run.served[:-1])
        if a.departure >= earliest and run.served[i + 1].arrival <= latest
    ]
    # À heure égale, le tronçon suivant du même train doit être lu avant le précédent.
    connections.sort(key=lambda c: (c[0], c[1]), reverse=True)

    size = max_transfers + 1
    nothing: Vector = (None,) * size
    onboard: dict[int, list[tuple[int, int, Label | None] | None]] = {}
    departures: dict[str, list[int]] = defaultdict(list)
    profiles: dict[str, list[Vector]] = defaultdict(list)

    for departure, i, run in connections:
        reach = onboard.get(id(run))
        if reach is None:
            reach = onboard[id(run)] = [None] * size
        after = run.served[i + 1]
        if after.alight:
            if after.station in targets:
                option = (after.arrival, i + 1, None)
                for n in range(size):
                    current = reach[n]
                    if current is None or option[0] < current[0]:
                        reach[n] = option
            elif size > 1:
                for station, pause in ((after.station, min_change), *walks.get(after.station, ())):
                    vector = _after(
                        departures.get(station), profiles.get(station), after.arrival + pause
                    )
                    if vector is None:
                        continue
                    for n in range(1, size):
                        label = vector[n - 1]
                        current = reach[n]
                        if label and (current is None or label.arrival < current[0]):
                            reach[n] = (label.arrival, i + 1, label)
        here = run.served[i]
        if not here.board:
            continue
        profile = profiles[here.station]
        previous = profile[-1] if profile else nothing
        updated = list(previous)
        for n in range(size):
            found = reach[n]
            known = updated[n]
            if found and (known is None or found[0] < known.arrival):
                updated[n] = Label(found[0], departure, run, i, found[1], found[2])
            fewer = updated[n - 1] if n else None
            best = updated[n]
            if fewer and (best is None or fewer.arrival <= best.arrival):
                updated[n] = fewer
        if any(new is not old for new, old in zip(updated, previous, strict=True)):
            departures[here.station].append(departure)
            profile.append(tuple(updated))

    labels = {
        id(label): (label, _length(label))
        for origin in origins
        for vector in profiles.get(origin, ())
        for label in vector
        if label
    }
    return [_path(label) for label in _optimal(list(labels.values()))]


def earliest_arrivals(
    runs: Iterable[Run],
    origins: frozenset[str],
    start: int,
    end: int,
    min_change: int,
    walks: Footpaths,
) -> dict[str, int]:
    """Heure d'arrivée au plus tôt dans chaque gare atteignable avant `end`."""
    connections = [
        (a.departure, i, run)
        for run in runs
        for i, a in enumerate(run.served[:-1])
        if a.departure >= start and run.served[i + 1].arrival <= end
    ]
    connections.sort(key=lambda c: (c[0], c[1]))
    arrivals = dict.fromkeys(origins, start)
    ready = dict.fromkeys(origins, start)  # heure à partir de laquelle on peut repartir
    aboard: set[int] = set()
    for departure, i, run in connections:
        here, after = run.served[i], run.served[i + 1]
        if id(run) not in aboard:
            if not here.board or ready.get(here.station, end + 1) > departure:
                continue
            aboard.add(id(run))
        if after.alight and after.arrival < arrivals.get(after.station, end + 1):
            arrivals[after.station] = after.arrival
            for station, pause in ((after.station, min_change), *walks.get(after.station, ())):
                ready[station] = min(ready.get(station, end + 1), after.arrival + pause)
    return arrivals


def _after(times: list[int] | None, vectors: list[Vector] | None, moment: int) -> Vector | None:
    """Meilleures suites en partant à `moment` ou après (`times` est décroissant)."""
    if not times or not vectors or times[0] < moment:
        return None
    low, high = 0, len(times)
    while high - low > 1:
        middle = (low + high) // 2
        if times[middle] >= moment:
            low = middle
        else:
            high = middle
    return vectors[low]


def _length(label: Label) -> int:
    count, step = 1, label.next
    while step:
        count, step = count + 1, step.next
    return count


def _optimal(labels: list[tuple[Label, int]]) -> list[Label]:
    """Écarte tout trajet battu par un autre : part plus tard, arrive plus tôt, moins de trains."""
    kept: list[tuple[Label, int]] = []
    for label, length in sorted(labels, key=lambda x: (-x[0].departure, x[0].arrival, x[1])):
        if not any(k.arrival <= label.arrival and n <= length for k, n in kept):
            kept.append((label, length))
    return [label for label, _ in reversed(kept)]


def _path(label: Label | None) -> Path:
    rides = []
    while label:
        rides.append(Ride(label.run, label.board, label.alight))
        label = label.next
    return tuple(rides)
