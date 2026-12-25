"""Dates : tout est calculé en secondes epoch et affiché en heure de Paris."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sncf_mcp.errors import SncfError

PARIS = ZoneInfo("Europe/Paris")


def now() -> datetime:
    return datetime.now(PARIS).replace(microsecond=0)


def parse_input(value: str) -> datetime:
    """ISO 8601. Sans fuseau : heure de Paris."""
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise SncfError(
            f"Date invalide : {value!r}. Format attendu : 2026-12-25T14:30 (heure de Paris)."
        ) from None
    if len(text) <= 10:
        raise SncfError(f"Heure manquante dans {value!r}. Exemple : 2026-12-25T14:30.")
    return parsed.replace(tzinfo=PARIS) if parsed.tzinfo is None else parsed.astimezone(PARIS)


def service_day_start(day: date) -> int:
    """Origine des heures GTFS : midi moins 12 h, à cause des changements d'heure."""
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=PARIS).timestamp()) - 12 * 3600


def to_local(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, PARIS)
