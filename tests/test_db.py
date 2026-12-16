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
