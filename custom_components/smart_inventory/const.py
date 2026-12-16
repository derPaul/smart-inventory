"""Constants for Smart Inventory."""

from __future__ import annotations

DOMAIN = "smart_inventory"

DB_FILENAME = "smart_inventory.db"
MANUALS_DIR = "smart_inventory/manuals"

CONF_DEFAULT_DEPRECIATION_YEARS = "default_depreciation_years"
CONF_RESIDUAL_PERCENT = "residual_percent"
DEFAULT_DEPRECIATION_YEARS = 5
DEFAULT_RESIDUAL_PERCENT = 0

PANEL_URL_PATH = "smart-inventory"
PANEL_TITLE = "Inventar"
PANEL_ICON = "mdi:archive-search"
STATIC_URL = "/smart_inventory_static"
API_URL = "/api/smart_inventory"

SIGNAL_INVENTORY_UPDATED = f"{DOMAIN}_updated"

# Item status – "pending" is used for items that were detected automatically
# (e.g. by the upcoming e-mail import) and still need to be confirmed.
STATUS_ACTIVE = "active"
STATUS_PENDING = "pending"
STATUS_DISPOSED = "disposed"
STATUSES = (STATUS_ACTIVE, STATUS_PENDING, STATUS_DISPOSED)

SOURCE_MANUAL = "manual"
SOURCE_EMAIL = "email"
