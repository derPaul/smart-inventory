"""Async facade around the inventory database used by all HA-facing parts."""

from __future__ import annotations

from datetime import date
import logging
from pathlib import Path
import re
from typing import Any
import uuid

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    CONF_DEFAULT_DEPRECIATION_YEARS,
    CONF_RESIDUAL_PERCENT,
    DB_FILENAME,
    DEFAULT_DEPRECIATION_YEARS,
    DEFAULT_RESIDUAL_PERCENT,
    DOMAIN,
    MANUALS_DIR,
    SIGNAL_INVENTORY_UPDATED,
)
from .db import InventoryDB, compute_current_value

_LOGGER = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class InventoryManager:
    """Owns the database and the manual files of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.db = InventoryDB(hass.config.path(DB_FILENAME))
        self.manuals_path = Path(hass.config.path(MANUALS_DIR))
        self.importer = None  # MailImporter, set up in __init__

    # -- lifecycle ---------------------------------------------------------
    async def async_setup(self) -> None:
        def _setup() -> None:
            self.manuals_path.mkdir(parents=True, exist_ok=True)
            self.db.open()

        await self.hass.async_add_executor_job(_setup)

    async def async_close(self) -> None:
        await self.hass.async_add_executor_job(self.db.close)

    # -- helpers -----------------------------------------------------------
    @property
    def default_years(self) -> float:
        return float(
            self.entry.options.get(
                CONF_DEFAULT_DEPRECIATION_YEARS, DEFAULT_DEPRECIATION_YEARS
            )
        )

    @property
    def residual_percent(self) -> float:
        return float(
            self.entry.options.get(CONF_RESIDUAL_PERCENT, DEFAULT_RESIDUAL_PERCENT)
        )

    def _enrich(self, item: dict[str, Any]) -> dict[str, Any]:
        """Add computed/derived fields used by the UI and sensors."""
        item["computed_value"] = compute_current_value(
            item,
            default_years=self.default_years,
            residual_percent=self.residual_percent,
        )
        area_name = None
        if item.get("area_id"):
            area = ar.async_get(self.hass).async_get_area(item["area_id"])
            area_name = area.name if area else None
        item["area_name"] = area_name
        return item

    def _notify(self, action: str, item_id: str | None = None) -> None:
        async_dispatcher_send(self.hass, SIGNAL_INVENTORY_UPDATED)
        self.hass.bus.async_fire(
            f"{DOMAIN}_changed", {"action": action, "item_id": item_id}
        )

    async def _run(self, func, *args, **kwargs):
        return await self.hass.async_add_executor_job(
            lambda: func(*args, **kwargs)
        )

    # -- items -------------------------------------------------------------
    async def async_list(self, **filters: Any) -> list[dict[str, Any]]:
        """Items matching the filters; duplicates are marked and kept together.

        ``duplicates=True`` returns only items that belong to a duplicate group
        (same order number and price, see InventoryDB.duplicate_groups).
        """
        only_duplicates = filters.pop("duplicates", False)
        items = await self._run(self.db.list_items, **filters)
        groups = await self._run(self.db.duplicate_groups)
        for item in items:
            key, size = groups.get(item["id"], (None, 0))
            item["duplicate_group"] = key
            item["duplicate_count"] = size
        if only_duplicates:
            items = [i for i in items if i["duplicate_group"]]
        # members of a group follow the first one in the (name-sorted) list
        first: dict[str, int] = {}
        for index, item in enumerate(items):
            if item["duplicate_group"]:
                first.setdefault(item["duplicate_group"], index)
        order = {
            item["id"]: (first.get(item["duplicate_group"], index), index)
            for index, item in enumerate(items)
        }
        items.sort(key=lambda i: order[i["id"]])
        return [self._enrich(i) for i in items]

    async def async_get(self, item_id: str) -> dict[str, Any]:
        item = await self._run(self.db.get_item, item_id)
        groups = await self._run(self.db.duplicate_groups)
        key, size = groups.get(item_id, (None, 0))
        item["duplicate_group"] = key
        item["duplicate_count"] = size
        item["duplicates"] = (
            [
                {k: other[k] for k in ("id", "name", "status", "purchase_date", "purchase_price")}
                for other in await self._run(self.db.list_items)
                if other["id"] != item_id and groups.get(other["id"], (None,))[0] == key
            ]
            if key
            else []
        )
        return self._enrich(item)

    async def async_resolve_duplicates(self, keep_id: str | None = None) -> int:
        """Delete unconfirmed duplicates; returns how many were removed.

        With keep_id only that item's group is resolved and keep_id survives.
        Otherwise one item per group is kept: a confirmed one if there is one,
        else the one with the most complete (longest) name.
        """
        groups = await self._run(self.db.duplicate_groups)
        items = {i["id"]: i for i in await self._run(self.db.list_items)}
        members: dict[str, list[dict[str, Any]]] = {}
        for item_id, (key, _size) in groups.items():
            if item_id in items:
                members.setdefault(key, []).append(items[item_id])
        if keep_id is not None:
            if keep_id not in groups:
                return 0
            members = {groups[keep_id][0]: members[groups[keep_id][0]]}
        delete: list[str] = []
        for group in members.values():
            if keep_id is not None:
                keep = keep_id
            else:
                keep = max(
                    group,
                    key=lambda i: (i["status"] != "pending", len(i["name"] or ""), i["created_at"] or ""),
                )["id"]
            delete += [i["id"] for i in group if i["id"] != keep and i["status"] == "pending"]
        if not delete:
            return 0

        def _apply() -> list[str]:
            files: list[str] = []
            for item_id in delete:
                files += self.db.delete_item(item_id)
            return files

        await self._run(self._remove_files, await self._run(_apply))
        self._notify("duplicates_resolved")
        return len(delete)

    async def async_add(self, data: dict[str, Any]) -> dict[str, Any]:
        item = await self._run(self.db.add_item, data)
        self._notify("created", item["id"])
        return self._enrich(item)

    async def async_update(self, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        item = await self._run(self.db.update_item, item_id, data)
        self._notify("updated", item_id)
        return self._enrich(item)

    async def async_delete(self, item_id: str) -> None:
        files = await self._run(self.db.delete_item, item_id)
        await self._run(self._remove_files, files)
        self._notify("deleted", item_id)

    async def async_bulk(self, action: str, filters: dict[str, Any]) -> int:
        """Confirm or delete every item matching the filters. Returns count."""
        ids = filters.pop("ids", None)
        source = filters.pop("source", None)
        without_manuals = filters.pop("without_manuals", False)
        items = await self._run(self.db.list_items, **filters)
        if ids is not None:
            wanted = set(ids)
            items = [item for item in items if item["id"] in wanted]
        if source:
            items = [item for item in items if item.get("source") == source]
        if without_manuals:
            items = [item for item in items if not item.get("manual_count")]

        def _apply() -> list[str]:
            files: list[str] = []
            for item in items:
                if action == "delete":
                    files += self.db.delete_item(item["id"])
                else:
                    self.db.update_item(item["id"], {"status": "active"})
            return files

        files = await self._run(_apply)
        await self._run(self._remove_files, files)
        if items:
            self._notify(f"bulk_{action}")
        return len(items)

    async def async_categories(self) -> list[str]:
        return await self._run(self.db.categories)

    # -- manuals -----------------------------------------------------------
    async def async_add_manual_url(
        self, item_id: str, title: str, url: str
    ) -> dict[str, Any]:
        manual = await self._run(self.db.add_manual, item_id, title=title, url=url)
        self._notify("manual_added", item_id)
        return manual

    async def async_add_manual_file(
        self,
        item_id: str,
        title: str,
        original_name: str,
        content: bytes,
        content_type: str | None,
    ) -> dict[str, Any]:
        safe = _SAFE_NAME.sub("_", Path(original_name).name)[-80:] or "file"
        filename = f"{uuid.uuid4().hex[:12]}_{safe}"

        def _write() -> None:
            (self.manuals_path / filename).write_bytes(content)

        await self.hass.async_add_executor_job(_write)
        try:
            manual = await self._run(
                self.db.add_manual,
                item_id,
                title=title or original_name,
                filename=filename,
                content_type=content_type,
            )
        except Exception:
            await self._run(self._remove_files, [filename])
            raise
        self._notify("manual_added", item_id)
        return manual

    async def async_delete_manual(self, manual_id: str) -> None:
        manual = await self._run(self.db.get_manual, manual_id)
        filename = await self._run(self.db.delete_manual, manual_id)
        if filename:
            await self._run(self._remove_files, [filename])
        self._notify("manual_deleted", manual["item_id"])

    async def async_get_manual(self, manual_id: str) -> dict[str, Any]:
        return await self._run(self.db.get_manual, manual_id)

    def manual_file_path(self, filename: str) -> Path:
        path = (self.manuals_path / filename).resolve()
        if path.parent != self.manuals_path.resolve():
            raise ValueError("invalid filename")
        return path

    def _remove_files(self, filenames: list[str]) -> None:
        for name in filenames:
            try:
                self.manual_file_path(name).unlink(missing_ok=True)
            except (OSError, ValueError) as err:
                _LOGGER.warning("Could not remove manual %s: %s", name, err)

    # -- stats -------------------------------------------------------------
    async def async_stats(self) -> dict[str, Any]:
        items, pending = await self._run(
            lambda: (self.db.all_active(), self.db.pending_count())
        )
        today = date.today()
        purchase = 0.0
        current = 0.0
        for item in items:
            qty = int(item.get("quantity") or 1)
            purchase += float(item.get("purchase_price") or 0) * qty
            current += (
                compute_current_value(
                    item,
                    default_years=self.default_years,
                    residual_percent=self.residual_percent,
                    today=today,
                )
                or 0
            ) * qty
        return {
            "count": len(items),
            "purchase_total": round(purchase, 2),
            "current_total": round(current, 2),
            "pending": pending,
        }


def get_manager(hass: HomeAssistant) -> InventoryManager:
    """Return the loaded manager or raise if the integration is not set up."""
    manager = hass.data.get(DOMAIN)
    if manager is None:
        raise HomeAssistantError("Smart Inventory is not set up")
    return manager
