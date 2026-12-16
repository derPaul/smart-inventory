"""Tests for the pure storage layer (no Home Assistant needed)."""

from datetime import date

import pytest

from custom_components.smart_inventory.db import (
    DuplicateItem,
    InventoryDB,
    InventoryError,
    ItemNotFound,
    compute_current_value,
)


@pytest.fixture
def db(tmp_path):
    database = InventoryDB(str(tmp_path / "inv.db"))
    database.open()
    yield database
    database.close()


def test_add_get_update_delete(db):
    item = db.add_item(
        {"name": " Waschmaschine ", "purchase_price": "649,99", "category": "Haushalt",
         "purchase_date": "2024-03-01", "unknown_field": "ignored"}
    )
    assert item["name"] == "Waschmaschine"
    assert item["purchase_price"] == 649.99
    assert item["status"] == "active"
    assert item["manuals"] == []
    assert "unknown_field" not in item

    updated = db.update_item(item["id"], {"location": "Keller", "category": ""})
    assert updated["location"] == "Keller"
    assert updated["category"] is None

    assert db.delete_item(item["id"]) == []
    with pytest.raises(ItemNotFound):
        db.get_item(item["id"])


def test_name_required(db):
    with pytest.raises(InventoryError):
        db.add_item({"name": "  "})


def test_list_filters_and_search(db):
    db.add_item({"name": "Bohrmaschine", "manufacturer": "Bosch", "category": "Werkzeug", "area_id": "keller"})
    db.add_item({"name": "Fernseher", "manufacturer": "LG", "category": "Elektronik", "area_id": "wohnzimmer"})
    db.add_item({"name": "Akkuschrauber", "manufacturer": "Bosch", "category": "Werkzeug", "status": "pending"})

    assert [i["name"] for i in db.list_items()] == ["Akkuschrauber", "Bohrmaschine", "Fernseher"]
    assert len(db.list_items(search="bosch")) == 2
    assert len(db.list_items(category="Werkzeug", area_id="keller")) == 1
    assert len(db.list_items(status="pending")) == 1
    assert db.categories() == ["Elektronik", "Werkzeug"]
    assert db.pending_count() == 1
    assert len(db.all_active()) == 2


def test_manuals_cascade(db):
    item = db.add_item({"name": "Router"})
    db.add_manual(item["id"], title="Online", url="https://example.com/m.pdf")
    file_manual = db.add_manual(item["id"], title="", filename="abc_m.pdf")
    assert file_manual["title"] == "abc_m.pdf"
    assert db.list_items()[0]["manual_count"] == 2
    assert db.delete_item(item["id"]) == ["abc_m.pdf"]
    with pytest.raises(ItemNotFound):
        db.get_manual(file_manual["id"])


def test_manual_for_missing_item(db):
    with pytest.raises(ItemNotFound):
        db.add_manual("nope", title="x", url="https://example.com")


def test_duplicate_source_ref(db):
    db.add_item({"name": "A", "source": "email", "source_ref": "<msg-1>"})
    with pytest.raises(DuplicateItem):
        db.add_item({"name": "B", "source": "email", "source_ref": "<msg-1>"})
    assert db.find_by_source_ref("email", "<msg-1>")["name"] == "A"
    # same reference from a different source is fine, and NULL refs never clash
    db.add_item({"name": "C", "source": "manual", "source_ref": "<msg-1>"})
    db.add_item({"name": "D"})
    db.add_item({"name": "E"})


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"purchase_price": 1000, "purchase_date": "2024-01-01"}, 600.0),
        ({"purchase_price": 1000, "purchase_date": "2024-01-01", "depreciation_years": 10}, 800.0),
        ({"purchase_price": 1000, "purchase_date": "2010-01-01"}, 0.0),
        ({"purchase_price": 1000, "purchase_date": "2026-06-01", "current_value": 123.4}, 123.4),
        ({"purchase_price": 1000}, 1000.0),
        ({"purchase_price": 1000, "purchase_date": "2030-01-01"}, 1000.0),
        ({}, None),
    ],
)
def test_compute_current_value(item, expected):
    value = compute_current_value(item, default_years=5, today=date(2026, 1, 1))
    assert value == pytest.approx(expected, abs=1) if expected is not None else value is None


def test_residual_floor():
    item = {"purchase_price": 500, "purchase_date": "2000-01-01"}
    assert compute_current_value(item, default_years=5, residual_percent=10) == 50.0


def test_migration_adds_quantity(tmp_path):
    import sqlite3

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT NOT NULL, manufacturer TEXT,"
        " model TEXT, serial_number TEXT, manufacturer_url TEXT, category TEXT,"
        " area_id TEXT, location TEXT, purchase_date TEXT, purchase_price REAL,"
        " current_value REAL, depreciation_years REAL, warranty_until TEXT, shop TEXT,"
        " notes TEXT, status TEXT NOT NULL DEFAULT 'active', source TEXT NOT NULL"
        " DEFAULT 'manual', source_ref TEXT, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL);"
        "INSERT INTO items (id, name, created_at, updated_at) VALUES ('a', 'Alt', 'x', 'x');"
        "PRAGMA user_version = 1;"
    )
    conn.close()
    db = InventoryDB(path)
    db.open()
    assert db.get_item("a")["quantity"] == 1
    assert db.add_item({"name": "Neu", "quantity": "3"})["quantity"] == 3
    db.close()


def test_mail_bookkeeping(db):
    assert db.get_mail_state("acc", "INBOX") == (None, None)
    db.set_mail_state("acc", "INBOX", 5, 100)
    assert db.get_mail_state("acc", "INBOX") == (5, 100)
    db.reset_mail_state("acc")
    assert db.get_mail_state("acc", "INBOX") == (None, None)
    assert not db.mail_seen("<m>")
    db.log_mail("<m>", account_id="acc", subject="s", sender="x", mail_date=None,
                result="none", item_count=0)
    assert db.mail_seen("<m>")
    assert db.mail_log()[0]["subject"] == "s"


def test_migration_v3_order_number_and_clean_names(tmp_path):
    import sqlite3

    path = str(tmp_path / "v2.db")
    db = InventoryDB(path)
    db.open()
    db.close()
    conn = sqlite3.connect(path)
    conn.executescript(
        "DROP INDEX idx_items_order; ALTER TABLE items DROP COLUMN order_number;"
        "INSERT INTO items (id, name, notes, source, created_at, updated_at) VALUES"
        " ('a', '<td>sG-Pb-Dd-22x22-HoWe </td>',"
        "  'Betreff: x\nBestellnummer: 303-123\n', 'email', 'x', 'x'),"
        " ('b', 'Amazon eero 6+ Mesh-WLAN-Router |...', 'kein Hinweis', 'email', 'x', 'x'),"
        " ('c', '<b>manuell</b>', 'Bestellnummer: 1', 'manual', 'x', 'x');"
        "PRAGMA user_version = 2;"
    )
    conn.close()
    db = InventoryDB(path)
    db.open()
    a, b, c = (db.get_item(i) for i in "abc")
    assert (a["name"], a["order_number"]) == ("sG-Pb-Dd-22x22-HoWe", "303-123")
    assert (b["name"], b["order_number"]) == ("Amazon eero 6+ Mesh-WLAN-Router", None)
    assert c["name"] == "<b>manuell</b>"  # manual entries stay untouched
    db.close()


def test_duplicate_groups(db):
    one = db.add_item({"name": "LG OLED55CX9LA Fernseher", "order_number": "305-99",
                       "purchase_price": 1399, "status": "pending"})
    two = db.add_item({"name": "LG OLED55CX9LA 139 cm", "order_number": "305-99 ",
                       "purchase_price": "1399,00", "status": "pending"})
    db.add_item({"name": "Fernbedienung", "order_number": "305-99", "purchase_price": 19.99})
    db.add_item({"name": "Ohne Nummer", "purchase_price": 1399})
    gone = db.add_item({"name": "Alt", "order_number": "305-99", "purchase_price": 1399,
                        "status": "disposed"})
    groups = db.duplicate_groups()
    assert set(groups) == {one["id"], two["id"]}
    assert groups[one["id"]] == ("305-99|1399.00", 2)
    assert gone["id"] not in groups
    assert [i["id"] for i in db.list_items(search="305-99")][:1]


def test_clear_mail_log_by_sender(db):
    for key, sender in (("a", "eBay <ebay@ebay.com>"), ("b", "Shop <order@shop.de>")):
        db.log_mail(key, account_id="acc", subject="Bestellung", sender=sender,
                    mail_date=None, result="heuristic", item_count=1)
    assert db.clear_mail_log("EBAY") == 1
    assert [r["message_key"] for r in db.mail_log()] == ["b"]
