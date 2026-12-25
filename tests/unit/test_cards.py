from datetime import timedelta

import pytest

from sncf_mcp.cards import bundled, find, parse, select
from sncf_mcp.errors import SourceError
from tests.fake_sncf import noon

CARDS = bundled()


def names(cards):
    return {c.name for c in cards}


def test_fiches_livrees_completes():
    assert len(CARDS) >= 30
    assert len(names(CARDS)) == len(CARDS)
    for card in CARDS:
        assert card.url.startswith("https://"), card.name
        assert card.discount or card.conditions, card.name
        assert (card.age_min or 0) <= (card.age_max or 200), card.name


@pytest.mark.parametrize(
    ("age", "expected", "excluded"),
    [
        (25, "Carte Fluo Jeune", "Carte Fluo"),
        (26, "Carte Fluo", "Carte Fluo Jeune"),
        (27, "Carte Avantage Jeune", "Carte Avantage Senior"),
        (59, "Carte Avantage Adulte", "Carte Avantage Senior"),
        (60, "Carte Avantage Senior", "Carte Avantage Adulte"),
    ],
)
def test_limites_d_age_incluses(age, expected, excluded):
    found = names(select(CARDS, age=age, region="Grand Est"))
    assert expected in found
    assert excluded not in found


def test_region_garde_les_cartes_nationales():
    regions = {c.region for c in select(CARDS, region="grand est")}
    assert regions == {"Grand Est", "France"}
    assert names(select(CARDS, query="fluo jeune")) == {"Carte Fluo Jeune"}


@pytest.mark.parametrize(
    ("said", "card"),
    [
        ("Fluo Grand Est", "Carte Fluo"),
        ("carte fluo", "Carte Fluo"),
        ("Carte Fluo Jeune", "Carte Fluo Jeune"),
        ("avantage adulte", "Carte Avantage Adulte"),
        ("Carte Avantage Senior TGV INOUI", "Carte Avantage Senior"),
        ("MAX JEUNE", "Abonnement MAX JEUNE"),
        ("illico liberté", "Carte illico LIBERTÉ"),
        ("Carte Avantage", None),  # laquelle ? on ne devine pas
        ("Carte Bidon", None),
        ("Carte +", "Carte +"),
        ("Carte", None),
    ],
)
def test_carte_citee_librement(said, card):
    found = find(CARDS, said)
    assert (found.name if found else None) == card


async def test_fiche_corrigee_en_ligne_prise_en_compte(sncf, service):
    sncf.cards = (
        b'[[card]]\nname="Neuve"\nregion="France"\nkind="carte"\ndiscount="99 %"\n'
        b'url="https://exemple.fr"\nchecked=2026-12-25\n'
    )
    assert names((await service.discount_cards(None, None, None)).cards) == {"Neuve"}


@pytest.mark.parametrize("broken", [404, b"pas du toml [", b"[[card]]\nname='x'\n"])
async def test_copie_livree_si_la_version_en_ligne_manque(sncf, service, broken):
    sncf.cards = broken
    assert len((await service.discount_cards(None, None, None)).cards) == len(CARDS)


async def test_vieille_fiche_signalee(service):
    service._clock = lambda: noon() + timedelta(days=200)
    found = await service.discount_cards(30, "Grand Est", "fluo")
    assert "plus de 6 mois" in found.warnings[1]


def test_fiches_illisibles_refusees():
    with pytest.raises(SourceError):
        parse(b"")


async def test_regles_de_la_carte_rappelees_avec_les_prix(service):
    found = await service.prices("Uckange", "Nancy", None, None, None, ["Fluo Grand Est"])
    assert "50 % tous les jours" in found.warnings[-1]
    assert "carte-fluo" in found.warnings[-1]


async def test_region_inconnue_expliquee(service):
    found = await service.discount_cards(62, "Lorraine", None)
    assert "Grand Est" in found.warnings[-1]
    assert len((await service.discount_cards(62, "Grand Est", None)).warnings) == 1
