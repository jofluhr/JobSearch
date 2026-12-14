"""Indeed Postings from job alert mails (ADR 0002). The mailbox itself is alert_mail.

The parser reads the plain-text part, which lists each job as one block:

    Title
    Company - Place
    [salary line] [markers such as "Schnellbewerbung"]
    Snippet
    Age ("Vor 3 Tagen", "Gerade geschaltet")
    Tracking link

Organic results link to /rc/clk with the job key `jk`, which becomes the source ID
and a neutral job URL. Sponsored results link to /pagead/clk without a key, so
their source ID is a hash of title, company and place: the same ad in two mails
is still recognized. The personalized tracking links themselves are not kept for
organic results, since the mail asks not to pass them on.
"""

from __future__ import annotations

import hashlib
import re
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import parse_qs, urlparse

from . import Location, Posting

_INDEED_DOMAIN = re.compile(r"(^|\.)indeed\.(com|de)$", re.IGNORECASE)
# Indeed also sends account mails: login codes, alert confirmations, profile changes. They are
# left alone in the inbox and not reported, since they never contain Jobs.
_ACCOUNT_MAIL = re.compile(
    # Whole phrases only: single words like "Account" or "Konto" also appear in job titles.
    r"mit dem folgenden code|bitte bestätigen sie|telefonnummer wurde|passwort wurde|e-mail-adresse wurde"
    r"|verification code|verify your|confirm your|password (was|has been)",
    re.IGNORECASE,
)

_JOB_LINK = re.compile(r"^https://[a-z.]*indeed\.[a-z]+/(rc|pagead)/clk", re.IGNORECASE)
_AGE = re.compile(r"^(vor \d+\+? (tag|tagen|stunde|stunden)|gerade geschaltet|heute|"
                  r"\d+\+? (day|days|hour|hours) ago|just posted|today)$", re.IGNORECASE)
_SALARY = re.compile(r"^(bis zu |ab |up to |from )?[\d.,]+\s*€.*(pro|per|/)\s*(jahr|monat|woche|tag|stunde|year|month|week|day|hour)$",
                     re.IGNORECASE)
_MARKERS = {"schnellbewerbung", "aktiver arbeitgeber", "easily apply", "responsive employer", "neu", "new"}
_NOWHERE = {"deutschland", "germany", "schweiz", "switzerland", "österreich", "austria"}
_REMOTE_PLACE = re.compile(r"^(remote|homeoffice|home office|home-office|von zu ?hause)\b", re.IGNORECASE)


def is_indeed(sender: str) -> bool:
    address = parseaddr(sender)[1]
    return bool(address) and bool(_INDEED_DOMAIN.search(address.rpartition("@")[2]))


def is_account_mail(subject: str) -> bool:
    return bool(_ACCOUNT_MAIL.search(subject))


def parse_alert(message: EmailMessage) -> list[Posting]:
    """Postings from one alert mail, read from its plain-text part."""
    body = message.get_body(("plain",))
    if body is None:
        return []
    text = body.get_content().replace("\r\n", "\n")
    postings = []
    for block in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in block.strip().split("\n") if line.strip()]
        if len(lines) >= 3 and _JOB_LINK.match(lines[-1]):
            postings.append(_posting(lines))
    return postings


def _posting(lines: list[str]) -> Posting:
    title, company_line, *middle, link = lines
    company, _, place = company_line.rpartition(" - ")
    if not company:
        company, place = company_line, ""
    salary = next((line for line in middle if _SALARY.match(line)), None)
    snippet = " ".join(line for line in middle
                       if not (_AGE.match(line) or _SALARY.match(line) or line.lower() in _MARKERS))
    if salary:
        snippet += f"\nGehalt laut Indeed: {salary}"
    parsed = urlparse(link)
    jk = parse_qs(parsed.query).get("jk", [None])[0]
    if jk:
        source_id, url = jk, f"{parsed.scheme}://{parsed.netloc}/viewjob?jk={jk}"
    else:
        digest = hashlib.sha1(f"{title}|{company}|{place}".lower().encode("utf-8")).hexdigest()[:16]
        source_id, url = f"ad-{digest}", link
    # A country instead of a place: the ad came in through the alert's remote filter.
    remote = bool(_REMOTE_PLACE.match(place)) or place.lower() in _NOWHERE
    known_place = place and not remote
    return Posting(
        "indeed", source_id, title, company, url=url,
        locations=[Location(place)] if known_place else [],
        homeoffice_possible=remote,
        description=snippet or None, is_snippet=True,
        raw={"place": place, "salary": salary, "sponsored": not jk},
    )
