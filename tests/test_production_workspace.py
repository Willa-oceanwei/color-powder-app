import ast
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.runtime.scriptrunner import ScriptRunnerEvent
from streamlit.testing.v1.local_script_runner import LocalScriptRunner

from utils.color_powder_repository import ColorPowderInput, create_color_powder
from utils.database import DatabaseConfig, connect_from_config, initialize_database
from utils.production_order_repository import create_production_order, list_production_orders
from utils.recipe_repository import create_recipe, set_recipe_active
from test_workspace_performance import queue_updates


def workspace_source():
    source = Path('app.py').read_text(encoding='utf-8')
    lines = source.splitlines()
    wanted = {
        'render_production_order_workspace', 'rerun_production_order_workspace', 'invalidate_inventory_caches',
        'clean_powder_id', 'fix_leading_zero', 'split_search_keywords', 'filter_df_by_keywords',
        'calculate_shipment_display', 'colorant_shipment_display_multiplier', 'fmt_num',
        'parse_pack_value', 'safe_float_convert', 'safe_int_convert', 'safe_str_convert',
        'safe_str', 'safe_float', 'calc_packs_total_kg', 'calculate_production_package_total_kg',
        'reset_production_order_draft_state', 'initialize_production_order_recipe_widgets',
        'clear_production_order_edit_state', 'begin_production_order_edit',
        'sync_selected_production_order_state', 'build_a5_production_order_download',
        'generate_production_order_print', 'generate_print_page_content',
        'generate_order_preview_text', 'generate_recipe_preview_text',
        'render_order_download_actions', 'render_big_label_editor', 'render_saved_label_section',
        'get_saved_label_order', 'build_big_label_rows', 'generate_big_label_html',
        'chunk_label_pages', 'format_label_ratio', 'to_roc_date',
        'render_empty_state', 'render_pagination_bar',
    }
    nodes = [n for n in ast.parse(source).body if
             isinstance(n, ast.FunctionDef) and n.name in wanted or
             isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and
             t.id == 'PRODUCTION_ORDER_EDIT_WIDGET_KEYS' for t in n.targets)]
    return '\n\n'.join('\n'.join(lines[min([n.lineno] + [d.lineno for d in getattr(n, 'decorator_list', [])])-1:n.end_lineno])
                        for n in nodes)


@pytest.fixture
def production_config(tmp_path):
    config = DatabaseConfig(backend='sqlite', path=tmp_path / 'production.db')
    initialize_database(config.path)
    for code in ('R001', 'R002'):
        create_recipe(config, {'配方編號': code, '顏色': 'Blue', '客戶名稱': 'Customer',
                               '色粉類別': '配方', '配方類別': '原始配方', '計量單位': '包'})
    create_production_order(config, {'生產單號': 'P001', '配方編號': 'R001',
                                    '生產日期': '2026-10-19', '建立時間': '2026-10-19 09:00:00', '客戶名稱': 'Customer',
                                    '顏色': 'Blue', '包裝重量1': '1', '包裝份數1': '2'})
    return config


def workspace_app(config, view="create"):
    root = str(Path.cwd())
    app = AppTest.from_string(f'''import sys, time, json, re, logging, ast, concurrent.futures
sys.path.insert(0, {root!r})
from pathlib import Path
from datetime import datetime, timedelta
import html as html_escape
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from utils.database import DatabaseConfig
from utils.production_order_repository import *
from utils.recipe_repository import *
from utils.inventory_repository import list_inventory_movements
from utils.outsourcing_repository import *
from utils.big_label_repository import *
from utils.small_label_print import generate_small_label_html
from utils.customer_display import CustomerDisplay
from utils.paper_preview import build_paper_preview, paper_preview_height
from utils.list_ui import render_selection_table as original_selection, render_compact_pagination
from utils.read_cache import invalidate_read_cache
from utils.production_navigation import PRODUCTION_VIEW_KEY, PRODUCTION_VIEWS, retain_production_widgets
DATABASE_CONFIG = DatabaseConfig(backend='sqlite', path=Path({str(config.path)!r}))
customer_display = CustomerDisplay(DATABASE_CONFIG)
log_performance = lambda *a, **kw: None
{workspace_source()}
original_outsourcing = list_outsourcing_orders
def list_outsourcing_orders(*a, **kw):
    st.session_state.qa_outsourcing_reads = st.session_state.get('qa_outsourcing_reads', 0) + 1
    return original_outsourcing(*a, **kw)
def render_selection_table(frame, records, **kwargs):
    st.dataframe(frame)
    if kwargs['key'].startswith('production_manage'):
        manual_id = st.session_state.get('qa_selected_manage_id')
        if manual_id:
            return next((record for record in records if record['生產單號'] == manual_id), None)
        return records[0] if records and not st.session_state.get('qa_drop_manage_selection') else None
    if kwargs['key'] == 'production_history' and not st.session_state.get('qa_drop_selection'):
        return records[0] if records else None
    return None
st.session_state.qa_main_runs = st.session_state.get('qa_main_runs', 0) + 1
st.caption(f"Main runs: {{st.session_state.qa_main_runs}}")
st.session_state.setdefault('last_search_tab3_done', True)
render_production_order_workspace()
''')
    app.session_state['production_order_view'] = view
    return app


def test_verified_historical_preview_is_display_only(production_config):
    evidence = {
        "order": {"生產單號": "P001", "配方編號": "R001", "顏色": "Historical"},
        "recipe": {"配方編號": "R001", "色粉編號1": "ARCHIVED-POWDER", "色粉重量1": "1"},
        "additional_recipes": [],
        "source": "歷史版本 2026-10-19 09:00",
    }
    with connect_from_config(production_config) as conn:
        conn.execute("UPDATE production_orders SET recipe_snapshot_json=NULL WHERE production_order_id='P001'")
        conn.execute(
            "UPDATE production_order_history_previews SET evidence_json=? WHERE production_order_id='P001'",
            (json.dumps(evidence),),
        )
    app = workspace_app(production_config, "manage").run(timeout=30)
    assert not app.exception
    assert any(evidence["source"] in item.value for item in app.caption)
    documents = [item.proto.srcdoc for item in app.get("iframe")]
    archive = next(document for document in documents if "ARCHIVED-POWDER" in document)
    assert "歷史查閱副本" in archive
    assert 'id="production-history-paper"' in archive
    assert "width: 210mm;" in archive and "min-height: 148mm;" in archive
    assert "background: #fff;" in archive and "color-scheme: light;" in archive
    assert "window.print" not in archive
    saved = list_production_orders(production_config, include_recipe_snapshot=True)[0]
    assert saved["顏色"] == "Blue"
    assert not saved["_recipe_snapshot_json"]


@pytest.mark.parametrize("view", ["manage", "history"])
def test_legacy_colorant_quantities_in_production_tables(production_config, view):
    for recipe_id in ("LEGACY-M", "ARCHIVED-M"):
        create_recipe(production_config, {
            "配方編號": recipe_id, "色粉類別": "色母", "計量單位": "kg",
        })
    cases = (
        ("LEGACY", "LEGACY-M", "KG", "", "100K*1"),
        ("ACTUAL", "LEGACY-M", "kg", "實際公斤（1 = 1kg）", "1kg*1"),
        ("ARCHIVED", "ARCHIVED-M", "", "", "100K*1"),
    )
    for order_id, recipe_id, unit, mode, _ in cases:
        create_production_order(production_config, {
            "生產單號": order_id, "配方編號": recipe_id, "計量單位": unit,
            "包裝重量1": "1", "包裝份數1": "1", "出貨數量顯示方式": mode,
        })
    set_recipe_active(production_config, "LEGACY-M", active=False, reason="Archived")
    with connect_from_config(production_config) as conn:
        conn.execute("UPDATE production_orders SET recipe_snapshot_json=NULL WHERE production_order_id<>'P001'")
        conn.execute("UPDATE production_orders SET recipe_id=NULL WHERE production_order_id='LEGACY'")
        conn.execute("DELETE FROM production_order_history_previews WHERE production_order_id IN ('LEGACY', 'ACTUAL')")
        conn.execute("UPDATE recipes SET powder_category='配方' WHERE recipe_id='ARCHIVED-M'")

    app = workspace_app(production_config, view).run(timeout=30)
    assert not app.exception
    table = next(frame.value for frame in app.dataframe if "出貨數量" in frame.value.columns)
    quantities = table.set_index("生產單號")["出貨數量"]
    for order_id, _, _, _, expected in cases:
        assert quantities[order_id] == expected
    assert quantities["P001"] == "25K*2"


def test_saving_actual_kg_edit_updates_preview(production_config):
    create_color_powder(production_config, ColorPowderInput("900"))
    create_recipe(production_config, {
        "配方編號": "R003", "顏色": "Black", "色粉類別": "色母", "配方類別": "原始配方",
        "計量單位": "kg", "淨重": "100000", "色粉編號1": "900", "色粉重量1": "1000",
    })
    create_production_order(production_config, {
        "生產單號": "P003", "配方編號": "R003", "顏色": "Black", "色粉類別": "色母",
        "生產日期": "2026-10-20", "包裝重量1": "2", "包裝份數1": "1",
    })
    app = workspace_app(production_config, "manage")
    app.session_state["qa_selected_manage_id"] = "P003"
    app.run(timeout=30)
    assert any("200K × 1" in item.proto.srcdoc for item in app.get("iframe"))

    app.button(key="edit_order_btn_tab3").click().run()
    app.toggle(key="edit_colorant_quantity_mode_tab3").set_value(True).run()
    app.button(key="save_edit_button_tab3").click().run()

    assert not app.exception
    saved = next(order for order in list_production_orders(production_config) if order["生產單號"] == "P003")
    assert saved["出貨數量顯示方式"] == "實際公斤（1 = 1kg）"
    preview = next(item.proto.srcdoc for item in app.get("iframe") if "2K × 1" in item.proto.srcdoc)
    assert "200K × 1" not in preview
    assert "2000" in preview


def test_number_search_previews_first_order_then_allows_manual_selection(production_config):
    create_production_order(production_config, {
        "生產單號": "P002", "配方編號": "R001", "生產日期": "2026-10-20",
        "建立時間": "2026-10-20 12:00:00", "顏色": "Blue", "客戶名稱": "Customer",
        "包裝重量1": "1", "包裝份數1": "2",
    })
    app = workspace_app(production_config, "manage")
    app.session_state["qa_drop_manage_selection"] = True
    app.run(timeout=30)

    form = next(block.proto.form for block in app.get("form")
                if block.proto.form.form_id == "production_manage_search")
    assert form.enter_to_submit
    assert app.text_input(key="search_order_input_tab3").proto.form_id == form.form_id
    assert next(button for button in app.button if button.label == "🔍 搜尋").proto.form_id == form.form_id

    app.text_input(key="search_order_input_tab3").set_value("Blue")
    next(button for button in app.button if button.label == "🔍 搜尋").click().run()
    assert not any("預設預覽" in caption.value for caption in app.caption)

    app.text_input(key="search_order_input_tab3").set_value("R001")
    next(button for button in app.button if button.label == "🔍 搜尋").click().run()
    assert not app.exception
    assert app.session_state["selected_order_no_tab3"] == "P002"
    assert any("預設預覽 · P002" in caption.value for caption in app.caption)
    assert app.button(key="edit_order_btn_tab3")

    app.session_state["qa_selected_manage_id"] = "P001"
    app.run()
    assert app.session_state["selected_order_no_tab3"] == "P001"
    assert any("已選取 · P001" in caption.value for caption in app.caption)

    app.session_state["qa_selected_manage_id"] = None
    app.text_input(key="search_order_input_tab3").set_value("P001")
    next(button for button in app.button if button.label == "🔍 搜尋").click().run()
    assert not app.exception
    assert app.session_state["selected_order_no_tab3"] == "P001"
    assert any("預設預覽 · P001" in caption.value for caption in app.caption)


def test_saving_edit_refreshes_records_without_restarting_main_app(production_config, monkeypatch):
    queued = queue_updates(monkeypatch, [('edit_order_btn_tab3', True),
                                         ('edit_color_tab3', 'Changed'),
                                         ('save_edit_button_tab3', True)])
    app = workspace_app(production_config, "manage").run(timeout=30)
    assert not app.exception
    assert len(queued) == 3 and app.session_state['qa_main_runs'] == 1
    assert list_production_orders(production_config)[0]['顏色'] == 'Changed'
    assert app.session_state['df_order'].iloc[0]['顏色'] == 'Changed'
    assert not app.session_state['show_edit_panel']
    assert 'qa_outsourcing_reads' not in app.session_state
    assert any('Changed' in str(table.value) for table in app.dataframe)
    # Model a dataframe reset after the saved row's display data changes.
    restored = workspace_app(production_config, "manage")
    restored.session_state['qa_drop_manage_selection'] = True
    restored.session_state['production_manage_saved_order_id'] = 'P001'
    restored.run(timeout=30)
    assert not restored.exception
    assert restored.button(key='edit_order_btn_tab3')
    assert restored.session_state['production_manage_saved_order_id'] == 'P001'


@pytest.mark.parametrize('label_kind', ['大標籤', '小標籤'])
def test_saved_label_panel_survives_lost_table_selection(production_config, label_kind):
    app = workspace_app(production_config, "history").run(timeout=30)
    assert not app.exception
    app.button(key='open_labels_tab2_P001').click().run()
    assert not app.exception
    if label_kind == '小標籤':
        app.radio(key='tab2_label_kind_P001').set_value(label_kind).run()
    prefix = 'tab2_small' if label_kind == '小標籤' else 'tab2'
    app.button(key=f'FormSubmitter:{prefix}_label_form_P001-儲存並更新標籤').click().run()
    assert not app.exception
    assert app.session_state['history_labels_pinned_order_id'] == 'P001'
    app.session_state['qa_drop_selection'] = True
    app.run()
    assert not app.exception
    download = next(item for item in app.get('download_button') if item.proto.label == '下載列印檔')
    assert not download.proto.disabled
    assert app.session_state['history_labels_open_P001']
    app.button(key='open_labels_tab2_P001').click().run()
    assert not app.exception
    assert 'history_labels_pinned_order_id' not in app.session_state


@pytest.mark.parametrize('saved', [False, True])
def test_clear_creation_draft_preserves_saved_orders(production_config, saved):
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key='search_text_tab1').set_value('R002').run()
    if any(b.key == 'recipe_code_review_keep' for b in app.button):
        app.button(key='recipe_code_review_keep').click().run()
    assert not app.exception and app.session_state['show_confirm_panel']
    app.session_state['form_weight1_tab1'] = '25'
    app.session_state['form_count1_tab1'] = '8'
    app.session_state['form_remark_tab1'] = 'Previous draft'
    app.session_state['new_order_saved'] = saved
    app.session_state['downloaded_html_tab1'] = saved
    app.session_state['saved_label_snapshot'] = {'old': True}
    app.session_state['merge_decision_R002_sameday'] = 'merge'
    before = list_production_orders(production_config)
    previous_form_revision = app.session_state['production_package_form_revision']
    app.button(key='clear_production_draft_tab1').click().run()
    assert not app.exception
    assert any('已清空生產單草稿' in toast.value for toast in app.get('toast'))
    assert app.session_state['production_package_form_revision'] == previous_form_revision + 1
    assert app.text_input(key='search_text_tab1_1').value == ''
    assert app.selectbox(key='search_add_form_selected_recipe_tab1_1').value == '請選擇'
    assert not app.session_state['show_confirm_panel']
    assert not app.session_state['new_order_saved']
    assert not app.session_state['downloaded_html_tab1']
    assert 'saved_label_snapshot' not in app.session_state
    assert 'merge_decision_R002_sameday' not in app.session_state
    assert not any(b.label == '💾 僅儲存生產單' for b in app.button)
    assert list_production_orders(production_config) == before
    app.text_input(key='search_text_tab1_1').set_value('R002').run()
    if any(b.key == 'recipe_code_review_keep' for b in app.button):
        app.button(key='recipe_code_review_keep').click().run()
    assert not app.exception and app.session_state['show_confirm_panel']
    assert app.text_input(key='form_weight1_tab1').value == ''
    assert app.text_input(key='form_count1_tab1').value == ''
    assert app.text_area(key='form_remark_tab1').value == ''


def test_short_exact_recipe_search_prefers_full_id_and_keeps_draft_inputs(production_config):
    for code in ('917', '0917', '1917', '917A'):
        create_recipe(production_config, {'配方編號': code, '顏色': '螢光黃', '客戶名稱': 'Customer',
                                         '色粉類別': '配方', '配方類別': '原始配方', '計量單位': 'kg'})
    before = list_production_orders(production_config)
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key='search_text_tab1').set_value('917').run()
    assert not app.exception and app.session_state['show_confirm_panel']
    assert app.session_state['new_order']['配方編號'] == '917'
    app.text_input(key='form_weight1_tab1').set_value('25').run()
    assert not app.exception
    assert app.text_input(key='form_weight1_tab1').value == '25'
    assert app.session_state['new_order']['配方編號'] == '917'
    assert app.session_state['recipe_row_cache']['配方編號'] == '917'
    app.text_input(key='search_text_tab1').set_value('0917').run()
    assert not app.exception and app.session_state['show_confirm_panel']
    assert app.session_state['new_order']['配方編號'] == '0917'
    assert app.session_state['recipe_row_cache']['配方編號'] == '0917'
    assert list_production_orders(production_config) == before


def test_empty_recipe_database_keeps_the_production_workspace_usable(tmp_path):
    config = DatabaseConfig(backend="sqlite", path=tmp_path / "empty-production.db")
    initialize_database(config.path)
    app = workspace_app(config).run(timeout=30)
    assert not app.exception and not app.error
    app.text_input(key="search_text_tab1").set_value("MISSING").run()
    assert not app.exception and not app.error
    app.radio(key="production_order_view").set_value("history").run()
    assert not app.exception and not app.error


def test_opening_new_order_defers_history_until_switching_views(production_config, monkeypatch):
    from utils import production_order_repository

    original = production_order_repository.list_production_orders
    reads = []

    def read_orders(config, **options):
        reads.append(options)
        return original(config, **options)

    monkeypatch.setattr(production_order_repository, "list_production_orders", read_orders)
    app = workspace_app(production_config).run(timeout=30)
    assert not app.exception
    assert reads == []

    app.radio(key="production_order_view").set_value("history").run()
    assert not app.exception and not app.error
    assert reads == [{"include_cancelled": True, "include_recipe_snapshot": True}]
    assert app.session_state.df_order.loc[0, "生產單號"] == "P001"
    assert app.session_state.df_order.loc[0, "_recipe_snapshot_json"]


def test_package_edits_keep_the_draft_layout_and_inputs(production_config, monkeypatch):
    from utils import production_order_repository

    read_orders = production_order_repository.list_production_orders
    snapshot_reads = []

    def track_snapshot_reads(config, **options):
        if options.get("include_recipe_snapshot"):
            snapshot_reads.append(True)
        return read_orders(config, **options)

    monkeypatch.setattr(production_order_repository, "list_production_orders", track_snapshot_reads)
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key="search_text_tab1").set_value("R002").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()

    def details_heading_index():
        return next(i for i, item in enumerate(app.markdown) if "新增生產單詳情填寫" in item.value)

    heading_index = details_heading_index()
    before = list_production_orders(production_config)
    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_input(key="form_count1_tab1").set_value("8")
    next(button for button in app.button if button.label == "暫存包裝").click().run()
    assert list_production_orders(production_config) == before
    assert details_heading_index() == heading_index
    app.text_input(key="form_weight1_tab1").set_value("20")
    remark = app.text_area(key="form_remark_tab1").set_value("Typed immediately before save")
    submit = next(button for button in app.button if button.label == "💾 僅儲存生產單")
    assert remark.proto.form_id == app.text_input(key="form_weight1_tab1").proto.form_id == submit.proto.form_id
    assert submit.proto.form_id
    reads_before_save = len(snapshot_reads)
    submit.click().run()

    assert not app.exception
    assert len(snapshot_reads) == reads_before_save
    assert app.text_input(key="form_weight1_tab1").value == "20"
    assert app.text_input(key="form_count1_tab1").value == "8"
    saved = next(row for row in list_production_orders(production_config) if row["配方編號"] == "R002")
    assert (saved["包裝重量1"], saved["包裝份數1"]) == ("20", "8")
    assert saved["備註"] == "Typed immediately before save"
    order_no = saved["生產單號"]
    app.run()
    assert not app.exception
    assert app.session_state["new_order"]["包裝重量1"] == "20"
    assert app.session_state["new_order"]["備註"] == saved["備註"]
    assert any(f"生產單 {order_no} 已儲存" in item.value for item in app.success)
    app.radio(key="production_order_view").set_value("history").run()
    assert not app.exception
    assert len(snapshot_reads) == reads_before_save + 1
    assert order_no in app.dataframe[0].value["生產單號"].tolist()


def test_add_again_keeps_the_open_draft_when_another_order_takes_the_next_number(production_config):
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key="search_text_tab1").set_value("R002").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()
    assert not app.exception
    draft_no = app.session_state["new_order"]["生產單號"]
    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_input(key="form_count1_tab1").set_value("8")
    next(button for button in app.button if button.label == "暫存包裝").click().run()
    revision = app.session_state["production_package_form_revision"]
    create_production_order(production_config, {
        "生產單號": draft_no, "配方編號": "R001", "包裝重量1": "1", "包裝份數1": "1",
    })
    app.button(key="search_add_btn_tab1").click().run()
    assert not app.exception
    assert app.session_state["production_package_form_revision"] == revision
    assert app.text_input(key="form_weight1_tab1").value == "25"
    assert app.text_input(key="form_count1_tab1").value == "8"
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception
    assert app.session_state["new_order_saved"]
    assert app.session_state["new_order"]["生產單號"] != draft_no
    before = list_production_orders(production_config)
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception
    assert list_production_orders(production_config) == before
    app.button(key="search_add_btn_tab1").click().run()
    assert not app.exception
    assert not app.session_state["new_order_saved"]
    assert app.text_input(key="form_weight1_tab1").value == ""


def test_save_failure_keeps_fields_and_allows_retry(production_config, monkeypatch):
    from utils import production_order_repository

    actual_create = production_order_repository.create_production_order
    attempts = []

    def fail_first_save(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise production_order_repository.ProductionOrderError("測試寫入失敗")
        return actual_create(*args, **kwargs)

    monkeypatch.setattr(production_order_repository, "create_production_order", fail_first_save)
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key="search_text_tab1").set_value("R002").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()
    app.text_area(key="form_remark_tab1").set_value("Retained note")
    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_input(key="form_count1_tab1").set_value("8")
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception
    assert any("測試寫入失敗" in item.value for item in app.error)
    assert not app.session_state["new_order_saved"]
    assert app.text_input(key="form_weight1_tab1").value == "25"
    assert app.text_input(key="form_count1_tab1").value == "8"
    assert app.text_area(key="form_remark_tab1").value == "Retained note"
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception
    assert app.session_state["new_order_saved"]
    saved = [row for row in list_production_orders(production_config) if row["配方編號"] == "R002"]
    assert len(saved) == 1 and saved[0]["備註"] == "Retained note"


def test_switching_production_views_keeps_draft_and_renders_only_the_active_panel(production_config):
    before = list_production_orders(production_config)
    app = workspace_app(production_config).run(timeout=30)
    assert not app.dataframe
    app.text_input(key="search_text_tab1").set_value("R002").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()
    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_area(key="form_remark_tab1").set_value("Draft note")
    next(button for button in app.button if button.label == "暫存包裝").click().run()

    app.radio(key="production_order_view").set_value("history").run()
    assert not app.exception and len(app.dataframe) == 1
    assert not any(widget.key == "search_text_tab1" for widget in app.text_input)
    assert not any(widget.label == "🔍 搜尋" for widget in app.button)
    app.text_input(key="search_order_input_tab2").set_value("P001").run()

    app.radio(key="production_order_view").set_value("create").run()
    assert not app.exception
    assert app.text_input(key="form_weight1_tab1").value == "25"
    assert app.text_area(key="form_remark_tab1").value == "Draft note"
    assert not app.dataframe
    app.radio(key="production_order_view").set_value("history").run()
    assert app.text_input(key="search_order_input_tab2").value == "P001"
    assert list_production_orders(production_config) == before

    app.radio(key="production_order_view").set_value("create").run()
    app.text_input(key="form_count1_tab1").set_value("2")
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception
    created = next(row for row in list_production_orders(production_config) if row["配方編號"] == "R002")
    assert created["包裝重量1"] == "25" and created["包裝份數1"] == "2"
    assert created["備註"] == "Draft note"



@pytest.mark.parametrize("category, expected_kind", [
    ("色粉", "小標籤"),
    ("添加劑", "小標籤"),
    ("色母", "大標籤"),
    ("配方", "小標籤"),
    ("其他", "大標籤"),
])
def test_new_production_label_defaults_to_recipe_category(production_config, category, expected_kind):
    create_recipe(production_config, {
        "配方編號": "R003", "顏色": "Blue", "客戶名稱": "Customer",
        "色粉類別": category, "配方類別": "原始配方", "計量單位": "包",
    })
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key="search_text_tab1").set_value("R003").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()
    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_input(key="form_count1_tab1").set_value("2")
    next(button for button in app.button if button.label == "💾 僅儲存生產單").click().run()
    assert not app.exception

    order_no = app.session_state["saved_label_snapshot"]["order"]["生產單號"]
    app.toggle(key=f"show_big_label_{order_no}").set_value(True).run()
    assert not app.exception
    label_key = f"tab1_label_kind_{order_no}"
    assert app.radio(key=label_key).value == expected_kind

    manual_kind = "大標籤" if expected_kind == "小標籤" else "小標籤"
    app.radio(key=label_key).set_value(manual_kind).run()
    app.run()
    assert not app.exception
    assert app.radio(key=label_key).value == manual_kind


@pytest.mark.parametrize("save_label", ["💾 僅儲存生產單", "✅ 儲存並轉代工管理"])
def test_production_save_toasts_for_missing_package_fields(production_config, save_label):
    from utils.outsourcing_repository import list_outsourcing_orders

    create_recipe(production_config, {"配方編號": "MB100", "顏色": "Black", "色粉類別": "色母",
                                      "配方類別": "原始配方", "計量單位": "kg"})
    before_orders = list_production_orders(production_config)
    before_outsourcing = list_outsourcing_orders(production_config)
    app = workspace_app(production_config).run(timeout=30)
    app.text_input(key="search_text_tab1").set_value("MB100").run()
    if any(button.key == "recipe_code_review_keep" for button in app.button):
        app.button(key="recipe_code_review_keep").click().run()
    assert not app.exception and app.session_state["show_confirm_panel"]

    next(button for button in app.button if button.label == save_label).click().run()
    assert not app.exception
    assert any("至少填寫一組包裝重量和份數" in toast.value for toast in app.get("toast"))

    app.text_input(key="form_weight1_tab1").set_value("25")
    app.text_input(key="form_count1_tab1").set_value("2")
    app.text_input(key="form_weight2_tab1").set_value("10")
    app.text_input(key="form_count3_tab1").set_value("3")
    next(button for button in app.button if button.label == save_label).click().run()
    assert not app.exception
    assert any("第 2 組包裝缺少份數" in toast.value and "第 3 組包裝缺少重量" in toast.value
               for toast in app.get("toast"))
    assert app.text_input(key="form_weight2_tab1").value == "10"
    assert app.text_input(key="form_count3_tab1").value == "3"
    assert list_production_orders(production_config) == before_orders
    assert list_outsourcing_orders(production_config) == before_outsourcing


def test_manual_recipe_selection_opens_creation_without_another_add_click(production_config, monkeypatch):
    from utils import inventory_repository

    original_read = inventory_repository.list_inventory_movements
    reads = []

    def count_inventory_read(*args, **kwargs):
        reads.append(True)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(inventory_repository, "list_inventory_movements", count_inventory_read)
    for code in ('917', '917A'):
        create_recipe(production_config, {'配方編號': code, '顏色': '螢光黃', '客戶名稱': 'Customer',
                                         '色粉類別': '配方', '配方類別': '原始配方', '計量單位': 'kg'})
    before = list_production_orders(production_config)
    app = workspace_app(production_config).run(timeout=30)
    assert not app.exception and not reads
    app.text_input(key='search_text_tab1').set_value('螢光黃').run()
    assert not reads
    picker = app.selectbox(key='search_add_form_selected_recipe_tab1')
    label = next(option for option in picker.options if option.startswith('917 |'))
    picker.set_value(label).run()
    assert not app.exception and app.session_state['show_confirm_panel']
    assert app.session_state['new_order']['配方編號'] == '917'
    app.text_input(key='form_weight1_tab1').set_value('25').run()
    picker = app.selectbox(key='search_add_form_selected_recipe_tab1')
    label = next(option for option in picker.options if option.startswith('917A |'))
    picker.set_value(label).run()
    assert not app.exception and app.session_state['show_confirm_panel']
    assert app.session_state['new_order']['配方編號'] == '917A'
    assert app.text_input(key='form_weight1_tab1').value == ''
    assert len(reads) == 1
    assert list_production_orders(production_config) == before


def test_history_label_editor_and_workspace_have_one_render_owner(production_config, monkeypatch):
    original_init = LocalScriptRunner.__init__
    fragment_counts = []

    def initialize_runner(runner, *args, **kwargs):
        original_init(runner, *args, **kwargs)

        def collect_fragments(sender, event, **kwargs):
            if event == ScriptRunnerEvent.SCRIPT_STOPPED_WITH_SUCCESS:
                fragment_counts.append(len(runner._fragment_storage._fragments))

        runner.on_event.connect(collect_fragments, weak=False)

    monkeypatch.setattr(LocalScriptRunner, '__init__', initialize_runner)
    app = workspace_app(production_config, "history")
    app.session_state['history_labels_open_P001'] = True
    app.run(timeout=30)
    assert not app.exception
    assert fragment_counts == [1]
    assert any(button.label == '儲存並更新標籤' for button in app.button)
    assert any(item.proto.label == '下載列印檔' for item in app.get('download_button'))


@pytest.mark.parametrize("label_kind", ["大標籤", "小標籤"])
def test_first_label_save_survives_selection_reset(production_config, label_kind):
    app = workspace_app(production_config, "history").run(timeout=30)
    app.button(key="open_labels_tab2_P001").click().run()
    app.session_state["qa_drop_selection"] = True
    app.run()
    assert not app.exception
    if label_kind == "小標籤":
        app.radio(key="tab2_label_kind_P001").set_value(label_kind).run()
    prefix = "tab2_small" if label_kind == "小標籤" else "tab2"
    app.session_state[f"{prefix}_big_label_editor_P001"] = {
        "edited_rows": {0: {"品名": "First click", "列印張數": 3}},
        "added_rows": [], "deleted_rows": [],
    }
    app.button(key=f"FormSubmitter:{prefix}_label_form_P001-儲存並更新標籤").click().run()
    assert not app.exception
    assert app.session_state["history_labels_pinned_order_id"] == "P001"
    assert len(app.session_state[f"{prefix}_big_label_confirmed_P001"]) == 3
    assert b"First click" in app.session_state[f"{prefix}_label_render_P001"][1]
    download = next(item for item in app.get("download_button") if item.proto.label == "下載列印檔")
    assert not download.proto.disabled


def test_order_preview_can_open_label_editor(production_config):
    app = workspace_app(production_config, "manage").run(timeout=30)
    label_toggle = app.toggle(key="show_labels_tab3_P001")
    a5_download = next(item for item in app.get("download_button")
                       if item.proto.id.endswith("-download_a5_tab3_P001"))
    assert any(
        any(label_toggle in list(column) for column in row.children.values())
        and any(a5_download in list(column) and label_toggle not in list(column)
                for column in row.children.values())
        for row in app.get("horizontal")
    )
    label_toggle.set_value(True).run()
    assert not app.exception
    assert app.radio(key="tab3_label_kind_P001").value == "大標籤"
    assert app.button(key="FormSubmitter:tab3_label_form_P001-儲存並更新標籤")


def test_cancelling_order_invalidates_inventory_query_and_usage(production_config):
    from utils.production_order_repository import list_production_orders
    app = workspace_app(production_config, "manage").run(timeout=30)
    for key in ("stock_query_result", "stock_audit_result", "master_stock_query_result", "rank_result", "tab4_usage_result"):
        app.session_state[key] = ["stale cancelled-order usage"]
    app.button(key="toggle_order_cancel_btn_tab3").click().run()
    app.text_input(key="cancel_order_reason_P001").set_value("取消測試")
    app.button(key="confirm_order_lifecycle_P001").click().run()
    assert not app.exception
    assert list_production_orders(production_config) == []
    assert list_production_orders(production_config, include_cancelled=True)[0]["取消狀態"] == "已取消"
    for key in ("stock_query_result", "stock_audit_result", "master_stock_query_result", "rank_result", "tab4_usage_result"):
        assert key not in app.session_state
