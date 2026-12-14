import pytest

from jobsearch.eligibility import Rules, decide, distance_km, settle_remote

RULES = Rules(radius_km=30, radius_target_company_km=70, exclusions=("Praktik", "Werkstudent", "Duales Studium"))


@pytest.mark.parametrize(
    "title, distance, target, homeoffice, expected",
    [
        ("Projektingenieur", 5, False, False, "eligible"),
        ("Projektingenieur", 30, False, False, "eligible"),
        ("Projektingenieur", 45, False, False, "ineligible"),
        ("Projektingenieur", 45, True, False, "eligible"),
        ("Projektingenieur", 69, True, False, "eligible"),
        ("Projektingenieur", 75, True, False, "ineligible"),
        ("Projektingenieur", 400, False, True, "unclear"),
        ("Projektingenieur", None, False, False, "unclear"),
        ("Pflichtpraktikum Vertrieb", 5, False, False, "ineligible"),
        ("WERKSTUDENT Datenanalyse", 5, True, True, "ineligible"),
        ("Duales Studium Informatik", 5, False, False, "ineligible"),
    ],
)
def test_decide(title, distance, target, homeoffice, expected):
    assert decide(RULES, title, distance, target, homeoffice).eligibility == expected


WIDE_JOBS_CH = Rules(30, 70, ("Praktik",), radius_jobs_ch_km=80)


@pytest.mark.parametrize(
    "source, distance, target, expected",
    [
        ("jobs_ch", 60, False, "eligible"),
        ("jobs_ch", 80, False, "eligible"),
        ("jobs_ch", 85, False, "ineligible"),
        ("jobs_ch", 75, True, "eligible"),  # the wider of the two radii counts for a Target company
        ("bundesagentur", 60, False, "ineligible"),
        ("indeed", 60, False, "ineligible"),
        (None, 60, False, "ineligible"),
    ],
)
def test_jobs_ch_has_its_own_radius(source, distance, target, expected):
    assert decide(WIDE_JOBS_CH, "Musterplaner", distance, target, False, source).eligibility == expected


def test_without_a_jobs_ch_radius_jobs_ch_uses_the_normal_one():
    assert decide(RULES, "Musterplaner", 45, False, False, "jobs_ch").reason == "Entfernung 45 km"


def test_exclusions_also_hold_within_the_jobs_ch_radius():
    assert decide(WIDE_JOBS_CH, "Praktikum", 60, False, False, "jobs_ch").eligibility == "ineligible"


def test_reason_names_the_matching_exclusion():
    assert decide(RULES, "Praktikant Marketing", 1, False, False).reason == "Ausschlussliste: Praktik"


@pytest.mark.parametrize(
    "text, fully_remote",
    [
        ("Die Stelle ist zu 100% remote möglich.", True),
        ("Sie arbeiten 100 % Homeoffice.", True),
        ("Arbeiten Sie vollständig remote aus ganz Deutschland.", True),
        ("komplett im Homeoffice", True),
        ("ortsunabhängiges Arbeiten", True),
        ("Wir sind ein Remote-First-Unternehmen", True),
        ("Bis zu 3 Tage Homeoffice pro Woche", False),
        ("Hybrides Arbeiten mit Remote-Anteil", False),
        ("Mobiles Arbeiten nach Absprache", False),
    ],
)
def test_settle_remote(text, fully_remote):
    assert settle_remote(text).eligibility == ("unclear" if fully_remote else "ineligible")


def test_kassel_to_goettingen_straight_line_is_within_target_radius():
    assert 37 < distance_km(51.3127, 9.4797, 51.5413, 9.9158) < 42
