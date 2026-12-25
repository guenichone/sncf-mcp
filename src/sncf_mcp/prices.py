"""Fourchettes de prix publiées par la SNCF (TGV INOUI, OUIGO, Intercités)."""

import csv
import io
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from sncf_mcp.cache import CachedSource
from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError

CHECK_EVERY = 12 * 3600.0


class Fare(NamedTuple):
    carrier: str
    travel_class: str
    profile: str
    lowest_price: float
    highest_price: float


Fares = dict[tuple[str, str], list[Fare]]


def parse(content: bytes) -> Fares:
    """Lit les deux fichiers, dont les noms de colonnes diffèrent."""
    fares: Fares = defaultdict(list)
    try:
        for r in csv.DictReader(
            io.StringIO(content.decode("utf-8-sig"), newline=""), delimiter=";"
        ):
            tgv = "gare_origine_code_uic" in r
            origin = r["gare_origine_code_uic" if tgv else "origine_uic8"]
            target = r["gare_destination_code_uic" if tgv else "destination_uic8"]
            low = r["prix_minimum" if tgv else "prix_min"]
            high = r["prix_maximum" if tgv else "prix_max"]
            if not low or not high:
                continue
            seat = "" if tgv else f" ({r['type_place']})"
            fares[origin, target].append(
                Fare(
                    r["transporteur"].replace("\xa0", " ") + seat,
                    r["classe"],
                    r["profil_tarifaire"],
                    float(low),
                    float(high),
                )
            )
    except (KeyError, ValueError, TypeError) as error:
        raise SourceError(f"fichier de prix illisible ({type(error).__name__})") from error
    if not fares:
        raise SourceError("fichier de prix vide")
    found = {pair: list(dict.fromkeys(rows)) for pair, rows in fares.items()}
    # La plupart des trajets ne sont publiés que dans un sens : le retour a la même fourchette.
    return {(target, origin): rows for (origin, target), rows in found.items()} | found


def fare_store(downloader: Downloader, url: str, path: Path) -> CachedSource[Fares]:
    return CachedSource(downloader, url, path, parse, label="Prix SNCF", check_every=CHECK_EVERY)
