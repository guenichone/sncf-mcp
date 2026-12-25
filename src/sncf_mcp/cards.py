"""Cartes de réduction : fiches relues en ligne, avec la copie livrée en secours."""

import re
import tomllib
from datetime import date
from importlib.resources import files
from pathlib import Path

from pydantic import ValidationError

from sncf_mcp.cache import CachedSource
from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError
from sncf_mcp.models import Card
from sncf_mcp.stations import normalize

CHECK_EVERY = 24 * 3600.0
OLD_AFTER_DAYS = 180
NATIONAL = "France"


_OFFICIAL = re.compile(
    r"https://(www\.ter\.sncf\.com|www\.sncf-voyageurs\.com|www\.sncf-connect\.com|mmt\.vsct\.fr"
    r"|www\.remi-centrevaldeloire\.fr|aleop\.paysdelaloire\.fr)/[\w/.%+-]*"
)
_LINK_OR_MARKUP = re.compile(r"[<>{}\[\]`]|//|\w\.[a-z]{2,}")
MAX_TEXT = 500


def parse(content: bytes) -> list[Card]:
    """Écarte seulement les fiches refusées : une seule ne doit pas bloquer les autres."""
    try:
        entries = tomllib.loads(content.decode("utf-8"))["card"]
        cards = [card for card in map(_card, entries) if card]
    except (KeyError, TypeError, ValueError) as error:
        raise SourceError(f"fiches illisibles ({type(error).__name__})") from error
    if not cards:
        raise SourceError("aucune fiche")
    return cards


def _card(entry: object) -> Card | None:
    """Ces textes finissent sous les yeux d'un modèle : ni lien, ni balise, ni texte caché."""
    try:
        card = Card.model_validate(entry)
    except ValidationError:
        return None
    texts = [t for t in card.model_dump(exclude={"url"}).values() if isinstance(t, str)]
    safe = _OFFICIAL.fullmatch(card.url) and all(
        len(t) <= MAX_TEXT and t.isprintable() and not _LINK_OR_MARKUP.search(t) for t in texts
    )
    return card if safe else None


def bundled() -> list[Card]:
    return parse(files("sncf_mcp").joinpath("cards.toml").read_bytes())


def card_store(downloader: Downloader, url: str, path: Path) -> CachedSource[list[Card]]:
    return CachedSource(downloader, url, path, parse, label="Fiches", check_every=CHECK_EVERY)


def select(
    cards: list[Card],
    *,
    age: int | None = None,
    region: str | None = None,
    query: str | None = None,
) -> list[Card]:
    """Cartes utilisables à cet âge, dans cette région (et partout en France), par nom."""
    place = normalize(region or "")
    words = set(normalize(query or "").split())
    return [
        card
        for card in cards
        if (age is None or (card.age_min or 0) <= age <= (card.age_max or 200))
        and (not place or card.region == NATIONAL or place in normalize(card.region))
        and words <= set(normalize(f"{card.name} {card.region}").split())
    ]


def find(cards: list[Card], name: str) -> Card | None:
    """La fiche d'une carte citée librement : « avantage jeune », « Fluo Grand Est »..."""
    said = _words(name)
    for card in cards:
        if normalize(card.name) == normalize(name) and ("+" in card.name) == ("+" in name):
            return card
    matches = [c for c in cards if _words(c.name) and _words(c.name) <= said]
    if not matches:
        matches = [c for c in cards if said and said <= _words(c.name) | _words(c.region)]
        return matches[0] if len(matches) == 1 else None
    return max(matches, key=lambda c: len(_words(c.name)))


def _words(name: str) -> set[str]:
    generic = {"carte", "ma", "abonnement", "tarif", "sncf", "tgv", "inoui", "de", "la", "50"}
    return set(normalize(name).split()) - generic


def is_old(card: Card, today: date) -> bool:
    return (today - card.checked).days > OLD_AFTER_DAYS
