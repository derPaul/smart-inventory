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
        options={"scan_interval": 0, "min_price": 0, **(options or {})},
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


def _mail(uid_subject, sender, body, msgid, ctype="text/plain"):
    return (
        f"From: {sender}\r\nSubject: {uid_subject}\r\nMessage-ID: <{msgid}>\r\n"
        f"Date: Mon, 14 Dec 2026 10:00:00 +0100\r\nContent-Type: {ctype}; charset=utf-8\r\n"
        f"\r\n{body}\r\n"
    ).encode()


async def test_shipping_mails_make_no_placeholders(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Eine Sendung aus der Bestellung #GMK25446 ist unterwegs",
                 "GMKtec EU <service@gmktec.com>", "Ihr Paket ist unterwegs.", "s1@x"),
        2: _mail("Eine Lieferung aus der Bestellung #GMK25446 steht kurz vor dem Versand",
                 "GMKtec <service@gmktec.com>", "Bald geht es los.", "s2@x"),
        3: _mail("Bestellbestätigung #GMK25446", "GMKtec <service@gmktec.com>",
                 "Danke fuer Ihre Bestellung #GMK25446. Gesamtbetrag: 399,00 EUR", "o1@x"),
        4: _mail("Bestellung #GMK25446 bestätigt", "GMKtec EU <service@shop.gmktec.com>",
                 "Danke fuer Ihre Bestellung #GMK25446. Gesamtbetrag: 399,00 EUR", "o2@x"),
    }
    entry = await _setup(hass, tmp_path, [_account()])
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 1  # one placeholder for the whole order
    items = await entry.runtime_data.async_list()
    assert [i["name"] for i in items] == ["Einkauf bei GMKtec"]

    # the real order details arrive later: they replace the placeholder
    FakeIMAP.mailboxes["INBOX"][5] = _mail(
        "Rechnung zu Bestellung #GMK25446", "GMKtec <billing@gmktec.com>",
        "Bestellung #GMK25446\r\n\r\n1 x GMKtec Mini PC NucBox K8    399,00 EUR\r\n", "r1@x",
    )
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    items = await entry.runtime_data.async_list()
    assert [i["name"] for i in items] == ["GMKtec Mini PC NucBox K8"]


async def test_advertising_is_ignored(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Spare 10% bei deinen nächsten 5 Bestellungen", "Uber One <uberone@uber.com>",
                 "Jetzt bestellen! Pizza 9,99 EUR", "u1@x"),
        2: _mail("Passend zu Deiner Bestellung – das könnte Dich interessieren",
                 "tink.de <send@tink.io>", "Smarte Lampe 29,99 EUR", "t1@x"),
    }
    await _setup(hass, tmp_path, [_account()])
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["accounts"][0]["candidates"] == 0
    assert result["new_items"] == 0


async def test_deep_scan_continues_in_background(hass: HomeAssistant, tmp_path):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    raw = (MAILS / "plaintext.eml").read_bytes()
    FakeIMAP.mailboxes["INBOX"] = {
        uid: raw.replace(b"<plain-1@", f"<plain-{uid}@".encode()) for uid in range(1, 6)
    }
    entry = await _setup(hass, tmp_path, [_account()])
    with patch.object(mail_fetch, "HEADER_WINDOW", 2), patch(
        "custom_components.smart_inventory.mail_import.persistent_notification.async_create"
    ) as notify:
        result = await hass.services.async_call(
            DOMAIN, "scan_email", {}, blocking=True, return_response=True
        )
        assert result["remaining"] == 3
        assert entry.runtime_data.importer.scanning
        notify.assert_not_called()
        start = dt_util.utcnow()
        for step in range(1, 4):
            async_fire_time_changed(hass, start + timedelta(seconds=31 * step))
            await hass.async_block_till_done(wait_background_tasks=True)
    log = await hass.async_add_executor_job(entry.runtime_data.db.mail_log)
    assert len(log) == 5, (len(log), entry.runtime_data.importer.last_result)
    assert not entry.runtime_data.importer.scanning
    # one notification at the end, counting the whole deep scan
    assert notify.call_count == 1


async def test_payment_provider_creates_shop_placeholder(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail(
            "Ihr Einkauf bei Miele Vertriebsgesellschaft Deutschland KG – Sie bezahlen in 30 Tagen",
            "service@paypal.de <service@paypal.de>",
            "<p>Sie zahlen 99,90 EUR in 30 Tagen.</p>", "pp1@x", ctype="text/html",
        ),
        2: _mail("Zahlungsinformation für deine Bestellung bei babymarkt",
                 "Klarna <noreply-de@klarna.de>", "Betrag: 77,80 EUR", "k1@x"),
    }
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    items = await entry.runtime_data.async_list()
    assert sorted((i["name"], i["purchase_price"], i["shop"]) for i in items) == [
        ("Einkauf bei Miele Vertriebsgesellschaft Deutschland KG", 99.9,
         "Miele Vertriebsgesellschaft Deutschland KG"),
        ("Einkauf bei babymarkt", 77.8, "babymarkt"),
    ]


async def test_forget_processed(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path, [_account()])
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["new_items"] == 5
    for item in await entry.runtime_data.async_list():
        await entry.runtime_data.async_delete(item["id"])
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {"forget_processed": True}, blocking=True, return_response=True
    )
    assert result["new_items"] == 5


async def test_min_price(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path, [_account()], {"min_price": 30})
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    names = sorted(i["name"] for i in await entry.runtime_data.async_list())
    # HDMI-Kabel (9,99 €) and Hue (14,99 €/Stück) are below 30 €
    assert names == ["Anker USB-C Ladegerät 65W", "Heizungssteuerung Smart Thermostat",
                     "LG OLED55C47LA"]
    assert result["new_items"] == 3


async def test_blocked_senders_and_forwards(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Deine Rechnung von Apple", "Apple <no_reply@email.apple.com>",
                 "iCloud+ 2,99 EUR", "a1@x"),
        2: _mail("Fwd: Zahlungsinformation zu deiner Bestellung bei Zara",
                 "Jemand <someone@gmail.com>", "Kleid 49,99 EUR", "f1@x"),
        3: _mail("Kurze Erinnerung zu deiner Bestellung", "Zalando <info@zalando.de>",
                 "Schuhe 89,99 EUR", "e1@x"),
        4: _mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                 "Bestellung 12345\r\n\r\n1 x Akku-Staubsauger X5    249,00 EUR", "m1@x"),
    }
    entry = await _setup(
        hass, tmp_path, [_account()], {"blocked_senders": "apple.com, someone@gmail.com"}
    )
    result = await hass.services.async_call(
        DOMAIN, "scan_email", {}, blocking=True, return_response=True
    )
    assert result["accounts"][0]["candidates"] == 1
    assert [i["name"] for i in await entry.runtime_data.async_list()] == ["Akku-Staubsauger X5"]


async def test_bulk_actions(hass: HomeAssistant, tmp_path, hass_ws_client):
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    client = await hass_ws_client(hass)

    # bulk delete is refused for confirmed items
    await client.send_json_auto_id({"type": f"{DOMAIN}/bulk", "action": "delete"})
    assert not (await client.receive_json())["success"]

    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "delete", "status": "pending",
         "search": "Versandhaus"}
    )
    res = await client.receive_json()
    assert res["result"]["count"] == 2  # Hue + Anker, found via shop name

    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "confirm", "status": "pending"}
    )
    assert (await client.receive_json())["result"]["count"] == 3
    items = await entry.runtime_data.async_list()
    assert {i["status"] for i in items} == {"active"} and len(items) == 3


async def test_placeholder_without_total_needs_no_min_price(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Vielen Dank für Ihre Bestellung", "Möbelhaus Nord <shop@moebel-nord.de>",
                 "Wir haben Ihre Bestellung erhalten.", "p1@x"),
    }
    entry = await _setup(hass, tmp_path, [_account()], {"min_price": 30})
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    assert await entry.runtime_data.async_list() == []


async def test_repeated_product_from_same_shop_is_suggested_once(hass: HomeAssistant, tmp_path):
    body = "Bestellung {no}\r\n\r\n1 x Akku-Staubsauger X5    249,00 EUR"
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                 body.format(no="12345"), "r1@x"),
        2: _mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                 body.format(no="67890"), "r2@x"),
    }
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    assert len(await entry.runtime_data.async_list()) == 1


async def test_bulk_delete_by_ids(hass: HomeAssistant, tmp_path, hass_ws_client):
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    items = await entry.runtime_data.async_list()
    keep, drop = items[0], items[1:]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "delete", "status": "pending",
         "ids": [i["id"] for i in drop] + ["unknown"]}
    )
    assert (await client.receive_json())["result"]["count"] == len(drop)
    assert [i["id"] for i in await entry.runtime_data.async_list()] == [keep["id"]]


async def test_bulk_selection_confirms_and_deletes_any_status(
    hass: HomeAssistant, tmp_path, hass_ws_client
):
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    items = await entry.runtime_data.async_list()
    first, rest = items[0], items[1:]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "confirm", "ids": [first["id"]]}
    )
    assert (await client.receive_json())["result"]["count"] == 1
    # an explicit selection may delete confirmed items too
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "delete", "ids": [first["id"], rest[0]["id"]]}
    )
    assert (await client.receive_json())["result"]["count"] == 2
    left = await entry.runtime_data.async_list()
    assert [i["id"] for i in left] == [i["id"] for i in rest[1:]]
    # an empty selection is no licence to delete everything
    await client.send_json_auto_id({"type": f"{DOMAIN}/bulk", "action": "delete", "ids": []})
    assert not (await client.receive_json())["success"]


async def test_bulk_delete_email_only_keeps_manual_and_manuals(
    hass: HomeAssistant, tmp_path, hass_ws_client
):
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    manager = entry.runtime_data
    mails = await manager.async_list()
    with_manual = next(i for i in mails if not i["manual_count"])
    await manager.async_add_manual_url(with_manual["id"], "Anleitung", "https://example.com/a.pdf")
    mails = await manager.async_list()
    kept = {i["id"] for i in mails if i["manual_count"]}
    manual = await manager.async_add({"name": "Selbst angelegt", "status": "pending"})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/bulk", "action": "delete", "status": "pending",
         "source": "email", "without_manuals": True}
    )
    assert (await client.receive_json())["result"]["count"] == len(mails) - len(kept)
    left = {i["id"] for i in await manager.async_list()}
    assert with_manual["id"] in kept
    assert left == kept | {manual["id"]}


async def test_duplicates_grouped_and_resolved(hass: HomeAssistant, tmp_path, hass_ws_client):
    entry = await _setup(hass, tmp_path, [_account()])
    manager = entry.runtime_data
    keep = await manager.async_add({"name": "LG OLED55CX9LA 139 cm OLED Fernseher",
                                    "order_number": "305-1", "purchase_price": 1399,
                                    "status": "pending"})
    short = await manager.async_add({"name": "LG OLED55CX9LA", "order_number": "305-1",
                                     "purchase_price": 1399, "status": "pending"})
    other = await manager.async_add({"name": "Anderes", "purchase_price": 1399,
                                     "status": "pending"})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": f"{DOMAIN}/list", "duplicates": True})
    items = (await client.receive_json())["result"]["items"]
    assert {i["id"] for i in items} == {keep["id"], short["id"]}
    assert {i["duplicate_count"] for i in items} == {2}

    await client.send_json_auto_id({"type": f"{DOMAIN}/get", "item_id": short["id"]})
    detail = (await client.receive_json())["result"]
    assert [d["id"] for d in detail["duplicates"]] == [keep["id"]]

    await client.send_json_auto_id({"type": f"{DOMAIN}/resolve_duplicates"})
    assert (await client.receive_json())["result"]["count"] == 1
    remaining = {i["id"] for i in await manager.async_list()}
    assert remaining == {keep["id"], other["id"]}


async def test_resolve_duplicates_keeps_chosen_and_confirmed(hass: HomeAssistant, tmp_path):
    entry = await _setup(hass, tmp_path, [_account()])
    manager = entry.runtime_data
    base = {"order_number": "A1", "purchase_price": 50}
    confirmed = await manager.async_add({**base, "name": "Kurz", "status": "active"})
    longer = await manager.async_add({**base, "name": "Viel längerer Name", "status": "pending"})
    chosen = await manager.async_add({**base, "name": "Gewählt", "status": "pending"})
    assert await manager.async_resolve_duplicates(chosen["id"]) == 1
    assert {i["id"] for i in await manager.async_list()} == {confirmed["id"], chosen["id"]}
    assert await manager.async_resolve_duplicates() == 1  # confirmed wins over pending
    assert [i["id"] for i in await manager.async_list()] == [confirmed["id"]]
    assert longer  # removed in the first call


async def test_imported_items_carry_order_number(hass: HomeAssistant, tmp_path):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                 "Bestellung 12345\r\n\r\n1 x Akku-Staubsauger X5    249,00 EUR", "o1@x"),
    }
    entry = await _setup(hass, tmp_path, [_account()])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    assert [i["order_number"] for i in await entry.runtime_data.async_list()] == ["12345"]


async def test_mail_debug(hass: HomeAssistant, tmp_path, hass_ws_client):
    FakeIMAP.mailboxes["INBOX"] = {
        1: _mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                 "Bestellung 12345\r\n\r\n1 x Akku-Staubsauger X5    249,00 EUR", "d1@x"),
        2: _mail("Hallo", "Freund <a@b.de>", "Privat", "d2@x"),
    }
    await _setup(hass, tmp_path, [_account()])
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/mail_debug", "query": "12345"})
    mails = (await client.receive_json())["result"]["mails"]
    assert len(mails) == 1
    assert mails[0]["order_number"] == "12345"
    assert mails[0]["items"][0]["name"] == "Akku-Staubsauger X5"
    assert "Akku-Staubsauger" in mails[0]["rows"]


def _gmail_account(purchases_only: bool):
    return ConfigSubentryData(
        data={**ACCOUNT, "provider": "gmail", "username": "paul@gmail.com",
              "host": "imap.gmail.com", "gmail_purchases_only": purchases_only},
        subentry_type="mail_account", title="paul@gmail.com", unique_id=None,
    )


def _with_category(raw: bytes, category: str) -> bytes:
    return f"X-Test-Category: {category}\r\n".encode() + raw


@pytest.mark.parametrize("purchases_only", [True, False])
async def test_gmail_purchases_only(hass: HomeAssistant, tmp_path, purchases_only):
    body = "Bestellung {no}\r\n\r\n1 x {name}    249,00 EUR"
    FakeIMAP.gm_queries = []
    FakeIMAP.mailboxes["INBOX"] = {
        1: _with_category(_mail("Ihre Bestellung bei MyShop", "MyShop <order@myshop.de>",
                                body.format(no="12345", name="Akku-Staubsauger X5"), "g1@x"),
                          "purchases"),
        2: _with_category(_mail("Ihre Bestellung bei Anderswo", "Anderswo <order@anderswo.de>",
                                body.format(no="67890", name="Kaffeemaschine K2"), "g2@x"),
                          "updates"),
    }
    entry = await _setup(hass, tmp_path, [_gmail_account(purchases_only)])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    names = sorted(i["name"] for i in await entry.runtime_data.async_list())
    if purchases_only:
        assert names == ["Akku-Staubsauger X5"]
        assert FakeIMAP.gm_queries and set(FakeIMAP.gm_queries) == {"category:purchases"}
    else:
        assert names == ["Akku-Staubsauger X5", "Kaffeemaschine K2"]
        assert FakeIMAP.gm_queries == []


async def test_purchases_only_ignored_for_other_providers(hass: HomeAssistant, tmp_path):
    FakeIMAP.gm_queries = []
    data = {**ACCOUNT, "gmail_purchases_only": True}  # web.de
    sub = ConfigSubentryData(data=data, subentry_type="mail_account", title="paul@web.de",
                             unique_id=None)
    await _setup(hass, tmp_path, [sub])
    await hass.services.async_call(DOMAIN, "scan_email", {}, blocking=True)
    assert FakeIMAP.gm_queries == []
