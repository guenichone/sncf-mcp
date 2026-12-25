from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from sncf_mcp.booking import booking_url
from sncf_mcp.booking import parse as vendor_parse
from sncf_mcp.errors import SncfError, SourceError
from sncf_mcp.prices import parse
from tests.fake_sncf import METZ, NANCY, PARIS_EST, UCKANGE, VENDOR_IDS

AT = "2026-12-26T10:00"


IDS = vendor_parse(VENDOR_IDS)


def test_lien_identique_a_celui_verifie_a_la_main():
    """Ce format a été ouvert dans un navigateur : Uckange -> Nancy, avec les prix."""
    assert booking_url(IDS, UCKANGE, NANCY, datetime.fromisoformat(AT)) == (
        "https://www.thetrainline.com/book/results?journeySearchType=single"
        "&origin=urn%3Atrainline%3Ageneric%3Aloc%3A815"
        "&destination=urn%3Atrainline%3Ageneric%3Aloc%3A2312"
        "&outwardDate=2026-12-26T10%3A00%3A00&outwardDateType=departAfter"
        "&passengers%5B%5D=1996-01-01"
    )


def test_ages_transmis_au_jour_du_voyage():
    link = booking_url(IDS, METZ, PARIS_EST, datetime(2027, 1, 16, 8), [40, 10, 70])
    assert parse_qs(urlsplit(link).query)["passengers[]"] == [
        "1987-01-01",
        "2017-01-01",
        "1957-01-01",
    ]


def test_table_des_gares():
    assert IDS["8200100"] == 8604  # sans code SNCF à 8 chiffres
    assert "8768600" not in IDS  # gare non vendue
    with pytest.raises(SourceError):
        vendor_parse(b"id;uic\n1;2\n")


def test_pas_de_lien_plutot_qu_un_lien_faux():
    assert booking_url(IDS, "00000000", NANCY, datetime.fromisoformat(AT)) is None


async def test_liens_en_panne_les_horaires_restent(sncf, service):
    sncf.vendor_ids = 503
    found = await service.journeys("Metz", "Uckange", None, False, 3, 5, False, 1)
    assert found.journeys[0].booking_url is None
    assert "Liens d'achat indisponibles" in found.warnings[-1]


async def test_carte_prix_reduit_d_abord_et_consigne_pour_la_page(service):
    found = await service.prices("Metz", "Paris", AT, "2", [20], ["Carte Avantage Jeune"])
    assert [(f.profile, f.lowest_price) for f in found.fares] == [
        ("Tarif Avantage", 14.3),
        ("Tarif Normal", 16.0),
        ("Tarif Normal", 20.5),
    ]
    assert "ajouter « Carte Avantage Jeune »" in found.warnings[-2]
    assert found.warnings[-1].startswith("Carte Avantage Jeune. Réduction : 30 %")


async def test_carte_sans_tarif_publie_annoncee(service):
    found = await service.prices("Metz", "Paris", AT, "2", None, ["Fluo Grand Est"])
    assert {f.profile for f in found.fares} == {"Tarif Normal"}
    assert "Aucun tarif réduit publié" in found.warnings[0]


async def test_chaque_trajet_a_son_lien(service):
    found = await service.journeys("Metz", "Lyon", None, False, 3, 5, False, 1)
    query = parse_qs(urlsplit(found.journeys[0].booking_url).query)
    assert query["outwardDate"] == ["2026-12-25T13:00:00"]


async def test_fourchettes_sans_carte_tarif_normal_seulement(service):
    found = await service.prices("Metz", "Paris", AT, None)
    assert [(f.carrier, f.travel_class, f.profile, f.lowest_price) for f in found.fares] == [
        ("OUIGO", "2", "Tarif Normal", 16.0),
        ("TGV INOUI", "2", "Tarif Normal", 20.5),
        ("TGV INOUI", "1", "Tarif Normal", 24.5),
    ]
    assert found.booking_url
    [warning] = found.warnings
    assert "pas le prix de ce train" in warning


async def test_filtre_par_classe_et_intercites(service):
    assert len((await service.prices("Metz", "Paris", AT, "1")).fares) == 1
    [fare] = (await service.prices("Nancy", "Lyon", AT, None)).fares
    assert (fare.carrier, fare.highest_price) == ("Intercités (assise)", 45.5)


async def test_ter_sans_prix_publie_mais_avec_lien(service):
    found = await service.prices("Uckange", "Nancy", AT, None)
    assert found.fares == []
    assert "Pas de prix publié" in found.warnings[0]
    assert found.booking_url


async def test_panne_des_prix_ne_bloque_rien(sncf, service):
    sncf.tgv_fares = 503
    found = await service.prices("Nancy", "Lyon", AT, None)
    assert len(found.fares) == 1
    assert "Prix SNCF indisponibles" in found.warnings[0]


async def test_meme_gare_refusee(service):
    with pytest.raises(SncfError, match="même gare"):
        await service.prices("Metz", "Metz", AT, None)


@pytest.mark.parametrize("content", [b"", b"a;b\n1;2\n", b"\xff\xfe"])
def test_fichier_de_prix_abime_refuse(content):
    with pytest.raises(SourceError):
        parse(content)


async def test_trajet_publie_dans_un_seul_sens(service):
    """Cas réel : Limoges -> Paris est publié, Paris -> Limoges ne l'est pas."""
    [fare] = (await service.prices("Lyon", "Nancy", AT, None)).fares
    assert (fare.from_station, fare.to_station) == ("Lyon Part Dieu", "Nancy")
    assert fare.lowest_price == 15.0
