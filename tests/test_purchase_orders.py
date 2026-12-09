from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import BytesIO

from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from utils.database import SCHEMA_VERSION, DatabaseConfig, connect_from_config, database_health_check, initialize_database
from utils.inventory_repository import list_inventory_movements
from utils.purchase_pdf import purchase_pdf
from utils.read_cache import invalidate_read_cache
from utils.purchase_repository import (
    COMPANIES, PurchaseError, companies_with_stamps, create_order, list_item_codes, list_orders,
    order_stamp, order_status, receive_shipment, register_shipment, remaining_quantities,
    save_company_stamp, save_item_code,
)


@pytest.fixture
def config(tmp_path):
    config = DatabaseConfig("sqlite", initialize_database(tmp_path / "purchases.db"))
    with connect_from_config(config) as conn:
        conn.execute("INSERT INTO suppliers(supplier_id,name,created_at,updated_at) VALUES ('S1','測試供應商','now','now')")
        conn.execute("INSERT INTO suppliers(supplier_id,name,created_at,updated_at) VALUES ('S2','另一供應商','now','now')")
        conn.execute("INSERT INTO color_powders(colorpowder_id,created_at,updated_at) VALUES ('4353','now','now')")
        conn.execute("INSERT INTO color_powders(colorpowder_id,created_at,updated_at) VALUES ('4354','now','now')")
    return config


def add_order(config, *, two_lines=False):
    save_item_code(config, "S1", " 403b ", "4353")
    save_item_code(config, "S2", "403B", "4354")
    rows = [{"supplier_code": "403B", "name": "色粉", "quantity": "100", "unit": "kg", "price": "5.50"}]
    if two_lines:
        rows.append({"supplier_code": "X10", "name": "黑色粉", "quantity": 2, "unit": "g"})
    create_order(config, "order", "PO-1", COMPANIES[0], "S1", "2026-12-01", "", rows)


def test_supplier_snapshot_and_partial_receipt(config):
    add_order(config)
    save_item_code(config, "S1", "403B", "4354")
    assert list_item_codes(config, "S1") == {"403B": "4354"}
    assert list_orders(config)[0]["items"][0]["powder_id"] == "4353"

    register_shipment(config, "batch1", "order", "2026-12-02", [60])
    register_shipment(config, "batch1", "order", "2026-12-02", [60])
    order = list_orders(config)[0]
    assert order_status(order) == "部分出貨"
    assert remaining_quantities(order) == [Decimal("40")]
    assert list_inventory_movements(config) == []

    receive_shipment(config, "batch1", "2026-12-03", [{"powder_id": "4353", "quantity": 58}])
    with pytest.raises(PurchaseError, match="已入庫"):
        receive_shipment(config, "batch1", "2026-12-03", [{"powder_id": "4353", "quantity": 58}])
    invalidate_read_cache(config)
    movement, = list_inventory_movements(config)
    assert (float(movement["數量"]), movement["日期"], movement["廠商編號"]) == (58, "2026/12/03", "S1")
    assert movement["_sync_id"] == "purchase-batch1-0"

    with pytest.raises(PurchaseError, match="超過"):
        register_shipment(config, "batch2", "order", "2026-12-04", [41])
    register_shipment(config, "batch2", "order", "2026-12-04", [40])
    order = list_orders(config)[0]
    assert order_status(order) == "全部出貨"
    assert order["shipments"][0]["actual"][0]["quantity"] == "58"
    assert order["shipments"][1]["received_date"] is None


def test_failed_receipt_rolls_back_every_line_and_keeps_pending_batch(config):
    add_order(config, two_lines=True)
    register_shipment(config, "batch1", "order", "2026-12-02", [60, 1])
    with pytest.raises(PurchaseError, match="找不到色粉"):
        receive_shipment(config, "batch1", "2026-12-03", [
            {"powder_id": "4353", "quantity": 58}, {"powder_id": "missing", "quantity": 1},
        ])
    assert list_orders(config)[0]["shipments"][0]["received_date"] is None
    assert list_inventory_movements(config) == []
    with connect_from_config(config) as conn:
        assert not conn.execute("SELECT 1 FROM sync_outbox").fetchall()


def test_upgrade_v37_preserves_phone_receipts(config):
    with connect_from_config(config) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version >= 37")
        conn.execute("INSERT INTO schema_migrations VALUES (37, 'now')")
        for table in ("purchase_order_stamps", "purchase_company_stamps", "purchase_shipments",
                      "purchase_orders", "supplier_item_codes"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("UPDATE suppliers SET notes='既有資料' WHERE supplier_id='S1'")
    initialize_database(config.path)
    with connect_from_config(config) as conn:
        assert conn.execute("SELECT notes FROM suppliers WHERE supplier_id='S1'").fetchone()[0] == "既有資料"
    assert list_orders(config) == []


def _stamp_png(color):
    output = BytesIO()
    Image.new("RGBA", (80, 50), color).save(output, format="PNG")
    return output.getvalue()


def test_company_stamps_are_bound_to_the_order_at_creation(config):
    rows = [{"supplier_code": "403B", "name": "色粉", "quantity": 2, "unit": "kg", "price": 5}]
    company_a, company_b = COMPANIES
    create_order(config, "before", "PO-0", company_a, "S1", "2026-12-01", "", rows)
    red = _stamp_png((255, 0, 0, 180))
    blue = _stamp_png((0, 0, 255, 220))
    save_company_stamp(config, company_a, red)
    save_company_stamp(config, company_b, blue)
    assert companies_with_stamps(config) == set(COMPANIES)
    create_order(config, "first", "PO-1", company_a, "S1", "2026-12-02", "", rows)
    create_order(config, "second", "PO-2", company_b, "S1", "2026-12-02", "", rows)

    def pixel(order_id):
        with Image.open(BytesIO(order_stamp(config, order_id))) as saved:
            return saved.getpixel((0, 0))

    assert pixel("first") == (255, 0, 0, 180)
    assert pixel("second") == (0, 0, 255, 220)
    assert order_stamp(config, "before") is None
    old_stamp = order_stamp(config, "first")
    save_company_stamp(config, company_a, blue)
    create_order(config, "first", "PO-1", company_a, "S1", "2026-12-02", "", rows)
    create_order(config, "third", "PO-3", company_a, "S1", "2026-12-03", "", rows)
    assert order_stamp(config, "first") == old_stamp
    assert pixel("third") == (0, 0, 255, 220)
    with pytest.raises(PurchaseError, match="無法讀取圖片"):
        save_company_stamp(config, company_a, b"bad image")
    order = next(order for order in list_orders(config) if order["id"] == "first")
    assert b"/Subtype /Image" not in purchase_pdf(order, True)
    for show_prices in (False, True):
        assert b"/Subtype /Image" in purchase_pdf(order, show_prices, stamp_png=old_stamp)


def test_upgrade_v38_preserves_purchase_orders_without_imprinting_a_new_stamp(config):
    add_order(config)
    with connect_from_config(config) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version >= 38")
        conn.execute("INSERT INTO schema_migrations VALUES (38, 'now')")
        conn.execute("DROP TABLE purchase_order_stamps")
        conn.execute("DROP TABLE purchase_company_stamps")
    initialize_database(config.path)
    assert database_health_check(config).schema_version == SCHEMA_VERSION
    assert list_orders(config)[0]["id"] == "order"
    save_company_stamp(config, COMPANIES[0], _stamp_png((255, 0, 0, 255)))
    assert order_stamp(config, "order") is None


def test_concurrent_shipments_cannot_exceed_order_quantity(config):
    add_order(config)

    def ship(batch):
        try:
            register_shipment(config, batch, "order", "2026-12-02", [60])
        except PurchaseError as exc:
            assert "超過" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(ship, ("A", "B"))) == [False, True]
    assert remaining_quantities(list_orders(config)[0]) == [Decimal("40")]


def test_ui_create_purchase_order_with_item_and_price(config):
    app = AppTest.from_string(f"""
from utils.database import DatabaseConfig
from utils.purchase_repository import list_orders
from utils.purchase_ui import render_order_form
config = DatabaseConfig('sqlite', {str(config.path)!r})
render_order_form(config, list_orders(config))
""").run()
    app.selectbox(key="po_new_supplier").select("S1").run()
    next(select for select in app.selectbox if select.label == "開單公司").select(COMPANIES[1])
    draft = app.session_state["po_draft"]
    app.session_state[f"po_items_{draft}"] = {
        "edited_rows": {0: {"supplier_code": "403B", "quantity": 25, "price": 5}},
        "added_rows": [], "deleted_rows": [],
    }
    next(button for button in app.button if button.label == "儲存採購單").click().run()
    assert not app.exception
    assert not app.error
    order, = list_orders(config)
    assert order["company"] == COMPANIES[1]
    assert Decimal(order["items"][0]["price"]) == 5
    assert app.get("download_button")


def test_ui_opens_confirmed_batch_with_actual_quantity_editable(config):
    add_order(config)
    app = AppTest.from_string(f"""
import streamlit as st
from utils.database import DatabaseConfig
from utils.inventory_repository import list_inventory_movements
from utils.read_cache import invalidate_read_cache
from utils.purchase_repository import list_orders
from utils.purchase_ui import render_history, render_order_form, render_pending_receipts

config = DatabaseConfig("sqlite", {str(config.path)!r})
orders = list_orders(config)
render_pending_receipts(config, orders, lambda: invalidate_read_cache(config))
render_order_form(config, orders)
render_history(config, orders, list_inventory_movements(config))
""").run()
    assert not app.exception
    app.selectbox(key="po_history_detail").select("order").run()
    next(field for field in app.number_input if "本次出貨量" in field.label).set_value(60)
    next(button for button in app.button if button.label == "確認出貨並帶入進貨").click().run()
    assert not app.exception
    assert app.selectbox(key="po_receipt_batch").value
    actual = next(field for field in app.number_input if "實收量" in field.label)
    assert actual.value == 60
    actual.set_value(58)
    next(button for button in app.button if button.label == "確認入庫").click().run()
    assert not app.exception
    movement, = list_inventory_movements(config)
    assert float(movement["數量"]) == 58
