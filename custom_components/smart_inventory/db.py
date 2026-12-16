"""SQLite storage layer for Smart Inventory.

This module is intentionally free of Home Assistant imports so it can be
unit-tested on its own. All methods are blocking and must be run in an
executor when called from the event loop.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import sqlite3
import threading
from typing import Any
import re
import uuid

from .mail_parser import clean_name

SCHEMA_VERSION = 3

ITEM_FIELDS: tuple[str, ...] = (
    "name",
    "manufacturer",
    "model",
    "serial_number",
    "manufacturer_url",
    "category",
    "area_id",
    "location",
    "quantity",
    "purchase_date",
    "purchase_price",
    "current_value",
    "depreciation_years",
    "warranty_until",
    "shop",
    "order_number",
    "notes",
    "status",
    "source",
    "source_ref",
)

NUMERIC_FIELDS = {"purchase_price", "current_value", "depreciation_years"}
DATE_FIELDS = {"purchase_date", "warranty_until"}
INT_FIELDS = {"quantity"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    manufacturer TEXT,
    model TEXT,
    serial_number TEXT,
    manufacturer_url TEXT,
    category TEXT,
    area_id TEXT,
    location TEXT,
    quantity INTEGER NOT NULL DEFAULT 1,
    purchase_date TEXT,
    purchase_price REAL,
    current_value REAL,
    depreciation_years REAL,
    warranty_until TEXT,
    shop TEXT,
    order_number TEXT,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT NOT NULL DEFAULT 'manual',
    source_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);
CREATE INDEX IF NOT EXISTS idx_items_area ON items(area_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_items_source_ref
    ON items(source, source_ref) WHERE source_ref IS NOT NULL;

CREATE TABLE IF NOT EXISTS manuals (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    url TEXT,
    filename TEXT,
    content_type TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_manuals_item ON manuals(item_id);

CREATE TABLE IF NOT EXISTS mail_state (
    account_id TEXT NOT NULL,
    folder TEXT NOT NULL,
    uidvalidity INTEGER,
    last_uid INTEGER,
    last_scan TEXT,
    PRIMARY KEY (account_id, folder)
);

CREATE TABLE IF NOT EXISTS mail_log (
    message_key TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    subject TEXT,
    sender TEXT,
    mail_date TEXT,
    result TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mail_log_processed ON mail_log(processed_at);
"""


class InventoryError(Exception):
    """Base error."""


class ItemNotFound(InventoryError):
    """Item or manual does not exist."""


class DuplicateItem(InventoryError):
    """An item with the same source reference already exists."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def compute_current_value(
    item: dict[str, Any],
    *,
    default_years: float,
    residual_percent: float = 0,
    today: date | None = None,
) -> float | None:
    """Return the Zeitwert (current value) of an item.

    A manually entered ``current_value`` always wins. Otherwise a linear
    depreciation over ``depreciation_years`` (or the default) is applied,
    never falling below ``residual_percent`` of the purchase price.
    """
    if item.get("current_value") is not None:
        return round(float(item["current_value"]), 2)
    price = item.get("purchase_price")
    if price is None:
        return None
    price = float(price)
    bought = _parse_date(item.get("purchase_date"))
    years = item.get("depreciation_years") or default_years
    if bought is None or not years or years <= 0:
        return round(price, 2)
    today = today or date.today()
    age_years = max(0.0, (today - bought).days / 365.25)
    factor = max(1 - age_years / float(years), residual_percent / 100)
    return round(price * min(factor, 1.0), 2)


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    """Keep known fields and normalise their types."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key not in ITEM_FIELDS:
            continue
        if isinstance(value, str):
            value = value.strip()
        if value == "":
            value = None
        if value is not None and key in INT_FIELDS:
            value = max(1, int(float(str(value).replace(",", "."))))
        if value is not None and key in NUMERIC_FIELDS:
            value = float(str(value).replace(",", "."))
        if value is not None and key in DATE_FIELDS:
            value = _parse_date(value).isoformat()
        out[key] = value
    return out


class InventoryDB:
    """Thin, thread-safe wrapper around the SQLite database."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(_SCHEMA)
        self._migrate(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
        self._conn = conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
        if "quantity" not in columns:
            conn.execute(
                "ALTER TABLE items ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1"
            )
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if "order_number" not in columns:
            conn.execute("ALTER TABLE items ADD COLUMN order_number TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_items_order ON items(order_number)"
        )
        if version < 3:
            # Version 3: order number in its own column, cleaned item names.
            rows = conn.execute(
                "SELECT id, name, notes, order_number FROM items WHERE source = 'email'"
            ).fetchall()
            for item_id, name, notes, order_number in rows:
                match = re.search(r"^Bestellnummer: (.+)$", notes or "", re.MULTILINE)
                order = order_number or (match.group(1).strip() if match else None)
                cleaned = clean_name(name) or name
                if order != order_number or cleaned != name:
                    conn.execute(
                        "UPDATE items SET order_number = ?, name = ? WHERE id = ?",
                        (order, cleaned, item_id),
                    )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise InventoryError("Database is not open")
        return self._conn

    # -- items -------------------------------------------------------------
    def list_items(
        self,
        *,
        category: str | None = None,
        area_id: str | None = None,
        status: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM items WHERE 1=1"
        args: list[Any] = []
        if category:
            sql += " AND category = ?"
            args.append(category)
        if area_id:
            sql += " AND area_id = ?"
            args.append(area_id)
        if status:
            sql += " AND status = ?"
            args.append(status)
        if search:
            like = f"%{search}%"
            sql += (
                " AND (name LIKE ? OR manufacturer LIKE ? OR model LIKE ?"
                " OR serial_number LIKE ? OR location LIKE ? OR notes LIKE ?"
                " OR shop LIKE ? OR order_number LIKE ?)"
            )
            args.extend([like] * 8)
        sql += " ORDER BY name COLLATE NOCASE"
        with self._lock:
            rows = self.conn.execute(sql, args).fetchall()
            items = [dict(r) for r in rows]
            counts = dict(
                self.conn.execute(
                    "SELECT item_id, COUNT(*) FROM manuals GROUP BY item_id"
                ).fetchall()
            )
        for item in items:
            item["manual_count"] = counts.get(item["id"], 0)
        return items

    def duplicate_groups(self) -> dict[str, tuple[str, int]]:
        """Items sharing order number and price: item id → (group key, size).

        Several mails of one order (confirmation, shipping, invoice) often list
        the same product under slightly different names; the order number plus
        price identifies it reliably. Disposed items are left out.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, lower(trim(order_number)), round(purchase_price, 2)"
                " FROM items WHERE order_number IS NOT NULL AND order_number != ''"
                " AND purchase_price IS NOT NULL AND status != 'disposed'"
            ).fetchall()
        groups: dict[str, list[str]] = {}
        for item_id, order, price in rows:
            groups.setdefault(f"{order}|{price:.2f}", []).append(item_id)
        return {
            item_id: (key, len(ids))
            for key, ids in groups.items()
            if len(ids) > 1
            for item_id in ids
        }

    def get_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None:
                raise ItemNotFound(item_id)
            item = dict(row)
            item["manuals"] = self._manuals_for(item_id)
        item["manual_count"] = len(item["manuals"])
        return item

    def add_item(self, data: dict[str, Any]) -> dict[str, Any]:
        values = _clean(data)
        if not values.get("name"):
            raise InventoryError("name is required")
        values.setdefault("status", "active")
        values.setdefault("source", "manual")
        item_id = uuid.uuid4().hex
        now = _now()
        values.update(id=item_id, created_at=now, updated_at=now)
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock:
            try:
                self.conn.execute(
                    f"INSERT INTO items ({cols}) VALUES ({marks})",
                    list(values.values()),
                )
            except sqlite3.IntegrityError as err:
                raise DuplicateItem(str(err)) from err
            self.conn.commit()
        return self.get_item(item_id)

    def update_item(self, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        values = _clean(data)
        if "name" in values and not values["name"]:
            raise InventoryError("name must not be empty")
        if not values:
            return self.get_item(item_id)
        values["updated_at"] = _now()
        assignments = ", ".join(f"{k} = ?" for k in values)
        with self._lock:
            cur = self.conn.execute(
                f"UPDATE items SET {assignments} WHERE id = ?",
                [*values.values(), item_id],
            )
            if cur.rowcount == 0:
                raise ItemNotFound(item_id)
            self.conn.commit()
        return self.get_item(item_id)

    def delete_item(self, item_id: str) -> list[str]:
        """Delete an item and return the stored manual filenames to remove."""
        with self._lock:
            files = [
                r[0]
                for r in self.conn.execute(
                    "SELECT filename FROM manuals WHERE item_id = ?"
                    " AND filename IS NOT NULL",
                    (item_id,),
                )
            ]
            cur = self.conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            if cur.rowcount == 0:
                raise ItemNotFound(item_id)
            self.conn.commit()
        return files

    def find_by_source_ref(self, source: str, source_ref: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM items WHERE source = ? AND source_ref = ?",
                (source, source_ref),
            ).fetchone()
        return self.get_item(row[0]) if row else None

    def categories(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT category FROM items WHERE category IS NOT NULL"
                " ORDER BY category COLLATE NOCASE"
            ).fetchall()
        return [r[0] for r in rows]

    # -- manuals -----------------------------------------------------------
    def _manuals_for(self, item_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM manuals WHERE item_id = ? ORDER BY created_at",
            (item_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_manual(
        self,
        item_id: str,
        *,
        title: str,
        url: str | None = None,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        if not url and not filename:
            raise InventoryError("url or file is required")
        manual = {
            "id": uuid.uuid4().hex,
            "item_id": item_id,
            "title": title.strip() or (filename or url),
            "url": url,
            "filename": filename,
            "content_type": content_type,
            "created_at": _now(),
        }
        with self._lock:
            try:
                self.conn.execute(
                    "INSERT INTO manuals (id, item_id, title, url, filename,"
                    " content_type, created_at) VALUES"
                    " (:id, :item_id, :title, :url, :filename, :content_type,"
                    " :created_at)",
                    manual,
                )
            except sqlite3.IntegrityError as err:
                raise ItemNotFound(item_id) from err
            self.conn.commit()
        return manual

    def get_manual(self, manual_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM manuals WHERE id = ?", (manual_id,)
            ).fetchone()
        if row is None:
            raise ItemNotFound(manual_id)
        return dict(row)

    def delete_manual(self, manual_id: str) -> str | None:
        """Delete a manual and return its stored filename (if any)."""
        manual = self.get_manual(manual_id)
        with self._lock:
            self.conn.execute("DELETE FROM manuals WHERE id = ?", (manual_id,))
            self.conn.commit()
        return manual["filename"]

    # -- stats -------------------------------------------------------------
    def all_active(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM items WHERE status = 'active'"
            ).fetchall()
        return [dict(r) for r in rows]

    def pending_count(self) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM items WHERE status = 'pending'"
            ).fetchone()[0]

    # -- e-mail import bookkeeping ------------------------------------------
    def get_mail_state(self, account_id: str, folder: str) -> tuple[int | None, int | None]:
        with self._lock:
            row = self.conn.execute(
                "SELECT uidvalidity, last_uid FROM mail_state"
                " WHERE account_id = ? AND folder = ?",
                (account_id, folder),
            ).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def set_mail_state(
        self, account_id: str, folder: str, uidvalidity: int | None, last_uid: int | None
    ) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO mail_state (account_id, folder, uidvalidity, last_uid,"
                " last_scan) VALUES (?, ?, ?, ?, ?) ON CONFLICT(account_id, folder)"
                " DO UPDATE SET uidvalidity = excluded.uidvalidity,"
                " last_uid = excluded.last_uid, last_scan = excluded.last_scan",
                (account_id, folder, uidvalidity, last_uid, _now()),
            )
            self.conn.commit()

    def reset_mail_state(self, account_id: str | None = None) -> None:
        """Forget scan positions so the next run looks back again."""
        with self._lock:
            if account_id:
                self.conn.execute("DELETE FROM mail_state WHERE account_id = ?", (account_id,))
            else:
                self.conn.execute("DELETE FROM mail_state")
            self.conn.commit()

    def mail_seen(self, message_key: str) -> bool:
        with self._lock:
            return (
                self.conn.execute(
                    "SELECT 1 FROM mail_log WHERE message_key = ?", (message_key,)
                ).fetchone()
                is not None
            )

    def log_mail(
        self,
        message_key: str,
        *,
        account_id: str,
        subject: str,
        sender: str,
        mail_date: str | None,
        result: str,
        item_count: int,
    ) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO mail_log (message_key, account_id, subject,"
                " sender, mail_date, result, item_count, processed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (message_key, account_id, subject, sender, mail_date, result,
                 item_count, _now()),
            )
            self.conn.commit()

    def mail_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM mail_log ORDER BY processed_at DESC, mail_date DESC"
                " LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def items_with_ref_prefix(self, source: str, prefix: str) -> list[dict[str, Any]]:
        """Items of one source whose source_ref starts with prefix."""
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, source_ref, status FROM items WHERE source = ?"
                " AND source_ref LIKE ? ESCAPE '\\'",
                (source, escaped + "%"),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_open_suggestion(self, source: str, shop: str | None, name: str) -> bool:
        """True if an unconfirmed item with this shop and name already exists."""
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM items WHERE source = ? AND status = ?"
                " AND IFNULL(shop, '') = ? AND lower(name) = lower(?) LIMIT 1",
                (source, "pending", shop or "", name),
            ).fetchone()
        return row is not None

    def clear_mail_log(self, sender: str | None = None) -> int:
        """Forget which mails were processed (optionally only from one sender)."""
        with self._lock:
            if sender:
                cur = self.conn.execute(
                    "DELETE FROM mail_log WHERE lower(sender) LIKE ?", (f"%{sender.lower()}%",)
                )
            else:
                cur = self.conn.execute("DELETE FROM mail_log")
            self.conn.commit()
            return cur.rowcount
