"""WebSocket API consumed by the sidebar panel."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, STATUSES
from .db import DuplicateItem, InventoryError, ItemNotFound
from .manager import get_manager

_OPT_STR = vol.Any(None, str)
_OPT_NUM = vol.Any(None, vol.Coerce(float), "")

ITEM_SCHEMA = {
    vol.Optional("name"): str,
    vol.Optional("manufacturer"): _OPT_STR,
    vol.Optional("model"): _OPT_STR,
    vol.Optional("serial_number"): _OPT_STR,
    vol.Optional("manufacturer_url"): _OPT_STR,
    vol.Optional("category"): _OPT_STR,
    vol.Optional("area_id"): _OPT_STR,
    vol.Optional("location"): _OPT_STR,
    vol.Optional("quantity"): vol.Any(None, vol.Coerce(int), ""),
    vol.Optional("purchase_date"): _OPT_STR,
    vol.Optional("purchase_price"): _OPT_NUM,
    vol.Optional("current_value"): _OPT_NUM,
    vol.Optional("depreciation_years"): _OPT_NUM,
    vol.Optional("warranty_until"): _OPT_STR,
    vol.Optional("shop"): _OPT_STR,
    vol.Optional("order_number"): _OPT_STR,
    vol.Optional("notes"): _OPT_STR,
    vol.Optional("status"): vol.In(STATUSES),
}


def _handle_errors(
    func: Callable[[HomeAssistant, websocket_api.ActiveConnection, dict], Awaitable[Any]],
):
    """Translate inventory errors into websocket error messages."""

    @wraps(func)
    async def wrapper(hass, connection, msg):
        try:
            await func(hass, connection, msg)
        except ItemNotFound as err:
            connection.send_error(msg["id"], "not_found", f"Not found: {err}")
        except DuplicateItem as err:
            connection.send_error(msg["id"], "duplicate", str(err))
        except (InventoryError, ValueError, HomeAssistantError) as err:
            connection.send_error(msg["id"], "invalid", str(err))

    return wrapper


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/list",
        vol.Optional("category"): str,
        vol.Optional("area_id"): str,
        vol.Optional("status"): str,
        vol.Optional("search"): str,
        vol.Optional("duplicates"): bool,
    }
)
@websocket_api.async_response
@_handle_errors
async def ws_list(hass, connection, msg):
    filters = {
        k: msg[k] for k in ("category", "area_id", "status", "search", "duplicates") if k in msg
    }
    manager = get_manager(hass)
    connection.send_result(
        msg["id"],
        {
            "items": await manager.async_list(**filters),
            "categories": await manager.async_categories(),
            "stats": await manager.async_stats(),
            "currency": hass.config.currency,
            "mail_accounts": len(manager.importer.accounts) if manager.importer else 0,
        },
    )


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/get", vol.Required("item_id"): str}
)
@websocket_api.async_response
@_handle_errors
async def ws_get(hass, connection, msg):
    item = await get_manager(hass).async_get(msg["item_id"])
    connection.send_result(msg["id"], item)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/create", **ITEM_SCHEMA}
)
@websocket_api.async_response
@_handle_errors
async def ws_create(hass, connection, msg):
    data = {k: v for k, v in msg.items() if k not in ("id", "type")}
    item = await get_manager(hass).async_add(data)
    connection.send_result(msg["id"], item)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update",
        vol.Required("item_id"): str,
        **ITEM_SCHEMA,
    }
)
@websocket_api.async_response
@_handle_errors
async def ws_update(hass, connection, msg):
    data = {k: v for k, v in msg.items() if k not in ("id", "type", "item_id")}
    item = await get_manager(hass).async_update(msg["item_id"], data)
    connection.send_result(msg["id"], item)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/delete", vol.Required("item_id"): str}
)
@websocket_api.async_response
@_handle_errors
async def ws_delete(hass, connection, msg):
    await get_manager(hass).async_delete(msg["item_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/manual_add_url",
        vol.Required("item_id"): str,
        vol.Required("url"): vol.Url(),
        vol.Optional("title", default=""): str,
    }
)
@websocket_api.async_response
@_handle_errors
async def ws_manual_add_url(hass, connection, msg):
    manual = await get_manager(hass).async_add_manual_url(
        msg["item_id"], msg["title"], msg["url"]
    )
    connection.send_result(msg["id"], manual)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/manual_delete", vol.Required("manual_id"): str}
)
@websocket_api.async_response
@_handle_errors
async def ws_manual_delete(hass, connection, msg):
    await get_manager(hass).async_delete_manual(msg["manual_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/bulk",
        vol.Required("action"): vol.In(("confirm", "delete")),
        vol.Optional("category"): str,
        vol.Optional("area_id"): str,
        vol.Optional("status"): vol.In(STATUSES),
        vol.Optional("search"): str,
        vol.Optional("ids"): [str],
        vol.Optional("source"): vol.In(("email", "manual")),
        vol.Optional("without_manuals"): bool,
    }
)
@websocket_api.async_response
@_handle_errors
async def ws_bulk(hass, connection, msg):
    """Apply an action to all items matching the panel's filters (and ids)."""
    filters = {k: msg[k] for k in ("category", "area_id", "status", "search") if msg.get(k)}
    if "ids" in msg:
        filters["ids"] = msg["ids"]
    if msg.get("source"):
        filters["source"] = msg["source"]
    if msg.get("without_manuals"):
        filters["without_manuals"] = True
    if msg["action"] == "delete" and filters.get("status") != "pending" and not msg.get("ids"):
        # Safety net: a filter alone deletes only unconfirmed items; confirmed
        # ones go only when the user picked them one by one (ids).
        connection.send_error(
            msg["id"], "invalid", "Bulk delete requires status pending or explicit ids"
        )
        return
    count = await get_manager(hass).async_bulk(msg["action"], filters)
    connection.send_result(msg["id"], {"count": count})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/resolve_duplicates",
        vol.Optional("keep_id"): str,
    }
)
@websocket_api.async_response
@_handle_errors
async def ws_resolve_duplicates(hass, connection, msg):
    """Discard unconfirmed duplicates (of one group with keep_id, else of all)."""
    count = await get_manager(hass).async_resolve_duplicates(msg.get("keep_id"))
    connection.send_result(msg["id"], {"count": count})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/mail_debug",
        vol.Required("query"): vol.All(str, vol.Length(min=3, max=200)),
        vol.Optional("limit", default=3): vol.All(int, vol.Range(min=1, max=10)),
        vol.Optional("html_around"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_handle_errors
async def ws_mail_debug(hass, connection, msg):
    """Diagnostics: how are the mails containing a text parsed?"""
    importer = get_manager(hass).importer
    result = await importer.async_debug(msg["query"], msg["limit"], msg.get("html_around")) if importer else []
    connection.send_result(msg["id"], {"mails": result})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/scan_email"})
@websocket_api.async_response
@_handle_errors
async def ws_scan_email(hass, connection, msg):
    manager = get_manager(hass)
    connection.send_result(msg["id"], await manager.importer.async_scan())


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/mail_status"})
@websocket_api.async_response
@_handle_errors
async def ws_mail_status(hass, connection, msg):
    manager = get_manager(hass)
    importer = manager.importer
    connection.send_result(
        msg["id"],
        {
            "accounts": [a.title for a in importer.accounts],
            "scanning": importer.scanning,
            "last_result": importer.last_result,
            "log": await hass.async_add_executor_job(manager.db.mail_log, 30),
        },
    )


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register all websocket commands."""
    for handler in (
        ws_list,
        ws_get,
        ws_create,
        ws_update,
        ws_delete,
        ws_manual_add_url,
        ws_manual_delete,
        ws_scan_email,
        ws_mail_status,
        ws_bulk,
        ws_resolve_duplicates,
        ws_mail_debug,
    ):
        websocket_api.async_register_command(hass, handler)
