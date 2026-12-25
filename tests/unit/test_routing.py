"""Le calcul d'itinéraires est comparé à une recherche exhaustive sur des réseaux aléatoires."""

import random
from datetime import date
from itertools import pairwise

import pytest

from sncf_mcp.routing import earliest_arrivals, footpaths, search
from sncf_mcp.schedule import Station
from sncf_mcp.timetable import Run, Stop

CHANGE = 5
END = 400


def make_run(name, calls):
    stops = tuple(
        Stop(s, a, d, a, d, i < len(calls) - 1, i > 0) for i, (s, a, d) in enumerate(calls)
    )
    return Run(name, name, "", "", date(2026, 1, 1), stops, stops)


def random_network(rng):
    runs = []
    for n in range(rng.randint(4, 9)):
        clock = rng.randint(0, 200)
        calls = []
        for station in rng.sample("ABCDEF", rng.randint(2, 5)):
            arrival = clock
            clock += rng.choice([0, 0, 1, 5])
            calls.append((station, arrival, clock))
            clock += rng.randint(1, 40)
        runs.append(make_run(str(n), calls))
    walks = {}
    if rng.random() < 0.5:
        walks = {"C": [("D", 12)], "D": [("C", 12)]}
    return runs, walks


def exhaustive(runs, origins, targets, earliest, latest, max_trains, walks):
    """Toutes les suites de trains possibles, puis on garde celles que rien ne bat."""
    found = set()

    def explore(station, ready, departure, trains):
        if trains == max_trains:
            return
        for run in runs:
            for i, a in enumerate(run.served[:-1]):
                if a.station != station or a.departure < ready:
                    continue
                for b in run.served[i + 1 :]:
                    if b.arrival > latest:
                        break
                    start = a.departure if departure is None else departure
                    if b.station in targets:
                        found.add((start, b.arrival, trains + 1))
                    for nxt, pause in [(b.station, CHANGE), *walks.get(b.station, [])]:
                        explore(nxt, b.arrival + pause, start, trains + 1)

    for origin in origins:
        explore(origin, earliest, None, 0)

    def beats(x, y):
        return x != y and x[0] >= y[0] and x[1] <= y[1] and x[2] <= y[2]

    return sorted(f for f in found if not any(beats(o, f) for o in found))


def summary(paths):
    return sorted(
        (p[0].run.served[p[0].board].departure, p[-1].run.served[p[-1].alight].arrival, len(p))
        for p in paths
    )


def check_feasible(path, walks):
    for ride in path:
        assert ride.board < ride.alight
    for one, two in pairwise(path):
        out, into = one.run.served[one.alight], two.run.served[two.board]
        pauses = {out.station: CHANGE, **dict(walks.get(out.station, []))}
        assert into.departure >= out.arrival + pauses[into.station]


@pytest.mark.parametrize("seed", range(400))
def test_identique_a_la_recherche_exhaustive(seed):
    rng = random.Random(seed)
    runs, walks = random_network(rng)
    origins = frozenset(rng.choice(["A", "AB"]))
    targets = frozenset(rng.choice(["F", "EF"]))
    earliest, latest, trains = rng.randint(0, 80), rng.randint(150, END), rng.randint(1, 3)
    paths = search(
        runs,
        origins,
        targets,
        earliest=earliest,
        latest=latest,
        max_transfers=trains - 1,
        min_change=CHANGE,
        walks=walks,
    )
    assert summary(paths) == exhaustive(runs, origins, targets, earliest, latest, trains, walks)
    for path in paths:
        check_feasible(path, walks)


@pytest.mark.parametrize("seed", range(200))
def test_arrivees_au_plus_tot_coherentes_avec_le_calcul_d_itineraires(seed):
    """Deux algorithmes indépendants (avant et arrière) doivent donner la même heure."""
    rng = random.Random(seed)
    runs, walks = random_network(rng)
    start = rng.randint(0, 80)
    found = earliest_arrivals(runs, frozenset("A"), start, END, CHANGE, walks)
    for station in "BCDEF":
        paths = search(
            runs,
            frozenset("A"),
            frozenset(station),
            earliest=start,
            latest=END,
            max_transfers=len(runs),
            min_change=CHANGE,
            walks=walks,
        )
        best = min((arrival for _, arrival, _ in summary(paths)), default=None)
        assert found.get(station) == best


def test_changements_de_gare():
    def at(uic, name, lat, lon):
        return Station(uic, name, lat, lon, 1)

    walks = footpaths(
        {
            "1": at("1", "Lille Flandres", 50.6363, 3.0702),
            "2": at("2", "Lille Europe", 50.6390, 3.0757),
            "3": at("3", "Paris Est", 48.8768, 2.3592),
            "4": at("4", "Paris Montparnasse", 48.8412, 2.3205),
            "5": at("5", "Metz", 49.1097, 6.1772),
        }
    )
    [(station, seconds)] = walks["1"]
    assert station == "2"
    assert 10 * 60 < seconds < 20 * 60
    assert walks["3"] == [("4", 3600)]
    assert "5" not in walks


def test_correspondance_de_la_duree_exacte_acceptee():
    runs = [
        make_run("1", [("A", 0, 0), ("B", 20, 20)]),
        make_run("juste", [("B", 25, 25), ("C", 40, 40)]),
        make_run("apres", [("B", 30, 30), ("C", 50, 50)]),
    ]
    [path] = search(
        runs,
        frozenset("A"),
        frozenset("C"),
        earliest=0,
        latest=END,
        max_transfers=1,
        min_change=CHANGE,
        walks={},
    )
    assert [ride.run.number for ride in path] == ["1", "juste"]
