"""Job alert mails, read over IMAP (ADR 0002, ADR 0003).

Only mails from known alert senders in the inbox are read: Indeed and jobs.ch. Each
sender's mails are parsed by its own module (indeed_mail, jobs_ch). A mail is moved
to the processed folder only after its Postings are stored. A mail that yields no
Postings stays in the inbox and is reported, so a changed mail format shows up
instead of silently losing Jobs. Account mails (login codes, confirmations of an
address) are left alone and not reported, since they never contain Jobs.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import default as default_policy

from . import indeed_mail, jobs_ch

log = logging.getLogger(__name__)

IMAP_PORT = 993
_LIST_ROW = re.compile(r'^\((?P<flags>[^)]*)\) (?:"(?P<delim>[^"]*)"|NIL) (?P<name>.+)$')


@dataclass(frozen=True)
class Sender:
    source: str  # the Source its Postings belong to
    is_sender: Callable[[str], bool]
    is_account_mail: Callable[[str], bool]


SENDERS = (
    Sender("indeed", indeed_mail.is_indeed, indeed_mail.is_account_mail),
    Sender("jobs_ch", jobs_ch.is_jobs_ch, jobs_ch.is_account_mail),
)
# One server-side search for all senders; the sender check above decides.
_SEARCH = '(OR FROM "indeed" FROM "jobs.ch")'


class MailError(Exception):
    """The mailbox could not be read. The message is German and meant for the user."""


@dataclass
class AlertMail:
    uid: str
    source: str
    sender: str
    subject: str
    message: EmailMessage


def sender_of(sender: str, subject: str) -> Sender | None:
    """The alert sender a mail comes from, None for other senders and for account mails."""
    for known in SENDERS:
        if known.is_sender(sender):
            if known.is_account_mail(subject):
                log.debug("Skipping %s account mail: %s", known.source, subject)
                return None
            return known
    return None


class Mailbox:
    """The inbox over IMAP SSL. Use as a context manager."""

    def __init__(self, host: str, user: str, password: str, imap_factory=imaplib.IMAP4_SSL):
        self.host, self.user, self.password = host, user, password
        self.imap_factory = imap_factory
        self.imap = None

    def __enter__(self) -> Mailbox:
        try:
            self.imap = self.imap_factory(self.host, IMAP_PORT)
            self.imap.login(self.user, self.password)
            self._ok(self.imap.select("INBOX"), "Posteingang öffnen")
        except imaplib.IMAP4.error as e:
            raise MailError(f"Anmeldung bei {self.host} fehlgeschlagen. Stimmen IMAP_USER und IMAP_PASSWORD, "
                            f"und ist IMAP im Postfach erlaubt? ({e})") from None
        except OSError as e:
            raise MailError(f"Keine Verbindung zu {self.host}: {e}") from None
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.imap.logout()
        except Exception:  # logout after a broken connection is not worth an error
            pass

    @staticmethod
    def _ok(response, action: str):
        status, data = response
        if status != "OK":
            raise MailError(f"IMAP: {action} fehlgeschlagen ({data!r})")
        return data

    def alert_mails(self) -> list[AlertMail]:
        """Alert mails from known senders in the inbox, without account mails. BODY.PEEK leaves them unread."""
        uids = self._ok(self.imap.uid("SEARCH", None, _SEARCH), "Suche")[0].split()
        mails = []
        for uid in uids:
            data = self._ok(self.imap.uid("FETCH", uid, "(BODY.PEEK[])"), "Abruf")
            raw = next((part[1] for part in data if isinstance(part, tuple)), None)
            if raw is None:
                continue
            message = email.message_from_bytes(raw, policy=default_policy)
            sender = str(message.get("From", ""))
            subject = str(message.get("Subject", ""))
            known = sender_of(sender, subject)
            if known:
                mails.append(AlertMail(uid.decode(), known.source, sender, subject, message))
        return mails

    def folder(self, name: str) -> str:
        """The server's full name for a folder: an exact match, or a folder whose last path part
        is `name`, such as "INBOX/verarbeitet" for "verarbeitet"."""
        found = []
        for row in self._ok(self.imap.list(), "Ordnerliste"):
            match = _LIST_ROW.match(row.decode("utf-8", errors="replace") if isinstance(row, bytes) else str(row))
            if match:
                found.append((match["name"].strip('"'), match["delim"]))
        if any(full == name for full, _ in found):
            return name
        nested = [full for full, delim in found if delim and full.split(delim)[-1] == name]
        if len(nested) == 1:
            return nested[0]
        raise MailError(f"Ordner '{name}' nicht eindeutig gefunden (vorhanden: {', '.join(f for f, _ in found)}). "
                        "Ordner im Postfach anlegen oder IMAP_PROCESSED_FOLDER anpassen.")

    def move(self, uid: str, folder: str) -> None:
        """Move a mail, with COPY + delete as fallback for servers without MOVE."""
        quoted = '"' + folder.replace('"', '') + '"'
        if b"MOVE" in self.imap.capabilities or "MOVE" in self.imap.capabilities:
            self._ok(self.imap.uid("MOVE", uid, quoted), f"Verschieben nach {folder}")
            return
        self._ok(self.imap.uid("COPY", uid, quoted), f"Kopieren nach {folder}")
        self._ok(self.imap.uid("STORE", uid, "+FLAGS", r"(\Deleted)"), "Löschen markieren")
        self._ok(self.imap.expunge(), "Löschen")
