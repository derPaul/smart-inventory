"""Scan configured mailboxes and add detected purchases as pending items."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import logging
import re
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later

from .const import (
    CONF_BLOCKED_SENDERS,
    CONF_CREATE_PLACEHOLDER,
    CONF_EXCLUDE_KEYWORDS,
    CONF_FOLDERS,
    CONF_GMAIL_PURCHASES,
    GMAIL_PURCHASES_QUERY,
    CONF_INCLUDE_KEYWORDS,
    CONF_LOOKBACK_DAYS,
    CONF_MIN_PRICE,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    DEFAULT_CREATE_PLACEHOLDER,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_MIN_PRICE,
    DEFAULT_OLLAMA_MODEL,
    NOTIFICATION_ID,
    PANEL_URL_PATH,
    SOURCE_EMAIL,
    STATUS_PENDING,
    SUBENTRY_MAIL,
)
from .db import DuplicateItem, InventoryError
from .mail_fetch import (
    MailAuthError,
    MailConnectionError,
    connect,
    fetch_folder,
    search_messages,
)
from .mail_llm import async_extract_with_ollama
from .mail_parser import (
    DEFAULT_BLOCKED_SENDERS,
    DEFAULT_EXCLUDE_KEYWORDS,
    DEFAULT_INCLUDE_KEYWORDS,
    SHIPPING_SUBJECT,
    ParsedItem,
    PurchaseMail,
    is_purchase_candidate,
    parse_message,
)
from .manager import InventoryManager

_LOGGER = logging.getLogger(__name__)

_PURCHASE_HINT = re.compile(r"bestell|auftrag|\border\b|kauf", re.IGNORECASE)
CONTINUE_DELAY = 30  # seconds between windows of a long (deep) scan


def gmail_purchases_only(data: Any) -> bool:
    """The account is a Gmail account set to search the "Purchases" category only."""
    return bool(data.get(CONF_GMAIL_PURCHASES)) and str(data.get(CONF_HOST, "")).lower().endswith(
        "gmail.com"
    )


def split_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        parts = value
    else:
        parts = re.split(r"[,\n;]", str(value or ""))
    return [p.strip() for p in parts if p and p.strip()]


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", "", name.lower())[:80]


def _sender_domain(address: str) -> str:
    """Registrable part of the sender domain: shop.gmktec.com -> gmktec.com."""
    domain = address.rsplit("@", 1)[-1].lower()
    parts = [p for p in domain.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else domain


def _order_prefix(mail: PurchaseMail) -> str | None:
    if not mail.order_number:
        return None
    return f"{_sender_domain(mail.sender_address)}|{mail.order_number.lower()}|"


def _html_excerpt(raw: bytes, around: str | None) -> str | None:
    """Part of a mail's HTML around a text (diagnostics only)."""
    if not around:
        return None
    import email
    from email import policy

    msg = email.message_from_bytes(raw, policy=policy.default)
    part = msg.get_body(preferencelist=("html",))
    if part is None:
        return None
    html = part.get_content()
    pos = html.find(around)
    return html[max(0, pos - 1500) : pos + 2500] if pos >= 0 else None


def _html_cells(raw: bytes, around: str | None) -> list[str] | None:
    """The HTML rows near `around` as repr() – shows hidden characters."""
    if not around:
        return None
    from email import message_from_bytes, policy  # noqa: PLC0415

    from .mail_parser import _bodies, html_to_rows  # noqa: PLC0415

    html = _bodies(message_from_bytes(raw, policy=policy.default))[0]
    rows = html_to_rows(html) if html else []
    hits = [i for i, row in enumerate(rows) if around.lower() in " ".join(row).lower()]
    if not hits:
        return [f"{len(rows)} rows, no match"]
    start = max(0, hits[0] - 15)
    return [repr(row) for row in rows[start:hits[0] + 15]]


class MailImporter:
    """Runs the e-mail import for all mail account subentries."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, manager: InventoryManager
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.manager = manager
        self._lock = asyncio.Lock()
        self.last_result: dict[str, Any] | None = None
        self._unsub_continue: CALLBACK_TYPE | None = None
        self._chain_new_items = 0  # items found during a multi-run deep scan

    # -- configuration -----------------------------------------------------
    @property
    def accounts(self) -> list[ConfigSubentry]:
        return [
            sub
            for sub in self.entry.subentries.values()
            if sub.subentry_type == SUBENTRY_MAIL
        ]

    @property
    def _options(self) -> dict[str, Any]:
        return dict(self.entry.options)

    def _include(self) -> list[str]:
        return split_list(self._options.get(CONF_INCLUDE_KEYWORDS)) or list(
            DEFAULT_INCLUDE_KEYWORDS
        )

    def _exclude(self) -> list[str]:
        value = self._options.get(CONF_EXCLUDE_KEYWORDS)
        return split_list(value) if value is not None else list(DEFAULT_EXCLUDE_KEYWORDS)

    def _blocked(self) -> list[str]:
        value = self._options.get(CONF_BLOCKED_SENDERS)
        return split_list(value) if value is not None else list(DEFAULT_BLOCKED_SENDERS)

    def _min_price(self) -> float:
        return float(self._options.get(CONF_MIN_PRICE, DEFAULT_MIN_PRICE) or 0)

    def _too_cheap(self, price: float | None) -> bool:
        return price is not None and price < self._min_price()

    @property
    def scanning(self) -> bool:
        return self._lock.locked() or self._unsub_continue is not None

    @callback
    def async_shutdown(self) -> None:
        if self._unsub_continue:
            self._unsub_continue()
            self._unsub_continue = None

    @callback
    def _schedule_continue(self) -> None:
        @callback
        def _continue(_now) -> None:
            self._unsub_continue = None
            self.entry.async_create_background_task(
                self.hass, self.async_scan(), "smart_inventory_mail_scan_continue"
            )

        self.async_shutdown()
        self._unsub_continue = async_call_later(self.hass, CONTINUE_DELAY, _continue)

    # -- scanning ----------------------------------------------------------
    async def async_scan(self, *, notify: bool = True) -> dict[str, Any]:
        """Scan all accounts. Returns a summary (also kept in last_result)."""
        if self._lock.locked():
            return {"status": "busy"}
        self.async_shutdown()  # a manual run replaces a scheduled continuation
        async with self._lock:
            summary: dict[str, Any] = {
                "status": "ok", "accounts": [], "new_items": 0, "remaining": 0
            }
            for account in self.accounts:
                try:
                    result = await self._scan_account(account)
                except Exception as err:  # noqa: BLE001 - one bad mail must not stop the chain
                    _LOGGER.exception("E-Mail-Scan für %s fehlgeschlagen", account.title)
                    result = {"account": account.title, "subentry_id": account.subentry_id, "error": str(err)}
                summary["accounts"].append(result)
                summary["new_items"] += result.get("new_items", 0)
                summary["remaining"] += result.get("remaining", 0)
            summary["errors"] = [a for a in summary["accounts"] if a.get("error")]
            self.last_result = summary
        self._chain_new_items += summary["new_items"]
        if summary["remaining"]:
            # Deep scan: work through the rest in further runs.
            self._schedule_continue()
        else:
            if notify:
                self._notify({**summary, "new_items": self._chain_new_items})
            self._chain_new_items = 0
        return summary

    async def async_debug(
        self, query: str, limit: int = 3, html_around: str | None = None
    ) -> list[dict[str, Any]]:
        """Find mails containing query and show how they are parsed (read-only)."""
        from . import VERSION  # noqa: PLC0415 - avoid an import cycle
        out: list[dict[str, Any]] = []
        for account in self.accounts:
            data = account.data
            folders = split_list(data.get(CONF_FOLDERS)) or ["INBOX"]

            def _search(data=data, folders=folders) -> list[tuple[str, bytes]]:
                conn = connect(
                    data[CONF_HOST], int(data[CONF_PORT]), data[CONF_USERNAME], data[CONF_PASSWORD]
                )
                try:
                    return [
                        (folder, raw)
                        for folder in folders
                        for _uid, raw in search_messages(conn, folder, query, limit)
                    ]
                finally:
                    try:
                        conn.logout()
                    except Exception:  # noqa: BLE001
                        pass

            try:
                found = await self.hass.async_add_executor_job(_search)
            except MailConnectionError as err:
                out.append({"account": account.title, "error": str(err)})
                continue
            for folder, raw in found:
                mail = await self.hass.async_add_executor_job(parse_message, raw)
                html = await self.hass.async_add_executor_job(_html_excerpt, raw, html_around)
                cells = await self.hass.async_add_executor_job(_html_cells, raw, html_around)
                out.append(
                    {
                        "account": account.title,
                        "folder": folder,
                        "subject": mail.subject,
                        "sender": mail.sender_address,
                        "date": mail.date.isoformat() if mail.date else None,
                        "method": mail.method,
                        "order_number": mail.order_number,
                        "total": mail.total,
                        "items": [
                            {"name": i.name, "price": i.price, "quantity": i.quantity}
                            for i in mail.items
                        ],
                        "source": mail.source,
                        "version": VERSION,
                        "rows": mail.text,
                        "html": html,
                        "cells": cells,
                    }
                )
        return out

    async def _scan_account(self, account: ConfigSubentry) -> dict[str, Any]:
        data = account.data
        result: dict[str, Any] = {
            "account": account.title,
            "subentry_id": account.subentry_id,
            "scanned": 0,
            "candidates": 0,
            "new_items": 0,
            "remaining": 0,
        }
        folders = split_list(data.get(CONF_FOLDERS)) or ["INBOX"]
        since = date.today() - timedelta(
            days=int(self._options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS))
        )
        db = self.manager.db
        gmail_query = GMAIL_PURCHASES_QUERY if gmail_purchases_only(data) else None

        def state_key(folder: str) -> str:
            # the filtered search keeps its own position: switching the option
            # on starts a fresh look back, switching it off resumes the old one
            return f"{folder}#{gmail_query}" if gmail_query else folder

        states = {
            folder: await self.hass.async_add_executor_job(
                db.get_mail_state, account.subentry_id, state_key(folder)
            )
            for folder in folders
        }
        include, exclude, blocked = self._include(), self._exclude(), self._blocked()

        def _fetch() -> dict[str, Any]:
            conn = connect(
                data[CONF_HOST], int(data[CONF_PORT]), data[CONF_USERNAME], data[CONF_PASSWORD]
            )
            try:
                return {
                    folder: fetch_folder(
                        conn,
                        folder,
                        uidvalidity=states[folder][0],
                        last_uid=states[folder][1],
                        since=since,
                        is_candidate=lambda subj, sender: is_purchase_candidate(
                            subj, sender, include=include, exclude=exclude, blocked=blocked
                        ),
                        gmail_query=gmail_query,
                    )
                    for folder in folders
                }
            finally:
                try:
                    conn.logout()
                except Exception:  # noqa: BLE001
                    pass

        try:
            fetched = await self.hass.async_add_executor_job(_fetch)
        except MailAuthError as err:
            _LOGGER.warning("Login für %s fehlgeschlagen: %s", account.title, err)
            result["error"] = "Anmeldung fehlgeschlagen – Benutzername/App-Passwort prüfen."
            return result
        except (MailConnectionError, OSError) as err:
            _LOGGER.warning("E-Mail-Abruf für %s fehlgeschlagen: %s", account.title, err)
            result["error"] = f"Abruf fehlgeschlagen: {err}"
            return result

        for folder, folder_result in fetched.items():
            result["scanned"] += folder_result.scanned
            result["candidates"] += len(folder_result.messages)
            result["remaining"] += folder_result.remaining
            for uid, raw in folder_result.messages:
                fallback_key = (
                    f"{account.subentry_id}:{folder}:{folder_result.uidvalidity}:{uid}"
                )
                try:
                    result["new_items"] += await self.async_process_message(
                        raw, account_id=account.subentry_id, fallback_key=fallback_key
                    )
                except Exception:  # noqa: BLE001 – one broken mail must not stop the run
                    _LOGGER.exception("Fehler beim Verarbeiten der Mail %s", fallback_key)
            await self.hass.async_add_executor_job(
                db.set_mail_state,
                account.subentry_id,
                state_key(folder),
                folder_result.uidvalidity,
                folder_result.last_uid,
            )
        return result

    # -- processing --------------------------------------------------------
    async def async_process_message(
        self, raw: bytes, *, account_id: str, fallback_key: str
    ) -> int:
        """Parse one mail and create pending items. Returns number of new items."""
        db = self.manager.db
        mail: PurchaseMail = await self.hass.async_add_executor_job(parse_message, raw)
        key = mail.message_id or fallback_key
        if await self.hass.async_add_executor_job(db.mail_seen, key):
            return 0

        items = mail.items
        method = mail.method
        if method != "jsonld" and self._options.get(CONF_OLLAMA_URL):
            try:
                llm_items = await async_extract_with_ollama(
                    async_get_clientsession(self.hass),
                    self._options[CONF_OLLAMA_URL],
                    self._options.get(CONF_OLLAMA_MODEL) or DEFAULT_OLLAMA_MODEL,
                    mail,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Ollama-Auswertung fehlgeschlagen, nutze Regeln: %s", err)
            else:
                if llm_items:
                    items, method = llm_items, "llm"

        created = 0
        prefix = _order_prefix(mail)
        found_any = bool(items)
        items = [i for i in items if not self._too_cheap(i.price)]
        if found_any and not items:
            result = "below_min_price"
        elif items:
            for item in items:
                created += await self._create(mail, item, key)
            if created and prefix:
                await self._drop_placeholders(prefix)
            result = method
        elif (
            (mail.total is not None or not self._min_price())
            and not self._too_cheap(mail.total)
        ) and await self._placeholder_wanted(
            mail, prefix
        ):
            placeholder = ParsedItem(
                name=f"Einkauf bei {mail.shop or mail.sender_address}",
                price=mail.total,
            )
            created += await self._create(mail, placeholder, key, placeholder=True)
            result = "placeholder" if created else "none"
        else:
            result = "none"

        await self.hass.async_add_executor_job(
            lambda: db.log_mail(
                key,
                account_id=account_id,
                subject=mail.subject,
                sender=f"{mail.sender_name} <{mail.sender_address}>".strip(),
                mail_date=mail.date.isoformat() if mail.date else None,
                result=result,
                item_count=created,
            )
        )
        return created

    async def _placeholder_wanted(self, mail: PurchaseMail, prefix: str | None) -> bool:
        if not self._options.get(CONF_CREATE_PLACEHOLDER, DEFAULT_CREATE_PLACEHOLDER):
            return False
        if SHIPPING_SUBJECT.search(mail.subject) and not mail.payment_provider:
            return False
        if not _PURCHASE_HINT.search(f"{mail.subject}\n{mail.text[:3000]}"):
            return False
        if prefix:
            # nothing to do if this order is already known (items or placeholder)
            known = await self.hass.async_add_executor_job(
                self.manager.db.items_with_ref_prefix, SOURCE_EMAIL, prefix
            )
            if known:
                return False
        return True

    async def _drop_placeholders(self, prefix: str) -> None:
        """Real items for an order replace a still unconfirmed placeholder."""
        known = await self.hass.async_add_executor_job(
            self.manager.db.items_with_ref_prefix, SOURCE_EMAIL, prefix
        )
        for row in known:
            if row["source_ref"].endswith("|placeholder") and row["status"] == STATUS_PENDING:
                await self.manager.async_delete(row["id"])

    async def _create(
        self, mail: PurchaseMail, item: ParsedItem, key: str, placeholder: bool = False
    ) -> int:
        if not placeholder and await self.hass.async_add_executor_job(
            self.manager.db.has_open_suggestion, SOURCE_EMAIL, mail.shop, item.name
        ):
            # the same product from the same shop is already waiting for review –
            # typically a "recently viewed" block repeated in every order mail
            return 0
        suffix = "placeholder" if placeholder else _norm_name(item.name)
        prefix = _order_prefix(mail)
        ref = f"{prefix}{suffix}" if prefix else f"{key}|{suffix}"
        notes = ["Automatisch aus E-Mail erkannt – bitte prüfen."]
        if placeholder:
            notes.append("Es konnten keine einzelnen Artikel erkannt werden.")
        notes.append(f"Betreff: {mail.subject}")
        notes.append(f"Von: {mail.sender_name} <{mail.sender_address}>")
        if mail.order_number:
            notes.append(f"Bestellnummer: {mail.order_number}")
        if item.url:
            notes.append(f"Produktlink: {item.url}")
        data = {
            "name": item.name,
            "manufacturer": item.manufacturer,
            "model": item.model or item.sku,
            "quantity": item.quantity,
            "purchase_price": item.price,
            "purchase_date": mail.date,
            "shop": mail.shop,
            "order_number": mail.order_number,
            "status": STATUS_PENDING,
            "source": SOURCE_EMAIL,
            "source_ref": ref[:500],
            "notes": "\n".join(notes),
        }
        try:
            created = await self.manager.async_add(data)
        except DuplicateItem:
            return 0
        except InventoryError as err:
            _LOGGER.warning("Artikel '%s' nicht angelegt: %s", item.name, err)
            return 0
        for attachment in mail.attachments:
            try:
                await self.manager.async_add_manual_file(
                    created["id"],
                    f"Rechnung ({attachment.filename})",
                    attachment.filename,
                    attachment.content,
                    attachment.content_type,
                )
            except InventoryError as err:
                _LOGGER.warning("Anhang nicht gespeichert: %s", err)
        return 1

    # -- notifications -----------------------------------------------------
    def _notify(self, summary: dict[str, Any]) -> None:
        lines = []
        if summary["new_items"]:
            lines.append(
                f"**{summary['new_items']}** neue Artikel aus E-Mails erkannt. "
                f"Bitte im [Inventar](/{PANEL_URL_PATH}) unter „Zu prüfen“ bestätigen."
            )
        for account in summary.get("errors", []):
            lines.append(f"⚠️ {account['account']}: {account['error']}")
        if lines:
            persistent_notification.async_create(
                self.hass,
                "\n\n".join(lines),
                title="Smart Inventory",
                notification_id=NOTIFICATION_ID,
            )
