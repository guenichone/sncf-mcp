"""Bout en bout : client MCP -> serveur lancé en sous-processus (stdio) -> HTTP."""

import os
import sys

import pytest
from mcp import Client, StdioServerParameters

from sncf_mcp.times import now
from tests.fake_sncf import add_alert, add_update, gtfs, late

NAMES = {
    "sncf_search_stations",
    "sncf_get_departures",
    "sncf_get_arrivals",
    "sncf_plan_journey",
    "sncf_get_train",
    "sncf_get_timetable",
    "sncf_check_connection",
    "sncf_get_prices",
    "sncf_list_discount_cards",
    "sncf_get_disruptions",
    "sncf_explore_destinations",
    "sncf_find_meeting_point",
}


@pytest.fixture
def server(sncf, tmp_path):
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "SYSTEMROOT"}}
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "sncf_mcp"],
            env={
                **env,
                "NO_PROXY": "*",
                "SNCF_GTFS_URL": f"{sncf.url}/gtfs",
                "SNCF_TRIP_UPDATES_URL": f"{sncf.url}/updates",
                "SNCF_ALERTS_URL": f"{sncf.url}/alerts",
                "SNCF_TGV_FARES_URL": f"{sncf.url}/tgv_fares",
                "SNCF_INTERCITES_FARES_URL": f"{sncf.url}/intercites_fares",
                "SNCF_PLATFORMS_URL": f"{sncf.url}/platforms",
                "SNCF_VENDOR_IDS_URL": f"{sncf.url}/vendor_ids",
                "SNCF_CARDS_URL": f"{sncf.url}/cards",
                "SNCF_MCP_CACHE_DIR": str(tmp_path / "cache"),
            },
        ),
        read_timeout_seconds=30,
    )


async def test_outils_exposes_en_lecture_seule(server):
    async with server as mcp:
        tools = (await mcp.list_tools()).tools
    assert {t.name for t in tools} == NAMES
    for tool in tools:
        assert tool.annotations.read_only_hint
        assert tool.description
        assert tool.output_schema


async def test_parcours_complet(sncf, server):
    """Une journée d'usage : tous les outils répondent, avec retard, suppression et message."""
    add_update(sncf.updates, "88509", late("88509", 12))
    add_update(sncf.updates, "88511", late("88511", 0), cancelled=True)
    add_alert(sncf.alerts, "88509", "Signalisation")
    at = "2026-12-25T11:42"
    day = "2026-12-25"
    calls = {
        "sncf_search_stations": {"query": "Ucange"},
        "sncf_get_departures": {"station": "Uckange", "from_datetime": at},
        "sncf_get_arrivals": {"station": "Uckange", "from_datetime": at},
        "sncf_plan_journey": {"origin": "Nancy", "destination": "Uckange", "datetime": at},
        "sncf_get_train": {"number": "88511", "date": day},
        "sncf_get_timetable": {"origin": "Metz", "destination": "Uckange", "date": day},
        "sncf_check_connection": {
            "first_train": "2650",
            "second_train": "88509",
            "station": "Metz",
            "date": day,
        },
        "sncf_get_prices": {
            "origin": "Metz",
            "destination": "Paris",
            "datetime": at,
            "ages": [30, 9],
        },
        "sncf_list_discount_cards": {"age": 30, "region": "Grand Est"},
        "sncf_explore_destinations": {"origin": "Metz", "date": day},
        "sncf_find_meeting_point": {"origins": ["Nancy", "Paris"], "from_datetime": at},
    }
    async with server as mcp:
        results = {}
        for tool, arguments in calls.items():
            result = await mcp.call_tool(tool, arguments)
            assert not result.is_error, (tool, result.content)
            results[tool] = result.structured_content
    assert set(results) == NAMES - {"sncf_get_disruptions"}  # dépend de l'heure réelle
    assert results["sncf_search_stations"]["stations"] == [{"id": "87191130", "name": "Uckange"}]
    arrivals = results["sncf_get_arrivals"]["trains"]
    assert [(t["number"], t["status"], t["delay_minutes"]) for t in arrivals[:2]] == [
        ("88734", "scheduled", 0),
        ("88509", "delayed", 12),
    ]
    assert arrivals[1]["time"] == "2026-12-25T13:02:00+01:00"
    assert arrivals[1]["messages"] == ["Signalisation"]
    assert results["sncf_get_prices"]["fares"][0]["lowest_price"] == 16.0
    assert "thetrainline.com" in results["sncf_plan_journey"]["journeys"][0]["booking_url"]
    assert results["sncf_get_train"]["status"] == "cancelled"
    assert results["sncf_check_connection"]["verdict"] == "ok"


async def test_valeurs_par_defaut_utilisent_l_heure_actuelle(sncf, server):
    today = now().date()
    sncf.gtfs = gtfs(days=[today])
    async with server as mcp:
        train = await mcp.call_tool("sncf_get_train", {"number": "88509"})
        troubles = await mcp.call_tool("sncf_get_disruptions", {})
    assert train.structured_content["date"] == today.isoformat()
    assert train.structured_content["found"]
    assert troubles.structured_content["place"] == "France entière"


async def test_faute_de_frappe_corrigible_par_le_modele(server):
    call = {"station": "Ucange", "from_datetime": "2026-12-25T11:42"}
    async with server as mcp:
        failed = await mcp.call_tool("sncf_get_departures", call)
    assert failed.is_error
    assert "Uckange [87191130]" in failed.content[0].text


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("sncf_get_departures", {"station": "Uckange", "limit": 0}),
        ("sncf_get_departures", {"station": "U"}),
        ("sncf_get_train", {"number": "88509; DROP"}),
        ("sncf_plan_journey", {"origin": "Nancy", "destination": "Metz", "max_transfers": -1}),
        ("sncf_find_meeting_point", {"origins": ["Metz"]}),
    ],
)
async def test_arguments_invalides_refuses(server, tool, arguments):
    async with server as mcp:
        assert (await mcp.call_tool(tool, arguments)).is_error


async def test_panne_annoncee_puis_reprise_sans_redemarrage(sncf, server):
    good, sncf.gtfs = sncf.gtfs, 404
    call = {"station": "Uckange", "from_datetime": "2026-12-25T11:42"}
    async with server as mcp:
        failed = await mcp.call_tool("sncf_get_departures", call)
        assert failed.is_error
        assert "indisponibles" in failed.content[0].text
        sncf.gtfs = good
        assert not (await mcp.call_tool("sncf_get_departures", call)).is_error
