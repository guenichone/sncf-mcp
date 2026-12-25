"""Recherche de gares, en local. En cas de doute on demande, on ne devine jamais."""

import difflib
import math
import re
import unicodedata
from dataclasses import dataclass

from sncf_mcp.errors import SncfError
from sncf_mcp.schedule import Station

CITY_RADIUS_KM = 12
CITY_TRAFFIC_SHARE = 0.8


@dataclass(frozen=True)
class Place:
    """Une gare, ou toutes celles d'une même ville (« Paris », « Lille »)."""

    name: str
    stations: tuple[Station, ...]

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(s.id for s in self.stations)


def normalize(name: str) -> str:
    """'Saint-Dié' et 'st die' donnent la même clé."""
    name = name.replace("œ", "oe").replace("Œ", "oe")
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", ascii_name)
    return " ".join({"st": "saint", "ste": "sainte"}.get(w, w) for w in words)


def distance_km(a: Station, b: Station) -> float:
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    half = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * (
        math.sin(math.radians(b.lon - a.lon) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(half))


class StationIndex:
    def __init__(self, stations: dict[str, Station]) -> None:
        self._by_id = stations
        self._keys = [(normalize(s.name), s) for s in stations.values()]

    def __contains__(self, station: str) -> bool:
        return station in self._by_id

    def search(self, query: str, limit: int) -> list[Station]:
        """Exact, puis début de nom, puis début de mot, puis fautes de frappe."""
        if query.strip() in self._by_id:
            return [self._by_id[query.strip()]]
        wanted = normalize(query)
        if not wanted:
            return []
        ranked = []
        for key, station in self._keys:
            if key == wanted:
                rank = 0
            elif key.startswith(wanted + " "):
                rank = 1
            elif key.startswith(wanted):
                rank = 2
            elif f" {wanted}" in f" {key}":
                rank = 3
            else:
                continue
            ranked.append((rank, -station.traffic, station.id, station))
        if ranked:
            return [r[-1] for r in sorted(ranked, key=lambda r: r[:3])[:limit]]
        return self.close_to(wanted)[:limit]

    def close_to(self, wanted: str) -> list[Station]:
        keys = {key: station for key, station in self._keys}
        return [keys[k] for k in difflib.get_close_matches(wanted, keys, n=5, cutoff=0.7)]

    def resolve(self, query: str) -> Place:
        code = query.strip()
        if re.fullmatch(r"\d{8}", code):
            if code not in self._by_id:
                raise SncfError(f"Aucune gare avec le code {code}.")
            return Place(self._by_id[code].name, (self._by_id[code],))
        wanted = normalize(query)
        if not wanted:
            raise SncfError("Nom de gare vide.")
        exact = [s for key, s in self._keys if key == wanted]
        found = exact or [s for key, s in self._keys if key.startswith(wanted + " ")]
        if len(found) == 1:
            return Place(found[0].name, (found[0],))
        if found:
            city = self._city(found)
            if city:
                return Place(query.strip(), city)
            raise SncfError(
                f"Plusieurs gares correspondent à {query!r}. Relancez avec l'un de ces codes : "
                f"{_listing(sorted(found, key=lambda s: -s.traffic)[:10])}"
            )
        close = self.search(query, 5)
        if close:
            raise SncfError(
                f"Aucune gare nommée {query!r}. Vouliez-vous dire : {_listing(close)} ?"
            )
        raise SncfError(f"Aucune gare trouvée pour {query!r}.")

    @staticmethod
    def _city(found: list[Station]) -> tuple[Station, ...] | None:
        """Les gares proches de la principale, si elles concentrent l'essentiel du trafic."""
        main = max(found, key=lambda s: s.traffic)
        near = [s for s in found if distance_km(main, s) <= CITY_RADIUS_KM]
        share = sum(s.traffic for s in near) / sum(s.traffic for s in found)
        if len(near) < 2 or share < CITY_TRAFFIC_SHARE:
            return None
        return tuple(sorted(near, key=lambda s: -s.traffic))


def _listing(stations: list[Station]) -> str:
    return " ; ".join(f"{s.name} [{s.id}]" for s in stations)
