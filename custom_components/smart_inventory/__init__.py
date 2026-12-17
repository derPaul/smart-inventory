"""Smart Inventory – household inventory tracking for Home Assistant."""

from __future__ import annotations

from datetime import timedelta
import logging
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PANEL_ICON,
    PANEL_TITLE,
    PANEL_URL_PATH,
    STATIC_URL,
)
from .http import async_register_views
from .mail_import import MailImporter
from .manager import InventoryManager
from .services import async_register_services
from .websocket import async_register_websocket

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type InventoryConfigEntry = ConfigEntry[InventoryManager]

FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_JS = "smart-inventory-panel.js"
VERSION = "0.4.17"
FIRST_SCAN_DELAY = 120  # seconds after start-up


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register things that live for the whole HA run (views, ws, services)."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False)]
    )
    async_register_views(hass)
    async_register_websocket(hass)
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: InventoryConfigEntry) -> bool:
    """Set up Smart Inventory from a config entry."""
    manager = InventoryManager(hass, entry)
    await manager.async_setup()
    entry.runtime_data = manager
    hass.data[DOMAIN] = manager

    await panel_custom.async_register_panel(
        hass,
        webcomponent_name="smart-inventory-panel",
        frontend_url_path=PANEL_URL_PATH,
        module_url=f"{STATIC_URL}/{PANEL_JS}?v={VERSION}",
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        require_admin=False,
        config={},
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    _async_setup_mail_import(hass, entry, manager)
    return True


@callback
def _async_setup_mail_import(
    hass: HomeAssistant, entry: InventoryConfigEntry, manager: InventoryManager
) -> None:
    """Create the importer and schedule periodic mailbox scans."""
    importer = MailImporter(hass, entry, manager)
    manager.importer = importer
    entry.async_on_unload(importer.async_shutdown)

    @callback
    def _start_scan(_now=None) -> None:
        if not importer.accounts or importer.scanning:
            return
        # Tracked by the entry, so it is cancelled automatically on unload.
        entry.async_create_background_task(
            hass, importer.async_scan(), "smart_inventory_mail_scan"
        )

    interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    if interval > 0:
        entry.async_on_unload(
            async_track_time_interval(hass, _start_scan, timedelta(minutes=interval))
        )
        entry.async_on_unload(async_call_later(hass, FIRST_SCAN_DELAY, _start_scan))


async def _async_reload(hass: HomeAssistant, entry: InventoryConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: InventoryConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        frontend.async_remove_panel(hass, PANEL_URL_PATH)
        await entry.runtime_data.async_close()
        hass.data.pop(DOMAIN, None)
    return unloaded
