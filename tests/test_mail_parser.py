"""Tests for the local e-mail purchase parser."""

from pathlib import Path

import pytest

from custom_components.smart_inventory.mail_parser import (
    parse_rows,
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
        ("Fwd: Zahlungsinformation zu deiner Bestellung bei Zara", False),
        ("WG: Ihre Bestellung 123", False),
        ("Kurze Erinnerung zu deiner Bestellung bei Zalando.", False),
        ("Geschenk für Deine letzte Bestellung", False),
        ("", False),
    ],
)
def test_candidate_filter(subject, expected):
    assert is_purchase_candidate(subject) is expected


def test_shop_from_sender():
    assert shop_from_sender("Amazon.de", "auto-confirm@amazon.de") == "Amazon.de"
    assert shop_from_sender("", "noreply@mediamarkt.de") == "Mediamarkt"
    assert shop_from_sender("noreply", "x@shop.example.com") == "Example"


def _raw(subject, sender, html):
    return (
        f"From: {sender}\r\nSubject: {subject}\r\nMessage-ID: <t@x>\r\n"
        "Date: Wed, 11 Nov 2026 10:00:00 +0100\r\nMIME-Version: 1.0\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n" + html
    ).encode()


def test_order_number_needs_a_digit():
    mail = parse_message(_raw(
        "Deine Bestellung wurde versandt", "Shop <a@shop.de>",
        "<p>Deine Bestellung wurde versandt. Bestellung jetzt verfolgen.</p>",
    ))
    assert mail.order_number is None
    mail = parse_message(_raw(
        "Bestellung #GMK25446", "Shop <a@shop.de>", "<p>Bestellung #GMK25446</p>"
    ))
    assert mail.order_number == "GMK25446"


def test_payment_provider_mail():
    mail = parse_message(_raw(
        "Ihr Einkauf bei Miele Vertriebsgesellschaft Deutschland KG – Sie bezahlen in 30 Tagen",
        "service@paypal.de <service@paypal.de>",
        "<table><tr><td>Max Mustermann, Sie zahlen EUR in 30 Tagen.</td><td>99,90 €</td></tr>"
        "<tr><td>Wie geht's weiter?</td><td>99,90 €</td></tr></table>",
    ))
    assert mail.payment_provider
    assert mail.items == []
    assert mail.shop == "Miele Vertriebsgesellschaft Deutschland KG"
    assert mail.total == 99.9


def test_junk_rows_are_not_items():
    html = (
        "<table>"
        "<tr><td>Sie zahlen EUR am 11. Dezember 2026</td><td>99,90 €</td></tr>"
        "<tr><td>Verwendungszweck</td><td>77,80 €</td></tr>"
        "<tr><td>Wird nicht auf dem Ladenbeleg angezeigt</td><td>77,80 €</td></tr>"
        "<tr><td>Visa •••• 3959</td><td>25,95 €</td></tr>"
        "<tr><td>UVP</td><td>399,80 €</td></tr>"
        "<tr><td>Unter</td><td>10,00 €</td></tr>"
        "<tr><td>Spare bei deinem Lieblingsessen 15 %</td><td>15,00 €</td></tr>"
        "<tr><td>Philips Hue Flux Gradient Outdoor Lightstrip 5m</td><td>229,95 €</td></tr>"
        "</table>"
    )
    mail = parse_message(_raw("Ihre Rechnung", "Shop <a@shop.de>", html))
    assert [i.name for i in mail.items] == ["Philips Hue Flux Gradient Outdoor Lightstrip 5m"]


def test_promo_senders_are_skipped():
    assert not is_purchase_candidate(
        "Wichtig: Monatsabrechnung wird bald zu Kauf auf Rechnung",
        "Amazon.de <promotion5@amazon.de>",
    )
    assert is_purchase_candidate(
        "Ihre Amazon.de Bestellung", "Amazon.de <bestellbestaetigung@amazon.de>"
    )


def test_shop_name_cleanup():
    assert shop_from_sender("Dein tink Team", "service@tink.de") == "tink"
    assert shop_from_sender(
        "Telekom Deutschland GmbH {NoReply}", "rechnungonline@telekom.de"
    ) == "Telekom Deutschland GmbH"


def test_blocked_senders():
    assert not is_purchase_candidate("Deine Rechnung von Apple", "Apple <no_reply@email.apple.com>")
    assert not is_purchase_candidate("Ihre Rechnung", "x <rechnungsstelle@1und1.de>")
    assert is_purchase_candidate("Ihre Bestellung", "Shop <a@pineapple.com>")
    assert not is_purchase_candidate(
        "Ihre Bestellung", "Shop <a@shop.de>", blocked=["a@shop.de"]
    )
    assert is_purchase_candidate("Ihre Bestellung", "Shop <b@shop.de>", blocked=["a@shop.de"])


def test_recommendation_block_is_ignored():
    rows = [
        ["Bosch ErgoMixx Stabmixer MS6CB61V1", "1", "104,16 €"],
        ["Gesamtbetrag", "104,16 €"],
        ["Kunden, die diesen Artikel kauften, kauften auch"],
        ["Philips Hue Bewegungssensor intelligenter", "34,95 €"],
        ["Das könnte dir gefallen"],
        ["Weber Pizzaheber", "49,99 €"],
    ]
    items, total = parse_rows(rows)
    assert [i.name for i in items] == ["Bosch ErgoMixx Stabmixer MS6CB61V1"]
    assert total == 104.16


def test_discount_and_sum_rows_are_no_items():
    rows = [
        ["Sneaker Air", "79,95 €"],
        ["30% Extra", "-23,99 €"],
        ["Rechnungssumme", "55,96 €"],
        ["Verkauft von: Amazon EU S.a.r.L.", "55,96 €"],
    ]
    items, total = parse_rows(rows)
    assert [i.name for i in items] == ["Sneaker Air"]
    assert total == 55.96


def test_items_after_grand_total_are_ignored():
    rows = [
        ["LG OLED55CX9LA Fernseher", "1.399,00 €"],
        ["Zwischensumme", "1.399,00 €"],
        ["Versand", "0,00 €"],
        ["Gesamtbetrag", "1.399,00 €"],
        ["Philips Hue Bewegungssensor", "34,95 €"],
    ]
    items, total = parse_rows(rows)
    assert [i.name for i in items] == ["LG OLED55CX9LA Fernseher"]
    assert total == 1399.0


def test_total_before_items_still_parses():
    rows = [["Bestellsumme", "59,90 €"], ["Akku-Bohrschrauber", "59,90 €"]]
    items, total = parse_rows(rows)
    assert [i.name for i in items] == ["Akku-Bohrschrauber"]


@pytest.mark.parametrize(
    ("subject", "sender", "shop"),
    [
        ("Sie haben eine Bestellung über 533,83 EUR an Apple Store gesendet", "", "Apple Store"),
        ("Sie haben eine Bestellung über 131,08 EUR an Apple Store übermittelt", "", "Apple Store"),
        ("Zahlungsinformation zu deiner Bestellung bei Outlet46.de GmbH (fällig am 24.09.2019)",
         "Klarna | Outlet46.de GmbH", "Outlet46.de GmbH"),
        ("Deine Zahlungsinformation", "Klarna | Vestiaire Collective", "Vestiaire Collective"),
        ("ABOUT YOU: Zahlungseingangsbestätigung für Ihre Bestellung vom 30.03.2019",
         "aboutyou@ratepay.de", "ABOUT YOU"),
        ("Deine Zahlung", "Klarna", None),
    ],
)
def test_payment_shop(subject, sender, shop):
    from custom_components.smart_inventory.mail_parser import payment_shop

    assert payment_shop(subject, sender) == shop


def test_klarna_monthly_statement_is_no_purchase():
    assert not is_purchase_candidate("Deine Monatsrechnung", "Klarna <noreply-de@klarna.de>")


def test_imprint_rows_are_no_items():
    rows = [
        ["Seidentuch Carré 90", "450,00 €"],
        ["Hermès Sellier Kapitalgesellschaft mit einem gezeichneten Kapital von 4.976.000 €"],
        ["Hermès Sellier, gezeichnetes Kapital 4.976.000 €, Handelsregister Paris"],
    ]
    items, _ = parse_rows(rows)
    assert [i.name for i in items] == ["Seidentuch Carré 90"]


def test_huge_numbers_and_link_rows_are_no_prices():
    rows = [["Rechnung ansehen", "4.589.564"], ["Wasserkocher", "39,99 €"]]
    items, _ = parse_rows(rows)
    assert [i.name for i in items] == ["Wasserkocher"]


def test_last_round_of_payment_mails():
    from custom_components.smart_inventory.mail_parser import payment_shop

    assert payment_shop(
        "Zahlung für deine Bestellung bei berliner-kaffeeroesterei.de wird bearbeitet", "Klarna"
    ) == "berliner-kaffeeroesterei.de"
    assert not is_purchase_candidate(
        "Die Zahlung für deine Monatsabrechnung für Mai ist in 5 Tag(en) fällig",
        "no-reply@amazon.de",
    )


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("<td>sG-Pb-Dd-22x22-HoWe </td>", "sG-Pb-Dd-22x22-HoWe"),
        ("&lt;b&gt;Akku-Bohrer&lt;/b&gt; &amp; Koffer", "Akku-Bohrer & Koffer"),
        ("[MINERALIZE SKINFINISH NATURAL - Highlighter]", "MINERALIZE SKINFINISH NATURAL - Highlighter"),
        ("Amazon eero 6+ Mesh-WLAN-Router |...", "Amazon eero 6+ Mesh-WLAN-Router"),
        ("Weber® Pizzaheber, Pizzaschaufel...", "Weber® Pizzaheber, Pizzaschaufel"),
        ("✔️ Louis Vuitton Portemonnaie…", "Louis Vuitton Portemonnaie"),
        ("Horizon Forbidden West [PlayStation 5]", "Horizon Forbidden West [PlayStation 5]"),
        ("LG OLED55CX9LA 139 cm OLED Fernseher (4K, Dual...", "LG OLED55CX9LA 139 cm OLED Fernseher"),
        ("Bosch ErgoMixx (1000 W) Stabmixer", "Bosch ErgoMixx (1000 W) Stabmixer"),
    ],
)
def test_clean_name(raw, clean):
    from custom_components.smart_inventory.mail_parser import clean_name

    assert clean_name(raw) == clean


@pytest.mark.parametrize(
    "row",
    ["Größe: S/M", "Lieferart: Paketdienst", "Color: gold piqûres écrues", "1 Artikel",
     "Art. Nr.: 9889346", "Stückpreis", "One Size", "eBay-Käuferschutz"],
)
def test_field_rows_are_no_items(row):
    items, _ = parse_rows([[row, "129,00 €"]])
    assert items == []


def test_html_remnants_in_rows_are_cleaned():
    items, _ = parse_rows([["<td>Akku-Staubsauger X5</td>", "249,00 €"]])
    assert [i.name for i in items] == ["Akku-Staubsauger X5"]
