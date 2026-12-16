"""End-to-end tests of the e-mail import inside Home Assistant."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.smart_inventory import mail_fetch
from custom_components.smart_inventory.const import DOMAIN

from .fake_imap import FakeIMAP

MAILS = Path(__file__).parent / "mails"

ACCOUNT = {
    "provider": "webde",
    "username": "paul@web.de",
    "password": "secret",
    "folders": "INBOX",
    "host": "imap.web.de",
    "port": 993,
}


@pytest.fixture(autouse=True)
def fake_imap():
    FakeIMAP.mailboxes = {
        "INBOX": {
            1: (MAILS / "table_shop.eml").read_bytes(),
            2: (MAILS / "stacked.eml").read_bytes(),
            3: (MAILS / "noitems.eml").read_bytes(),
            4: b"Subject: Urlaubsfotos\r\nMessage-ID: <x@y>\r\n\r\nHallo",
        }
    }
    FakeIMAP.uidvalidity = 7
    with patch.object(mail_fetch.imaplib, "IMAP4_SSL", FakeIMAP):
        yield


async def _setup(hass, tmp_path, subentries=(), options=None):
    hass.config.config_dir = str(tmp_path)
    await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"scan_interval": 0, **(options or {})},
        subentries_data=list(subentries),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _account():
    return ConfigSubentryData(
        data=ACCOUNT, subentry_type="mail_account", title="paul@web.de", unique_id=None
    )


async def test_subentry_flow(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "mail_account"), context={"source": "user"}
    )
    assert result["type"] == "form"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"provider": "gmail", "username": "paul@gmail.com", "password": "wrong", "folders": "INBOX"},
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"provider": "gmail", "username": "paul@gmail.com", "password": "secret", "folders": "INBOX"},
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    sub = next(iter(entry.subentries.values()))
    assert sub.data["host"] == "imap.gmail.com"
    assert sub.data["port"] == 993

    # same address twice is refused
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "mail_account"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"provider": "gmail", "username": "PAUL@gmail.com", "password": "secret", "folders": "INBOX"},
    )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_scan_creates_pending_items(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path, [_account()])
    with patch(
        "custom_components.smart_inventory.mail_import.persistent_notification.async_create"
    ) as notify:
        result = await hass.services.async_call(
            DOMAIN, "scan_email", {}, blocking=True, return_response=True
        )
    assert "**5** neue Artikel" in notify.call_args.args[1]
    assert result["new_items"] == 5, result
    assert result["errors"] == []
    account = result["accounts"][0]
    assert account["scanned"] == 4
    assert account["candidates"] == 3  # holiday photos are never downloaded

    manager = entry.runtime_data
    items = await manager.async_list(status="pending")
    names = sorted(i["name"] for i in items)
    assert names == sorted(
        ["LG OLED55C47LA", "HDMI-Kabel 2m", "Heizungssteuerung Smart Thermostat",
         "Philips Hue White E27 Doppelpack, 1100 lm", "Anker USB-C Ladegerät 65W"]
    )
    hdmi = next(i for i in items if i["name"] == "HDMI-Kabel 2m")
    assert hdmi["quantity"] == 2
    assert hdmi["shop"] == "Elektromarkt Online"
    assert hdmi["purchase_date"] == "2026-12-01"
    assert hdmi["source"] == "email"
    assert "A-99887766" in hdmi["notes"]
    # invoice PDF attached
    full = await manager.async_get(hdmi["id"])
    assert full["manuals"][0]["title"].startswith("Rechnung")

    await hass.async_block_till_done()
    assert hass.states.get("sensor.smart_inventory_items_to_review").state == "5"

    # second run: nothing new, nothing duplicated
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 0

    # a full rescan skips mails that were already processed
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {"full_rescan": True}, blocking=True, return_response=True
    )
    assert result["new_items"] == 0
    assert result["accounts"][0]["candidates"] == 3

    # discarded items do not come back
    await manager.async_delete(hdmi["id"])
    FakeIMAP.mailboxes["INBOX"][5] = (MAILS / "plaintext.eml").read_bytes()
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 2
    assert len(await manager.async_list(status="pending")) == 6

    log = await hass.async_add_executor_job(manager.db.mail_log)
    assert {row["result"] for row in log} == {"heuristic", "none"}


async def test_shipping_mail_does_not_duplicate(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    before = len(await entry.runtime_data.async_list())
    # same order, different mail (e.g. shipping confirmation)
    raw = (MAILS / "table_shop.eml").read_bytes().replace(
        b"Message-ID: <abc123@elektromarkt-online.de>",
        b"Message-ID: <versand-1@elektromarkt-online.de>",
    ).replace(b"Bestellbest=C3=A4tigung", b"Rechnung")
    FakeIMAP.mailboxes["INBOX"][9] = raw
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["accounts"][0]["candidates"] == 1
    assert result["new_items"] == 0
    assert len(await entry.runtime_data.async_list()) == before


async def test_auth_error_reported(hass: HomeAssistant, tmp_path):
    bad = ConfigSubentryData(
        data={**ACCOUNT, "password": "wrong"}, subentry_type="mail_account",
        title="paul@web.de", unique_id=None,
    )
    await _setup(hass, tmp_path, [bad])
    with patch(
        "custom_components.smart_inventory.mail_import.persistent_notification.async_create"
    ) as notify:
        result = await hass.services.async_call(
            DOMAIN, "scan_email", {}, blocking=True, return_response=True
        )
    assert result["errors"][0]["error"].startswith("Anmeldung fehlgeschlagen")
    assert result["new_items"] == 0
    assert "Anmeldung fehlgeschlagen" in notify.call_args.args[1]


async def test_placeholder(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: b"From: =?utf-8?q?M=C3=B6belhaus_Nord?= <a@b-shop.de>\r\nSubject: Ihre Bestellung 12345\r\n"
        b"Message-ID: <p1@b>\r\nDate: Mon, 7 Dec 2026 10:00:00 +0100\r\n\r\n"
        b"Danke fuer Ihre Bestellung. Gesamtbetrag: 49,90 EUR\r\n"
    }
    entry = await _setup(hass, tmp_path, [_account()])
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 1
    item = (await entry.runtime_data.async_list())[0]
    assert item["name"] == "Einkauf bei Möbelhaus Nord"
    assert item["purchase_price"] == 49.9


async def test_websocket_mail(hass: HomeAssistant, tmp_path, hass_ws_client):
    await _setup(hass, tmp_path, [_account()])
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/scan_email"})
    res = await client.receive_json()
    assert res["success"] and res["result"]["new_items"] == 5
    await client.send_json_auto_id({"type": f"{DOMAIN}/mail_status"})
    res = await client.receive_json()
    assert res["result"]["accounts"] == ["paul@web.de"]
    assert len(res["result"]["log"]) == 3
    await client.send_json_auto_id({"type": f"{DOMAIN}/list"})
    res = await client.receive_json()
    assert res["result"]["mail_accounts"] == 1


async def test_options_flow(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "default_depreciation_years": 6,
            "residual_percent": 5,
            "scan_interval": 30,
            "lookback_days": 365,
            "include_keywords": "bestellung, rechnung",
            "exclude_keywords": "storno",
            "create_placeholder": False,
            "ollama_model": "qwen2.5:7b",
        },
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["scan_interval"] == 30
    assert entry.runtime_data.importer._include() == ["bestellung", "rechnung"]


async def test_ollama_optional(hass: HomeAssistant, tmp_path, aioclient_mock):
    import json as _json

    FakeIMAP.mailboxes["INBOX"] = {2: (MAILS / "stacked.eml").read_bytes()}
    aioclient_mock.post(
        "http://192.168.1.50:11434/api/chat",
        json={"message": {"content": _json.dumps({"items": [
            {"name": "Hue White E27", "manufacturer": "Philips", "quantity": 2, "unit_price": 14.99}
        ]})}},
    )
    entry = await _setup(
        hass, tmp_path, [_account()], {"ollama_url": "http://192.168.1.50:11434"}
    )
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 1
    item = (await entry.runtime_data.async_list())[0]
    assert (item["name"], item["manufacturer"], item["quantity"]) == ("Hue White E27", "Philips", 2)
    body = aioclient_mock.mock_calls[0][2]
    assert body["model"] == "qwen2.5:7b" and body["stream"] is False


async def test_ollama_unreachable_falls_back(hass: HomeAssistant, tmp_path, aioclient_mock):
    FakeIMAP.mailboxes["INBOX"] = {2: (MAILS / "stacked.eml").read_bytes()}
    aioclient_mock.post("http://192.168.1.50:11434/api/chat", status=500)
    await _setup(hass, tmp_path, [_account()], {"ollama_url": "http://192.168.1.50:11434"})
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 2  # rule-based result
