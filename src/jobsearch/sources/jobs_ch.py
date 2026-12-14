"""jobs.ch Postings from job alert mails, with the full text from the public detail page (ADR 0003).

The mail's HTML part lists each job as a link to its detail page with the title as
link text, followed by a paragraph "Company, Place, Place". The plain-text part has
the same jobs as "- Title, Company, Place" with the link on the next line, and is
read only when the HTML part yields nothing. Company and places are both separated
by commas, so trailing parts that are known places (or remote words) are taken as
places and the rest is the company.

The link carries the job's UUID, which becomes the source ID and a neutral detail
URL. The tracking parameters (profile, user and mail IDs) are never stored.

The detail page embeds a schema.org JobPosting as JSON-LD: description, employer,
places and remote type. robots.txt allows /detail/<uuid>/; only deeper paths are
disallowed.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser

import requests

from . import Location, Posting

log = logging.getLogger(__name__)

DETAIL_URL = "https://www.jobs.ch/de/stellenangebote/detail/{uuid}/"
USER_AGENT = "JobSearch/0.1 (personal job search, low volume)"

_DOMAIN = re.compile(r"(^|\.)jobs\.ch$", re.IGNORECASE)
# jobs.ch account mails: login codes and address changes. Confirmation mails of a new alert
# ("ist nun aktiv") are not among them, since they already list jobs.
_ACCOUNT_MAIL = re.compile(
    r"verifizierungscode|passwort|e-mail-adresse|bestätige deine|verification code|password",
    re.IGNORECASE,
)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_DETAIL_LINK = re.compile(rf"^https://(?:www\.)?jobs\.ch/[a-z]{{2}}/[^/?#]+/detail/({_UUID})(?:[/?#]|$)",
                          re.IGNORECASE)
_REMOTE_PLACE = re.compile(r"^(remote|homeoffice|home office|home-office|von zu ?hause)$", re.IGNORECASE)
_SUFFIX = re.compile(r"\s*\([^)]*\)$")  # "Musterstadt (Hauptsitz)", "Musterdorf (XY)"
_NO_RESULTS = re.compile(r"enthält deine suche keine ergebnisse|no results for your search", re.IGNORECASE)
_LD_JSON = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.IGNORECASE)

Locate = Callable[[str], "tuple[float, float] | None"]


def is_jobs_ch(sender: str) -> bool:
    address = parseaddr(sender)[1]
    return bool(address) and bool(_DOMAIN.search(address.rpartition("@")[2]))


def is_account_mail(subject: str) -> bool:
    return bool(_ACCOUNT_MAIL.search(subject))


def job_uuid(url: str) -> str | None:
    match = _DETAIL_LINK.match(url.strip())
    return match[1].lower() if match else None


def detail_url(uuid: str) -> str:
    return DETAIL_URL.format(uuid=uuid)


# The alert mail

class _AlertHtml(HTMLParser):
    """Collects (uuid, title, line): a detail link with text, and the text of the next paragraph."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.jobs: list[list[str]] = []
        self.link: str | None = None
        self.text: list[str] = []
        self.in_p = False
        self.waiting = False  # a job's title was read, its "Company, Places" paragraph comes next

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            uuid = job_uuid(dict(attrs).get("href") or "")
            if uuid:
                self.link, self.text = uuid, []
        elif tag == "p" and self.waiting:
            self.in_p, self.text = True, []

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            title = " ".join(" ".join(self.text).split())
            if title:
                self.jobs.append([self.link, title, ""])
                self.waiting = True
            self.link = None
        elif tag == "p" and self.in_p:
            line = " ".join(" ".join(self.text).split())
            self.in_p = False
            if line:
                self.jobs[-1][2] = line
                self.waiting = False

    def handle_data(self, data):
        if self.link or self.in_p:
            self.text.append(data)


def _from_html(message: EmailMessage) -> list[tuple[str, str, str]]:
    body = message.get_body(("html",))
    if body is None:
        return []
    parser = _AlertHtml()
    parser.feed(body.get_content())
    parser.close()
    return [(uuid, title, line) for uuid, title, line in parser.jobs]


def _from_plain(message: EmailMessage) -> list[tuple[str, str, str]]:
    """The fallback: "- Title, Company, Place" and the link on the next line. A comma in the title
    cannot be told apart here, so the title ends at the first comma."""
    body = message.get_body(("plain",))
    if body is None:
        return []
    lines = [line.strip() for line in body.get_content().replace("\r\n", "\n").split("\n")]
    found = []
    for text, link in zip(lines, lines[1:]):
        uuid = job_uuid(link)
        if uuid and text.startswith("- "):
            title, _, rest = text[2:].partition(", ")
            found.append((uuid, title.strip(), rest.strip()))
    return found


def says_no_results(message: EmailMessage) -> bool:
    """A confirmation mail of an alert that has no jobs yet. It has nothing to report."""
    body = message.get_body(("plain",))
    return body is not None and bool(_NO_RESULTS.search(" ".join(body.get_content().split())))


def _locate(place: str, locate: Locate):
    """A place, also with a note in brackets after it, as in "Musterstadt (Hauptsitz)"."""
    return locate(place) or locate(_SUFFIX.sub("", place))


def split_line(line: str, locate: Locate | None = None) -> tuple[str, list[Location], bool]:
    """Company, places and home office from "Company, Place, Place". Trailing parts are places while
    they are known places or remote words; without place data only the last part is a place."""
    parts = [p.strip() for p in line.split(",") if p.strip()]
    places: list[str] = []
    remote = False
    while len(parts) > 1:
        last = parts[-1]
        if _REMOTE_PLACE.match(last):
            remote = True
        elif locate is None:
            if places:
                break
            places.insert(0, last)
        elif _locate(last, locate):
            places.insert(0, last)
        else:
            break
        parts.pop()
    locations, seen = [], set()
    for place in places:
        if place.casefold() in seen:
            continue
        seen.add(place.casefold())
        point = _locate(place, locate) if locate else None
        locations.append(Location(place, *point) if point else Location(place))
    return ", ".join(parts), locations, remote


def parse_alert(message: EmailMessage, locate: Locate | None = None) -> list[Posting]:
    """Postings from one jobs.ch alert mail. `locate` (the Gazetteer's) tells places from company parts."""
    jobs = _from_html(message) or _from_plain(message)
    postings, seen = [], set()
    for uuid, title, line in jobs:
        if uuid in seen:
            continue
        seen.add(uuid)
        company, locations, remote = split_line(line, locate)
        postings.append(Posting(
            "jobs_ch", uuid, title, company or "unbekannt", url=detail_url(uuid),
            locations=locations, homeoffice_possible=remote,
            raw={"line": line},
        ))
    return postings


# The detail page

@dataclass
class Detail:
    company: str | None
    description: str | None
    places: list[str] = field(default_factory=list)
    remote: bool = False
    date_posted: str | None = None


class _Text(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[list[str]] = [[]]

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOCK and self.lines[-1]:
            self.lines.append([])
        if tag == "li":
            self.lines[-1].append("-")

    def handle_endtag(self, tag):
        if tag in self._BLOCK and self.lines[-1]:
            self.lines.append([])

    def handle_data(self, data):
        words = " ".join(data.split())
        if words:
            self.lines[-1].append(words)


def html_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    parser.close()
    return "\n".join(" ".join(parts) for parts in parser.lines if parts)


def _job_postings(data) -> list[dict]:
    items = data if isinstance(data, list) else [data]
    found = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("@graph"), list):
            found += _job_postings(item["@graph"])
        elif item.get("@type") == "JobPosting":
            found.append(item)
    return found


def _place(location) -> str | None:
    if not isinstance(location, dict):
        return None
    address = location.get("address")
    if not isinstance(address, dict):
        return None
    code, town = str(address.get("postalCode") or "").strip(), str(address.get("addressLocality") or "").strip()
    label = " ".join(p for p in (code, town) if p)
    return label or str(address.get("addressRegion") or "").strip() or None


def parse_detail(page: str) -> Detail | None:
    """The JobPosting of a detail page, None when the page has none."""
    for match in _LD_JSON.finditer(page):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        for item in _job_postings(data):
            description = item.get("description")
            text = html_text(html.unescape(description)) if isinstance(description, str) else None
            locations = item.get("jobLocation")
            locations = locations if isinstance(locations, list) else [locations]
            places = list(dict.fromkeys(p for p in map(_place, locations) if p))
            organization = item.get("hiringOrganization")
            company = organization.get("name") if isinstance(organization, dict) else None
            kinds = item.get("jobLocationType")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            return Detail(
                company=str(company).strip() or None if company else None,
                description=text or None,
                places=places,
                remote="TELECOMMUTE" in kinds,
                date_posted=item.get("datePosted") if isinstance(item.get("datePosted"), str) else None,
            )
    return None


class JobsChClient:
    def __init__(self, session: requests.Session | None = None, delay: float = 1.0):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self.delay = delay

    def detail(self, uuid: str) -> Detail | None:
        """The detail page of one job. Network errors raise; a page without a JobPosting gives None."""
        if not re.fullmatch(_UUID, uuid):
            raise ValueError(f"not a jobs.ch job id: {uuid!r}")
        time.sleep(self.delay)
        response = self.session.get(detail_url(uuid), timeout=30)
        response.raise_for_status()
        detail = parse_detail(response.text)
        if detail is None:
            log.warning("jobs.ch detail page without JobPosting: %s", uuid)
        return detail
