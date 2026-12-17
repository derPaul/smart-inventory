"""Blocking IMAP access (run in an executor).

Mailboxes are opened read-only and bodies are fetched with ``BODY.PEEK`` so
mails are never marked as read, moved or deleted.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from email import message_from_bytes, policy
import imaplib
import re
import ssl

from .mail_parser import header as safe_header

IMAP_SERVERS = {
    "gmail": ("imap.gmail.com", 993),
    "webde": ("imap.web.de", 993),
    "gmx": ("imap.gmx.net", 993),
}

HEADER_BATCH = 200
# Large mailboxes are worked through oldest-first in windows; the importer
# continues with the next window until everything is done.
HEADER_WINDOW = 2000  # subjects checked per folder and run
MAX_BODIES_PER_RUN = 150  # full mails downloaded per folder and run
TIMEOUT = 30

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class MailAuthError(Exception):
    """Login rejected."""


class MailConnectionError(Exception):
    """Server not reachable / protocol error."""


@dataclass
class FolderResult:
    uidvalidity: int | None
    last_uid: int | None
    messages: list[tuple[int, bytes]] = field(default_factory=list)
    scanned: int = 0
    remaining: int = 0  # mails left for following runs


def _imap_date(day: date) -> str:
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def connect(host: str, port: int, username: str, password: str) -> imaplib.IMAP4_SSL:
    try:
        conn = imaplib.IMAP4_SSL(
            host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT
        )
    except (OSError, imaplib.IMAP4.error) as err:
        raise MailConnectionError(str(err)) from err
    try:
        conn.login(username, password)
    except imaplib.IMAP4.error as err:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
        raise MailAuthError(str(err)) from err
    return conn


def check_login(host: str, port: int, username: str, password: str) -> None:
    conn = connect(host, port, username, password)
    try:
        conn.logout()
    except Exception:  # noqa: BLE001
        pass


def _uids(data: list) -> list[int]:
    if not data or not data[0]:
        return []
    return [int(x) for x in data[0].split()]


def _subjects(conn: imaplib.IMAP4_SSL, uids: list[int]) -> dict[int, tuple[str, str]]:
    """Subject and From header of each uid."""
    result: dict[int, tuple[str, str]] = {}
    for start in range(0, len(uids), HEADER_BATCH):
        chunk = ",".join(str(u) for u in uids[start : start + HEADER_BATCH])
        typ, data = conn.uid("FETCH", chunk, "(UID BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)])")
        if typ != "OK":
            raise MailConnectionError(f"FETCH failed: {data!r}")
        for part in data:
            if not isinstance(part, tuple):
                continue
            match = re.search(rb"UID (\d+)", part[0])
            if not match:
                continue
            header = message_from_bytes(part[1], policy=policy.default)
            result[int(match.group(1))] = (
                safe_header(header, "Subject"),
                safe_header(header, "From"),
            )
    return result


def fetch_folder(
    conn: imaplib.IMAP4_SSL,
    folder: str,
    *,
    uidvalidity: int | None,
    last_uid: int | None,
    since: date,
    is_candidate: Callable[[str, str], bool],
    gmail_query: str | None = None,
) -> FolderResult:
    """Return new candidate messages of one folder since the last run.

    gmail_query narrows the search with Gmail's X-GM-RAW extension, e.g.
    "category:purchases" for the "Purchases" category.
    """
    typ, data = conn.select(_quote(folder), readonly=True)
    if typ != "OK":
        raise MailConnectionError(f"Ordner '{folder}' nicht gefunden: {data!r}")
    _, validity = conn.response("UIDVALIDITY")
    current_validity = int(validity[0]) if validity and validity[0] else None

    extra: tuple[str, ...] = ("X-GM-RAW", _quote(gmail_query)) if gmail_query else ()
    if last_uid is None or current_validity != uidvalidity:
        typ, data = conn.uid("SEARCH", None, "SINCE", _imap_date(since), *extra)
        uids = _uids(data)
    else:
        typ, data = conn.uid("SEARCH", None, "UID", f"{last_uid + 1}:*", *extra)
        # "n:*" always returns the newest mail, even if it is older than n
        uids = [u for u in _uids(data) if u > last_uid]
    if typ != "OK":
        raise MailConnectionError(f"SEARCH failed: {data!r}")

    uids = sorted(uids)
    if not uids:
        keep = last_uid if current_validity == uidvalidity else None
        return FolderResult(uidvalidity=current_validity, last_uid=keep)

    window = uids[:HEADER_WINDOW]
    subjects = _subjects(conn, window)
    candidates = [
        uid for uid in window if is_candidate(*subjects.get(uid, ("", "")))
    ]
    if len(candidates) > MAX_BODIES_PER_RUN:
        candidates = candidates[:MAX_BODIES_PER_RUN]
        done_until = candidates[-1]
    else:
        done_until = window[-1]

    result = FolderResult(
        uidvalidity=current_validity,
        last_uid=done_until,
        scanned=sum(1 for uid in window if uid <= done_until),
        remaining=sum(1 for uid in uids if uid > done_until),
    )
    for uid in candidates:
        typ, data = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if typ != "OK":
            continue
        for part in data:
            if isinstance(part, tuple):
                result.messages.append((uid, part[1]))
                break
    return result


def search_messages(
    conn: imaplib.IMAP4_SSL, folder: str, text: str, limit: int = 5
) -> list[tuple[int, bytes]]:
    """Newest messages of a folder containing text (for diagnostics; read-only)."""
    typ, _ = conn.select(_quote(folder), readonly=True)
    if typ != "OK":
        return []
    typ, data = conn.uid("SEARCH", None, "TEXT", _quote(text))
    if typ != "OK":
        raise MailConnectionError(f"SEARCH failed: {data!r}")
    found = []
    for uid in _uids(data)[-limit:]:
        typ, part = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if typ == "OK" and part and isinstance(part[0], tuple):
            found.append((uid, part[0][1]))
    return found
