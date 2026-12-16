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
