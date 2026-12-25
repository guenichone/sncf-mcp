"""Lien d'achat : ouvre la recherche Trainline préremplie, avec les prix du moment.

Le serveur ne fait aucune requête au site marchand : il écrit une adresse, que le voyageur ouvre
lui-même. Les identifiants de gares viennent du jeu ouvert trainline-eu/stations.
"""

import csv
import io
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode

from sncf_mcp.cache import CachedSource
from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError

RESULTS = "https://www.thetrainline.com/book/results"
CHECK_EVERY = 24 * 3600.0
ADULT = 30

VendorIds = dict[str, int]  # code UIC à 7 chiffres -> identifiant Trainline


def parse(content: bytes) -> VendorIds:
    ids: VendorIds = {}
    try:
        for r in csv.DictReader(io.StringIO(content.decode("utf-8"), newline=""), delimiter=";"):
            # 7 chiffres : le 8e est une clé de contrôle, absente de la colonne `uic`.
            uic = r["uic8_sncf"][:7] or r["uic"][:7]
            if len(uic) == 7 and r["is_suggestable"] == "t":
                ids[uic] = min(int(r["id"]), ids.get(uic, sys.maxsize))
    except (KeyError, ValueError, TypeError) as error:
        raise SourceError(f"table des gares illisible ({type(error).__name__})") from error
    if not ids:
        raise SourceError("table des gares vide")
    return ids


def vendor_store(downloader: Downloader, url: str, path: Path) -> CachedSource[VendorIds]:
    return CachedSource(
        downloader, url, path, parse, label="Liens d'achat", check_every=CHECK_EVERY
    )


def booking_url(
    ids: VendorIds,
    origin: str,
    destination: str,
    departure: datetime,
    ages: list[int] | None = None,
) -> str | None:
    """Lien pour ces voyageurs, ou None si une gare n'est pas vendue par Trainline."""
    start, end = ids.get(origin[:7]), ids.get(destination[:7])
    if not start or not end:
        return None
    query = [
        ("journeySearchType", "single"),
        ("origin", f"urn:trainline:generic:loc:{start}"),
        ("destination", f"urn:trainline:generic:loc:{end}"),
        ("outwardDate", f"{departure:%Y-%m-%dT%H:%M:00}"),
        ("outwardDateType", "departAfter"),
        # La page attend des dates de naissance : un 1er janvier donne l'âge voulu ce jour-là.
        *(("passengers[]", str(date(departure.year - age, 1, 1))) for age in ages or [ADULT]),
    ]
    return f"{RESULTS}?{urlencode(query)}"
