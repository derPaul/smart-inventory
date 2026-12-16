"""Tests for the IMAP layer against a fake server."""

from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.smart_inventory import mail_fetch
from custom_components.smart_inventory.mail_parser import is_purchase_candidate

from .fake_imap import FakeIMAP

MAILS = Path(__file__).parent / "mails"


@pytest.fixture
def fake():
    FakeIMAP.mailboxes = {
        "INBOX": {
            10: (MAILS / "jsonld_order.eml").read_bytes(),
            11: b"Subject: Hallo\r\n\r\nPrivat",
            12: (MAILS / "plaintext.eml").read_bytes(),
        }
    }
    FakeIMAP.uidvalidity = 1
    with patch.object(mail_fetch.imaplib, "IMAP4_SSL", FakeIMAP):
        yield FakeIMAP


def test_auth_error(fake):
    with pytest.raises(mail_fetch.MailAuthError):
        mail_fetch.check_login("h", 993, "u", "wrong")
    mail_fetch.check_login("h", 993, "u", "secret")


def test_incremental_fetch(fake):
    conn = mail_fetch.connect("h", 993, "u", "secret")
    res = mail_fetch.fetch_folder(
        conn, "INBOX", uidvalidity=None, last_uid=None, since=date(2026, 1, 1),
        is_candidate=is_purchase_candidate,
    )
    assert res.scanned == 3
    assert [uid for uid, _ in res.messages] == [10, 12]
    assert res.last_uid == 12

    # nothing new: "13:*" still returns the newest mail, which must be ignored
    res = mail_fetch.fetch_folder(
        conn, "INBOX", uidvalidity=1, last_uid=12, since=date(2026, 1, 1),
        is_candidate=is_purchase_candidate,
    )
    assert res.messages == [] and res.last_uid == 12

    fake.mailboxes["INBOX"][13] = (MAILS / "stacked.eml").read_bytes()
    res = mail_fetch.fetch_folder(
        conn, "INBOX", uidvalidity=1, last_uid=12, since=date(2026, 1, 1),
        is_candidate=is_purchase_candidate,
    )
    assert [uid for uid, _ in res.messages] == [13]


def test_missing_folder(fake):
    conn = mail_fetch.connect("h", 993, "u", "secret")
    with pytest.raises(mail_fetch.MailConnectionError):
        mail_fetch.fetch_folder(
            conn, "Nope", uidvalidity=None, last_uid=None, since=date(2026, 1, 1),
            is_candidate=is_purchase_candidate,
        )


def test_windowed_deep_scan(fake):
    """Big mailboxes are processed oldest-first in windows without gaps."""
    raw = (MAILS / "plaintext.eml").read_bytes()
    fake.mailboxes["INBOX"] = {uid: raw for uid in range(1, 8)}
    conn = mail_fetch.connect("h", 993, "u", "secret")
    seen, state = [], (None, None)
    with patch.object(mail_fetch, "HEADER_WINDOW", 3), patch.object(
        mail_fetch, "MAX_BODIES_PER_RUN", 2
    ):
        for _ in range(10):
            res = mail_fetch.fetch_folder(
                conn, "INBOX", uidvalidity=state[0], last_uid=state[1],
                since=date(2026, 1, 1), is_candidate=is_purchase_candidate,
            )
            seen += [uid for uid, _ in res.messages]
            state = (res.uidvalidity, res.last_uid)
            if not res.remaining:
                break
    assert seen == [1, 2, 3, 4, 5, 6, 7]
    assert state == (1, 7)


def test_uidvalidity_change_restarts(fake):
    conn = mail_fetch.connect("h", 993, "u", "secret")
    fake.uidvalidity = 2
    res = mail_fetch.fetch_folder(
        conn, "INBOX", uidvalidity=1, last_uid=12, since=date(2026, 1, 1),
        is_candidate=is_purchase_candidate,
    )
    assert [uid for uid, _ in res.messages] == [10, 12]


def test_malformed_from_header_does_not_crash(fake):
    fake.mailboxes["INBOX"][13] = (
        b"From: =?utf-8?q?Shop=0D=0AX?= <order@myshop.de>\r\n"
        b"Subject: Ihre Bestellung 12345\r\n\r\n1 x Akku-Staubsauger X5    249,00 EUR"
    )
    conn = mail_fetch.connect("h", 993, "u", "secret")
    res = mail_fetch.fetch_folder(
        conn, "INBOX", uidvalidity=None, last_uid=None, since=date(2026, 1, 1),
        is_candidate=is_purchase_candidate,
    )
    assert 13 in [uid for uid, _ in res.messages]
    from custom_components.smart_inventory.mail_parser import parse_message

    mail = parse_message(fake.mailboxes["INBOX"][13])
    assert mail.sender_address == "order@myshop.de"
    assert [i.name for i in mail.items] == ["Akku-Staubsauger X5"]
