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
        ("Hoppla, deine Bestellung ist noch nicht abgeschlossen", False),
        ("Passendes Zubehör zu deiner letzten Bestellung", False),
        ("Passend zu Ihrer letzten Bestellung: Smart Home sinnvoll erweitern", False),
        ("💧 Schon gesehen? Unser Tipp passend zu Ihrer Bestellung", False),
        ("Bis zu 43 % Osterrabatt auf Deine Bestellung", False),
        ("Bestellbestätigung Nr. 4305674", True),
        ("ABOUT YOU [DE] - Retourenbestätigung: ayou-139-118336792", False),
        ("Ihre Rücksendung ist angekommen", False),
        ("Deine Rückerstattung wurde veranlasst", False),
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


def _amazon(subject, html):
    return (
        "From: Amazon.de <bestellbestaetigung@amazon.de>\r\n"
        f"Subject: {subject}\r\nMessage-ID: <amz@x>\r\n"
        "Date: Sun, 30 Oct 2022 10:00:00 +0100\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n" + html
    ).encode()


def test_amazon_2022_seller_row_price_and_ads():
    from custom_components.smart_inventory.mail_parser import parse_message

    mail = parse_message(_amazon(
        'Ihre Amazon.de Bestellung von "CASH-MERE.CH 100% Kaschmir..." und 1 andere(r) Artikel.',
        "<p>Bestellbestätigung Bestellung # 304-3118565-8196315</p>"
        "<table><tr><td>Endbetrag inkl. USt.:</td><td>EUR 150,00</td></tr></table>"
        "<p>CASH-MERE.CH 100% Kaschmir Damen Yogahose (Schwarz, M)</p>"
        "<p>Zustand: Neu</p><p>Verkauft von: CASH-MERE</p>"
        "<table><tr><td>Versand durch Amazon</td><td>EUR 150,00</td></tr></table>"
        "<p>Wir freuen uns auf Ihren nächsten Besuch!</p><p>Amazon.de</p>"
        "<p>Weiter einkaufen</p>"
        "<p>LAMO Manufaktur Wandregal Holz...</p><p>41,99 €</p>"
        "<p>2022 Apple MacBook Air Laptop mit M2...</p><p>1.577,98 €</p>",
    ))
    assert [(i.name, i.price) for i in mail.items] == [
        ("CASH-MERE.CH 100% Kaschmir Damen Yogahose (Schwarz, M)", 150.0)
    ]
    assert mail.order_number == "304-3118565-8196315"


def test_amazon_split_order_keeps_both_items():
    from custom_components.smart_inventory.mail_parser import parse_message

    def order(no, size, price):
        return (
            f"<p>Bestellnummer #{no}</p><p>Aufgegeben am 30. Oktober 2022</p>"
            f"<table><tr><td>Endbetrag inkl. USt.:</td><td>EUR {price},00</td></tr></table>"
            f"<p>CASH-MERE.CH Kaschmir Yogahose (Schwarz, {size})</p>"
            "<p>Zustand: Neu</p><p>Verkauft von: CASH-MERE</p>"
            f"<table><tr><td>Versand durch Amazon</td><td>EUR {price},00</td></tr></table>"
        )

    mail = parse_message(_amazon(
        'Ihre Amazon.de Bestellung von "CASH-MERE.CH Kaschmir..." und 1 andere(r) Artikel.',
        "<p>Bestellbestätigung Bestellung # 304-3118565-8196315</p>"
        + order("304-3118565-8196315", "M", 150)
        + order("304-1898156-0274717", "L", 155)
        + "<p>Weiter einkaufen</p><p>2022 Apple MacBook Air Laptop mit M2...</p>"
        "<p>1.577,98 €</p>",
    ))
    assert [(i.name, i.price) for i in mail.items] == [
        ("CASH-MERE.CH Kaschmir Yogahose (Schwarz, M)", 150.0),
        ("CASH-MERE.CH Kaschmir Yogahose (Schwarz, L)", 155.0),
    ]


def test_amazon_2024_order_header_in_own_row():
    rows = [[r] for r in [
        "Bestellung #", "028-6893712-4789164", "Bestelldetails anzeigen",
        "YOODI Reiserucksack Easyjet Handgepä...", "Zustand: Neu", "Verkauft von: YOODI",
        "Versand durch Amazon", "Menge: 1", "EUR 45,19",
    ]] + [["Endbetrag inkl. USt.:", "EUR 45,19"]] + [[r] for r in [
        "Bestellbestätigung", "Bestellung #", "028-9960871-1559518",
        "Silk'n Ersatzbürstenköpfe, Familienp...", "Zustand: Neu",
        "Verkauft von: Deltatecc GmbH", "Menge: 1", "EUR 39,99",
    ]] + [["Endbetrag:", "EUR 39,99"]] + [[r] for r in [
        "Auf Artikel bezogen, die du angesehen hast", "Bosch Akku Rasentrimmer...", "219,00 €",
    ]]
    items, _ = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ("YOODI Reiserucksack Easyjet Handgepä", 45.19),
        ("Silk'n Ersatzbürstenköpfe, Familienp", 39.99),
    ]


def test_amazon_lines_inside_one_cell():
    items, total = parse_rows([
        ["Bestellnummer: #\n028-9960871-1559518"],
        ["Silk'n Ersatzbürstenköpfe, Familienp...\nZustand: Neu\n"
         "Verkauft von: Deltatecc GmbH\nEUR 39,99"],
        ["Gesamtbetrag der Bestellung:", "EUR 39,99"],
        ["Weiter einkaufen"],
        ["Apple Pencil Pro: Fortschrittliche..."], ["129,00 €"],
    ])
    assert [(i.name, i.price) for i in items] == [("Silk'n Ersatzbürstenköpfe, Familienp", 39.99)]
    assert total == 39.99


def test_amazon_2022_real_cell_structure():
    name = "CASH-MERE.CH 100% Kaschmir Damen Yogahose (Schwarz, {})"
    rows = [
        ["Bestellbestätigung Bestellung # 304-3118565-8196315\nBestellung # 304-1898156-0274717"],
        ["Bestellnummer #304-3118565-8196315\nAufgegeben am 30. Oktober 2022"],
        ["Bestelldetails anzeigen"],
        ["Endbetrag inkl. USt.:", "EUR 150,00"],
        ["Gewählte Zahlungsart:", "Visa"],
        ["Zustellung:\nDonnerstag, 3 November\nVersandart:\nPremiumversand",
         "Die Bestellung geht an:\nPaul\nBerlin, Berlin\nDeutschland"],
        [name.format("M") + "\nZustand: Neu\nVerkauft von: CASH-MERE\nVersand durch Amazon",
         "EUR 150,00"],
        ["Bestellnummer #304-1898156-0274717\nAufgegeben am 30. Oktober 2022"],
        ["Endbetrag inkl. USt.:", "EUR 155,00"],
        ["Zustellung:\nMittwoch, 2 November", "Die Bestellung geht an:\nPaul"],
        [name.format("L") + "\nZustand: Neu\nVerkauft von: CASH-MERE\nVersand durch Amazon",
         "EUR 155,00"],
        ["Wir freuen uns auf Ihren nächsten Besuch!\nAmazon.de"],
        ["Weiter einkaufen"],
        ["2022 Apple MacBook Air Laptop mit M2..."], ["1.577,98 €"],
    ]
    items, total = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        (name.format("M"), 150.0), (name.format("L"), 155.0)
    ]
    assert total == 155.0


def test_ebay_recommendation_cards_are_ads():
    rows = [[r] for r in [
        "Hallo waterboy, verfolgen Sie den Sendungsstatus Ihrer Bestellung!",
        "Einzelheiten zu Ihrem Kauf",
        "Ubiquiti UniFi Dream Machine Special Edition - Netzwerk-Verwaltungsgerät",
    ]] + [["Preis:", "EUR 500,00"], ["Bestellnummer:", "02-13551-18710"]] + [[r] for r in [
        "Status prüfen",
        "Beliebt und passend zu Ihren Interessen", "FAST AUSVERKAUFT",
        "UbiQuiti UniFi Dream Mac…", "EUR 542,90", "Sofort-Kaufen", "Gewerblich",
        "Anzeigen passend zu Ihrem Kauf", "FRITZ!Box 5690…", "EUR 319,00", "Sofort-Kaufen",
    ]]
    items, _ = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ("Ubiquiti UniFi Dream Machine Special Edition - Netzwerk-Verwaltungsgerät", 500.0)
    ]


def test_ebay_ads_without_heading_stop_at_buy_now():
    rows = [[r] for r in ["Philips Hue Wh…", "EUR 119,99", "Oder Preisvorschlag",
                          "Philips Hue Re…", "EUR 117,98", "Sofort-Kaufen"]]
    items, _ = parse_rows(rows)
    assert len(items) <= 1


def test_rows_after_grand_total_are_ads():
    items, total = parse_rows([
        ["Akku-Staubsauger X5", "249,00 €"],
        ["Gesamtbetrag", "249,00 €"],
        ["Fernseher OLED 55 Zoll", "1.299,00 €"],
    ])
    assert [i.name for i in items] == ["Akku-Staubsauger X5"]
    assert total == 249.0


def test_paid_amount_beats_subtotal():
    _, total = parse_rows([
        ["Zwischensumme:", "EUR 33,61"],
        ["Gutschein eingelöst:", "-EUR 15,32"],
        ["Endbetrag inkl. USt.:", "EUR 23,67"],
    ])
    assert total == 23.67


def test_amazon_2020_only_ads_falls_back_to_nothing():
    from custom_components.smart_inventory.mail_parser import parse_message

    mail = parse_message(_amazon(
        "Ihre Amazon.de Bestellung # 305-9925133-7245935 von 2-Artikeln",
        "<table><tr><td>Zwischensumme:</td><td>EUR 33,61</td></tr>"
        "<tr><td>Gutschein eingelöst:</td><td>-EUR 15,32</td></tr>"
        "<tr><td>Endbetrag inkl. USt.:</td><td>EUR 23,67</td></tr></table>"
        "<p>Wir freuen uns auf Ihren nächsten Besuch!</p><p>Amazon.de</p>"
        "<p>Top-Angebote für Sie</p>"
        "<p>LG OLED55CX9LA 139 cm OLED Fernseher (4K, Dual...</p><p>EUR 1.603,99</p>",
    ))
    assert mail.items == []


def test_amazon_shipping_mail_order_number_with_hash():
    from custom_components.smart_inventory.mail_parser import parse_message

    mail = parse_message(_amazon(
        'Ihre Amazon.de-Bestellung mit "CASH-MERE.CH 100% Kaschmir..." wurde versandt!',
        "<p>Versandbestätigung Bestellnummer: #304-3118565-8196315</p>"
        "<p>Bestellübersicht</p>"
        "<p>CASH-MERE.CH 100% Kaschmir Damen Yogahose (Schwarz, M)</p>"
        "<table><tr><td>Verkauft von: CASH-MERE</td><td>EUR 150,00</td></tr></table>"
        "<p>Weiter einkaufen</p><p>AceList Wandregal Holz...</p><p>27,79 €</p>",
    ))
    assert mail.order_number == "304-3118565-8196315"
    assert [(i.name, i.price) for i in mail.items] == [
        ("CASH-MERE.CH 100% Kaschmir Damen Yogahose (Schwarz, M)", 150.0)
    ]


def test_amazon_2026_layout_superscript_cents():
    from custom_components.smart_inventory.mail_parser import parse_message

    def item(name, seller, euro, cent):
        return (f"<p>{name}</p><p>Verkauf durch {seller}</p><p>Zustand: Neu</p>"
                f"<p>Menge: 1</p><p>{euro}<sup>{cent}</sup>€</p>")

    mail = parse_message(_amazon(
        "Bestellt: „ANPEAC Shape Sorter...“ und 2 weitere Artikel",
        "<p>Bestellnr. \u202b028-2293458-0317148</p>"
        + item("Lulubug Plüsch Notizbuch A5 Tageb...", "Bell Trade", "8", "99")
        + item("ANPEAC Shape Sorter Spielzeug mit...", "QZMTOY", "19", "99")
        + "<table><tr><td>Summe</td><td>28.98€</td></tr></table>",
    ))
    assert mail.order_number == "028-2293458-0317148"
    assert [(i.name, i.price) for i in mail.items] == [
        ("Lulubug Plüsch Notizbuch A5 Tageb", 8.99),
        ("ANPEAC Shape Sorter Spielzeug mit", 19.99),
    ]


def test_subject_product_replaces_unrelated_items():
    from custom_components.smart_inventory.mail_parser import parse_message, subject_product

    assert subject_product('Bestellung von 2 x "Venchi Tafel Cremino 1878..." und 1') == (
        "Venchi Tafel Cremino 1878"
    )
    mail = parse_message(_amazon(
        'Ihre Amazon.de Bestellung von "Bosch Akku-Bohrschrauber GSR 12V..."',
        "<table><tr><td>Endbetrag inkl. USt.:</td><td>EUR 89,00</td></tr></table>"
        "<p>Ganz anderes Produkt aus Werbung</p><p>1.299,00 €</p>",
    ))
    assert mail.method == "subject"
    assert [(i.name, i.price) for i in mail.items] == [
        ("Bosch Akku-Bohrschrauber GSR 12V", 89.0)
    ]


def test_shop_name_without_trailing_dash_and_sane_quantity():
    from custom_components.smart_inventory.mail_parser import shop_from_sender

    assert shop_from_sender("OTTO – Kundenservice", "info@service.otto.de") == "OTTO"
    items, _ = parse_rows([["Espresso Bohnen 1kg", "61", "30,75 €"]])
    assert items[0].quantity == 1


def test_tink_2020_name_above_delivery_time():
    rows = [
        ["Lieferadresse:\nHerr Max Muster\nMusterweg 1", "Bestellnummer:\n4305674\nBestelldatum:\n24.07.2020"],
        ["Artikel", "Preis"],
        [
            "Google Nest Hub - Smart Display mit Sprachsteuerung\nFarbe:\nKarbon\nMenge:1\n"
            "Lieferzeit: 1-3 Werktage",
            "129,00 €",
        ],
        ["Zahlungsart", "PayPal"],
        ["Versandkosten", "0,00 €"],
        ["Rabatt (Vattenfall, ABC)", "-80,00 €"],
        ["Gesamtbetrag", "49,00 €"],
    ]
    items, total = parse_rows(rows)
    assert [(i.name, i.price, i.quantity) for i in items] == [
        ("Google Nest Hub - Smart Display mit Sprachsteuerung", 129.0, 1)
    ]
    assert total == 49.0


def test_quantity_cell_is_not_part_of_the_price():
    rows = [
        ["Artikel"],
        ["Philips Hue Flux Gradient Outdoor Lightstrip - 5m\nFarbe:\nWeiß\nMenge: 1", "119,95 €"],
        ["Eve Shutter Switch Matter - 6er-Set"],
        ["Menge: 2", "779,90 €"],
        ["Gesamtbetrag", "893,85 €"],
    ]
    items, _ = parse_rows(rows)
    assert [(i.name, i.price, i.quantity) for i in items] == [
        ("Philips Hue Flux Gradient Outdoor Lightstrip - 5m", 119.95, 1),
        ("Eve Shutter Switch Matter - 6er-Set", 389.95, 2),
    ]


def test_old_ebay_layout_wow_offers_are_ads():
    rows = [
        ["Hallo kaeufer, Ihre Bestellung wird versendet!"],
        ["WESTWING Samt - Tischleuchte Frida Hellgrau Leuchte Lampe..."],
        ["WESTWING Samt - Tischleuchte Frida Hellgrau Leuchte Lampe Tischlampe"],
        ["Gesamt: EUR 47,99"],
        ["Bestellnummer: 01-04645-42350"],
        ["Verkäufer: made_by_jk(1,427)"],
        ["Diesen Verkäufer speichern"],
        ["Ein Tipp für Sie"],
        ["Weitere WOW! Angebote, die Ihnen gefallen könnten"],
        ["LUXO L-1 Schreibtischlampe Sc…"],
        ["EUR 104,13"],
        ["Kostenloser Versand"],
    ]
    items, total = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ("WESTWING Samt - Tischleuchte Frida Hellgrau Leuchte Lampe Tischlampe", 47.99)
    ]


def test_candidate_filter_ignores_returns_even_with_custom_keywords():
    # a user's own keyword list replaces the defaults; returns stay excluded
    assert not is_purchase_candidate("Retourenbestätigung: ayou-1", exclude=["newsletter"])


def test_fashion_block_takes_product_not_size_remark():
    rows = [
        ["Deine Produkte"],
        ["Guido Maria Kretschmer Collection\nPullover 'Maike'\nAnzahl: 1\nGröße: S\n"
         "(Herstellergröße: 36)\nFarbe: Greige\nArtikel-Nr.: GMK0192001000002"],
        ["79,90 €"],
        ["Nike\n'Zoom Span 2 WMNS'\nAnzahl: 1\n(Herstellergröße: 37 1/2)"],
        ["99,99 €"],
        ["bis zum 20.08.18"],
        ["(abzgl. evtl. Rücksendungen)", "39,90 €"],
        ["Gesamtsumme", "219,79 €"],
    ]
    items, total = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ("Pullover 'Maike'", 79.9),
        ("Zoom Span 2 WMNS", 99.99),
    ]
    assert total == 219.79


def test_quantity_prefix_and_discount_line():
    rows = [
        ["Einzelheiten zum Auftrag"],
        ["1,00x\nMetzler Mülltonnenbox mit Pflanzdach | 4er | 240l", "1.189,15 €"],
        ["1,00\nCorporate Benefits 15.00%", "-178,37 €"],
        ["1, Rain Bird Verteilerrohr XFD 100 m", "57,94 €"],
        ["Gesamtsumme:", "1.068,72 €"],
    ]
    items, _ = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ("Metzler Mülltonnenbox mit Pflanzdach | 4er | 240l", 1189.15),
        ("Rain Bird Verteilerrohr XFD 100 m", 57.94),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "/ Stück", "€ / Stk.", "Ø 20 cm x 5 cm", "58x201 cm", "spacegrau",
        "Eiche Dekor / Schwarz", "Weiß / Eiche Artisan Dekor", "dunkles Beigegrün",
        "14195 Berlin", "14:00 Uhr", "ab Warenkorbwert", "ca. 3-4 Werktage",
        "1. Warenkorbwert unter und/oder Sendung enthält weniger als 1kg Kaffee: .",
        "Ab einem Einkauf von . Gültig bis zum: 10.10.2025", "BIS ZU -30% SICHERN",
        "Ref. : M71336", "Prod.Nr. 27809871", "Webcode: 1361967", "Modell: 623093 K5I0S 9742",
        "Plattform: PC (Digital)", "Format : 100ML - 3.4 FL.OZ", "Rahmen: • Schwarz",
        "Abbildung", "Endpreis", "Warenwert", "Zu Zahlen", "Lieferzuschlag", "Passend dazu ›",
        "COP-2HT-D32-H4W", "auf das folgende Konto", "Apple Pay", "BLACK50", "LOY5F6ZZUITU",
        "Herzliche Grüße", "Position", "Sonntag, 12. Juni 2022",
        "Passend für: Gardena Akku-/ Teleskopentaster",
    ],
)
def test_not_a_product_name(text):
    from custom_components.smart_inventory.mail_parser import _looks_like_name, clean_name
    assert not _looks_like_name(clean_name(text))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("'WMNS AIR MAX THEA' Sneaker Damen", "WMNS AIR MAX THEA Sneaker Damen"),
        ("Artikel: Kugelbahn Baukasten maxi 213-tlg.", "Kugelbahn Baukasten maxi 213-tlg."),
        ("Gunnared dunkelgrau", "Gunnared dunkelgrau"),
        ("3er-Bettsofa", "3er-Bettsofa"),
        ("LG 32UN650-W.BEU", "LG 32UN650-W.BEU"),
        ("Bogenleuchte - Nickel - 1 flammig - schwarz", "Bogenleuchte - Nickel - 1 flammig - schwarz"),
    ],
)
def test_product_names_survive(text, expected):
    from custom_components.smart_inventory.mail_parser import _looks_like_name, clean_name
    assert clean_name(text) == expected
    assert _looks_like_name(expected)


def test_summary_row_does_not_turn_address_into_item():
    rows = [
        ["Auftragsnummer: TRN50232888"],
        ["Paul Muster"], ["Clayallee 172"], ["14195 Berlin"],
        ["1 Artikel", "309,99 €"],
        ["Lieferkosten", "3,99 €"],
        ["Rabatt", "-20,00 €"],
        ["Gesamtpreis", "293,98 €"],
        ["Zusammenfassung"],
        ['Apple Magic Keyboard schwarz für das iPad Pro 11" [2. Generation, QWERTZ]'],
        ["Preis: 309,99 €"],
    ]
    items, total = parse_rows(rows)
    assert [(i.name, i.price) for i in items] == [
        ('Apple Magic Keyboard schwarz für das iPad Pro 11" [2. Generation, QWERTZ]', 309.99)
    ]
    assert total == 293.98
