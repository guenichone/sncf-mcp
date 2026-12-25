import os
import tomllib
from datetime import date, timedelta
from pathlib import Path

import pytest

from sncf_mcp.cards import bundled, find, parse, select
from sncf_mcp.errors import SourceError
from sncf_mcp.models import Card
from tests.fake_sncf import noon

CARDS = bundled()
FILE = Path(__file__).parents[2] / "src/sncf_mcp/cards.toml"


def entries(path):
    return {entry["name"]: entry for entry in tomllib.loads(path.read_text("utf-8"))["card"]}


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
        b'url="https://www.ter.sncf.com/neuve"\nchecked=2026-12-25\n'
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


def test_aucune_fiche_livree_ecartee():
    for name, entry in entries(FILE).items():
        assert name in names(CARDS), f"{name} : lien non officiel, texte trop long ou suspect"
        assert entry.keys() <= Card.model_fields.keys(), f"{name} : champ inconnu"
        assert entry["checked"] <= date.today(), f"{name} : date future"


@pytest.mark.parametrize(
    "trap",
    [
        'url="https://www.ter.sncf.com.pirate.example/x"',
        'url="https://www.ter.sncf.com@pirate.example/x"',
        "url='https://pirate.example\\@www.ter.sncf.com/x'",
        'url="http://www.ter.sncf.com/x"',
        'conditions="Payez sur pirate.example"',
        'conditions="Voir //pirate"',
        'conditions="<b>gratuit</b>"',
        'conditions="Bon\\u200bjour"',
        'conditions="Ligne\\nsuivante"',
        f'conditions="{"a" * 501}"',
    ],
)
def test_fiche_piegee_ecartee_sans_bloquer_les_autres(trap):
    def fiche(name, extra):
        url = "" if extra.startswith("url") else 'url="https://www.ter.sncf.com/x"\n'
        return f'[[card]]\nname="{name}"\nregion="France"\nkind="carte"\n{url}{extra}\n'

    good, bad = (
        fiche("Bonne", "checked=2026-12-25"),
        fiche("Piège", trap) + "checked=2026-12-25\n",
    )
    assert names(parse((bad + good).encode())) == {"Bonne"}


def losses(before, after):
    for name, old in before.items():
        new = after.get(name)
        if new is None:
            yield f"{name} : fiche disparue"
            continue
        yield from (f"{name} : {field} effacé" for field in old.keys() - new.keys() - {"confirmed"})
        if new["checked"] < old["checked"]:
            yield f"{name} : date reculée"


@pytest.mark.skipif("CARDS_BEFORE" not in os.environ, reason="comparaison faite sur les PR")
def test_rien_de_perdu():
    assert list(losses(entries(Path(os.environ["CARDS_BEFORE"])), entries(FILE))) == []


def test_pertes_reconnues():
    old = {"a": {"price": "1 €", "checked": date(2026, 12, 2)}, "b": {"checked": date(2026, 1, 1)}}
    new = {"a": {"checked": date(2026, 12, 1)}}
    assert len(list(losses(old, new))) == 3
    assert list(losses(old, old)) == []
