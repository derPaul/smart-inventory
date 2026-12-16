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
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_CREATE_PLACEHOLDER,
    CONF_EXCLUDE_KEYWORDS,
    CONF_FOLDERS,
    CONF_INCLUDE_KEYWORDS,
    CONF_LOOKBACK_DAYS,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    DEFAULT_CREATE_PLACEHOLDER,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_OLLAMA_MODEL,
    NOTIFICATION_ID,
    PANEL_URL_PATH,
    SOURCE_EMAIL,
    STATUS_PENDING,
    SUBENTRY_MAIL,
)
from .db import DuplicateItem, InventoryError
from .mail_fetch import MailAuthError, MailConnectionError, connect, fetch_folder
from .mail_llm import async_extract_with_ollama
from .mail_parser import (
    DEFAULT_EXCLUDE_KEYWORDS,
    DEFAULT_INCLUDE_KEYWORDS,
    ParsedItem,
    PurchaseMail,
    is_purchase_candidate,
    parse_message,
)
from .manager import InventoryManager

_LOGGER = logging.getLogger(__name__)

_PURCHASE_HINT = re.compile(r"bestell|auftrag|\border\b|kauf", re.IGNORECASE)


def split_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        parts = value
    else:
        parts = re.split(r"[,\n;]", str(value or ""))
    return [p.strip() for p in parts if p and p.strip()]


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", "", name.lower())[:80]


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

    @property
    def scanning(self) -> bool:
        return self._lock.locked()

    # -- scanning ----------------------------------------------------------
    async def async_scan(self, *, notify: bool = True) -> dict[str, Any]:
        """Scan all accounts. Returns a summary (also kept in last_result)."""
        if self._lock.locked():
            return {"status": "busy"}
        async with self._lock:
            summary: dict[str, Any] = {"status": "ok", "accounts": [], "new_items": 0}
            for account in self.accounts:
                result = await self._scan_account(account)
                summary["accounts"].append(result)
                summary["new_items"] += result.get("new_items", 0)
            summary["errors"] = [a for a in summary["accounts"] if a.get("error")]
            self.last_result = summary
        if notify:
            self._notify(summary)
        return summary

    async def _scan_account(self, account: ConfigSubentry) -> dict[str, Any]:
        data = account.data
        result: dict[str, Any] = {
            "account": account.title,
            "subentry_id": account.subentry_id,
            "scanned": 0,
            "candidates": 0,
            "new_items": 0,
        }
        folders = split_list(data.get(CONF_FOLDERS)) or ["INBOX"]
        since = date.today() - timedelta(
            days=int(self._options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS))
        )
        db = self.manager.db
        states = {
            folder: await self.hass.async_add_executor_job(
                db.get_mail_state, account.subentry_id, folder
            )
            for folder in folders
        }
        include, exclude = self._include(), self._exclude()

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
                        is_candidate=lambda subj: is_purchase_candidate(subj, include, exclude),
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
                folder,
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
        if items:
            for item in items:
                created += await self._create(mail, item, key)
            result = method
        elif (
            self._options.get(CONF_CREATE_PLACEHOLDER, DEFAULT_CREATE_PLACEHOLDER)
            and _PURCHASE_HINT.search(f"{mail.subject}\n{mail.text[:3000]}")
        ):
            placeholder = ParsedItem(
                name=f"Einkauf bei {mail.shop or mail.sender_address}",
                price=mail.total,
            )
            created += await self._create(mail, placeholder, key, placeholder=True)
            result = "placeholder"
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

    async def _create(
        self, mail: PurchaseMail, item: ParsedItem, key: str, placeholder: bool = False
    ) -> int:
        if mail.order_number and not placeholder:
            ref = f"{(mail.shop or '').lower()}|{mail.order_number}|{_norm_name(item.name)}"
        else:
            ref = f"{key}|{'placeholder' if placeholder else _norm_name(item.name)}"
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
