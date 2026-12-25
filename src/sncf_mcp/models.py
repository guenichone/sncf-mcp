"""Réponses des outils. Toutes les dates portent leur fuseau (Europe/Paris)."""

import datetime as dt
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class StationInfo(BaseModel):
    id: str = Field(description="Code UIC à 8 chiffres, accepté par tous les outils")
    name: str


class StationList(BaseModel):
    stations: list[StationInfo]


Status = Literal["on_time", "delayed", "cancelled", "scheduled"]


class Answer(BaseModel):
    """Fraîcheur des données, commune à toutes les réponses."""

    schedule_version: str = Field(description="Date de publication de l'horaire théorique")
    realtime_at: datetime | None = Field(description="Heure du temps réel ; null = indisponible")
    warnings: list[str]


class BoardTrain(BaseModel):
    station: str
    number: str
    mode: str = Field(description="Train TER, TGV INOUI, Car TER (autocar)... Vide si inconnu")
    line: str
    origin: str
    destination: str
    time: datetime = Field(description="Heure attendue ; heure prévue si supprimé")
    scheduled_time: datetime
    delay_minutes: int
    platform: str | None = Field(None, description="Voie annoncée ; null = pas encore connue")
    status: Status = Field(
        description="'scheduled' = horaire théorique, aucune donnée temps réel pour ce train"
    )
    added: bool = Field(description="Train ajouté, absent de l'horaire théorique")
    messages: list[str]


class Board(Answer):
    place: str
    direction: Literal["departures", "arrivals"]
    from_time: datetime
    trains: list[BoardTrain]
    has_more: bool


class Leg(BaseModel):
    number: str
    mode: str
    line: str
    destination: str = Field(description="Terminus du train")
    from_station: str
    to_station: str
    departure: datetime
    arrival: datetime
    scheduled_departure: datetime
    scheduled_arrival: datetime
    departure_delay_minutes: int
    arrival_delay_minutes: int
    departure_platform: str | None = Field(
        None, description="Voie annoncée ; null = pas encore connue"
    )
    arrival_platform: str | None = Field(
        None, description="Voie annoncée ; null = pas encore connue"
    )
    status: Status
    change_minutes: int | None = Field(description="Temps de correspondance avant ce train")
    messages: list[str]


class Journey(BaseModel):
    departure: datetime
    arrival: datetime
    duration_minutes: int
    transfers: int
    legs: list[Leg]
    booking_url: str | None = Field(
        description="Lien d'achat prérempli, avec le prix exact pour ces voyageurs, hors cartes"
    )
    notes: list[str] = Field(description="Changements de gare et correspondances courtes")


class JourneyList(Answer):
    origin: str
    destination: str
    journeys: list[Journey]


class TrainStop(BaseModel):
    station: str
    arrival: datetime | None
    departure: datetime | None
    scheduled_arrival: datetime | None
    scheduled_departure: datetime | None
    delay_minutes: int
    platform: str | None = Field(None, description="Voie annoncée ; null = pas encore connue")
    cancelled: bool


class TrainDetails(Answer):
    number: str
    date: dt.date
    found: bool
    mode: str = ""
    line: str = ""
    status: Status | None = None
    added: bool = False
    stops: list[TrainStop] = []
    messages: list[str] = []


class DirectTrain(BaseModel):
    number: str
    mode: str
    from_station: str
    to_station: str
    departure: datetime
    arrival: datetime
    duration_minutes: int
    delay_minutes: int
    status: Status


class Timetable(Answer):
    origin: str
    destination: str
    date: dt.date
    first: datetime | None = Field(description="Premier train direct non supprimé")
    last: datetime | None = Field(description="Dernier train direct non supprimé")
    fastest_minutes: int | None
    trains: list[DirectTrain]


Verdict = Literal["ok", "tight", "missed", "cancelled"]


class Connection(Answer):
    station: str
    verdict: Verdict = Field(
        description="'tight' = moins de 5 min de marge ; 'cancelled' = un des trains est supprimé"
    )
    margin_minutes: int | None = Field(description="Temps réel entre l'arrivée et le départ")
    planned_margin_minutes: int
    needed_minutes: int
    arrival: datetime
    departure: datetime
    arrival_platform: str | None = Field(
        None, description="Voie annoncée ; null = pas encore connue"
    )
    departure_platform: str | None = Field(
        None, description="Voie annoncée ; null = pas encore connue"
    )
    first_status: Status
    second_status: Status
    alternatives: list[Journey]


class DisruptedTrain(BaseModel):
    number: str
    mode: str
    line: str
    origin: str
    destination: str
    departure: datetime
    status: Status
    delay_minutes: int = Field(description="Retard maximal sur le parcours")
    skipped_stations: list[str]
    messages: list[str]


class Disruptions(Answer):
    place: str
    tracked: int = Field(description="Trains suivis en temps réel, pas encore arrivés")
    cancelled: int
    delayed: int
    trains: list[DisruptedTrain]
    has_more: bool


class Destination(BaseModel):
    station: str
    id: str
    fastest_minutes: int
    trains: int = Field(description="Nombre de trains directs ce jour-là")
    first: datetime
    last: datetime


class Destinations(Answer):
    origin: str
    date: dt.date
    destinations: list[Destination] = Field(description="Des plus grandes gares aux plus petites")
    has_more: bool


class MeetingPoint(BaseModel):
    station: str
    id: str
    everyone_there: datetime = Field(description="Heure à laquelle tout le monde est arrivé")
    arrivals: dict[str, datetime]


class MeetingPoints(Answer):
    from_time: datetime
    points: list[MeetingPoint]


class FareRange(BaseModel):
    from_station: str
    to_station: str
    carrier: str
    travel_class: str
    profile: str = Field(description="Tarif Normal, Avantage, Elève - Etudiant...")
    lowest_price: float = Field(description="Plancher en euros : prix d'appel, rarement disponible")
    highest_price: float = Field(description="Plafond en euros")


class Prices(BaseModel):
    origin: str
    destination: str
    fares: list[FareRange] = Field(
        description="Fourchettes publiées par adulte, pas le prix du jour"
    )
    booking_url: str | None = Field(description="Lien d'achat, avec le prix exact du moment")
    warnings: list[str]


class Card(BaseModel):
    """Un champ absent veut dire « non trouvé dans la source », pas « aucun »."""

    name: str
    region: str = Field(description="Région, ou France pour une carte nationale")
    kind: Literal["carte", "abonnement", "sociale"]
    age_min: int | None = None
    age_max: int | None = Field(None, description="Inclus")
    price: str | None = None
    validity: str | None = None
    discount: str | None = None
    companions: str | None = None
    trains: str | None = None
    conditions: str | None = None
    url: str = Field(description="Page officielle ou conditions générales")
    terms: str | None = Field(None, description="Référence dans les conditions générales")
    confirmed: bool = Field(True, description="Faux : vue seulement sur un site tiers")
    checked: dt.date = Field(description="Date de vérification de la fiche")


class CardList(BaseModel):
    cards: list[Card]
    warnings: list[str]
