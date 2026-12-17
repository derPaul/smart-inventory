"""Local, rule-based extraction of purchases from e-mails.

No network access and no Home Assistant imports – everything here runs on
the local machine and is unit-testable. Extraction strategy, in order:

1. schema.org ``Order``/``Invoice`` data embedded as JSON-LD (many shops add
   this for Gmail; exact data).
2. Heuristics on the HTML tables / text lines of the mail (product rows are
   rows with a name and a price, but no "Summe", "Versand", … keyword).

Items found by the heuristics are not guaranteed to be correct, which is why
the importer stores them with status ``pending`` for the user to confirm.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import email
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import Any

DEFAULT_INCLUDE_KEYWORDS = (
    "bestellung",
    "bestellbestätigung",
    "auftragsbestätigung",
    "kaufbestätigung",
    "kaufbeleg",
    "rechnung",
    "ihr einkauf",
    "ihre bestellung",
    "order confirmation",
    "your order",
    "receipt",
    "invoice",
)
DEFAULT_EXCLUDE_KEYWORDS = (
    "storniert",
    "stornierung",
    "rücksendung",
    "retoure",
    "erstattung",
    "gutschrift",
    "bewerten",
    "bewertung",
    "newsletter",
    "zahlungserinnerung",
    "mahnung",
    "abonnement",
    # advertising that mentions orders ("Spare 10 % bei deiner nächsten Bestellung")
    "spare",
    "sparen",
    "angebot",
    "nächste bestellung",
    "nächsten bestellung",
    "könnte dich interessieren",
    "könnte sie interessieren",
    "empfehlung",
    "feedback",
    "umfrage",
    "wie zufrieden",
    "monatsrechnung",
    "monatsabrechnung",
    "erinnerung",
    "letzte bestellung",
    "geschenk",
)

# Senders whose mails are about services, subscriptions, food or fees rather
# than household items. Matched against the end of the sender address.
DEFAULT_BLOCKED_SENDERS = (
    "apple.com",
    "google.com",
    "starbucks.com",
    "uber.com",
    "lieferando.de",
    "wolt.com",
    "deliveroo.de",
    "telekom.de",
    "vodafone.de",
    "o2online.de",
    "1und1.de",
    "ionos.de",
    "strato.de",
    "hosteurope.de",
    "netflix.com",
    "spotify.com",
    "dhl.com",
    "dhl.de",
    "deutschebahn.com",
    "bahn.de",
    "bvg.de",
)

# Forwarded/replied mails are usually someone else's purchase or a discussion.
_FORWARD = re.compile(r"^\s*(fwd?|wg|aw|re|tr)\s*:", re.IGNORECASE)
# Marketing that talks about orders without one: abandoned carts, add-on offers.
_NOT_A_PURCHASE = re.compile(
    r"noch nicht abgeschlossen|passendes zubehör|zubehör zu deine|"
    r"(dein|ihr|im) warenkorb|warenkorb wartet|etwas vergessen|"
    r"bestellung abschließen|jetzt bestellen|letzte chance|"
    r"passend zu (ihrer|deiner|ihrem|deinem) (letzten )?(bestellung|einkauf|kauf)|"
    r"unser tipp|schon gesehen\?|rabatt auf (deine|ihre) bestellung|"
    # returns, refunds and cancellations list items that were *not* kept
    r"retoure|rücksendung|rückerstattung|erstattung|gutschrift|storniert|stornierung|"
    r"\brefund|\breturn (received|confirmation)",
    re.IGNORECASE,
)

# Shipping / payment notices: they may contain items (deduplicated by order
# number), but never justify a placeholder of their own.
SHIPPING_SUBJECT = re.compile(
    r"unterwegs|versand|versendet|verschickt|zugestellt|zustellung|lieferung|"
    r"lieferdatum|sendung|paket|tracking|shipped|delivered|out for delivery|"
    r"zahlungsinformation|zahlungseingang|zahlungsbestätigung",
    re.IGNORECASE,
)

MAX_ITEMS = 30
MAX_PRICE = 100_000
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024

# Row keywords that mark totals, fees etc. – never a product.
_NON_ITEM = re.compile(
    r"(^\W*\d+\s+(artikel|positionen|position)\b|zwischensumme|summe\b|gesamt|angebote? des tages|\d+ ?% ?extra|verkauft von|versandt von|\btotal|subtotal|versand|lieferung\b|"
    r"liefer(kosten|gebühr)|porto|\bmwst|\bust\b|\b(mehrwert|umsatz)?steuer\b|\btax\b|"
    r"rabatt|gutschein|coupon|discount|ersparnis|sie sparen|zahlung|bezahlt|"
    r"betrag|shipping|handling|pfand|bestell(nummer|nr|datum|ung)|"
    r"auftrag|rechnungs(nummer|nr|datum|adresse)|kunden(nummer|nr)|"
    r"\border\b|guthaben|\bpunkte\b|bonus|gebühr|service ?pauschale|"
    r"zahlungsart|vorkasse|paypal|kreditkarte|lastschrift|klarna|"
    r"verwendungszweck|ladenbeleg|\bvisa\b|mastercard|maestro|american express|"
    r"\biban\b|\bbic\b|\buvp\b|statt\b|sie zahlen|du zahlst|bezahl|abbuchung|"
    r"fällig|ratenzahlung|lieferadresse|rechnungsadresse|kontonummer|"
    r"kapital|handelsregister|amtsgericht|registergericht|geschäftsführ|"
    r"sitz der gesellschaft|ansehen|anzeigen|herunterladen|hier klicken|ust-?id|steuernummer|vorstand|aufsichtsrat)",
    re.IGNORECASE,
)
# Headings of recommendation blocks ("Kunden kauften auch …") – everything
# below them is advertising, not part of the order.
_RECOMMENDATIONS = re.compile(
    r"^\W*(kunden,? die .{0,60}(kauften|ansahen)|"
    r"(das|die(se)?) könnten? (dir|ihnen|euch) (auch )?gefallen|"
    r"(unsere |weitere |persönliche )?empfehlungen? für (dich|sie)|"
    r"basierend auf (deinem|ihrem|deinen|ihren)|inspiriert von|"
    r"ähnliche (artikel|produkte)|(entdecke|entdecken sie) (mehr|weitere)|"
    r"weitere (artikel|produkte|angebote)|"
    r"customers who (bought|viewed)|recommended for you|you might also like|"
    r"weiter einkaufen|wir freuen uns auf (ihren|deinen|euren) nächsten besuch|"
    r"(top-?)?angebote (des tages )?für (sie|dich)|(dein|ihr) einkaufswagen|"
    r"angebote des tages|auf artikel bezogen|die (du|sie) angesehen (hast|haben)|"
    r"beliebt und passend|^\W*passend dazu\W*$|anzeigen passend zu|passend zu (ihren|deinen) interessen|"
    r"weitere artikel des verkäufers|weitere .{0,15}angebote|angebote, die (ihnen|dir) gefallen|"
    r"ein tipp für (sie|dich)|diesen verkäufer speichern|erfahren sie es als erster|^\W*(sofort-kaufen|oder preisvorschlag)\W*$)",
    re.IGNORECASE,
)
_ITEM_TOTAL = re.compile(r"^\W*(ins)?gesamt:\s*(eur|€)", re.IGNORECASE)
# The grand total of an order; product rows after it are advertising.
_GRAND_TOTAL = re.compile(
    r"(gesamt(betrag|summe|preis)|rechnungs(betrag|summe)|endbetrag|end ?summe|"
    r"bestellsumme|zu zahlen|(?<!zwischen)summe\b|(?<!sub)\btotal\b|grand total)",
    re.IGNORECASE,
)
# Rows describing the product above them – seller, condition, quantity. Their
# price (Amazon: "Versand durch Amazon | EUR 150,00") belongs to that product.
_ITEM_META = re.compile(
    r"^\W*(verkauft von|verkauf durch|versand durch|versendet von|zustand|menge|"
    r"anzahl|lieferung durch|lieferzeit|lieferbar|sofort lieferbar|sold by|condition)\b",
    re.IGNORECASE,
)
# A new order section: "Bestellung #" (number in the next row), a number row.
_ORDER_HEADER = re.compile(
    r"^\W*(bestellung\s*#?|bestellnummer\s*#?|bestellnr\.?|bestellbestätigung|order\s*#|"
    r"\d{3}-\d{7}-\d{7})\W*$",
    re.IGNORECASE,
)
_LABEL_ONLY = re.compile(
    r"^(artikel|produkt|beschreibung|bezeichnung|menge|anzahl|stück|preis|"
    r"einzelpreis|gesamtpreis|item|product|qty|quantity|price|pos\.?|"
    r"artikelnummer|art\.?-?nr\.?)\s*:?$",
    re.IGNORECASE,
)

_AMOUNT = r"\d{1,3}(?:[.\s  ]\d{3})+(?:[.,]\d{2})?|\d+[.,]\d{2}|\d+"
_PRICE = re.compile(
    rf"(?:(?:€|EUR)\s*(?P<a>{_AMOUNT})(?:\b|(?=\D)))"
    rf"|(?:(?P<b>{_AMOUNT})\s*(?:€|EUR\b))",
    re.IGNORECASE,
)
_QTY = re.compile(
    r"(?:\b(?:menge|anzahl|qty|quantity|stück)\s*:?\s*(?P<a>\d{1,3})\b)"
    r"|(?:(?:^|\s)(?P<b>\d{1,3})\s*[x×]\s)"
    r"|(?:\b(?P<c>\d{1,3})\s*(?:stück|stk\.?|pcs)\b)",
    re.IGNORECASE,
)
_ORDER_NO = re.compile(
    r"(?:bestell(?:ung)?(?:nummer|[\s-]*nr\.?)|auftrags?(?:nummer|[\s-]*nr\.?)|"
    r"order\s*(?:number|no\.?|nr\.?|id|#)|rechnungs(?:nummer|[\s-]*nr\.?)|"
    r"bestellung)\s*[:#\s]*(?P<no>(?=[A-Z0-9\-/]{0,30}\d)[A-Z0-9][A-Z0-9\-/]{4,30})\b",
    re.IGNORECASE,
)


# Personal pronouns only show up in prose, practically never in product names.
_PROSE = re.compile(
    r"\b(sie|du|dein\w*|ihr|ihre\w*|wir|uns|euch|mein\w*|hallo|danke)\b", re.IGNORECASE
)

# Mails from payment services describe a purchase at another shop.
PAYMENT_SENDER = re.compile(
    r"paypal|klarna|ratepay|afterpay|riverty|billpay|amazonpay|stripe|sumup",
    re.IGNORECASE,
)
_SHOP_IN_SUBJECT = re.compile(
    r"(?:einkauf|bestellung|zahlung|kauf|purchase|order)\s+(?:bei|von|at|from)\s+"
    r"(?P<shop>.+?)(?:\s+[–—-]\s+|\s*[|:]|$)",
    re.IGNORECASE,
)
_PAID_TO = re.compile(
    r"\ban\s+(?P<shop>.+?)\s+(?:gesendet|übermittelt|bezahlt|gezahlt)\b", re.IGNORECASE
)
_SUBJECT_PREFIX_SHOP = re.compile(r"^(?P<shop>[^:]{2,40}):\s")


def _clean_shop(value: str) -> str:
    value = re.sub(r"\s*\((?:fällig|due)[^)]*\)?", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+(?:wird|wurde) \w+$", "", value, flags=re.IGNORECASE)
    return value.strip(" .,:;–—-")


def payment_shop(subject: str, sender_name: str) -> str | None:
    """Shop behind a payment-provider mail (PayPal, Klarna, Ratepay …)."""
    for pattern in (_PAID_TO, _SHOP_IN_SUBJECT):
        match = pattern.search(subject)
        if match and _clean_shop(match.group("shop")):
            return _clean_shop(match.group("shop"))
    if "|" in sender_name:  # "Klarna | Vestiaire Collective"
        shop = _clean_shop(sender_name.split("|", 1)[1])
        if shop:
            return shop
    match = _SUBJECT_PREFIX_SHOP.match(subject)  # "ABOUT YOU: Zahlungseingang …"
    if match and not _FORWARD.match(subject):
        return _clean_shop(match.group("shop"))
    return None


# Senders that only send advertising.
PROMO_SENDER = re.compile(
    r"promo|newsletter|marketing|news@|angebot|deals|werbung|offers|mailing",
    re.IGNORECASE,
)


@dataclass
class ParsedItem:
    name: str
    price: float | None = None
    quantity: int = 1
    url: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    sku: str | None = None


@dataclass
class Attachment:
    filename: str
    content: bytes
    content_type: str


@dataclass
class PurchaseMail:
    message_id: str | None
    subject: str
    sender_name: str
    sender_address: str
    date: date | None
    shop: str | None
    order_number: str | None = None
    total: float | None = None
    items: list[ParsedItem] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    method: str = "none"
    source: str = "html"  # which body part the items came from
    text: str = ""
    payment_provider: bool = False


# --------------------------------------------------------------------------
# Header helpers
# --------------------------------------------------------------------------
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u034f\u00ad]")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _INVISIBLE.sub("", text or "")).strip()


_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")


def _address_in(value: str) -> str:
    """Best-effort e-mail address from a (possibly malformed) From header."""
    _, address = parseaddr(value)
    if "@" not in address:
        found = _EMAIL.findall(value)
        address = found[-1] if found else ""
    return address.lower()


def header(msg: EmailMessage, name: str) -> str:
    """A header as text; malformed headers fall back to their raw value."""
    try:
        value = msg.get(name)
        return "" if value is None else str(value)
    except Exception:  # noqa: BLE001 - broken headers must never stop a scan
        for key, raw in msg.raw_items():
            if key.lower() == name.lower():
                return _norm(str(raw).replace("\r", " ").replace("\n", " "))
        return ""


def _sender(msg: EmailMessage) -> tuple[str, str]:
    raw = header(msg, "From")
    try:
        for addr in msg["From"].addresses:
            if addr.domain:
                return addr.display_name, addr.addr_spec.lower()
    except Exception:  # noqa: BLE001
        pass
    name, address = parseaddr(raw)
    return name, _address_in(raw) if "@" not in address else address.lower()


def is_blocked_sender(address: str, blocked) -> bool:
    """True if the address equals or ends with one of the blocked entries."""
    address = address.lower()
    domain = address.rsplit("@", 1)[-1]
    for entry in blocked:
        entry = entry.strip().lower().lstrip("@")
        if not entry:
            continue
        if "@" in entry:
            if address == entry:
                return True
        elif domain == entry or domain.endswith("." + entry):
            return True
    return False


def is_purchase_candidate(
    subject: str,
    sender: str = "",
    include: tuple[str, ...] | list[str] = DEFAULT_INCLUDE_KEYWORDS,
    exclude: tuple[str, ...] | list[str] = DEFAULT_EXCLUDE_KEYWORDS,
    blocked: tuple[str, ...] | list[str] = DEFAULT_BLOCKED_SENDERS,
) -> bool:
    """Cheap pre-filter on the subject so only relevant mails are downloaded."""
    subj = _norm(subject).lower()
    if not subj:
        return False
    if _FORWARD.match(subj) or _NOT_A_PURCHASE.search(subj):
        return False
    address = _address_in(sender)
    if PROMO_SENDER.search(address.split("@", 1)[0]):
        return False
    if is_blocked_sender(address, blocked):
        return False
    if any(word and word.lower() in subj for word in exclude):
        return False
    return any(word and word.lower() in subj for word in include)


def shop_from_sender(name: str, address: str) -> str | None:
    name = _norm(name).strip("\"'")
    generic = re.compile(
        r"\b(no-?reply|noreply|kundenservice|customer service|service|team|"
        r"info|bestellung(en)?|versand|shop|dein|deine|ihr|ihre|das|"
        r"promotion|newsletter|news)\b",
        re.IGNORECASE,
    )
    cleaned = _norm(generic.sub("", name)).strip(" -–—|:,{}()[]")
    if cleaned and "@" not in cleaned:
        return cleaned
    domain = address.rsplit("@", 1)[-1].lower() if "@" in address else ""
    parts = [p for p in domain.split(".") if p]
    if len(parts) >= 2:
        return parts[-2].capitalize()
    return name or None


def parse_amount(text: str) -> float | None:
    """Parse a German or English formatted amount ("1.299,00", "19.99")."""
    raw = re.sub(r"[\s  ]", "", text)
    if not raw:
        return None
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        head, _, tail = raw.rpartition(",")
        raw = f"{head.replace(',', '')}.{tail}" if len(tail) == 2 else raw.replace(",", "")
    elif "." in raw:
        head, _, tail = raw.rpartition(".")
        if len(tail) != 2:
            raw = raw.replace(".", "")
    try:
        return round(float(raw), 2)
    except ValueError:
        return None


def find_prices(text: str) -> list[tuple[float, tuple[int, int]]]:
    out = []
    for match in _PRICE.finditer(text):
        value = parse_amount(match.group("a") or match.group("b") or "")
        # larger amounts are invoice or customer numbers, not household prices
        if value is not None and value <= MAX_PRICE:
            out.append((value, match.span()))
    return out


# --------------------------------------------------------------------------
# HTML → rows of cells
# --------------------------------------------------------------------------
_BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table"}


class _RowExtractor(HTMLParser):
    """Flatten (nested) HTML tables into rows of cell texts.

    Text inside table cells goes to the innermost open row; text outside of
    tables becomes single-cell rows split at block elements.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._stack: list[list[list[str]]] = []  # open rows -> cells -> parts
        self._loose: list[str] = []
        self._skip = 0
        self._sup = False

    # loose text handling
    def _flush_loose(self) -> None:
        text = _norm(" ".join(self._loose))
        if text:
            self.rows.append([text])
        self._loose = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "title"):
            self._skip += 1
            return
        if tag == "sup":
            # "5<sup>94</sup> €" – cents written as superscript
            self._sup = True
        if tag == "tr":
            if not self._stack:
                self._flush_loose()
            self._stack.append([])
        elif tag in ("td", "th"):
            if self._stack:
                self._stack[-1].append([])
        elif tag == "br" or tag in _BLOCK_TAGS:
            if self._stack and self._stack[-1] and self._stack[-1][-1]:
                self._stack[-1][-1].append("\n")
            elif not self._stack:
                self._flush_loose()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "title"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "tr" and self._stack:
            cells = self._stack.pop()
            texts = []
            for parts in cells:
                lines = [_norm(line) for line in "".join(parts).split("\n")]
                text = "\n".join(line for line in lines if line)
                if text:
                    texts.append(text)
            if texts:
                self.rows.append(texts)
        elif tag in _BLOCK_TAGS and not self._stack:
            self._flush_loose()

    def handle_data(self, data):
        if self._skip:
            return
        if self._sup:
            self._sup = False
            before = "".join(
                self._stack[-1][-1] if self._stack and self._stack[-1] else self._loose
            )
            if re.fullmatch(r"\s*\d{2}\s*", data) and re.search(r"\d\s*$", before):
                data = "," + data.strip()
                if not self._stack:
                    self._loose[-1] = self._loose[-1].rstrip() + data
                    return
        if self._stack:
            row = self._stack[-1]
            if not row:
                row.append([])
            row[-1].append(data)
        else:
            self._loose.append(data)

    def close(self):
        super().close()
        while self._stack:
            self.handle_endtag("tr")
        self._flush_loose()


def html_to_rows(html: str) -> list[list[str]]:
    parser = _RowExtractor()
    parser.feed(html)
    parser.close()
    return parser.rows


def text_to_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        cells = [c for c in (_norm(p) for p in re.split(r"\t|\s{3,}|\|", line)) if c]
        if cells:
            rows.append(cells)
    return rows


# --------------------------------------------------------------------------
# JSON-LD (schema.org)
# --------------------------------------------------------------------------
_JSONLD = re.compile(
    r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _name_of(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return clean_name(str(value)) or None if value else None


def _walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def parse_jsonld(html: str) -> tuple[list[ParsedItem], dict[str, Any]]:
    items: list[ParsedItem] = []
    meta: dict[str, Any] = {}
    for block in _JSONLD.findall(html):
        try:
            data = json.loads(unescape(block.strip()))
        except ValueError:
            continue
        for node in _walk(data):
            types = {str(t).split("/")[-1] for t in _as_list(node.get("@type"))}
            if not types & {"Order", "Invoice"}:
                continue
            meta.setdefault("order_number", node.get("orderNumber") or node.get("confirmationNumber"))
            meta.setdefault("order_date", node.get("orderDate"))
            meta.setdefault("shop", _name_of(node.get("seller") or node.get("merchant") or node.get("provider")))
            for offer in _as_list(node.get("acceptedOffer")) + _as_list(node.get("orderedItem")):
                if not isinstance(offer, dict):
                    continue
                product = offer.get("itemOffered") or offer.get("orderedItem") or offer
                if not isinstance(product, dict):
                    product = {"name": product}
                name = _name_of(product)
                if not name:
                    continue
                price = offer.get("price")
                if price is None and isinstance(offer.get("priceSpecification"), dict):
                    price = offer["priceSpecification"].get("price")
                qty = offer.get("eligibleQuantity") or offer.get("orderQuantity") or 1
                if isinstance(qty, dict):
                    qty = qty.get("value", 1)
                try:
                    quantity = max(1, int(float(qty)))
                except (TypeError, ValueError):
                    quantity = 1
                items.append(
                    ParsedItem(
                        name=name,
                        price=parse_amount(str(price)) if price not in (None, "") else None,
                        quantity=quantity,
                        url=product.get("url") if isinstance(product.get("url"), str) else None,
                        manufacturer=_name_of(product.get("brand") or product.get("manufacturer")),
                        model=_name_of(product.get("model")),
                        sku=_name_of(product.get("sku") or product.get("mpn")),
                    )
                )
    return _dedupe(items), {k: v for k, v in meta.items() if v}


# --------------------------------------------------------------------------
# Heuristics
# --------------------------------------------------------------------------
def _quantity(text: str) -> int | None:
    match = _QTY.search(text)
    if not match:
        return None
    value = int(match.group("a") or match.group("b") or match.group("c"))
    return value if 0 < value < 1000 else None


_TAG = re.compile(r"</?[a-zA-Z][^>]*>|<!--.*?-->", re.DOTALL)
_TRAILING_ELLIPSIS = re.compile(r"\s*(?:[|,;:–—-]\s*)?(?:\.{2,}|…)\s*$")
_LEADING_MARKS = re.compile(r"^[\s✔✓✅☑️\u2022*#>-]+")
# "Größe: S/M", "Lieferart: Paketdienst", "Art. Nr.: 123" – a field, not a product
_LABEL_VALUE = re.compile(
    r"^\(?(herstellergröße|hersteller-größe|ref\.?|prod\.?\s*-?nr\.?|webcode|modell|plattform|"
    r"format|rahmen|lieferart|versandart|zahlart|farbe|colou?r|größe|groesse|size|variante|"
    r"ausführung|art\.?\s*-?nr\.?|artikel\s*-?nr\.?|artikelnummer|ean|sku|"
    r"stückpreis|einzelpreis|menge|anzahl|marke|hersteller)\s*[:.]",
    re.IGNORECASE,
)
_JUNK_NAME = re.compile(
    r"^(\d+\s+artikel|one size|einheitsgröße|stückpreis|einzelpreis|käuferschutz)$|"
    r"käuferschutz|"
    # a remark in brackets: "(Herstellergröße: 36)", "(abzgl. evtl. Rücksendungen)"
    r"^\(.*\)$|"
    # a date phrase: "bis zum 20.08.18", "ab 01.03."
    r"^(bis|ab|vom|am|seit|gültig)\b.{0,12}\d{1,2}\.\d{1,2}\.|"
    # a percentage line: "Corporate Benefits 15.00%"
    r"\d+(?:[.,]\d+)?\s?%$|"
    # shipping and voucher conditions, totals, captions
    r"warenkorbwert|ab einem einkauf|gültig bis|werktage|\bzuschlag|zuschlag$|"
    r"^bis zu -?\d+ ?%|folgende konto|erfolgreich|^kostenlos|"
    r"^(abbildung|aktionscode|promotion|bestellübersicht|inklusive|endpreis|warenwert|"
    r"zu zahlen|passend dazu|größe standard)\W*$|"
    # a street ("Clayallee 172", "Siedlerweg 33"), an address ("14195 Berlin"), a time
    r"^[A-ZÄÖÜ][\wäöüß.-]*(straße|strasse|str\.|weg|allee|platz|damm|ring|gasse|chaussee|ufer|steig)"
    r"\s+\d{1,4}\s?[a-zA-Z]?$|"
    r"^\d{5}\s+[A-ZÄÖÜ][\w.äöüß-]+(\s+[A-ZÄÖÜ][\w.äöüß-]+)?$|^\d{1,2}[:.]\d{2}\s*uhr$|"
    # payment methods, greetings, dates, labels
    r"^(apple|google|amazon) pay$|^(herzliche|viele|liebe|beste) grüße|^position$|^passend für\s*:|"
    r"^(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag),?\s+\d|"
    # a voucher code ("BLACK50", "LOY5F6ZZUITU")
    r"^(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6,}$|"
    # an article code ("COP-2HT-D32-H4W")
    r"^(?=[A-Z0-9-]*\d)[A-Z0-9]+(?:-[A-Z0-9]+){2,}$",
    re.IGNORECASE,
)


def clean_name(text: str | None) -> str:
    """Product name without HTML remnants, entities, brackets and ellipses."""
    text = unescape(text or "")
    for _ in range(2):  # double-escaped mails: "&amp;lt;td&amp;gt;"
        text = unescape(_TAG.sub(" ", text))
    text = _norm(text.replace("\u200b", "").replace("\ufeff", ""))
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    text = _TRAILING_ELLIPSIS.sub("", text)
    text = _LEADING_MARKS.sub("", text)
    text = re.sub(r"^(artikel|produkt|bezeichnung)\s*:\s*", "", text, flags=re.IGNORECASE)
    if len(text) > 2 and text[0] in "'\"„“‚‘" and text[-1] in "'\"“”‘’":
        text = text[1:-1].strip()
    else:
        # "'WMNS AIR MAX THEA' Sneaker Damen"
        text = re.sub(r"^['\"„“‚‘]([^'\"“”‘’]{2,})['\"“”‘’]\s+", r"\1 ", text)
    for opening, closing in ("()", "[]"):
        # truncated names end in an unclosed bracket: "Fernseher (4K, Dual"
        if text.count(opening) > text.count(closing) and text.rfind(opening) > 0:
            text = text[: text.rfind(opening)]
    return text.strip(" |,;:–—-")


# Words of a variant line ("Eiche Dekor / Schwarz", "spacegrau", "162 x 40 cm")
_VARIANT_WORDS = re.compile(
    r"^(?:(?:hell|dunkel|space|mittel|anthrazit|matt)?"
    r"(?:weiß|weiss|schwarz|grau|braun|beige|beigegrün|grün|blau|rot|gelb|rosa|pink|silber|gold|"
    r"natur|creme|anthrazit|taupe|oliv|eiche|buche|nussbaum|walnuss|kiefer|teak|dekor|artisan|"
    r"massivholz|holz|textil|stoff|metall|glas|leder|samt|leinen|nickel|chrom|messing|"
    r"dunkles|helles|las\.?|lasiert|faltbar|stück|stk\.?|cm|mm|m|x|ø)|\d+(?:[.,]\d+)?(?:[x×]\d+(?:[.,]\d+)?)*(?:cm|mm|m)?|[x×/€•.,:;()+-]+)$",
    re.IGNORECASE,
)


def _is_variant_line(text: str) -> bool:
    words = re.split(r"[\s/|–—-]+", text.strip())
    words = [w for w in words if w]
    return bool(words) and all(_VARIANT_WORDS.match(w) for w in words)


def _looks_like_name(text: str) -> bool:
    text = text.strip()
    if _is_variant_line(text):
        return False
    if not 3 <= len(text) <= 200:
        return False
    if _LABEL_ONLY.match(text) or _NON_ITEM.search(text):
        return False
    if _LABEL_VALUE.match(text) or _JUNK_NAME.search(text):
        return False
    if "@" in text or "http" in text.lower() or text.endswith(":"):
        return False
    if len(re.findall(r"[A-Za-zÄÖÜäöüß]", text)) < 3:
        return False
    if len(text.split()) > 18:  # long sentences are prose, not products
        return False
    if text.endswith(("?", "!")) or re.search(r"[•*]{2,}|x{4,}", text):
        return False
    if _PROSE.search(text):
        return False
    words = text.split()
    if len(words) == 1 and len(text) < 8 and not re.search(r"\d", text):
        return False  # "UVP", "Unter", "Farbe" …
    if re.fullmatch(r"[\d\s.,:/x×-]+", text):
        return False
    return True


def _strip_tokens(text: str) -> str:
    text = _PRICE.sub(" ", text)
    text = _QTY.sub(" ", text)
    text = re.sub(r"^\s*\d{1,3}\s*[x×]\s*", " ", text)
    # "1,00x Mülltonnenbox", "1,00 Mülltonnenbox", "1, Verteilerrohr"
    text = _LEADING_QTY.sub(" ", text)
    return _norm(text).strip(" -–|:,;")


_LEADING_QTY = re.compile(r"^\s*(?:\d{1,3}[.,]\d{1,2}\s*[x×]?|\d{1,3}\s*[x×]|\d{1,3},)\s+(?=\D)")
# a bare quantity on its own line ("1,00x", "2 x")
_QTY_LINE = re.compile(r"^\s*\d{1,3}(?:[.,]\d{1,2})?\s*[x×]?\s*$")
# "-178,37 €": a discount, never a product
_NEGATIVE_PRICE = re.compile(
    rf"(?:^|[\s(|])[-−](?:(?:€|EUR)\s?(?:{_AMOUNT})|(?:{_AMOUNT})\s*(?:€|EUR))", re.IGNORECASE
)


def _name_from_cells(cells: list[str]) -> str | None:
    candidates = []
    for cell in cells:
        lines = [ln for ln in cell.split("\n") if ln.strip()]
        while len(lines) > 1 and _QTY_LINE.match(lines[0]):
            lines = lines[1:]  # "1,00x" above the name
        first_line = lines[0] if lines else ""
        stripped = clean_name(_strip_tokens(clean_name(first_line)))
        if _looks_like_name(stripped):
            candidates.append(stripped)
    return max(candidates, key=len) if candidates else None


def _item_price(prices: list[float], quantity: int) -> float | None:
    if not prices:
        return None
    if quantity > 1:
        if len(prices) >= 2:
            # Typical "unit price | total price" columns.
            unit = min(prices)
            return unit
        return round(prices[0] / quantity, 2)
    return prices[0]


_BARE_LABEL = re.compile(r"^[\w .()/-]{1,25}:$")


def _join_labels(cell: str) -> str:
    """"Farbe:" on one line and "Karbon" on the next become "Farbe: Karbon"."""
    lines = [ln.strip() for ln in cell.split("\n") if ln.strip()]
    out: list[str] = []
    i = 0
    while i < len(lines):
        if _BARE_LABEL.match(lines[i]) and i + 1 < len(lines) and not _BARE_LABEL.match(lines[i + 1]):
            out.append(f"{lines[i]} {lines[i + 1]}")
            i += 2
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def _explode(rows: list[list[str]]) -> list[list[str]]:
    """Split cells holding several lines (<br>, <p> inside a <td>).

    Amazon puts name, condition, seller (and sometimes the price) into one
    cell. Single-cell rows are split line by line. In rows with several
    columns a cell is only split when its further lines are item details
    ("Zustand: Neu", "Verkauft von: X"); its last line keeps the other
    columns, so "Versand durch Amazon | EUR 150,00" still carries the price.
    A plain second line ("Name / 55 Zoll, Schwarz | 1.299 €") is left alone.
    """
    out: list[list[str]] = []
    for cells in rows:
        if not any("\n" in c for c in cells):
            out.append(cells)
            continue
        cells = [_join_labels(c) for c in cells]
        if not any("\n" in c for c in cells):
            out.append(cells)
            continue
        if len(cells) == 1:
            out.extend([ln.strip()] for ln in cells[0].split("\n") if ln.strip())
            continue
        split = False
        for cell in cells:
            lines = [ln.strip() for ln in cell.split("\n") if ln.strip()]
            if any(_ITEM_META.match(ln) for ln in lines[1:]):
                split = True
        if not split:
            out.append(cells)
            continue
        last: list[str] = []
        for cell in cells:
            lines = [ln.strip() for ln in cell.split("\n") if ln.strip()]
            if not lines:
                continue
            out.extend([ln] for ln in lines[:-1])
            last.append(lines[-1])
        if last:
            out.append(last)
    return out


def parse_rows(rows: list[list[str]]) -> tuple[list[ParsedItem], float | None]:
    rows = _explode(rows)
    items: list[ParsedItem] = []
    total: float | None = None
    pending_name: str | None = None
    pending_qty: int | None = None
    grand: list[float] = []
    # After a grand total, product rows are advertising – unless a new order
    # section starts (Amazon splits one checkout into several orders).
    closed = False
    section_start = 0  # len(items) when the current order section began
    for cells in rows:
        text = " ".join(cells)
        if _RECOMMENDATIONS.search(text):
            break
        # per cell: "Menge: 2 | 779,90 €" must not read as 2.779,90 €
        prices = [p for cell in cells for p, _ in find_prices(cell)]
        new_section = not prices and (_ORDER_NO.search(text) or _ORDER_HEADER.match(text))
        if not closed and new_section:
            section_start = len(items)
        if closed:
            if new_section:
                closed = False
                section_start = len(items)
                pending_name = pending_qty = None
            elif prices and _GRAND_TOTAL.search(text) and _NON_ITEM.search(text):
                grand.append(max(prices))
            continue
        if prices and any(_NEGATIVE_PRICE.search(cell) for cell in cells):
            continue  # voucher / discount line
        if _ITEM_META.match(text):
            quantity = _quantity(text)
            if quantity and pending_name:
                pending_qty = quantity
            if prices and pending_name:
                qty = pending_qty or 1
                items.append(
                    ParsedItem(name=pending_name, price=_item_price(prices, qty), quantity=qty)
                )
                pending_name = pending_qty = None
            continue
        if _NON_ITEM.search(text):
            # old eBay layout: title row, then "Gesamt: EUR 27,99" for that item
            if prices and pending_name and not items and _ITEM_TOTAL.match(text):
                items.append(ParsedItem(name=pending_name, price=max(prices), quantity=pending_qty or 1))
            if prices and re.search(r"gesamt|summe|total|betrag", text, re.IGNORECASE):
                total = max(prices) if total is None else max(total, max(prices))
                if _GRAND_TOTAL.search(text):
                    grand.append(max(prices))
                    if len(items) > section_start:
                        closed = True
                        pending_name = pending_qty = None
            # a "Menge: 2" style row is fine, a totals row resets the context
            if not prices:
                pending_name = None
            continue
        quantity = _quantity(text)
        if quantity is None and prices:
            # quantity in its own column ("1 | Name | 2 | 9,99 €"); the last
            # bare number wins so a leading position column is ignored.
            bare = [int(c) for c in cells if re.fullmatch(r"\d{1,3}", c.strip())]
            # a bare number above 50 is an article/position number, not a quantity
            if bare and 0 < bare[-1] <= 50:
                quantity = bare[-1]
        name = _name_from_cells(cells)
        if prices and name:
            qty = quantity or 1
            items.append(ParsedItem(name=name, price=_item_price(prices, qty), quantity=qty))
            pending_name = pending_qty = None
        elif prices and pending_name:
            qty = quantity or pending_qty or 1
            items.append(ParsedItem(name=pending_name, price=_item_price(prices, qty), quantity=qty))
            pending_name = pending_qty = None
        elif name and not prices:
            pending_name = name
            pending_qty = quantity
        elif quantity and pending_name:
            pending_qty = quantity
        if len(items) >= MAX_ITEMS:
            break
    if grand:
        # the amount actually paid beats subtotals before vouchers
        total = max(grand)
    return _dedupe(items), total


def _dedupe(items: list[ParsedItem]) -> list[ParsedItem]:
    seen: set[str] = set()
    out = []
    for item in items:
        key = item.name.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out[:MAX_ITEMS]


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def _bodies(msg: EmailMessage) -> tuple[str, str, list[Attachment]]:
    html_parts: list[str] = []
    text_parts: list[str] = []
    attachments: list[Attachment] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        filename = part.get_filename()
        disposition = (part.get_content_disposition() or "").lower()
        if filename or disposition == "attachment":
            if ctype == "application/pdf" or (filename or "").lower().endswith(".pdf"):
                payload = part.get_payload(decode=True) or b""
                if 0 < len(payload) <= MAX_ATTACHMENT_BYTES:
                    attachments.append(
                        Attachment(filename or "rechnung.pdf", payload, "application/pdf")
                    )
            continue
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if not isinstance(content, str):
            continue
        if ctype == "text/html":
            html_parts.append(content)
        elif ctype == "text/plain":
            text_parts.append(content)
    return "\n".join(html_parts), "\n".join(text_parts), attachments


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


# A product quoted in the subject: Amazon 'Bestellung von "Name..." und 1 andere(r)'
_SUBJECT_PRODUCT = re.compile(r"[\"„“»]\s*(?:\d+\s*[x×]\s*)?([^\"„“”«]{6,}?)\s*(?:\.{2,}|…)?\s*[\"“”«]")
_MORE_ITEMS = re.compile(r"\bund\s+\d+\s+(?:andere|weitere)|\band\s+\d+\s+more", re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]", "", text.lower())


def subject_product(subject: str) -> str | None:
    """The product name a subject quotes, if any."""
    match = _SUBJECT_PRODUCT.search(subject)
    if not match:
        return None
    name = clean_name(match.group(1))
    return name if _looks_like_name(name) else None


def _check_against_subject(result: "PurchaseMail") -> None:
    """Drop advertising when the subject names what was really bought.

    Shops like Amazon quote the (first) ordered product in the subject. If none
    of the parsed items matches it, the parsed items came from an advertising
    block – use the product from the subject instead.
    """
    quoted = subject_product(result.subject)
    if not quoted:
        return
    prefix = _key(quoted)[:18]
    if any(
        _key(item.name).startswith(prefix) or prefix.startswith(_key(item.name)[:18])
        for item in result.items
        if len(_key(item.name)) >= 6
    ):
        return
    single = not _MORE_ITEMS.search(result.subject)
    result.items = [ParsedItem(name=quoted, price=result.total if single else None)]
    result.method = "subject"


def parse_message(raw: bytes) -> PurchaseMail:
    msg = email.message_from_bytes(raw, policy=policy.default)
    subject = _norm(header(msg, "Subject"))
    sender_name, sender_address = _sender(msg)
    try:
        date_header = header(msg, "Date")
        sent = parsedate_to_datetime(date_header).date() if date_header else None
    except (TypeError, ValueError):
        sent = None
    html, text, attachments = _bodies(msg)

    result = PurchaseMail(
        message_id=_norm(header(msg, "Message-ID")) or None,
        subject=subject,
        sender_name=sender_name,
        sender_address=sender_address.lower(),
        date=sent,
        shop=shop_from_sender(sender_name, sender_address),
        attachments=attachments,
    )

    rows = html_to_rows(html) if html else text_to_rows(text)
    result.text = "\n".join(" | ".join(r) for r in rows)[:20000]

    if PAYMENT_SENDER.search(sender_address.rsplit("@", 1)[-1]):
        # PayPal, Klarna & Co.: the shop is named in the subject, the product
        # list (if any) is unreliable – keep only shop, date and amount.
        result.payment_provider = True
        shop = payment_shop(subject, sender_name)
        if shop:
            result.shop = shop
        total = parse_rows(rows)[1]
        amounts = [p for p, _ in find_prices(result.text)]
        result.total = total or (max(amounts) if amounts else None)
        return result

    order = _ORDER_NO.search(f"{subject}\n{result.text}")
    if order:
        result.order_number = order.group("no")

    if html:
        items, meta = parse_jsonld(html)
        if items:
            result.items = items
            result.method = "jsonld"
            result.order_number = str(meta.get("order_number") or result.order_number or "") or None
            result.date = _parse_date(meta.get("order_date")) or result.date
            result.shop = meta.get("shop") or result.shop
            result.total = parse_rows(rows)[1]
            return result

    items, total = parse_rows(rows)
    if not items and html and text:
        items, total2 = parse_rows(text_to_rows(text))
        total = total or total2
        result.source = "text"
    result.items = items
    result.total = total
    result.method = "heuristic" if items else "none"
    _check_against_subject(result)
    return result
