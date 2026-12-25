"""Exposition MCP des recherches de trains (transport stdio)."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from sncf_mcp.booking import vendor_store
from sncf_mcp.cards import card_store
from sncf_mcp.download import Downloader
from sncf_mcp.errors import SncfError
from sncf_mcp.models import (
    Board,
    CardList,
    Connection,
    Destinations,
    Disruptions,
    JourneyList,
    MeetingPoints,
    Prices,
    StationList,
    Timetable,
    TrainDetails,
)
from sncf_mcp.platforms import PlatformStore
from sncf_mcp.prices import fare_store
from sncf_mcp.realtime import RealtimeStore
from sncf_mcp.schedule import ScheduleStore
from sncf_mcp.service import TrainService

GTFS_URL = "https://eu.ftp.opendatasoft.com/sncf/plandata/Export_OpenData_SNCF_GTFS_NewTripId.zip"
UPDATES_URL = "https://proxy.transport.data.gouv.fr/resource/sncf-gtfs-rt-trip-updates"
ALERTS_URL = "https://proxy.transport.data.gouv.fr/resource/sncf-gtfs-rt-service-alerts"

PLATFORMS_URL = "https://proxy.transport.data.gouv.fr/resource/sncf-siri-lite-estimated-timetable"
VENDOR_IDS_URL = "https://raw.githubusercontent.com/trainline-eu/stations/master/stations.csv"
CARDS_URL = "https://raw.githubusercontent.com/guenichone/sncf-mcp/main/src/sncf_mcp/cards.toml"
_FARES = "https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/{}/exports/csv"
TGV_FARES_URL = _FARES.format("tarifs-tgv-inoui-ouigo")
INTERCITES_FARES_URL = _FARES.format("tarifs-intercites")

INSTRUCTIONS = """Trains SNCF (TGV, Intercités, TER, OUIGO) : horaires et temps réel.
- « Quel train de A à B ? » : sncf_plan_journey, même pour un trajet direct.
- Tableau d'une gare : sncf_get_departures ou sncf_get_arrivals.
- Suivre un train dont on connaît le numéro : sncf_get_train.
- Premier ou dernier train, fiche horaire de la journée : sncf_get_timetable.
- « Vais-je avoir ma correspondance ? » : sncf_check_connection.
- Retards et suppressions en ce moment : sncf_get_disruptions.
- « Où aller en moins de 2 h ? » : sncf_explore_destinations.
- « Où se retrouver ? » entre plusieurs villes : sncf_find_meeting_point.
- « Combien ça coûte ? » : sncf_get_prices, une fourchette. N'annonce jamais le plancher comme
  le prix du billet : le prix exact est sur `booking_url`.
- Cartes de réduction (âge, prix, conditions) : sncf_list_discount_cards.
- Avant de parler prix ou réservation, demande l'âge des voyageurs et leurs cartes ou
  abonnements s'ils sont inconnus, et passe-les dans `ages` et `discount_cards`.
- Réserver : donne le `booking_url` du trajet choisi. Tu ne peux pas acheter toi-même.
Règles : signale toujours retards, suppressions, `warnings`, `notes` et `messages` utiles. Le
statut 'scheduled' veut dire horaire théorique, sans confirmation temps réel : dis-le. Un mode
« Car » est un autocar. En cas d'erreur, n'invente jamais un horaire. Les voies
peuvent changer : rappelle de vérifier l'écran en gare. Les places disponibles sont inconnues."""

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

StationName = Annotated[
    str,
    Field(
        min_length=2,
        max_length=100,
        description="Gare ('Uckange'), ville à plusieurs gares ('Paris') ou code UIC ('87191130')",
    ),
]
When = Annotated[
    str | None,
    Field(description="Date et heure ISO, heure de Paris : 2026-12-25T14:30. Vide = maintenant"),
]
Day = Annotated[str | None, Field(description="Jour ISO : 2026-12-25. Vide = aujourd'hui")]
TrainNumber = Annotated[str, Field(pattern=r"^\d{1,6}$", description="Numéro : '88509'")]
Ages = Annotated[
    list[Annotated[int, Field(ge=0, le=120)]] | None,
    Field(max_length=9, description="Âge de chaque voyageur, pour le lien. Vide = 1 adulte"),
]
DiscountCards = Annotated[
    list[Annotated[str, Field(min_length=3, max_length=60)]] | None,
    Field(max_length=5, description="Cartes et abonnements : 'Carte Avantage Jeune', 'Fluo'..."),
]
TrainsOnly = Annotated[bool, Field(description="Vrai : exclut les autocars")]
BoardLimit = Annotated[int, Field(ge=1, le=50, description="Nombre maximum de trains")]


async def _guard[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except SncfError as error:
        raise ToolError(str(error)) from error


def create_server(service: TrainService, downloader: Downloader) -> MCPServer:
    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        warm_up = asyncio.create_task(service.warm_up())
        try:
            yield
        finally:
            warm_up.cancel()
            await asyncio.gather(warm_up, return_exceptions=True)
            await downloader.aclose()

    mcp = MCPServer("sncf_mcp", instructions=INSTRUCTIONS, lifespan=lifespan, log_level="WARNING")

    @mcp.tool(title="Chercher une gare", annotations=READ_ONLY)
    async def sncf_search_stations(
        query: StationName, limit: Annotated[int, Field(ge=1, le=25)] = 10
    ) -> StationList:
        """Cherche des gares par nom et renvoie leurs codes. Tolère les fautes de frappe."""
        return await _guard(service.search_stations(query, limit))

    @mcp.tool(title="Prochains départs", annotations=READ_ONLY)
    async def sncf_get_departures(
        station: StationName, from_datetime: When = None, limit: BoardLimit = 10
    ) -> Board:
        """Prochains départs d'une gare : retards, trains ajoutés et supprimés compris."""
        return await _guard(service.board(station, "departures", from_datetime, limit))

    @mcp.tool(title="Prochaines arrivées", annotations=READ_ONLY)
    async def sncf_get_arrivals(
        station: StationName, from_datetime: When = None, limit: BoardLimit = 10
    ) -> Board:
        """Prochaines arrivées dans une gare, avec la provenance de chaque train.

        `origin` est le premier arrêt du train. Pour « le prochain train venant de X »,
        préférer sncf_plan_journey, qui tient compte des arrêts intermédiaires.
        """
        return await _guard(service.board(station, "arrivals", from_datetime, limit))

    @mcp.tool(title="Itinéraire en train", annotations=READ_ONLY)
    async def sncf_plan_journey(
        origin: StationName,
        destination: StationName,
        datetime: When = None,
        arrive_by: Annotated[
            bool, Field(description="Vrai : `datetime` est l'heure d'arrivée au plus tard")
        ] = False,
        max_transfers: Annotated[
            int, Field(ge=0, le=5, description="0 = trains directs seulement")
        ] = 3,
        min_change_minutes: Annotated[
            int, Field(ge=1, le=120, description="Temps minimum pour changer de train")
        ] = 5,
        trains_only: TrainsOnly = False,
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
        ages: Ages = None,
        discount_cards: DiscountCards = None,
    ) -> JourneyList:
        """Trajets entre deux gares ou villes, correspondances et temps réel compris."""
        return await _guard(
            service.journeys(
                origin,
                destination,
                datetime,
                arrive_by,
                max_transfers,
                min_change_minutes,
                trains_only,
                limit,
                ages,
                discount_cards,
            )
        )

    @mcp.tool(title="Détail d'un train", annotations=READ_ONLY)
    async def sncf_get_train(number: TrainNumber, date: Day = None) -> TrainDetails:
        """Tous les arrêts d'un train un jour donné, avec retards et arrêts supprimés."""
        return await _guard(service.train(number, date))

    @mcp.tool(title="Fiche horaire", annotations=READ_ONLY)
    async def sncf_get_timetable(
        origin: StationName,
        destination: StationName,
        date: Day = None,
        trains_only: TrainsOnly = False,
    ) -> Timetable:
        """Tous les trains directs d'une journée, avec le premier et le dernier."""
        return await _guard(service.timetable(origin, destination, date, trains_only))

    @mcp.tool(title="Prix et lien d'achat", annotations=READ_ONLY)
    async def sncf_get_prices(
        origin: StationName,
        destination: StationName,
        datetime: When = None,
        travel_class: Annotated[
            Literal["1", "2"] | None, Field(description="Vide = les deux")
        ] = None,
        ages: Ages = None,
        discount_cards: DiscountCards = None,
    ) -> Prices:
        """Fourchette de prix d'un trajet (TGV, OUIGO, Intercités) et lien vers le prix exact."""
        return await _guard(
            service.prices(origin, destination, datetime, travel_class, ages, discount_cards)
        )

    @mcp.tool(title="Cartes de réduction", annotations=READ_ONLY)
    async def sncf_list_discount_cards(
        age: Annotated[int | None, Field(ge=0, le=120, description="Âge du voyageur")] = None,
        region: Annotated[
            str | None,
            Field(max_length=60, description="'Grand Est' ; les cartes nationales restent listées"),
        ] = None,
        query: Annotated[str | None, Field(max_length=60, description="Nom : 'fluo'")] = None,
    ) -> CardList:
        """Cartes et abonnements : âge, prix, validité, réduction, conditions et lien officiel."""
        return await _guard(service.discount_cards(age, region, query))

    @mcp.tool(title="Vérifier une correspondance", annotations=READ_ONLY)
    async def sncf_check_connection(
        first_train: TrainNumber,
        second_train: TrainNumber,
        station: StationName,
        date: Day = None,
        min_change_minutes: Annotated[int, Field(ge=1, le=120)] = 5,
        final_destination: Annotated[
            str | None,
            Field(max_length=100, description="Pour proposer d'autres trains si ça ne passe pas"),
        ] = None,
    ) -> Connection:
        """Dit si une correspondance tient, retards compris, et propose des solutions sinon."""
        return await _guard(
            service.connection(
                first_train, second_train, station, date, min_change_minutes, final_destination
            )
        )

    @mcp.tool(title="Perturbations en cours", annotations=READ_ONLY)
    async def sncf_get_disruptions(
        station: Annotated[
            str | None, Field(max_length=100, description="Vide = toute la France")
        ] = None,
        min_delay_minutes: Annotated[int, Field(ge=1, le=600)] = 5,
        limit: BoardLimit = 15,
    ) -> Disruptions:
        """Trains supprimés, raccourcis ou en retard en ce moment, dans une gare ou en France."""
        return await _guard(service.disruptions(station, min_delay_minutes, limit))

    @mcp.tool(title="Idées de destinations", annotations=READ_ONLY)
    async def sncf_explore_destinations(
        origin: StationName,
        date: Day = None,
        max_minutes: Annotated[int, Field(ge=5, le=1440, description="Durée maximale")] = 120,
        trains_only: TrainsOnly = True,
        limit: BoardLimit = 20,
    ) -> Destinations:
        """Gares accessibles en train direct depuis une gare, en moins d'une durée donnée."""
        return await _guard(service.destinations(origin, date, max_minutes, trains_only, limit))

    @mcp.tool(title="Point de rendez-vous", annotations=READ_ONLY)
    async def sncf_find_meeting_point(
        origins: Annotated[
            list[StationName], Field(min_length=2, max_length=6, description="Gares de départ")
        ],
        from_datetime: When = None,
        trains_only: TrainsOnly = True,
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> MeetingPoints:
        """Gares où plusieurs personnes parties de villes différentes se retrouvent au plus tôt."""
        return await _guard(service.meeting_points(origins, from_datetime, trains_only, limit))

    return mcp


def cache_dir() -> Path:
    custom = os.environ.get("SNCF_MCP_CACHE_DIR")
    if custom:
        return Path(custom).expanduser()
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "sncf-mcp"


def build_service(downloader: Downloader) -> TrainService:
    env = os.environ
    return TrainService(
        ScheduleStore(downloader, env.get("SNCF_GTFS_URL", GTFS_URL), cache_dir()),
        RealtimeStore(
            downloader,
            env.get("SNCF_TRIP_UPDATES_URL", UPDATES_URL),
            env.get("SNCF_ALERTS_URL", ALERTS_URL),
        ),
        [
            fare_store(
                downloader,
                env.get("SNCF_TGV_FARES_URL", TGV_FARES_URL),
                cache_dir() / "prix-tgv.csv",
            ),
            fare_store(
                downloader,
                env.get("SNCF_INTERCITES_FARES_URL", INTERCITES_FARES_URL),
                cache_dir() / "prix-intercites.csv",
            ),
        ],
        PlatformStore(downloader, env.get("SNCF_PLATFORMS_URL", PLATFORMS_URL)),
        vendor_store(
            downloader, env.get("SNCF_VENDOR_IDS_URL", VENDOR_IDS_URL), cache_dir() / "gares.csv"
        ),
        card_store(downloader, env.get("SNCF_CARDS_URL", CARDS_URL), cache_dir() / "cartes.toml"),
    )


def main() -> None:
    downloader = Downloader()
    create_server(build_service(downloader), downloader).run("stdio")
