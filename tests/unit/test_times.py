from datetime import date

import pytest

from sncf_mcp.errors import SncfError
from sncf_mcp.times import parse_input, service_day_start, to_local


def test_heure_sans_fuseau_lue_comme_heure_de_paris():
    assert parse_input("2026-12-25T14:30").isoformat() == "2026-12-25T14:30:00+01:00"
    assert parse_input("2026-07-14T14:30").isoformat() == "2026-07-14T14:30:00+02:00"


def test_heure_utc_convertie():
    assert parse_input("2026-12-25T13:30:00Z").isoformat() == "2026-12-25T14:30:00+01:00"


@pytest.mark.parametrize("value", ["demain", "25/12/2026 14:30", "", "2026-13-01T10:00"])
def test_date_invalide_refusee(value):
    with pytest.raises(SncfError, match="Date invalide"):
        parse_input(value)


def test_date_sans_heure_refusee_plutot_que_minuit():
    with pytest.raises(SncfError, match="Heure manquante"):
        parse_input("2026-12-25")


@pytest.mark.parametrize("day", [date(2026, 12, 25), date(2027, 3, 28), date(2026, 10, 25)])
def test_un_train_de_14h_part_a_14h_meme_un_jour_de_changement_d_heure(day):
    assert to_local(service_day_start(day) + 14 * 3600).strftime("%d %H:%M") == f"{day:%d} 14:00"
