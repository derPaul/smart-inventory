"""Home Assistant services (usable from automations, scripts, e-mail import)."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, STATUSES
from .db import DuplicateItem, InventoryError, ItemNotFound
from .manager import get_manager

SERVICE_ADD_ITEM = "add_item"
SERVICE_UPDATE_ITEM = "update_item"
SERVICE_REMOVE_ITEM = "remove_item"
SERVICE_ADD_MANUAL = "add_manual"
SERVICE_SCAN_EMAIL = "scan_email"

_ITEM_FIELDS = {
    vol.Optional("manufacturer"): cv.string,
    vol.Optional("model"): cv.string,
    vol.Optional("serial_number"): cv.string,
    vol.Optional("manufacturer_url"): cv.url,
    vol.Optional("category"): cv.string,
    vol.Optional("area_id"): cv.string,
    vol.Optional("location"): cv.string,
    vol.Optional("quantity"): vol.All(vol.Coerce(int), vol.Range(min=1)),
    vol.Optional("purchase_date"): cv.date,
    vol.Optional("purchase_price"): vol.Coerce(float),
    vol.Optional("current_value"): vol.Coerce(float),
    vol.Optional("depreciation_years"): vol.Coerce(float),
    vol.Optional("warranty_until"): cv.date,
    vol.Optional("shop"): cv.string,
    vol.Optional("notes"): cv.string,
    vol.Optional("status"): vol.In(STATUSES),
}

ADD_SCHEMA = vol.Schema(
    {
        vol.Required("name"): cv.string,
        vol.Optional("source"): cv.string,
        vol.Optional("source_ref"): cv.string,
        **_ITEM_FIELDS,
    }
)
UPDATE_SCHEMA = vol.Schema(
    {vol.Required("item_id"): cv.string, vol.Optional("name"): cv.string, **_ITEM_FIELDS}
)
REMOVE_SCHEMA = vol.Schema({vol.Required("item_id"): cv.string})
MANUAL_SCHEMA = vol.Schema(
    {
        vol.Required("item_id"): cv.string,
        vol.Required("url"): cv.url,
        vol.Optional("title", default=""): cv.string,
    }
)


def _wrap(err: Exception) -> ServiceValidationError:
    if isinstance(err, ItemNotFound):
        return ServiceValidationError(f"Item not found: {err}")
    if isinstance(err, DuplicateItem):
        return ServiceValidationError("Item with this source reference already exists")
    return ServiceValidationError(str(err))


@callback
def async_register_services(hass: HomeAssistant) -> None:
    async def add_item(call: ServiceCall) -> ServiceResponse:
        try:
            item = await get_manager(hass).async_add(dict(call.data))
        except InventoryError as err:
            raise _wrap(err) from err
        return {"item_id": item["id"], "item": item}

    async def update_item(call: ServiceCall) -> ServiceResponse:
        data = dict(call.data)
        item_id = data.pop("item_id")
        try:
            item = await get_manager(hass).async_update(item_id, data)
        except InventoryError as err:
            raise _wrap(err) from err
        return {"item_id": item_id, "item": item}

    async def remove_item(call: ServiceCall) -> None:
        try:
            await get_manager(hass).async_delete(call.data["item_id"])
        except InventoryError as err:
            raise _wrap(err) from err

    async def add_manual(call: ServiceCall) -> ServiceResponse:
        try:
            manual = await get_manager(hass).async_add_manual_url(
                call.data["item_id"], call.data["title"], call.data["url"]
            )
        except InventoryError as err:
            raise _wrap(err) from err
        return {"manual_id": manual["id"]}

    hass.services.async_register(
        DOMAIN, SERVICE_ADD_ITEM, add_item, ADD_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_ITEM, update_item, UPDATE_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(DOMAIN, SERVICE_REMOVE_ITEM, remove_item, REMOVE_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_ADD_MANUAL, add_manual, MANUAL_SCHEMA, SupportsResponse.OPTIONAL
    )

    async def scan_email(call: ServiceCall) -> ServiceResponse:
        manager = get_manager(hass)
        sender = call.data.get("forget_sender")
        if call.data["forget_processed"] or sender:
            await hass.async_add_executor_job(manager.db.clear_mail_log, sender)
        if call.data["full_rescan"] or call.data["forget_processed"] or sender:
            await hass.async_add_executor_job(manager.db.reset_mail_state, None)
        return await manager.importer.async_scan()

    hass.services.async_register(
        DOMAIN,
        SERVICE_SCAN_EMAIL,
        scan_email,
        vol.Schema(
            {
                vol.Optional("full_rescan", default=False): cv.boolean,
                vol.Optional("forget_processed", default=False): cv.boolean,
                vol.Optional("forget_sender"): vol.All(cv.string, vol.Length(min=3)),
            }
        ),
        SupportsResponse.OPTIONAL,
    )
