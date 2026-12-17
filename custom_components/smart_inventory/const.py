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

# --- e-mail import -----------------------------------------------------------
SUBENTRY_MAIL = "mail_account"

CONF_PROVIDER = "provider"
CONF_FOLDERS = "folders"
# Gmail only: restrict the search to Gmail's "Purchases" category
CONF_GMAIL_PURCHASES = "gmail_purchases_only"
GMAIL_PURCHASES_QUERY = "category:purchases"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_LOOKBACK_DAYS = "lookback_days"
CONF_INCLUDE_KEYWORDS = "include_keywords"
CONF_EXCLUDE_KEYWORDS = "exclude_keywords"
CONF_CREATE_PLACEHOLDER = "create_placeholder"
CONF_OLLAMA_URL = "ollama_url"
CONF_OLLAMA_MODEL = "ollama_model"
CONF_BLOCKED_SENDERS = "blocked_senders"
CONF_MIN_PRICE = "min_price"

DEFAULT_SCAN_INTERVAL = 60  # minutes, 0 = only manually
DEFAULT_LOOKBACK_DAYS = 90
DEFAULT_CREATE_PLACEHOLDER = True
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
DEFAULT_MIN_PRICE = 30

PROVIDERS = ("gmail", "webde", "gmx", "other")
DEFAULT_FOLDERS = {
    "gmail": "INBOX",
    "webde": "INBOX",
    "gmx": "INBOX",
    "other": "INBOX",
}

NOTIFICATION_ID = "smart_inventory_mail_import"
