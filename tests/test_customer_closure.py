from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

from utils.customer_closure_repository import list_closure_recipes, record_recipe_disposition
from utils.customer_repository import CustomerError, CustomerInput, create_customer, list_customers, set_customer_active
from utils.database import DatabaseConfig, SCHEMA_VERSION, connect_from_config, database_health_check, initialize_database
from utils.recipe_repository import RecipeError, create_recipe, list_recipes, set_recipe_active
from utils.shipment_catalog import shipment_choices
from utils.shipment_repository import ShipmentError, blank_shipment, customer_purchase_history, get_shipment, save_shipment


CLOSED = date(2026, 12, 1)


@pytest.fixture
def config(tmp_path):
    config = DatabaseConfig("sqlite", initialize_database(tmp_path / "closures.db"))
    create_customer(config, CustomerInput("A01", "原客戶"))
    create_customer(config, CustomerInput("B01", "接手客戶"))
    with connect_from_config(config) as conn:
        conn.execute("INSERT INTO color_powders(colorpowder_id,created_at,updated_at) VALUES ('P1','now','now')")
    for code in ("R-101", "R-102", "R-103"):
        create_recipe(config, {"配方編號": code, "客戶編號": "A01", "客戶名稱": "原客戶",
                               "顏色": "藍", "狀態": "啟用", "淨重": "100",
                               "色粉編號1": "P1", "色粉重量1": "1.25"})
    return config


def _close(config):
    set_customer_active(config, "A01", active=False, closed_on=CLOSED, closure_note="停止營業")


def _shipment(customer_id, number):
    return dict(blank_shipment(), customer_id=customer_id, customer_name=customer_id,
                number_mode="manual", shipment_number=number,
                items=[dict(code="R-102", name="藍", quantity="2", unit="KG", price="100")])


def test_closed_customer_hidden_from_new_shipments_but_old_order_and_code_retained(config):
    saved = save_shipment(config, _shipment("A01", "S1"))
    _close(config)
    assert [c["customer_id"] for c in list_customers(config)] == ["B01"]
    a, _ = list_customers(config, include_inactive=True)
    assert (a["closed_on"], a["closure_note"], a["delete_reason"]) == (CLOSED.isoformat(), "停止營業", "停業")
    assert get_shipment(config, saved["id"])["customer_id"] == "A01"
    for new in (_shipment("A01", "S2"), dict(_shipment("B01", "S2"), recipient_id="A01")):
        with pytest.raises(ShipmentError, match="已停業"):
            save_shipment(config, new)
    assert save_shipment(config, get_shipment(config, saved["id"]))["customer_id"] == "A01"
    set_customer_active(config, "A01", active=True)
    assert list_customers(config)[0]["closed_on"] is None
    assert save_shipment(config, _shipment("A01", "S2"))["customer_id"] == "A01"


def test_archived_and_quote_reference_recipes_keep_prices_and_leave_selectors(config):
    save_shipment(config, _shipment("A01", "HIST"))
    _close(config)
    record_recipe_disposition(config, "A01", "R-101", "archive", CLOSED, expected_version=1)
    record_recipe_disposition(config, "A01", "R-102", "reference", CLOSED, expected_version=1)
    assert [r["配方編號"] for r in list_recipes(config)] == ["R-103"]
    assert not {"R-101", "R-102"} & shipment_choices(config, "B01", all_recipes=True).keys()
    history = customer_purchase_history(config, "A01", "R-102")
    assert history[0]["price"] == "100"
    with pytest.raises(RecipeError, match="停業處理紀錄"):
        set_recipe_active(config, "R-102", active=True)
    dispositions = {r["recipe_id"]: r["action"] for r in list_closure_recipes(config, "A01")}
    assert dispositions == {"R-101": "archive", "R-102": "reference", "R-103": None}


def test_transfers_can_keep_original_code_or_copy_to_new_code(config):
    saved = save_shipment(config, _shipment("A01", "HIST"))
    _close(config)
    record_recipe_disposition(config, "A01", "R-102", "transfer", CLOSED,
                              expected_version=1, target_id="B01")
    record_recipe_disposition(config, "A01", "R-103", "transfer", CLOSED,
                              expected_version=1, target_id="B01", target_code="B-103")
    candidates = shipment_choices(config, "B01")
    assert {"R-102", "B-103"}.issubset(candidates)
    assert "R-103" not in candidates
    recipes = {row["配方編號"]: row for row in list_recipes(config, include_inactive=True)}
    assert recipes["R-102"]["客戶編號"] == "B01"
    assert recipes["R-103"]["生命週期"] == "inactive"
    assert recipes["B-103"]["色粉重量1"] == recipes["R-103"]["色粉重量1"]
    assert recipes["B-103"]["淨重"] == recipes["R-103"]["淨重"]
    original = get_shipment(config, saved["id"])
    assert original["customer_id"] == "A01" and original["items"][0]["code"] == "R-102"
    dispositions = {row["recipe_id"]: row for row in list_closure_recipes(config, "A01")}
    assert dispositions["R-102"]["target_customer_id"] == "B01"
    assert dispositions["R-103"]["target_recipe_id"] == "B-103"
    with pytest.raises(CustomerError, match="已變更"):
        record_recipe_disposition(config, "A01", "R-102", "archive", CLOSED, expected_version=1)


def test_duplicate_transfer_code_does_not_change_original_recipe(config):
    _close(config)
    with pytest.raises(CustomerError, match="已被使用"):
        record_recipe_disposition(config, "A01", "R-102", "transfer", CLOSED,
                                  expected_version=1, target_id="B01", target_code="r-101")
    row = list_closure_recipes(config, "A01")[1]
    assert (row["customer_id"], row["version"], row["action"]) == ("A01", 1, None)


def test_upgrade_v39_retains_active_customers_and_formulas(config):
    with connect_from_config(config) as conn:
        conn.execute("delete from schema_migrations where version >= 39")
        conn.execute("insert into schema_migrations values (39, 'now')")
        conn.execute("drop table customer_recipe_dispositions")
        conn.execute("drop table customer_closures")
    initialize_database(config.path)
    assert database_health_check(config).schema_version == SCHEMA_VERSION
    assert [r["customer_id"] for r in list_customers(config)] == ["A01", "B01"]
    assert len(list_recipes(config)) == 3


def test_customer_ui_supports_closure_and_recipe_transfer(config):
    app = AppTest.from_string(f"""
import streamlit as st
from utils.customer_closure_ui import render_closed_customers, render_mark_closed
from utils.customer_repository import list_customers
from utils.database import DatabaseConfig

config = DatabaseConfig('sqlite', {str(config.path)!r})
customers = list_customers(config, include_inactive=True)
def refreshed(message):
    st.rerun()
if customers[0]['lifecycle_status'] == 'active':
    render_mark_closed(config, 'A01', refreshed)
render_closed_customers(config, customers, refreshed, refreshed)
""").run()
    app.date_input[0].set_value(CLOSED)
    next(button for button in app.button if button.label == "確認標記停業").click().run()
    assert not app.exception
    app.selectbox(key="customer_closed_selection").select("A01").run()
    app.selectbox(key="closure_recipe_A01").select("R-102").run()
    app.selectbox(key="closure_disposition_A01_R-102_1_action").select("transfer").run()
    next(field for field in app.selectbox if field.label == "接手客戶").select("B01")
    next(button for button in app.button if button.label == "儲存配方處理").click().run()
    assert not app.exception
    assert next(row for row in list_closure_recipes(config, "A01") if row["recipe_id"] == "R-102")["target_customer_id"] == "B01"
