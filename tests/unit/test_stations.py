import pytest

from sncf_mcp.errors import SncfError
from sncf_mcp.schedule import Station, parse
from sncf_mcp.stations import StationIndex, normalize
from tests.fake_sncf import METZ, TRAINS, UCKANGE, gtfs


@pytest.fixture(scope="module")
def index():
    return StationIndex(parse(gtfs()).stations)


def test_normalisation():
    assert normalize("Saint-Dié-des-Vosges") == normalize("st die des vosges")


def test_nom_exact_prefere_aux_voisins(index):
    # « Metz Nord » existe aussi, mais « Metz » est sans ambiguïté.
    assert index.resolve("metz").ids == {METZ}


def test_code_uic(index):
    assert index.resolve("87191130").name == "Uckange"
    with pytest.raises(SncfError, match="Aucune gare avec le code"):
        index.resolve("99999999")


def test_ville_a_plusieurs_gares(index):
    assert {s.name for s in index.resolve("Paris").stations} == {"Paris Est", "Paris Gare de Lyon"}
    assert len(index.resolve("Lille").stations) == 2


def test_gares_eloignees_de_meme_nom_demande_au_lieu_de_deviner(index):
    with pytest.raises(SncfError) as caught:
        index.resolve("Saint")
    assert "Saint-Louis [87000001]" in str(caught.value)
    assert "Saint-Malo [87000002]" in str(caught.value)


def test_debut_de_nom_unique_accepte(index):
    assert index.resolve("Lyon").stations[0].name == "Lyon Part Dieu"


def test_faute_de_frappe_suggeree_sans_choisir(index):
    with pytest.raises(SncfError, match=r"Vouliez-vous dire : Uckange \[87191130\]"):
        index.resolve("Ucange")
    assert [s.id for s in index.search("Ucange", 5)] == [UCKANGE]


@pytest.mark.parametrize("query", ["Zzyzx", "..."])
def test_gare_inexistante(index, query):
    with pytest.raises(SncfError):
        index.resolve(query)
    assert index.search(query, 5) == []


def test_recherche_exacte_en_premier():
    tram = ("1", "TramTrain", [("87192070", "08:00", "08:00"), (UCKANGE, "09:00", "09:00")])
    index = StationIndex(parse(gtfs(trains=[*TRAINS, tram])).stations)
    assert index.resolve("Metz").ids == {METZ}
    assert [s.name for s in index.search("metz", 5)] == ["Metz", "Metz Nord"]


def test_deux_gares_voisines_ne_cachent_pas_une_homonyme_eloignee():
    def at(uic, name, lat, traffic):
        return Station(uic, name, lat, 2.0, traffic)

    towns = [at("1", "Villers Nord", 48.0, 50), at("2", "Villers Sud", 48.01, 40)]
    far = at("3", "Villers Plage", 44.0, 45)
    assert len(StationIndex({s.id: s for s in towns}).resolve("Villers").stations) == 2
    with pytest.raises(SncfError, match="Plusieurs gares"):
        StationIndex({s.id: s for s in [*towns, far]}).resolve("Villers")
