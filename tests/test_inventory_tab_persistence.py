import ast
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest


APP_SOURCE = (Path(__file__).parents[1] / "app.py").read_text(encoding="utf-8")


def inventory_app():
    page = next(node for node in ast.walk(ast.parse(APP_SOURCE))
                if isinstance(node, ast.If) and ast.unparse(node.test) == "menu == '庫存區'")
    body = ast.unparse(ast.Module(body=page.body, type_ignores=[]))
    root = str(Path(__file__).parents[1])
    return AppTest.from_string(f"""
import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from types import SimpleNamespace
import uuid
import streamlit as st
from utils.inventory_audit import latest_initial_inventory_record, recent_confirmed_audit_keys
from utils.inventory_repository import InventoryError
from utils.recipe_repository import normalize_color_powder_id
from utils.inventory_navigation import (
    CUSTOMER_STOCK_INPUTS, INVENTORY_VIEW_KEY, INVENTORY_VIEWS, MOVEMENT_VIEWS,
    ORDER_VIEWS, RECIPE_VIEWS, remember_audit_upload, retain_inventory_widgets, selected_inventory_view,
)
DATABASE_CONFIG = None
reads = st.session_state['reads'] = []
def list_inventory_movements(config):
    reads.append('movements')
    return st.session_state.get('movements', [])
def list_recipes(config):
    reads.append('recipes')
    return []
def list_production_orders(config, *, include_cancelled, include_recipe_snapshot=False, include_inventory_evidence=False):
    assert include_cancelled
    reads.append('orders')
    if st.session_state.get('orders_unavailable'):
        raise RuntimeError('temporary read failure')
    return st.session_state.get('orders', [])
def list_color_powders(config, *, include_inactive=False):
    reads.append('powders')
    return st.session_state.get('registered_powders', [])
def create_inventory_movement(config, row):
    if st.session_state.get('inventory_save_rejected'):
        raise InventoryError('庫存資料已變更')
    st.session_state['initial_stock_write'] = ('create', None, row)
def update_inventory_movement(config, sync_id, row):
    st.session_state['initial_stock_write'] = ('update', sync_id, row)
def invalidate_inventory_caches():
    pass
def list_customer_inventory_records(config):
    reads.append('customer inventory')
    return []
def render_empty_state(message):
    st.info(message)
customer_display = SimpleNamespace(
    selectbox=lambda target, *args, **kwargs: target.selectbox(*args, **kwargs),
    frame=lambda frame: frame,
)
retain_inventory_widgets(st.session_state, selected_inventory_view(st.session_state))
""" + body)


def test_initial_stock_uses_registered_id_for_create_and_update():
    app = inventory_app().run()
    app.session_state["registered_powders"] = [{"colorpowder_id": "C2"}]
    app.text_input(key="ini_color").set_value("c2")
    app.number_input(key="ini_qty").set_value(12.5)
    next(button for button in app.button if button.label == "💾 儲存初始庫存").click().run()

    assert not app.exception
    action, sync_id, row = app.session_state["initial_stock_write"]
    assert (action, sync_id, row["色粉編號"], row["數量"]) == ("create", None, "C2", "12.5")

    app.session_state["movements"] = [{
        "類型": "初始", "色粉編號": "C2", "日期": "2026/11/30", "數量": "12.5",
        "單位": "g", "備註": "", "_sync_id": "c2-existing",
    }]
    app.text_input(key="ini_color").set_value("c 2")
    app.number_input(key="ini_qty").set_value(15.0)
    next(button for button in app.button if button.label == "💾 儲存初始庫存").click().run()

    assert not app.exception
    action, sync_id, row = app.session_state["initial_stock_write"]
    assert (action, sync_id, row["色粉編號"], row["數量"]) == ("update", "c2-existing", "C2", "15.0")


def test_initial_stock_rejects_missing_or_ambiguous_ids_preserving_the_form():
    app = inventory_app().run()
    app.session_state["registered_powders"] = [{"colorpowder_id": "C2"}, {"colorpowder_id": "c2"}]
    app.number_input(key="ini_qty").set_value(5.0)
    for entered, expected_message in (("MISSING", "找不到色粉編號"), ("c 2", "有多筆相似")):
        app.text_input(key="ini_color").set_value(entered)
        next(button for button in app.button if button.label == "💾 儲存初始庫存").click().run()
        assert not app.exception
        assert expected_message in app.error[0].value
        assert app.text_input(key="ini_color").value == entered
        assert app.number_input(key="ini_qty").value == 5.0
        assert "initial_stock_write" not in app.session_state

    app.text_input(key="ini_color").set_value("c2")
    next(button for button in app.button if button.label == "💾 儲存初始庫存").click().run()
    assert app.session_state["initial_stock_write"][2]["色粉編號"] == "c2"


def test_initial_stock_reports_repository_rejection_without_crashing():
    app = inventory_app().run()
    app.session_state["registered_powders"] = [{"colorpowder_id": "C2"}]
    app.session_state["inventory_save_rejected"] = True
    app.text_input(key="ini_color").set_value("c2")
    app.number_input(key="ini_qty").set_value(3.0)
    next(button for button in app.button if button.label == "💾 儲存初始庫存").click().run()

    assert not app.exception
    assert "庫存資料已變更" in app.error[0].value
    assert "initial_stock_write" not in app.session_state


def test_inventory_only_renders_and_loads_the_selected_view():
    app = inventory_app().run()
    assert not app.exception
    assert app.session_state["reads"] == ["movements"]
    assert {w.label for w in app.button} >= {"💾 儲存初始庫存"}
    assert app.radio(key="inventory_view").value == "initial"

    app.radio(key="inventory_view").set_value("query").run()
    assert not app.exception
    assert app.session_state["reads"] == ["recipes", "orders", "movements"]
    assert {w.label for w in app.button} == {"計算庫存"}

    app.radio(key="inventory_view").set_value("customer").run()
    assert not app.exception
    assert app.session_state["reads"] == ["customer inventory"]
    assert "✅ 新增" in {w.label for w in app.button}


def test_inventory_query_submits_all_conditions_from_the_enter_enabled_form():
    app = inventory_app().run()
    app.session_state["movements"] = [
        {"類型": "進貨", "色粉編號": code, "日期": "2026-01-01",
         "日期時間": "2026-01-01 12:00:00", "數量": quantity, "單位": "kg"}
        for code, quantity in [("4356", 46), ("4356A", 15)]
    ]
    app.radio(key="inventory_view").set_value("query").run()
    assert not app.exception
    form = next(block.proto.form for block in app.get("form")
                if block.proto.form.form_id == "stock_query_form")
    assert form.enter_to_submit
    powder = app.text_input(key="stock_powder").set_value("4356")
    match = app.selectbox(key="match_mode").set_value("精準匹配")
    submit, = app.button
    assert submit.proto.is_form_submitter
    assert powder.proto.form_id == match.proto.form_id == submit.proto.form_id == form.form_id
    assert not app.dataframe

    submit.click().run()
    assert not app.exception
    result = app.dataframe[0].value
    assert result["色粉編號"].tolist() == ["4356"]
    assert result["期末庫存"].tolist() == ["46 kg"]


def test_switching_inventory_views_retains_unsubmitted_inputs_and_refreshes_orders():
    app = inventory_app().run()
    app.text_input(key="ini_color").set_value("P123")
    app.number_input(key="ini_qty").set_value(25.0).run()
    app.radio(key="inventory_view").set_value("query").run()
    app.text_input(key="stock_powder").set_value("P123")
    app.selectbox(key="match_mode").set_value("精準匹配").run()

    app.radio(key="inventory_view").set_value("initial").run()
    assert not app.exception
    assert app.text_input(key="ini_color").value == "P123"
    assert app.number_input(key="ini_qty").value == 25.0
    app.session_state["stock_query_result"] = [{"舊結果": True}]
    app.session_state["orders"] = [{"生產單號": "A", "取消狀態": "已取消"}]
    app.radio(key="inventory_view").set_value("query").run()
    assert not app.exception
    assert app.session_state["reads"] == ["orders", "movements"]
    assert app.text_input(key="stock_powder").value == "P123"
    assert app.selectbox(key="match_mode").value == "精準匹配"
    assert "stock_query_result" not in app.session_state


def test_inventory_can_leave_a_view_when_order_refresh_fails():
    app = inventory_app().run()
    app.session_state["orders_unavailable"] = True
    app.radio(key="inventory_view").set_value("query").run()
    assert not app.exception and app.error
    assert app.session_state["reads"] == ["recipes", "orders"]
    assert not app.button
    app.radio(key="inventory_view").set_value("customer").run()
    assert not app.exception and not app.error
    assert app.session_state["reads"] == ["customer inventory"]


def test_inventory_audit_preserves_upload_and_unsaved_edits_across_views(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = inventory_app().run()
    app.radio(key="inventory_view").set_value("audit").run()
    upload = BytesIO(b"test upload")
    upload.name = "audit.csv"
    app.session_state["stock_audit_uploaded_file"] = upload
    app.session_state["stock_audit_result"] = pd.DataFrame([{
        "儲位": "A", "色粉編號": "P1", "狀態": "🔴 重盤", "備註": "", "已確認": False,
    }])

    def edit_once(frame, *args, **kwargs):
        return frame.assign(備註="待確認") if st.session_state.get("enter_note") else frame

    monkeypatch.setattr(st, "data_editor", edit_once)
    app.session_state["enter_note"] = True
    app.run()
    app.session_state["enter_note"] = False
    app.radio(key="inventory_view").set_value("initial").run()
    app.radio(key="inventory_view").set_value("audit").run()
    assert not app.exception
    assert app.session_state["stock_audit_editor_draft"][1]["備註"].tolist() == ["待確認"]
    assert any("audit.csv" in caption.value for caption in app.caption)

    app.button(key="stock_audit_clear_upload").click().run()
    assert "stock_audit_uploaded_file" not in app.session_state


def test_recalculated_inventory_audit_uses_a_fresh_editor_state():
    audit_source = APP_SOURCE[
        APP_SOURCE.index("# Tab 3：庫存盤點分析"):
        APP_SOURCE.index("# Tab 7：個別客戶庫存")
    ]

    assert 'st.session_state["stock_audit_editor_revision"] = (' in audit_source
    assert 'editor_revision = st.session_state.get("stock_audit_editor_revision", 0)' in audit_source
    assert 'key=f"stock_audit_editor_{editor_revision}"' in audit_source


def test_saving_initial_stock_invalidates_previous_audit_snapshot():
    initial_stock_source = APP_SOURCE[
        APP_SOURCE.index("# Tab 1：初始庫存設定"):
        APP_SOURCE.index("# Tab 2：庫存查詢")
    ]

    assert "invalidate_inventory_caches()" in initial_stock_source


def test_inventory_cache_invalidator_clears_every_derived_stock_view():
    import ast
    from types import SimpleNamespace
    from utils.production_inventory import RESULT_KEYS
    state = {key: ["stale"] for key in RESULT_KEYS}
    node = next(node for node in ast.parse(APP_SOURCE).body
                if isinstance(node, ast.FunctionDef) and node.name == "invalidate_inventory_caches")
    namespace = {"st": SimpleNamespace(session_state=state)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "inventory-invalidator", "exec"), namespace)
    namespace["invalidate_inventory_caches"]()
    assert all(key not in state for key in RESULT_KEYS)
    assert state["stock_need_reload"] is True
    assert state["stock_audit_editor_revision"] == 1


def test_all_app_inventory_writes_invalidate_derived_stock_views():
    assert APP_SOURCE.count("invalidate_inventory_caches()") >= 7


def test_saved_audit_confirmation_message_belongs_to_inventory_audit_tab():
    audit_source = APP_SOURCE[
        APP_SOURCE.index("# Tab 3：庫存盤點分析"):
        APP_SOURCE.index("# Tab 7：個別客戶庫存")
    ]

    assert 'st.session_state.pop("stock_audit_saved_message", None)' in audit_source


def test_carwash_movement_editor_only_shows_five_most_recent_records():
    editor_source = APP_SOURCE[
        APP_SOURCE.index('with edit_tab2:') : APP_SOURCE.index('\ndef parse_formula_root')
    ]

    assert '["紀錄日期排序", "sheet_idx"]' in editor_source
    assert "ascending=[False, False]" in editor_source
    assert ".head(5)" in editor_source
    assert "最近五筆" in editor_source


def test_carwash_movement_editor_can_archive_duplicate_records():
    editor_source = APP_SOURCE[
        APP_SOURCE.index('with edit_tab2:') : APP_SOURCE.index('\ndef parse_formula_root')
    ]

    assert "我確認這筆是重覆新增的資料" in editor_source
    assert "archive_carwash_inventory_movement(" in editor_source
    assert 'reason="使用者刪除重覆新增的出入庫資料"' in editor_source


def test_all_selection_controls_use_toggle_switches_instead_of_checkboxes():
    project_root = Path(__file__).parents[1]
    python_sources = [project_root / "app.py", *(project_root / "utils").glob("*.py")]

    checkbox_calls = [
        path.relative_to(project_root)
        for path in python_sources
        if "st.checkbox(" in path.read_text(encoding="utf-8")
    ]

    assert checkbox_calls == []


def test_purchase_search_hides_carwash_transfers_until_toggle_is_enabled():
    purchase_source = APP_SOURCE[
        APP_SOURCE.index('elif menu == "採購管理":'):
        APP_SOURCE.index('# ======== 庫存區分頁 =========')
    ]

    assert '"包含洗車廠轉入明細"' in purchase_source
    assert 'key="purchase_search_include_carwash_transfers"' in purchase_source
    assert "value=False" in purchase_source
    assert "if not include_carwash_transfers:" in purchase_source
    assert '.str.startswith("洗車廠出庫轉入")' in purchase_source
    assert "is_carwash_transfer_inventory_movement" not in APP_SOURCE


def test_purchase_edit_selector_excludes_reversed_records():
    purchase_source = APP_SOURCE[
        APP_SOURCE.index('elif menu == "採購管理":'):
        APP_SOURCE.index('# ======== 庫存區分頁 =========')
    ]
    edit_source = purchase_source.split("# ========== Tab 3：進貨編輯 / 沖銷 ==========", 1)[1]

    status_filter = edit_source.index('df_in_edit["沖銷狀態"]')
    selector = edit_source.index('key="purchase_edit_record"')
    assert status_filter < selector
    assert '!= "已沖銷"' in edit_source[status_filter:selector]
