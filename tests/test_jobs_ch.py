import dataclasses
import email
import json
import sqlite3
from email.message import EmailMessage
from email.policy import default as default_policy

import pytest
import requests

from jobsearch.sources.alert_mail import Mailbox, sender_of
from jobsearch.sources.jobs_ch import (JobsChClient, is_account_mail, is_jobs_ch, job_uuid, parse_alert,
                                       parse_detail, says_no_results, split_line)

from .conftest import FIXTURES, INDEED, FakeImap, mail_bytes

U1 = "11111111-2222-4333-8444-555555555551"
U2 = "11111111-2222-4333-8444-555555555552"
U3 = "11111111-2222-4333-8444-555555555553"
PLACES = {"Beispielstadt": (47.50, 7.60), "Musterdorf": (47.52, 7.65)}


def locate(name):
    return PLACES.get(name)


def message(name="jobs_ch_alert.eml") -> EmailMessage:
    return email.message_from_bytes((FIXTURES / name).read_bytes(), policy=default_policy)


@pytest.mark.parametrize(
    "sender, expected",
    [
        ('"jobs.ch Job Alert" <jobmail@jobs.ch>', True),
        ("jobs.ch <noreply@mail.jobs.ch>", True),
        ("Fan <x@jobs.ch.example>", False),
        ("Fan <x@notjobs.ch>", False),
        ("", False),
    ],
)
def test_is_jobs_ch(sender, expected):
    assert is_jobs_ch(sender) is expected


@pytest.mark.parametrize(
    "subject, account",
    [
        ("jobs.ch Verifizierungscode", True),
        ("Dein Passwort wurde geändert", True),
        ("Dein Job Alert für: musterbegriff ist nun aktiv", False),
        ("3 neue Jobs für: musterbegriff", False),
    ],
)
def test_account_mails_are_recognized(subject, account):
    assert is_account_mail(subject) is account


def test_mailbox_tells_the_senders_apart():
    jobs = (FIXTURES / "jobs_ch_alert.eml").read_bytes()
    code = mail_bytes('"jobs.ch" <jobmail@jobs.ch>', subject="jobs.ch Verifizierungscode")
    other = mail_bytes("Newsletter <news@example.org>")
    with Mailbox("imap.example.org", "u", "p", imap_factory=FakeImap({b"1": INDEED, b"2": jobs, b"3": code,
                                                                       b"4": other})) as box:
        mails = box.alert_mails()
    assert [(m.uid, m.source) for m in mails] == [("1", "indeed"), ("2", "jobs_ch")]


def test_sender_of_unknown_sender():
    assert sender_of("Newsletter <news@example.org>", "Neue Jobs") is None


def test_job_uuid_from_tracking_link():
    link = f"https://www.jobs.ch/de/stellenangebote/detail/{U1.upper()}?hash=1&uid=2"
    assert job_uuid(link) == U1
    assert job_uuid("https://www.jobs.ch/de/konto/job-alarm/?x=1") is None
    assert job_uuid(f"https://jobs.ch.example/de/stellenangebote/detail/{U1}") is None


def test_parser_reads_the_html_part():
    postings = parse_alert(message(), locate)
    assert [(p.source, p.source_id, p.title) for p in postings] == [
        ("jobs_ch", U1, "Musterplaner Prozesse, Qualität (80-100%)"),
        ("jobs_ch", U2, "Service Owner (w/m/d)"),
        ("jobs_ch", U3, "Sachbearbeiter Einkauf (m/w/d)"),
    ]
    assert all(not p.is_snippet and p.description is None for p in postings)


def test_url_is_neutral_without_tracking():
    p = parse_alert(message(), locate)[0]
    assert p.url == f"https://www.jobs.ch/de/stellenangebote/detail/{U1}/"
    assert "uid" not in str(p.raw) and "profile-id" not in str(p.raw)


def test_company_and_places_are_split():
    first, second, third = parse_alert(message(), locate)
    assert (first.company, first.location_raw) == ("Muster AG", "Beispielstadt")
    assert first.locations[0].lat == 47.50
    assert (second.company, second.location_raw) == ("Example Tech AG, Zweigniederlassung Nord",
                                                    "Musterdorf; Beispielstadt")
    # A note in brackets after the place still finds it
    assert (third.company, third.location_raw) == ("Muster Versicherung", "Beispielstadt (Hauptsitz)")
    assert third.locations[0].lat == 47.50


def test_plain_text_is_the_fallback():
    msg = EmailMessage()
    msg.set_content(message().get_body(("plain",)).get_content())
    postings = parse_alert(msg, locate)
    assert [p.source_id for p in postings] == [U1, U2, U3]
    # Without the HTML part the title ends at the first comma
    assert postings[0].title == "Musterplaner Prozesse"
    assert postings[1].title == "Service Owner (w/m/d)"


@pytest.mark.parametrize(
    "line, company, places, remote",
    [
        ("Muster AG, Beispielstadt", "Muster AG", ["Beispielstadt"], False),
        ("Muster AG, Homeoffice", "Muster AG", [], True),
        ("Muster AG, Nordregion", "Muster AG, Nordregion", [], False),  # an unknown region stays with the company
        ("Muster AG", "Muster AG", [], False),
    ],
)
def test_split_line(line, company, places, remote):
    got_company, locations, got_remote = split_line(line, locate)
    assert (got_company, [loc.label for loc in locations], got_remote) == (company, places, remote)


def test_split_line_without_place_data_takes_the_last_part():
    company, locations, _ = split_line("Example Tech AG, Zweigniederlassung Nord, Musterdorf, Beispielstadt")
    assert company == "Example Tech AG, Zweigniederlassung Nord, Musterdorf"
    assert [loc.label for loc in locations] == ["Beispielstadt"]


def test_an_alert_without_results_says_so():
    assert parse_alert(message("jobs_ch_empty.eml"), locate) == []
    assert says_no_results(message("jobs_ch_empty.eml")) is True
    assert says_no_results(message()) is False


# The detail page

def test_detail_page_gives_full_text_employer_and_places():
    detail = parse_detail((FIXTURES / "jobs_ch_detail.html").read_text(encoding="utf-8"))
    assert detail.company == "Example Tech AG"
    assert detail.places == ["1234 Musterdorf", "Beispielstadt"]
    assert detail.remote is True
    assert detail.date_posted == "2026-12-02T03:00:00+01:00"
    assert detail.description == ("Wir sind ein Beispielunternehmen.\nDeine Aufgaben\n"
                                  "- Services planen & betreiben\n- Kunden beraten")


@pytest.mark.parametrize("page", ["<html><body>Nichts</body></html>",
                                  '<script type="application/ld+json">{kaputt</script>',
                                  '<script type="application/ld+json">{"@type": "BreadcrumbList"}</script>'])
def test_detail_page_without_job_posting(page):
    assert parse_detail(page) is None


class FakeResponse:
    def __init__(self, text, status=200):
        self.text, self.status = text, status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(str(self.status))


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.headers = {}
        self.urls = []

    def get(self, url, timeout):
        self.urls.append(url)
        return self.response


def test_client_reads_the_neutral_detail_url():
    session = FakeSession(FakeResponse((FIXTURES / "jobs_ch_detail.html").read_text(encoding="utf-8")))
    detail = JobsChClient(session, delay=0).detail(U2)
    assert session.urls == [f"https://www.jobs.ch/de/stellenangebote/detail/{U2}/"]
    assert detail.company == "Example Tech AG"
    assert session.headers["User-Agent"].startswith("JobSearch/")


def test_client_refuses_anything_but_a_job_id():
    session = FakeSession(FakeResponse(""))
    with pytest.raises(ValueError):
        JobsChClient(session, delay=0).detail("../konto")
    assert session.urls == []


def test_client_raises_on_http_errors():
    with pytest.raises(requests.HTTPError):
        JobsChClient(FakeSession(FakeResponse("", status=503)), delay=0).detail(U1)


# The Daily run with jobs.ch mails

from datetime import date  # noqa: E402

from jobsearch import daily, db  # noqa: E402
from jobsearch.eligibility import Rules  # noqa: E402
from jobsearch.sources.jobs_ch import Detail  # noqa: E402

NEAR = {"Beispielstadt": (51.32, 9.50), "Musterdorf": (51.33, 9.52), "1234 Musterdorf": (51.33, 9.52),
        "Fernstadt": (47.50, 7.60)}


class FakeGazetteer:
    def locate(self, name):
        return NEAR.get(name)


class FakeBa:
    def search(self, term, **kwargs):
        return iter([])

    def lookup(self, title, **kwargs):
        return []

    def description(self, refnr):
        return None


class FakeJobsCh:
    """Gives every job the same detail page, or fails for the ids in `fail`."""

    def __init__(self, fail=(), detail=None):
        self.fail = set(fail)
        self.detail_page = detail or Detail("Muster Gruppe AG", "Volltext der Anzeige.", ["Musterdorf"])
        self.calls = []

    def detail(self, uuid):
        self.calls.append(uuid)
        if uuid in self.fail:
            raise requests.ConnectionError("weg")
        return self.detail_page


@pytest.fixture
def near_home(monkeypatch):
    monkeypatch.setattr(daily.Gazetteer, "load", classmethod(lambda cls, path, home: FakeGazetteer()))


def run_mail(conn, cfg, mails, jobs_ch, today=date(2026, 12, 15)):
    imap = FakeImap(mails)
    mailbox = Mailbox("imap.example.org", "u", "p", imap_factory=imap)
    rules = Rules(cfg.radius_km, cfg.radius_target_company_km, (), cfg.radius_jobs_ch_km)  # as the CLI builds them
    counts = daily.run_daily(conn, cfg, FakeBa(), [], rules, [], today=today, mailbox=mailbox, jobs_ch=jobs_ch)
    return counts, imap


def stored(conn):
    return {r["source_id"]: dict(r) for r in conn.execute(
        """SELECT p.source_id, p.company, p.location_raw, p.description, p.is_snippet, j.eligibility, j.distance_km
           FROM postings p JOIN jobs j ON j.id = p.job_id WHERE p.source = 'jobs_ch'""")}


def test_jobs_ch_postings_are_stored_with_the_detail_page(conn, cfg, near_home):
    jobs_ch = FakeJobsCh()
    counts, imap = run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}, jobs_ch)
    assert (counts.alert_mails_processed, counts.new_jobs, counts.jobs_ch_details) == (1, 3, 3)
    assert imap.folders == {"INBOX/verarbeitet": [b"1"]}
    row = stored(conn)[U1]
    assert (row["company"], row["location_raw"], row["description"], row["is_snippet"]) == (
        "Muster Gruppe AG", "Musterdorf", "Volltext der Anzeige.", 0)
    assert row["eligibility"] == "eligible" and row["distance_km"] < 30


def test_a_failed_detail_page_keeps_the_mail_values_and_is_retried(conn, cfg, near_home):
    mails = {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}
    counts, _ = run_mail(conn, cfg, mails, FakeJobsCh(fail={U1}))
    assert counts.jobs_ch_detail_failures == 2  # before storing, and the retry in the same run
    row = stored(conn)[U1]
    assert (row["company"], row["location_raw"], row["description"]) == ("Muster AG", "Beispielstadt", None)
    counts, _ = run_mail(conn, cfg, {}, FakeJobsCh(), today=date(2026, 12, 16))
    assert counts.jobs_ch_details == 1
    assert stored(conn)[U1]["description"] == "Volltext der Anzeige."


def test_a_known_posting_is_not_read_again(conn, cfg, near_home):
    alert = (FIXTURES / "jobs_ch_alert.eml").read_bytes()
    run_mail(conn, cfg, {b"1": alert}, FakeJobsCh())
    jobs_ch = FakeJobsCh()
    counts, _ = run_mail(conn, cfg, {b"2": alert}, jobs_ch, today=date(2026, 12, 16))
    assert jobs_ch.calls == [] and counts.new_jobs == 0


def test_a_posting_far_away_is_not_read(conn, cfg, monkeypatch):
    monkeypatch.setattr(daily.Gazetteer, "load", classmethod(lambda cls, path, home: type(
        "Far", (), {"locate": lambda self, name: NEAR["Fernstadt"] if "Hauptsitz" not in name else None})()))
    jobs_ch = FakeJobsCh()
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}, jobs_ch)
    assert jobs_ch.calls == []
    assert {r["eligibility"] for r in stored(conn).values()} == {"ineligible"}


def test_page_places_that_cannot_be_located_keep_the_mail_places(conn, cfg, near_home):
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()},
             FakeJobsCh(detail=Detail("Muster AG", "Volltext.", ["Irgendwo"])))
    assert stored(conn)[U1]["location_raw"] == "Beispielstadt"


@pytest.mark.parametrize("text, eligibility", [("Die Stelle ist 100% remote.", "unclear"),
                                               ("Zwei Tage Homeoffice pro Woche.", "ineligible")])
def test_a_remote_detail_page_goes_through_the_full_remote_check(conn, cfg, near_home, text, eligibility):
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()},
             FakeJobsCh(detail=Detail("Muster AG", text, ["Fernstadt"], remote=True)))
    assert {r["eligibility"] for r in stored(conn).values()} == {eligibility}


def test_an_alert_without_results_is_moved_without_a_warning(conn, cfg, near_home):
    counts, imap = run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_empty.eml").read_bytes()}, FakeJobsCh())
    assert (counts.alert_mails_processed, counts.alert_mails_unread) == (1, 0)
    assert imap.folders == {"INBOX/verarbeitet": [b"1"]}


def test_indeed_and_jobs_ch_mails_in_one_run(conn, cfg, near_home):
    mails = {b"1": (FIXTURES / "indeed_alert.eml").read_bytes(), b"2": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}
    counts, imap = run_mail(conn, cfg, mails, FakeJobsCh())
    assert counts.alert_mails_processed == 2 and imap.mails == {}
    sources = dict(conn.execute("SELECT source, count(*) FROM postings GROUP BY source").fetchall())
    assert sources == {"indeed": 4, "jobs_ch": 3}


def test_the_snapshot_names_the_alert_senders(conn, cfg, near_home):
    run_mail(conn, cfg, {}, FakeJobsCh())
    settings = json.loads(conn.execute("SELECT settings_json FROM runs").fetchone()[0])
    assert settings["alert_senders"] == ["indeed", "jobs_ch"]


def test_migration_012_keeps_postings_and_accepts_jobs_ch(tmp_path):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    for version, sql in db._migrations():
        if version <= 11:
            old.executescript(sql)
    old.execute("PRAGMA user_version = 11")
    old.execute("""INSERT INTO jobs (company, title, eligibility, first_seen, last_seen)
                   VALUES ('Muster GmbH', 'Planer', 'eligible', '2026-12-01', '2026-12-01')""")
    old.execute("""INSERT INTO postings (job_id, source, source_id, title, company, first_seen, last_seen)
                   VALUES (1, 'indeed', 'jk-1', 'Planer', 'Muster GmbH', '2026-12-01', '2026-12-01')""")
    old.execute("INSERT INTO posting_terms (posting_id, term) VALUES (1, 'Planer')")
    old.commit()
    old.close()
    conn = db.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] >= 12
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert [tuple(r) for r in conn.execute("SELECT source, source_id FROM postings")] == [("indeed", "jk-1")]
    assert conn.execute("SELECT term FROM posting_terms WHERE posting_id = 1").fetchone()[0] == "Planer"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with conn:
        conn.execute("""INSERT INTO postings (job_id, source, source_id, title, company, first_seen, last_seen)
                        VALUES (1, 'jobs_ch', ?, 'Planer', 'Muster GmbH', '2026-12-02', '2026-12-02')""", (U1,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("""INSERT INTO postings (job_id, source, source_id, title, company, first_seen, last_seen)
                        VALUES (1, 'anderswo', 'x', 'Planer', 'Muster GmbH', '2026-12-02', '2026-12-02')""")
    assert [r[1] for r in conn.execute("PRAGMA index_list(postings)")].count("postings_job") == 1


BORDER = (51.85, 9.48)  # about 60 km from home in the test config


@pytest.fixture
def at_the_border(monkeypatch):
    monkeypatch.setattr(daily.Gazetteer, "load", classmethod(lambda cls, path, home: type(
        "Border", (), {"locate": lambda self, name: BORDER})()))


def border_detail():
    return FakeJobsCh(detail=Detail("Muster AG", "Volltext.", ["Grenzstadt"]))


def test_jobs_ch_jobs_within_the_jobs_ch_radius_are_eligible(conn, cfg, at_the_border):
    cfg = dataclasses.replace(cfg, radius_jobs_ch_km=80)
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}, border_detail())
    assert {r["eligibility"] for r in stored(conn).values()} == {"eligible"}


def test_rules_from_the_cli_carry_the_jobs_ch_radius(conn, cfg, at_the_border):
    cfg = dataclasses.replace(cfg, radius_jobs_ch_km=80)
    rules = Rules(cfg.radius_km, cfg.radius_target_company_km, (), cfg.radius_jobs_ch_km)
    imap = FakeImap({b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()})
    daily.run_daily(conn, cfg, FakeBa(), [], rules, [], today=date(2026, 12, 15),
                    mailbox=Mailbox("imap.example.org", "u", "p", imap_factory=imap), jobs_ch=border_detail())
    assert {r["eligibility"] for r in stored(conn).values()} == {"eligible"}
    settings = json.loads(conn.execute("SELECT settings_json FROM runs").fetchone()[0])
    assert settings["radius_jobs_ch_km"] == 80


def test_without_a_jobs_ch_radius_the_same_jobs_are_too_far(conn, cfg, at_the_border):
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}, border_detail())
    assert {r["eligibility"] for r in stored(conn).values()} == {"ineligible"}


def test_the_detail_page_is_read_up_to_the_jobs_ch_radius(conn, cfg, monkeypatch):
    far = (52.05, 9.48)  # about 82 km: beyond the Target company radius, within the jobs.ch radius
    monkeypatch.setattr(daily.Gazetteer, "load", classmethod(lambda cls, path, home: type(
        "Far", (), {"locate": lambda self, name: far})()))
    cfg = dataclasses.replace(cfg, radius_jobs_ch_km=90)
    jobs_ch = FakeJobsCh()
    run_mail(conn, cfg, {b"1": (FIXTURES / "jobs_ch_alert.eml").read_bytes()}, jobs_ch)
    assert len(jobs_ch.calls) == 3
