import ast
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from utils.customer_repository import CustomerInput, create_customer, list_customers, update_customer
from utils.database import SCHEMA_VERSION, DatabaseConfig, connect, initialize_database, initialize_database_with_health
from utils.sheet_import import import_sheet_values
from utils.shipment_repository import blank_shipment, get_shipment, printable_shipment, save_shipment


@pytest.fixture
def config(tmp_path):
    config = DatabaseConfig(backend="sqlite", path=tmp_path / "contacts.db")
    initialize_database(config.path)
    return config


def test_optional_contacts_crud_outbox_and_legacy_update(config):
    created = create_customer(config, CustomerInput("C01", "範例", address=" 台南市測試路1號 ",
                              phone="06-0123456", fax="06-0012345", contact="王先生", tax_id="01234567"))
    assert created["address"] == "台南市測試路1號" and created["phone"].startswith("0")
    updated = update_customer(config, CustomerInput("C01", "範例公司", "只修改備註"))
    assert updated["contact"] == "王先生" and updated["fax"] == "06-0012345"
    cleared = update_customer(config, CustomerInput("C01", "範例公司", fax=""))
    assert cleared["fax"] == "" and cleared["phone"] == "06-0123456"
    with connect(config.path) as conn:
        payload = json.loads(conn.execute("SELECT payload_json FROM sync_outbox WHERE row_key='C01' ORDER BY id DESC LIMIT 1").fetchone()[0])
    assert payload["地址"] == created["address"] and payload["統一編號"] == "01234567"
    assert payload["傳真"] == ""
    assert create_customer(config, CustomerInput("C02", "另一家"))["address"] == ""


def test_sheet_contacts_import_and_missing_columns_preserve(config):
    original = [["客戶編號", "客戶簡稱", "地址", "電話", "傳真", "聯絡人", "統一編號"],
                ["C01", "範例", "台南市測試路", "06-0012345", "06-0098765", "李小姐", "01234567"]]
    result = import_sheet_values("客戶名單", original, db_config=config, initialize_schema=False)
    assert not result.errors and result.inserted_or_updated == 1
    old_sheet = [["客戶編號", "客戶簡稱", "備註"], ["C01", "範例", "舊格式新備註"]]
    result = import_sheet_values("客戶名單", old_sheet, db_config=config, initialize_schema=False)
    assert not result.errors and result.inserted_or_updated == 1
    customer = list_customers(config)[0]
    assert customer["phone"] == "06-0012345" and customer["contact"] == "李小姐"
    result = import_sheet_values("客戶名單", [["客戶編號", "客戶簡稱", "電話"], ["C01", "範例", ""]],
                                db_config=config, initialize_schema=False)
    assert not result.errors
    assert list_customers(config)[0]["phone"] == "" and list_customers(config)[0]["contact"] == "李小姐"


def test_schema_27_adds_columns_to_existing_customer_table(config):
    create_customer(config, CustomerInput("C01", "原客戶"))
    with connect(config.path) as conn:
        for column in ("address", "phone", "fax", "contact", "tax_id"):
            conn.execute(f"ALTER TABLE customers DROP COLUMN {column}")
        conn.execute("DELETE FROM schema_migrations WHERE version=27")
    _, health = initialize_database_with_health(config)
    assert health.schema_version == SCHEMA_VERSION and health.schema_compatible
    assert list_customers(config)[0]["name"] == "原客戶"
    assert list_customers(config)[0]["address"] == ""


def customer_app(config):
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "app.py").read_text(encoding="utf-8"))
    branch = next(n for n in ast.walk(tree) if isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
                  and isinstance(n.test.left, ast.Name) and n.test.left.id == "menu"
                  and isinstance(n.test.comparators[0], ast.Constant) and n.test.comparators[0].value == "客戶名單")
    body = ast.unparse(ast.Module(body=branch.body, type_ignores=[])).replace(
        "from utils.customer_picker import render_customer_picker",
        "render_customer_picker = app_test_picker",
    )
    script = f'''import sys
sys.path.insert(0,{str(root)!r})
from pathlib import Path
import pandas as pd
import streamlit as st
from utils.customer_repository import *
from utils.database import DatabaseConfig
DATABASE_CONFIG=DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r}))

def app_test_picker(matches, names, *, key):
    # AppTest exercises the Python workflow without an iframe. Use a native
    # widget to send the same customer ID the browser picker would return.
    return st.selectbox("搜尋結果", matches, index=None, key=key,
                        disabled=not matches, format_func=names.__getitem__)

''' + body
    return AppTest.from_string(script).run(timeout=30)


def test_customer_form_add_edit_cancel_and_clear(config):
    app = customer_app(config)
    assert not app.exception
    for label, value in (("客戶編號", "C01"), ("客戶完整名稱", "範例企業有限公司"), ("客戶簡稱", "範例"), ("地址", "台南市測試路1號"),
                         ("電話", "06-0012345"), ("傳真", "06-0023456"), ("聯絡人", "林小姐"), ("統一編號", "01234567")):
        next(w for w in app.text_input if w.label == label).set_value(value)
    next(w for w in app.button if w.label == "新增客戶").click().run()
    assert not app.exception
    assert list_customers(config)[0]["phone"] == "06-0012345"
    assert list_customers(config)[0]["name"] == "範例企業有限公司"
    assert list_customers(config)[0]["short_name"] == "範例"
    assert next(w for w in app.text_input if w.label == "地址").value == ""
    app.selectbox(key="customer_action_id").set_value("C01").run()
    assert next(w for w in app.text_input if w.label == "地址").value == "台南市測試路1號"
    next(w for w in app.text_input if w.label == "地址").set_value("未儲存地址")
    next(w for w in app.button if w.label == "取消編輯").click().run()
    assert list_customers(config)[0]["address"] == "台南市測試路1號"
    assert app.selectbox(key="customer_action_id").value is None
    app.selectbox(key="customer_action_id").set_value("C01").run()
    next(w for w in app.text_input if w.label == "地址").set_value("高雄市新地址")
    app.session_state["receivable_pages"] = ["old report"]
    app.session_state["receivable_exports"] = {"pdf": b"old"}
    next(w for w in app.button if w.label == "儲存變更").click().run()
    assert not app.exception and list_customers(config)[0]["address"] == "高雄市新地址"
    assert app.selectbox(key="customer_action_id").value is None
    assert "receivable_pages" not in app.session_state and "receivable_exports" not in app.session_state


def test_add_customers_when_customer_picker_is_already_rendered(config):
    create_customer(config, CustomerInput("C01", "Existing customer"))
    app = customer_app(config)
    for customer_id in ("C02", "C03"):
        app.tabs[1].text_input[0].set_value(customer_id)
        app.tabs[1].text_input[1].set_value(f"Customer {customer_id}")
        next(w for w in app.button if w.label == "新增客戶").click().run()
        assert not app.exception
        assert app.selectbox(key="customer_action_id").value is None
        assert app.tabs[1].text_input[0].value == ""
        assert app.session_state["editing_customer_id"] == ""
    app.run()
    assert not app.exception
    assert {row["customer_id"] for row in list_customers(config)} == {"C01", "C02", "C03"}


def test_customer_selection_identity_validation_and_cancel(config):
    create_customer(config, CustomerInput("C01", "範例完整名稱", short_name="範例", address="原地址"))
    create_customer(config, CustomerInput("C02", "另一家完整名稱", address="另一地址"))
    app = customer_app(config)
    assert not app.exception and [w.label for w in app.tabs[0].text_input] == ["搜尋客戶"]
    assert app.selectbox(key="customer_action_id").value is None
    assert app.selectbox(key="customer_action_id").options == ["C01 · 範例 · 範例完整名稱", "C02 · 另一家完整名稱"]
    app.selectbox(key="customer_action_id").set_value("C01").run()
    assert not app.exception and not app.tabs[0].dataframe
    assert [w.label for w in app.tabs[0].selectbox] == ["支付方式", "付款條件", "結帳日"]
    assert not next(w for w in app.text_input if w.label == "客戶編號").disabled
    next(w for w in app.text_input if w.label == "客戶完整名稱").set_value("")
    next(w for w in app.button if w.label == "儲存變更").click().run()
    assert app.error and list_customers(config)[0]["name"] == "範例完整名稱"
    next(w for w in app.button if w.label == "取消編輯").click().run()
    assert not app.exception and not app.error
    app.selectbox(key="customer_action_id").set_value("C02").run()
    assert next(w for w in app.text_input if w.label == "地址").value == "另一地址"


def test_customer_archive_and_restore_from_editor(config):
    create_customer(config, CustomerInput("C01", "測試公司"))
    app = customer_app(config)
    app.selectbox(key="customer_action_id").set_value("C01").run()
    assert next(w for w in app.button if w.label == "確認停用客戶").disabled
    next(w for w in app.text_input if w.label == "停用原因").set_value("結束合作").run()
    next(w for w in app.button if w.label == "確認停用客戶").click().run()
    assert not app.exception and not list_customers(config)
    assert list_customers(config, include_inactive=True)[0]["delete_reason"] == "結束合作"
    app.button(key="restore_customer").click().run()
    assert not app.exception and len(list_customers(config)) == 1
    app.selectbox(key="customer_action_id").set_value("C01").run()
    assert next(w for w in app.text_input if w.label == "停用原因").value == ""


def test_customer_search_keeps_code_order_and_exact_match_without_auto_edit(config):
    for code, name in (("RD09", "金偉"), ("RD06", "昇高"), ("RD03", "吉甲"), ("RD05", "良泰實業公司")):
        create_customer(config, CustomerInput(code, name, short_name="良泰" if code == "RD05" else ""))
    before = list_customers(config)
    app = customer_app(config)
    assert not app.exception
    assert [option.split(" · ")[0] for option in app.selectbox(key="customer_action_id").options] == ["RD03", "RD05", "RD06", "RD09"]
    for query, expected in (("rd", ["RD03", "RD05", "RD06", "RD09"]), ("rd05", ["RD05"]),
                            ("良泰", ["RD05"]), ("RD 良泰", ["RD05"]), ("unknown", [])):
        app.text_input(key="customer_search_query").set_value(query).run()
        assert not app.exception
        picker = app.selectbox(key="customer_action_id")
        assert [option.split(" · ")[0] for option in picker.options] == expected
        assert picker.value is None
        assert app.session_state["editing_customer_id"] == ""
    app.text_input(key="customer_search_query").set_value("RD05").run()
    app.selectbox(key="customer_action_id").set_value("RD05").run()
    assert not app.exception and app.session_state["editing_customer_id"] == "RD05"
    assert next(w for w in app.text_input if w.label == "客戶編號").value == "RD05"
    next(w for w in app.button if w.label == "取消編輯").click().run()
    assert not app.exception
    assert app.text_input(key="customer_search_query").value == "RD05"
    assert app.selectbox(key="customer_action_id").value is None
    assert list_customers(config) == before


def test_shipment_edit_fills_missing_contacts_once_without_extra_reads(config, monkeypatch):
    import utils.shipment_ui as ui
    create_customer(config, CustomerInput("C01", "Customer", address="Master address", phone="06-0012345",
                                         fax="06-0023456", contact="Contact", tax_id="01234567"))
    doc = dict(blank_shipment(), customer_id="C01", customer_name="Customer", address="Specified address",
               phone="Saved phone", fax=" ", contact="", tax_id="")
    doc["items"] = [dict(code="P1", name="Product", quantity="1", unit="KG", price="100", notes="", order_number="")]
    saved = save_shipment(config, doc)
    reads = []
    original = ui.get_customer
    def counted(*args, **kwargs):
        reads.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(ui, "get_customer", counted)
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0,{root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.shipment_ui import render_shipment_management
render_shipment_management(DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r})))
''').run(timeout=30)
    app.button(key="shipment_edit").click().run()
    assert not app.exception
    draft = app.session_state["shipment_draft"]
    assert draft["address"] == "Specified address" and draft["phone"] == "Saved phone"
    assert draft["fax"] == "06-0023456" and draft["contact"] == "Contact" and draft["tax_id"] == "01234567"
    assert get_shipment(config, saved["id"])["contact"] == ""
    next(w for w in app.radio if w.label == "明細分頁").set_value("相關資料").run()
    next(w for w in app.text_input if w.label == "聯絡人").set_value("").run()
    app.run()
    assert app.session_state["shipment_draft"]["contact"] == "" and len(reads) == 1
    app.button(key="shipment_cancel").click().run()
    assert get_shipment(config, saved["id"])["fax"] == ""
    app.button(key="shipment_edit").click().run()
    app.button(key="shipment_save").click().run()
    assert not app.exception
    persisted = get_shipment(config, saved["id"])
    assert persisted["fax"] == "06-0023456" and persisted["contact"] == "Contact"
    assert persisted["address"] == "Specified address" and persisted["phone"] == "Saved phone"


def test_new_shipment_reads_current_contacts_when_customer_is_selected(config):
    create_customer(config, CustomerInput('RD04', 'Customer'))
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0,{root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.shipment_ui import render_shipment_management
render_shipment_management(DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r})))
''').run(timeout=30)
    app.button(key='shipment_new').click().run()
    update_customer(config, CustomerInput('RD04', 'Customer', address='Current address', phone='06-1234567',
                                          fax='06-7654321', contact='Contact', tax_id='12345678'))
    next(w for w in app.selectbox if w.label == '客戶').set_value('RD04').run()
    assert not app.exception
    draft = app.session_state['shipment_draft']
    assert draft['address'] == 'Current address'
    assert draft['phone'] == '06-1234567' and draft['fax'] == '06-7654321'
    assert draft['contact'] == 'Contact' and draft['tax_id'] == '12345678'
    assert next(w for w in app.text_input if w.label == '送貨地址').value == 'Current address'


def test_shipment_customer_autofill_overrides_snapshot_and_switch(config):
    create_customer(config, CustomerInput("C01", "範例", address="台南市測試路1號", phone="06-0012345", fax="06-0023456", contact="林小姐", tax_id="01234567"))
    create_customer(config, CustomerInput("C02", "空資料客戶"))
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0,{root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.shipment_ui import render_shipment_management
render_shipment_management(DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r})))
''').run(timeout=30)
    app.button(key="shipment_new").click().run()
    next(w for w in app.selectbox if w.label == "單號方式").set_value("依日期生成").run()
    next(w for w in app.selectbox if w.label == "客戶").set_value("C01").run()
    assert not app.exception
    assert next(w for w in app.text_input if w.label == "送貨地址").value == "台南市測試路1號"
    next(w for w in app.radio if w.label == "明細分頁").set_value("相關資料").run()
    assert next(w for w in app.text_input if w.label == "聯絡人").value == "林小姐"
    next(w for w in app.text_input if w.label == "送貨地址").set_value("本次指定地址").run()
    epoch = app.session_state["shipment_epoch"]
    app.session_state[f"shipment_{epoch}_items"] = {"edited_rows": {}, "deleted_rows": [], "added_rows": [
        {"貨品編號": "P1", "品名": "藍", "數量": 1.0, "單位": "包", "單價": 100.0, "附註說明": ""}]}
    app.run()
    app.button(key="shipment_save").click().run()
    assert not app.exception
    saved = get_shipment(config, app.session_state["shipment_selected"])
    assert saved["address"] == "本次指定地址" and saved["phone"] == "06-0012345"
    update_customer(config, CustomerInput("C01", "範例", address="新版地址", phone="09-99999999"))
    assert get_shipment(config, saved["id"])["phone"] == "06-0012345"
    html = printable_shipment(saved)
    assert "本次指定地址" in html and "06-0012345" in html and "林小姐" in html
    app.run()
    app.button(key="shipment_edit").click().run()
    assert not app.exception, [error.message for error in app.exception]
    assert next(w for w in app.text_input if w.label == "送貨地址").value == "本次指定地址"
    next(w for w in app.toggle if w.label == "搜尋／更換客戶").set_value(True).run()
    next(w for w in app.selectbox if w.label == "客戶").set_value("C02").run()
    assert next(w for w in app.text_input if w.label == "送貨地址").value == ""
    next(w for w in app.radio if w.label == "明細分頁").set_value("相關資料").run()
    assert next(w for w in app.text_input if w.label == "聯絡電話").value == ""
    next(w for w in app.selectbox if w.label == "客戶").set_value("C01").run()
    assert next(w for w in app.text_input if w.label == "送貨地址").value == "新版地址"
    app.button(key="shipment_cancel").click().run()
    assert get_shipment(config, saved["id"])["address"] == "本次指定地址"


def test_first_shipment_save_fills_missing_contacts_without_overriding_draft(config):
    create_customer(config, CustomerInput("C01", "客戶", phone="06-1111111"))
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.shipment_ui import render_shipment_management
render_shipment_management(DatabaseConfig(backend="sqlite", path=Path({str(config.path)!r})))
''').run()
    app.button(key="shipment_new").click().run()
    epoch = app.session_state["shipment_epoch"]
    prefix = f"shipment_{epoch}_"
    app.selectbox(key=prefix + "number_mode").set_value("依日期生成").run()
    app.selectbox(key=prefix + "customer_picker").set_value("C01").run()
    app.radio(key=prefix + "detail_section").set_value("相關資料").run()
    next(w for w in app.text_input if w.label == "送貨地址").set_value("本次指定地址")
    app.text_input(key=prefix + "phone").set_value("").run()
    app.session_state[prefix + "items"] = {"edited_rows": {}, "deleted_rows": [], "added_rows": [
        {"貨品編號": "P1", "品名": "藍", "數量": 1.0, "單位": "包", "單價": 100.0}]}
    app.run()
    update_customer(config, CustomerInput("C01", "客戶", address="主檔地址", phone="06-1111111",
                                          fax="06-2222222", contact="聯絡人", tax_id="01234567"))
    app.button(key="shipment_save").click().run()
    assert not app.exception
    saved = get_shipment(config, app.session_state["shipment_selected"])
    assert saved["address"] == "本次指定地址" and saved["phone"] == ""
    assert (saved["fax"], saved["contact"], saved["tax_id"]) == ("06-2222222", "聯絡人", "01234567")
    assert any('聯絡人</span><span class="shipment-read-value">聯絡人</span>' in w.value for w in app.markdown)
    app.button(key="shipment_edit").click().run()
    prefix = f"shipment_{app.session_state['shipment_epoch']}_"
    app.radio(key=prefix + "detail_section").set_value("相關資料").run()
    assert not app.exception
    assert app.text_input(key=prefix + "phone").value == ""
    assert app.text_input(key=prefix + "contact").value == "聯絡人"




def test_billing_form_add_edit_and_preserve(config):
    from utils.customer_repository import get_customer
    billing = {
        "會計聯絡人": "陳小姐",
        "會計電話／分機": "06-0012345 #21", "會計電子郵件": "billing@example.com",
        "帳務備註": "每月 25 日寄對帳單",
    }
    app = customer_app(config)
    method = next(w for w in app.tabs[1].selectbox if w.label == "支付方式")
    assert method.options == ["匯款", "支票", "現金", "其他"] and method.value is None
    method.set_value("匯款")
    terms, closing = app.tabs[1].selectbox[1:]
    assert terms.options == ["現金價", "月結30天", "月結60天", "其他"]
    assert closing.options == ["25號", "30號", "其他"]
    assert terms.value is None and closing.value is None
    terms.set_value("月結30天")
    closing.set_value("25號")
    fields = {w.label: w for w in app.tabs[1].text_input}
    for label, value in {"客戶編號": "C01", "客戶完整名稱": "測試公司", "聯絡人": "林先生", **billing}.items():
        fields[label].set_value(value)
    next(w for w in app.button if w.label == "新增客戶").click().run()
    assert not app.exception and not app.error
    assert all(not w.value for w in app.tabs[1].text_input if w.label in billing)
    app.selectbox(key="customer_action_id").set_value("C01").run()
    fields = {w.label: w for w in app.tabs[0].text_input}
    assert {k: fields[k].value for k in billing} == billing
    assert app.tabs[0].selectbox[0].value == "匯款"
    assert app.tabs[0].selectbox[1].value == "月結30天"
    assert app.tabs[0].selectbox[2].value == "25號"
    app.tabs[0].selectbox[1].set_value("月結60天")
    app.tabs[0].selectbox[2].set_value("30號")
    fields["會計電子郵件"].set_value("")
    next(w for w in app.button if w.label == "儲存變更").click().run()
    assert not app.exception and not app.error
    update_customer(config, CustomerInput("C01", "測試公司", notes="只更新一般備註"))
    record = get_customer(config, "C01")
    assert record["contact"] == "林先生" and record["accounting_contact"] == "陳小姐"
    assert record["accounting_email"] == "" and record["payment_terms"] == "月結60天"
    assert record["closing_day"] == "30號"
    assert record["payment_method"] == "匯款" and record["billing_notes"] == billing["帳務備註"]
    with connect(config.path) as conn:
        events = conn.execute("SELECT payload_json FROM sync_outbox WHERE row_key='C01'").fetchall()
    assert events and all(not set(json.loads(e[0])).intersection(billing) for e in events)


def test_version_40_customer_upgrade_preserves_contacts(config):
    from utils.database import CUSTOMER_BILLING_COLUMNS
    from utils.customer_repository import get_customer
    create_customer(config, CustomerInput("C01", "原有客戶", phone="06-1234567"))
    with connect(config.path) as conn:
        for column in CUSTOMER_BILLING_COLUMNS:
            conn.execute(f"ALTER TABLE customers DROP COLUMN {column}")
        conn.execute("UPDATE schema_migrations SET version=40 WHERE version=?", (SCHEMA_VERSION,))
    _, health = initialize_database_with_health(config)
    assert health.schema_compatible and health.schema_version == SCHEMA_VERSION
    row = get_customer(config, "C01")
    assert row["phone"] == "06-1234567"
    assert all(row[column] == "" for column in CUSTOMER_BILLING_COLUMNS)


def test_payment_method_preserves_custom_and_allows_switch(config):
    from utils.customer_repository import get_customer
    create_customer(config, CustomerInput("C01", "測試公司", payment_method="信用卡"))
    app = customer_app(config)
    for option, expected in [(None, "信用卡"), ("支票", "支票"), ("現金", "現金"), ("其他", "其他")]:
        app.selectbox(key="customer_action_id").set_value("C01").run()
        method = next(w for w in app.tabs[0].selectbox if w.label == "支付方式")
        if option is None:
            assert method.value == "其他"
            assert next(w for w in app.tabs[0].text_input if w.label == "其他支付方式（選填）").value == "信用卡"
        else:
            method.set_value(option)
        next(w for w in app.button if w.label == "儲存變更").click().run()
        assert not app.exception and not app.error
        assert get_customer(config, "C01")["payment_method"] == expected


def test_custom_terms_and_closing_day(config):
    from utils.customer_repository import get_customer
    create_customer(config, CustomerInput("C01", "測試公司", payment_terms="月結 30 天"))
    app = customer_app(config)
    app.selectbox(key="customer_action_id").set_value("C01").run()
    tab = app.tabs[0]
    assert tab.selectbox[1].value == "月結30天"
    assert not any(w.label.startswith("其他") for w in tab.text_input)
    next(w for w in tab.text_input if w.label == "備註").set_value("保留草稿")
    tab.selectbox[1].set_value("其他").run()
    app.tabs[0].selectbox[2].set_value("其他").run()
    fields = {w.label: w for w in app.tabs[0].text_input}
    assert fields["備註"].value == "保留草稿"
    fields["其他付款條件（選填）"].set_value("月結45天")
    fields["其他結帳日（選填）"].set_value("每月20號")
    next(w for w in app.button if w.label == "儲存變更").click().run()
    assert not app.exception and not app.error
    record = get_customer(config, "C01")
    assert record["payment_terms"] == "月結45天" and record["closing_day"] == "每月20號"
    app.selectbox(key="customer_action_id").set_value("C01").run()
    assert [w.value for w in app.tabs[0].selectbox] == [None, "其他", "其他"]
    assert next(w for w in app.tabs[0].text_input if w.label == "其他結帳日（選填）").value == "每月20號"
    app.tabs[0].selectbox[1].set_value("現金價").run()
    assert not any(w.label.startswith("其他付款條件") for w in app.tabs[0].text_input)
    next(w for w in app.button if w.label == "儲存變更").click().run()
    assert get_customer(config, "C01")["payment_terms"] == "現金價"


def test_schema_41_adds_only_closing_day(config):
    from utils.customer_repository import get_customer
    create_customer(config, CustomerInput("C01", "測試公司", payment_terms="月結30天匯款"))
    with connect(config.path) as conn:
        conn.execute("ALTER TABLE customers DROP COLUMN closing_day")
        conn.execute("UPDATE schema_migrations SET version=41 WHERE version=?", (SCHEMA_VERSION,))
    _, health = initialize_database_with_health(config)
    assert health.schema_version == SCHEMA_VERSION and health.schema_compatible
    row = get_customer(config, "C01")
    assert row["closing_day"] == "" and row["payment_terms"] == "月結30天匯款"
