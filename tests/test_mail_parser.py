"""Tests for the local e-mail purchase parser."""

from pathlib import Path

import pytest

from custom_components.smart_inventory.mail_parser import (
    is_purchase_candidate,
    parse_amount,
    parse_message,
    shop_from_sender,
)

MAILS = Path(__file__).parent / "mails"


def load(name):
    return parse_message((MAILS / name).read_bytes())


def test_jsonld_order():
    mail = load("jsonld_order.eml")
    assert mail.method == "jsonld"
    assert mail.shop == "Technikshop"
    assert mail.order_number == "4711-0815"
    assert str(mail.date) == "2026-11-30"
    first, second = mail.items
    assert first.name == "Bosch Akkuschrauber GSR 12V-15"
    assert first.price == 129.99
    assert first.manufacturer == "Bosch"
    assert first.url == "https://technikshop.de/p/123"
    assert (second.name, second.price, second.quantity) == ("Bit-Set 32-teilig", 14.9, 2)


def test_html_table_with_pdf():
    mail = load("table_shop.eml")
    assert mail.method == "heuristic"
    assert mail.subject == "Bestellbestätigung Nr. A-99887766"
    assert mail.order_number == "A-99887766"
    assert mail.total == 1377.98
    assert [(i.name, i.price, i.quantity) for i in mail.items] == [
        ("LG OLED55C47LA", 1299.0, 1),
        ("HDMI-Kabel 2m", 9.99, 2),
        ("Heizungssteuerung Smart Thermostat", 59.0, 1),
    ]
    assert [a.filename for a in mail.attachments] == ["Rechnung_A-99887766.pdf"]
    assert mail.attachments[0].content.startswith(b"%PDF")


def test_stacked_rows():
    mail = load("stacked.eml")
    assert mail.order_number == "302-1234567-7654321"
    assert [(i.name, i.price, i.quantity) for i in mail.items] == [
        ("Philips Hue White E27 Doppelpack, 1100 lm", 14.99, 2),
        ("Anker USB-C Ladegerät 65W", 39.99, 1),
    ]


def test_plain_text():
    mail = load("plaintext.eml")
    assert mail.shop == "Fahrradladen Meier"
    assert [(i.name, i.price) for i in mail.items] == [
        ("Fahrradschloss Abus Bordo 6000", 89.9),
        ("Fahrradhelm Uvex Active Gr. M", 69.0),
    ]
    assert mail.total == 158.9


def test_no_items():
    mail = load("noitems.eml")
    assert mail.items == []
    assert mail.method == "none"


@pytest.mark.parametrize(
    ("text", "value"),
    [("1.299,00", 1299.0), ("19,99", 19.99), ("19.99", 19.99), ("1,299.50", 1299.5),
     ("1.299", 1299.0), ("5", 5.0), ("1 299,00", 1299.0)],
)
def test_parse_amount(text, value):
    assert parse_amount(text) == value


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Ihre Bestellung bei Shop XY", True),
        ("Bestellbestätigung Nr. 123", True),
        ("Ihre Rechnung", True),
        ("Your order has shipped", True),
        ("Ihre Bestellung wurde storniert", False),
        ("Rücksendung erhalten – Bestellung 123", False),
        ("Newsletter Dezember", False),
        ("Spare 10% bei deinen nächsten 5 Bestellungen", False),
        ("Köstliche Angebote für deine nächsten Bestellungen 🍴", False),
        ("Passend zu Deiner Bestellung – das könnte Dich interessieren", False),
        ("Eine Lieferung aus der Bestellung #GMK25446 ist unterwegs", True),
        ("", False),
    ],
)
def test_candidate_filter(subject, expected):
    assert is_purchase_candidate(subject) is expected


def test_shop_from_sender():
    assert shop_from_sender("Amazon.de", "auto-confirm@amazon.de") == "Amazon.de"
    assert shop_from_sender("", "noreply@mediamarkt.de") == "Mediamarkt"
    assert shop_from_sender("noreply", "x@shop.example.com") == "Example"
