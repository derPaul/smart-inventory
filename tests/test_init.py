"""Integration tests running inside a real Home Assistant test instance."""

from http import HTTPStatus

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.setup import async_setup_component

from custom_components.smart_inventory.const import DOMAIN


@pytest.fixture
async def entry(hass: HomeAssistant, tmp_path):
    hass.config.config_dir = str(tmp_path)
    hass.config.currency = "EUR"
    await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"default_depreciation_years": 5, "residual_percent": 0},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow(hass: HomeAssistant, tmp_path):
    hass.config.config_dir = str(tmp_path)
    await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"default_depreciation_years": 8, "residual_percent": 10}
    )
    assert result["type"] == "create_entry"
    assert result["options"]["default_depreciation_years"] == 8


async def test_services_and_sensors(hass: HomeAssistant, entry):
    area = ar.async_get(hass).async_create("Küche")
    res = await hass.services.async_call(
        DOMAIN,
        "add_item",
        {"name": "Kaffeemaschine", "purchase_price": 300, "area_id": area.id,
         "manufacturer_url": "https://example.com/kaffee"},
        blocking=True,
        return_response=True,
    )
    item_id = res["item_id"]
    assert res["item"]["area_name"] == "Küche"
    await hass.async_block_till_done()

    assert hass.states.get("sensor.smart_inventory_items").state == "1"
    total = hass.states.get("sensor.smart_inventory_total_purchase_value")
    assert float(total.state) == 300
    assert total.attributes["unit_of_measurement"] == "EUR"

    await hass.services.async_call(
        DOMAIN, "update_item", {"item_id": item_id, "current_value": 100}, blocking=True
    )
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.smart_inventory_total_current_value").state) == 100

    await hass.services.async_call(
        DOMAIN, "add_manual", {"item_id": item_id, "url": "https://example.com/m.pdf"},
        blocking=True,
    )
    await hass.services.async_call(DOMAIN, "remove_item", {"item_id": item_id}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.smart_inventory_items").state == "0"

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "remove_item", {"item_id": item_id}, blocking=True)


async def test_email_style_dedupe(hass: HomeAssistant, entry):
    data = {"name": "Kopfhörer", "status": "pending", "source": "email", "source_ref": "<abc@shop>"}
    await hass.services.async_call(DOMAIN, "add_item", data, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.smart_inventory_items_to_review").state == "1"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "add_item", data, blocking=True)


async def test_websocket_api(hass: HomeAssistant, entry, hass_ws_client):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/create", "name": "Laptop", "purchase_price": "1200",
         "category": "IT", "purchase_date": "2025-01-01"}
    )
    res = await client.receive_json()
    assert res["success"], res
    item_id = res["result"]["id"]
    assert res["result"]["computed_value"] < 1200

    await client.send_json_auto_id({"type": f"{DOMAIN}/list", "search": "lap"})
    res = await client.receive_json()
    assert res["success"]
    assert [i["id"] for i in res["result"]["items"]] == [item_id]
    assert res["result"]["categories"] == ["IT"]
    assert res["result"]["stats"]["count"] == 1

    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/update", "item_id": item_id, "location": "Büro", "current_value": None}
    )
    res = await client.receive_json()
    assert res["result"]["location"] == "Büro"

    await client.send_json_auto_id({"type": f"{DOMAIN}/get", "item_id": "missing"})
    res = await client.receive_json()
    assert not res["success"]
    assert res["error"]["code"] == "not_found"

    await client.send_json_auto_id({"type": f"{DOMAIN}/delete", "item_id": item_id})
    assert (await client.receive_json())["success"]


async def test_manual_upload_download(hass: HomeAssistant, entry, hass_client, tmp_path):
    manager = entry.runtime_data
    item = await manager.async_add({"name": "Drucker"})
    client = await hass_client()

    form = aiohttp.FormData()
    form.add_field("item_id", item["id"])
    form.add_field("file", b"%PDF-1.4 test", filename="../../evil name.pdf",
                   content_type="application/pdf")
    resp = await client.post("/api/smart_inventory/manuals/upload", data=form)
    assert resp.status == HTTPStatus.OK, await resp.text()
    manual = await resp.json()
    assert "/" not in manual["filename"]
    assert (tmp_path / "smart_inventory" / "manuals" / manual["filename"]).exists()

    resp = await client.get(f"/api/smart_inventory/manuals/{manual['id']}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"%PDF-1.4 test"
    assert resp.headers["Content-Type"] == "application/pdf"

    await manager.async_delete(item["id"])
    assert not (tmp_path / "smart_inventory" / "manuals" / manual["filename"]).exists()


async def test_unload(hass: HomeAssistant, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert DOMAIN not in hass.data
