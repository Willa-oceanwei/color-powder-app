# ===== app.py =====
import logging
import time
import csv

APP_RUN_STARTED_AT = time.perf_counter()

import streamlit as st
import streamlit.components.v1 as components
import gspread
from google.oauth2.service_account import Credentials
import pandas as pd
import json
import re
import unicodedata
import uuid
import html as html_escape
from pathlib import Path        
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import concurrent.futures
from utils import database as database_utils
from utils.customer_display import CustomerDisplay
from utils.read_cache import invalidate_read_cache
from utils.navigation_data import warm_navigation_reads
from utils.production_navigation import PRODUCTION_VIEW_KEY, PRODUCTION_VIEWS, retain_production_widgets
from utils.inventory_navigation import (
    CUSTOMER_STOCK_INPUTS, INVENTORY_VIEW_KEY, INVENTORY_VIEWS, MOVEMENT_VIEWS, ORDER_VIEWS,
    RECIPE_VIEWS, remember_audit_upload, retain_inventory_widgets, selected_inventory_view,
)
from utils.list_ui import render_selection_table
from utils.number_format import format_optional_decimals
from utils.big_label_repository import (
    BIG_LABEL_EDITOR_COLUMNS, build_big_label_editor_defaults,
    normalize_big_label_editor_rows, remember_big_label_rows, expand_big_label_editor_rows, format_label_ratio_value,
)
from utils.shipment_ui import SHIPMENT_BROWSER_CONTROLS, render_shipment_management
from utils.sales_return_ui import render_sales_returns
from utils.scheduled_quote_ui import render_scheduled_quotes
from utils.carwash_inventory_ui import show_carwash_save_notice
from utils.product_ui import render_product_management
from utils.receivable_ui import render_receivable_statement
from utils.paper_preview import build_paper_preview, paper_preview_height
from utils.small_label_print import generate_small_label_html
from utils.inventory_audit import (
    duplicate_initial_inventory_sync_ids,
    latest_initial_inventory_record,
    recent_confirmed_audit_keys,
)
from utils.database import (
    SCHEMA_VERSION,
    DatabaseStartupError,
    database_config_from_secrets,
    format_database_startup_diagnostics,
    initialize_database_with_health,
    log_database_startup_diagnostics,
    secret_presence_from_secrets,
)
from utils.sheet_import import (
    ImportAbortedError,
    SHEET_KEY_COLUMNS,
    import_sheet_values,
    missing_inventory_sync_id_updates,
    missing_outsourcing_sync_id_updates,
    read_worksheet_values_with_retry,
)
from utils.color_powder_repository import (
    COLOR_POWDER_CATEGORIES,
    ColorPowderAlreadyExists,
    ColorPowderError,
    ColorPowderInput,
    create_color_powder,
    list_color_powders,
    set_color_powder_active,
    update_color_powder,
)
from utils.sheet_export import sync_color_powder_outbox
from utils.sheet_export import (
    sync_inventory_outbox,
    sync_customer_outbox,
    sync_customer_inventory_outbox,
    sync_carwash_inventory_outbox,
    sync_trial_outbox,
    sync_outsourcing_delivery_outbox,
    sync_outsourcing_order_outbox,
    sync_outsourcing_return_outbox,
    sync_pantone_outbox,
    sync_sample_outbox,
    sync_production_order_outbox,
    sync_recipe_outbox,
    sync_supplier_outbox,
)
from utils.supplier_repository import (
    SupplierAlreadyExists,
    SupplierError,
    SupplierInput,
    create_supplier,
    list_suppliers,
    set_supplier_active,
    update_supplier,
)
from utils.customer_repository import (
    CustomerAlreadyExists,
    CustomerError,
    CustomerInput,
    customer_display_name,
    create_customer,
    list_customers,
    set_customer_active,
    update_customer,
)
from utils.pantone_repository import (
    PantoneError,
    create_pantone_record,
    list_pantone_records,
)
from utils.sample_repository import SampleError, archive_sample_record, list_sample_records, save_sample_record
from utils.customer_inventory_repository import (
    CustomerInventoryError,
    archive_customer_inventory_record,
    find_matching_customer_inventory,
    list_customer_inventory_records,
    merge_customer_inventory_record,
    quantity_in_kg,
    save_customer_inventory_record,
)
from utils.carwash_inventory_repository import (
    CarwashInventoryError,
    archive_carwash_inventory_movement,
    list_carwash_inventory_movements,
    save_carwash_inventory_movement,
)
from utils.trial_repository import (
    TrialError,
    archive_trial_record,
    create_trial_record,
    get_trial_settings,
    list_trial_records,
    mark_trial_purchased,
    restore_trial_record,
    save_trial_settings,
)
from utils.recipe_page_data import (
    recipe_is_inactive,
    invalidate_recipe_powders, load_recipe_powders, recipe_powder_dataframe,
    remember_recipe_powders, recipe_preview_labels, begin_recipe_preview_edit,
)
from utils.recipe_repository import (
    RecipeAlreadyExists,
    RecipeError,
    create_recipe,
    find_recipes_using_color_powder,
    list_recipes,
    normalize_color_powder_id,
    replace_color_powder_in_recipes,
    set_recipe_active,
    update_recipe,
)
from utils.inventory_repository import (
    InventoryError,
    create_inventory_movement,
    list_inventory_movements,
    reverse_inventory_movement,
    update_inventory_movement,
)
from utils.production_order_repository import (
    create_production_order,
    merge_production_order_packages,
    ProductionOrderError,
    list_production_orders,
    set_production_order_cancelled,
    update_production_order,
)
from utils.outsourcing_repository import (
    OutsourcingError,
    add_outsourcing_delivery,
    add_outsourcing_return,
    archive_outsourcing_order,
    correct_outsourcing_return,
    create_outsourcing_order,
    deactivate_outsourcing_order,
    has_pending_outsourcing_return,
    is_outsourcing_order_completed,
    list_outsourcing_events,
    list_outsourcing_orders,
    restore_outsourcing_order,
    update_outsourcing_order,
)
from utils.conflict_repository import (
    ConflictError,
    list_sync_conflicts,
    reopen_sync_conflict,
    resolve_sync_conflict,
)
from utils.salary_ui import render_salary_management
from utils.hr_query_ui import render_hr_query
from utils.persistent_auth import create_remember_token, validate_remember_token


PERFORMANCE_LOGGER = logging.getLogger("color_powder.performance")
PERFORMANCE_LOGGER.setLevel(logging.INFO)
PERFORMANCE_DIAGNOSTICS_VERSION = "2026-10-navigation-v1"


def log_performance(stage, started_at, **fields):
    """Write timing-only diagnostics without credentials or business data."""
    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
    fields.setdefault("diag", PERFORMANCE_DIAGNOSTICS_VERSION)
    details = " ".join(f"{key}={value}" for key, value in sorted(fields.items()))
    # Streamlit Cloud's default log level can suppress INFO records. WARNING is
    # used deliberately so operators can always see the timing line in app logs;
    # the payload remains timing-only and contains no credentials or row data.
    PERFORMANCE_LOGGER.warning("[PERF] stage=%s elapsed_ms=%.1f %s", stage, elapsed_ms, details)
    return elapsed_ms


_persistent_auth_storage = components.declare_component(
    "persistent_auth_storage",
    path=str(Path(__file__).parent / "components" / "persistent_auth"),
)


def invalidate_inventory_caches():
    """Discard all production-derived inventory results after source changes."""
    from utils.production_inventory import invalidate_inventory_results
    invalidate_inventory_results(st.session_state)

# Keep the inventory screen dependent only on the repository's long-standing public
# API.  Streamlit Cloud can briefly run app.py with an older cached utils package
# during a deployment; importing newly-added helper names here would make the whole
# application fail before it can render.
def _calculate_carwash_inventory_balances(records, *, as_of=None):
    """Calculate wash-facility balances without extending the repository import API."""
    cutoff = as_of or datetime.now().date()

    def parse_date(value):
        try:
            return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None

    def quantity(value):
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    grouped = {}
    for record in records:
        product_key = str(record.get("product_id") or "").strip().casefold()
        if product_key:
            grouped.setdefault(product_key, []).append(record)

    balances = {}
    for product_key, movements in grouped.items():
        initial_movements = [
            (parsed_date, movement)
            for movement in movements
            if (parsed_date := parse_date(movement.get("initial_date"))) is not None
            and parsed_date <= cutoff
        ]
        latest_initial = max(initial_movements, key=lambda item: item[0]) if initial_movements else None
        initial_date = latest_initial[0] if latest_initial else None
        initial_record = latest_initial[1] if latest_initial else {}
        current_quantity = quantity(initial_record.get("initial_quantity"))
        unit = str(initial_record.get("unit") or "").strip()

        for movement in movements:
            movement_type = str(movement.get("movement_type") or "").strip()
            date_field = "inbound_date" if movement_type == "入庫" else "outbound_date"
            movement_date = parse_date(movement.get(date_field))
            if movement_type not in {"入庫", "出庫"} or movement_date is None:
                continue
            if movement_date > cutoff or (initial_date is not None and movement_date < initial_date):
                continue
            amount = quantity(movement.get("quantity"))
            current_quantity += amount if movement_type == "入庫" else -amount
            if not unit:
                unit = str(movement.get("unit") or "").strip()

        balances[product_key] = (current_quantity, unit or "KG")
    return balances


def _customer_stock_quantity_in_kg(quantity, unit):
    try:
        value = float(quantity)
    except (TypeError, ValueError):
        return None
    normalized_unit = str(unit).strip().lower()
    if normalized_unit == "kg":
        return value
    if normalized_unit == "g":
        return value / 1000
    return None


def _find_matching_customer_stock(records, customer_name, recipe_id):
    customer_key = str(customer_name).strip().casefold()
    recipe_key = str(recipe_id).strip().casefold()
    matches = [
        row for row in records
        if str(row.get("customer_name", "")).strip().casefold() == customer_key
        and str(row.get("recipe_id", "")).strip().casefold() == recipe_key
    ]
    return sorted(
        matches,
        key=lambda row: (
            str(row.get("sheet_updated_at") or ""),
            str(row.get("updated_at") or ""),
            str(row.get("record_id") or ""),
        ),
        reverse=True,
    )


def _merge_customer_stock(existing, new_row):
    existing_kg = _customer_stock_quantity_in_kg(existing.get("quantity"), existing.get("unit"))
    new_kg = _customer_stock_quantity_in_kg(new_row.get("數量"), new_row.get("單位"))
    if existing_kg is None or new_kg is None:
        raise CustomerInventoryError("只有 g 與 kg 可自動換算合併；其他單位請分開新增")
    existing_unit = str(existing.get("unit") or "").strip()
    notes = [str(new_row.get("備註") or "").strip(), str(existing.get("notes") or "").strip()]
    return {
        "_sync_id": existing["record_id"],
        "客戶名稱": existing["customer_name"],
        "配方編號": existing["recipe_id"],
        "顏色": existing["color"],
        "數量": (existing_kg + new_kg) * (1000 if existing_unit.lower() == "g" else 1),
        "單位": existing_unit,
        "備註": "\n".join(note for note in notes if note),
        "建立時間": existing.get("sheet_created_at") or "",
        "更新時間": str(new_row.get("更新時間") or "").strip(),
    }


st.set_page_config(
    page_title="配方管理系統",
    page_icon="🍺",
    layout="wide",
    initial_sidebar_state="expanded",
)

@st.cache_resource(show_spinner=False)
def _initialize_database_once(config, secret_presence, schema_version):
    """Initialize the remote backend once per process, not on every Streamlit rerun."""
    del schema_version  # Included in the cache key so each migration version runs once.
    initialized, health = initialize_database_with_health(config)
    log_database_startup_diagnostics(config, health, secret_presence)
    if not health.select_1_ok or not health.schema_compatible:
        raise DatabaseStartupError(
            f"Database health check failed: SELECT 1 ok={health.select_1_ok}, "
            f"schema_version={health.schema_version}, "
            f"main_tables_present={health.main_tables_exist}, "
            f"missing_required_columns={health.missing_required_columns}."
        )
    return initialized, health

# ======== 🎛️ 全站 Toggle 統一美化（只需注入一次，全站套用） ========
# 說明：實際檢查過畫面的 HTML 結構後發現，你們這個 Streamlit 版本裡
# st.toggle() 底層渲染出來的 data-testid 其實是 "stCheckbox"（不是 "stToggle"）。
# 所以這裡統一鎖定 stCheckbox，直接在真正的
# <input type="checkbox"> 上用 :checked 偽類畫一顆膠囊滑塊，並把 Streamlit
# 自己原生畫的那顆滑塊（class 是每次改版都會變的亂數 st-xx）藏起來，
# 只保留我們畫的這顆，避免兩顆滑塊疊在一起。
st.markdown("""
<style>
/* Compact controls across the main app. Keep result tables and print previews full width. */
:is(.stMain, section.main) [data-testid="stVerticalBlock"]:has(
    > :is([data-testid="stElementContainer"], .element-container)
    > :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
          [data-testid="stDateInput"], [data-testid="stTimeInput"],
          [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
) {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr));
    align-items: start;
    gap: 0.75rem 1rem;
}
:is(.stMain, section.main) [data-testid="stVerticalBlock"]:has(
    > :is([data-testid="stElementContainer"], .element-container)
    > :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
          [data-testid="stDateInput"], [data-testid="stTimeInput"],
          [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
) > * {
    grid-column: 1 / -1;
    min-width: 0;
}
:is(.stMain, section.main) [data-testid="stVerticalBlock"]
    > :is([data-testid="stElementContainer"], .element-container):has(
        > :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
              [data-testid="stDateInput"], [data-testid="stTimeInput"],
              [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
    ) {
    grid-column: auto;
    width: 100% !important;
    max-width: 16rem;
}
/* Existing explicit rows retain their order; short field columns stop stretching. */
:is(.stMain, section.main) [data-testid="stHorizontalBlock"] {
    flex-wrap: wrap;
}
:is(.stMain, section.main) :is([data-testid="stColumn"], [data-testid="column"]):has(
    :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
        [data-testid="stDateInput"], [data-testid="stTimeInput"],
        [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
):not(:has(
    [data-testid="stHorizontalBlock"], [data-testid="stForm"], [data-testid="stTabs"],
    [data-testid="stExpander"], [data-testid="stDataFrame"], [data-testid="stDataEditor"],
    [data-testid="stPlotlyChart"], iframe
)) {
    flex-grow: 0 !important;
    min-width: 0 !important;
    max-width: 16rem;
}

/* Notes, addresses, and broad searches need room for meaningful text. */
:is(.stMain, section.main) [data-testid="stVerticalBlock"]
    > :is([data-testid="stElementContainer"], .element-container):has(
        > [data-testid="stTextInput"] input:is(
            [aria-label*="備註"], [aria-label*="地址"], [aria-label*="原因"],
            [aria-label*="搜尋"], [aria-label*="重要提醒"]
        )
    ) {
    grid-column: 1 / -1;
    max-width: 100%;
}
:is(.stMain, section.main) :is([data-testid="stColumn"], [data-testid="column"]):has(
    [data-testid="stTextInput"] input:is(
        [aria-label*="備註"], [aria-label*="地址"], [aria-label*="原因"],
        [aria-label*="搜尋"], [aria-label*="重要提醒"]
    )
):not(:has(
    [data-testid="stHorizontalBlock"], [data-testid="stForm"], [data-testid="stTabs"],
    [data-testid="stExpander"], [data-testid="stDataFrame"], [data-testid="stDataEditor"],
    [data-testid="stPlotlyChart"], iframe
)) {
    flex: 1 1 20rem !important;
    width: auto !important;
}

/* Ledger selectors contain IDs, names, dates, and quantities; allow readable labels. */
:is(.stMain, section.main) [data-testid="stVerticalBlock"]
    > :is([data-testid="stElementContainer"], .element-container):has(
        > [data-testid="stSelectbox"] input:is(
            [aria-label^="選擇"], [aria-label*=". 選擇"],
            [aria-label="輸入配方"], [aria-label$=". 輸入配方"]
        )
    ) {
    grid-column: 1 / -1;
    max-width: 40rem;
}

/* On phones each control uses the available width. */
@media (max-width: 680px) {
    :is(.stMain, section.main) [data-testid="stVerticalBlock"]:has(
        > :is([data-testid="stElementContainer"], .element-container)
        > :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
              [data-testid="stDateInput"], [data-testid="stTimeInput"],
              [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
    ) {
        grid-template-columns: minmax(0, 1fr);
    }
    :is(.stMain, section.main) [data-testid="stVerticalBlock"]
        > :is([data-testid="stElementContainer"], .element-container):has(
            > :is([data-testid="stTextInput"], [data-testid="stNumberInput"],
                  [data-testid="stDateInput"], [data-testid="stTimeInput"],
                  [data-testid="stSelectbox"], [data-testid="stMultiSelect"])
        ) {
        max-width: 100%;
    }
    :is(.stMain, section.main) :is([data-testid="stColumn"], [data-testid="column"]) {
        min-width: 100% !important;
    }
}
/* Streamlit 1.38 assigns pixel widths to the widget itself as well as its wrapper. */
:is(.stMain, section.main) :is(
    [data-testid="stTextInput"], [data-testid="stNumberInput"],
    [data-testid="stDateInput"], [data-testid="stTimeInput"],
    [data-testid="stSelectbox"], [data-testid="stMultiSelect"]
) {
    width: 100% !important;
    max-width: 100%;
    min-width: 0;
}

/* Shared selection colors for radio buttons and native inputs. */
.stApp input:is([type="radio"], [type="checkbox"]) {
    accent-color: #3487b6;
}
.stApp label[data-baseweb="radio"] > div:first-child {
    background: transparent !important;
    border: 1.5px solid #527086 !important;
    box-sizing: border-box;
}
.stApp label[data-baseweb="radio"]:has(input:checked) > div:first-child {
    background: #3487b6 !important;
    border-color: #3487b6 !important;
}
.stApp label[data-baseweb="radio"]:has(input:checked) > div:first-child > div {
    background: #ffffff !important;
}
.stApp label[data-baseweb="radio"]:not(:has(input:checked)) > div:first-child > div {
    background: transparent !important;
}
.stApp label[data-baseweb="radio"]:has(input:focus-visible) > div:first-child {
    outline: 2px solid #8cc8ea;
    outline-offset: 3px;
}
/* ---- 開關滑塊上色：深藍底、藍色滑塊（涵蓋全站的 st.toggle） ---- */
div[data-testid="stCheckbox"] input[type="checkbox"] {
    appearance: none !important;
    -webkit-appearance: none !important;
    width: 34px !important;
    height: 18px !important;
    min-width: 34px !important;
    border-radius: 999px !important;
    background: #2b333d !important;              /* 關閉：深灰底 */
    border: 1px solid rgba(255,255,255,0.18) !important;
    position: relative !important;
    cursor: pointer !important;
    vertical-align: middle !important;
    transition: background 0.18s ease, border-color 0.18s ease !important;
    margin-right: 4px !important;
    opacity: 1 !important;
}
div[data-testid="stCheckbox"] input[type="checkbox"]::after {
    content: "" !important;
    position: absolute !important;
    top: 1px !important;
    left: 1px !important;
    width: 14px !important;
    height: 14px !important;
    border-radius: 50% !important;
    background: #8a94a3 !important;               /* 關閉：灰色圓點 */
    transition: left 0.18s ease, background 0.18s ease !important;
}
div[data-testid="stCheckbox"] input[type="checkbox"]:checked {
    background: #3487b6 !important;               /* 開啟：藍色實心底 */
    border-color: #3487b6 !important;
}
div[data-testid="stCheckbox"] input[type="checkbox"]:checked::after {
    left: 17px !important;
    background: #ffffff !important;               /* 開啟：白色圓點 */
}
/* 藏起 Streamlit 原生控件的裝飾圖層，只留我們畫在 input 上的藍色滑塊。
   新版 Streamlit 會用 SVG 畫 checkbox 的紅色勾號，因此也要明確隱藏 SVG。 */
div[data-testid="stCheckbox"] label[data-baseweb="checkbox"] > :is(div, span):first-child {
    display: none !important;
}
div[data-testid="stCheckbox"] label[data-baseweb="checkbox"] svg {
    display: none !important;
}
div[data-testid="stCheckbox"] input[type="checkbox"]:focus-visible {
    outline: 2px solid #8cc8ea;
    outline-offset: 3px;
}
/* ---- 開關文字：關閉時反白（淡化變灰），開啟時恢復清楚、加粗（涵蓋全站） ---- */
div[data-testid="stCheckbox"] label:has(input:not(:checked)) div[data-testid="stMarkdownContainer"] p {
    color: rgba(235,238,242,0.35) !important;
    font-weight: 400 !important;
    transition: color 0.18s ease !important;
}
div[data-testid="stCheckbox"] label:has(input:checked) div[data-testid="stMarkdownContainer"] p {
    color: #f5f7fa !important;
    font-weight: 600 !important;
    transition: color 0.18s ease !important;
}


/* ---- 卡片右下角的「👁 預覽」小按鈕：縮小、細邊框膠囊，貼近設計稿 ---- */
/* 實測發現這顆按鈕真正的 data-testid 是 "stBaseButton-secondary"，
   但那是全站「次要樣式按鈕」共用的 testid，不能直接鎖，否則全站按鈕都會被改到。
   改用「aria-haspopup="true" 的外層 div」來限定範圍——這個屬性只有
   st.popover 的觸發按鈕外層才會有，st.button 不會有，可以精準只選到這顆。 */
div[aria-haspopup="true"] > button[data-testid="stBaseButton-secondary"] {
    font-size: 14px !important;
    font-weight: 600 !important;
    padding: 1px 4px !important;
    line-height: 1.3 !important;
    border-radius: 999px !important;
    background: rgba(52,135,182,0.15) !important;
    color: #65b5e2 !important;
    border: 1px solid rgba(52,135,182,0.35) !important;
    box-shadow: none !important;
    gap: 2px !important;
    height: 24px !important;
    min-height: 24px !important;
}
div[aria-haspopup="true"] > button[data-testid="stBaseButton-secondary"] p {
    font-size: 14px !important;
}
div[aria-haspopup="true"] > button[data-testid="stBaseButton-secondary"]:hover {
    background: rgba(52,135,182,0.28) !important;
    border-color: rgba(52,135,182,0.65) !important;
    color: #b5dff5 !important;
}
/* 隱藏按鈕內建的展開箭頭圖示（確認過就是這顆按鈕內的 svg，直接藏起來） */
div[aria-haspopup="true"] > button[data-testid="stBaseButton-secondary"] svg {
    display: none !important;
}

/* ---- 「👁 預覽」彈出的內容面板：縮小約 40%，內容過寬時改成內部橫向捲動 ---- */
/* Streamlit 的 popover 面板通常是用 baseweb 的 Popover 元件，實際內容常是
   透過 portal 掛在別的節點，不一定包在 stPopover 底下，所以這裡多抓幾個
   可能的 selector 來提高命中率 */
div[data-testid="stPopoverBody"],
div[data-baseweb="popover"] div[data-testid="stVerticalBlock"] {
    max-width: 230px !important;
    width: 230px !important;
    padding: 8px 10px !important;
}
div[data-testid="stPopoverBody"] pre,
div[data-baseweb="popover"] pre {
    font-size: 10px !important;
    line-height: 1.35 !important;
    padding: 6px 8px !important;
    max-height: 320px !important;
    overflow-x: auto !important;
    overflow-y: auto !important;
    white-space: pre !important;
}
div[data-testid="stPopoverBody"] p,
div[data-baseweb="popover"] p {
    font-size: 11px !important;
}

/* 代工單預覽可顯示多欄包裝數量，窄螢幕可左右捲動。 */
[data-testid="stPopoverBody"]:has(.oem-order-preview),
[data-baseweb="popover"] [data-testid="stVerticalBlock"]:has(.oem-order-preview) {
    width: min(720px, calc(100vw - 40px)) !important;
    max-width: calc(100vw - 40px) !important;
    box-sizing: border-box;
}
[data-testid="stPopoverBody"] pre.oem-order-preview,
[data-baseweb="popover"] pre.oem-order-preview {
    font-size: 0.875rem !important;
    max-height: min(480px, 60vh) !important;
    max-width: 100%;
    box-sizing: border-box;
    margin: 0;
    padding: 12px !important;
    background: var(--secondary-background-color);
    border-radius: 8px;
}
.oem-order-preview .oem-total-label {
    display: inline-block;
    width: 1ch;
}
</style>
""", unsafe_allow_html=True)

# ======== 🔐 簡易登入驗證區 ========
APP_PASSWORD = st.secrets["APP_PASSWORD"]
REMEMBER_LOGIN_HOURS = int(st.secrets.get("REMEMBER_LOGIN_HOURS", 4))
REMEMBER_LOGIN_SECONDS = max(1, REMEMBER_LOGIN_HOURS) * 60 * 60


def submit_password_login():
    if st.session_state.get("login_password", "") == APP_PASSWORD:
        st.session_state["_pending_remember_token"] = create_remember_token(
            APP_PASSWORD, REMEMBER_LOGIN_SECONDS,
        )
        st.session_state.authenticated = True
        st.session_state["_login_loading"] = True
        st.session_state.pop("_login_error", None)
    else:
        st.session_state["_login_error"] = True


# The component reads same-browser storage. Its value is signed and expires
# server-side too, so editing the stored value cannot bypass the password.
pending_remember_token = st.session_state.get("_pending_remember_token")
clear_remember_token = st.session_state.get("_clear_remember_token", False)
BROWSER_TOKEN_LOADING = "__browser_token_loading__"
remember_token = _persistent_auth_storage(
    token=pending_remember_token,
    max_age=REMEMBER_LOGIN_SECONDS,
    clear=clear_remember_token,
    authenticated=st.session_state.get("authenticated", False),
    key="persistent_auth_storage",
    default=BROWSER_TOKEN_LOADING,
)
# Rendering the component has already queued the token write in the browser.
# Do not wait for a success acknowledgement: that extra component response would
# rerun the entire authenticated app (including its startup work) a second time.
if pending_remember_token:
    st.session_state.pop("_pending_remember_token", None)

# 初始化登入狀態
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if clear_remember_token:
    # Keep the session logged out while the browser component removes its token.
    # Wait for the component's deletion acknowledgement before normal login
    # validation can resume, so a stale cookie cannot immediately sign back in.
    st.session_state.authenticated = False
    if remember_token == "__browser_token_cleared__":
        st.session_state.pop("_clear_remember_token", None)
elif not st.session_state.authenticated and validate_remember_token(remember_token, APP_PASSWORD):
    st.session_state.authenticated = True

# On a fresh page load the browser component may still be reading its stored
# token.  Do not stop this run while waiting: some mobile browsers delay or
# suspend hidden component iframes, which previously left the whole page blank
# instead of showing the password field.  Render the login form as a safe
# fallback; a valid remembered token will still trigger the component rerun and
# admit the session normally.
if not st.session_state.authenticated:
    st.markdown(
        """<span id="login-page"></span>
        <style>
        :is(.stMain, section.main):has(#login-page) :is([data-testid="stMainBlockContainer"], .block-container) {
            max-width:440px!important;padding-top:80px!important;
            padding-inline:clamp(1rem, 5vw, 2rem)!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stForm"] [data-testid="stVerticalBlock"] {
            grid-template-columns:minmax(0, 1fr);}
        :is(.stMain, section.main):has(#login-page) [data-testid="stForm"] [data-testid="stVerticalBlock"]
            > :is([data-testid="stElementContainer"], .element-container) {
            max-width:100%;}
        :is(.stMain, section.main):has(#login-page) h3 {font-size:24px!important;line-height:1.4!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stForm"] {border:0!important;padding:0!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stWidgetLabel"] p {font-size:14px!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stTextInput"] input {font-size:16px!important;min-height:42px!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stFormSubmitButton"] button {
            background:#3487b6!important;border:1px solid #3487b6!important;color:#fff!important;
            min-height:40px!important;border-radius:6px!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stFormSubmitButton"] button p {font-size:15px!important;}
        :is(.stMain, section.main):has(#login-page) [data-testid="stFormSubmitButton"] button:hover {background:#28769f!important;}
        </style><h3>配方管理系統</h3>""",
        unsafe_allow_html=True,
    )

if remember_token == BROWSER_TOKEN_LOADING and not st.session_state.authenticated:
    log_performance("browser_token_wait", APP_RUN_STARTED_AT)

    st.caption("正在確認免登入狀態")

# 尚未登入時，顯示登入介面
if not st.session_state.authenticated:
    # ✅ 支援按 Enter 或按鈕登入
    login_col = st.container()
    with login_col:
        with st.form("password_login", border=False):
            password_input = st.text_input("密碼：", type="password", key="login_password")
            st.form_submit_button("登入", type="primary", use_container_width=True,
                                  on_click=submit_password_login)

        if st.session_state.pop("_login_error", False):
            st.error("❌ 密碼錯誤，請再試一次。")

    st.stop()

page_load_status = st.empty()
if st.session_state.pop("_login_loading", False):
    page_load_status.info("登入成功，正在載入系統…")
elif st.session_state.pop("_workspace_loading", False):
    page_load_status.info(f"正在開啟{st.session_state.get('menu', '')}…")

def request_logout():
    """End the current session and remove its remembered browser token."""
    st.session_state.authenticated = False
    st.session_state.pop("_pending_remember_token", None)
    st.session_state["_clear_remember_token"] = True

log_performance(
    "authentication_ready",
    APP_RUN_STARTED_AT,
    restored=bool(remember_token and not pending_remember_token),
)

# Database startup is deliberately after authentication so the password screen
# never waits for Turso. cache_resource prevents remote schema and health calls
# from repeating for every widget interaction/rerun after login.
database_started_at = time.perf_counter()
try:
    DATABASE_SECRET_PRESENCE = secret_presence_from_secrets(st.secrets)
    DATABASE_CONFIG = database_config_from_secrets(st.secrets)
    DATABASE_BACKEND = DATABASE_CONFIG.backend
    with st.spinner("登入驗證已通過，正在連線至資料庫…"):
        DATABASE_INITIALIZED, DATABASE_HEALTH = _initialize_database_once(
            DATABASE_CONFIG,
            DATABASE_SECRET_PRESENCE,
            SCHEMA_VERSION,
        )
    log_performance(
        "database_startup",
        database_started_at,
        backend=DATABASE_BACKEND,
    )
except Exception as exc:
    PERFORMANCE_LOGGER.exception("Database startup failed: error_type=%s", type(exc).__name__)
    st.error("登入驗證已通過，但資料庫目前無法連線或初始化。請稍後重試；系統不會切換至空白資料庫。")
    st.caption(f"錯誤類型：{type(exc).__name__}")
    retry_col, logout_col = st.columns(2)
    if retry_col.button("重新連線", key="retry_database_startup", use_container_width=True):
        st.rerun()
    logout_col.button("登出", key="logout_database_startup", on_click=request_logout, use_container_width=True)
    st.stop()

# Backward-compatible name for legacy code paths that still expect a local path.
SQLITE_DB_PATH = DATABASE_INITIALIZED
customer_display = CustomerDisplay(DATABASE_CONFIG)


def customer_dataframe(*, include_inactive=False):
    """Return Turso customer data in the legacy UI column shape."""
    return pd.DataFrame([
        {"客戶編號": item.get("customer_id", ""), "客戶簡稱": customer_display_name(item),
         "客戶名稱": item.get("name", ""), "備註": item.get("notes", ""),
         "生命週期": item.get("lifecycle_status", "active")}
        for item in list_customers(DATABASE_CONFIG, include_inactive=include_inactive)
    ], columns=["客戶編號", "客戶簡稱", "客戶名稱", "備註", "生命週期"])
    
# ======== 🎨 ERP UI THEME (ENTERPRISE DARK) ========
# ======== 🚀 SaaS ERP UI (Notion + SAP Hybrid) ========
def apply_modern_style():
    import streamlit as st

    st.markdown("""
<style>

/* ===================================================
   🌌 GLOBAL
=================================================== */

.stApp, [data-testid="stAppViewContainer"]{
    background:#0a0a0a !important;
    font-family: 'Inter', 'DM Mono', sans-serif !important;
}

/* ===================================================
   🧭 SIDEBAR (SAP STYLE + NOTION CLEAN)
=================================================== */

[data-testid="stSidebar"]{
    background:#0b2f4a !important;
    min-width:200px !important;
    max-width:200px !important;
    padding-top:10px !important;
}

/* title */
.erp-title{
    font-size:15px;
    font-weight:700;
    color:#ffffff;
    margin-bottom:2px;
}

.erp-sub{
    font-size:10px;
    color:#9fb6cc;
    margin-bottom:12px;
}

/* group */
[data-testid="stSidebar"] .erp-group{
    font-size:9.5px;
    color:#8cc8ea;
    letter-spacing:1.2px;
    margin:10px 0 4px 0;
}

/* sidebar buttons */
[data-testid="stSidebar"] div.stButton > button{
    background:transparent !important;
    color:#ffffff !important;
    border:0 !important;
    width:100%;
    text-align:left;
    font-size:13px;
    padding:6px 10px !important;
    border-radius:6px;
}

/* hover */
[data-testid="stSidebar"] div.stButton > button:hover{
    background:#124466 !important;
}

/* active */
[data-testid="stSidebar"] div.stButton > button[kind="primary"]{
    background:#c6582f !important;
    border-left:3px solid #ffb199 !important;
}

/* ===================================================
   🟦 MAIN LAYOUT
=================================================== */

.block-container{
    padding-top:4px;
    padding-left:22px;
    padding-right:22px;
}

/* ===================================================
   ⭐ LEVEL 1 TAB (SAP MODULE STYLE)
=================================================== */

div.block-container .stTabs [data-baseweb="tab-list"],
:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"]{
    gap:6px;
    border-bottom:1px solid rgba(255,255,255,0.08);
}

/* tab */
div.block-container .stTabs [data-baseweb="tab-list"] > button,
:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"] > label{

    background:#0b2f4a !important;
    color:#cfd8e3 !important;

    padding:4px 16px !important;
    border-radius:8px 8px 0 0;

    font-size:13px;
    font-weight:600;

    border:1px solid rgba(255,255,255,0.06);

    transition:0.15s ease;

}

/* hover */
div.block-container .stTabs [data-baseweb="tab-list"] > button:hover,
:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"] > label:hover{
    background:#124466 !important;
    color:#ffffff !important;
}

/* active */
div.block-container .stTabs [data-baseweb="tab-list"] > button[aria-selected="true"],
:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"] > label:has(> input:checked){

    background:#c6582f !important;
    color:#ffffff !important;

    border-bottom:2px solid #0a0a0a !important;

    box-shadow:0 -2px 10px rgba(198,88,47,0.25);

}

/* The server uses radio selection to mount only the active panel. */
:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"]{
    flex-wrap:nowrap;
    overflow-x:auto;
    padding-top:2px;
}

:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) [role="radiogroup"] > label{
    flex:0 0 auto;
    min-height:32px;
    margin:0;
    white-space:nowrap;
    cursor:pointer;
}

:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) label[data-baseweb="radio"] > div:first-child{
    display:none;
}

:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) label[data-baseweb="radio"] p{
    margin:0;
    color:inherit;
    font:inherit;
}

:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) label[data-baseweb="radio"]:has(> input:checked) p{
    color:#ffffff !important;
}

:is(.st-key-production_order_view, .st-key-inventory_view, .st-key-shipment_detail_tabs) label[data-baseweb="radio"]:has(> input:focus-visible){
    outline:2px solid #ffb199;
    outline-offset:-3px;
}

/* ===================================================
   🟠 LEVEL 2 TAB (NOTION STYLE)
=================================================== */

div.block-container div[data-testid="stTabs"] div[data-testid="stTabs"] [data-baseweb="tab-list"],
div.block-container :is(.st-key-production_order_details, .st-key-inventory_customer_details) [data-baseweb="tab-list"]{

    gap:14px;
    border-bottom:1px solid rgba(255,255,255,0.06);
    margin-top:8px;

}

/* tab */
div.block-container div[data-testid="stTabs"] div[data-testid="stTabs"] [data-baseweb="tab-list"] > button,
div.block-container :is(.st-key-production_order_details, .st-key-inventory_customer_details) [data-baseweb="tab-list"] > button{

    background:transparent !important;
    color:#9fb6cc !important;

    border:none !important;

    padding:2px 6px !important;
    font-size:12.5px;
    font-weight:500;

    border-radius:0;

}

/* hover */
div.block-container div[data-testid="stTabs"] div[data-testid="stTabs"] [data-baseweb="tab-list"] > button:hover,
div.block-container :is(.st-key-production_order_details, .st-key-inventory_customer_details) [data-baseweb="tab-list"] > button:hover{
    color:#ff8a57 !important;
}

/* active */
div.block-container div[data-testid="stTabs"] div[data-testid="stTabs"] [data-baseweb="tab-list"] > button[aria-selected="true"],
div.block-container :is(.st-key-production_order_details, .st-key-inventory_customer_details) [data-baseweb="tab-list"] > button[aria-selected="true"]{

    background:linear-gradient(to top, rgba(198,88,47,0.22), transparent 70%) #0b0b0b !important;
    color:#ff8a57 !important;

    border-bottom:2px solid #ff8a57 !important;

    position:relative;
    box-shadow:
        0 2px 6px rgba(198,88,47,0.55),
        0 0 14px rgba(198,88,47,0.45),
        0 0 24px rgba(198,88,47,0.35) !important;
}

/* ===================================================
   🧾 INPUT (CLEAN ERP)
=================================================== */

input, textarea{
    background:#161616 !important;
    color:#ffffff !important;
    border:1px solid rgba(255,255,255,0.12) !important;
    border-radius:6px !important;
    font-family:'DM Mono', monospace !important;
}

/* ===================================================
   🔘 BUTTONS
=================================================== */

div.block-container .stButton > button{
    background:#0b2f4a !important;
    color:white !important;
    border-radius:6px !important;
    border:1px solid rgba(255,255,255,0.12) !important;
    font-weight:600 !important;
}

div.block-container .stButton > button:hover{
    background:#124466 !important;
}

div.block-container .stButton > button[kind="primary"]{
    background:#1a5a84 !important;
}

/* Main content and portal-rendered dialogs share the blue button palette, including focus. */
:is(div.block-container, div[data-testid="stDialog"]) :is(.stButton, .stDownloadButton, .stFormSubmitButton) > button {
    background: #0b2f4a !important;
    color: #ffffff !important;
    border: 1px solid #527086 !important;
}
:is(div.block-container, div[data-testid="stDialog"]) :is(.stButton, .stDownloadButton, .stFormSubmitButton) > button:is([kind="primary"], [kind="primaryFormSubmit"]) {
    background: #1a5a84 !important;
    border-color: #3487b6 !important;
}
:is(div.block-container, div[data-testid="stDialog"]) :is(.stButton, .stDownloadButton, .stFormSubmitButton) > button:not(:disabled):is(:hover, :focus, :active) {
    background: #124466 !important;
    border-color: #65b5e2 !important;
    color: #ffffff !important;
}
:is(.stButton, .stDownloadButton, .stFormSubmitButton, .stLinkButton, .stPopover) :is(button, a):not(:disabled):is(:hover, :focus, :active),
button[data-testid^="stBaseButton-"]:not(:disabled):is(:hover, :focus, :active) {
    border-color: #65b5e2 !important;
    color: #ffffff !important;
    box-shadow: none !important;
}
:is(.stButton, .stDownloadButton, .stFormSubmitButton, .stLinkButton, .stPopover) :is(button, a):focus-visible,
button[data-testid^="stBaseButton-"]:focus-visible {
    outline: 2px solid #8cc8ea !important;
    outline-offset: 2px;
}
[data-baseweb="input"]:focus-within,
[data-baseweb="select"]:focus-within > div {
    border-color: #65b5e2 !important;
}
.stTabs [data-baseweb="tab-highlight"] {
    background: #e58a55 !important;
}
[data-testid="stDecoration"] {
    background: #3487b6 !important;
}

/* ===================================================
   📊 TABLE (ERP CLEAN GRID)
=================================================== */

div[data-testid="stDataFrame"]{
    border-radius:8px;
    overflow:hidden;
}

div[data-testid="stDataFrame"] table{
    width:100% !important;
    table-layout:fixed !important;
}

/* ===================================================
   📦 POPUP / SELECTBOX (NOTION STYLE)
=================================================== */

div[data-baseweb="popover"]{
    background:#1f2630 !important;
    border:1px solid rgba(255,255,255,0.08) !important;
    border-radius:10px !important;
}

ul[role="listbox"] li{
    color:#d7e3ef !important;
}

ul[role="listbox"] li:hover{
    background:rgba(52,135,182,0.15) !important;
}

/* ===== 加進 apply_modern_style() 的 <style> 區塊裡 =====
   讓所有 st.text_input / st.text_area / st.selectbox 統一變成
   更像網頁表單、而不是預設的灰白輸入框 */

/* 輸入框本體 */
/* ===== 可編輯欄位：要跳出來、明顯是「可以填寫的東西」===== */
div[data-testid="stTextInput"] input:not(:disabled),
div[data-testid="stTextArea"] textarea:not(:disabled),
div[data-testid="stNumberInput"] input:not(:disabled) {
    background-color: #16283a !important;   /* 比頁面底色稍亮，明顯有「一塊」的感覺 */
    border: 1px solid rgba(255,255,255,0.22) !important;
    border-left: 3px solid #1a5a84 !important;  /* 左側藍色細條，暗示「這裡可以動」 */
    border-radius: 8px !important;
    color: #ffffff !important;
    padding: 8px 12px !important;
    transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
}

div[data-testid="stTextInput"] input:not(:disabled):hover,
div[data-testid="stTextArea"] textarea:not(:disabled):hover {
    background-color: #1b2f44 !important;
}

div[data-testid="stTextInput"] input:not(:disabled):focus,
div[data-testid="stTextArea"] textarea:not(:disabled):focus,
div[data-testid="stNumberInput"] input:not(:disabled):focus {
    border-color: #1a5a84 !important;
    box-shadow: 0 0 0 2px rgba(52,135,182,0.25) !important;
    outline: none !important;
}

/* ===== 唯讀欄位：完全融入背景，不畫框、不畫底色，安靜地只是顯示文字 ===== */
div[data-testid="stTextInput"] input:disabled,
div[data-testid="stTextArea"] textarea:disabled {
    background-color: transparent !important;
    border: none !important;
    border-bottom: 1px solid rgba(255,255,255,0.06) !important;  /* 極淡的底線，聊表區隔即可 */
    border-radius: 0 !important;
    color: #7b8ea3 !important;   /* 比原本更沉的灰藍，降低存在感 */
    padding: 8px 2px !important;
}

/* label 文字：小寫、加字距，看起來更像正式表單標籤而不是隨手加的說明 */
div[data-testid="stTextInput"] label p,
div[data-testid="stTextArea"] label p,
div[data-testid="stNumberInput"] label p {
    font-size: 11px !important;
    letter-spacing: 0.03em;
    color: #9fb6cc !important;
    text-transform: uppercase;
}

/* st.form 外框：讓整個表單本身有卡片感，而不是跟頁面背景融在一起 */
div[data-testid="stForm"] {
    background-color: #0a1622;
    border: 1px solid rgba(255,255,255,0.06);
    border-radius: 14px;
    padding: 20px 22px;
}

/* ===================================================
   ✨ FONT
=================================================== */

@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=DM+Mono:wght@300;400;500&display=swap');

</style>
""", unsafe_allow_html=True)


def apply_browser_state_handlers():
    """保留分頁選擇，並讓出貨單儲存等表格完成編輯。"""
    components.html(
        """
        <script>
        (function () {
          const STORAGE_KEY = "cp_tab_state_v1";
          const PAGE_MANAGED_TAB_LABELS = new Set([
            "👀 預覽|🛠️ 修改 / 取消",
            "👤 員工薪資設定|📅 每月薪資|📚 薪資歷史|⚙️ 薪資規則",
          ]);

          function getTabLists() {
            return Array.from(window.parent.document.querySelectorAll('[data-baseweb="tab-list"]'));
          }

          function getTabKey(tabList, idx) {
            const labels = Array.from(tabList.querySelectorAll('button')).map(btn => (btn.innerText || '').trim()).join('|');
            return `${idx}::${labels}`;
          }

          function getTabLabels(tabList) {
            return Array.from(tabList.querySelectorAll('button'))
              .map(btn => (btn.innerText || '').trim())
              .join('|');
          }

          function loadState() {
            try {
              return JSON.parse(window.parent.localStorage.getItem(STORAGE_KEY) || "{}");
            } catch (e) {
              return {};
            }
          }

          function saveState(state) {
            window.parent.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
          }

          function attachListeners() {
            const state = loadState();
            const tabLists = getTabLists();

            tabLists.forEach((tabList, idx) => {
              // 生產單頁有自己的 session-scoped controller；共用 controller
              // 不可再綁定或還原它，否則兩邊會互相切換分頁。
              if (PAGE_MANAGED_TAB_LABELS.has(getTabLabels(tabList))) return;

              const key = getTabKey(tabList, idx);
              Array.from(tabList.querySelectorAll('button')).forEach((btn, tabIdx) => {
                if (btn.dataset.cpBound === '1') return;
                btn.dataset.cpBound = '1';
                btn.addEventListener('click', () => {
                  const latest = loadState();
                  latest[key] = tabIdx;
                  saveState(latest);
                });
              });

              const storedIdx = state[key];
              if (Number.isInteger(storedIdx)) {
                const buttons = Array.from(tabList.querySelectorAll('button'));
                const target = buttons[storedIdx];
                if (target && target.getAttribute('aria-selected') !== 'true') {
                  target.click();
                }
              }
            });
          }

          // Streamlit 內容是動態渲染，重試幾次避免抓不到 tab
          let retries = 0;
          const timer = setInterval(() => {
            attachListeners();
            retries += 1;
            if (retries >= 20) clearInterval(timer);
          }, 200);
        })();
        </script>
        """ + SHIPMENT_BROWSER_CONTROLS,
        height=0,
        width=0,
    )
    
# ======== Sidebar Menu ========

def render_sidebar():
    import streamlit as st
    from utils.accounting_navigation import preserve_accounting_widgets, stash_shipment_grid
    preserve_accounting_widgets(st.session_state)

    MENU_ITEMS = [
        {"group":"生產","key":"生產單管理","label":"生產單管理"},
        {"group":"生產","key":"配方管理","label":"配方管理"},
        {"group":"生產","key":"代工管理","label":"代工管理"},
        {"group":"會計","key":"出貨單","label":"出貨單"},
        {"group":"會計","section":"其他會計功能","key":"銷貨退回","label":"銷貨退回"},
        {"group":"會計","section":"應收帳款","key":"應收帳款明細表","label":"應收帳款"},
        {"group":"會計","section":"應收帳款","key":"預告報價","label":"預告報價"},
        {"group":"會計","section":"各式明細","key":"客戶交易明細","label":"客戶交易明細"},
        {"group":"會計","section":"各式明細","key":"貨品交易明細","label":"貨品交易明細"},
        {"group":"會計","section":"各式明細","key":"客戶交易排行","label":"客戶交易排行"},
        {"group":"會計","section":"設定選項","key":"貨品","label":"貨品資料"},
        {"group":"倉儲","key":"庫存區","label":"庫存區"},
        {"group":"倉儲","key":"洗車廠庫存","label":"洗車廠庫存"},
        {"group":"倉儲","key":"採購管理","label":"採購管理"},
        {"group":"查詢","key":"查詢區","label":"查詢區"},
        {"group":"數據","key":"試色記錄分析","label":"試色記錄分析"},
        {"group":"人力","key":"薪資管理","label":"薪資管理"},
        {"group":"人力","key":"人力查詢","label":"人力查詢"},
        {"group":"設定","key":"客戶名單","label":"客戶名單"},
        {"group":"設定","key":"同步檢查","label":"同步檢查"},
        {"group":"設定","key":"外部連結","label":"外部連結"},
    ]

    if "menu" not in st.session_state:
        st.session_state.menu = "生產單管理"

    with st.sidebar:

        st.markdown("<div class='erp-title'>配方管理系統</div>", unsafe_allow_html=True)
        st.markdown("<div class='erp-sub'>v2.2 · ERP Edition</div>", unsafe_allow_html=True)
        st.markdown("""
            <style>
            /* 收合分類沿用「生產／倉儲」分類字體，不使用 Streamlit 預設大字。 */
            section[data-testid="stSidebar"] div[data-testid="stExpander"] details summary p {
                color: #bf6030 !important;
                font-size: 10px !important;
                font-weight: 700 !important;
                letter-spacing: 0.8px !important;
            }
            section[data-testid="stSidebar"] div[data-testid="stExpander"] details summary {
                padding: 0.35rem 0.15rem !important;
            }
            section[data-testid="stSidebar"] .stButton button p {
                font-size: 12px !important; white-space: normal !important;
                line-height: 1.3 !important; overflow-wrap: anywhere; letter-spacing: 0;
            }
            </style>
        """, unsafe_allow_html=True)

        groups = {}
        for item in MENU_ITEMS:
            groups.setdefault(item["group"], []).append(item)

        def render_items(items):
            def select_workspace(target):
                if st.session_state.menu == "出貨單" and target != "出貨單":
                    stash_shipment_grid(st.session_state)
                st.session_state.menu = target
                st.session_state["_workspace_loading"] = True

            for item in items:
                st.button(
                    item["label"], key=item["key"], use_container_width=True,
                    type="primary" if st.session_state.menu == item["key"] else "secondary",
                    on_click=select_workspace, args=(item["key"],),
                )

        # 出貨單固定顯示在會計分類內，其餘會計功能仍可收合。
        for group, items in groups.items():
            if group in ("生產", "會計", "倉儲"):
                st.markdown(f"<div class='erp-group'>{group}</div>", unsafe_allow_html=True)
                if group == "會計":
                    render_items([item for item in items if "section" not in item])
                    other_items = [item for item in items if "section" in item]
                    with st.expander("其他會計功能", expanded=any(item["key"] == st.session_state.menu for item in other_items)):
                        for section in ("其他會計功能", "應收帳款", "各式明細", "設定選項"):
                            if section in ("各式明細", "設定選項"):
                                st.markdown(f"<div class='erp-group'>{section}</div>", unsafe_allow_html=True)
                            render_items([item for item in other_items if item["section"] == section])
                else:
                    render_items(items)
            else:
                is_current_group = any(item["key"] == st.session_state.menu for item in items)
                with st.expander(group, expanded=is_current_group):
                    render_items(items)

        # Keep session actions visually separate from navigation. Placing logout
        # here avoids the previous floating button above the application title.
        st.markdown(
            """
            <div style="margin:0.9rem 0 0.35rem;border-top:1px solid rgba(255,255,255,0.10);"></div>
            <div class="erp-group" style="margin-top:0;">工作階段</div>
            """,
            unsafe_allow_html=True,
        )
        st.button(
            "↪ 登出",
            key="logout_button",
            use_container_width=True,
            on_click=request_logout,
        )
                
#=======apply_arrow_nav()======

def apply_arrow_nav():
    import streamlit as st

    st.markdown("""
<script>
(function () {
  if (window._arrowNavBound) return;
  window._arrowNavBound = true;

  function getInputs() {
    return Array.from(
      document.querySelectorAll(
        'input:not([disabled]):not([readonly]), textarea:not([disabled])'
      )
    ).filter(el => el.offsetParent !== null);
  }

  function moveFocus(current, step) {
    const inputs = getInputs();
    const idx = inputs.indexOf(current);
    if (idx < 0) return;
    const next = inputs[idx + step];
    if (next) { next.focus(); if (next.select) next.select(); }
  }

  document.addEventListener('keydown', function(e) {
    const t = e.target;
    if (!(t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement)) return;
    if (t.disabled || t.readOnly) return;

    if (['ArrowDown','ArrowRight'].includes(e.key)) {
      e.preventDefault(); moveFocus(t, +1);
    }
    if (['ArrowUp','ArrowLeft'].includes(e.key)) {
      e.preventDefault(); moveFocus(t, -1);
    }
  }, true);
})();
</script>
""", unsafe_allow_html=True)

# ======== ENABLE ========

shell_started_at = time.perf_counter()
apply_modern_style()
apply_browser_state_handlers()
apply_arrow_nav()
render_sidebar()
log_performance("application_shell", shell_started_at)


# ======== GCP SERVICE ACCOUNT =========
SHEET_URL = "https://docs.google.com/spreadsheets/d/1NVI1HHSd87BhFT66ycZKsXNsfsOzk6cXzTSc_XXp_bk/edit#gid=0"

@st.cache_resource(show_spinner=False)
def _get_gspread_client():
    """憑證解析 + gspread 連線建立只做一次（跨所有使用者、跨所有 rerun 共用），
    而不是像原本那樣每次互動（每個按鈕、每次 rerun）都重新 parse JSON 憑證。"""
    service_account_info = json.loads(st.secrets["gcp"]["gcp_service_account"])
    creds = Credentials.from_service_account_info(
        service_account_info,
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ],
    )
    return gspread.authorize(creds)

@st.cache_resource(show_spinner=False)
def _get_spreadsheet():
    return _get_gspread_client().open_by_url(SHEET_URL)

class LazySpreadsheet:
    """Delay Google Sheets connection until a page actually needs worksheet data.

    This keeps the post-login shell responsive and prevents the first authenticated
    rerun from blocking on Google API network latency before the UI is painted.
    """

    def _spreadsheet(self):
        ss = _get_spreadsheet()
        st.session_state["spreadsheet"] = ss
        return ss

    def __getattr__(self, name):
        return getattr(self._spreadsheet(), name)


# Lazily keep the legacy global/session access pattern without opening Google
# Sheets during login/main-shell rendering.
spreadsheet = LazySpreadsheet()
st.session_state.setdefault("spreadsheet", spreadsheet)

SHEET_CACHE_TTL_SECONDS = 300

def get_cached_worksheet(sheet_name):
    cache = st.session_state.setdefault("_ws_cache", {})
    if sheet_name in cache:
        return cache[sheet_name]
    ws = spreadsheet.worksheet(sheet_name)
    cache[sheet_name] = ws
    return ws

def _load_sheet_values_with_cache(sheet_name, force_reload=False, ttl_seconds=SHEET_CACHE_TTL_SECONDS):
    now = datetime.now().timestamp()
    cache = st.session_state.setdefault("_sheet_values_cache", {})
    cached = cache.get(sheet_name)

    if (
        not force_reload
        and cached
        and now - cached.get("timestamp", 0) < ttl_seconds
    ):
        return [row[:] for row in cached["values"]]

    ws = get_cached_worksheet(sheet_name)
    values = read_worksheet_values_with_retry(ws)
    cache[sheet_name] = {"timestamp": now, "values": [row[:] for row in values]}
    return values


def _set_sheet_values_cache(sheet_name, values):
    now = datetime.now().timestamp()
    st.session_state.setdefault("_sheet_values_cache", {})[sheet_name] = {
        "timestamp": now,
        "values": [row[:] for row in values],
    }
    st.session_state.get("_sheet_df_cache", {}).pop(sheet_name, None)


def get_cached_sheet_df(sheet_name, force_reload=False, ttl_seconds=SHEET_CACHE_TTL_SECONDS):
    values = _load_sheet_values_with_cache(
        sheet_name,
        force_reload=force_reload,
        ttl_seconds=ttl_seconds,
    )
    values_ts = st.session_state.get("_sheet_values_cache", {}).get(sheet_name, {}).get("timestamp", 0)
    df_cache = st.session_state.setdefault("_sheet_df_cache", {})
    df_cached = df_cache.get(sheet_name)
    if df_cached and df_cached.get("source_ts") == values_ts:
        return df_cached["df"].copy()

    if len(values) <= 1:
        df = pd.DataFrame(columns=values[0] if values else [])
    else:
        df = pd.DataFrame(values[1:], columns=values[0])

    df_cache[sheet_name] = {"source_ts": values_ts, "df": df.copy()}
    return df


def get_cached_sheet_values(sheet_name, force_reload=False, ttl_seconds=SHEET_CACHE_TTL_SECONDS):
    values = _load_sheet_values_with_cache(
        sheet_name,
        force_reload=force_reload,
        ttl_seconds=ttl_seconds,
    )
    return [row[:] for row in values]

def invalidate_sheet_cache(sheet_name=None):
    if sheet_name is None:
        st.session_state.pop("_sheet_df_cache", None)
        st.session_state.pop("_ws_cache", None)
        st.session_state.pop("_sheet_values_cache", None)
        return

    st.session_state.get("_sheet_df_cache", {}).pop(sheet_name, None)
    st.session_state.get("_ws_cache", {}).pop(sheet_name, None)
    st.session_state.get("_sheet_values_cache", {}).pop(sheet_name, None)


def clean_powder_id(x):
    """清理色粉ID，移除空白、全形空白，轉大寫"""
    if pd.isna(x) or x == "":
        return ""
    return normalize_color_powder_id(x)


TRIAL_COLS = ["配方編號", "主配方編號", "客戶編號", "客戶名稱", "試色日期", "日期精度", "歷史補登", "原料", "已採購", "採購日期", "建立時間", "更新時間", "_sync_id"]
TRIAL_MATERIALS = ["B", "PP", "ABS", "NY", "PC", "綜合", "PE", "TPR", "PH", "AS", "PS"]


def trial_dataframe(*, include_inactive=False):
    """Return active Turso trial records using the legacy UI column names."""
    return pd.DataFrame([{
        "配方編號": item["formula_code"], "主配方編號": item["root_formula_code"] or "",
        "客戶編號": item["customer_id"] or "", "客戶名稱": item["customer_name"] or "",
        "試色日期": item["trial_date"], "日期精度": item["date_precision"] or "",
        "歷史補登": item["historical_backfill"] or "", "原料": item["material"],
        "已採購": item["purchased"], "採購日期": item["purchase_date"] or "",
        "建立時間": item["sheet_created_at"] or item["created_at"],
        "更新時間": item["sheet_updated_at"] or item["updated_at"],
        "_sync_id": item["trial_id"],
        "生命週期": item["lifecycle_status"], "停用時間": item["deleted_at"] or "",
        "停用原因": item["delete_reason"] or "",
    } for item in list_trial_records(DATABASE_CONFIG, include_inactive=include_inactive)],
        columns=TRIAL_COLS + ["生命週期", "停用時間", "停用原因"])


def build_trial_backfill_reference_df(df_trial=None):
    """整理各原料最後登錄編號，供歷史補登時參考。"""
    if df_trial is None:
        try:
            df_trial = trial_dataframe()
        except Exception:
            df_trial = pd.DataFrame(columns=TRIAL_COLS)

    if df_trial.empty or "原料" not in df_trial.columns or "配方編號" not in df_trial.columns:
        return pd.DataFrame(columns=["原料", "最後編號"])

    ref_rows = []
    for material in TRIAL_MATERIALS:
        material_rows = df_trial[df_trial["原料"].astype(str).str.strip() == material].copy()
        if material_rows.empty:
            continue

        material_rows["配方編號"] = material_rows["配方編號"].astype(str).str.strip()
        material_rows = material_rows[material_rows["配方編號"] != ""]
        if not material_rows.empty:
            ref_rows.append({"原料": material, "最後編號": str(material_rows["配方編號"].iloc[-1])})

    return pd.DataFrame(ref_rows, columns=["原料", "最後編號"])


def show_trial_backfill_reference(df_trial=None):
    """顯示試色登錄的歷史補登參考備註與各原料最後登錄編號。"""
    st.markdown("<div style='font-size:12px;color:#8a8a8a;'>歷史補登參考：各原料最後登錄編號</div>", unsafe_allow_html=True)
    ref_df = build_trial_backfill_reference_df(df_trial)
    if ref_df.empty:
        st.caption("目前沒有試色登錄資料可供參考。")
    else:
        st.dataframe(customer_display.frame(ref_df), use_container_width=True, height=180)


PANTONE_BACKFILL_SHEET_NAME = "Pantone色號表"


def extract_formula_material_initial(formula_code):
    """從配方編號抓第一個字元當原料分類，例如 68999 → 6、52668 → 5、C10492 → C。"""
    cleaned_code = clean_powder_id(formula_code)
    return cleaned_code[:1]


def normalize_sheet_header(value):
    """標準化 Google Sheet 欄名，避免空白或全形空白造成抓不到欄位。"""
    return str(value).strip().replace("\u3000", "").replace(" ", "")


def find_formula_id_column_index(header_row):
    """在一列內容中找出「配方編號」欄位位置。"""
    for idx, header in enumerate(header_row):
        if normalize_sheet_header(header) == "配方編號":
            return idx
    return None


def get_pantone_formula_codes_from_values(values):
    """從 pantone資料表 原始內容判斷表頭位置，取出配方編號欄位資料。"""
    for header_idx, row in enumerate(values):
        formula_col_idx = find_formula_id_column_index(row)
        if formula_col_idx is None:
            continue

        formula_codes = []
        for data_row in values[header_idx + 1:]:
            if formula_col_idx >= len(data_row):
                continue
            formula_code = str(data_row[formula_col_idx]).strip()
            if formula_code and normalize_sheet_header(formula_code) != "配方編號":
                formula_codes.append(formula_code)
        return formula_codes

    return []


def get_pantone_formula_codes_from_df(df_pantone_reference):
    """從已整理成 DataFrame 的 pantone資料表 取出配方編號欄位資料。"""
    normalized_columns = {normalize_sheet_header(col): col for col in df_pantone_reference.columns}
    formula_col = normalized_columns.get("配方編號")
    if formula_col is None:
        return []

    return [
        str(formula_code).strip()
        for formula_code in df_pantone_reference[formula_col].tolist()
        if str(formula_code).strip()
    ]


def build_pantone_backfill_reference_df(df_pantone_reference=None):
    """整理 pantone資料表 中各編號開頭的最後一筆配方編號。"""
    if df_pantone_reference is None:
        try:
            pantone_values = get_cached_sheet_values(PANTONE_BACKFILL_SHEET_NAME)
        except Exception:
            pantone_values = []
        formula_codes = get_pantone_formula_codes_from_values(pantone_values)
    elif isinstance(df_pantone_reference, pd.DataFrame):
        formula_codes = get_pantone_formula_codes_from_df(df_pantone_reference)
    else:
        formula_codes = get_pantone_formula_codes_from_values(df_pantone_reference)

    ref_rows_by_initial = {}
    display_order = []
    for formula_code in formula_codes:
        material_initial = extract_formula_material_initial(formula_code)
        if not material_initial:
            continue
        if material_initial not in ref_rows_by_initial:
            display_order.append(material_initial)
        ref_rows_by_initial[material_initial] = str(formula_code).strip()

    ref_rows = [
        {"原料": material_initial, "最後編號": ref_rows_by_initial[material_initial]}
        for material_initial in display_order
    ]
    return pd.DataFrame(ref_rows, columns=["原料", "最後編號"])


def show_pantone_backfill_reference(df_pantone_reference=None):
    """顯示 pantone資料表 的歷史補登參考。若有傳入已讀取的 df_pantone，直接沿用，不重複打 API。"""
    st.markdown("<div style='font-size:12px;color:#8a8a8a;'>歷史補登參考：各原料最後登錄編號</div>", unsafe_allow_html=True)
    ref_df = build_pantone_backfill_reference_df(df_pantone_reference)
    if ref_df.empty:
        st.caption(f"目前沒有 {PANTONE_BACKFILL_SHEET_NAME} 資料可供參考。")
    else:
        st.dataframe(customer_display.frame(ref_df), use_container_width=True, height=180)


# Turso 主檔採分頁延遲載入：登入與「外部連結」等不需要業務資料的頁面，
# 不先查詢配方、色粉、生產單或客戶。各頁只在真正開啟時讀取所需資料。


# ======== ERP HTML Shell（僅替換畫面層，保留後端邏輯）=========
MENU_ITEMS = [
    {"key": "生產單管理", "label": "生產單管理", "group": "生產"},
    {"key": "配方管理", "label": "配方管理", "group": "生產"},
    {"key": "代工管理", "label": "代工管理", "group": "生產"},
    {"key": "出貨單", "label": "出貨單", "group": "會計"},
    {"key": "銷貨退回", "label": "銷貨退回", "group": "會計"},
    {"key": "貨品", "label": "貨品", "group": "會計"},
    {"key": "應收帳款明細表", "label": "應收帳款", "group": "會計"},
    {"key": "預告報價", "label": "預告報價", "group": "會計"},
    {"key": "客戶交易明細", "label": "客戶交易明細", "group": "會計"},
    {"key": "貨品交易明細", "label": "貨品交易明細", "group": "會計"},
    {"key": "客戶交易排行", "label": "客戶交易排行", "group": "會計"},
    {"key": "庫存區", "label": "庫存區", "group": "倉儲"},
    {"key": "洗車廠庫存", "label": "洗車廠庫存", "group": "倉儲"},
    {"key": "採購管理", "label": "採購管理", "group": "倉儲"},
    {"key": "查詢區", "label": "查詢區", "group": "查詢"},
    {"key": "試色記錄分析", "label": "試色記錄分析", "group": "數據"},
    {"key": "薪資管理", "label": "薪資管理", "group": "人力"},
    {"key": "人力查詢", "label": "人力查詢", "group": "人力"},
    {"key": "客戶名單", "label": "客戶名單", "group": "設定"},
    {"key": "同步檢查", "label": "同步檢查", "group": "設定"},
    {"key": "外部連結", "label": "外部連結", "group": "設定"},
]

# ======== ERP Nav（sidebar 配色改為 #23272D，群組字改為 #bf6030）========
def render_erp_nav():
    import streamlit as st

    MENU_ITEMS = [
        {"key": "生產單管理", "label": "生產單管理", "group": "生產"},
        {"key": "配方管理",   "label": "配方管理",   "group": "生產"},
        {"key": "代工管理",   "label": "代工管理",   "group": "生產"},
        {"key": "出貨單", "label": "出貨單", "group": "會計"},
        {"key": "銷貨退回", "label": "銷貨退回", "group": "會計"},
        {"key": "貨品", "label": "貨品", "group": "會計"},
        {"key": "應收帳款明細表", "label": "應收帳款", "group": "會計"},
        {"key": "預告報價", "label": "預告報價", "group": "會計"},
        {"key": "客戶交易明細", "label": "客戶交易明細", "group": "會計"},
        {"key": "貨品交易明細", "label": "貨品交易明細", "group": "會計"},
        {"key": "客戶交易排行", "label": "客戶交易排行", "group": "會計"},
        {"key": "庫存區",     "label": "庫存區",     "group": "倉儲"},
        {"key": "洗車廠庫存", "label": "洗車廠庫存", "group": "倉儲"},
        {"key": "採購管理",   "label": "採購管理",   "group": "倉儲"},
        {"key": "查詢區",     "label": "查詢區",     "group": "查詢"},
        {"key": "試色記錄分析", "label": "試色記錄分析", "group": "數據"},
        {"key": "薪資管理", "label": "薪資管理", "group": "人力"},
        {"key": "人力查詢", "label": "人力查詢", "group": "人力"},
        {"key": "客戶名單",   "label": "客戶名單",   "group": "設定"},
        {"key": "同步檢查",   "label": "同步檢查",   "group": "設定"},
        {"key": "外部連結",   "label": "外部連結",   "group": "設定"},
    ]

    groups = {}
    for item in MENU_ITEMS:
        groups.setdefault(item["group"], []).append(item)

    if "menu" not in st.session_state:
        st.session_state.menu = "生產單管理"
    render_erp_nav()          # ← 加這行來渲染 sidebar

    st.markdown(
        """
        <style>
        /* ── Sidebar 底色：#23272D ── */
        section[data-testid="stSidebar"] {
            min-width: 210px !important;
            max-width: 210px !important;
            background: #23272D !important;
            border-right: 1px solid rgba(255,255,255,0.08) !important;
        }

        section[data-testid="stSidebar"] .erp-title {
            font-size: 15px;
            font-weight: 700;
            color: #ffffff;
            margin: 0 0 0.25rem 0;
            letter-spacing: 0.5px;
        }
        section[data-testid="stSidebar"] .erp-sub {
            font-size: 10px;
            color: #7fa8d1;
            margin-bottom: 0.8rem;
        }

        /* ── 群組字：偏紅橘 #bf6030 ── */
        section[data-testid="stSidebar"] .erp-group {
            color: #bf6030;
            font-size: 10px;
            letter-spacing: 0.8px;
            margin: 0.5rem 0 0.25rem 0.15rem;
        }

        section[data-testid="stSidebar"] div.stButton > button {
            border-radius: 2px !important;
            text-align: left !important;
            width: 100% !important;
            font-size: 12.5px !important;
            padding: 0.42rem 0.55rem !important;
            border-left: 3px solid transparent !important;
            background: transparent !important;
            color: #b8d0eb !important;
            border-top: 0 !important;
            border-right: 0 !important;
            border-bottom: 0 !important;
            box-shadow: none !important;
            transition: background 0.15s, color 0.15s;
        }
        section[data-testid="stSidebar"] div.stButton > button:hover {
            background: #2d3540 !important;
            color: #ffffff !important;
            border-left-color: #3a8fd4 !important;
        }
        section[data-testid="stSidebar"] div.stButton > button[kind="primary"] {
            background: #c6582f !important;
            color: #ffffff !important;
            border-left-color: #ffb199 !important;
            font-weight: 700 !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.markdown('<div class="erp-title">配方管理系統</div>', unsafe_allow_html=True)
        st.markdown('<div class="erp-sub">v2.2 · ERP Edition</div>', unsafe_allow_html=True)

        for group_name, items in groups.items():
            st.markdown(f'<div class="erp-group">{group_name}</div>', unsafe_allow_html=True)
            for item in items:
                is_active = st.session_state.menu == item["key"]
                btn_kwargs = {
                    "key": f"menu_{item['key']}",
                    "use_container_width": True,
                }
                if is_active:
                    btn_kwargs["type"] = "primary"
        
                if st.button(item["label"], **btn_kwargs):
                    if not is_active:
                        st.session_state.menu = item["key"]
                        st.rerun()

    return st.session_state.menu

            
# ===== 調整整體主內容上方距離 =====
st.markdown("""
    <style>
    /* 利用頂部原本的空白，將 sidebar 右側的主工作區往上收。 */
    @media (min-width: 769px) {
        div[data-testid="stAppViewContainer"] .block-container {
            /* 保留頂部工具列的高度，避免第一層頁籤被裁切。 */
            margin-top: -7rem !important;
        }
    }

    /* 窄螢幕保留必要間距，避免內容被 Streamlit 頂部工具列遮住。 */
    @media (max-width: 768px) {
        div[data-testid="stAppViewContainer"] .block-container {
            margin-top: -1rem !important;
        }
    }

    /* Keep exceptions below the fixed toolbar, even during fragment reruns. */
    div[data-testid="stAppViewContainer"] .block-container:has([data-testid="stException"]) {
        margin-top: 0 !important;
        padding-top: 4.5rem !important;
    }
    </style>
""", unsafe_allow_html=True)

# 重新套用主題，確保切換任何功能分頁後仍維持紫色主題樣式
apply_modern_style()

# ================= 共用 Google Sheet 穩定寫入工具 =================
def safe_append_row(ws, row_values):
    clean_row = ["" if v is None else str(v) for v in row_values]
    ws.append_row(clean_row, value_input_option="USER_ENTERED")
    cache = st.session_state.get("_sheet_values_cache", {}).get(ws.title)
    if cache and cache.get("values"):
        updated_values = [row[:] for row in cache["values"]]
        updated_values.append(clean_row)
        _set_sheet_values_cache(ws.title, updated_values)
    else:
        invalidate_sheet_cache(ws.title)

def safe_update_cell(ws, row, col, value):
    """
    穩定版單格更新（取代 update_cell）

    gspread 的 Spreadsheet.batch_update 是 Google Sheets 結構更新 API，
    不能用來寫入儲存格值；單格值更新需透過 Worksheet 的 values
    batch update，避免送出錯誤 body 造成 APIError。
    """
    clean_value = "" if value is None else str(value)
    a1_range = gspread.utils.rowcol_to_a1(row, col)
    ws.batch_update(
        [{"range": a1_range, "values": [[clean_value]]}],
        value_input_option="USER_ENTERED",
    )

    cache = st.session_state.get("_sheet_values_cache", {}).get(ws.title)
    if cache and cache.get("values"):
        updated_values = [cached_row[:] for cached_row in cache["values"]]
        while len(updated_values) < row:
            updated_values.append([])
        while len(updated_values[row - 1]) < col:
            updated_values[row - 1].append("")
        updated_values[row - 1][col - 1] = clean_value
        _set_sheet_values_cache(ws.title, updated_values)
    else:
        invalidate_sheet_cache(ws.title)

# ===== 在最上方定義函式 =====
# ===== 新增：代工單摘要卡片 + 狀態標籤 =====
# 放在檔案裡任意函式定義區（例如 render_paginated_df 旁邊）即可，只需定義一次。
def render_metric_cards(items):
    accent_style = {
        "neutral": {"fg": "#ffffff", "sub": "#9fb6cc"},
        "accent":  {"fg": "#65b5e2", "sub": "#e0a687"},
        "warn":    {"fg": "#e6ab02", "sub": "#c9a24a"},
    }
    cols = st.columns(len(items))
    for col, (label, value, accent) in zip(cols, items):
        s = accent_style.get(accent, accent_style["neutral"])
        col.markdown(f"""
        <style>
        [data-testid="stMarkdownContainer"]:has(> .summary-metric-card) {{
            margin-bottom: 0;
        }}
        </style>
        <div class="summary-metric-card" style="background:#0d1b2a;border:1px solid rgba(255,255,255,0.08);
                    border-radius:10px;padding:10px 14px;">
            <div style="font-size:11px;color:{s['sub']};margin-bottom:4px;">{label}</div>
            <div style="font-size:18px;font-weight:700;color:{s['fg']};">{value}</div>
        </div>
        """, unsafe_allow_html=True)

# ===== 更新版：代工單卡片改為方塊網格排列 + 長內容可展開 =====
# 取代原本的 render_oem_status_cards 函式（整個函式覆蓋掉即可）

def render_oem_status_cards(df, df_order=None, show_preview=False):
    """把代工單 DataFrame 渲染成網格卡片；內容較長的欄位收進可展開區塊。

    若有傳入 df_order（生產單）且 show_preview=True，
    每張卡片右下角會多一顆小小的「👁 預覽」按鈕；點下去會直接彈出對應生產單的
    配方內容、備註等，不需要再切回「生產單管理」分頁。show_preview 預設 False，
    也就是預覽按鈕預設完全不顯示，交由外層的滑動開關控制是否開啟。"""

    from utils.production_order_repository import production_order_recipe_rows

    status_style = {
        "⏳ 未載回": {"bg": "rgba(230,171,2,0.15)",  "fg": "#e6ab02", "border": "rgba(230,171,2,0.35)"},
        "🏭 在廠內": {"bg": "rgba(58,141,214,0.15)", "fg": "#5aa9e6", "border": "rgba(58,141,214,0.35)"},
        "🔄 進行中": {"bg": "rgba(52,135,182,0.18)",  "fg": "#65b5e2", "border": "rgba(52,135,182,0.40)"},
        "✅ 已結案": {"bg": "rgba(45,163,95,0.15)",  "fg": "#4fd17a", "border": "rgba(45,163,95,0.35)"},
    }
    default_style = {"bg": "rgba(255,255,255,0.06)", "fg": "#cfd8e3", "border": "rgba(255,255,255,0.15)"}

    if df.empty:
        st.info("目前沒有符合條件的代工單")
        return

    # ===== 摘要卡片（各狀態筆數）維持不變 =====
    counts = df["狀態"].value_counts()
    summary_cols = st.columns(len(status_style))
    for col, (label, style) in zip(summary_cols, status_style.items()):
        n = int(counts.get(label, 0))
        col.markdown(f"""
        <div style="background:#0d1b2a;border:1px solid {style['border']};border-radius:10px;
                    padding:10px 12px;text-align:center;">
            <div style="font-size:11px;color:#9fb6cc;margin-bottom:4px;">{label}</div>
            <div style="font-size:20px;font-weight:700;color:{style['fg']};">{n}</div>
        </div>
        """, unsafe_allow_html=True)

    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)

    can_preview = df_order is not None and "生產單號" in df.columns

    # ===== 卡片網格：改用 st.columns 排版，讓每張卡片可以嵌入真正的預覽按鈕 =====
    cards_per_row = 3
    card_rows = df.to_dict("records")
    order_by_number = {}
    if show_preview and can_preview and "生產單號" in df_order.columns:
        for position, order_number in enumerate(df_order["生產單號"].astype(str).str.strip()):
            order_by_number.setdefault(order_number, position)

    for start in range(0, len(card_rows), cards_per_row):
        cols = st.columns(cards_per_row)
        chunk = card_rows[start:start + cards_per_row]
        for row_pos, (col, row) in enumerate(zip(cols, chunk), start):
            with col:
                s = status_style.get(row.get("狀態", ""), default_style)

                delivery_text = str(row.get("送達日期及數量", "") or "").strip()
                return_text   = str(row.get("載回日期及數量", "") or "").strip()
                has_extra = (
                    (delivery_text and delivery_text != "（無送達紀錄）") or
                    (return_text and return_text != "（無載回紀錄）")
                )

                extra_html = ""
                if has_extra:
                    extra_lines = ""
                    if delivery_text:
                        extra_lines += f"<div style='margin-bottom:4px;'><b>送達：</b>{delivery_text.replace(chr(10), '<br>')}</div>"
                    if return_text:
                        extra_lines += f"<div><b>載回：</b>{return_text.replace(chr(10), '<br>')}</div>"
                    extra_html = f"""
                    <details style="margin-top:6px;">
                        <summary style="font-size:11px;color:#5aa9e6;cursor:pointer;">更多紀錄</summary>
                        <div style="font-size:11px;color:#9fb6cc;margin-top:6px;line-height:1.6;">
                            {extra_lines}
                        </div>
                    </details>
                    """

                card_html = f"""
                <div style="background:#0d1b2a;border:1px solid rgba(255,255,255,0.08);border-radius:10px;
                            padding:12px 14px;margin-bottom:6px;">
                    <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:6px;">
                        <div style="font-size:13px;color:#ffffff;font-weight:600;">
                            {row.get('配方編號','')}
                            <span style="color:#8fd6c4;font-weight:500;">　{row.get('顏色','')}</span>
                        </div>
                        <div style="font-size:11px;font-weight:600;padding:2px 9px;border-radius:999px;
                                    background:{s['bg']};color:{s['fg']};border:1px solid {s['border']};
                                    white-space:nowrap;margin-left:8px;">
                            {row.get('狀態','')}
                        </div>
                    </div>
                    <div style="font-size:12px;color:#cfd8e3;margin-bottom:2px;">
                        {row.get('代工單號','')}　|　{row.get('客戶名稱','')}
                    </div>
                    <div style="font-size:11.5px;color:#9fb6cc;margin-bottom:6px;">
                        {row.get('代工廠名稱','')}
                    </div>
                    <div style="font-size:11.5px;color:#9fb6cc;">
                        代工 {row.get('代工數量','')}　目標 {row.get('目標載回','')}
                    </div>
                    <div style="font-size:11.5px;color:#9fb6cc;">
                        {row.get('差異','')}
                    </div>
                    {extra_html}
                </div>
                """
                card_html = "\n".join(line.strip() for line in card_html.split("\n"))
                st.markdown(card_html, unsafe_allow_html=True)

                # ===== 👁 生產單內容預覽（不切換分頁；預設隱藏，由外層滑動開關控制）=====
                if show_preview and can_preview:
                    production_order_no = str(row.get("生產單號", "") or "").strip()

                    if production_order_no:
                        # 標籤文字統一顯示「👁 預覽」，但用看不見的零寬字元讓每顆按鈕
                        # 的底層文字略有不同，避免舊版 Streamlit 在迴圈中對同名按鈕
                        # 判定成「重複元件」而報錯（畫面上完全看不出差異）。
                        invisible_suffix = "\u200b" * (row_pos + 1)
                        popover_label = "👁 預覽" + invisible_suffix

                        # 靠右排列：用空白欄位把按鈕推到卡片右下角
                        _, btn_col = st.columns([2, 1])
                        with btn_col:
                            try:
                                popover_ctx = st.popover(popover_label, use_container_width=False)
                            except TypeError:
                                # 少數較舊版本的 st.popover 不支援 use_container_width 參數
                                popover_ctx = st.popover(popover_label)

                            with popover_ctx:
                                order_position = order_by_number.get(production_order_no)

                                if order_position is None:
                                    st.info(f"⚠️ 找不到對應的生產單（{production_order_no}）")
                                else:
                                    order_dict = df_order.iloc[order_position].to_dict()
                                    order_dict = {
                                        k: "" if v is None or pd.isna(v) else str(v)
                                        for k, v in order_dict.items()
                                    }
                                    recipe_row, additional_recipes = production_order_recipe_rows(order_dict)

                                    st.caption(
                                        f"生產單 {production_order_no}｜{order_dict.get('顏色','')}｜"
                                        f"{order_dict.get('客戶名稱','')}"
                                    )
                                    if not recipe_row:
                                        st.warning("缺少原始主配方紀錄，無法核對當時的用量。")
                                        continue
                                    if additional_recipes is None:
                                        st.warning("缺少原始附加配方紀錄，以下僅顯示主配方。")
                                    preview_text = generate_order_preview_text(
                                        order_dict, recipe_row, additional_recipes, show_additional_ids=True
                                    )
                                    preview_content = preview_text.removeprefix("```\n").removesuffix("\n```")
                                    preview_content = re.sub(
                                        r"(?m)^料(?= {2,}-?\d)",
                                        '<span class="oem-total-label">料</span>',
                                        html_escape.escape(preview_content),
                                    )
                                    st.html(
                                        '<pre class="oem-order-preview" tabindex="0" aria-label="生產單預覽">'
                                        f'{preview_content}</pre>'
                                    )
    
def render_paginated_df(df, key_prefix, page_size=5, use_container_width=True):
    if df is None or df.empty:
        render_empty_state("目前無資料")
        return
    total = len(df)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page_key = f"{key_prefix}_page"
    if page_key not in st.session_state:
        st.session_state[page_key] = 1
    st.session_state[page_key] = min(max(1, st.session_state[page_key]), total_pages)

    start = (st.session_state[page_key] - 1) * page_size
    end = start + page_size
    st.dataframe(customer_display.frame(df.iloc[start:end]), use_container_width=use_container_width)

    render_pagination_bar(
        page_key=page_key,
        total_pages=total_pages,
        total_rows=total,
        key_prefix=key_prefix, page_size=page_size
    )

def render_search_summary(total_rows, extra=""):
    """搜尋結果統計列。只在有輸入搜尋條件時呼叫，取代原本各頁籤各自的 st.info(f"🔍 搜尋結果...")。"""
    extra_html = f"　·　{extra}" if extra else ""
    st.markdown(f"""
    <div style="font-size:12px;color:#9fb6cc;margin:2px 0 10px;">
        🔍 共 <span style="color:#ffffff;font-weight:600;">{total_rows}</span> 筆符合{extra_html}
    </div>
    """, unsafe_allow_html=True)


def render_empty_state(message, hint=""):
    """查無資料的空狀態卡片。取代散落各頁籤的 st.info("查無符合...") / st.warning("查無符合...")。"""
    hint_html = f"<div style='font-size:11.5px;color:#6f8299;margin-top:4px;'>{hint}</div>" if hint else ""
    st.markdown(f"""
    <div style="background:#0d1b2a;border:1px solid rgba(255,255,255,0.08);border-radius:10px;
                padding:22px 16px;text-align:center;margin:6px 0;">
        <div style="font-size:13px;color:#9fb6cc;">{message}</div>
        {hint_html}
    </div>
    """, unsafe_allow_html=True)


def render_pagination_bar(page_key, total_pages, total_rows, limit_key=None, limit_options=None, key_prefix="", page_size=None):
    """Compact shared navigation; advanced controls remain available in settings."""
    from utils.list_ui import render_compact_pagination
    render_compact_pagination(page_key, total_pages, total_rows, limit_key, limit_options, key_prefix, page_size)


def set_form_style():
    st.markdown("""
    <style>
    /* text_input placeholder */
    div.stTextInput > div > div > input::placeholder {
        color: #999999;
        font-size: 13px;
    }

    /* selectbox placeholder */
    div.stSelectbox > div > div > div.css-1wa3eu0-placeholder {
        color: #999999;
        font-size: 13px;
    }

    /* selectbox 選中後文字 */
    div.stSelectbox > div > div > div.css-1uccc91-singleValue {
        font-size: 14px;
        color: #000000;
    }
    </style>
    """, unsafe_allow_html=True)

# ===== 呼叫一次，套用全程式 =====
set_form_style()

# ======== Helper Functions for Recipe Management =========
def fix_leading_zero(x):
    """補足前導零（僅針對純數字且長度<4的字串）"""
    x = str(x).strip()
    if x.isdigit() and len(x) < 4:
        x = x.zfill(4)
    return x.upper()

def normalize_search_text(text):
    """標準化搜尋文字"""
    return fix_leading_zero(clean_powder_id(text))

def split_search_keywords(raw_text):
    """拆解多條件關鍵字，支援逗號/頓號/分號/空白。"""
    text = str(raw_text or "").strip()
    if not text:
        return []
    return [t.strip() for t in re.split(r"[，,、;\s\n\t]+", text) if t.strip()]

def matches_all_keywords(target_text, keywords):
    """文字是否符合多條件 AND 關鍵字（不分大小寫）。"""
    if not keywords:
        return True
    haystack = str(target_text or "").lower()
    for kw in keywords:
        needle = str(kw or "").strip().lower()
        if needle and needle not in haystack:
            return False
    return True

def filter_df_by_keywords(df, keywords, searchable_cols):
    """DataFrame 多條件 AND 搜尋：每個關鍵字都需命中任一指定欄位。"""
    if df is None or df.empty or not keywords:
        return df

    filtered_df = df.copy()
    for kw in keywords:
        per_kw_mask = pd.Series(False, index=filtered_df.index)
        for col in searchable_cols:
            if col not in filtered_df.columns:
                continue
            per_kw_mask = per_kw_mask | filtered_df[col].astype(str).str.contains(
                kw, case=False, na=False, regex=False
            )
        filtered_df = filtered_df[per_kw_mask]
        if filtered_df.empty:
            break
    return filtered_df

def safe_float_convert(value, default=0.0):
    """安全地將值轉換為浮點數"""
    if pd.isna(value) or value == '' or value is None:
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def calculate_production_package_total_kg(order, is_colorant=False):
    """Return the actual kilograms represented by a production order's packages."""
    unit_multiplier = 100 if is_colorant else 1
    return sum(
        safe_float_convert(order.get(f"包裝重量{i}", ""), 0.0)
        * safe_float_convert(order.get(f"包裝份數{i}", ""), 0.0)
        * unit_multiplier
        for i in range(1, 5)
    )

def safe_int_convert(value, default=0):
    """安全地將值轉換為整數"""
    if pd.isna(value) or value == '' or value is None:
        return default
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return default

def safe_str_convert(value, default=''):
    """安全地將值轉換為字符串"""
    if pd.isna(value) or value is None:
        return default
    return str(value).strip()

def safe_str(val):
    """安全字串轉換"""
    return "" if val is None else str(val)

def safe_float(val):
    """安全浮點數轉換"""
    try:
        return float(val)
    except:
        return 0

def fmt_num(val, digits=2):
    """格式化數字"""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "0"
    return f"{num:.{digits}f}".rstrip("0").rstrip(".")

def parse_pack_value(raw_val):
    """將包裝重量/份數轉為數值，容忍包含單位或符號的輸入（例如 30K、25kg、1,200）。"""
    from utils.production_consumption import parse_pack_value as parse_value
    return parse_value(raw_val)

def calc_packs_total_kg(order_row):
    """依生產單包裝重量/份數，計算總包裝量（kg）。"""
    from utils.production_consumption import package_total
    return package_total(order_row)

def colorant_shipment_display_multiplier(order_row):
    """Return the display multiplier for colorant package weights.

    Existing orders did not store this field and historically used 100 kg per
    entered unit, so a missing value deliberately keeps that behaviour.
    """
    mode = str(
        order_row.get("出貨數量顯示方式", "")
        or order_row.get("色母數量模式", "")
        or ""
    ).strip()
    return 1 if mode == "實際公斤（1 = 1kg）" else 100

def calculate_shipment_display(order_row):
    """Format packages using recorded details and fill gaps on older orders."""
    from utils.production_order_repository import production_order_recipe_rows

    if not str(order_row.get("配方編號", "") or "").strip():
        return ""

    recipe, _ = production_order_recipe_rows(order_row)
    unit = str(recipe.get("計量單位") or order_row.get("計量單位")
               or order_row.get("_package_recipe_unit") or "").strip().lower()
    category = str(recipe.get("色粉類別") or order_row.get("色粉類別")
                   or order_row.get("_package_recipe_category") or "").strip()

    if unit == "kg" and category == "色母":
        multiplier = colorant_shipment_display_multiplier(order_row)
        label = "K" if multiplier == 100 else "kg"
    else:
        multiplier = {"包": 25, "桶": 100, "kg": 1}.get(unit, 1)
        label = {"包": "K", "桶": "K", "kg": "kg"}.get(unit, "")

    results = []
    for i in range(1, 5):
        weight = parse_pack_value(order_row.get(f"包裝重量{i}", 0))
        count = parse_pack_value(order_row.get(f"包裝份數{i}", 0))
        if weight > 0 and count > 0:
            show_weight = weight * multiplier if label == "K" else weight
            results.append(f"{fmt_num(show_weight, 2)}{label}*{fmt_num(count, 2)}")
    return " + ".join(results)

def reset_production_order_draft_state(session_state, new_order_no, new_recipe_code, *, force=False):
    """Clear recipe-dependent widgets when the production-order draft changes.

    A newly selected recipe can receive the same next order number as the previous
    unsaved draft.  The recipe code therefore has to be part of the identity check;
    otherwise Streamlit keeps values belonging to the previously selected recipe.
    """
    previous_order = session_state.get("new_order") or {}
    same_draft = (
        str(previous_order.get("生產單號", "")).strip() == str(new_order_no).strip()
        and str(previous_order.get("配方編號", "")).strip() == str(new_recipe_code).strip()
    )
    if same_draft and not force:
        return False

    recipe_widget_keys = (
        "form_remark_tab1",
        "form_color_tab1",
        "form_pantone_tab1",
        "form_raw_material_tab1",
        "form_important_note_tab1",
        "form_total_category_tab1",
        "form_unit_tab1",
        "form_ratio_tab1",
        "form_colorant_quantity_mode_tab1",
    )
    for key in recipe_widget_keys:
        session_state.pop(key, None)
    for i in range(1, 5):
        session_state.pop(f"form_weight{i}_tab1", None)
        session_state.pop(f"form_count{i}_tab1", None)
    for key in list(session_state.keys()):
        if key.startswith(("form_main_color_", "form_add_color_")):
            session_state.pop(key, None)

    # Remove the old draft object as well as its widget values.  Clearing only the
    # widgets is not sufficient after a save: on the next rerun Streamlit can seed
    # the newly-created widgets again from ``new_order`` (including its package
    # values) before the replacement recipe has become the active draft.
    session_state["new_order"] = None
    session_state["production_package_form_revision"] = session_state.get("production_package_form_revision", 0) + 1
    session_state["show_confirm_panel"] = False
    session_state["downloaded_html_tab1"] = False
    session_state["new_order_saved"] = False
    session_state.pop("recipe_init_done", None)
    session_state.pop("recipe_row_cache", None)
    session_state.pop("last_saved_order_snapshot", None)
    session_state.pop("saved_label_snapshot", None)
    return True


def initialize_production_order_recipe_widgets(session_state, order, recipe_row):
    """Seed recipe-dependent widgets once for a newly selected recipe.

    Streamlit keeps the value already stored under a widget key and ignores the
    widget's ``value=`` argument on later reruns.  Seeding these keys from the
    selected recipe (instead of pre-creating them as empty strings) prevents a
    valid recipe value, such as its color, from appearing blank in a new order.
    """
    if session_state.get("recipe_init_done", False):
        return False

    defaults = {
        "form_color_tab1": order.get("顏色", recipe_row.get("顏色", "")),
        "form_pantone_tab1": order.get(
            "Pantone 色號", recipe_row.get("Pantone色號", "")
        ),
        "form_raw_material_tab1": order.get("原料", ""),
        "form_remark_tab1": order.get("備註", recipe_row.get("備註", "")),
        "form_important_note_tab1": order.get(
            "重要提醒", recipe_row.get("重要提醒", "")
        ),
        "form_total_category_tab1": order.get(
            "合計類別", recipe_row.get("合計類別", "")
        ),
    }
    for key, value in defaults.items():
        session_state[key] = "" if value is None else str(value)

    session_state["recipe_init_done"] = True
    return True


PRODUCTION_ORDER_EDIT_WIDGET_KEYS = (
    "edit_customer_name_tab3",
    "edit_color_tab3",
    "edit_remark_tab3",
    "edit_colorant_quantity_mode_tab3",
)


def clear_production_order_edit_state(session_state):
    """Close Tab 3's lower editor and discard values belonging to its old order."""
    session_state["show_edit_panel"] = False
    session_state["editing_order"] = None
    for key in PRODUCTION_ORDER_EDIT_WIDGET_KEYS:
        session_state.pop(key, None)
    for i in range(1, 5):
        session_state.pop(f"edit_packing_weight_tab3_{i}", None)
        session_state.pop(f"edit_packing_count_tab3_{i}", None)
    for key in (
        "pending_order_update_tab3",
        "pending_oem_sync_qty_tab3",
        "pending_oem_sync_old_qty_tab3",
    ):
        session_state.pop(key, None)


def sync_selected_production_order_state(
    session_state, selected_order_no, selected_order=None
):
    """Keep the open lower editor synchronized with the newly selected order."""
    selected_order_no = str(selected_order_no or "").strip()
    editing_order = session_state.get("editing_order") or {}
    editing_order_no = str(editing_order.get("生產單號", "")).strip()
    if editing_order_no and editing_order_no != selected_order_no:
        if session_state.get("show_edit_panel") and selected_order is not None:
            begin_production_order_edit(session_state, selected_order)
        else:
            clear_production_order_edit_state(session_state)

    lifecycle_order_no = str(
        session_state.get("confirm_order_lifecycle_id", "") or ""
    ).strip()
    if lifecycle_order_no and lifecycle_order_no != selected_order_no:
        session_state.pop("confirm_order_lifecycle_id", None)

    session_state["selected_order_no_tab3"] = selected_order_no


def begin_production_order_edit(session_state, order):
    """Open Tab 3's editor with widget state seeded from the selected order."""
    clear_production_order_edit_state(session_state)
    order = dict(order)
    session_state["editing_order"] = order
    session_state["show_edit_panel"] = True
    session_state["edit_customer_name_tab3"] = order.get("客戶名稱", "") or ""
    session_state["edit_color_tab3"] = order.get("顏色", "") or ""
    session_state["edit_remark_tab3"] = order.get("備註", "") or ""
    session_state["edit_colorant_quantity_mode_tab3"] = (
        order.get("出貨數量顯示方式") or order.get("色母數量模式")
    ) == "實際公斤（1 = 1kg）"
    for i in range(1, 5):
        session_state[f"edit_packing_weight_tab3_{i}"] = (
            order.get(f"包裝重量{i}", "") or ""
        )
        session_state[f"edit_packing_count_tab3_{i}"] = (
            order.get(f"包裝份數{i}", "") or ""
        )


def generate_recipe_preview_text(order, recipe_row, show_additional_ids=True, recipe_frame=None):
    """生成配方預覽文字（用於生產單）"""
    from utils.recipe_page_data import recipe_is_inactive
    html_text = "⚠️ 停用配方\n\n" if recipe_is_inactive(recipe_row) else ""
    
    # 主配方基本資訊
    html_text += f"編號：{safe_str(recipe_row.get('配方編號'))}  "
    html_text += f"顏色：{safe_str(recipe_row.get('顏色'))}  "
    proportions = " / ".join([safe_str(recipe_row.get(f"比例{i}", "")) 
                              for i in range(1,4) if safe_str(recipe_row.get(f"比例{i}", ""))])
    html_text += f"比例：{proportions}  "
    html_text += f"計量單位：{safe_str(recipe_row.get('計量單位',''))}  "
    html_text += f"Pantone：{safe_str(recipe_row.get('Pantone色號',''))}\n\n"

    is_colorant_base = safe_str(recipe_row.get("色粉類別")) == "色母"

    # 主配方色粉列（色母改用下方「色母專用預覽」，這裡不重複印）
    colorant_weights = [safe_float(recipe_row.get(f"色粉重量{i}",0)) for i in range(1,9)]
    powder_ids = [safe_str(recipe_row.get(f"色粉編號{i}","")) for i in range(1,9)]
    if not is_colorant_base:
        for pid, wgt in zip(powder_ids, colorant_weights):
            if pid and wgt > 0:
                html_text += pid.ljust(12) + fmt_num(wgt) + "\n"

        # 主配方合計列
        total_label = safe_str(recipe_row.get("合計類別","="))
        net_weight = safe_float(recipe_row.get("淨重",0))
        if net_weight > 0:
            html_text += "_"*40 + "\n"
            html_text += total_label.ljust(12) + fmt_num(net_weight) + "\n"
    else:
        net_weight = safe_float(recipe_row.get("淨重",0))

    # 備註列
    note = safe_str(recipe_row.get("備註"))
    if note and not is_colorant_base:
        html_text += f"備註 : {note}\n"

    # 附加配方
    if recipe_frame is not None or "df_recipe" in st.session_state:
        df_recipe = recipe_frame if recipe_frame is not None else st.session_state.df_recipe
        main_code = safe_str(order.get("配方編號",""))
        if main_code and not df_recipe.empty:
            additional_recipe_rows = df_recipe[
                (df_recipe["配方類別"]=="附加配方") &
                (df_recipe["原始配方"].astype(str).str.strip() == main_code)
            ].to_dict("records")
        else:
            additional_recipe_rows = []

        if additional_recipe_rows:
            html_text += "\n=== 附加配方 ===\n"
            for idx, sub in enumerate(additional_recipe_rows,1):
                if show_additional_ids:
                    html_text += f"附加配方 {idx}：{safe_str(sub.get('配方編號'))}\n"
                else:
                    html_text += f"附加配方 {idx}\n"
                if recipe_is_inactive(sub):
                    html_text += "⚠️ 停用配方\n"
                sub_colorant_weights = [safe_float(sub.get(f"色粉重量{i}",0)) for i in range(1,9)]
                sub_powder_ids = [safe_str(sub.get(f"色粉編號{i}","")) for i in range(1,9)]
                for pid, wgt in zip(sub_powder_ids, sub_colorant_weights):
                    if pid and wgt > 0:
                        html_text += pid.ljust(12) + fmt_num(wgt) + "\n"
                total_label_sub = safe_str(sub.get("合計類別","=")) or "="
                net_sub = safe_float(sub.get("淨重",0))
                if net_sub > 0:
                    html_text += "_"*40 + "\n"
                    html_text += total_label_sub.ljust(12) + fmt_num(net_sub) + "\n"
        # 色母專用
        if is_colorant_base:
            html_text += "\n色母專用預覽：\n"
            for pid, wgt in zip(powder_ids, colorant_weights):
                if pid and wgt > 0:
                    html_text += f"{pid.ljust(8)}{fmt_num(wgt).rjust(8)}\n"
            total_colorant = net_weight - sum(colorant_weights)
            if total_colorant > 0:
                category = safe_str(recipe_row.get("合計類別", "料"))
                html_text += f"{category.ljust(8)}{fmt_num(total_colorant).rjust(8)}\n"
            if note:
                html_text += f"\n備註 : {note}\n"
    
        return "```\n" + html_text.strip() + "\n```"

# ===== 自訂函式：產生生產單列印格式 =====      
def generate_production_order_print(
    order,
    recipe_row,
    additional_recipe_rows=None,
    show_additional_ids=True,
    include_remark=True
):
    if recipe_row is None:
        recipe_row = {}

    category = order.get("色粉類別", "").strip()  # 確保先賦值
    
    unit = recipe_row.get("計量單位", "kg")
    ratio = recipe_row.get("比例3", "")
    total_type = recipe_row.get("合計類別", "").strip()
    # ✅ 舊資料相容處理：「原料」統一轉成「料」
    if total_type == "原料":
        total_type = "料"
    
    powder_label_width = 12
    pack_col_width = 11
    number_col_width = 6
    column_offsets = [1, 5, 5, 5]
    total_offsets = [1.3, 5, 5, 5]

    def total_label_html(value):
        from html import escape
        # Use the surrounding numeric font size for both the label and its width.
        # CJK glyphs and space padding do not share the same character width.
        return (f"<b class='production-total-label' style='display:inline-block; "
                f"width:{powder_label_width}ch; font-size:inherit; line-height:inherit'>"
                f"{escape(str(value))}</b>")
    
    packing_weights = [
        float(order.get(f"包裝重量{i}", 0)) if str(order.get(f"包裝重量{i}", "")).replace(".", "", 1).isdigit() else 0
        for i in range(1, 5)
    ]
    packing_counts = [
        float(order.get(f"包裝份數{i}", 0)) if str(order.get(f"包裝份數{i}", "")).replace(".", "", 1).isdigit() else 0
        for i in range(1, 5)
    ]

    # 這裡初始化 colorant_ids 和 colorant_weights
    colorant_ids = [recipe_row.get(f"色粉編號{i+1}", "") for i in range(8)]
    colorant_weights = []
    for i in range(8):
        try:
            val_str = recipe_row.get(f"色粉重量{i+1}", "") or "0"
            val = float(val_str)
        except:
            val = 0.0
        colorant_weights.append(val)
    
    multipliers = packing_weights
    
    # 合計列
    try:
        net_weight = float(recipe_row.get("淨重", 0))
    except:
        net_weight = 0.0
    
    lines = []
    lines.append("")
    
    # 配方資訊列（flex 平均分配 + 長文字自動撐開）
    recipe_id = recipe_row.get('配方編號', '')
    color = order.get('顏色', '')
    pantone = order.get('Pantone 色號', '').strip()

    # 有 Pantone 才印出
    pantone_part = (
        f"<div style='flex:1; min-width:80px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;'>Pantone：{pantone}</div>"
        if pantone else ""
    )

    # 固定欄位平均分配
    recipe_part = f"<div style='flex:1; min-width:80px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;'>編號：<b>{recipe_id}</b></div>"
    color_part = f"<div style='flex:1; min-width:80px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;'>顏色：{color}</div>"
    ratio_part = f"<div style='flex:1; min-width:80px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;'>比例：{ratio} g/kg</div>"

    # 組合整行
    info_line = (
        f"<div style='display:flex; font-size:20px; font-family:Arial; align-items:center; gap:12px;'>"
        f"{recipe_part}{color_part}{ratio_part}{pantone_part}"
        f"</div>"
    )
    lines.append(info_line)
    # lines.append("")
    
    # Display-only fallback for older orders; keep calculation category unchanged.
    package_category = category or str(recipe_row.get("色粉類別") or "").strip()
    package_display_multiplier = (
        colorant_shipment_display_multiplier(order) if package_category == "色母" else None
    )

    # 包裝列
    pack_line = []
    for i in range(4):
        w = packing_weights[i]
        c = packing_counts[i]
        if w > 0 or c > 0:
            if package_category == "色母":
                if package_display_multiplier == 1:
                    unit_str = f"{w:g}K"
                else:
                    real_w = w * package_display_multiplier
                    unit_str = f"{int(real_w)}K" if real_w == int(real_w) else f"{real_w:.1f}K"
            elif unit == "包":
                real_w = w * 25
                unit_str = f"{int(real_w)}K" if real_w == int(real_w) else f"{real_w:.1f}K"
            elif unit == "桶":
                real_w = w * 100
                unit_str = f"{int(real_w)}K" if real_w == int(real_w) else f"{real_w:.1f}K"
            else:
                real_w = w
                # 轉成字串後去掉多餘的 0 和小數點
                unit_str = f"{real_w:.2f}".rstrip("0").rstrip(".") + "kg"
        
            count_str = str(int(c)) if c == int(c) else str(c)
            text = f"{unit_str} × {count_str}"
            pack_line.append(f"{text:<{pack_col_width}}")
        else:
            pack_line.append(" " * pack_col_width)
        
    packing_indent = " " * 14
    lines.append(f"<b>{packing_indent + ''.join(pack_line)}</b>")
                                    
    # 主配方色粉列
    for idx in range(8):
        c_id = colorant_ids[idx]
        c_weight = colorant_weights[idx]
        if not c_id:
            continue
        row = f"<b>{str(c_id or '').ljust(powder_label_width)}</b>"
        for i in range(4):
            val = c_weight * multipliers[i] if multipliers[i] > 0 else 0
            val_str = (
                str(int(val)) if val.is_integer() else f"{val:.3f}".rstrip('0').rstrip('.')
            ) if val else ""
            padding = " " * max(0, int(round(column_offsets[i])))
            # 數字用加 class 的 <b> 包起來
            row += padding + f"<b class='num'>{val_str:>{number_col_width}}</b>"
        lines.append(row)
        
    # 橫線：只有非色母類別才顯示
    category = (order.get("色粉類別") or "").strip()
    if category != "色母":
        lines.append("＿" * 28)
                    
    # 合計列
    total_offsets = [1, 5, 5, 5]  # 第一欄前空 2、第二欄前空 4、依此類推
    if total_type == "" or total_type == "無":
        total_type_display = total_label_html("=")
    elif category == "色母":
        total_type_display = total_label_html("料")
    else:
        total_type_display = total_label_html(total_type)
        
    total_line = total_type_display
        
    for i in range(4):
        result = 0
        if category == "色母":
            pigment_total = sum(colorant_weights)
            result = (net_weight - pigment_total) * multipliers[i] if multipliers[i] > 0 else 0
        else:
            result = net_weight * multipliers[i] if multipliers[i] > 0 else 0
        
        val_str = f"{result:.3f}".rstrip('0').rstrip('.') if result else ""
        padding = " " * max(0, int(round(total_offsets[i])))
        total_line += padding + f"<b class='num'>{val_str:>{number_col_width}}</b>"
        
    lines.append(total_line)
           
    # 多筆附加配方列印
    if additional_recipe_rows and isinstance(additional_recipe_rows, list):
        # Session state and older saved orders can contain stale scalar values in
        # this list.  Only recipe-like rows support the field lookups below.
        valid_additional_rows = [
            sub for sub in additional_recipe_rows
            if callable(getattr(sub, "get", None))
        ]
        for idx, sub in enumerate(valid_additional_rows, 1):
            lines.append("")
            if show_additional_ids:
                lines.append(f"附加配方 {idx}：{sub.get('配方編號', '')}")
            else:
                lines.append(f"附加配方 {idx}")
    
            add_ids = [sub.get(f"色粉編號{i+1}", "") for i in range(8)]
            add_weights = []
            for i in range(8):
                try:
                    val = float(sub.get(f"色粉重量{i+1}", 0) or 0)
                except:
                    val = 0.0
                add_weights.append(val)
    
            # 色粉列
            for i in range(8):
                c_id = add_ids[i]
                if not c_id:
                    continue
                row = c_id.ljust(powder_label_width)
                for j in range(4):
                    val = add_weights[i] * multipliers[j] if multipliers[j] > 0 else 0
                    val_str = (
                        str(int(val)) if val.is_integer() else f"{val:.3f}".rstrip('0').rstrip('.')
                    ) if val else ""
                    padding = " " * max(0, int(round(column_offsets[j])))
                    row += padding + f"<b>{val_str:>{number_col_width}}</b>"
                lines.append(row)

            # 橫線：加在附加配方合計列上方
            line_length = powder_label_width + sum([number_col_width + int(round(column_offsets[j])) for j in range(4)])
            lines.append("―" * line_length)
   
            # ✅ 合計列 (附加配方專用)
            sub_total_type = (sub.get("合計類別", "") or "").strip()
            sub_net_weight = float(sub.get("淨重", 0) or 0)
            
            if sub_total_type == "" or sub_total_type == "無":
                sub_total_type_display = total_label_html("=")
            
            elif category == "色母":
                sub_total_type_display = total_label_html("料")
            
            elif sub_total_type == "其他":
                sub_total_type_display = total_label_html("其他")
            
            else:
                sub_total_type_display = total_label_html(sub_total_type)
            
            sub_total_line = sub_total_type_display
            
            for j in range(4):
                val = sub_net_weight * multipliers[j] if multipliers[j] > 0 else 0
                val_str = (
                    str(int(val)) if val.is_integer() else f"{val:.3f}".rstrip('0').rstrip('.')
                ) if val else ""
                padding = " " * max(0, int(round(column_offsets[j])))
                sub_total_line += padding + f"<b class='num'>{val_str:>{number_col_width}}</b>"
            
            lines.append(sub_total_line)
    
    # ---------- 備註（自動判斷是否印出） ----------
    remark_text = order.get("備註", "").strip()
    if include_remark and remark_text:  # 有輸入內容才印出
        lines.append("")
        lines.append("")  # 只在有備註時多留空行
        lines.append(f"備註 : {remark_text}")

    return "<br>".join(lines)

# --------------- 新增：列印專用 HTML 生成函式 ---------------
def generate_order_preview_text(order, recipe_row, additional_recipe_rows, show_additional_ids=True):
    """共用的生產單預覽文字產生器（配方內容＋備註）。
    原本只有「生產單管理」分頁內部使用，抽成全域函式後，
    「代工管理」分頁的代工單卡片預覽鍵也可以呼叫同一份邏輯。"""
    category_colorant = str(recipe_row.get("色粉類別", "")).strip()

    # 色母預覽改用專用版型（保留正確的下方顯示樣式）
    if category_colorant == "色母":
        html_text = ""

        def fmt_num_colorant(x: float) -> str:
            if abs(x - int(x)) < 1e-9:
                return str(int(x))
            return f"{x:g}"

        order_note = str(order.get("備註", "")).strip()
        if order_note:
            html_text += f"【生產單備註】{order_note}<br><br>"

        pack_weights_display = [float(order.get(f"包裝重量{i}", 0) or 0) for i in range(1, 5)]
        pack_counts_display = [float(order.get(f"包裝份數{i}", 0) or 0) for i in range(1, 5)]

        id_col_width = 14
        value_col_width = 12
        active_pack_cols = []
        package_display_multiplier = colorant_shipment_display_multiplier(order)
        for w, c in zip(pack_weights_display, pack_counts_display):
            if w > 0 and c > 0:
                weight_text = f"{w:g}" if package_display_multiplier == 1 else str(
                    100 if abs(w - 1.0) < 1e-9 else int(w * package_display_multiplier)
                )
                active_pack_cols.append(f"{weight_text}K × {int(c)}")

        if active_pack_cols:
            pack_line = (" " * id_col_width) + "".join(
                f"{col:>{value_col_width}}" for col in active_pack_cols
            )
            html_text += pack_line + "<br>"

        colorant_weights = [float(recipe_row.get(f"色粉重量{i}", 0) or 0) for i in range(1, 9)]
        powder_ids = [str(recipe_row.get(f"色粉編號{i}", "") or "").strip() for i in range(1, 9)]

        for pid, wgt in zip(powder_ids, colorant_weights):
            if pid and wgt > 0:
                pid_display = pid[:id_col_width]
                line = pid_display.ljust(id_col_width)
                for w, c in zip(pack_weights_display, pack_counts_display):
                    if w > 0 and c > 0:
                        val = wgt * w
                        line += f"{fmt_num_colorant(val):>{value_col_width}}"
                html_text += line + "<br>"

        total_colorant = float(recipe_row.get("淨重", 0) or 0) - sum(colorant_weights)
        total_line_colorant = "料".ljust(id_col_width)
        for w, c in zip(pack_weights_display, pack_counts_display):
            if w > 0 and c > 0:
                val = total_colorant * w
                total_line_colorant += f"{fmt_num_colorant(val):>{value_col_width}}"

        html_text += total_line_colorant + "<br>"

        text_with_newlines = html_text.replace("<br>", "\n")
        plain_text = re.sub(r"<.*?>", "", text_with_newlines)
        return "```\n" + plain_text.strip() + "\n```"

    html_text = generate_production_order_print(
        order,
        recipe_row,
        additional_recipe_rows=None,
        show_additional_ids=show_additional_ids,
        include_remark=False
    )

    if additional_recipe_rows:
        powder_label_width = 12
        number_col_width = 7
        multipliers = []
        for j in range(1, 5):
            try:
                w = float(order.get(f"包裝重量{j}", 0) or 0)
            except Exception:
                w = 0
            if w > 0:
                multipliers.append(w)
        if not multipliers:
            multipliers = [1.0]

        def fmt_num(x: float) -> str:
            if abs(x - int(x)) < 1e-9:
                return str(int(x))
            return f"{x:g}"

        html_text += "<br>=== 附加配方 ===<br>"

        for idx, sub in enumerate(additional_recipe_rows, 1):
            if show_additional_ids:
                html_text += f"附加配方 {idx}：{sub.get('配方編號','')}<br>"
            else:
                html_text += f"附加配方 {idx}<br>"

            for i in range(1, 9):
                c_id = str(sub.get(f"色粉編號{i}", "") or "").strip()
                try:
                    base_w = float(sub.get(f"色粉重量{i}", 0) or 0)
                except Exception:
                    base_w = 0.0

                if c_id and base_w > 0:
                    cells = []
                    for m in multipliers:
                        val = base_w * m
                        cells.append(fmt_num(val).rjust(number_col_width))
                    row = c_id.ljust(powder_label_width) + "".join(cells)
                    html_text += row + "<br>"

            total_label = str(sub.get("合計類別", "=") or "=")
            try:
                net = float(sub.get("淨重", 0) or 0)
            except Exception:
                net = 0.0
            total_line = total_label.ljust(powder_label_width)
            for idx, m in enumerate(multipliers):
                val = net * m
                total_line += fmt_num(val).rjust(number_col_width)
            html_text += total_line + "<br>"

    # ===== 備註顯示（區分來源） =====
    order_note = str(order.get("備註", "")).strip()
    if order_note:
        html_text += f"【生產單備註】{order_note}<br><br>"

    text_with_newlines = html_text.replace("<br>", "\n")
    plain_text = re.sub(r"<.*?>", "", text_with_newlines)
    return "```\n" + plain_text.strip() + "\n```"


def generate_print_page_content(
    order, recipe_row, additional_recipe_rows=None, show_additional_ids=True, recipe_notice="",
):
    if recipe_row is None:
        recipe_row = {}

    # 如果只有一筆 dict，包成 list
    if additional_recipe_rows is not None and not isinstance(additional_recipe_rows, list):
        additional_recipe_rows = [additional_recipe_rows]

    if recipe_notice and not recipe_row:
        from html import escape

        content = "<br>".join(
            escape(str(order[key]))
            for key in ("生產單號", "配方編號", "顏色", "備註")
            if order.get(key)
        )
    else:
        content = generate_production_order_print(
            order, recipe_row, additional_recipe_rows,
            show_additional_ids=show_additional_ids,
            include_remark=True,
        )
    if recipe_notice:
        content = f"<b>{recipe_notice}</b><br>{content}"
    created_time = str(order.get("建立時間", "") or "")

    html_template = """
    <html>
    <head>
        <meta charset="utf-8">
        <title>生產單列印</title>
        <style>
            @page {
                size: A5 landscape;
                margin: 10mm;
            }
            body {
                margin: 0;
                font-family: 'Courier New', Courier, monospace;
                font-size: 22px;
                line-height: 1.4;
                transform: translateX(0.2cm);
            }
            .title {
                text-align: center;
                font-size: 24px;
                margin-bottom: -4px;
                font-family: Arial, Helvetica, sans-serif;
                font-weight: normal;
            }
            .timestamp {
                font-size: 20px;
                color: #000;
                text-align: center;
                margin-bottom: 2px;
                font-family: Arial, Helvetica, sans-serif;
                font-weight: normal;
            }
            pre {
                white-space: pre-wrap;
                margin-left: 25px;
                margin-top: 0px;
            }
            b.num {
                font-weight: normal;
            }
        </style>
        <script>
            window.onload = function() {
                window.print();
            }
        </script>
    </head>
    <body>
        <div class="timestamp">{created_time}</div>
        <div class="title">生產單</div>
        <pre>{content}</pre>
    </body>
    </html>
    """

    html = html_template.replace("{created_time}", created_time).replace("{content}", content)
    return html


def build_a5_production_order_download(order, show_additional_ids=True):
    """Build the A5 print file from the production order's recorded recipe."""
    from utils.production_order_repository import production_order_recipe_rows

    recipe_row, additional_recipe_rows = production_order_recipe_rows(order)
    order_dict = {
        key: "" if value is None or pd.isna(value) else str(value)
        for key, value in dict(order).items()
        if not key.startswith("_") and key != "附加配方"
    }
    recipe_code = order_dict.get("配方編號", "").strip()
    recipe_notice = ""
    if not recipe_row:
        recipe_notice = "缺少原始主配方紀錄，此頁僅供查閱，請勿依此生產。"
    elif additional_recipe_rows is None:
        recipe_notice = "缺少原始附加配方紀錄，此頁僅供查閱，請勿依此生產。"

    html = generate_print_page_content(
        order=order_dict,
        recipe_row=recipe_row,
        additional_recipe_rows=additional_recipe_rows,
        show_additional_ids=show_additional_ids,
        recipe_notice=recipe_notice,
    )
    raw_order_no = order_dict.get("生產單號", "").strip() or "未命名"
    safe_order_no = re.sub(r'[\\/:*?"<>|]', "-", raw_order_no)
    safe_recipe_no = re.sub(r'[\\/:*?"<>|]', "-", recipe_code or "無配方")
    return html.encode("utf-8"), f"{safe_order_no}_{safe_recipe_no}_A5列印.html"

# --------------- 新增：生產單大標列印 ---------------
def to_roc_date(date_value):
    """把西元日期（YYYY-MM-DD 或含時間戳）轉成民國年字串，例如 2026-08-14 -> 115/08/14。
    轉換失敗時原樣回傳字串，不讓標籤印出空白。"""
    s = str(date_value or "").strip()
    if not s:
        return ""
    try:
        dt = pd.to_datetime(s)
    except Exception:
        return s
    roc_year = dt.year - 1911
    return f"{roc_year}/{dt.month:02d}/{dt.day:02d}"


def format_label_ratio(order):
    """標籤用比例顯示：優先用比例3，比值直接顯示，數值加上 g/kg，
    沒有比例3才退回比例1:比例2，邏輯與色母換算模組一致。"""
    ratio3 = str(order.get("比例3", "") or "").strip()
    if ratio3:
        return format_label_ratio_value(ratio3, add_unit=True)
    r1 = str(order.get("比例1", "") or "").strip()
    r2 = str(order.get("比例2", "") or "").strip()
    if r1 and r2:
        return f"{r1}:{r2}"
    return r1


def build_big_label_rows(order):
    """依生產單的包裝重量/份數展開成一張張標籤資料（每一份包裝對應一張標籤）。
    回傳的是可直接放進 st.data_editor 的 list[dict]，方便使用者列印前再調整。

    ⚠️ 色母的「包裝重量」存的是以 100kg 為單位的倍率（例如 0.5 代表 50kg），
    跟色粉「包裝重量＝實際每包公斤數」不是同一種意義，所以這裡只能算出
    「這筆包裝的總重量」當作初始建議值，無法自動猜出你實際打算怎麼分裝
    （例如 50kg 要印成 25kg×2 還是 50kg×1，這是包裝現場才決定的事，
    資料裡沒有記錄）。下方產生的列，數量和張數都要當作「起始建議」，
    列印前請直接在表格裡修改／增減列數，改成你實際要印的分裝方式。"""
    label_no = str(order.get("配方編號", "") or "").strip()
    label_name = str(order.get("顏色", "") or "").strip()
    label_ratio = format_label_ratio(order)
    label_date = to_roc_date(order.get("生產日期", ""))
    is_colorant = str(order.get("色粉類別", "") or "").strip() == "色母"

    rows = []
    for i in range(1, 5):
        try:
            w = float(order.get(f"包裝重量{i}", 0) or 0)
        except Exception:
            w = 0.0
        try:
            c = float(order.get(f"包裝份數{i}", 0) or 0)
        except Exception:
            c = 0.0
        if w <= 0 or c <= 0:
            continue
        actual_kg = w * 100 if is_colorant else w
        qty_display = str(int(actual_kg)) if abs(actual_kg - int(actual_kg)) < 1e-9 else f"{actual_kg:g}"
        for _ in range(int(c)):
            rows.append({
                "編號": label_no,
                "名稱": label_name,
                "比例": label_ratio,
                "日期": label_date,
                "數量": qty_display,
            })
    return rows


def build_quick_label_defaults(order, row_count=4):
    """Return up to four weight/count suggestions for the one-off print form."""
    grouped = {}
    for label in build_big_label_rows(order):
        weight = str(label.get("數量", "") or "").strip()
        if weight:
            weight = f"{weight}K"
            grouped[weight] = grouped.get(weight, 0) + 1
    rows = [{"weight": weight, "qty": qty} for weight, qty in grouped.items()]
    return (rows + [{"weight": "", "qty": 0} for _ in range(row_count)])[:row_count]


def build_quick_labels(order, label_content, quick_rows):
    """Expand weight/count inputs into printable label dictionaries."""
    base = {
        "編號": str(order.get("配方編號", "") or "").strip(),
        "名稱": str(label_content or "").strip(),
        "比例": format_label_ratio(order),
        "日期": to_roc_date(order.get("生產日期", "")),
    }
    labels = []
    for row in quick_rows:
        weight = str(row.get("weight", "") or "").strip()
        qty = int(row.get("qty", 0) or 0)
        labels.extend([{**base, "數量": weight} for _ in range(qty)])
    return labels


def chunk_label_pages(labels, page_size=4):
    """Split printable labels into real sheets before HTML rendering."""
    return [labels[i:i + page_size] for i in range(0, len(labels), page_size)]


def get_saved_label_order(saved_snapshot):
    """Return the last successfully saved order that can be used for labels.

    Label printing deliberately follows the saved snapshot instead of the live
    production-order draft.  Actions such as downloading A5, merging an order,
    or creating an outsourcing order can rerun the page and replace the live
    draft; the saved order remains the authoritative printable record.
    """
    if not isinstance(saved_snapshot, dict):
        return None
    saved_order = saved_snapshot.get("order")
    if not isinstance(saved_order, dict):
        return None
    if not str(saved_order.get("生產單號", "") or "").strip():
        return None
    return saved_order


def generate_big_label_html(label_rows, *, paper_stock="a4_driver"):
    """把標籤資料排成大標 HTML：每張紙 12x32cm 直排 4 格，每格 10.8x7.8cm，
    下方 4.7cm 保留給預印公司資訊、不列印任何內容。超過 4 張自動分頁，
    預設使用已校準的 A4 列印檔，列印時一張一張手動進紙。"""
    from utils.small_label_print import LABEL_CHINESE_STYLE, format_label_text

    if not label_rows:
        return ""

    label_w_cm = 10.8
    label_h_cm = 7.8
    sheet_w_cm = 12.0
    sheet_h_cm = 32.0
    side_margin_cm = 0.6
    slot_gap_cm = 0.2
    a4_driver = paper_stock == "a4_driver"
    carrier_offset_cm = (21.0 - sheet_w_cm) / 2 if a4_driver else 0.0

    # Apply the requested printer calibration to the original field anchors.
    text_shift_left_cm = 6.0
    text_shift_up_cm = 0.5
    extra_row_gap_cm = 1.5
    left_col_x_cm = -0.1
    right_col_anchor_cm = 8.0 - side_margin_cm - text_shift_left_cm + carrier_offset_cm
    left_text_width_cm = round(right_col_anchor_cm - left_col_x_cm - 0.5, 3)
    right_col_x_cm = round(right_col_anchor_cm + 0.3, 3)

    # 標籤上方僅 3.1cm 可列印（7.8cm − 4.7cm 預印公司資訊）。上下兩行
    # 分別距可列印區上、下緣 1cm；比例則置於兩行正中央。
    PRINTABLE_H_CM = label_h_cm - 4.7
    ROW1_Y_CM = 1.0
    ROW3_Y_CM = round(PRINTABLE_H_CM - 1.0, 3)
    row1_y_cm = round(ROW1_Y_CM - text_shift_up_cm, 3)
    row3_y_cm = round(ROW3_Y_CM - text_shift_up_cm + extra_row_gap_cm, 3)
    quantity_y_cm = round(row3_y_cm - 0.6, 3)
    name_y_cm = round(row3_y_cm - 0.7, 3)
    row2_y_cm = round((row1_y_cm + quantity_y_cm) / 2, 3)

    def render_label(entry):
        if entry is None:
            return ""
        number_text = str(entry.get("編號", "") or "").strip()
        name_text = str(entry.get("名稱", "") or "").strip()
        short_fields = 0 < len(number_text) <= 6 and 0 < len(name_text) <= 3
        if a4_driver:
            extra_right_cm = 1.5 if short_fields else 1.0
        else:
            extra_right_cm = 1.0 if short_fields and number_text.isdigit() else 0.0
        entry_left_cm = round(left_col_x_cm + extra_right_cm, 3)
        entry_width_cm = round(max(0.1, left_text_width_cm - extra_right_cm), 3)
        width_style = f" width:{entry_width_cm}cm;" if extra_right_cm else ""
        name_shift_cm = 0.4 if a4_driver else 0.0
        name_left_cm = round(entry_left_cm - name_shift_cm, 3)
        # Extend toward the left while keeping the right edge clear of the quantity caption.
        name_width_cm = round(entry_width_cm - 1.2 + name_shift_cm, 3)
        name_style = f" width:{name_width_cm}cm; font-size:19pt;" if a4_driver else width_style
        name_class = " single-character" if len(name_text) == 1 else ""
        return f"""<div class="label">
<div class="field left" style="left:{entry_left_cm}cm; top:{row1_y_cm}cm;{width_style}">{format_label_text(entry.get('編號'))}</div>
<div class="field right" style="left:{right_col_x_cm}cm; top:{row1_y_cm}cm;">{format_label_text(entry.get('日期'))}</div>
<div class="field right" style="left:{right_col_x_cm}cm; top:{row2_y_cm}cm;">{format_label_text(entry.get('比例'))}</div>
<div class="field left{name_class}" style="left:{name_left_cm}cm; top:{name_y_cm}cm;{name_style}">{format_label_text(entry.get('名稱'))}</div>
<div class="field right" style="left:{right_col_x_cm}cm; top:{quantity_y_cm}cm;">{format_label_text(entry.get('數量'))}</div>
</div>"""

    sheets_html = []
    for group in chunk_label_pages(label_rows):
        group = group + [None] * (4 - len(group))
        slots_html = []
        for idx, entry in enumerate(group):
            top = round(idx * (label_h_cm + slot_gap_cm), 3)
            slots_html.append(
                f'<div class="label-slot" style="top:{top}cm; left:{side_margin_cm}cm;">{render_label(entry)}</div>'
            )
        sheets_html.append(f'<div class="sheet">{"".join(slots_html)}</div>')

    sheets_joined = "\n".join(sheets_html)

    page_size = "A4" if a4_driver else f"{sheet_w_cm}cm {sheet_h_cm}cm"
    canvas_w_cm = 21.0 if a4_driver else sheet_w_cm
    canvas_h_cm = 29.7 if a4_driver else sheet_h_cm
    canvas_overflow = "hidden" if a4_driver else "visible"
    return f"""<html>
<head>
<meta charset="utf-8">
<title>生產單大標列印</title>
<style>
@font-face {{
    font-family: 'Arial Rounded MT Bold';
    src: local('Arial Rounded MT Bold'), local('ArialRoundedMTBold');
    font-style: normal;
    font-weight: 400;
}}
@page {{ size: {page_size}; margin: 0; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 0; }}
.sheet {{
    position: relative;
    width: {canvas_w_cm}cm;
    height: {canvas_h_cm}cm;
    overflow: {canvas_overflow};
    page-break-after: always;
    break-after: page;
    page-break-inside: avoid;
    break-inside: avoid-page;
}}
.sheet:last-child {{ page-break-after: auto; break-after: auto; }}
.label-slot {{
    position: absolute;
    width: {label_w_cm}cm;
    height: {label_h_cm}cm;
}}
.label {{ position: relative; width: 100%; height: 100%; }}
.field {{
    position: absolute;
    font-family: 'Arial Rounded MT Bold', Arial, 'Microsoft JhengHei', sans-serif;
    font-weight: 400;
    font-synthesis: none;
    white-space: nowrap;
    line-height: 1;
}}
.field.left {{ font-size: 18pt; width: {left_text_width_cm}cm; }}
.field.right {{ font-size: 17pt; }}
.field.single-character {{ margin-left: -1mm; }}
{LABEL_CHINESE_STYLE}
</style>
<script>
function fitLabelText() {{
    const range = document.createRange();
    document.querySelectorAll('.field.left').forEach(field => {{
        const style = window.getComputedStyle(field);
        const size = parseFloat(style.fontSize);
        range.selectNodeContents(field);
        const textWidth = range.getBoundingClientRect().width;
        const available = field.getBoundingClientRect().width;
        if (textWidth > available) {{
            field.style.fontSize = (size * available / textWidth) + 'px';
        }}
    }});
    document.querySelectorAll('.label').forEach(label => {{
        const [number, name] = label.querySelectorAll('.field.left');
        // Preview and beforeprint can run at different zoom levels.
        name.style.transform = '';
        range.selectNodeContents(number);
        const numberText = range.getBoundingClientRect();
        range.selectNodeContents(name);
        const nameText = range.getBoundingClientRect();
        if (!numberText.width || !nameText.width) return;

        // The name starts left of the number on A4. Include that difference
        // when centering, and keep the name within its own print column.
        const nameBox = name.getBoundingClientRect();
        const scale = nameBox.width / parseFloat(window.getComputedStyle(name).width) || 1;
        const centerOffset = numberText.left - nameText.left + (numberText.width - nameText.width) / 2;
        const spaceRemaining = nameBox.right - nameText.right;
        const offset = Math.max(0, Math.min(centerOffset, spaceRemaining));
        name.style.transform = 'translateX(' + (offset / scale) + 'px)';
    }});
}}
window.onload = async function() {{
    await document.fonts.ready;
    fitLabelText();
    window.print();
}};
window.addEventListener('beforeprint', fitLabelText);
</script>
</head>
<body>
{sheets_joined}
</body>
</html>"""


def render_big_label_editor(label_order, *, key_prefix, default_label_kind="大標籤"):
    """Edit and print labels from either a newly saved or historical order."""
    import streamlit.components.v1 as components
    from utils.label_print_preview import build_label_print_preview

    order_no_for_label = str(label_order.get("生產單號", ""))
    st.caption(f"生產單 {order_no_for_label} · 配方 {label_order.get('配方編號', '')}")
    kind_col, paper_col, position_col = st.columns([1.2, 1.5, 1.3], vertical_alignment="center")
    label_kinds = ["大標籤", "小標籤"]
    label_kind = kind_col.radio(
        "標籤類型", label_kinds, index=label_kinds.index(default_label_kind), horizontal=True,
        key=f"{key_prefix}_label_kind_{order_no_for_label}",
    )
    is_small = label_kind == "小標籤"
    memory_options = {"label_kind": "small"} if is_small else {}
    if is_small:
        key_prefix = f"{key_prefix}_small"
    label_version_key = f"{key_prefix}_big_label_version_{order_no_for_label}"
    label_confirmed_key = f"{key_prefix}_big_label_confirmed_{order_no_for_label}"
    label_editor_defaults_key = f"{key_prefix}_big_label_defaults_{order_no_for_label}"
    label_saved_rows_key = f"{key_prefix}_big_label_saved_rows_{order_no_for_label}"
    label_editor_key = f"{key_prefix}_big_label_editor_{order_no_for_label}"
    if label_editor_defaults_key not in st.session_state:
        initial_labels = build_big_label_rows(label_order) or [{
            "編號": label_order.get("配方編號", ""),
            "名稱": label_order.get("顏色", ""),
            "日期": to_roc_date(label_order.get("生產日期", "")),
            "比例": format_label_ratio(label_order), "數量": "",
        }]
        st.session_state[label_editor_defaults_key] = build_big_label_editor_defaults(
            DATABASE_CONFIG, label_order, initial_labels, **memory_options
        )
    if label_editor_key not in st.session_state and label_saved_rows_key in st.session_state:
        st.session_state[label_editor_defaults_key] = [dict(row) for row in st.session_state[label_saved_rows_key]]
    order_date_key = f"production_label_date_{order_no_for_label}" if order_no_for_label.strip() else None
    if order_date_key:
        st.session_state.setdefault(order_date_key, st.session_state[label_editor_defaults_key][0]["日期"])
    if label_version_key not in st.session_state:
        st.session_state[label_version_key] = 0

    st.markdown("""
        <style>
        div[data-testid="stVerticalBlock"]:has(> div.element-container .big-label-form-anchor)
        :is(.stButton, .stDownloadButton) > button {
            background: #0b2f4a !important; color: #ffffff !important;
            border: 1px solid rgba(255,255,255,0.12) !important;
            border-radius: 6px !important; font-weight: 600 !important;
            min-height: 40px;
        }
        div[data-testid="stVerticalBlock"]:has(> div.element-container .big-label-form-anchor)
        .stButton > button[kind="primary"] {
            background: #1a5a84 !important;
        }
        div[data-testid="stVerticalBlock"]:has(> div.element-container .big-label-form-anchor)
        :is(.stButton, .stDownloadButton) > button:hover {
            background: #124466 !important;
        }
        .big-label-form-anchor { display: none; }
        </style>
    """, unsafe_allow_html=True)
    paper_options = ["A4／100%", "自訂 14×23 公分／100%"] if is_small else ["A4／100%", "自訂 12×32 公分／100%"]
    paper_key = f"{key_prefix}_label_paper_{order_no_for_label}"
    if is_small:
        paper_key += "_a4_v2"
    paper_choice = paper_col.selectbox("列印紙張", paper_options,
                                key=paper_key)
    hidden_columns = {"數量"} if is_small else set()
    if order_date_key:
        hidden_columns.add("日期")
    editor_columns = [col for col in BIG_LABEL_EDITOR_COLUMNS if col not in hidden_columns]
    selected_positions = None
    if is_small and position_col.toggle("指定列印位置", value=False,
                              key=f"{key_prefix}_choose_positions_{order_no_for_label}"):
        selected_positions = []
        with st.container(border=True):
            left_header, right_header = st.columns(2)
            left_header.markdown("**左欄**")
            right_header.markdown("**右欄**")
            for row_index in range(5):
                for column_index, column in enumerate(st.columns(2)):
                    position = row_index * 2 + column_index
                    if column.checkbox(f"{'左' if column_index == 0 else '右'}第 {row_index + 1} 排",
                                       key=f"{key_prefix}_position_{order_no_for_label}_{position}"):
                        selected_positions.append(position)
        if not selected_positions:
            st.warning("請勾選至少一個列印位置。")
    st.html(f"""
    <style>
    .st-key-{key_prefix}_label_controls {{
        position: relative;
        gap: 0 !important;
    }}
    .st-key-{key_prefix}_label_controls [data-testid="stForm"] {{
        padding: 0 !important;
        border: 0 !important;
        background: transparent !important;
    }}
    @media (min-width: 640px) {{
        .st-key-{key_prefix}_label_actions {{
            position: absolute;
            bottom: 0;
            right: 0;
            width: calc(75% - 0.25rem);
        }}
    }}
    .stApp .st-key-{key_prefix}_label_actions [data-testid="stPopover"] button:not(:disabled) {{
        background: #c6582f !important;
        border-color: #c6582f !important;
        color: #fff !important;
    }}
    .stApp .st-key-{key_prefix}_label_actions [data-testid="stPopover"] button:not(:disabled):hover {{
        background: #a94725 !important;
        border-color: #a94725 !important;
    }}
    [data-testid="stPopoverBody"]:has(.label-online-preview) {{
        width: min(960px, calc(100vw - 40px)) !important;
        max-width: calc(100vw - 40px) !important;
    }}
    [data-testid="stPopoverBody"]:has(.label-online-preview) [data-testid="stVerticalBlock"] {{
        width: 100% !important;
        max-width: 100% !important;
    }}
    </style>
    """)
    with st.container(key=f"{key_prefix}_label_controls"):
        components.html("""
        <script>
        (() => {
            const controls = window.frameElement?.closest('[class*="_label_controls"]');
            if (!controls || controls.dataset.labelSubmitDelay) return;
            controls.dataset.labelSubmitDelay = 'true';
            let pending = false;
            controls.addEventListener('click', event => {
                const submit = event.target.closest?.('[data-testid="stFormSubmitButton"] button');
                if (!submit || !event.isTrusted) return;
                event.preventDefault();
                event.stopImmediatePropagation();
                if (pending) return;
                pending = true;
                // Streamlit 1.45 debounces data-editor edits before updating form state.
                window.parent.setTimeout(() => {
                    pending = false;
                    if (submit.isConnected && !submit.disabled) submit.click();
                }, 250);
            }, true);
        })();
        </script>
        """, height=0)
        st.caption("切換生產單分頁前，請先儲存標籤編輯。")
        # Submit the active cell edit and the save action in the same request.
        with st.form(key=f"{key_prefix}_label_form_{order_no_for_label}", border=False):
            st.markdown('<span class="big-label-form-anchor"></span>', unsafe_allow_html=True)
            label_date = None
            if order_date_key:
                saved_date = st.session_state[order_date_key]
                date_col, _ = st.columns([1, 3])
                label_date = date_col.text_input(
                    "標籤日期", value=saved_date, key=f"{key_prefix}_{order_date_key}_{saved_date}",
                    help="按「儲存並更新標籤」後，同一生產單的大小標籤會共用此日期。",
                ).strip()
            edited_label_rows = st.data_editor(
                pd.DataFrame(st.session_state[label_editor_defaults_key], columns=BIG_LABEL_EDITOR_COLUMNS),
                column_order=editor_columns,
                hide_index=True,
                num_rows="dynamic",
                width=800,
                use_container_width=False,
                height=min(248, max(108, (len(st.session_state[label_editor_defaults_key]) + 2) * 35 + 3)),
                key=label_editor_key,
                column_config={
                    "編號": st.column_config.TextColumn("編號", width="small"),
                    "品名": st.column_config.TextColumn("品名", width="medium"),
                    "日期": None if order_date_key else st.column_config.TextColumn("日期", width="medium"),
                    "比例": st.column_config.TextColumn("g/kg" if is_small else "比例", width="small"),
                    "數量": None if is_small else st.column_config.TextColumn("數量", width="small"),
                    "列印張數": st.column_config.NumberColumn(
                        "列印張數", min_value=0, step=1, width="small"
                    ),
                },
            )

            pending_save_key = f"{key_prefix}_big_label_save_pending_{order_no_for_label}"

            def request_label_save():
                # Capture the click before the workspace selection/editor reruns.
                st.session_state[pending_save_key] = True
                if key_prefix in ("tab2", "tab2_small"):
                    st.session_state["history_labels_pinned_order_id"] = order_no_for_label

            save_col, _ = st.columns([1, 3], vertical_alignment="center")
            with save_col:
                submitted = st.form_submit_button("儲存並更新標籤", type="primary",
                                                  on_click=request_label_save, use_container_width=True)
        confirm_clicked = submitted or st.session_state.get(pending_save_key, False)
        draft_rows = normalize_big_label_editor_rows(edited_label_rows.to_dict(orient="records"))
        if label_date is not None:
            for row in draft_rows:
                row["日期"] = label_date
        draft_count = sum(row["列印張數"] for row in draft_rows)
        with st.container(key=f"{key_prefix}_label_actions"):
            download_col, online_col, count_col = st.columns([1, 1, 2], vertical_alignment="center")
        count_status = count_col.empty()
        count_status.caption(f"{len(draft_rows)} 種內容 · {draft_count} 張標籤")

        if confirm_clicked:
            # Consume after the editor has supplied its current cell values.
            st.session_state.pop(pending_save_key, None)
            if draft_count == 0:
                st.warning("請至少設定一張標籤")
                st.session_state[label_confirmed_key] = None
            else:
                try:
                    remember_big_label_rows(DATABASE_CONFIG, label_order, draft_rows, **memory_options)
                except Exception:
                    logging.exception("Could not save big label template")
                    st.error("標籤內容未能儲存，請稍後再試。")
                    st.session_state[label_confirmed_key] = None
                else:
                    # Keep the editor base fixed while its edit deltas are active.
                    # Downloads use a separate saved snapshot.
                    if order_date_key:
                        st.session_state[order_date_key] = label_date
                    st.session_state[label_saved_rows_key] = draft_rows
                    labels = expand_big_label_editor_rows(draft_rows)
                    st.session_state[label_confirmed_key] = labels
                    st.session_state[label_version_key] += 1
                    if key_prefix in ("tab2", "tab2_small"):
                        st.session_state["history_labels_pinned_order_id"] = order_no_for_label
                    st.toast("標籤內容已儲存，下載按鈕已產生", icon="✅")

    confirmed_rows = st.session_state.get(label_confirmed_key)
    if confirmed_rows:
        saved_date = st.session_state[order_date_key] if order_date_key else None
        page_size = max(1, len(selected_positions)) if selected_positions is not None else 10 if is_small else 4
        sheets_needed = 0 if selected_positions == [] else -(-len(confirmed_rows) // page_size)
        count_status.caption(f"{len(draft_rows)} 種內容 · {draft_count} 張標籤 · {label_kind}紙 {sheets_needed} 張")
        render_key = f"{key_prefix}_label_render_{order_no_for_label}"
        render_signature = (st.session_state[label_version_key], saved_date, paper_choice,
                            None if selected_positions is None else tuple(selected_positions))
        cached_render = st.session_state.get(render_key)
        if cached_render is None or cached_render[0] != render_signature:
            if saved_date is not None and any(row.get("日期") != saved_date for row in confirmed_rows):
                confirmed_rows = [dict(row, 日期=saved_date) for row in confirmed_rows]
                st.session_state[label_confirmed_key] = confirmed_rows
            big_label_html = generate_small_label_html(
                confirmed_rows, paper_stock="a4_driver" if paper_choice == "A4／100%" else "custom",
                selected_positions=selected_positions,
            ) if is_small else generate_big_label_html(
                confirmed_rows, paper_stock="a4_driver" if paper_choice == "A4／100%" else "custom"
            )
            cached_render = (render_signature, big_label_html.encode("utf-8"))
            st.session_state[render_key] = cached_render
        safe_order_no = re.sub(r'[\\/:*?"<>|]', '-', str(order_no_for_label or "未命名"))
        safe_recipe_no = re.sub(r'[\\/:*?"<>|]', '-', str(label_order.get("配方編號", "") or "無配方"))
        label_filename = f"{safe_order_no}_{safe_recipe_no}_小標籤.html" if is_small else f"{safe_order_no}_大標.html"
        saved_rows = st.session_state.get(label_saved_rows_key, st.session_state[label_editor_defaults_key])
        if saved_date is not None:
            saved_rows = [dict(row, 日期=saved_date) for row in saved_rows]
        labels_ready = draft_rows == saved_rows and selected_positions != []

        download_col.download_button(
            label="下載列印檔",
            data=cached_render[1],
            file_name=label_filename,
            mime="text/html",
            key=f"{key_prefix}_download_big_label_{order_no_for_label}_{st.session_state[label_version_key]}",
            use_container_width=True,
            disabled=not labels_ready,
        )
        with online_col.popover("線上列印", use_container_width=True, disabled=not labels_ready):
            st.html('<span class="label-online-preview"></span>')
            if labels_ready:
                components.html(
                    build_label_print_preview(cached_render[1].decode("utf-8")),
                    height=440, scrolling=False,
                )
        with st.expander("分頁預覽", expanded=False):
            page_rows = [
                {"頁次": page_number, "標籤張數": len(page),
                 "各張數量": "、".join(str(row.get("數量", "")) for row in page)}
                for page_number, page in enumerate(chunk_label_pages(confirmed_rows, page_size), start=1)
            ]
            st.dataframe(pd.DataFrame(page_rows), hide_index=True, width=800,
                         height=min(248, (len(page_rows) + 1) * 35 + 3))
    else:
        download_col.download_button("下載列印檔", data=b"", file_name="labels.html",
                                     disabled=True, use_container_width=True,
                                     key=f"{key_prefix}_download_big_label_pending_{order_no_for_label}")
        online_col.popover("線上列印", use_container_width=True, disabled=True)


# The production workspace owns the complete label editor and download tree.
# Nested fragments can remove descendant containers during overlapping reruns.
def render_order_download_actions(label_order, a5_data, a5_filename):
    import streamlit.components.v1 as components
    from utils.production_print_preview import build_production_order_preview

    order_no = str(label_order.get("生產單號", ""))
    open_key = f"history_labels_open_{order_no}"
    st.html("""<style>
    .st-key-production_history_actions [data-testid="stHorizontalBlock"] {
        display:grid!important; grid-template-columns:repeat(3,minmax(0,8.5rem)) minmax(0,1fr);
        align-items:center; gap:8px!important;
    }
    .st-key-production_history_actions [data-testid="stHorizontalBlock"] > :is([data-testid="stColumn"],[data-testid="column"]) {
        min-width:0!important; width:100%!important;
    }
    .st-key-production_history_actions :is([data-testid="stButton"],[data-testid="stDownloadButton"],[data-testid="stPopover"]) button {
        height:2.5rem!important; padding:0 .45rem!important;
    }
    .st-key-production_history_actions [data-testid="stDownloadButton"] button {
        background:#1a5a84!important; border:1px solid #3487b6!important; color:#fff!important;
    }
    body:has(.st-key-production_history_actions) [data-testid="stPopoverBody"]:has(iframe) {
        width:min(960px,calc(100vw - 40px))!important; max-width:calc(100vw - 40px)!important;
    }
    @media(max-width:760px) {
        .st-key-production_history_actions [data-testid="stHorizontalBlock"] {
            grid-template-columns:repeat(3,minmax(0,1fr));
        }
        .st-key-production_history_actions [data-testid="stHorizontalBlock"] > :last-child {
            grid-column:1 / -1;
        }
    }
    @media(max-width:420px) {
        .st-key-production_history_actions :is([data-testid="stButton"],[data-testid="stDownloadButton"],[data-testid="stPopover"]) button {
            padding:0 .2rem!important; gap:.2rem;
        }
        .st-key-production_history_actions button p {font-size:.75rem!important; white-space:nowrap;}
        .st-key-production_history_actions [data-testid="stPopover"] button svg {width:.85rem;}
    }
    </style>""")
    actions = st.container(key="production_history_actions")
    label_col, a5_col, online_col, selection_col = actions.columns(4, gap="small", vertical_alignment="center")
    if label_col.button("製作標籤", key=f"open_labels_tab2_{order_no}", use_container_width=True):
        st.session_state[open_key] = not st.session_state.get(open_key, False)
        if st.session_state[open_key]:
            st.session_state["history_labels_pinned_order_id"] = order_no
        else:
            st.session_state.pop("history_labels_pinned_order_id", None)
    a5_col.download_button(
        "下載 A5", data=a5_data, file_name=a5_filename,
        mime="text/html", key=f"download_a5_tab2_{order_no}", type="secondary",
        use_container_width=True, help="下載 A5 生產單，開啟檔案後會顯示列印視窗。",
    )
    with online_col.popover("線上列印 A5", use_container_width=True):
        st.caption("可直接線上列印；仍可使用原有 A5 下載。")
        components.html(build_production_order_preview(a5_data.decode("utf-8")), height=430, scrolling=False)
    selection_col.caption(f"已選取 · {order_no}")
    if st.session_state.get(open_key, False):
        render_big_label_editor(label_order, key_prefix="tab2")


def render_saved_label_section(snapshot_order, *, a5_downloaded, label_controls=st):
    order_no_for_label = snapshot_order.get("生產單號", "")
    show_label_section = label_controls.toggle("製作標籤", key=f"show_big_label_{order_no_for_label}")
    st.markdown(f"""
        <div class="label-print-card">
            <div class="lp-title">🏷️ 列印標籤</div>
            <div class="lp-subtitle">生產單 {order_no_for_label}，{'已下載 A5' if a5_downloaded else '尚未下載 A5'}</div>
        </div>
    """, unsafe_allow_html=True)
    if show_label_section:
        if not a5_downloaded:
            st.caption("ℹ️ 尚未下載 A5 生產單；仍可直接編輯及列印標籤。")
        category = str(snapshot_order.get("色粉類別", "") or "").strip()
        default_label_kind = "小標籤" if category in ("配方", "色粉", "添加劑") else "大標籤"
        render_big_label_editor(snapshot_order, key_prefix="tab1", default_label_kind=default_label_kind)


# ======== 共用儲存函式 =========
def save_df_to_sheet(ws, df):
    values = [df.columns.tolist()] + df.fillna("").astype(str).values.tolist()
    ws.clear()
    ws.update("A1", values)
    _set_sheet_values_cache(ws.title, values)

    if ws.title == "庫存記錄":
        invalidate_inventory_caches()


def init_states(keys):
    """
    初始化 session_state 中的變數
    - 如果 key 需要 dict，預設為 {}
    - 否則預設為 ""
    """
    dict_keys = {"form_color", "form_recipe", "order"}  # 這些一定要是 dict
    
    for k in keys:
        if k not in st.session_state:
            if k in dict_keys:
                st.session_state[k] = {}
            else:
                st.session_state[k] = ""
                
#===「載入配方資料」的核心函式與初始化程式====
def load_recipe(force_reload=False):
        """嘗試依序載入配方資料，來源：Google Sheet > CSV > 空 DataFrame"""
        try:
            df_loaded = pd.DataFrame(list_recipes(DATABASE_CONFIG))
            if not df_loaded.empty:
                return df_loaded
        except Exception as e:
            st.warning(f"Google Sheet 載入失敗：{e}")
    
        # 回退 CSV
        order_file = Path("data/df_recipe.csv")
        if order_file.exists():
            try:
                df_csv = pd.read_csv(order_file)
                if not df_csv.empty:
                    return df_csv
            except Exception as e:
                st.error(f"CSV 載入失敗：{e}")
    
        # 都失敗時，回傳空 df
        return pd.DataFrame()
    
if "menu" not in st.session_state:
    st.session_state.menu = "生產單管理"
# ------------------------------
menu = st.session_state.menu  # 先從 session_state 取得目前選擇
page_render_started_at = time.perf_counter()
log_performance("menu_selected", page_render_started_at, menu=menu)

if menu == "庫存區" or INVENTORY_VIEW_KEY in st.session_state:
    retain_inventory_widgets(st.session_state, selected_inventory_view(st.session_state) if menu == "庫存區" else None)
if menu != "生產單管理" and PRODUCTION_VIEW_KEY in st.session_state:
    retain_production_widgets(st.session_state, None)
warm_navigation_reads(DATABASE_CONFIG, st.session_state, menu, customer_display)

if menu != "出貨單":
    st.session_state.pop("shipment_entry_ready", None)

if menu == "出貨單":
    render_shipment_management(DATABASE_CONFIG, start_new_on_entry=True)
elif menu == "銷貨退回":
    render_sales_returns(DATABASE_CONFIG)
elif menu == "貨品":
    render_product_management(DATABASE_CONFIG)
elif menu == "預告報價":
    render_scheduled_quotes(DATABASE_CONFIG)
elif menu in ("應收帳款明細表", "客戶交易明細"):
    render_receivable_statement(DATABASE_CONFIG, title=menu)
elif menu == "客戶交易排行":
    from utils.receivable_ui import render_customer_ranking
    render_customer_ranking(DATABASE_CONFIG)
elif menu == "貨品交易明細":
    from utils.product_transaction_ui import render_product_transactions
    render_product_transactions(DATABASE_CONFIG)
elif menu == "薪資管理":
    render_salary_management(DATABASE_CONFIG)
elif menu == "人力查詢":
    render_hr_query(DATABASE_CONFIG)

# ======== 色粉管理 =========
if menu == "色粉管理":

    # ===== 縮小整個頁面最上方空白 =====
    st.markdown("""
    <style>
    div.block-container {
        padding-top: 5px;
    }
    </style>
    """, unsafe_allow_html=True)
    
    # ===== 讀取工作表 =====
    worksheet = get_cached_worksheet("色粉管理")
    required_columns = ["色粉編號", "國際色號", "名稱", "色粉類別", "包裝", "備註"]

    # form_color 現在一定是 dict，不會再報錯
    init_states(["form_color", "edit_color_index", "delete_color_index", "show_delete_color_confirm", "search_color"])

    for col in required_columns:
        st.session_state.form_color.setdefault(col, "")

    try:
        df = get_cached_sheet_df("色粉管理")
    except:
        df = pd.DataFrame(columns=required_columns)

    df = df.astype(str)
    for col in required_columns:
        if col not in df.columns:
            df[col] = ""
#-----
    st.markdown("""
    <style>
    .big-title {
        font-size: 30px;   /* 字體大小 */
        font-weight: bold;  /*加粗 */
        color: #dbd818; /* 字體顏色 */
        margin-bottom: 20px; /* 下方間距 */
    }
    </style>
    """, unsafe_allow_html=True)
    
    st.markdown(
        '<h2 style="font-size:22px; font-family:Arial; color:#dbd818; margin:0 0 10px 0;">🪅新增色粉</h2>',
        unsafe_allow_html=True
    )

    col1, col2 = st.columns(2)
    with col1:
        st.session_state.form_color["色粉編號"] = st.text_input("色粉編號", st.session_state.form_color["色粉編號"])
        st.session_state.form_color["國際色號"] = st.text_input("國際色號", st.session_state.form_color["國際色號"])
        st.session_state.form_color["名稱"] = st.text_input("名稱", st.session_state.form_color["名稱"])
    with col2:
        category_options = list(COLOR_POWDER_CATEGORIES)
        current_category = st.session_state.form_color["色粉類別"]
        st.session_state.form_color["色粉類別"] = st.selectbox(
            "色粉類別",
            category_options,
            index=category_options.index(current_category) if current_category in category_options else 0,
        )
        st.session_state.form_color["包裝"] = st.selectbox("包裝", ["袋", "箱", "kg"],
            index=["袋", "箱", "kg"].index(st.session_state.form_color["包裝"]) if st.session_state.form_color["包裝"] in ["袋", "箱", "kg"] else 0)
        st.session_state.form_color["備註"] = st.text_input("備註", st.session_state.form_color["備註"])

    if st.button("💾 儲存"):
        new_data = st.session_state.form_color.copy()
        if new_data["色粉編號"].strip() == "":
            st.warning("⚠️ 請輸入色粉編號！")
        else:
            if st.session_state.edit_color_index is not None:
                idx = st.session_state.edit_color_index
                for col in df.columns:
                    df.at[idx, col] = new_data.get(col, "")  # 保證每欄都有值
                st.success("✅ 色粉已更新！")
            else:
                if new_data["色粉編號"] in df["色粉編號"].values:
                    st.warning("⚠️ 此色粉編號已存在！")
                else:
                    df = pd.concat([df, pd.DataFrame([new_data], columns=df.columns)], ignore_index=True)
                    st.success("✅ 新增成功！")
            save_df_to_sheet(worksheet, df)
            st.session_state.form_color = {col: "" for col in required_columns}
            st.session_state.edit_color_index = None
            st.rerun()

    if st.session_state.show_delete_color_confirm:
        target_row = df.iloc[st.session_state.delete_color_index]
        target_text = f'{target_row["色粉編號"]} {target_row["名稱"]}'
        st.warning(f"⚠️ 確定要刪除 {target_text}？")
        c1, c2 = st.columns(2)
        if c1.button("刪除"):
            df.drop(index=st.session_state.delete_color_index, inplace=True)
            df.reset_index(drop=True, inplace=True)
            save_df_to_sheet(worksheet, df)
            st.success("✅ 刪除成功！")
            st.session_state.show_delete_color_confirm = False
            st.rerun()
        if c2.button("取消"):
            st.session_state.show_delete_color_confirm = False
            st.rerun()  
            
    st.markdown("---")
    
# ======== 客戶名單 =========
elif menu == "客戶名單":
    st.session_state.pop("customer_workspace_snapshot", None)

    @st.fragment
    def render_customer_workspace():
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        from utils.customer_closure_ui import render_closed_customers, render_mark_closed
        from utils.customer_picker import render_customer_picker
        from utils.customer_repository import get_customer

        # Reset widget state before the picker is created, including fragment reruns.
        if st.session_state.pop("customer_reset_selection", False):
            st.session_state.customer_action_id = None
        for key in ("restore_customer_id", "customer_search_query"):
            if key in st.session_state:
                st.session_state[key] = st.session_state[key]

        def rerun_customer_workspace():
            context = get_script_run_ctx()
            if context is not None and context.fragment_ids_this_run:
                st.rerun(scope="fragment")
            else:
                st.rerun()

        def refresh_customer_status(message):
            for key in ("customer_workspace_snapshot", "shipment_page_cache", "shipment_read_cache",
                        "receivable_pages", "receivable_exports"):
                st.session_state.pop(key, None)
            st.session_state.editing_customer_id = ""
            st.session_state.customer_reset_selection = True
            st.toast(message)
            rerun_customer_workspace()

        def refresh_recipe_disposition(message):
            for key in ("df_recipe", "recipe_management_df", "shipment_page_cache", "shipment_read_cache"):
                st.session_state.pop(key, None)
            st.session_state.recipe_data_loaded = False
            st.session_state.production_data_loaded = False
            st.toast(message)
            rerun_customer_workspace()

        st.markdown("""
        <span class="customer-page-marker"></span>
        <style>
        /* Keep customer actions and field accents in the app's blue palette. */
        .block-container:has(.customer-page-marker) .stFormSubmitButton > button[kind="primaryFormSubmit"] {
            background: #1a5a84 !important;
            border: 1px solid #3487b6 !important;
            color: #ffffff !important;
        }
        .block-container:has(.customer-page-marker) .stFormSubmitButton > button:hover,
        .block-container:has(.customer-page-marker) .stFormSubmitButton > button:focus {
            background: #124466 !important;
            border-color: #65b5e2 !important;
            color: #ffffff !important;
        }
        .block-container:has(.customer-page-marker) [data-testid="stTextInput"] input:not(:disabled) {
            border-left-color: #3487b6 !important;
        }
        .block-container:has(.customer-page-marker) [data-testid="stTextInput"] input:not(:disabled):focus {
            border-color: #65b5e2 !important;
            box-shadow: 0 0 0 2px rgba(52, 135, 182, 0.25) !important;
        }
        .block-container:has(.customer-page-marker) [data-baseweb="input"]:focus-within,
        .block-container:has(.customer-page-marker) [data-baseweb="select"]:focus-within > div {
            border-color: #65b5e2 !important;
        }
        .block-container:has(.customer-page-marker) .stTabs [data-baseweb="tab-list"] > button[aria-selected="true"] {
            background: #c6582f !important;
            border-bottom-color: #e58a55 !important;
            box-shadow: none !important;
        }
        .block-container:has(.customer-page-marker) .stTabs [data-baseweb="tab-highlight"] {
            background-color: #e58a55 !important;
        }
        body:has(.customer-page-marker) [data-testid="stDecoration"] {
            background: #3487b6 !important;
        }
        </style>
        """, unsafe_allow_html=True)
        st.caption("搜尋並選取客戶即可編輯；新增客戶請切換至「新增客戶」。")
        if st.button("重讀資料", key="customer_reload_data", disabled=bool(st.session_state.get("editing_customer_id"))):
            invalidate_read_cache(DATABASE_CONFIG)
            st.session_state.pop("customer_workspace_snapshot", None)
            rerun_customer_workspace()
        columns = ["客戶編號", "客戶簡稱", "客戶名稱", "地址", "電話", "傳真", "聯絡人", "統一編號", "備註"]
        
        try:
            snapshot = st.session_state.get("customer_workspace_snapshot")
            if snapshot is None or snapshot[0] != repr(DATABASE_CONFIG):
                snapshot = (repr(DATABASE_CONFIG), list_customers(DATABASE_CONFIG, include_inactive=True))
                st.session_state.customer_workspace_snapshot = snapshot
            customer_entities = snapshot[1]
        except CustomerError as exc:
            st.error(f"無法從 Turso 載入客戶：{exc}")
            customer_entities = []
        customer_rows = [{
            "客戶編號": item.get("customer_id", ""), "客戶簡稱": item.get("short_name", ""), "客戶名稱": item.get("name", ""),
            "備註": item.get("notes", ""), "生命週期": item.get("lifecycle_status", "active"),
            "地址": item.get("address", ""), "電話": item.get("phone", ""), "傳真": item.get("fax", ""),
            "聯絡人": item.get("contact", ""), "統一編號": item.get("tax_id", ""),
            "停用時間": item.get("deleted_at", ""), "停用原因": item.get("delete_reason", ""),
        } for item in customer_entities]
        df = pd.DataFrame(customer_rows, columns=columns + ["生命週期", "停用時間", "停用原因"])
        active_df = df[df["生命週期"] == "active"].copy() if not df.empty else df.copy()

        st.session_state.setdefault("editing_customer_id", "")
        editing_id = st.session_state.editing_customer_id
        editing_row = active_df[active_df["客戶編號"] == editing_id]
        if editing_id and editing_row.empty:
            st.session_state.editing_customer_id = ""
            st.session_state.customer_action_id = None
            rerun_customer_workspace()
        defaults = editing_row.iloc[0].to_dict() if not editing_row.empty else {col: "" for col in columns}

        def render_customer_editor(editing_id, defaults):
            customer_editor = st.empty()
            with customer_editor.container():
                with st.form(f"customer_turso_form_{editing_id or 'new'}_{st.session_state.get('customer_form_epoch', 0)}"):
                    st.markdown("**基本資料**")
                    c1, c2, c3 = st.columns(3)
                    customer_id = c1.text_input("客戶編號", value=str(defaults.get("客戶編號", "")), help="可修改為未使用的編號；儲存時一併更新相關資料的客戶關聯。")
                    customer_name = c2.text_input("客戶完整名稱", value=str(defaults.get("客戶名稱", "")))
                    customer_short_name = c3.text_input("客戶簡稱", value=str(defaults.get("客戶簡稱", "")), help="選填，尚未填寫時沿用完整名稱")
                    st.markdown("**聯絡與帳務**")
                    c1, c2 = st.columns(2)
                    customer_contact = c1.text_input("聯絡人", value=str(defaults.get("聯絡人", "")))
                    customer_phone = c2.text_input("電話", value=str(defaults.get("電話", "")))
                    customer_fax = c1.text_input("傳真", value=str(defaults.get("傳真", "")))
                    customer_tax_id = c2.text_input("統一編號", value=str(defaults.get("統一編號", "")))
                    c1, c2 = st.columns(2)
                    customer_address = c1.text_input("地址", value=str(defaults.get("地址", "")))
                    customer_notes = c2.text_input("備註", value=str(defaults.get("備註", "")))
                    save_col, cancel_col = st.columns(2)
                    save_customer = save_col.form_submit_button("儲存變更" if editing_id else "新增客戶", type="primary", use_container_width=True)
                    cancel_customer = cancel_col.form_submit_button("取消編輯", use_container_width=True) if editing_id else False
                if cancel_customer:
                    st.session_state.editing_customer_id = ""
                    st.session_state.customer_reset_selection = True
                    st.session_state.customer_form_epoch = st.session_state.get("customer_form_epoch", 0) + 1
                    customer_editor.empty()
                    rerun_customer_workspace()
                if save_customer:
                    data = CustomerInput(customer_id, customer_name, customer_notes,
                                         address=customer_address, phone=customer_phone, fax=customer_fax,
                                         contact=customer_contact, tax_id=customer_tax_id, short_name=customer_short_name)
                    try:
                        if editing_id:
                            current_version = next(item["version"] for item in customer_entities if item["customer_id"] == editing_id)
                            update_customer(DATABASE_CONFIG, data, original_customer_id=editing_id,
                                            expected_version=int(current_version))
                            message = (f"已更改客戶編號 {editing_id} → {customer_id.strip()}"
                                       if customer_id.strip() != editing_id else f"已更新客戶 {editing_id}")
                            if customer_id.strip() != editing_id:
                                # Discard derived master/report views; open document drafts keep
                                # their versions so stale saves still receive a conflict.
                                for cache_key in ("df_recipe", "recipe_management_df", "df",
                                                  "shipment_saved_view", "shipment_cancel_view",
                                                  "shipment_purchase_history_result", "shipment_search_print_snapshot",
                                                  "ranking_statements", "stock_calc_time", "last_final_stock"):
                                    st.session_state.pop(cache_key, None)
                                st.session_state["recipe_data_loaded"] = False
                                st.session_state["production_data_loaded"] = False
                                st.session_state["trial_data_loaded"] = False
                        else:
                            create_customer(DATABASE_CONFIG, data)
                            message = f"已新增客戶 {customer_id.strip()}"
                        st.session_state.editing_customer_id = ""
                        st.session_state.customer_reset_selection = True
                        st.session_state.customer_form_epoch = st.session_state.get("customer_form_epoch", 0) + 1
                        st.session_state.pop("customer_workspace_snapshot", None)
                        st.session_state.pop("shipment_page_cache", None)
                        st.session_state.pop("shipment_read_cache", None)
                        st.toast(message, icon="✅")
                        st.session_state.pop("receivable_pages", None)
                        st.session_state.pop("receivable_exports", None)
                        customer_editor.empty()
                        rerun_customer_workspace()
                    except (CustomerError, CustomerAlreadyExists) as exc:
                        st.error(str(exc))
                if editing_id:
                    render_mark_closed(DATABASE_CONFIG, editing_id, refresh_customer_status)
                    with st.expander("停用此客戶"):
                        st.caption(f"停用 {editing_id} 後將不再出現在一般客戶選單，歷史單據仍會保留。")
                        archive_reason = st.text_input("停用原因", key=f"customer_archive_reason_{editing_id}_{st.session_state.get('customer_form_epoch', 0)}")
                        archive_customer = st.button("確認停用客戶", disabled=not archive_reason.strip())
                    if archive_customer:
                        try:
                            set_customer_active(DATABASE_CONFIG, editing_id, active=False, reason=archive_reason)
                            st.session_state.pop("customer_workspace_snapshot", None)
                            st.session_state.pop("shipment_page_cache", None)
                            st.session_state.pop("shipment_read_cache", None)
                            st.session_state.editing_customer_id = ""
                            st.session_state.customer_reset_selection = True
                            st.toast(f"已停用 {editing_id}", icon="🗄️")
                            customer_editor.empty()
                            rerun_customer_workspace()
                        except CustomerError as exc:
                            st.error(str(exc))

        edit_customer_tab, new_customer_tab = st.tabs(["編輯客戶", "新增客戶"])
        with edit_customer_tab:
            # Stable slots prevent picker/editor transitions from reusing stale fragment nodes.
            picker_slot = st.empty()
            editor_slot = st.empty()
            inactive_slot = st.empty()
            if not editing_id:
                with picker_slot.container():
                    if active_df.empty:
                        st.info("目前沒有有效客戶，請先新增客戶。")
                    else:
                        names = {row["客戶編號"]: " · ".join(dict.fromkeys(
                            str(row[field]) for field in ("客戶編號", "客戶簡稱", "客戶名稱") if row[field]
                        )) for row in active_df.to_dict("records")}
                        search_col, result_col = st.columns([2, 3])
                        query = search_col.text_input("搜尋客戶", key="customer_search_query",
                                                      placeholder="輸入編號、簡稱或名稱後按 Enter").strip().casefold()
                        keywords = query.split()
                        matches = [cid for cid in sorted(names, key=str.casefold)
                                   if all(word in names[cid].casefold() for word in keywords)]
                        exact_id = next((cid for cid in matches if cid.casefold() == query), None)
                        if exact_id is not None:
                            matches = [exact_id]
                        with result_col:
                            selected_id = render_customer_picker(matches, names, key="customer_action_id")
                        if selected_id in matches:
                            try:
                                current_customer = get_customer(DATABASE_CONFIG, selected_id)
                            except CustomerError as exc:
                                st.error(str(exc))
                            else:
                                st.session_state.customer_workspace_snapshot = (repr(DATABASE_CONFIG), [
                                    current_customer if item["customer_id"] == selected_id else item
                                    for item in customer_entities
                                ])
                                st.session_state.editing_customer_id = selected_id
                                st.session_state.customer_form_epoch = st.session_state.get("customer_form_epoch", 0) + 1
                                rerun_customer_workspace()
                        with st.expander(f"瀏覽客戶名單（{len(active_df)}）"):
                            st.dataframe(active_df[columns], use_container_width=True, hide_index=True)

            if editing_id:
                with editor_slot.container():
                    render_customer_editor(editing_id, defaults)
            if not editing_id:
                with inactive_slot.container():
                    inactive_df = df[df["生命週期"] == "inactive"].copy() if not df.empty else df.copy()
                    closed_ids = {row["customer_id"] for row in customer_entities if row.get("closed_on")}
                    inactive_df = inactive_df[~inactive_df["客戶編號"].isin(closed_ids)]
                    inactive_customers = st.empty()
                    with inactive_customers.container():
                        with st.expander(f"已停用客戶（{len(inactive_df)}）"):
                            if inactive_df.empty:
                                st.info("目前沒有已停用客戶。")
                            else:
                                st.dataframe(inactive_df[columns + ["停用時間", "停用原因"]], use_container_width=True, hide_index=True)
                                restore_id = st.selectbox("選擇要恢復的客戶", inactive_df["客戶編號"].tolist(), key="restore_customer_id")
                                if st.button("♻️ 恢復客戶", key="restore_customer"):
                                    try:
                                        set_customer_active(DATABASE_CONFIG, restore_id, active=True)
                                        st.session_state.pop("customer_workspace_snapshot", None)
                                        st.session_state.pop("shipment_page_cache", None)
                                        st.session_state.pop("shipment_read_cache", None)
                                        st.toast(f"已恢復 {restore_id}", icon="♻️")
                                        inactive_slot.empty()
                                        rerun_customer_workspace()
                                    except CustomerError as exc:
                                        st.error(str(exc))
                        if not inactive_df.empty:
                            render_mark_closed(DATABASE_CONFIG, restore_id, refresh_customer_status)
                    render_closed_customers(DATABASE_CONFIG, customer_entities, refresh_customer_status,
                                            refresh_recipe_disposition)

        with new_customer_tab:
            render_customer_editor("", {col: "" for col in columns})

    render_customer_workspace()

#==========================================================
# ======== 配方管理分頁 =========
elif menu == "配方管理":

    st.markdown("""
    <style>
    div.block-container { padding-top: 5px; }
    </style>
    """, unsafe_allow_html=True)

    from pathlib import Path
    from datetime import datetime, timedelta
    import pandas as pd

    # 預期欄位
    columns = [
        "配方編號", "顏色", "客戶編號", "客戶名稱", "配方類別", "狀態",
        "原始配方", "色粉類別", "計量單位", "Pantone色號",
        "代工倍率",
        "比例1", "比例2", "比例3", "淨重", "淨重單位",
        *[f"色粉編號{i}" for i in range(1, 9)],
        *[f"色粉重量{i}" for i in range(1, 9)],
        "合計類別", "重要提醒", "備註", "建檔時間", "生命週期", "停用時間", "停用原因"
    ]

    def remember_recipe_management_frame(frame):
        st.session_state.df = frame
        st.session_state.df_recipe = frame
        st.session_state.recipe_management_df = frame
        # Production needs the active recipes as normalized by the repository,
        # including numeric fields that the recipe form supplies as text.
        st.session_state.production_data_loaded = False

    # ================================================================
    # 📌 Turso 是代工單與送達／載回 ledger 的正式資料來源。
    # ================================================================
    def load_recipe_section_data():
        """從 Turso 讀取配方、色粉與客戶主檔。"""

        started_at = time.perf_counter()
        # 三份主檔互不相依，平行查詢可避免累加 Turso 網路延遲。
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            recipes_future = executor.submit(list_recipes, DATABASE_CONFIG, include_inactive=True)
            powders_future = executor.submit(list_color_powders, DATABASE_CONFIG, include_inactive=True)
            customers_future = executor.submit(customer_dataframe)
            if DATABASE_CONFIG.backend == "turso":
                executor.submit(customer_display._load)

        # 1️⃣ 配方管理
        try:
            df_r = pd.DataFrame(recipes_future.result(), columns=columns).fillna("").astype(str)
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入配方：{exc}")
            st.stop()

        for col in columns:
            if col not in df_r.columns:
                df_r[col] = ""
        if "配方編號" in df_r.columns:
            df_r["配方編號"] = df_r["配方編號"].astype(str).map(clean_powder_id)

        # 2️⃣ 色粉管理
        try:
            initial_powders = powders_future.result()
            remember_recipe_powders(DATABASE_CONFIG, st.session_state, initial_powders)
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入色粉：{exc}")
            st.stop()

        # 3️⃣ 客戶名單
        try:
            df_c = customers_future.result()
        except Exception:
            df_c = pd.DataFrame(columns=["客戶編號", "客戶簡稱"])

        remember_recipe_management_frame(df_r)
        st.session_state._recipe_customers  = df_c
        st.session_state.recipe_data_loaded = True
        log_performance("recipe_initial_data", started_at)

    # ── 只有第一次進入、或寫入後重置旗標才重讀 ──
    if not st.session_state.get("recipe_data_loaded", False) or "recipe_management_df" not in st.session_state:
        load_recipe_section_data()

    # 取出 DataFrame（全程用 session_state，不重讀 Sheet）
    df           = st.session_state.recipe_management_df
    df_recipe    = st.session_state.recipe_management_df
    df_customers = st.session_state._recipe_customers
    try:
        recipe_powder_entities = load_recipe_powders(DATABASE_CONFIG, st.session_state)
        df_color = recipe_powder_dataframe(recipe_powder_entities, include_inactive=True)
    except Exception as exc:
        st.error(f"❌ 無法從 Turso 載入色粉：{exc}")
        st.stop()

    existing_powders_str = {
        clean_powder_id(row.get("colorpowder_id", "")).strip().upper()
        for row in recipe_powder_entities
        if row.get("lifecycle_status", "active") == "active"
    }
    existing_powders_str.discard("")

    customer_options = [
        "{} - {}".format(row["客戶編號"], row.get("客戶名稱", row["客戶簡稱"]))
        for _, row in df_customers.iterrows()
        if "客戶編號" in df_customers.columns and "客戶簡稱" in df_customers.columns
    ]

    # ================================================================
    # ✅ 共用：原子寫入 Turso 主表/components 並建立 outbox
    # ================================================================
    def save_recipe_row(df_to_save, is_edit=False, edit_index=None, original_recipe_id=None):
        if is_edit and edit_index is not None:
            update_recipe(
                DATABASE_CONFIG,
                df_to_save.loc[edit_index].to_dict(),
                original_recipe_id=original_recipe_id,
            )
        else:
            last_idx = df_to_save.index[-1]
            create_recipe(DATABASE_CONFIG, df_to_save.loc[last_idx].to_dict())

        remember_recipe_management_frame(df_to_save)
        return True

    # ================================================================
    # Tab 架構
    # ================================================================
    components.html(
        """
        <script>
        const storageKey = "recipe_mgmt_active_tab";
        const tabTexts = ["📝 配方建立", "📜 配方記錄表", "👀 配方預覽/修改/刪除", "🪅 色粉管理", "👹 色母換算"];

        function bindRecipeTabs() {
            const doc = window.parent.document;
            const allTabs = Array.from(doc.querySelectorAll('button[role="tab"]'));
            const targetTab = allTabs.find(btn => tabTexts.includes(btn.textContent.trim()));
            if (!targetTab) return false;

            const tablist = targetTab.closest('div[role="tablist"]');
            if (!tablist) return false;

            const tabs = Array.from(tablist.querySelectorAll('button[role="tab"]'));
            const savedIndex = parseInt(sessionStorage.getItem(storageKey), 10);
            if (!Number.isNaN(savedIndex) && tabs[savedIndex] && tabs[savedIndex].getAttribute('aria-selected') !== 'true') {
                tabs[savedIndex].click();
            }

            tabs.forEach((tab, idx) => {
                if (tab.dataset.recipePersistBound === '1') return;
                tab.dataset.recipePersistBound = '1';
                tab.addEventListener('click', () => sessionStorage.setItem(storageKey, String(idx)));
            });
            return true;
        }

        if (!bindRecipeTabs()) {
            const observer = new MutationObserver(() => {
                if (bindRecipeTabs()) observer.disconnect();
            });
            observer.observe(window.parent.document.body, { childList: true, subtree: true });
        }
        </script>
        """,
        height=0,
    )

    tab1, tab2, tab3, tab4, tab5 = st.tabs([
        "📝 配方建立",
        "📜 配方記錄表",
        "👀 配方預覽/修改/刪除",
        "🪅 色粉管理",
        "👹 色母換算"
    ])

    # ============================================================
    # Tab 1：配方建立
    # ============================================================
    with tab1:

        def clear_recipe_creation():
            # A submit callback clears all submitted form values before rebuilding widgets.
            for key in list(st.session_state.keys()):
                if key.startswith("form_recipe_") or key in ("ratio1", "ratio2", "ratio3"):
                    st.session_state.pop(key, None)
            st.session_state.form_recipe = None
            st.session_state.edit_recipe_index = None
            st.session_state.num_powder_rows = 5
            st.session_state.add_powder_clicked = False
            st.session_state.recipe_creation_epoch = st.session_state.get("recipe_creation_epoch", 0) + 1
            st.session_state.pop("recipe_toast", None)
    
        # ===== 配方 toast 顯示（rerun 後觸發）=====
        if st.session_state.get("recipe_toast"):
            st.toast(
                st.session_state["recipe_toast"].get("msg", "已儲存"),
                icon=st.session_state["recipe_toast"].get("icon", "✅")
            )
            st.session_state.pop("recipe_toast", None)
    
        # ===== 表單初始化 =====
        if "form_recipe" not in st.session_state or not st.session_state.form_recipe:
            st.session_state.form_recipe = {col: "" for col in columns}
            st.session_state.form_recipe.update({
                "配方類別": "原始配方", "狀態": "啟用",
                "色粉類別": "配方", "計量單位": "包",
                "淨重單位": "g", "合計類別": "無"
            })
    
        if "num_powder_rows" not in st.session_state:
            st.session_state.num_powder_rows = 5
        if "add_powder_clicked" not in st.session_state:
            st.session_state.add_powder_clicked = False
    
        fr = st.session_state.form_recipe

        # A new form identity also clears values buffered in the browser.
        with st.form(f"recipe_form_{st.session_state.get('recipe_creation_epoch', 0)}"):
            # ---------------- 基本資訊（第一橫排：5 欄） ----------------
            col1, col2, col3, col4, col5 = st.columns(5)
            with col1:
                fr["配方編號"] = st.text_input("配方編號", value=fr.get("配方編號",""), key="form_recipe_配方編號")
            with col2:
                fr["顏色"] = st.text_input("顏色", value=fr.get("顏色",""), key="form_recipe_顏色")
            with col3:
                options = [""] + customer_options
                current = f"{fr.get('客戶編號','')} - {fr.get('客戶名稱','')}" if fr.get("客戶編號") else ""
                index = options.index(current) if current in options else 0
                selected = customer_display.selectbox(st, "客戶編號", options, index=index, key="form_recipe_selected_customer")
                if selected and " - " in selected:
                    c_no, c_name = selected.split(" - ",1)
                    fr["客戶編號"] = c_no.strip()
                    fr["客戶名稱"] = c_name.strip()
            with col4:
                opts = ["原始配方","附加配方"]
                cur = fr.get("配方類別", opts[0])
                fr["配方類別"] = st.selectbox("配方類別", opts, index=opts.index(cur) if cur in opts else 0, key="form_recipe_配方類別")
            with col5:
                opts = ["啟用","停用"]
                cur = fr.get("狀態", opts[0])
                fr["狀態"] = st.selectbox("狀態", opts, index=opts.index(cur) if cur in opts else 0, key="form_recipe_狀態")

            # ---------------- 第二橫排：5 欄 ----------------
            col6, col7, col8, col9, col10 = st.columns(5)
            with col6:
                fr["原始配方"] = st.text_input("原始配方", value=fr.get("原始配方",""), key="form_recipe_原始配方")
            with col7:
                opts = ["配方","色母","色粉","添加劑","其他"]
                cur = fr.get("色粉類別", opts[0])
                fr["色粉類別"] = st.selectbox("色粉類別", opts, index=opts.index(cur) if cur in opts else 0, key="form_recipe_色粉類別")
            with col8:
                opts = ["包","桶","kg","其他"]
                cur = fr.get("計量單位", opts[0])
                fr["計量單位"] = st.selectbox("計量單位", opts, index=opts.index(cur) if cur in opts else 0, key="form_recipe_計量單位")
            with col9:
                opts = ["g","kg"]
                cur = fr.get("淨重單位", opts[0])
                fr["淨重單位"] = st.selectbox("淨重單位", opts, index=opts.index(cur) if cur in opts else 0, key="form_recipe_淨重單位")
            with col10:
                fr["淨重"] = st.text_input("色粉淨重", value=fr.get("淨重",""), key="form_recipe_淨重")

            # ---------------- Pantone / 代工倍率 / 重要提醒（1.5:0.5:3） ----------------
            pantone_col, oem_ratio_col, important_col = st.columns([1.5, 0.5, 3])
            with pantone_col:
                fr["Pantone色號"] = st.text_input("Pantone色號", value=fr.get("Pantone色號",""), key="form_recipe_Pantone色號")
            with oem_ratio_col:
                fr["代工倍率"] = st.number_input(
                    "代工倍率",
                    min_value=0.01,
                    value=float(fr.get("代工倍率", 1) or 1),
                    step=0.01,
                    key="form_recipe_oem_multiplier"
                )
            with important_col:
                fr["重要提醒"] = st.text_input("重要提醒", value=fr.get("重要提醒",""), key="form_recipe_重要提醒")
    
            # ---------------- 比例欄位 ----------------
            colr1, col_colon, colr2, colr3, col_unit = st.columns([2,0.5,2,2,1])
            with colr1: fr["比例1"] = st.text_input("比例1", value=fr.get("比例1",""), key="ratio1", label_visibility="collapsed")
            with col_colon:
                st.markdown("<div style='display:flex;justify-content:center;align-items:center;font-size:18px;font-weight:bold;height:36px;'>:</div>", unsafe_allow_html=True)
            with colr2: fr["比例2"] = st.text_input("比例2", value=fr.get("比例2",""), key="ratio2", label_visibility="collapsed")
            with colr3: fr["比例3"] = st.text_input("比例3", value=fr.get("比例3",""), key="ratio3", label_visibility="collapsed")
            with col_unit:
                st.markdown("<div style='display:flex;align-items:center;font-size:16px;height:36px;'>g/kg</div>", unsafe_allow_html=True)
    
            # ---------------- 備註 ----------------
            fr["備註"] = st.text_area("備註", value=fr.get("備註",""), key="form_recipe_備註", height=80)
    
            # ---------------- 色粉設定 ----------------
            st.markdown("##### 色粉設定")
            powder_cols = st.columns(st.session_state.num_powder_rows)
            for i, col in enumerate(powder_cols, start=1):
                fr[f"色粉編號{i}"] = col.text_input(
                    f"色粉編號{i}",
                    value=fr.get(f"色粉編號{i}",""),
                    key=f"form_recipe_色粉編號{i}"
                )
            powder_weight_cols = st.columns(st.session_state.num_powder_rows)
            for i, col in enumerate(powder_weight_cols, start=1):
                fr[f"色粉重量{i}"] = col.text_input(
                    f"色粉重量{i}",
                    value=fr.get(f"色粉重量{i}",""),
                    key=f"form_recipe_色粉重量{i}"
                )
    
            # ---------------- 合計類別與差額 ----------------
            col1, col2 = st.columns(2)
            with col1:
                category_options = ["LA","MA","S","CA","T9","料","\u2002","其他"]
                default_raw = fr.get("合計類別","無")
                default = "\u2002" if default_raw=="無" else default_raw
                if default not in category_options: default = category_options[0]
                fr["合計類別"] = st.selectbox("合計類別", category_options, index=category_options.index(default), key="form_recipe_合計類別")
            with col2:
                try:
                    net = float(fr.get("淨重") or 0)
                    total = sum(float(fr.get(f"色粉重量{i}") or 0) for i in range(1,9))
                    st.write(f"合計差額: {net - total:.2f} g/kg")
                except:
                    st.write("合計差額: 計算錯誤")
    
            # ---------------- 按鈕區 ----------------
            col1, col2, clear_col, _ = st.columns([1.4, 1.6, 0.45, 4], vertical_alignment="center")
            with col1:
                submitted  = st.form_submit_button("💾 儲存配方")
            with col2:
                add_powder = st.form_submit_button("➕ 新增色粉列")
            with clear_col:
                st.form_submit_button("↺", on_click=clear_recipe_creation,
                                      help="清空本次配方輸入並恢復預設值（已儲存配方會保留）")
    
            # ── 表單提交後處理 ──
            if submitted:
                missing_powders = []
                for i in range(1, st.session_state.num_powder_rows + 1):
                    pid = clean_powder_id(fr.get(f"色粉編號{i}",""))
                    if pid and pid not in existing_powders_str:
                        missing_powders.append(fr.get(f"色粉編號{i}",""))

                if missing_powders:
                    st.session_state.recipe_toast = {
                        "msg": f"新增失敗：以下色粉尚未建檔 {', '.join(missing_powders)}",
                        "icon": "⚠️"
                    }
                    st.rerun()
                elif fr["配方編號"].strip() == "":
                    st.warning("⚠️ 請輸入配方編號！")
                elif fr["配方類別"]=="附加配方" and fr["原始配方"].strip()=="":
                    st.warning("⚠️ 附加配方必須填寫原始配方！")
                else:
                    edit_idx = st.session_state.get("edit_recipe_index")
                    if edit_idx is not None:
                        df.iloc[edit_idx] = pd.Series(fr, index=df.columns)
                        try:
                            save_recipe_row(df, is_edit=True, edit_index=edit_idx)
                            st.session_state.recipe_toast = {"msg": f"配方 {fr['配方編號']} 已更新 Turso，等待 Sheet PUSH", "icon": "✅"}
                        except Exception as e:
                            st.session_state.recipe_toast = {"msg": f"更新 Turso 失敗：{e}", "icon": "❌"}
                            st.rerun()
                    else:
                        new_recipe_code = clean_powder_id(fr["配方編號"])
                        existing_codes = set(df["配方編號"].astype(str).map(clean_powder_id))
                        if new_recipe_code in existing_codes:
                            st.session_state.recipe_toast = {"msg": f"❌ 配方編號 {fr['配方編號']} 已存在，請勿重覆新增", "icon": "🚫"}
                            st.rerun()
                        else:
                            fr["建檔時間"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            df = pd.concat([df,pd.DataFrame([fr])], ignore_index=True)
                            try:
                                save_recipe_row(df, is_edit=False)
                                st.session_state.recipe_toast = {"msg": f"新增配方 {fr['配方編號']} 至 Turso，等待 Sheet PUSH", "icon": "✅"}
                            except Exception as e:
                                st.session_state.recipe_toast = {"msg": f"新增 Turso 失敗：{e}", "icon": "❌"}
                                st.rerun()
    
                    st.session_state.form_recipe       = {col:"" for col in columns}
                    st.session_state.form_recipe.update({
                        "配方類別": "原始配方",
                        "狀態": "啟用",
                        "色粉類別": "配方",
                        "計量單位": "包",
                        "淨重單位": "g",
                        "合計類別": "無",
                        "代工倍率": 1
                    })
                    st.session_state.edit_recipe_index = None
                    st.session_state.num_powder_rows = 5
                    reset_keys = [
                        "form_recipe_配方編號", "form_recipe_顏色", "form_recipe_selected_customer",
                        "form_recipe_配方類別", "form_recipe_狀態", "form_recipe_原始配方",
                        "form_recipe_色粉類別", "form_recipe_計量單位", "form_recipe_Pantone色號",
                        "form_recipe_oem_multiplier", "form_recipe_重要提醒", "ratio1", "ratio2", "ratio3",
                        "form_recipe_備註", "form_recipe_淨重", "form_recipe_淨重單位", "form_recipe_合計類別"
                    ] + [f"form_recipe_色粉編號{i}" for i in range(1, 9)] + [f"form_recipe_色粉重量{i}" for i in range(1, 9)]
                    for key in reset_keys:
                        st.session_state.pop(key, None)
                    st.session_state.recipe_creation_epoch = st.session_state.get("recipe_creation_epoch", 0) + 1
                    st.rerun()
    
            # ── 新增色粉列 ──
            if add_powder and not st.session_state.add_powder_clicked:
                if st.session_state.num_powder_rows < 8:
                    st.session_state.num_powder_rows += 1
                    st.session_state.recipe_toast = {"msg": "已新增一列色粉欄位", "icon": "➕"}
                else:
                    st.session_state.recipe_toast = {"msg": "色粉列已達上限（8 列）", "icon": "ℹ️"}
                st.session_state.add_powder_clicked = True
                st.rerun()
            else:
                st.session_state.add_powder_clicked = False

        st.markdown("---")
        if st.button("📥 重新載入配方資料", key="reload_recipe_data_tab1", use_container_width=True):
            invalidate_read_cache(DATABASE_CONFIG)
            try:
                invalidate_recipe_powders(st.session_state)
                latest_df = pd.DataFrame(list_recipes(DATABASE_CONFIG, include_inactive=True))
                remember_recipe_management_frame(latest_df)
                st.session_state.recipe_toast = {"msg": "已從 Google Sheet 重新載入配方資料", "icon": "🔄"}
            except Exception as e:
                st.session_state.recipe_toast = {"msg": f"重新載入失敗：{e}", "icon": "❌"}
            st.rerun()

    # ============================================================
    # Tab 2：配方記錄表
    # ============================================================
    with tab2:

        if df.empty:
            st.info("目前無資料")
            df_filtered = df.copy()
        else:
            search_text_tab2 = st.text_input(
                "搜尋（配方編號、客戶名稱/編號、Pantone）",
                key="search_recipe_multi_tab2",
                placeholder="可輸入多條件，例如：編號, 公司名, 顏色, 生產單號"
            ).strip()
            search_keywords = split_search_keywords(search_text_tab2)

            search_signature = "|".join(search_keywords)
            if "last_search_signature_tab2" not in st.session_state:
                st.session_state.last_search_signature_tab2 = search_signature

            show_cols = ["配方編號", "顏色", "客戶編號", "客戶名稱", "配方類別", "狀態", "原始配方", "Pantone色號"]
            list_columns = [c for c in (*show_cols, "建檔時間", "生命週期") if c in df.columns]
            df_filtered = filter_df_by_keywords(
                df.loc[:, list_columns],
                search_keywords,
                ["配方編號", "客戶名稱", "客戶編號", "Pantone色號"]
            ).copy()
            if not df_filtered.empty:
                if "建檔時間" in df_filtered.columns:
                    df_filtered["_建檔時間_dt"] = pd.to_datetime(df_filtered["建檔時間"], errors="coerce")
                else:
                    df_filtered["_建檔時間_dt"] = pd.NaT
                df_filtered["_原始序"] = df_filtered.index
                df_filtered = df_filtered.sort_values(
                    by=["_建檔時間_dt", "_原始序"],
                    ascending=[False, False]
                ).drop(columns=["_建檔時間_dt", "_原始序"], errors="ignore")
            total_rows  = df_filtered.shape[0]

            if search_signature != st.session_state.last_search_signature_tab2:
                st.session_state.page_tab2 = 1
                if total_rows <= 5:
                    st.session_state.recipe_cols_tab2 = 1
                elif total_rows <= 20:
                    st.session_state.recipe_cols_tab2 = 2
                else:
                    st.session_state.recipe_cols_tab2 = 3
                st.session_state.last_search_signature_tab2 = search_signature

            if search_keywords:
                render_search_summary(total_rows, extra=f"固定 {st.session_state.get('recipe_cols_tab2', 1)} 欄顯示")

            limit_options = [1, 5, 10, 20, 50, 100]
            if "limit_per_page_tab2" not in st.session_state:
                st.session_state.limit_per_page_tab2 = 1
            limit = st.session_state.limit_per_page_tab2

            if "last_limit_tab2" not in st.session_state:
                st.session_state.last_limit_tab2 = limit
            if st.session_state.last_limit_tab2 != st.session_state.limit_per_page_tab2:
                st.session_state.page_tab2      = 1
                st.session_state.last_limit_tab2 = st.session_state.limit_per_page_tab2

            total_pages = max((total_rows - 1) // limit + 1, 1)
            if "page_tab2" not in st.session_state:
                st.session_state.page_tab2 = 1
            if st.session_state.page_tab2 > total_pages:
                st.session_state.page_tab2 = total_pages

            start_idx = (st.session_state.page_tab2 - 1) * limit
            page_data = df_filtered.iloc[start_idx: start_idx + limit]

            existing_cols = [c for c in show_cols if c in page_data.columns]

            if not page_data.empty:
                display_rows = page_data[existing_cols].reset_index(drop=True).copy()
                display_rows["狀態"] = [
                    "停用" if recipe_is_inactive(row) else row.get("狀態", "啟用")
                    for row in page_data.to_dict("records")
                ]
                st.dataframe(customer_display.frame(display_rows),
                             use_container_width=True, hide_index=True)
            else:
                if search_keywords:
                    render_empty_state("查無符合的配方", hint="試試調整關鍵字或減少搜尋條件")

            render_pagination_bar(
                page_key="page_tab2",
                total_pages=total_pages,
                total_rows=total_rows,
                limit_key="limit_per_page_tab2",
                limit_options=limit_options,
                key_prefix="recipe_tab2"
            )

    # ============================================================
    # Tab 3：配方預覽/修改/刪除
    # ============================================================
    with tab3:
        if st.session_state.get("recipe_tab3_toast"):
            st.toast(
                st.session_state["recipe_tab3_toast"].get("msg", ""),
                icon=st.session_state["recipe_tab3_toast"].get("icon", "ℹ️")
            )
            st.session_state.pop("recipe_tab3_toast", None)

        if not df_recipe.empty and "配方編號" in df_recipe.columns:
            df_recipe["配方編號"] = df_recipe["配方編號"].fillna("").astype(str)

            if "select_recipe_code_page_tab3"  not in st.session_state:
                st.session_state["select_recipe_code_page_tab3"]  = ""
            if "editing_recipe_code"           not in st.session_state:
                st.session_state["editing_recipe_code"]           = None
            if "show_edit_recipe_panel"        not in st.session_state:
                st.session_state["show_edit_recipe_panel"]        = False
            if "show_delete_recipe_confirm"    not in st.session_state:
                st.session_state["show_delete_recipe_confirm"]    = False
            if "last_selected_recipe_code_tab3" not in st.session_state:
                st.session_state["last_selected_recipe_code_tab3"] = ""

            recipe_codes = [""] + sorted(df_recipe["配方編號"].dropna().unique().tolist())
            code_label_map = recipe_preview_labels(df_recipe, st.session_state)
            recipe_filter_text = st.text_input(
                " ",
                value="",
                placeholder="配方下拉搜尋（可多條件）",
                key="recipe_code_filter_tab3"
            )
            recipe_filter_keywords = split_search_keywords(recipe_filter_text)

            # 只在「非空白」選項中比對符合的配方（空白選項另外處理，避免它一直混在結果裡）
            matched_codes = [
                code for code in recipe_codes
                if code != "" and matches_all_keywords(code_label_map.get(code, ""), recipe_filter_keywords)
            ]
            current_recipe_code = st.session_state["select_recipe_code_page_tab3"]

            if recipe_filter_keywords and len(matched_codes) == 1:
                # ✅ 只符合一筆 → 直接自動選取，省去手動點下拉的步驟
                selected_code = matched_codes[0]
                st.session_state["select_recipe_code_page_tab3"] = selected_code
                st.success(f"已自動選取：{code_label_map.get(selected_code, selected_code)}")
            else:
                filtered_recipe_codes = [""] + matched_codes
                if current_recipe_code and current_recipe_code not in filtered_recipe_codes:
                    filtered_recipe_codes.append(current_recipe_code)

                # ⚠️ 不再同時傳入 index：一旦 session_state 已經有這個 key 的值
                # （例如上面自動選取那個分支寫入的），Streamlit 會因為「index 預設值」
                # 與「session_state 的值」來源衝突而跳出警告。
                # 改成只用 key 讀取現有值，若目前值不在這次選項中，才手動校正一次。
                if st.session_state.get("select_recipe_code_page_tab3") not in filtered_recipe_codes:
                    st.session_state["select_recipe_code_page_tab3"] = (
                        current_recipe_code if current_recipe_code in filtered_recipe_codes else filtered_recipe_codes[0]
                    )

                selected_code = st.selectbox(
                    "輸入配方", options=filtered_recipe_codes,
                    format_func=lambda code: code_label_map.get(code, ""),
                    key="select_recipe_code_page_tab3"
                )

            # 只在切換配方時重置面板，避免按下刪除確認時被立即清掉狀態
            if st.session_state.get("last_selected_recipe_code_tab3") != selected_code:
                st.session_state.show_edit_recipe_panel     = False
                st.session_state.editing_recipe_code        = None
                st.session_state.show_delete_recipe_confirm = False
                st.session_state["last_selected_recipe_code_tab3"] = selected_code

            if selected_code:
                df_selected = df_recipe[df_recipe["配方編號"] == selected_code]
                if not df_selected.empty:
                    recipe_row_preview  = df_selected.iloc[0].to_dict()
                    if recipe_is_inactive(recipe_row_preview):
                        st.warning("⚠️ 此為停用配方。")
                    preview_text_recipe = generate_recipe_preview_text(
                        {"配方編號": recipe_row_preview.get("配方編號")},
                        recipe_row_preview,
                        recipe_frame=df_recipe,
                    )
                    components.html(build_paper_preview(preview_text_recipe, title="配方", align_recipe_rows=True), height=paper_preview_height(preview_text_recipe), scrolling=False)

                    col_left, col_right = st.columns(2)
                    with col_left:
                        st.button("✏️ 修改", key=f"edit_recipe_btn_tab3_{selected_code}",
                                  on_click=begin_recipe_preview_edit,
                                  args=(st.session_state, selected_code))
                    with col_right:
                        is_active = recipe_row_preview.get("生命週期", "active") == "active"
                        if st.button("⏸️ 停用配方" if is_active else "▶️ 恢復配方", key=f"toggle_recipe_btn_tab3_{selected_code}"):
                            try:
                                set_recipe_active(DATABASE_CONFIG, selected_code, active=not is_active)
                            except RecipeError as exc:
                                st.error(str(exc))
                            else:
                                st.session_state.recipe_data_loaded = False
                                st.session_state["recipe_tab3_toast"] = {
                                    "msg": f"已{'恢復' if not is_active else '停用'}配方 {selected_code}", "icon": "✅"
                                }
                                st.rerun()

                    if st.session_state.get("show_delete_recipe_confirm", False):
                        st.session_state.show_delete_recipe_confirm = False

            # ── 修改配方面板 ──
            if st.session_state.get("show_edit_recipe_panel") and st.session_state.get("editing_recipe_code"):
                st.markdown("---")
                code = st.session_state.editing_recipe_code
                idx  = df_recipe[df_recipe["配方編號"] == code].index[0]
                fr   = df_recipe.loc[idx].to_dict()

                with st.form(f"edit_recipe_form_tab3_{code}"):
                    st.html("""
                    <span class="recipe-edit-compact"></span>
                    <style>
                    [data-testid="stForm"]:has(.recipe-edit-compact) {
                        padding: 12px 14px !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-testid="stVerticalBlock"] {
                        gap: 8px !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-testid="stWidgetLabel"] {
                        margin-bottom: 3px !important;
                        min-height: 0 !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-testid="stWidgetLabel"] p {
                        font-size: 13px !important;
                        line-height: 1.25 !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) :is(input, textarea) {
                        font-size: 15px !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-baseweb="input"],
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-baseweb="select"] > div {
                        min-height: 36px !important;
                        height: 36px !important;
                        font-size: 15px !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) input {
                        padding-top: 5px !important;
                        padding-bottom: 5px !important;
                    }
                    [data-testid="stForm"]:has(.recipe-edit-compact) [data-baseweb="select"] span {
                        font-size: 15px !important;
                    }
                    [data-testid="stElementContainer"]:has(> [data-testid="stHtml"] > .recipe-edit-compact) {
                        display: none;
                    }
                    </style>
                    """)

                    col1, col2, col3, col4 = st.columns(4)
                    with col1:
                        fr["配方編號"] = st.text_input("配方編號", fr.get("配方編號", ""), key=f"edit_recipe_code_{code}")
                    with col2:
                        fr["顏色"] = st.text_input("顏色", fr.get("顏色", ""), key=f"edit_recipe_color_{code}")
                    with col3:
                        cust_id  = fr.get("客戶編號", "").strip()
                        cust_name = fr.get("客戶名稱", "").strip()
                        current  = f"{cust_id} - {cust_name}" if cust_id else ""
                    
                        options = [""] + customer_options
                    
                        index_c = options.index(current) if current in options else 0
                    
                        selected = customer_display.selectbox(st,
                            "客戶編號",
                            options,
                            index=index_c,
                            key=f"edit_recipe_customer_{code}"
                        )
                    
                        if " - " in selected:
                            fr["客戶編號"], fr["客戶名稱"] = selected.split(" - ", 1)
                    with col4:
                        opts_cat = ["原始配方", "附加配方"]
                        fr["配方類別"] = st.selectbox("配方類別", opts_cat,
                            index=opts_cat.index(fr.get("配方類別", opts_cat[0])),
                            key=f"edit_recipe_category_{code}")

                    col5, col6, col7, col8 = st.columns(4)
                    with col5:
                        opts_st = ["啟用", "停用"]
                        fr["狀態"] = st.selectbox("狀態", opts_st,
                            index=opts_st.index(fr.get("狀態", opts_st[0])),
                            key=f"edit_recipe_status_{code}")
                    with col6:
                        fr["原始配方"] = st.text_input("原始配方", fr.get("原始配方", ""), key=f"edit_recipe_origin_{code}")

                    with col7:
                        color_type_options = ["配方", "色母", "色粉", "添加劑", "其他"]
                        cur_ct = fr.get("色粉類別", color_type_options[0])
                        if cur_ct not in color_type_options:
                            cur_ct = color_type_options[0]
                        fr["色粉類別"] = st.selectbox("色粉類別", color_type_options,
                            index=color_type_options.index(cur_ct), key=f"edit_recipe_color_type_{code}")
                    with col8:
                        unit_options = ["包", "kg", "桶"]
                        cur_u = fr.get("計量單位", unit_options[0])
                        if cur_u not in unit_options:
                            cur_u = unit_options[0]
                        fr["計量單位"] = st.selectbox("計量單位", unit_options,
                            index=unit_options.index(cur_u), key=f"edit_recipe_unit_{code}")

                    pantone_col, oem_ratio_col, col_net, col_net_unit = st.columns(4)
                    with pantone_col:
                        fr["Pantone色號"] = st.text_input("Pantone色號", fr.get("Pantone色號", ""), key=f"edit_recipe_pantone_{code}")
                    with oem_ratio_col:
                        fr["代工倍率"] = st.number_input(
                            "代工轉換倍率",
                            help="僅代工管理生效",
                            min_value=0.01,
                            value=float(fr.get("代工倍率", 1) or 1),
                            step=0.01,
                            key=f"edit_recipe_oem_multiplier_{code}"
                        )

                    with col_net:
                        fr["淨重"] = st.text_input("淨重", fr.get("淨重", ""), key=f"edit_recipe_net_weight_{code}")
                    with col_net_unit:
                        net_unit_options = ["g", "kg"]
                        cur_net_unit = fr.get("淨重單位", net_unit_options[0])
                        if cur_net_unit not in net_unit_options:
                            cur_net_unit = net_unit_options[0]
                        fr["淨重單位"] = st.selectbox("淨重單位", net_unit_options,
                            index=net_unit_options.index(cur_net_unit), key=f"edit_recipe_net_unit_{code}")

                    fr["重要提醒"] = st.text_input("重要提醒", fr.get("重要提醒", ""), key=f"edit_recipe_note_{code}")

                    cols_ratio = st.columns([2, 0.3, 2, 2, 1])
                    fr["比例1"] = cols_ratio[0].text_input("", fr.get("比例1", ""), key=f"edit_ratio1_{code}")
                    cols_ratio[1].markdown(":", unsafe_allow_html=True)
                    fr["比例2"] = cols_ratio[2].text_input("", fr.get("比例2", ""), key=f"edit_ratio2_{code}")
                    fr["比例3"] = cols_ratio[3].text_input("", fr.get("比例3", ""), key=f"edit_ratio3_{code}")
                    cols_ratio[4].markdown("g/kg", unsafe_allow_html=True)

                    fr["備註"] = st.text_area("備註", fr.get("備註", ""), height=68, key=f"edit_recipe_remark_{code}")

                    st.markdown("#### 色粉設定")
                    existing_rows = max(5, sum(1 for i in range(1, 9) if fr.get(f"色粉編號{i}")))
                    num_rows = st.session_state.get("edit_num_powder_rows", existing_rows)
                    st.session_state["edit_num_powder_rows"] = num_rows

                    col_add, col_minus = st.columns(2)
                    with col_add:
                        if st.form_submit_button("➕ 增加色粉列"):
                            st.session_state.edit_num_powder_rows += 1; st.rerun()
                    with col_minus:
                        if st.form_submit_button("➖ 減少色粉列") and st.session_state.edit_num_powder_rows > 5:
                            st.session_state.edit_num_powder_rows -= 1; st.rerun()

                    edit_powder_cols = st.columns(st.session_state.edit_num_powder_rows)
                    for i, col in enumerate(edit_powder_cols, start=1):
                        fr[f"色粉編號{i}"] = col.text_input(
                            f"色粉編號{i}",
                            fr.get(f"色粉編號{i}", ""),
                            key=f"edit_powder_code{i}_{code}"
                        )
                    edit_powder_weight_cols = st.columns(st.session_state.edit_num_powder_rows)
                    for i, col in enumerate(edit_powder_weight_cols, start=1):
                        fr[f"色粉重量{i}"] = col.text_input(
                            f"色粉重量{i}",
                            fr.get(f"色粉重量{i}", ""),
                            key=f"edit_powder_weight{i}_{code}"
                        )

                    cat_opts = ["LA", "MA", "S", "CA", "T9", "料", "\u2002", "其他"]
                    default  = fr.get("合計類別", "\u2002")
                    fr["合計類別"] = st.selectbox("合計類別", cat_opts,
                        index=cat_opts.index(default if default in cat_opts else "\u2002"),
                        key=f"edit_recipe_total_category_{code}")

                    entered_recipe_code = clean_powder_id(fr.get("配方編號", ""))
                    original_recipe_code = clean_powder_id(code)
                    recipe_code_changed = entered_recipe_code != original_recipe_code
                    rename_confirmed = True
                    if recipe_code_changed:
                        st.warning(
                            f"⚠️ 確認要將「配方編號」由 "
                            f"{original_recipe_code} 修改為 {entered_recipe_code or '（空白）'}？"
                        )
                        rename_confirmed = st.toggle(
                            "我已確認要修改配方編號",
                            key=f"confirm_recipe_code_change_{code}",
                        )

                    col_save, col_back = st.columns(2)
                    submitted_edit = col_save.form_submit_button("💾 儲存修改")
                    cancel         = col_back.form_submit_button("返回")

                    if submitted_edit:
                        new_recipe_code = entered_recipe_code
                        fr["配方編號"] = new_recipe_code
                        if not new_recipe_code:
                            st.error("❌ 請輸入配方編號！")
                            st.stop()
                        if recipe_code_changed and not rename_confirmed:
                            st.error("❌ 修改配方編號前，請先勾選確認訊息")
                            st.stop()
                        other_codes = set(
                            df_recipe.drop(index=idx)["配方編號"].astype(str).map(clean_powder_id)
                        )
                        if new_recipe_code in other_codes:
                            st.error(f"❌ 配方編號 {new_recipe_code} 已存在，請使用其他編號")
                            st.stop()
                        for k, v in fr.items():
                            df_recipe.at[idx, k] = v

                        # ✅ 單列更新，不整表覆寫
                        try:
                            save_recipe_row(
                                df_recipe,
                                is_edit=True,
                                edit_index=idx,
                                original_recipe_id=code,
                            )
                            success_message = (
                                f"配方編號已由 {original_recipe_code} 修改為 {new_recipe_code}，"
                                "配方資料已成功更新！"
                                if recipe_code_changed
                                else f"配方 {new_recipe_code} 已成功更新！"
                            )
                            st.success(f"✅ {success_message}")
                            st.session_state["recipe_tab3_toast"] = {
                                "msg": success_message,
                                "icon": "💾"
                            }
                        except Exception as e:
                            st.error(f"❌ 儲存失敗：{e}")
                            st.stop()

                        st.session_state.show_edit_recipe_panel = False
                        st.session_state.editing_recipe_code    = None
                        st.session_state.pop("edit_num_powder_rows", None)
                        st.rerun()

                    if cancel:
                        st.session_state.show_edit_recipe_panel = False
                        st.session_state.editing_recipe_code    = None
                        st.session_state.pop("edit_num_powder_rows", None)
                        st.session_state["recipe_tab3_toast"] = {
                            "msg": "已取消配方修改",
                            "icon": "↩️"
                        }
                        st.rerun()

    # ============================================================
    # Tab 4：色粉管理
    # ============================================================
    with tab4:

        if "color_toast" not in st.session_state:
            st.session_state.color_toast = None

        # 顯示 toast（rerun 後）
        if st.session_state.get("color_toast"):
            st.toast(st.session_state.color_toast)
            st.session_state.color_toast = None

        if "edit_color_index" not in st.session_state:
            st.session_state.edit_color_index = None

        st.session_state.df_color = df_color

        subtab_add_edit, subtab_modify_delete, subtab_replace = st.tabs([
            "☑️ 色粉資料管理", "🛠️ 色粉修改 / 刪除", "🔄 色粉編號替代"
        ])

        with subtab_add_edit:
            if "form_color" not in st.session_state:
                st.session_state.form_color = {
                    "色粉編號": "", "國際色號": "", "名稱": "",
                    "色粉類別": "色粉", "包裝": "袋", "備註": ""
                }

            with st.form("color_form_tab4"):
                col1, col2, col3 = st.columns(3)
                cid = col1.text_input("色粉編號", st.session_state.form_color["色粉編號"])
                intl = col2.text_input("國際色號", st.session_state.form_color["國際色號"])
                name = col3.text_input("名稱", st.session_state.form_color["名稱"])

                col4, col5, col6 = st.columns(3)
                category_options = list(COLOR_POWDER_CATEGORIES)
                current_category = st.session_state.form_color["色粉類別"]
                ctype = col4.selectbox(
                    "色粉類別",
                    category_options,
                    index=(
                        category_options.index(current_category)
                        if current_category in category_options
                        else 0
                    ),
                )
                package_options = ["袋", "箱", "kg"]
                current_package = st.session_state.form_color.get("包裝", "袋")
                pack = col5.selectbox(
                    "包裝",
                    package_options,
                    index=(
                        package_options.index(current_package)
                        if current_package in package_options
                        else 0
                    ),
                )
                note = col6.text_input("備註", st.session_state.form_color["備註"])
                submit_color = st.form_submit_button("💾 新增 / 修改")

            if submit_color:
                new_row = {
                    "色粉編號": cid.strip(), "國際色號": intl.strip(), "名稱": name.strip(),
                    "色粉類別": ctype, "包裝": pack, "備註": note.strip()
                }
                if new_row["色粉編號"] == "":
                    st.warning("⚠️ 請輸入色粉編號")
                else:
                    data = ColorPowderInput(
                        colorpowder_id=new_row["色粉編號"],
                        international_code=new_row["國際色號"],
                        name=new_row["名稱"], category=new_row["色粉類別"],
                        package=new_row["包裝"], notes=new_row["備註"],
                    )
                    try:
                        if st.session_state.edit_color_index is not None:
                            original_id = str(
                                df_color.loc[st.session_state.edit_color_index, "色粉編號"]
                            ).strip()
                            if data.colorpowder_id != original_id:
                                st.error("❌ 色粉編號是永久 ID，修改時不可變更")
                                st.stop()
                            update_color_powder(DATABASE_CONFIG, data)
                            st.session_state.color_toast = "✏️ 已更新 Turso；等待同步至 Sheet"
                        else:
                            create_color_powder(DATABASE_CONFIG, data)
                            st.session_state.color_toast = "➕ 已新增至 Turso；等待同步至 Sheet"
                    except ColorPowderAlreadyExists as exc:
                        st.warning(f"⚠️ {exc}")
                        st.stop()
                    except ColorPowderError as exc:
                        st.error(f"❌ {exc}")
                        st.stop()
                    except Exception as exc:
                        st.error(f"❌ 儲存 Turso 失敗，未建立同步事件：{exc}")
                        st.stop()

                    invalidate_recipe_powders(st.session_state)
                    st.session_state.edit_color_index = None
                    st.session_state.form_color = {
                        "色粉編號": "", "國際色號": "", "名稱": "",
                        "色粉類別": "色粉", "包裝": "袋", "備註": ""
                    }
                    st.rerun()

        with subtab_modify_delete:
            keyword = st.text_input("輸入色粉編號 / 名稱 / 國際色號搜尋",
                                    value=st.session_state.get("search_color_tab4", ""))
            st.session_state.search_color_tab4 = keyword.strip()

            if keyword:
                df_show = df_color[
                    df_color["色粉編號"].str.contains(keyword, case=False, na=False) |
                    df_color["名稱"].str.contains(keyword, case=False, na=False) |
                    df_color["國際色號"].str.contains(keyword, case=False, na=False)
                ]
                if df_show.empty:
                    render_empty_state("查無符合的色粉")
                else:
                    for i, row in df_show.iterrows():
                        c1, c2, c3 = st.columns([4, 1, 1])
                        with c1:
                            state_label = "啟用" if row["生命週期"] == "active" else "停用"
                            st.markdown(f"🔸 {row['色粉編號']}　{row['名稱']}　`{state_label}`")
                        with c2:
                            if st.button("✏️ 改", key=f"edit_color_{i}"):
                                st.session_state.form_color       = row.to_dict()
                                st.session_state.edit_color_index = i
                                st.session_state.color_toast = f"已載入 {row['色粉編號']}，請在新增 / 編輯表單修改"
                                # 表單在這個搜尋清單之前已渲染；必須立即 rerun，
                                # 才會以剛寫入的 form_color 顯示待修改內容。
                                st.rerun()
                        with c3:
                            active = row["生命週期"] == "active"
                            if st.button("⏸️ 停用" if active else "▶️ 恢復", key=f"toggle_color_{i}"):
                                set_color_powder_active(DATABASE_CONFIG, row["色粉編號"], active=not active)
                                invalidate_recipe_powders(st.session_state)
                                st.session_state.color_toast = f"已{'恢復' if not active else '停用'} {row['色粉編號']}"
                                st.rerun()

        with subtab_replace:
            st.markdown("#### 🔄 色粉編號替代")
            st.caption("只更新目前配方主檔；生產單、庫存、進貨與其他歷史紀錄不會變更。")
            replace_col1, replace_col2, replace_col3 = st.columns(3)
            with replace_col1:
                old_powder_input = st.text_input("舊色粉編號", key="replace_old_powder_id")
            with replace_col2:
                new_powder_input = st.text_input("新色粉編號", key="replace_new_powder_id")
            with replace_col3:
                replacement_date = st.date_input("更換日期", key="replace_powder_date")

            old_powder = clean_powder_id(old_powder_input)
            new_powder = clean_powder_id(new_powder_input)
            preview_key = (old_powder, new_powder, replacement_date.isoformat())
            all_powder_ids = {
                clean_powder_id(item.get("colorpowder_id", "")) for item in recipe_powder_entities
            }

            if st.button("🔍 檢查受影響配方", key="check_powder_replacement"):
                st.session_state.pop("powder_replacement_preview", None)
                if not old_powder or not new_powder:
                    st.warning("⚠️ 請輸入舊色粉編號與新色粉編號。")
                elif old_powder == new_powder:
                    st.error("⚠️ 新舊色粉編號不可相同。")
                elif old_powder not in all_powder_ids:
                    st.error(f"⚠️ 找不到舊色粉編號 {old_powder}。")
                elif new_powder not in all_powder_ids:
                    st.error(
                        f"⚠️ 找不到新色粉編號 {new_powder}，"
                        "請先至「色粉資料管理」建立此色粉。"
                    )
                else:
                    try:
                        preview_rows = find_recipes_using_color_powder(DATABASE_CONFIG, old_powder)
                        st.session_state.powder_replacement_preview = {
                            "key": preview_key, "rows": preview_rows,
                        }
                    except RecipeError as exc:
                        st.error(f"❌ 檢查失敗：{exc}")
                    except Exception as exc:
                        st.error(f"❌ 無法檢查受影響配方：{exc}")

            preview = st.session_state.get("powder_replacement_preview")
            if preview and preview.get("key") == preview_key:
                preview_rows = preview.get("rows", [])
                st.info(f"找到 {len(preview_rows)} 個使用 {old_powder} 的配方")
                if preview_rows:
                    st.dataframe(customer_display.frame(pd.DataFrame(preview_rows)), use_container_width=True, hide_index=True)
                    if st.button("✅ 確認執行替代", key="confirm_powder_replacement", type="primary"):
                        try:
                            updated_rows = replace_color_powder_in_recipes(
                                DATABASE_CONFIG, old_powder, new_powder, replacement_date
                            )
                        except RecipeError as exc:
                            st.error(f"❌ 色粉編號替代失敗，未完成任何修改：{exc}")
                        except Exception as exc:
                            st.error(f"❌ 色粉編號替代失敗，未完成任何修改：{exc}")
                        else:
                            invalidate_recipe_powders(st.session_state)
                            st.session_state.pop("powder_replacement_preview", None)
                            st.session_state.recipe_data_loaded = False
                            st.success(
                                f"✅ 色粉編號替代完成\n\n{old_powder} → {new_powder}\n\n"
                                f"共更新 {len(updated_rows)} 個配方"
                            )
                            st.dataframe(
                                customer_display.frame(pd.DataFrame(updated_rows)), use_container_width=True, hide_index=True
                            )
            elif preview:
                st.warning("⚠️ 輸入內容已變更，請重新檢查受影響配方。")

        if st.session_state.get("_tab4_need_rerun", False):
            st.session_state._tab4_need_rerun = False
            st.rerun()

    # ============================================================
    # Tab 5：色母換算（零下拉 ERP 搜尋版）
    # ============================================================
        # ============================================================
    # Tab 5：色母換算（零下拉 ERP 搜尋版）
    # ============================================================
    with tab5:

        st.markdown('<h3 style="font-size:18px; color:#f1f5f2;">👹 色母換算</h3>', unsafe_allow_html=True)

        # ---------------------------
        # session state init
        # ---------------------------
        for key, default in [
            ("master_batch_formula", None),
            ("master_batch_ratio", "50:1"),
            ("master_batch_additive", "CA"),
            ("master_batch_total_qty", 100000.0),
            ("master_batch_material", ""),
            ("master_batch_material_qty", 60000.0),
            ("master_batch_new_code", ""),
            ("master_batch_selected_code", ""),
            ("master_batch_calculated", None),
        ]:
            if key not in st.session_state:
                st.session_state[key] = default

        if st.session_state.master_batch_calculated is not None:
            if "additive_display" not in st.session_state.master_batch_calculated:
                st.session_state.master_batch_calculated = None

        st.markdown("**步驟 1：搜尋並點選配方**")

        # ---------------------------
        # build data
        # ---------------------------
        if not df_recipe.empty:

            active_recipe_df = df_recipe[df_recipe.get("生命週期", "active") == "active"]
            recipe_options = sorted(
                active_recipe_df["配方編號"].dropna().astype(str).unique().tolist()
            )

            recipe_option_labels = recipe_preview_labels(df_recipe, st.session_state)

            # ---------------------------
            # SEARCH BOX ONLY
            # ---------------------------
            search_text = st.text_input(
                " ",
                placeholder="多條件搜尋：客戶/配方編號/顏色",
                key="master_batch_recipe_search"
            )

            keywords = split_search_keywords(search_text)

            filtered = [
                code for code in recipe_options
                if matches_all_keywords(recipe_option_labels.get(code, ""), keywords)
            ]

            # ---------------------------
            # ONLY SHOW RESULTS WHEN USER TYPES
            # ---------------------------
            if search_text.strip():

                st.markdown("##### 搜尋結果")

                if not filtered:
                    st.info("沒有符合的配方")
                else:
                    for code in filtered[:50]:
                        col1, col2, col3 = st.columns([6, 3, 2])

                        with col1:
                            st.markdown(
                                f"<div style='font-size:15px;font-family:Arial;'>"
                                f"{recipe_option_labels.get(code, '')}</div>",
                                unsafe_allow_html=True
                            )

                        with col2:
                            st.caption(code)

                        with col3:
                            if st.button("選擇", key=f"select_{code}"):
                                st.session_state.master_batch_selected_code = code
                                st.rerun()

            # ---------------------------
            # PREVIEW
            # ---------------------------
            selected_recipe_code = st.session_state.master_batch_selected_code

            if selected_recipe_code:

                recipe_data = df_recipe[
                    df_recipe["配方編號"] == selected_recipe_code
                ].iloc[0].to_dict()

                st.session_state.master_batch_formula = recipe_data

                st.markdown("---")
                st.markdown("**原始配方預覽**")

                info_parts = [
                    f"編號：{recipe_data.get('配方編號', '')}",
                    f"顏色：{recipe_data.get('顏色', '')}"
                ]

                if recipe_data.get("比例3"):
                    info_parts.append(f"比例：{recipe_data.get('比例3')}")

                info_parts.append(f"計量單位：{recipe_data.get('計量單位', '')}")

                if recipe_data.get("Pantone色號"):
                    info_parts.append(f"Pantone：{recipe_data.get('Pantone色號')}")

                st.markdown(
                    f"<div style='font-size:16px;font-family:Arial;margin-bottom:10px;'>"
                    f"{' 　 '.join(info_parts)}</div>",
                    unsafe_allow_html=True
                )

                # ---------------------------
                # powder preview
                # ---------------------------
                preview_rows = []

                for i in range(1, 9):
                    pid = str(recipe_data.get(f"色粉編號{i}", "")).strip()
                    pwt = str(recipe_data.get(f"色粉重量{i}", "")).strip()
                    if pid and pwt:
                        preview_rows.append((pid, format_optional_decimals(pwt)))

                total_cat = recipe_data.get("合計類別", "").strip()
                net_wt = str(recipe_data.get("淨重", "") or "").strip()

                if total_cat and total_cat != "無":
                    preview_rows.append((total_cat, format_optional_decimals(net_wt)))

                if preview_rows:
                    preview_df = pd.DataFrame(preview_rows, columns=["項目", "重量"])
                    st.dataframe(
                        customer_display.frame(preview_df),
                        use_container_width=False,
                        hide_index=True,
                        column_config={
                            "項目": st.column_config.TextColumn("項目", width="medium"),
                            "重量": st.column_config.TextColumn("重量", width="small"),
                        },
                    )

                st.markdown("---")

                st.markdown("**步驟 2：設定色母比例**")
                ratio_options = ["1:1", "12.5", "20:1", "25:1", "50:1", "100:1"]
                if st.session_state.master_batch_ratio not in ratio_options:
                    st.session_state.master_batch_ratio = "25:1"
                ratio = st.selectbox("色母比例", ratio_options,
                    index=ratio_options.index(st.session_state.master_batch_ratio), key="ratio_select")
                is_one_to_one = ratio == "1:1"

                def parse_weight_value(value):
                    try:
                        text = str(value or "").strip().replace(",", "")
                        return float(text) if text else 0.0
                    except Exception:
                        return 0.0

                with st.form("master_batch_form"):
                    if is_one_to_one:
                        st.markdown("**步驟 3：填寫料號**")
                        material_code = st.text_input("料號", value=st.session_state.master_batch_material,
                            placeholder="例如：PE5100", key="material_input")
                        additive = ""
                        total_qty = parse_weight_value(recipe_data.get("淨重", ""))
                        material_qty = total_qty
                        new_code = selected_recipe_code
                    else:
                        st.markdown("**步驟 3：選擇添加劑**")
                        additive_options = ["CA", "LA", "CP(增韌劑)"]
                        if st.session_state.master_batch_additive not in additive_options:
                            st.session_state.master_batch_additive = "CA"
                        additive = st.selectbox("添加劑", additive_options,
                            index=additive_options.index(st.session_state.master_batch_additive), key="additive_select")

                        st.markdown("**步驟 4：填寫合計資料**")
                        col1, col2, col3 = st.columns(3)
                        with col1:
                            total_qty = st.number_input("總數量 (g)", min_value=0.0,
                                value=st.session_state.master_batch_total_qty, step=1000.0, key="total_quantity_input")
                        with col2:
                            material_code = st.text_input("料號", value=st.session_state.master_batch_material,
                                placeholder="例如：PE5100", key="material_input")
                        with col3:
                            material_qty = st.number_input("原料數量 (g)", min_value=0.0,
                                value=st.session_state.master_batch_material_qty, step=1000.0, key="material_quantity_input")

                        st.markdown("**步驟 5：新色母編號**")
                        new_code = st.text_input("新色母編號", value=st.session_state.master_batch_new_code,
                            placeholder="例如：26820M", key="new_code_input")

                    calculate = st.form_submit_button("🖨️ 產生配方列印" if is_one_to_one else "🧮 計算色母配方")

                if calculate:
                    ratio = str(st.session_state.get("ratio_select", ratio)).strip()
                    st.session_state.master_batch_ratio        = ratio
                    st.session_state.master_batch_additive     = additive
                    st.session_state.master_batch_total_qty    = total_qty
                    st.session_state.master_batch_material     = material_code
                    st.session_state.master_batch_material_qty = material_qty
                    st.session_state.master_batch_new_code     = new_code

                    if not material_code.strip():
                        st.warning("⚠️ 請填寫料號"); st.stop()
                    if not is_one_to_one:
                        if total_qty <= 0:
                            st.warning("⚠️ 請填寫總數量"); st.stop()
                        if material_qty <= 0:
                            st.warning("⚠️ 請填寫原料數量"); st.stop()
                        if not new_code.strip():
                            st.warning("⚠️ 請填寫新色母編號"); st.stop()

                    multiplier_map = {"12.5": 54, "20:1": 84, "25:1": 104, "50:1": 200, "100:1": 400}

                    powder_data         = []
                    total_powder_weight = 0.0

                    if is_one_to_one:
                        # ── 1:1：直接讀取原始配方，不做任何換算 ──
                        for i in range(1, 9):
                            pid = str(recipe_data.get(f"色粉編號{i}", "")).strip()
                            pwt = str(recipe_data.get(f"色粉重量{i}", "")).strip()
                            if pid and pwt:
                                try:
                                    ow = float(pwt)
                                    powder_data.append({"id": pid, "weight": ow})
                                    total_powder_weight += ow
                                except:
                                    pass

                        net_wt_val       = parse_weight_value(recipe_data.get("淨重", ""))
                        material_qty     = net_wt_val - total_powder_weight  # 原料 = 淨重 - 色粉總重
                        total_qty        = net_wt_val
                        additive_qty     = 0.0
                        additive_display = ""
                        calculated_total = net_wt_val

                    else:
                        # ── 一般換算邏輯 ──
                        multiplier = multiplier_map[ratio]
                        for i in range(1, 9):
                            pid = str(recipe_data.get(f"色粉編號{i}", "")).strip()
                            pwt = str(recipe_data.get(f"色粉重量{i}", "")).strip()
                            if pid and pwt:
                                try:
                                    ow = float(pwt)
                                    nw = ow * multiplier
                                    powder_data.append({"id": pid, "weight": nw})
                                    total_powder_weight += nw
                                except:
                                    pass

                        additive_qty     = total_qty - total_powder_weight - material_qty
                        additive_display = additive.replace("(增韌劑)", "")
                        calculated_total = total_powder_weight + additive_qty + material_qty

                        if additive_qty < 0:
                            minimum_qty = format_optional_decimals(total_powder_weight + material_qty)
                            st.error(f"❌ 總數量不足！需至少：{minimum_qty}g"); st.stop()

                    st.session_state.master_batch_calculated = {
                        "new_code":            new_code,
                        "powder_data":         powder_data,
                        "additive":            additive,
                        "additive_display":    additive_display,
                        "additive_qty":        additive_qty,
                        "material_code":       material_code,
                        "material_qty":        material_qty,
                        "total_qty":           total_qty,
                        "total_powder_weight": total_powder_weight,
                        "calculated_total":    calculated_total,
                        "ratio":               ratio,
                        "recipe_data":         recipe_data,
                        "selected_recipe_code": selected_recipe_code,
                        "print_original":      is_one_to_one,
                        "input_signature": (
                            selected_recipe_code,
                            ratio,
                            additive,
                            float(total_qty),
                            material_code.strip(),
                            float(material_qty),
                            new_code.strip(),
                        ),
                    }

                if st.session_state.master_batch_calculated is not None:
                    calc = st.session_state.master_batch_calculated
                    current_signature = (
                        selected_recipe_code,
                        ratio,
                        additive,
                        float(total_qty),
                        material_code.strip(),
                        float(material_qty),
                        new_code.strip(),
                    )
                    calc_is_stale = calc.get("input_signature") != current_signature
                    if calc_is_stale:
                        st.warning("⚠️ 目前表單內容已變更，請重新按「🧮 計算色母配方」後再下載，避免列印顯示舊比例。")
                    else:
                        st.success("✅ 色母配方計算完成")
                        st.markdown("**色母配方預覽**")

                        info_parts = [
                            f"編號：{calc['new_code']}",
                            f"顏色：{calc['recipe_data'].get('顏色', '')}",
                            f"比例：{calc['ratio']}",
                        ]
                        st.markdown(
                            f"<div style='font-size:16px;font-family:Arial;margin-bottom:10px;'>"
                            f"{' 　 '.join(info_parts)}</div>",
                            unsafe_allow_html=True
                        )

                        calc_rows = []
                        for item in calc["powder_data"]:
                            w_str = format_optional_decimals(item["weight"])
                            calc_rows.append((item["id"], w_str))
                        if not calc.get("print_original"):
                            aq_str = format_optional_decimals(calc["additive_qty"])
                            calc_rows.append((calc["additive_display"], aq_str))
                        mq_str = format_optional_decimals(calc["material_qty"])
                        calc_rows.append((calc["material_code"], mq_str))

                        calc_df = pd.DataFrame(calc_rows, columns=["色粉編號", "重量"])
                        st.dataframe(
                            customer_display.frame(calc_df),
                            use_container_width=False,
                            hide_index=True,
                            column_config={
                                "色粉編號": st.column_config.TextColumn("色粉編號", width="medium"),
                                "重量":     st.column_config.TextColumn("重量",     width="small"),
                            },
                        )

                        if calc.get("print_original"):
                            st.caption("✓ 1:1 原配方列印：套用原有色粉重量與淨重，僅替換料號。")
                        else:
                            st.caption(
                                f"✓ 色粉：{format_optional_decimals(calc['total_powder_weight'])}g"
                                f" + 添加劑：{format_optional_decimals(calc['additive_qty'])}g"
                                f" + 原料：{format_optional_decimals(calc['material_qty'])}g"
                                f" = {format_optional_decimals(calc['calculated_total'])}g"
                            )

                        # ── 列印 HTML 產生 ──
                        def generate_master_batch_html(calc_data, ratio_override=None):
                            # 1:1 時讀配方的比例1:比例2，其他比例用表單選的
                            if calc_data.get("print_original"):
                                r1 = str(calc_data["recipe_data"].get("比例1", "") or "").strip()
                                r2 = str(calc_data["recipe_data"].get("比例2", "") or "").strip()
                                if r1 and r2:
                                    ratio_display = f"{r1}:{r2}"
                                elif r1:
                                    ratio_display = r1
                                else:
                                    ratio_display = ""
                            else:
                                ratio_display = str(
                                    ratio_override if ratio_override is not None
                                    else calc_data.get("ratio", "")
                                ).strip()

                            # 全部放進同一個 <pre>，字體統一等寬
                            header_line = (
                                f"編號：{calc_data['new_code']}"
                                f"　顏色：{calc_data['recipe_data'].get('顏色', '')}"
                                f"　比例：{ratio_display}"
                            )
                            unit_line = f"{'100K':>16}"

                            body_lines = []
                            for item in calc_data["powder_data"]:
                                w_str = format_optional_decimals(item["weight"])
                                body_lines.append(f"{item['id'].ljust(12)}{w_str.rjust(8)}")

                            if not calc_data.get("print_original"):
                                aq_str = format_optional_decimals(calc_data["additive_qty"])
                                body_lines.append(
                                    f"{calc_data['additive_display'].ljust(12)}{aq_str.rjust(8)}"
                                )

                            mq_str = format_optional_decimals(calc_data["material_qty"])
                            body_lines.append(
                                f"{calc_data['material_code'].ljust(12)}{mq_str.rjust(8)}"
                            )

                            content_body = "\n".join(body_lines)
                            content = f"{header_line}\n\n{unit_line}\n{content_body}"

                            return f"""<html>
<head>
<meta charset="utf-8">
<title>色母配方列印</title>
<style>
@page {{ size: A6 landscape; margin: 10mm; }}
body {{
    margin: 0;
    padding: 0;
}}
pre {{
    font-size: 22px;
    line-height: 1.4;
    white-space: pre;
    margin-left: 25px;
    margin-top: 10px;
}}
</style>
<script>window.onload = function() {{ window.print(); }}</script>
</head>
<body>
  <pre>{content}</pre>
</body>
</html>"""

                        html_content = generate_master_batch_html(calc, ratio_override=ratio)

                        col_download, col_save = st.columns([2, 2])
                        with col_download:
                            st.download_button(
                                label="📥 下載 A5 列印 110%",
                                data=html_content.encode("utf-8"),
                                file_name=f"{calc['new_code']}_色母配方.html",
                                mime="text/html",
                                key="download_master_batch_html",
                            )
                        with col_save:
                            if calc.get("print_original"):
                                st.caption("1:1 僅供列印，不新增配方。")
                            elif st.button("💾 新增此配方到配方管理", key="save_master_batch_recipe"):
                                if calc["new_code"] in df_recipe["配方編號"].astype(str).values:
                                    st.error(f"❌ 配方編號 {calc['new_code']} 已存在")
                                else:
                                    try:
                                        ratio_parts = calc["ratio"].split(":")
                                        new_recipe = {
                                            "配方編號":   calc["new_code"],
                                            "顏色":       calc["recipe_data"].get("顏色", ""),
                                            "客戶編號":   calc["recipe_data"].get("客戶編號", ""),
                                            "客戶名稱":   calc["recipe_data"].get("客戶名稱", ""),
                                            "配方類別":   "原始配方",
                                            "狀態":       "啟用",
                                            "原始配方":   "",
                                            "色粉類別":   "色母",
                                            "計量單位":   "kg",
                                            "Pantone色號": calc["recipe_data"].get("Pantone色號", ""),
                                            "比例1":      ratio_parts[0] if len(ratio_parts) > 0 else "",
                                            "比例2":      ratio_parts[1] if len(ratio_parts) > 1 else "",
                                            "比例3":      "",
                                            "淨重":       str(calc["total_qty"]),
                                            "淨重單位":   "g",
                                            "合計類別":   calc["material_code"],
                                            "重要提醒":   f"色母換算自 {calc['selected_recipe_code']}",
                                            "備註":       calc["recipe_data"].get("備註", ""),
                                            "建檔時間":   datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                        }
                                        for i, item in enumerate(calc["powder_data"], 1):
                                            new_recipe[f"色粉編號{i}"] = item["id"]
                                            new_recipe[f"色粉重量{i}"] = str(item["weight"])
                                        next_i = len(calc["powder_data"]) + 1
                                        if next_i <= 8:
                                            new_recipe[f"色粉編號{next_i}"] = calc["additive_display"]
                                            new_recipe[f"色粉重量{next_i}"] = str(calc["additive_qty"])
                                        for i in range(1, 9):
                                            new_recipe.setdefault(f"色粉編號{i}", "")
                                            new_recipe.setdefault(f"色粉重量{i}", "")

                                        create_recipe(DATABASE_CONFIG, new_recipe)

                                        df_recipe_new = pd.concat(
                                            [df_recipe, pd.DataFrame([new_recipe])], ignore_index=True
                                        )
                                        remember_recipe_management_frame(df_recipe_new)
                                        st.success(f"✅ 配方 {calc['new_code']} 已新增至 Turso，等待 Sheet PUSH！")
                                        st.balloons()
                                    except Exception as e:
                                        st.error(f"❌ 新增失敗：{e}")
                                        import traceback
                                        st.code(traceback.format_exc())
        else:
            st.info("⚠️ 目前沒有配方資料，請先至「配方建立」新增配方")

# =============== Tab 架構結束 ===============                            
def rerun_production_order_workspace():
    """Refresh production tabs together; allow full runs in tests/initial rendering."""
    from streamlit.errors import StreamlitAPIException
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


# --- 生產單分頁 ----------------------------------------------------
@st.fragment
def render_production_order_workspace():
    """Keep production edits and tab updates inside the mounted workspace."""
    from utils.production_print_preview import build_production_order_preview, PRODUCTION_A5_ACTION_STYLE
    from utils.production_order_repository import production_order_recipe_rows
    from utils.recipe_code_review_ui import render_recipe_code_review
    import math

    # ===== 縮小整個頁面最上方空白 =====
    st.markdown("""
    <style>
    div.block-container {
        padding-top: 5px;
    }
    [data-testid="stApp"]:is([data-test-script-state="running"], [data-test-script-state="rerunRequested"])
    :is(.st-key-production_order_view label, .st-key-production_order_details [role="tablist"] button) {
        cursor: wait;
    }
    </style>
    """, unsafe_allow_html=True)
    
    # st.markdown(
    #     '<h1 style="font-size:24px; font-family:Arial; color:#F9DC5C;">🛸 生產單管理</h1>',
    #     unsafe_allow_html=True
    # )

    from pathlib import Path
    from datetime import datetime, timedelta
    import pandas as pd
    import re

    # 建立資料夾（若尚未存在）
    Path("data").mkdir(parents=True, exist_ok=True)

    # clean_powder_id / fix_leading_zero / normalize_search_text 已在模組層級定義（見上方），
    # 這裡原本重複定義了一份一模一樣的版本，每次 load_recipe() 執行都會重建這 3 個函式物件，
    # 已移除，直接沿用模組層級的版本即可，行為完全相同。

    production_data_started_at = time.perf_counter()
    production_data_cached = (
        st.session_state.get("production_data_loaded", False)
        and st.session_state.get("production_recipe_ids_version") == 3
    )
    history_future = None
    if not production_data_cached:
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
                recipes_future = executor.submit(list_recipes, DATABASE_CONFIG)
                if st.session_state.get(PRODUCTION_VIEW_KEY, "create") != "create":
                    history_future = executor.submit(
                        list_production_orders, DATABASE_CONFIG,
                        include_cancelled=True, include_recipe_snapshot=True,
                    )
                if DATABASE_CONFIG.backend == "turso":
                    executor.submit(customer_display._load)
            df_recipe = pd.DataFrame(recipes_future.result()).rename(columns=str.strip)
            if df_recipe.empty:
                df_recipe = pd.DataFrame(columns=["配方編號", "客戶名稱", "顏色", "配方類別", "狀態", "原始配方"])
            df_recipe.fillna("", inplace=True)
            for field in ("配方編號", "客戶名稱", "原始配方"):
                if field in df_recipe.columns:
                    df_recipe[field] = df_recipe[field].map(clean_powder_id)
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入配方：{exc}")
            st.stop()

        st.session_state.df_recipe = df_recipe
        st.session_state.production_data_loaded = True
        st.session_state.production_recipe_ids_version = 3
        st.session_state["production_orders_need_refresh"] = True

    df_recipe = st.session_state.df_recipe
    log_performance(
        "production_initial_data",
        production_data_started_at,
        cached=production_data_cached,
    )

    def load_production_history(prefetched_orders=None):
        previous = st.session_state.get("df_order")
        ready = previous is not None and (
            previous.empty or "_recipe_snapshot_json" in previous.columns
        )
        if ready and not st.session_state.get("production_orders_need_refresh"):
            return previous
        started_at = time.perf_counter()
        if prefetched_orders is not None:
            orders = prefetched_orders.result()
        else:
            orders = list_production_orders(
                DATABASE_CONFIG, include_cancelled=True, include_recipe_snapshot=True,
            )
        frame = pd.DataFrame(orders).fillna("").astype(str)
        st.session_state.df_order = frame
        st.session_state.pop("production_orders_need_refresh", None)
        log_performance("production_history_data", started_at)
        return frame

    # ===== 完整初始化庫存（初始 + 進貨 - 已用） =====
    # ===== 庫存計算函式 =====
    def calculate_current_stock():
        """
        計算截至「今天」的實際庫存
        邏輯：與庫存區 calc_usage_for_stock() 完全一致
        """
        stock_dict = {}
        
        try:
            df_stock = pd.DataFrame(list_inventory_movements(DATABASE_CONFIG))
        except Exception as e:
            st.warning(f"⚠️ 無法讀取庫存記錄：{e}")
            return stock_dict

        if df_stock.empty:
            return stock_dict
        
        # ⚠️ 定義「今天」作為結束日
        today = pd.Timestamp.today().normalize()
        
        # 清理資料
        df_stock["類型"] = df_stock["類型"].astype(str).str.strip()
        df_stock["色粉編號"] = df_stock["色粉編號"].astype(str).str.strip()
        if "日期" in df_stock.columns:
            df_stock["日期"] = pd.to_datetime(df_stock["日期"], errors="coerce")
        
        # === 步驟 1：找出每個色粉的「最新初始庫存」及其日期 ===
        initial_stocks = {}
        
        stock_records = df_stock.to_dict("records")
        for row in stock_records:
            if row["類型"] != "初始":
                continue
            
            pid = row.get("色粉編號", "")
            if not pid:
                continue
            
            try:
                qty = float(row.get("數量", 0))
            except:
                qty = 0.0
            
            if str(row.get("單位", "g")).lower() == "kg":
                qty *= 1000
            
            row_date = row.get("日期")
            if pd.isna(row_date):
                row_date = pd.Timestamp('2000-01-01')
            
            if pid not in initial_stocks:
                initial_stocks[pid] = {"qty": qty, "date": row_date}
            # 同一天可能有多筆歷史期初；repository 順序較後者是較新的寫入。
            elif row_date >= initial_stocks[pid]["date"]:
                initial_stocks[pid] = {"qty": qty, "date": row_date}
        
        for pid, data in initial_stocks.items():
            stock_dict[pid] = data["qty"]
        
        # === 步驟 2：累加「起算點 ~ 今天」的進貨 ===
        # 先取得所有進貨記錄的色粉，建立起算點
        df_in = df_stock[df_stock["類型"].astype(str).str.strip() == "進貨"].copy()
        for pid in df_in["色粉編號"].unique():
            if pid not in initial_stocks:
                # ✅ 找到該色粉最早的進貨日期作為起算點
                pid_in = df_in[df_in["色粉編號"] == pid]
                min_in_date = pid_in["日期"].min() if not pid_in.empty else pd.Timestamp('2000-01-01')
                initial_stocks[pid] = {"qty": 0.0, "date": min_in_date}
                stock_dict[pid] = 0.0
        
        for row in stock_records:
            if row["類型"] != "進貨":
                continue
            
            pid = row.get("色粉編號", "")
            if not pid:
                continue
            
            row_date = row.get("日期")
            
            # 檢查進貨日期是否在「起算點 ~ 今天」之間
            if pd.isna(row_date):
                should_add = True
            else:
                should_add = (
                    row_date >= initial_stocks[pid]["date"] and
                    row_date <= today
                )
            
            if should_add:
                try:
                    qty = float(row.get("數量", 0))
                except:
                    qty = 0.0
                
                if str(row.get("單位", "g")).lower() == "kg":
                    qty *= 1000
                
                stock_dict[pid] += qty
        
        # === 步驟 3：扣除「起算點 ~ 今天」的生產單用量 ===
        from utils.production_inventory import active_production_orders
        df_order_hist = active_production_orders(load_production_history())
        if df_order_hist.empty:
            return stock_dict

        # ✅ 防止同一張生產單因重複寫入而被多次計算（保留最新一筆）
        if "生產單號" in df_order_hist.columns:
            if "建立時間" in df_order_hist.columns:
                df_order_hist["建立時間"] = pd.to_datetime(df_order_hist["建立時間"], errors="coerce")
                df_order_hist = df_order_hist.sort_values("建立時間").drop_duplicates(
                    subset="生產單號", keep="last"
                )
            else:
                df_order_hist = df_order_hist.drop_duplicates(subset="生產單號", keep="last")

        if "生產日期" in df_order_hist.columns:
            df_order_hist["生產日期"] = pd.to_datetime(df_order_hist["生產日期"], errors="coerce")
        
        df_recipe_hist = st.session_state.get("df_recipe", pd.DataFrame()).copy()

        # ✅ 確保必要欄位存在，並預先建立 O(1) lookup。舊版會對每張
        # 生產單掃描整份配方表兩次，資料量大時會呈平方成長。
        powder_cols = [f"色粉編號{i}" for i in range(1, 9)]
        for c in powder_cols + ["配方編號", "配方類別", "原始配方"]:
            if c not in df_recipe_hist.columns:
                df_recipe_hist[c] = ""

        main_recipe_by_id = {}
        additions_by_original = {}
        for recipe_row in df_recipe_hist.to_dict("records"):
            recipe_id = str(recipe_row.get("配方編號", "")).strip()
            recipe_type = str(recipe_row.get("配方類別", "")).strip()
            original_id = str(recipe_row.get("原始配方", "")).strip()
            if recipe_id and recipe_id not in main_recipe_by_id:
                main_recipe_by_id[recipe_id] = recipe_row
            if recipe_type == "附加配方" and original_id:
                additions_by_original.setdefault(original_id, []).append(recipe_row)

        for order_hist in df_order_hist.to_dict("records"):
            order_date = order_hist.get("生產日期")
            
            # ✅ 沒有日期的訂單直接跳過
            if pd.isna(order_date):
                continue
            
            recipe_id = str(order_hist.get("配方編號", "")).strip()
            if not recipe_id:
                continue
            
            # ✅ 只處理這張訂單的主配方與附加配方；lookup 已在迴圈外建立。
            recipe_rows = []
            main_recipe = main_recipe_by_id.get(recipe_id)
            if main_recipe is not None:
                recipe_rows.append(main_recipe)
            recipe_rows.extend(additions_by_original.get(recipe_id, ()))
            
            # 計算包裝總量（kg）
            packs_total_kg = calc_packs_total_kg(order_hist)
            
            if packs_total_kg <= 0:
                continue
            
            # ✅ 建立這張訂單已處理的色粉集合（避免重複扣除）
            processed_powders = set()
            
            # 逐配方計算用量
            for rec in recipe_rows:
                pvals = [str(rec.get(f"色粉編號{i}", "")).strip() for i in range(1, 9)]
                
                for i, pid in enumerate(pvals, 1):
                    if not pid or pid.endswith(("01", "001", "0001")):
                        continue
                    
                    # ✅ 避免同一色粉在同一張訂單中重複扣除
                    if pid in processed_powders:
                        continue
                    
                    # ✅ 只處理有庫存記錄的色粉
                    if pid not in stock_dict:
                        continue
                    
                    # ✅ 檢查日期範圍（使用起算日期）
                    order_date_norm = order_date.normalize()
                    
                    # 取得起算日期
                    if pid in initial_stocks:
                        init_start_date = initial_stocks[pid]["date"].normalize()
                    else:
                        # 沒有初始庫存的色粉，使用最早的日期
                        init_start_date = pd.Timestamp('2000-01-01').normalize()
                    
                    if order_date_norm < init_start_date:
                        continue
                    if order_date_norm > today:
                        continue
                    
                    try:
                        ratio_g = float(rec.get(f"色粉重量{i}", 0) or 0)
                    except:
                        ratio_g = 0.0
                    
                    if ratio_g <= 0:
                        continue
                    
                    # ✅ 計算用量（g） = 色粉重量 * 包裝總量
                    total_used_g = ratio_g * packs_total_kg
                    
                    if pid in stock_dict:
                        stock_dict[pid] -= total_used_g
                        processed_powders.add(pid)  # ✅ 標記已處理
        
        return stock_dict
    
    # ============================================================
    # 共用顯示函式（正式流程使用）
    # ============================================================
    def format_option(r):
        label = f"{r['配方編號']} | {r['顏色']} | {r['客戶名稱']}"
        if r.get("配方類別", "") == "附加配方":
            label += "（附加配方）"
        return label

    def format_option_with_status(row):
        base = format_option(row)  # 你原本的顯示格式
        status = str(row.get("狀態", "")).strip()
        if status == "停用":
            return f"🚫 {base} 【停用】"
        return base

    def generate_next_production_order_id():
        """依「當日最大流水號 + 1」產生生產單號，避免刪單後重複編號。"""
        today_str = datetime.now().strftime("%Y%m%d")
        id_pattern = re.compile(rf"^{today_str}-(\d+)$")

        max_seq = 0

        try:
            orders = pd.DataFrame(list_production_orders(DATABASE_CONFIG, include_cancelled=True))
        except Exception:
            try:
                orders = load_production_history()
            except Exception as exc:
                st.error(f"❌ 無法從 Turso 載入生產單：{exc}")
                st.stop()

        if "生產單號" in orders.columns:
            for raw_id in orders["生產單號"].astype(str):
                m = id_pattern.match(raw_id.strip())
                if not m:
                    continue
                try:
                    max_seq = max(max_seq, int(m.group(1)))
                except Exception:
                    continue

        return f"{today_str}-{max_seq + 1:03d}"

    def find_active_oem_duplicate(recipe_code):
        """色母生產單新增前檢查：Turso 是否已有同配方編號、
        且尚未結案（狀態 ≠ ✅ 已結案）的代工單。有的話回傳最新（依建立時間排序）的那一筆。"""
        recipe_code = str(recipe_code or "").strip()
        if not recipe_code:
            return None
        try:
            df_oem_check = pd.DataFrame(list_outsourcing_orders(DATABASE_CONFIG))
        except Exception:
            return None
        if df_oem_check.empty or "配方編號" not in df_oem_check.columns:
            return None

        df_oem_check = df_oem_check.copy()
        df_oem_check["配方編號"] = df_oem_check["配方編號"].astype(str).str.strip()
        if "狀態" in df_oem_check.columns:
            df_oem_check["狀態"] = df_oem_check["狀態"].astype(str).str.strip()
        else:
            df_oem_check["狀態"] = ""

        matches = df_oem_check[
            (df_oem_check["配方編號"] == recipe_code) &
            (df_oem_check["狀態"] != "✅ 已結案")
        ]
        if matches.empty:
            return None

        if "建立時間" in matches.columns:
            matches = matches.sort_values("建立時間", ascending=False)
        return matches.iloc[0].to_dict()

    def find_same_day_order_duplicate(recipe_code):
        """非色母生產單新增前檢查：是否已有同配方編號、且生產日期為今天的有效舊單。
        有的話回傳最新（依建立時間排序）的那一筆。"""
        recipe_code = str(recipe_code or "").strip()
        if not recipe_code:
            return None
        try:
            # 合併只能以有效單為目標；已取消單不可因同配方再觸發合併提示。
            df_order_check = pd.DataFrame(list_production_orders(DATABASE_CONFIG))
        except Exception:
            return None
        if df_order_check.empty or "配方編號" not in df_order_check.columns:
            return None

        today_str = datetime.now().strftime("%Y-%m-%d")
        df_order_check = df_order_check.copy()
        df_order_check["配方編號"] = df_order_check["配方編號"].astype(str).str.strip()
        df_order_check["生產日期"] = df_order_check.get("生產日期", "").astype(str).str.strip()

        matches = df_order_check[
            (df_order_check["配方編號"] == recipe_code) &
            (df_order_check["生產日期"] == today_str)
        ]
        if matches.empty:
            return None

        if "建立時間" in matches.columns:
            matches = matches.sort_values("建立時間", ascending=False)
        return matches.iloc[0].to_dict()

    def clear_production_merge_cache(recipe_code):
        """生產單生命週期改變後，清除該配方的重複檢查結果。"""
        recipe_code = str(recipe_code or "").strip()
        if not recipe_code:
            return
        cache_prefixes = (
            f"merge_match_{recipe_code}_",
            f"merge_decision_{recipe_code}_",
            f"merge_radio_{recipe_code}_",
        )
        for key in list(st.session_state.keys()):
            if key.startswith(cache_prefixes):
                st.session_state.pop(key, None)

    # =============== Tab 架構開始 ===============
    if st.session_state.get("order_toast"):
        st.toast(
            st.session_state["order_toast"].get("msg", ""),
            icon=st.session_state["order_toast"].get("icon", "ℹ️")
        )
        st.session_state.pop("order_toast", None)

    # 預覽內層的兩個分頁仍由瀏覽器保留選取位置。
    components.html(
        """
        <script>
        (function () {
          const restored = new WeakSet();
          const previousObserver = window.parent.__productionTabObserver;
          if (previousObserver) previousObserver.disconnect();

          // A pointer click on Clear should discard the current field instead
          // of committing it on blur and starting a competing widget rerun.
          const parentWindow = window.parent;
          if (!parentWindow.__productionClearPointerBound) {
            parentWindow.document.addEventListener("pointerdown", event => {
              if (event.button === 0 && event.target instanceof parentWindow.Element
                  && event.target.closest(".st-key-clear_production_draft_tab1 button:not(:disabled)")) {
                event.preventDefault();
              }
            }, true);
            parentWindow.__productionClearPointerBound = true;
          }

          if (!parentWindow.__productionNavigationGuardBound) {
            const doc = parentWindow.document;
            const navigation = ".st-key-production_order_view, .st-key-production_order_details [role='tablist']";
            const activationKeys = new Set(["Enter", " ", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"]);

            function guardProductionNavigation(event) {
              // Keep the mounted view in place until Streamlit finishes the current run.
              // Programmatic clicks still restore the saved tab or open a search result.
              if (!event.isTrusted || !(event.target instanceof parentWindow.Element)
                  || !event.target.closest(navigation)
                  || (event.type === "keydown" && !activationKeys.has(event.key))) return;
              const scriptState = doc.querySelector('[data-testid="stApp"]')?.dataset.testScriptState;
              if (scriptState === "running" || scriptState === "rerunRequested") {
                event.preventDefault();
                event.stopImmediatePropagation();
              }
            }
            doc.addEventListener("click", guardProductionNavigation, true);
            doc.addEventListener("keydown", guardProductionNavigation, true);
            parentWindow.__productionNavigationGuardBound = true;
          }

          function bindTabGroup(storageKey, tabTexts) {
            const doc = window.parent.document;
            const tablists = Array.from(doc.querySelectorAll('div[role="tablist"]'));
            const tablist = tablists.find(candidate => {
              const labels = Array.from(candidate.querySelectorAll('button[role="tab"]'))
                .map(tab => tab.textContent.trim());
              return labels.length === tabTexts.length && tabTexts.every((label, idx) => labels[idx] === label);
            });
            if (!tablist) return;
            const tabs = Array.from(tablist.querySelectorAll('button[role="tab"]'));
            if (!restored.has(tablist)) {
              restored.add(tablist);
              const savedIndex = Number.parseInt(window.parent.sessionStorage.getItem(storageKey), 10);
              if (Number.isInteger(savedIndex) && tabs[savedIndex]
                  && tabs[savedIndex].getAttribute('aria-selected') !== 'true') {
                tabs[savedIndex].click();
              }
            }
            tabs.forEach((tab, idx) => {
              if (tab.dataset.orderPersistBound === '1') return;
              tab.dataset.orderPersistBound = '1';
              tab.addEventListener('click', () => {
                window.parent.sessionStorage.setItem(storageKey, String(idx));
              });
            });
          }
          function bindOrderTabs() {
            bindTabGroup("order_mgmt_detail_tab", ["👀 預覽", "🛠️ 修改 / 取消"]);
          }
          bindOrderTabs();
          const observer = new MutationObserver(bindOrderTabs);
          observer.observe(window.parent.document.body, { childList: true, subtree: true });
          window.parent.__productionTabObserver = observer;
        })();
        </script>
        """,
        height=0,
        width=0,
    )

    production_view = st.radio(
        "生產單功能", tuple(PRODUCTION_VIEWS), format_func=PRODUCTION_VIEWS.__getitem__,
        horizontal=True, key=PRODUCTION_VIEW_KEY, label_visibility="collapsed",
    )
    retain_production_widgets(st.session_state, production_view)
    if production_view != "create":
        try:
            df_order = load_production_history(history_future).copy()
        except Exception as exc:
            previous_orders = st.session_state.get("df_order")
            if previous_orders is None or (
                not previous_orders.empty and "_recipe_snapshot_json" not in previous_orders.columns
            ):
                st.error(f"❌ 無法從 Turso 載入生產單：{exc}")
                st.stop()
            logging.exception("Could not refresh production orders")
            st.warning("生產單清單暫時無法更新，目前顯示上次載入的資料。")
            df_order = previous_orders.copy()
    # ============================================================
    # Tab 1: 生產單建立
    # ============================================================
    if production_view == "create":
        # ================== Tab1 安全初始化 ==================
        # 確保控制旗標存在
        if "show_confirm_panel" not in st.session_state:
            st.session_state["show_confirm_panel"] = False
        if "new_order" not in st.session_state:
            st.session_state["new_order"] = None
        if "new_order_saved" not in st.session_state:
            st.session_state["new_order_saved"] = False

        # ===== Tab1 下載狀態初始化 =====
        if "downloaded_html_tab1" not in st.session_state:
            st.session_state["downloaded_html_tab1"] = False
        
        # ===== 搜尋表單 =====
        # ⚠️ 這裡故意不用 st.form：表單裡的欄位要等「送出」才會生效，
        # 之前搜尋框包在表單裡，換配方編號打完字後下面的結果不會馬上更新，
        # 一定要按 Enter/新增或重新整理才會生效，改成一般元件後打完就會立刻反應。
        clear_revision = st.session_state.get("production_draft_clear_revision", 0)
        search_suffix = f"_{clear_revision}" if clear_revision else ""
        search_text_key = f"search_text_tab1{search_suffix}"
        recipe_picker_key = f"search_add_form_selected_recipe_tab1{search_suffix}"

        def clear_production_draft():
            draft = st.session_state.get("new_order") or {}
            clear_production_merge_cache(draft.get("配方編號", ""))
            reset_production_order_draft_state(st.session_state, "", "", force=True)
            # The browser may still have uncommitted text from the old draft.
            st.session_state.pop(search_text_key, None)
            st.session_state.pop(recipe_picker_key, None)
            st.session_state["production_draft_clear_revision"] = clear_revision + 1
            st.session_state["production_draft_cleared"] = True

        col1, col2, clear_col, _ = st.columns([3, 1, 1, 7.5], vertical_alignment="center")

        with col1:
            search_text_tab1 = st.text_input(
                label="搜尋配方",
                label_visibility="collapsed",
                placeholder="🔎 多條件搜尋：配方編號, 客戶名稱, 顏色",
                key=search_text_key
            )

        with col2:
            add_btn = st.button("➕ 新增", key="search_add_btn_tab1")
        cleared = clear_col.button(
            "↺ 清空", key="clear_production_draft_tab1", on_click=clear_production_draft,
            help="清空目前輸入與配方選取，開始下一張生產單（已儲存資料會保留）",
        )
        if cleared:
            st.toast("已清空生產單草稿。")
        
        # ===== 關鍵字拆分 =====
        keywords = split_search_keywords(search_text_tab1)
               
        filtered = df_recipe
        if keywords:
            search_df = df_recipe[["配方編號", "客戶名稱", "顏色"]].astype(str)
            search_df["_search_text"] = (
                search_df["配方編號"] + " " + search_df["客戶名稱"] + " " + search_df["顏色"]
            ).str.lower()
            mask = pd.Series(True, index=search_df.index)
            for kw in keywords:
                mask &= search_df["_search_text"].str.contains(kw.lower(), na=False, regex=False)
            filtered = df_recipe[mask]

        # A complete recipe ID takes priority over substring matches (917 / 1917 / 917A).
        exact_code = search_text_tab1.strip().casefold()
        if exact_code:
            exact = filtered[filtered["配方編號"].astype(str).str.strip().str.casefold() == exact_code]
            if not exact.empty:
                filtered = exact

        # The picker only needs label fields. Read the full row after selection.
        label_fields = ["配方編號", "顏色", "客戶名稱", "配方類別", "狀態"]
        option_map = {}
        for position, row in enumerate(filtered.reindex(columns=label_fields).to_dict("records")):
            option_map[format_option_with_status(row)] = position

        # ===== 顯示選擇結果 =====
        if not option_map:
            render_empty_state("查無符合的配方")
            selected_label = None
        elif len(option_map) == 1 and (keywords or not st.session_state.get("production_draft_cleared", False)):
            selected_label = next(iter(option_map))
        else:
            selected_label = customer_display.selectbox(st,
                "選擇配方",
                ["請選擇"] + list(option_map),
                index=0,
                key=recipe_picker_key
            )

        selected_row = None
        if selected_label in option_map:
            selected_row = filtered.iloc[option_map[selected_label]].to_dict()
            selected_row["label"] = selected_label

        def renamed_recipe_for_new_order(code):
            reset_production_order_draft_state(st.session_state, "", "", force=True)
            st.session_state[search_text_key] = code
            st.session_state[recipe_picker_key] = "請選擇"
            st.session_state["production_data_loaded"] = False
            st.session_state["recipe_data_loaded"] = False
            st.session_state["oem_data_loaded"] = False
            invalidate_inventory_caches()
            invalidate_read_cache(DATABASE_CONFIG)

        for notice_key, notify in (("recipe_code_review_notice", st.success),
                                   ("recipe_code_review_error", st.error)):
            if st.session_state.get(notice_key):
                notify(st.session_state.pop(notice_key))

        if selected_row is not None:
            # Saved orders and history never prompt or rename from this path.
            saved_order = st.session_state.get("new_order") or {}
            already_saved = (st.session_state.get("new_order_saved", False)
                             and saved_order.get("配方編號") == selected_row.get("配方編號"))
            if not already_saved and not render_recipe_code_review(
                    DATABASE_CONFIG, selected_row["配方編號"], on_renamed=renamed_recipe_for_new_order):
                selected_row = None
                selected_label = None

        active_order = st.session_state.get("new_order") or {}
        active_recipe_code = str(active_order.get("配方編號", "")).strip()
        selected_recipe_code = str((selected_row or {}).get("配方編號", "")).strip()
        if not selected_recipe_code:
            if active_recipe_code:
                reset_production_order_draft_state(st.session_state, "", "")
            if add_btn:
                st.warning("請先選擇有效配方")
        elif selected_recipe_code != active_recipe_code or (add_btn and st.session_state["new_order_saved"]):
            if selected_row.get("狀態") == "停用":
                reset_production_order_draft_state(st.session_state, "", "")
                st.warning("⚠️ 此配方已停用，請勿使用")
            else:
                clear_production_merge_cache(selected_recipe_code)
                new_id = generate_next_production_order_id()
                reset_production_order_draft_state(st.session_state, new_id, selected_recipe_code, force=True)
                order = {}
                main_recipe_code = selected_row.get("配方編號", "").strip()
                df_recipe["配方類別"] = df_recipe["配方類別"].astype(str).str.strip()
                df_recipe["原始配方"] = df_recipe["原始配方"].astype(str).str.strip()
                附加配方 = df_recipe[
                    (df_recipe["配方類別"] == "附加配方") &
                    (df_recipe["原始配方"] == main_recipe_code)
                ]

                all_colorants = []
                for i in range(1, 9):
                    id_key = f"色粉編號{i}"
                    wt_key = f"色粉重量{i}"
                    id_val = selected_row.get(id_key, "")
                    wt_val = selected_row.get(wt_key, "")
                    if id_val or wt_val:
                        all_colorants.append((id_val, wt_val))

                for _, sub in 附加配方.iterrows():
                    for i in range(1, 9):
                        id_key = f"色粉編號{i}"
                        wt_key = f"色粉重量{i}"
                        id_val = sub.get(id_key, "")
                        wt_val = sub.get(wt_key, "")
                        if id_val or wt_val:
                            all_colorants.append((id_val, wt_val))

                order.update({
                    "生產單號": new_id,
                    "生產日期": datetime.now().strftime("%Y-%m-%d"),
                    "建立時間": (datetime.utcnow() + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
                    "配方編號": selected_row.get("配方編號", search_text_tab1),
                    "顏色": selected_row.get("顏色", ""),
                    "客戶名稱": selected_row.get("客戶名稱", ""),
                    "Pantone 色號": selected_row.get("Pantone色號", ""),
                    "計量單位": selected_row.get("計量單位", ""),
                    "備註": str(selected_row.get("備註", "")).strip(),
                    "重要提醒": str(selected_row.get("重要提醒", "")).strip(),
                    "合計類別": str(selected_row.get("合計類別", "")).strip(),
                    "色粉類別": selected_row.get("色粉類別", "").strip(),
                })

                for i in range(1, 9):
                    id_key = f"色粉編號{i}"
                    wt_key = f"色粉重量{i}"
                    if i <= len(all_colorants):
                        id_val, wt_val = all_colorants[i-1]
                        order[id_key] = id_val
                        order[wt_key] = wt_val
                    else:
                        order[id_key] = ""
                        order[wt_key] = ""

                st.session_state["new_order"] = order
                st.session_state["show_confirm_panel"] = True
        if selected_row is not None and len(option_map) == 1 and st.session_state["show_confirm_panel"]:
            st.success(f"已自動選取：{selected_label}")

        # ===== 顯示「新增後欄位填寫區塊」（必須在按鈕處理之外）=====
        order = st.session_state.get("new_order")
        if order is None or not isinstance(order, dict):
            order = {}
        
        
        recipe_id_raw = order.get("配方編號", "").strip()
        recipe_id = clean_powder_id(recipe_id_raw)
        
        matched = df_recipe[df_recipe["配方編號"].map(clean_powder_id) == recipe_id]
        if matched.empty and recipe_id:
            # Keep older orders with padded recipe references readable, while
            # always preferring the actual stored ID for new selections.
            matched = df_recipe[df_recipe["配方編號"].map(lambda x: fix_leading_zero(clean_powder_id(x))) == fix_leading_zero(recipe_id)]
        
        if not matched.empty:
            recipe_row = matched.iloc[0].to_dict()
            recipe_row = {k.strip(): ("" if v is None or pd.isna(v) else str(v)) for k, v in recipe_row.items()}
            recipe_id = clean_powder_id(recipe_row.get("配方編號", recipe_id))
            st.session_state["recipe_row_cache"] = recipe_row
        else:
            recipe_row = {}
        
        show_confirm_panel = st.session_state.get("show_confirm_panel", False)

        # ===== 處理附加配方 =====
        if recipe_id:

            # 📌 附加配方只查詢一次
            def get_additional_recipes(df, main_recipe_code):
                df = df.copy()
                df["配方類別"] = df["配方類別"].astype(str).str.strip()
                df["原始配方"] = df["原始配方"].astype(str).str.strip()
                main_code = str(main_recipe_code).strip()
                return df[
                    (df["配方類別"] == "附加配方") &
                    (df["原始配方"] == main_code)
                ]

            additional_recipes = get_additional_recipes(df_recipe, recipe_id)

            if additional_recipes.empty:
                order["附加配方"] = []

            else:
                st.markdown(
                    f"<span style='font-size:14px; font-weight:bold;'>附加配方清單（共 {len(additional_recipes)} 筆）</span>",
                    unsafe_allow_html=True
                )

                order["附加配方"] = [
                    {
                        k.strip(): (
                            "" if v is None or pd.isna(v) else str(v)
                        )
                        for k, v in row.to_dict().items()
                    }
                    for _, row in additional_recipes.iterrows()
                ]

        else:
            order["附加配方"] = []
    
        st.session_state.new_order = order
    
        # ===== 顯示詳情填寫表單 =====
        if show_confirm_panel:
            # 明細開啟後才需要低庫存檢查所用的庫存資料。
            now = datetime.now()
            stock_recalc_interval_sec = 180
            last_calc_time = st.session_state.get("stock_calc_time")

            should_recalc_stock = (
                "last_final_stock" not in st.session_state
                or last_calc_time is None
                or not isinstance(last_calc_time, datetime)
                or (now - last_calc_time).total_seconds() > stock_recalc_interval_sec
            )

            stock_calculation_started_at = time.perf_counter()
            stock_notice = st.container()
            if should_recalc_stock:
                with stock_notice:
                    try:
                        st.session_state["last_final_stock"] = calculate_current_stock()
                    except Exception as exc:
                        st.error(f"❌ 無法從 Turso 載入生產單：{exc}")
                        st.stop()
                st.session_state["stock_calc_time"] = now
            log_performance(
                "production_stock_calculation",
                stock_calculation_started_at,
                cached=not should_recalc_stock,
            )
        
            # ✅【關鍵】第一次進入時，從配方帶入預設值
            if initialize_production_order_recipe_widgets(
                st.session_state, order, recipe_row
            ):
                order["備註"] = recipe_row.get("備註", "")
                order["重要提醒"] = recipe_row.get("重要提醒", "")
                order["合計類別"] = recipe_row.get("合計類別", "")
            # Keep the layout above the package fields stable during widget reruns.
            st.markdown("---")
            st.markdown("<span style='font-size:20px; font-weight:bold;'>新增生產單詳情填寫</span>", unsafe_allow_html=True)

            recipe_is_colorant = recipe_row.get("色粉類別", "").strip() == "色母"
            if recipe_is_colorant:
                display_as_actual_kg = st.toggle(
                    "實際公斤顯示（關閉：1 = 100kg／開啟：1 = 1kg）",
                    value=(
                        order.get("出貨數量顯示方式") or order.get("色母數量模式")
                    ) == "實際公斤（1 = 1kg）",
                    key="form_colorant_quantity_mode_tab1",
                    help="開啟後，記錄表及生產單預覽／列印以實際公斤顯示包裝重量。",
                )
                colorant_quantity_mode = (
                    "實際公斤（1 = 1kg）"
                    if display_as_actual_kg
                    else "100kg 倍率（1 = 100kg）"
                )
                st.caption("💡 選「實際公斤」後輸入 1，記錄表及生產單預覽／列印會以 1 公斤顯示包裝重量。")
            else:
                colorant_quantity_mode = ""

            # =========================================================
            # 🔁 重複配方檢查：
            # 　色母 → 比對「代工進度表」（代工管理）裡尚未結案的代工單
            # 　非色母 → 比對「生產單」裡今天已建立的舊單
            # 找到的話提示是否要合併，而不是另外建立一張新的。
            # ⚠️ 這張單「這次」如果已經成功存檔過了，就不用再檢查/顯示了，
            # 不然存檔成功後畫面沒收起來，會被自己剛存好的那張單嚇到，
            # 誤以為又冒出一張重複的單。
            # =========================================================
            if st.session_state.get("new_order_saved", False):
                dup_match = {}
            else:
                order_no_for_dup = str(order.get("生產單號", "")).strip()
                recipe_code_for_dup = str(order.get("配方編號", "")).strip()
                is_colorant_for_dup = recipe_is_colorant
                # ⚠️ 用「配方編號＋類型」當快取 key，不要用生產單號：
                # 生產單號要等真正存檔才會定案，換配方重新搜尋時常常還是同一個草稿單號，
                # 用單號當 key 會導致換配方後還沿用上一個配方算出來的舊結果。
                dup_cache_key_base = f"{recipe_code_for_dup}_{'oem' if is_colorant_for_dup else 'sameday'}"
                merge_decision_key = f"merge_decision_{dup_cache_key_base}"
                merge_match_key = f"merge_match_{dup_cache_key_base}"

                if recipe_code_for_dup and merge_match_key not in st.session_state:
                    if is_colorant_for_dup:
                        st.session_state[merge_match_key] = find_active_oem_duplicate(recipe_code_for_dup) or {}
                    else:
                        st.session_state[merge_match_key] = find_same_day_order_duplicate(recipe_code_for_dup) or {}

                dup_match = st.session_state.get(merge_match_key) or {}
                # 🛡️ 保險：比對到的那張單如果生產單號剛好跟目前這張一模一樣，
                # 一定是自己抓到自己，不是真的重複，直接視為沒有重複。
                if dup_match and str(dup_match.get("生產單號", "")).strip() == order_no_for_dup:
                    dup_match = {}

            if dup_match:
                if is_colorant_for_dup:
                    st.warning(
                        f"⚠️ 配方【{recipe_code_for_dup}】目前已有進行中的代工單 "
                        f"**{dup_match.get('代工單號','')}**（狀態：{dup_match.get('狀態','')}，"
                        f"目前代工數量 {dup_match.get('代工數量','')}）。要合併到這張代工單，還是仍要另外建立新的？"
                    )
                else:
                    st.warning(
                        f"⚠️ 配方【{recipe_code_for_dup}】今天已建立過生產單 "
                        f"**{dup_match.get('生產單號','')}**。要合併成同一張生產單（會刪除舊單），"
                        f"還是仍要另外建立新的？"
                    )

                merge_radio = st.radio(
                    "處理方式",
                    ["➕ 不合併，仍建立新單", "🔗 合併，不建立新的"],
                    index=0,
                    key=f"merge_radio_{dup_cache_key_base}",
                    horizontal=True,
                )
                st.session_state[merge_decision_key] = "merge" if merge_radio.startswith("🔗") else "new"

                if st.session_state[merge_decision_key] == "merge":
                    st.info("💡 下方欄位請只填這次**追加**的數量，合併後的總量與代工單/生產單更新由系統自動計算。")
            elif not st.session_state.get("new_order_saved", False):
                st.session_state[merge_decision_key] = "new"

            with st.container(border=True):
                st.markdown(f"""
                    <div style="display:flex;flex-wrap:wrap;gap:24px;padding:10px 4px 16px;
                                border-bottom:1px solid rgba(255,255,255,0.08);margin-bottom:16px;">
                        <div><span style="font-size:11px;color:#9fb6cc;">生產單號</span><br>
                             <span style="font-size:14px;color:#fff;font-weight:600;">{order.get('生產單號','')}</span></div>
                        <div><span style="font-size:11px;color:#9fb6cc;">配方編號</span><br>
                             <span style="font-size:14px;color:#fff;font-weight:600;">{order.get('配方編號','')}</span></div>
                        <div><span style="font-size:11px;color:#9fb6cc;">客戶</span><br>
                             <span style="font-size:14px;color:#fff;font-weight:600;">{recipe_row.get('客戶編號','')} · {order.get('客戶名稱','')}</span></div>
                    </div>
                    """, unsafe_allow_html=True)
            
                form_revision = st.session_state.get("production_package_form_revision", 0)
                with st.form(f"production_packages_{form_revision}", enter_to_submit=False, border=False):
                    c5, c6, c7, c8 = st.columns(4)
                    c5.text_input("計量單位", value=recipe_row.get("計量單位", "kg"), disabled=True, key="form_unit_tab1")
                    # These widget keys are seeded by
                    # initialize_production_order_recipe_widgets().  Do not also pass a
                    # value= argument: Streamlit treats that as a second default source
                    # and intermittently displays a Session State conflict warning.
                    color = c6.text_input("顏色", key="form_color_tab1")
                    pantone = c7.text_input("Pantone 色號", key="form_pantone_tab1")
                    raw_material = c8.text_input("原料", key="form_raw_material_tab1")

                    # ===== 重要提醒 / 合計類別 / 比例（同一橫列）=====
                    col_note, col_total, col_ratio = st.columns([0.5, 0.25, 0.25])

                    with col_note:
                        important_note = st.text_input(
                            "重要提醒",
                            key="form_important_note_tab1"
                        )

                    with col_total:
                        total_category = st.text_input(
                            "合計類別",
                            disabled=True,
                            key="form_total_category_tab1"
                        )

                    with col_ratio:
                        r1 = recipe_row.get("比例1", "")
                        r2 = recipe_row.get("比例2", "")
                        r3 = recipe_row.get("比例3", "")

                        ratio_text = ""
                        if r1 or r2 or r3:
                            ratio_text = ":".join([p for p in [r1, r2, r3] if p]) + " g/kg"

                        st.text_input(
                            "比例",
                            value=ratio_text,
                            disabled=True,
                            key="form_ratio_tab1"
                        )

                    # ===== 備註（整行橫條）=====
                    remark = st.text_area(
                        "備註",
                        height=100,
                        key="form_remark_tab1"
                    )

                    with st.container(border=True):
                        st.markdown("**📦 包裝重量與份數**")
                        w_cols = st.columns(4)
                        c_cols = st.columns(4)
                        for i in range(1, 5):
                            weight_key = f"form_weight{i}_tab1"
                            count_key = f"form_count{i}_tab1"
                            st.session_state.setdefault(weight_key, order.get(f"包裝重量{i}", ""))
                            st.session_state.setdefault(count_key, order.get(f"包裝份數{i}", ""))
                            w_cols[i - 1].text_input(f"包裝重量{i}", key=weight_key)
                            c_cols[i - 1].text_input(f"包裝份數{i}", key=count_key)

                    st.markdown("###### 色粉用量（編號與重量）")
                    main_powders = []
                    for i in range(1, 9):
                        color_id = recipe_row.get(f"色粉編號{i}", "").strip()
                        color_wt = recipe_row.get(f"色粉重量{i}", "").strip()
                        if color_id or color_wt:
                            main_powders.append((i, color_id, color_wt))
                    if main_powders:
                        powder_cols = st.columns(len(main_powders))
                        for col, (i, color_id, color_wt) in zip(powder_cols, main_powders):
                            col.text_input(f"色粉編號{i}", value=color_id, disabled=True, key=f"form_main_color_id_{i}_tab1")
                            col.text_input(f"色粉重量{i}", value=color_wt, disabled=True, key=f"form_main_color_weight_{i}_tab1")

                    additional_recipes = order.get("附加配方", [])
                    if additional_recipes:
                        st.markdown("###### 附加配方色粉用量（編號與重量）")
                        for idx, r in enumerate(additional_recipes, 1):
                            st.markdown(f"附加配方 {idx}")
                            add_powders = []
                            for i in range(1, 9):
                                color_id = r.get(f"色粉編號{i}", "").strip()
                                color_wt = r.get(f"色粉重量{i}", "").strip()
                                if color_id or color_wt:
                                    add_powders.append((i, color_id, color_wt))
                            if add_powders:
                                add_cols = st.columns(len(add_powders))
                                for col, (i, color_id, color_wt) in zip(add_cols, add_powders):
                                    col.text_input(f"附加色粉編號_{idx}_{i}", value=color_id, disabled=True, key=f"form_add_color_id_{idx}_{i}_tab1")
                                    col.text_input(f"附加色粉重量_{idx}_{i}", value=color_wt, disabled=True, key=f"form_add_color_wt_{idx}_{i}_tab1")

                    save_col, oem_col, draft_col = st.columns(3)
                    submitted = save_col.form_submit_button("💾 僅儲存生產單")
                    continue_to_oem = recipe_is_colorant and oem_col.form_submit_button("✅ 儲存並轉代工管理")
                    draft_committed = draft_col.form_submit_button("暫存包裝", help="切換分頁前可暫存目前輸入的內容")

                if draft_committed:
                    st.toast("已暫存目前輸入的內容。")

                is_colorant = recipe_is_colorant
                save_feedback = st.empty()
                saved = st.session_state["new_order_saved"]
                save_requested = (submitted or continue_to_oem) and not saved
                if save_requested:
            
                    packages = [
                        (
                            st.session_state.get(f"form_weight{i}_tab1", "").strip(),
                            st.session_state.get(f"form_count{i}_tab1", "").strip(),
                        )
                        for i in range(1, 5)
                    ]
                    missing = [
                        f"第 {i} 組包裝缺少{('份數' if weight else '重量')}"
                        for i, (weight, count) in enumerate(packages, 1)
                        if bool(weight) != bool(count)
                    ]
                    validation_error = ""
                    if missing:
                        validation_error = "、".join(missing) + "，請補齊後再儲存。"
                    elif not any(weight and count for weight, count in packages):
                        validation_error = "請至少填寫一組包裝重量和份數，才能儲存生產單。"
                    else:
                        try:
                            package_numbers = [
                                tuple(float(value.replace(",", "")) if value else 0.0 for value in pair)
                                for pair in packages
                            ]
                            if any(not math.isfinite(value) for pair in package_numbers for value in pair):
                                validation_error = "包裝重量與份數請填寫數字。"
                        except ValueError:
                            validation_error = "包裝重量與份數請填寫數字。"
                    if validation_error:
                        st.toast(validation_error, icon="⚠️")
                        save_feedback.warning(validation_error)
                        save_requested = False

                if save_requested:
                    order = dict(order)
                    # ===== 將這次送出的欄位寫入生產單 =====
                    order["顏色"] = st.session_state.form_color_tab1
                    order["Pantone 色號"] = st.session_state.form_pantone_tab1
                    order["料"] = st.session_state.form_raw_material_tab1
                    order["備註"] = st.session_state.form_remark_tab1
                    order["重要提醒"] = st.session_state.form_important_note_tab1
                    order["合計類別"] = st.session_state.form_total_category_tab1
                    order["出貨數量顯示方式"] = colorant_quantity_mode
            
                    order["比例1"] = recipe_row.get("比例1", "")
                    order["比例2"] = recipe_row.get("比例2", "")
                    order["比例3"] = recipe_row.get("比例3", "")
            
                    for i, (weight, count) in enumerate(packages, 1):
                        order[f"包裝重量{i}"] = weight
                        order[f"包裝份數{i}"] = count

                    # 這次表單填寫的一律視為「本次追加的數量」，先存一份快照，
                    # 之後不管有沒有合併，列印時都可以選擇要顯示追加量還是合併後總量。
                    order["_delta_包裝"] = {
                        i: (order.get(f"包裝重量{i}", ""), order.get(f"包裝份數{i}", ""))
                        for i in range(1, 5)
                    }
            
                    # ===== 你原本的色粉 / 淨重計算 =====
                    raw_net_weight = recipe_row.get("淨重", 0)
                    try:
                        net_weight = float(raw_net_weight)
                    except:
                        net_weight = 0.0

                    color_weight_list = []
                    for i, (weight, _) in enumerate(package_numbers, 1):
                        if weight > 0:
                            color_weight_list.append({
                                "項次": i,
                                "重量": weight,
                                "結果": net_weight * weight
                            })
            
                    order["色粉合計清單"] = color_weight_list
                    order["色粉合計類別"] = recipe_row.get("合計類別", "")
            
                    # 低庫存檢查（沿用庫存區邏輯）
                    last_stock = st.session_state.get("last_final_stock", {}).copy()
                    normalized_last_stock = {
                        str(k).strip().upper(): v for k, v in last_stock.items()
                    }
                    alerts = []

                    # 取得本張生產單的主配方與附加配方
                    all_recipes_for_check = [recipe_row]
                    if additional_recipes:
                        all_recipes_for_check.extend(additional_recipes)

                    def parse_numeric_input(raw_val):
                        """容忍 30K / 25kg / 1,200 等輸入格式。"""
                        if raw_val is None:
                            return 0.0
                        text = str(raw_val).strip()
                        if not text:
                            return 0.0
                        text = text.replace(",", "")
                        match = re.search(r"-?\d+(?:\.\d+)?", text)
                        if not match:
                            return 0.0
                        try:
                            return float(match.group(0))
                        except Exception:
                            return 0.0

                    def _safe_float_local(value, default=0.0):
                        try:
                            return float(str(value).strip())
                        except Exception:
                            return default

                    for rec in all_recipes_for_check:
                        for i in range(1, 9):
                            pid = str(rec.get(f"色粉編號{i}", "")).strip().upper()
                            if not pid:
                                continue

                            # 排除尾碼 01 / 001 / 0001
                            if pid.endswith(("01", "001", "0001")):
                                continue

                            # 若該色粉沒有初始庫存，略過
                            if pid not in normalized_last_stock:
                                continue

                            # 取得色粉重量（每 kg 產品用量）
                            try:
                                ratio_g = float(rec.get(f"色粉重量{i}", 0))
                            except:
                                ratio_g = 0.0

                            # 計算用量：比例 * 包裝重量 * 包裝份數
                            total_used_g = 0
                            for j in range(1, 5):
                                w_val = parse_numeric_input(
                                    st.session_state.get(f"form_weight{j}_tab1", 0)
                                )
                                n_val = parse_numeric_input(
                                    st.session_state.get(f"form_count{j}_tab1", 0)
                                )
                                total_used_g += ratio_g * w_val * n_val

                            # 扣庫存
                            last_stock_before = _safe_float_local(normalized_last_stock.get(pid, 0), 0.0)
                            new_stock = last_stock_before - total_used_g
                            normalized_last_stock[pid] = new_stock
                            last_stock[pid] = new_stock

                            # 分級提醒
                            final_kg = new_stock / 1000
                            if final_kg < 0:
                                alerts.append(f"🔴 {pid} → 庫存不足（尚需 {abs(final_kg):.2f} kg）")
                            elif final_kg < 0.5:
                                alerts.append(f"🔴 {pid} → 僅剩 {final_kg:.2f} kg（嚴重不足）")
                            elif final_kg < 1:
                                alerts.append(f"🟠 {pid} → 僅剩 {final_kg:.2f} kg（請盡快補料）")
                            elif final_kg < 3:
                                alerts.append(f"🟡 {pid} → 僅剩 {final_kg:.2f} kg（偏低）")

                    if alerts:
                        st.warning("💀 以下色粉庫存過低：\n" + "\n".join(alerts))

                    order_no = str(order.get("生產單號", "")).strip()

                    # 讀取「重複配方」合併決定（由表單上方的合併提示 UI 寫入，key 用配方編號＋類型，跟上方一致）
                    recipe_code_for_save = str(order.get("配方編號", "")).strip()
                    dup_cache_key_base_save = f"{recipe_code_for_save}_{'oem' if is_colorant else 'sameday'}"
                    merge_decision = st.session_state.get(f"merge_decision_{dup_cache_key_base_save}", "new")
                    merge_match = st.session_state.get(f"merge_match_{dup_cache_key_base_save}") or {}

                    # 色母合併也必須沿用代工單所連結的原生產單，否則代工預覽仍會
                    # 讀到舊數量，而庫存又會同時計算新、舊兩張生產單。
                    if merge_decision == "merge" and is_colorant:
                        linked_order_no = str(merge_match.get("生產單號", "")).strip()
                        existing_order = next(
                            (
                                item for item in list_production_orders(DATABASE_CONFIG)
                                if str(item.get("生產單號", "")).strip() == linked_order_no
                            ),
                            None,
                        )
                        if not linked_order_no or existing_order is None:
                            st.error("❌ 代工單找不到所連結的有效生產單，已停止合併，避免庫存重複扣料")
                            st.stop()

                        delta_total_kg = calculate_production_package_total_kg(
                            order, is_colorant=True
                        )
                        merged_total_kg = delta_total_kg + calculate_production_package_total_kg(
                            existing_order, is_colorant=True
                        )
                        merge_note = (
                            f"{datetime.now().strftime('%Y%m%d')}合併{delta_total_kg:g}Kg"
                            f"共計{merged_total_kg:g}kg"
                        )
                        delta_snapshot = order.get("_delta_包裝", {})
                        order = merge_production_order_packages(existing_order, order, note=merge_note)
                        order["_delta_包裝"] = delta_snapshot
                        order["_merge_applied"] = "colorant"
                        order["_merge_old_order_no"] = linked_order_no
                        order["生產單號"] = linked_order_no
                        order_no = linked_order_no

                    # 要刪除的舊生產單號：一定包含自己（避免同單重複儲存），
                    # 若是「非色母 + 選擇合併」，還要一併刪除今天比對到的那張舊單，
                    # 避免同一份需求留下兩列重複的生產單紀錄。
                    order_nos_to_delete = {order_no}
                    if merge_decision == "merge" and not is_colorant and merge_match.get("生產單號"):
                        old_order_no_for_merge = str(merge_match.get("生產單號", "")).strip()
                        order_nos_to_delete.add(old_order_no_for_merge)
                        # 合併沿用既有生產單永久 ID，不再刪除舊列後建立新 ID。
                        order["生產單號"] = old_order_no_for_merge
                        order_no = old_order_no_for_merge

                        # ===== 系統自動計算合併後總量：依「重量數值」比對合併，不是依欄位順序 =====
                        def _fmt_num(v):
                            if v == int(v):
                                return str(int(v))
                            return str(v)

                        # 先把舊單、追加單的四組包裝分別攤開成 {重量: 份數}，重量相同的直接累加
                        combined = {}  # {重量: 份數}
                        slot_order = []  # 記錄重量第一次出現的順序，決定寫回欄位1~4的順序

                        for i in range(1, 5):
                            old_w = safe_float_convert(merge_match.get(f"包裝重量{i}", ""), 0.0)
                            old_c = safe_float_convert(merge_match.get(f"包裝份數{i}", ""), 0.0)
                            if old_w and old_c:
                                combined[old_w] = combined.get(old_w, 0.0) + old_c
                                if old_w not in slot_order:
                                    slot_order.append(old_w)

                        for i in range(1, 5):
                            delta_w = safe_float_convert(order.get(f"包裝重量{i}", ""), 0.0)
                            delta_c = safe_float_convert(order.get(f"包裝份數{i}", ""), 0.0)
                            if delta_w and delta_c:
                                combined[delta_w] = combined.get(delta_w, 0.0) + delta_c
                                if delta_w not in slot_order:
                                    slot_order.append(delta_w)

                        # 清空四個欄位，再照 slot_order 依序寫回（最多只有4組欄位）
                        for i in range(1, 5):
                            order[f"包裝重量{i}"] = ""
                            order[f"包裝份數{i}"] = ""

                        if len(slot_order) > 4:
                            st.warning(
                                f"⚠️ 合併後總共有 {len(slot_order)} 種包裝重量規格，但生產單只有4組欄位可填，"
                                f"多出來的規格已被省略，請至「代工進度表」/生產單手動確認、必要時另外處理！"
                            )

                        for i, w in enumerate(slot_order[:4], start=1):
                            order[f"包裝重量{i}"] = _fmt_num(w)
                            order[f"包裝份數{i}"] = _fmt_num(combined[w])

                        merge_note = f"+ 合併自舊單 {old_order_no_for_merge}（追加後已更新為合併總量）"
                        order["備註"] = (str(order.get("備註", "")).strip() + "\n" + merge_note).strip()
                        order["_merge_applied"] = "non_colorant"
                        order["_merge_old_order_no"] = old_order_no_for_merge

                    try:
                        with st.spinner("正在儲存生產單…"):
                            if order.get("_merge_applied"):
                                update_production_order(
                                    DATABASE_CONFIG, order, expected_recipe_rows=all_recipes_for_check,
                                )
                            else:
                                order["生產單號"] = generate_next_production_order_id()
                                create_production_order(
                                    DATABASE_CONFIG, order, expected_recipe_rows=all_recipes_for_check,
                                )
                    except ProductionOrderError as exc:
                        save_feedback.error(f"❌ 寫入失敗：{exc}")
                        st.session_state["production_data_loaded"] = False
                        invalidate_read_cache(DATABASE_CONFIG)
                    except Exception:
                        logging.exception("Could not save production order")
                        save_feedback.error("❌ 生產單儲存未完成。已保留輸入，請稍後再試。")
                    else:
                        st.session_state.new_order = order
                        st.session_state["last_final_stock"] = last_stock
                        st.session_state.new_order_saved = True
                        st.session_state["saved_label_snapshot"] = {
                            "order": dict(order),
                            "recipe_row": recipe_row,
                            "additional_recipes": all_recipes_for_check[1:],
                            "a5_downloaded": False,
                        }
                        st.session_state.setdefault(f"show_big_label_{order['生產單號']}", False)
                        st.session_state["production_orders_need_refresh"] = True
                        save_feedback.success(f"✅ 生產單 {order['生產單號']} 已儲存。")

                        if merge_decision == "merge" and is_colorant and merge_match.get("代工單號"):
                            # ===== 色母合併：不建立新代工單，改成更新既有代工單的數量 =====
                            try:
                                target_oem_no = str(merge_match.get("代工單號", "")).strip()
                                multiplier = _safe_float_local(merge_match.get("轉換倍率", 1), 1.0) or 1.0

                                # 生產單此時已是合併總量；代工數量只加本次表單快照，避免重複累加。
                                delta_oem_qty = 0.0
                                for i in range(1, 5):
                                    try:
                                        w, n = order.get("_delta_包裝", {}).get(i, (0, 0))
                                        w = float(w or 0)
                                        n = float(n or 0)
                                        delta_oem_qty += w * 100 * n
                                    except:
                                        pass
                                old_qty = _safe_float_local(merge_match.get("代工數量", 0), 0.0)
                                final_qty = old_qty + delta_oem_qty

                                existing_oem = next((item for item in list_outsourcing_orders(DATABASE_CONFIG)
                                                     if str(item.get("代工單號", "")).strip() == target_oem_no), None)
                                found_row = existing_oem is not None
                                if existing_oem:
                                    merge_note = (f"+ 合併生產單 {order['生產單號']}"
                                                  f"（追加 {delta_oem_qty} kg，原 {old_qty} kg → 合併後 {final_qty} kg）")
                                    existing_oem.update({"代工數量": final_qty,
                                                         "目標載回數量": final_qty * multiplier,
                                                         "備註": f"{existing_oem.get('備註', '')}\n{merge_note}".strip()})
                                    update_outsourcing_order(DATABASE_CONFIG, existing_oem)
                                    st.session_state["oem_data_loaded"] = False
                                order["_merge_applied"] = "colorant"
                                order["_merge_old_order_no"] = str(merge_match.get("生產單號", "")).strip()
                                if found_row:
                                    st.toast(f"🔗 已合併至既有代工單 {target_oem_no}（合併後代工數量 {final_qty} kg）")
                                else:
                                    st.warning(f"⚠️ 找不到代工單 {target_oem_no}，合併失敗，請至「代工管理」手動確認")
                            except Exception as e:
                                st.error(f"❌ 合併代工單失敗：{e}")

                        elif continue_to_oem:
                            oem_id = f"OEM{order['生產單號']}"

                            oem_qty = 0.0
                            for i in range(1, 5):
                                try:
                                    w = float(order.get(f"包裝重量{i}", 0) or 0)
                                    n = float(order.get(f"包裝份數{i}", 0) or 0)
                                    oem_qty += w * 100 * n
                                except:
                                    pass
                
                            recipe_multiplier = 1.0
                            try:
                                order_recipe_id = str(order.get('配方編號', '')).strip()
                                if order_recipe_id and not st.session_state.df_recipe.empty:
                                    matched_recipe = st.session_state.df_recipe[
                                        st.session_state.df_recipe["配方編號"].astype(str).str.strip() == order_recipe_id
                                    ]
                                    if not matched_recipe.empty:
                                        recipe_multiplier = _safe_float_local(matched_recipe.iloc[0].get("代工倍率", 1), 1.0)
                            except:
                                recipe_multiplier = 1.0
                            if recipe_multiplier <= 0:
                                recipe_multiplier = 1.0

                            oem_row_dict = {
                                "代工單號": oem_id,
                                "生產單號": order['生產單號'],
                                "配方編號": order.get('配方編號', ''),
                                "客戶名稱": order.get('客戶名稱', ''),
                                "代工數量": oem_qty,
                                "目標載回數量": oem_qty * recipe_multiplier,
                                "轉換倍率": recipe_multiplier,
                                "代工廠商": "",
                                "備註": "",
                                "狀態": "🏭 在廠內",
                                "建立時間": (datetime.utcnow() + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
                                "已交貨": "",
                                "交貨備註": ""
                            }
                            try:
                                create_outsourcing_order(DATABASE_CONFIG, oem_row_dict)
                            except Exception:
                                logging.exception("Could not create outsourcing order after saving production order")
                                st.warning(f"生產單 {order['生產單號']} 已儲存，代工單未建立。")
                            else:
                                st.session_state["oem_data_loaded"] = False
                                oem_msg = f"🎉 已建立代工單號：{oem_id}（{oem_qty} kg）\n💡 請至「代工管理」分頁編輯"
                                st.toast(oem_msg)

                        # 合併存檔成功後：強制立刻重新整批計算一次庫存，
                        # 不等原本的 3 分鐘節流，讓合併後的庫存警示馬上是最新正確的數字。
                        if merge_decision == "merge":
                            try:
                                st.session_state["last_final_stock"] = calculate_current_stock()
                                st.session_state["stock_calc_time"] = datetime.now()
                            except Exception as e:
                                st.warning(f"⚠️ 合併後重新計算庫存失敗，將於下次自動重算：{e}")

                        # 儲存完成，清掉這張單的合併決定暫存狀態
                        for _k in (
                            f"merge_decision_{dup_cache_key_base_save}", f"merge_match_{dup_cache_key_base_save}",
                            f"merge_radio_{dup_cache_key_base_save}",
                        ):
                            st.session_state.pop(_k, None)
            
                elif saved:
                    save_feedback.success(f"✅ 生產單 {order['生產單號']} 已儲存。")

            # 產生列印 HTML 按鈕
            show_ids = st.toggle("列印時顯示附加配方編號", value=False, key="show_ids_tab1")

            print_order = order
            print_recipe = recipe_row
            print_additions = order.get("附加配方", [])
            saved_snapshot = st.session_state.get("saved_label_snapshot") or {}
            snapshot_order = get_saved_label_order(saved_snapshot)
            if st.session_state.get("new_order_saved") and "recipe_row" in saved_snapshot:
                print_order = saved_snapshot["order"]
                print_recipe = saved_snapshot["recipe_row"]
                print_additions = saved_snapshot["additional_recipes"]
            if print_order.get("_merge_applied"):
                print_mode = st.radio(
                    "生產單列印顯示方式",
                    ["合併後總量", "僅顯示這次追加數量"],
                    key=f"print_mode_{order.get('生產單號','')}",
                    horizontal=True,
                    help="這個選項只影響列印畫面顯示的數字，不會改變已經存檔的合併後總量。",
                )
                if print_mode == "僅顯示這次追加數量":
                    print_order = print_order.copy()
                    delta_packaging = print_order.get("_delta_包裝", {})
                    for i in range(1, 5):
                        w, c = delta_packaging.get(i, ("", ""))
                        print_order[f"包裝重量{i}"] = w
                        print_order[f"包裝份數{i}"] = c

            print_html = generate_print_page_content(
                order=print_order,
                recipe_row=print_recipe,
                additional_recipe_rows=print_additions,
                show_additional_ids=show_ids
            )

            def mark_html_downloaded():
                st.session_state.downloaded_html_tab1 = True
                snap = st.session_state.get("saved_label_snapshot")
                if snap and str(snap.get("order", {}).get("生產單號", "")) == str(order.get("生產單號", "")):
                    snap["a5_downloaded"] = True
                
            st.html(PRODUCTION_A5_ACTION_STYLE)
            actions = st.container(key="production_a5_create_actions")
            col1, online_col, label_col, col3 = actions.columns([2.3, 2.3, 3, 1.3], vertical_alignment="center")
            with col1:
                # ---------- 產生安全檔名 ----------
                raw_order_no = str(order.get("生產單號", "未命名")).strip()
                raw_recipe_no = str(recipe_row.get("配方編號", "無配方")).strip()
            
                def make_safe_filename(text):
                    # 移除 Windows 不允許的字元
                    text = re.sub(r'[\\/:*?"<>|]', '-', text)
                    # 將多餘空白轉成單一底線
                    text = re.sub(r'\s+', '_', text)
                    return text
            
                safe_order_no = make_safe_filename(raw_order_no)
                safe_recipe_no = make_safe_filename(raw_recipe_no)
            
                file_name = f"{safe_order_no}_{safe_recipe_no}_列印.html"
            
                # ---------- 動態按鈕文字 ----------
                download_label = (
                    "✅ 已下載 A5 HTML"
                    if st.session_state.get("downloaded_html_tab1", False)
                    else "📥 下載 A5 HTML"
                )
            
                # ---------- 下載按鈕 ----------
                st.download_button(
                    label=download_label,
                    data=print_html.encode("utf-8"),
                    file_name=file_name,
                    mime="text/html",
                    key="download_html_tab1",
                    use_container_width=True,
                    disabled=not st.session_state.get("new_order_saved", False),
                    on_click=mark_html_downloaded
                )
                
            col3.button("🔙 返回", key="back_button_tab1", on_click=clear_production_draft)

            with online_col.popover("線上列印 A5", use_container_width=True,
                                    disabled=not st.session_state.get("new_order_saved", False)):
                st.caption("先測試紙張位置；原有 A5 下載功能保留。")
                if st.session_state.get("new_order_saved", False):
                    components.html(build_production_order_preview(print_html), height=430, scrolling=False)
                else:
                    st.info("請先儲存生產單，儲存成功後才能線上列印。")

            st.markdown("""
                <style>
                .label-print-card {
                    background: linear-gradient(180deg, #0d1b2a 0%, #0b2f4a 100%);
                    border: 1px solid rgba(255,255,255,0.08);
                    border-radius: 10px;
                    padding: 16px 18px 4px;
                    margin: 20px 0 10px;
                }
                .label-print-card .lp-title {
                    color: #ffffff;
                    font-weight: 700;
                    font-size: 16px;
                    margin-bottom: 2px;
                }
                .label-print-card .lp-subtitle {
                    color: #9fb6cc;
                    font-size: 12px;
                    margin-bottom: 14px;
                }
                </style>
            """, unsafe_allow_html=True)

            if snapshot_order is None:
                st.markdown("""
                    <div class="label-print-card">
                        <div class="lp-title">🏷️ 列印標籤</div>
                        <div class="lp-subtitle">請先儲存生產單，才能列印標籤。</div>
                    </div>
                """, unsafe_allow_html=True)
            else:
                render_saved_label_section(
                    snapshot_order, a5_downloaded=saved_snapshot.get("a5_downloaded", False),
                    label_controls=label_col,
                )
 
            if st.button("📥 重新載入生產單資料", key="reload_order_tab1_bottom", use_container_width=True):
                invalidate_read_cache(DATABASE_CONFIG)
                try:
                    latest_order_df = pd.DataFrame(list_production_orders(DATABASE_CONFIG, include_cancelled=True, include_recipe_snapshot=True))
                    st.session_state.df_order = latest_order_df.copy()
                    st.session_state.pop("production_orders_need_refresh", None)
                    st.toast("已從 Turso 重新載入生產單資料", icon="🔄")
                except Exception as e:
                    st.toast(f"重新載入失敗：{e}", icon="❌")
                rerun_production_order_workspace()

        # ============================================================
    # Tab 2: 生產單記錄表（✅ 補上遺漏的預覽功能）
    # ============================================================
    display_cols = ["生產單號", "配方編號", "顏色", "客戶名稱", "出貨數量", "取消狀態", "取消原因", "建立時間"]
    if production_view == "history":

        search_order = st.text_input(
            label="搜尋生產單記錄",
            label_visibility="collapsed",
            placeholder="多條件搜尋：編號, 公司名, 顏色, 生產單號",
            key="search_order_input_tab2"
        )
    
        if "order_page_tab2" not in st.session_state:
            st.session_state.order_page_tab2 = 1
    
        order_keywords_tab2 = split_search_keywords(search_order)
        df_filtered = filter_df_by_keywords(
            df_order,
            order_keywords_tab2,
            ["生產單號", "配方編號", "客戶名稱", "顏色"]
        ).copy()
        if "取消狀態" in df_filtered.columns:
            df_filtered = df_filtered[df_filtered["取消狀態"] != "已取消"].copy()
    
        if "建立時間" in df_filtered.columns:
            df_filtered["建立時間"] = pd.to_datetime(df_filtered["建立時間"], errors="coerce")
            df_filtered = df_filtered.sort_values(by="建立時間", ascending=False)
    
        if "selectbox_order_limit_tab2" not in st.session_state:
            st.session_state.selectbox_order_limit_tab2 = 5
        if "last_limit_order_tab2" not in st.session_state:
            st.session_state.last_limit_order_tab2 = st.session_state.selectbox_order_limit_tab2
        if st.session_state.last_limit_order_tab2 != st.session_state.selectbox_order_limit_tab2:
            st.session_state.order_page_tab2 = 1
            st.session_state.last_limit_order_tab2 = st.session_state.selectbox_order_limit_tab2
    
        total_rows = len(df_filtered)
        limit = st.session_state.selectbox_order_limit_tab2
        total_pages = max((total_rows - 1) // limit + 1, 1)
    
        if st.session_state.order_page_tab2 > total_pages:
            st.session_state.order_page_tab2 = total_pages
    
        start_idx = (st.session_state.order_page_tab2 - 1) * limit
        end_idx = start_idx + limit
        page_data = df_filtered.iloc[start_idx:end_idx].copy()
    
        if not page_data.empty:
            page_data["出貨數量"] = page_data.apply(
                calculate_shipment_display, axis=1
            )
    
        existing_cols = [c for c in display_cols if c in page_data.columns]
    
        if not page_data.empty and existing_cols:
            tab2_download_order = render_selection_table(
                customer_display.frame(page_data[existing_cols].reset_index(drop=True)),
                page_data.to_dict("records"), key="production_history", id_field="生產單號", retain_selection=True,
                height=min(500, 38 * (len(page_data) + 1) + 3),
            )
            pinned_order_id = st.session_state.get("history_labels_pinned_order_id")
            if tab2_download_order is None and pinned_order_id and st.session_state.get(f"history_labels_open_{pinned_order_id}"):
                tab2_download_order = next((row for row in page_data.to_dict("records")
                                           if str(row["生產單號"]) == pinned_order_id), None)
            elif tab2_download_order is not None and str(tab2_download_order["生產單號"]) != pinned_order_id:
                st.session_state.pop("history_labels_pinned_order_id", None)
            if tab2_download_order is not None:
                tab2_a5_data, tab2_a5_filename = build_a5_production_order_download(
                    tab2_download_order, show_additional_ids=True
                )
                render_order_download_actions(tab2_download_order, tab2_a5_data, tab2_a5_filename)
            else:
                st.caption("勾選表格左側的資料列，即可列印或製作標籤。")
        else:
            render_empty_state("查無符合的生產單資料", hint="試試調整關鍵字或減少搜尋條件")

        render_pagination_bar(
            page_key="order_page_tab2",
            total_pages=total_pages,
            total_rows=total_rows,
            limit_key="selectbox_order_limit_tab2",
            limit_options=[5, 10, 20, 50, 75, 100],
            key_prefix="order_tab2"
        )

    # ============================================================
    # Tab 3: 生產單預覽/修改/取消
    # ============================================================
    if production_view == "manage":
    
        # ===== 修改完成通知（一定要在 Tab 3 最上方）=====
        if st.session_state.get("edit_success_message"):
            st.toast(st.session_state.edit_success_message, icon="🎉")
            del st.session_state.edit_success_message

        def calc_order_oem_qty_kg(order_row):
            """生產單 -> 代工數量（沿用建立代工單時的計算邏輯）。"""
            total = 0.0
            for i in range(1, 5):
                try:
                    w = parse_pack_value(order_row.get(f"包裝重量{i}", 0))
                    n = parse_pack_value(order_row.get(f"包裝份數{i}", 0))
                    total += w * 100 * n
                except Exception:
                    continue
            return float(total)
    
        show_cancelled_orders = st.toggle(
            "顯示已取消生產單",
            value=False,
            key="show_cancelled_orders_tab3",
            help="開啟後，搜尋結果與選擇清單會包含已取消生產單，以便查看或恢復。",
        )

        with st.form("production_manage_search", enter_to_submit=True):
            
            # 📅 日期區間選擇（新增）
            col_date1, col_date2 = st.columns(2)
            with col_date1:
                search_date_start = st.date_input(
                    "生產日期（起）",
                    value=None,
                    key="search_date_start_tab3"
                )
            with col_date2:
                search_date_end = st.date_input(
                    "生產日期（迄）",
                    value=None,
                    key="search_date_end_tab3"
                )
            
            # 🔍 搜尋關鍵字
            search_order = st.text_input(
                label="搜尋生產單預覽",
                label_visibility="collapsed",
                placeholder="可輸入多條件，例如：編號, 公司名, 顏色, 生產單號",
                key="search_order_input_tab3"
            )
            
            submit_search = st.form_submit_button("🔍 搜尋")
    
        preview_first_order = False
        if submit_search:
            st.session_state.pop("production_manage_default_order_id", None)

        if submit_search or st.session_state.get("last_search_tab3_done", False):

            # 只在送出搜尋時更新條件與重讀 Turso。
            if submit_search:
                st.session_state["production_manage_filters"] = (search_date_start, search_date_end, search_order)
                try:
                    df_order = pd.DataFrame(list_production_orders(DATABASE_CONFIG, include_cancelled=True, include_recipe_snapshot=True))
                    if not df_order.empty:
                        df_order = df_order.fillna("").astype(str)
                    st.session_state.df_order = df_order.copy()
                except Exception as e:
                    st.error(f"❌ 無法從 Turso 更新生產單查詢資料：{e}")

            # 標記已搜尋過（避免 rerun 後消失）
            st.session_state.last_search_tab3_done = True
            
            # 📌 1. 關鍵字篩選（多條件 AND）
            search_date_start, search_date_end, search_order = st.session_state.get(
                "production_manage_filters", (None, None, ""),
            )
            order_keywords_tab3 = split_search_keywords(search_order)
            df_filtered_tab3 = filter_df_by_keywords(
                df_order,
                order_keywords_tab3,
                ["生產單號", "配方編號", "客戶名稱", "顏色"]
            ).copy()
            if not show_cancelled_orders and "取消狀態" in df_filtered_tab3.columns:
                df_filtered_tab3 = df_filtered_tab3[
                    df_filtered_tab3["取消狀態"] != "已取消"
                ].copy()
    
            # 📌 2. 日期篩選（新增）
            if "生產日期" in df_filtered_tab3.columns:
                df_filtered_tab3["生產日期"] = pd.to_datetime(df_filtered_tab3["生產日期"], errors="coerce")
                
                # 起始日期篩選
                if search_date_start:
                    df_filtered_tab3 = df_filtered_tab3[
                        df_filtered_tab3["生產日期"] >= pd.to_datetime(search_date_start)
                    ]
                
                # 結束日期篩選
                if search_date_end:
                    df_filtered_tab3 = df_filtered_tab3[
                        df_filtered_tab3["生產日期"] <= pd.to_datetime(search_date_end)
                    ]
    
            # 📌 3. 建立時間排序
            if "建立時間" in df_filtered_tab3.columns:
                df_filtered_tab3["建立時間"] = pd.to_datetime(df_filtered_tab3["建立時間"], errors="coerce")
                df_filtered_tab3 = df_filtered_tab3.sort_values(by="建立時間", ascending=False)
    
            if submit_search and not df_filtered_tab3.empty:
                search_code = search_order.strip().casefold()
                preview_first_order = bool(search_code) and any(
                    df_filtered_tab3[column].astype(str).str.strip().str.casefold().eq(search_code).any()
                    for column in ("生產單號", "配方編號")
                    if column in df_filtered_tab3.columns
                )
                if preview_first_order:
                    revision = st.session_state.get("production_manage_table_revision", 0)
                    old_table_key = f"production_manage_{revision}" if revision else "production_manage"
                    st.session_state.pop(f"{old_table_key}_retained_selection", None)
                    st.session_state["production_manage_table_revision"] = revision + 1
                    st.session_state["tab3_page_number"] = 1
                    st.session_state["production_manage_default_order_id"] = str(
                        df_filtered_tab3.iloc[0]["生產單號"]
                    )
                    st.session_state.pop("production_manage_saved_order_id", None)
                    st.session_state.pop("confirm_order_lifecycle_id", None)
                    clear_production_order_edit_state(st.session_state)

            # ===== 📊 顯示搜尋結果表格（新增回來）=====
            selected_order = None
            if not df_filtered_tab3.empty:
                # 新增出貨數量欄位
                df_display_tab3 = df_filtered_tab3.copy()
    
                # ===== 分頁資料（控制元件改放到表格右下角）=====
                page_size = int(st.session_state.get("tab3_page_size", 10))
                if page_size <= 0:
                    page_size = 10
                    st.session_state["tab3_page_size"] = 10

                total_pages = max(1, (len(df_display_tab3) - 1) // page_size + 1)
                page = int(st.session_state.get("tab3_page_number", 1))
                page = max(1, min(page, total_pages))
                st.session_state["tab3_page_number"] = page

                # ===== 計算分頁索引，安全處理 =====
                start_idx = min((page - 1) * page_size, len(df_display_tab3))
                end_idx = min(start_idx + page_size, len(df_display_tab3))
                df_page = df_display_tab3.iloc[start_idx:end_idx].copy()
                df_page["出貨數量"] = df_page.apply(
                    calculate_shipment_display, axis=1
                )
                
                # ===== 顯示表格 =====
                existing_cols = [c for c in display_cols if c in df_page.columns]
                if not df_page.empty and existing_cols:
                    table_height = min(400, 38 * (len(df_page) + 1) + 3)
                    page_orders = df_page.to_dict("records")
                    revision = st.session_state.get("production_manage_table_revision", 0)
                    table_key = f"production_manage_{revision}" if revision else "production_manage"
                    chosen_order = render_selection_table(
                        customer_display.frame(df_page[existing_cols].reset_index(drop=True)),
                        page_orders, key=table_key, id_field="生產單號", auto_single=False,
                        retain_selection=True, height=table_height,
                    )
                    saved_order_id = st.session_state.get("production_manage_saved_order_id")
                    default_order_id = st.session_state.get("production_manage_default_order_id")
                    selection_label = "已選取"
                    if chosen_order is not None:
                        st.session_state.pop("production_manage_default_order_id", None)
                        if str(chosen_order["生產單號"]) != saved_order_id:
                            st.session_state.pop("production_manage_saved_order_id", None)
                    else:
                        target_id = saved_order_id or default_order_id
                        if target_id:
                            chosen_order = next((row for row in page_orders if str(row["生產單號"]) == target_id), None)
                            if chosen_order is not None and not saved_order_id:
                                selection_label = "預設預覽"
                        if chosen_order is None and len(page_orders) == 1:
                            chosen_order = page_orders[0]
                    if chosen_order is not None:
                        selected_order = pd.Series(chosen_order)
                        st.caption(f"{selection_label} · {chosen_order['生產單號']}")
                    else:
                        st.caption("勾選表格左側的資料列，即可預覽或修改。")

                    render_pagination_bar(
                        page_key="tab3_page_number",
                        total_pages=total_pages,
                        total_rows=len(df_display_tab3),
                        limit_key="tab3_page_size",
                        limit_options=[5, 10, 20, 50, 100],
                        key_prefix="order_tab3"
                    )
                else:
                    render_empty_state("沒有符合條件的生產單")
            else:
                render_empty_state("查無符合的生產單", hint="請確認輸入的編號或篩選條件")
    
        else:
            # st.info("💡 請輸入搜尋條件後按「🔍 搜尋」")
            selected_order = None
    
        if selected_order is not None:
            order_dict = selected_order.to_dict()
            order_dict = {k: "" if v is None or pd.isna(v) else str(v) for k, v in order_dict.items()}
    
            current_order_no = str(selected_order.get("生產單號", "")).strip()
            sync_selected_production_order_state(
                st.session_state, current_order_no, order_dict
            )
    
            with st.container(key="production_order_details"):
                preview_tab, manage_tab = st.tabs(["👀 預覽", "🛠️ 修改 / 取消"])
                if preview_first_order:
                    components.html(
                        """<script>
                        const parentWindow = window.parent;
                        parentWindow.sessionStorage.setItem("order_mgmt_detail_tab", "0");
                        parentWindow.document.querySelector(
                          '.st-key-production_order_details [role="tablist"] button[role="tab"]'
                        )?.click();
                        </script>""",
                        height=0, width=0,
                    )

            with preview_tab:
                opt_col, label_col, download_col = st.columns([2, 1.2, 1.4], vertical_alignment="bottom")
                with opt_col:
                    if st.session_state.get("_show_ids_tab3_order_no") != current_order_no:
                        st.session_state["_show_ids_tab3_order_no"] = current_order_no
                        st.session_state["show_ids_mode_tab3"] = "顯示"
                    show_ids_mode = st.radio(
                        "附加配方編號",
                        options=["顯示", "不顯示"],
                        horizontal=True,
                        key="show_ids_mode_tab3"
                    )
                    show_ids = (show_ids_mode == "顯示")

                preview_a5_data, preview_a5_filename = build_a5_production_order_download(
                    order_dict, show_additional_ids=show_ids
                )
                show_labels = label_col.toggle("製作標籤", key=f"show_labels_tab3_{current_order_no}")
                with download_col:
                    st.download_button(
                        "📥 下載 A5",
                        data=preview_a5_data,
                        file_name=preview_a5_filename,
                        mime="text/html",
                        key=f"download_a5_tab3_{current_order_no}",
                        help="下載 A5 橫式生產單 HTML，開啟檔案後會自動顯示列印視窗。",
                        use_container_width=True,
                    )
                if show_labels:
                    render_big_label_editor(order_dict, key_prefix="tab3")

                historical = None
                if not production_order_recipe_rows(order_dict)[0]:
                    from utils.production_order_history_preview import (
                        load_production_order_history_preview, render_production_order_history_preview,
                    )

                    historical = load_production_order_history_preview(DATABASE_CONFIG, current_order_no)
                if historical:
                    st.caption(historical["source"])
                    history_html = render_production_order_history_preview(
                        historical, generate_print_page_content, show_additional_ids=show_ids,
                    )
                    components.html(
                        history_html.replace("</head>", """
<style id="production-history-paper">
@media screen {
    html { background: #101820; color-scheme: dark; }
    body {
        box-sizing: border-box;
        width: 210mm;
        min-height: 148mm;
        margin: 8px auto;
        padding: 10mm;
        transform: none;
        background: #fff;
        color: #000;
        color-scheme: light;
    }
}
</style>
</head>""", 1),
                        height=580, scrolling=True,
                    )
                else:
                    st.caption("可直接按下方「列印 A5」；原有 A5 下載功能保留。")
                    components.html(build_production_order_preview(preview_a5_data.decode("utf-8")),
                                    height=430, scrolling=False)

            with manage_tab:
                is_cancelled = order_dict.get("取消狀態", "有效") == "已取消"
                st.info(
                    f"目前選擇：{order_dict.get('生產單號','')}｜{order_dict.get('配方編號','')}｜"
                    f"{order_dict.get('顏色','')}｜{order_dict.get('客戶名稱','')}"
                )
                if is_cancelled:
                    st.warning(
                        f"此生產單已取消｜原因：{order_dict.get('取消原因', '')}｜"
                        f"時間：{order_dict.get('取消時間', '')}"
                    )

            with manage_tab:
                col_btn1, col_btn2 = st.columns(2)
                with col_btn1:
                    if st.button("✏️ 修改生產單", key="edit_order_btn_tab3", disabled=is_cancelled):
                        begin_production_order_edit(st.session_state, order_dict)
                        st.session_state.pop("confirm_order_lifecycle_id", None)
                with col_btn2:
                    toggle_label = "▶️ 恢復生產單" if is_cancelled else "⏸️ 取消生產單"
                    if st.button(toggle_label, key="toggle_order_cancel_btn_tab3"):
                        clear_production_order_edit_state(st.session_state)
                        st.session_state["confirm_order_lifecycle_id"] = current_order_no

                if st.session_state.get("confirm_order_lifecycle_id") == current_order_no:
                    st.warning(
                        "恢復生產單時，會一併恢復本次連動停用且未另行變更的代工單。" if is_cancelled
                        else "取消後會連動停用對應代工單，並移除 Sheet 對應列；資料庫保留歷史、配方快照及送達／載回紀錄。請填寫原因並再次確認。"
                    )
                    cancel_reason = st.text_input(
                        "取消原因",
                        key=f"cancel_order_reason_{current_order_no}",
                        disabled=is_cancelled,
                    )
                    confirm_col, back_col = st.columns(2)
                    with confirm_col:
                        if st.button(
                            "✅ 確認恢復" if is_cancelled else "✅ 確認取消",
                            key=f"confirm_order_lifecycle_{current_order_no}",
                        ):
                            try:
                                set_production_order_cancelled(
                                    DATABASE_CONFIG, current_order_no,
                                    cancelled=not is_cancelled, reason=cancel_reason,
                                )
                            except ProductionOrderError as exc:
                                st.error(f"❌ {exc}")
                            else:
                                # 立即以 Turso 最新狀態取代頁面快取，新增單的重複檢查不必等使用者按「重新整理」。
                                st.session_state.df_order = pd.DataFrame(
                                    list_production_orders(DATABASE_CONFIG, include_cancelled=True, include_recipe_snapshot=True)
                                ).fillna("").astype(str)
                                invalidate_inventory_caches()
                                clear_production_merge_cache(order_dict.get("配方編號", ""))
                                st.session_state["oem_data_loaded"] = False
                                for cache_key in ("df_oem", "df_delivery", "df_return", "oem_all_lifecycle_orders"):
                                    st.session_state.pop(cache_key, None)
                                st.session_state.pop("confirm_order_lifecycle_id", None)
                                st.session_state["show_edit_panel"] = False
                                st.session_state["editing_order"] = None
                                st.toast(
                                    f"已{'恢復' if is_cancelled else '取消'}生產單 {current_order_no}",
                                    icon="✅",
                                )
                                rerun_production_order_workspace()
                    with back_col:
                        if st.button("返回", key=f"cancel_order_lifecycle_{current_order_no}"):
                            st.session_state.pop("confirm_order_lifecycle_id", None)
                            rerun_production_order_workspace()
           
        # ====== 修改面板（⚠️ 一定要在外層） ======
        if st.session_state.get("show_edit_panel") and st.session_state.get("editing_order"):
        
            st.markdown("---")
            st.markdown(
                f"<p style='font-size:18px; font-weight:bold; color:#fceca6;'>✏️ 修改生產單 {st.session_state.editing_order['生產單號']}</p>",
                unsafe_allow_html=True
            )
        
            st.caption("修改會先更新 Turso 並建立 Sheet outbox；生產單號是永久 ID。")
        
            order_no = st.session_state.editing_order["生產單號"]

            st.text_input(
                "生產單號（編輯時保留原單號）",
                value=order_no,
                disabled=True,
                key="edit_order_no_tab3",
            )
        
            order_row = df_order[df_order["生產單號"] == order_no]
            if order_row.empty:
                st.warning(f"找不到生產單號：{order_no}")
                st.stop()
        
            order_dict = order_row.iloc[0].to_dict()
        
            recipe_row, _ = production_order_recipe_rows(order_dict)
            is_editing_colorant = (recipe_row.get("色粉類別") or order_dict.get("色粉類別", "")).strip() == "色母"
            if is_editing_colorant:
                edit_display_as_actual_kg = st.toggle(
                    "實際公斤顯示（關閉：1 = 100kg／開啟：1 = 1kg）",
                    key="edit_colorant_quantity_mode_tab3",
                    help="儲存後套用至記錄表及生產單預覽／列印的包裝重量。舊單未設定時使用 100kg 倍率。",
                )
                edit_colorant_quantity_mode = (
                    "實際公斤（1 = 1kg）"
                    if edit_display_as_actual_kg
                    else "100kg 倍率（1 = 100kg）"
                )
            else:
                edit_colorant_quantity_mode = ""
        
            col_cust, col_color = st.columns(2)
            with col_cust:
                new_customer = st.text_input(
                    "客戶名稱",
                    key="edit_customer_name_tab3"
                )
            with col_color:
                new_color = st.text_input(
                    "顏色",
                    key="edit_color_tab3"
                )
        
            pack_weights_cols = st.columns(4)
            new_packing_weights = []
            for i in range(1, 5):
                weight = pack_weights_cols[i - 1].text_input(
                    f"包裝重量{i}",
                    key=f"edit_packing_weight_tab3_{i}"
                )
                new_packing_weights.append(weight)
        
            pack_counts_cols = st.columns(4)
            new_packing_counts = []
            for i in range(1, 5):
                count = pack_counts_cols[i - 1].text_input(
                    f"包裝份數{i}",
                    key=f"edit_packing_count_tab3_{i}"
                )
                new_packing_counts.append(count)
        
            new_remark = st.text_area(
                "備註",
                key="edit_remark_tab3"
            )
        
            cols_edit = st.columns([1, 1, 1])
        
            def save_order_edit(updated_order_dict, sync_oem_qty=False, synced_qty=None):
                try:
                    with st.spinner("正在儲存修改..."):
                        # 編輯只能更新選取的永久 ID；即使 widget/session state 混入
                        # 其他單號，repository 仍會強制保留原生產單號。
                        update_production_order(
                            DATABASE_CONFIG,
                            updated_order_dict,
                            original_order_id=order_no,
                        )

                        # 同步更新對應代工單（使用者確認後才做）
                        if sync_oem_qty:
                            linked_orders = [
                                item for item in list_outsourcing_orders(DATABASE_CONFIG)
                                if str(item.get("生產單號", "")).strip() == str(order_no).strip()
                            ]
                            for linked_order in linked_orders:
                                old_quantity = float(linked_order.get("代工數量", 0) or 0)
                                old_target = float(linked_order.get("目標載回數量", old_quantity) or old_quantity)
                                ratio = old_target / old_quantity if old_quantity > 0 else float(linked_order.get("轉換倍率", 1) or 1)
                                linked_order["代工數量"] = synced_qty
                                linked_order["目標載回數量"] = float(synced_qty) * ratio
                                update_outsourcing_order(DATABASE_CONFIG, linked_order)
                                st.session_state["oem_data_loaded"] = False

                        # 同步更新本地 df_order
                        if "出貨數量顯示方式" not in df_order.columns:
                            df_order["出貨數量顯示方式"] = ""
                        mask = df_order["生產單號"] == order_no
                        for key, val in updated_order_dict.items():
                            if key in df_order.columns:
                                df_order.loc[mask, key] = val

                        st.session_state.df_order = df_order
                        st.session_state["production_manage_saved_order_id"] = str(order_no)
                        if sync_oem_qty:
                            st.session_state["order_toast"] = {
                                "msg": f"✅ 生產單 {order_no} 修改完成，並已同步代工單數量",
                                "icon": "🎉"
                            }
                        else:
                            st.session_state["order_toast"] = {
                                "msg": f"✅ 生產單 {order_no} 修改完成",
                                "icon": "🎉"
                            }
                except Exception as e:
                    st.error(f"❌ 儲存失敗：{e}")
                    import traceback
                    st.code(traceback.format_exc())
                    st.stop()

            with cols_edit[0]:
                if st.button("💾 儲存修改", key="save_edit_button_tab3"):
                    # ===== 先組出最新資料 =====
                    updated_order_dict = order_dict.copy()
                    updated_order_dict["客戶名稱"] = new_customer
                    updated_order_dict["顏色"] = new_color
                    updated_order_dict["備註"] = new_remark
                    updated_order_dict["出貨數量顯示方式"] = edit_colorant_quantity_mode

                    for i in range(1, 5):
                        updated_order_dict[f"包裝重量{i}"] = new_packing_weights[i - 1]
                        updated_order_dict[f"包裝份數{i}"] = new_packing_counts[i - 1]

                    old_oem_qty = calc_order_oem_qty_kg(order_dict)
                    new_oem_qty = calc_order_oem_qty_kg(updated_order_dict)

                    qty_changed = abs(new_oem_qty - old_oem_qty) > 1e-9
                    try:
                        df_oem_linked = (pd.DataFrame(list_outsourcing_orders(DATABASE_CONFIG))
                                         if qty_changed else pd.DataFrame())
                        has_linked_oem = (
                            not df_oem_linked.empty
                            and "生產單號" in df_oem_linked.columns
                            and df_oem_linked["生產單號"].astype(str).str.strip().eq(str(order_no).strip()).any()
                        )
                    except Exception:
                        has_linked_oem = False

                    if has_linked_oem and qty_changed:
                        st.session_state["pending_order_update_tab3"] = updated_order_dict
                        st.session_state["pending_oem_sync_qty_tab3"] = new_oem_qty
                        st.session_state["pending_oem_sync_old_qty_tab3"] = old_oem_qty
                        rerun_production_order_workspace()
                    else:
                        save_order_edit(updated_order_dict, sync_oem_qty=False)
                        st.session_state.show_edit_panel = False
                        st.session_state.editing_order = None
                        rerun_production_order_workspace()

            pending_order = st.session_state.get("pending_order_update_tab3")
            if pending_order and str(pending_order.get("生產單號", "")).strip() == str(order_no).strip():
                old_qty = float(st.session_state.get("pending_oem_sync_old_qty_tab3", 0.0))
                new_qty = float(st.session_state.get("pending_oem_sync_qty_tab3", 0.0))
                st.warning(
                    f"⚠️ 此生產單有連動代工單，且數量由 {old_qty:.2f} 變更為 {new_qty:.2f} kg。\n\n是否同步更新對應代工單數量？"
                )
                c_sync_yes, c_sync_no = st.columns(2)
                with c_sync_yes:
                    if st.button("✅ 是，同步代工單", key="confirm_sync_oem_yes_tab3"):
                        save_order_edit(pending_order, sync_oem_qty=True, synced_qty=new_qty)
                        st.session_state.pop("pending_order_update_tab3", None)
                        st.session_state.pop("pending_oem_sync_qty_tab3", None)
                        st.session_state.pop("pending_oem_sync_old_qty_tab3", None)
                        st.session_state.show_edit_panel = False
                        st.session_state.editing_order = None
                        rerun_production_order_workspace()
                with c_sync_no:
                    if st.button("略過同步（只改生產單）", key="confirm_sync_oem_no_tab3"):
                        save_order_edit(pending_order, sync_oem_qty=False)
                        st.session_state.pop("pending_order_update_tab3", None)
                        st.session_state.pop("pending_oem_sync_qty_tab3", None)
                        st.session_state.pop("pending_oem_sync_old_qty_tab3", None)
                        st.session_state.show_edit_panel = False
                        st.session_state.editing_order = None
                        rerun_production_order_workspace()
        
            with cols_edit[1]:
                if st.button("返回", key="return_button_tab3"):
                    st.session_state.show_edit_panel = False
                    st.session_state.editing_order = None
                    rerun_production_order_workspace()
 
if menu == "生產單管理":
    render_production_order_workspace()

# ======== 代工管理分頁 =========
if menu == "代工管理":

    st.markdown("""
    <style>
    div.block-container { padding-top: 5px; }
    </style>
    """, unsafe_allow_html=True)

    import pandas as pd
    from datetime import datetime, timedelta

    # ================================================================
    # 首次進入、代工資料有異動或手動重新整理時才讀取 Turso。
    # ================================================================
    oem_snapshot_keys = ("df_oem", "df_delivery", "df_return", "oem_all_lifecycle_orders")
    oem_keys_ready = all(k in st.session_state for k in oem_snapshot_keys)

    def load_oem_data():
        """重新從 Turso 讀取代工主檔與不可變 ledger。"""
        try:
            # 三份資料互不相依；並行取得以避免三次 Turso round trip 串行累加。
            # 主檔一次包含 active/inactive，封存分頁直接重用，不再額外查詢。
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
                orders_future = executor.submit(
                    list_outsourcing_orders, DATABASE_CONFIG, include_inactive=True
                )
                deliveries_future = executor.submit(
                    list_outsourcing_events, DATABASE_CONFIG, "delivery"
                )
                returns_future = executor.submit(
                    list_outsourcing_events, DATABASE_CONFIG, "return"
                )
            all_lifecycle_orders_ = orders_future.result()
            delivery_rows_ = deliveries_future.result()
            return_rows_ = returns_future.result()
            df_oem_ = pd.DataFrame([
                item for item in all_lifecycle_orders_
                if item.get("生命週期", "active") == "active"
            ])
            df_delivery_ = pd.DataFrame(delivery_rows_)
            df_return_ = pd.DataFrame(return_rows_)
            loaded = True
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入代工資料：{exc}")
            st.session_state.oem_data_loaded = False
            if all(key in st.session_state for key in oem_snapshot_keys):
                return False
            loaded = False
            all_lifecycle_orders_ = []
            df_oem_ = pd.DataFrame(columns=["代工單號", "生產單號", "配方編號", "客戶名稱",
                                             "代工數量", "目標載回數量", "轉換倍率", "代工廠商", "備註", "狀態", "建立時間", "已交貨", "交貨備註"])
            df_delivery_ = pd.DataFrame(columns=["代工單號", "送達日期", "送達數量", "建立時間"])
            df_return_ = pd.DataFrame(columns=["代工單號", "載回日期", "載回數量", "建立時間"])

        # 補齊必要欄位
        for col in ["代工單號", "目標載回數量", "轉換倍率", "狀態", "已交貨", "交貨備註"]:
            if col not in df_oem_.columns:
                df_oem_[col] = ""
        if "代工單號" not in df_delivery_.columns:
            df_delivery_["代工單號"] = ""
        if "代工單號" not in df_return_.columns:
            df_return_["代工單號"] = ""

        st.session_state.df_oem      = df_oem_
        st.session_state.df_delivery = df_delivery_
        st.session_state.df_return   = df_return_
        st.session_state.oem_all_lifecycle_orders = all_lifecycle_orders_
        st.session_state.oem_data_loaded = loaded
        return loaded

    refresh_oem = st.button("🔄 重新整理代工資料", key="reload_oem_data")
    if refresh_oem:
        invalidate_read_cache(DATABASE_CONFIG)
    oem_data_started_at = time.perf_counter()
    oem_data_cached = not refresh_oem and st.session_state.get("oem_data_loaded", False) and oem_keys_ready
    if not oem_data_cached:
        if load_oem_data() and refresh_oem:
            st.toast("已重新整理代工資料", icon="🔄")
    log_performance("outsourcing_initial_data", oem_data_started_at, cached=oem_data_cached)

    # 取出 DataFrame（全程用 session_state，不重讀 Turso）
    df_oem      = st.session_state.df_oem
    df_delivery = st.session_state.df_delivery
    df_return   = st.session_state.df_return

    # ================================================================
    # 共用輔助函式
    # ================================================================
    def tw_to_ad(d):
        d = str(d)
        if len(d) == 7:
            return str(int(d[:3]) + 1911) + d[3:]
        return d

    def _safe_float(value, default=0.0):
        try:
            return float(str(value).strip())
        except:
            return default
    def _norm_oem_no(value):
        """標準化代工單號：去除所有空白（含全形/隱藏空白）並轉大寫。"""
        text = str(value or "")
        text = re.sub(r"[\s　​‌‍﻿]+", "", text)
        return text.upper().strip()


    def compute_oem_progress_status(oem_row, total_returned):
        target_qty = _safe_float(oem_row.get("目標載回數量", 0), 0.0)
        if target_qty <= 0:
            target_qty = _safe_float(oem_row.get("代工數量", 0), 0.0)

        if total_returned >= target_qty and target_qty > 0:
            return "✅ 已結案"
        if total_returned > 0:
            return "🔄 進行中"
        return "⏳ 未載回"

    def update_oem_status(oem_no, new_status):
        mask = st.session_state.df_oem["代工單號"] == oem_no
        if not mask.any():
            raise OutsourcingError(f"找不到代工單號 {oem_no}")
        payload = st.session_state.df_oem.loc[mask].iloc[0].to_dict()
        payload["狀態"] = new_status
        update_outsourcing_order(DATABASE_CONFIG, payload)
        st.session_state.df_oem.loc[mask, "狀態"] = new_status

    def ensure_manual_close_return_record(oem_no, close_date=None):
        """手動結案時，若尚無載回紀錄則補一筆 0kg 紀錄，確保進度表與已結案列表可追蹤。"""
        close_date = close_date or datetime.today()

        df_ret_live = pd.DataFrame(list_outsourcing_events(DATABASE_CONFIG, "return"))
        if isinstance(df_ret_live, pd.DataFrame) and not df_ret_live.empty and "代工單號" in df_ret_live.columns:
            has_record_live = (df_ret_live["代工單號"].apply(_norm_oem_no) == _norm_oem_no(oem_no)).any()
            st.session_state.df_return = df_ret_live.copy()
            if has_record_live:
                return False

        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        saved_return = add_outsourcing_return(
            DATABASE_CONFIG, str(oem_no), close_date.strftime("%Y/%m/%d"), 0
        )

        new_ret_df = pd.DataFrame([saved_return])
        df_ret = st.session_state.get("df_return", pd.DataFrame())
        if isinstance(df_ret, pd.DataFrame):
            st.session_state.df_return = pd.concat([df_ret, new_ret_df], ignore_index=True)
        else:
            st.session_state.df_return = new_ret_df
        return True

    def _parse_multi_search_keywords(raw_text):
        """將使用者輸入拆成多條件關鍵字（支援逗號、頓號、空白、分號、換行）。"""
        text = str(raw_text or "").strip()
        if not text:
            return []
        tokens = re.split(r"[，,、;\s\n\t]+", text)
        return [t.strip() for t in tokens if t and t.strip()]

    def _filter_df_by_keywords(df, keywords, searchable_cols):
        """
        多條件 AND 搜尋：
        - 每個 keyword 都必須在任一搜尋欄位命中
        - 若沒有 keyword，回傳原 df
        """
        if not keywords or df.empty:
            return df

        matched_df = df.copy()
        for kw in keywords:
            norm_kw = str(kw).lstrip("-").strip()
            per_kw_mask = pd.Series(False, index=matched_df.index)
            for col in searchable_cols:
                if col not in matched_df.columns:
                    continue
                per_kw_mask = per_kw_mask | matched_df[col].astype(str).str.contains(kw, case=False, na=False, regex=False)
                if norm_kw and norm_kw != kw:
                    per_kw_mask = per_kw_mask | matched_df[col].astype(str).str.lstrip("-").str.contains(norm_kw, case=False, na=False, regex=False)
            matched_df = matched_df[per_kw_mask]
            if matched_df.empty:
                break
        return matched_df

    def _build_oem_dropdown_label(row):
        """統一代工單下拉選單顯示格式，提升可讀性。"""
        oem_no = str(row.get("代工單號", "") or "").strip()
        recipe_no = str(row.get("配方編號", "") or "").strip()
        customer = str(row.get("客戶名稱", "") or "").strip()
        delivered = _safe_float(row.get("代工數量", 0), 0.0)
        target = _safe_float(row.get("目標載回數量", delivered), delivered)
        if target <= 0:
            target = delivered
        return f"{oem_no} | {recipe_no} | {customer} | 📦送{delivered:g} → 🎯應回{target:g}"

    # Both progress/history tabs need the same ledger rows. Build the indexes
    # once so rendering each OEM order does not scan both complete DataFrames.
    def _group_oem_events(source_df):
        grouped = {}
        if source_df.empty or "代工單號" not in source_df.columns:
            return grouped
        for event in source_df.to_dict("records"):
            grouped.setdefault(_norm_oem_no(event.get("代工單號", "")), []).append(event)
        return grouped

    oem_event_index_started_at = time.perf_counter()
    deliveries_by_oem = _group_oem_events(df_delivery)
    returns_by_oem = _group_oem_events(df_return)
    log_performance("outsourcing_event_index", oem_event_index_started_at)

    # ================================================================
    # Tab 分頁
    # ================================================================
    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "📋 新增代工單",
        "✏️ 編輯代工",
        "📥 載回登入",
        "🆗 代工進度表",
        "🚚 代工歷程查詢",
        "🗄️ 封存管理",
    ])

    # ================================================================
    # Tab 1：新增代工單
    # ================================================================
    if "oem_saved" in st.session_state:
        st.toast(f"代工單 {st.session_state['oem_saved']} 建立成功！ 🎉")
        del st.session_state["oem_saved"]

    with tab1:
        st.markdown(
            '<div style="font-size:12px; color:#3dbcd1;">💡 可直接建立代工單，不需透過生產單轉單</div>',
            unsafe_allow_html=True
        )

        with st.form("create_oem_form"):
            row1_col1, row1_col2, row1_col3 = st.columns(3)
            with row1_col1:
                new_oem_id = st.text_input("代工單號", placeholder="例如：OEM20251210-001")
            with row1_col2:
                new_production_id = st.text_input("生產單號（選填）", placeholder="若有對應生產單請填寫")
            with row1_col3:
                new_formula_id = st.text_input("配方編號")

            row2_col1, row2_col2, row2_col3 = st.columns(3)
            with row2_col1:
                new_customer = st.text_input("客戶名稱")
            with row2_col2:
                new_oem_qty = st.number_input("代工數量 (kg)", min_value=0.0, value=0.0, step=1.0)
            with row2_col3:
                new_vendor = st.selectbox("代工廠商", ["", "弘旭", "良輝"])

            recipe_multiplier = 1.0
            try:
                df_recipe_for_oem = st.session_state.get("df_recipe", pd.DataFrame())
                matched = df_recipe_for_oem[
                    df_recipe_for_oem.get("配方編號", pd.Series(dtype=str)).astype(str).str.strip() == str(new_formula_id).strip()
                ]
                if not matched.empty:
                    recipe_multiplier = _safe_float(matched.iloc[0].get("代工倍率", 1), 1.0)
            except:
                recipe_multiplier = 1.0
            if recipe_multiplier <= 0:
                recipe_multiplier = 1.0

            row3_col1, row3_col2 = st.columns(2)
            with row3_col1:
                new_multiplier = st.number_input("轉換倍率（僅代工管理）", min_value=0.01, value=float(recipe_multiplier), step=0.01)
            with row3_col2:
                new_target_qty = st.number_input(
                    "目標載回數量 (kg)",
                    min_value=0.0,
                    value=float(new_oem_qty * new_multiplier if new_oem_qty > 0 else 0.0),
                    step=1.0
                )

            new_remark     = st.text_area("備註")
            submitted_new  = st.form_submit_button("💾 建立代工單")

        if submitted_new:
            if not new_oem_id.strip():
                st.error("❌ 請輸入代工單號")
            elif new_oem_id in df_oem.get("代工單號", pd.Series([])).values:
                st.error(f"❌ 代工單號 {new_oem_id} 已存在")
            elif new_oem_qty <= 0:
                st.error("❌ 代工數量必須大於 0")
            elif new_target_qty <= 0:
                st.error("❌ 目標載回數量必須大於 0")
            else:
                new_row_dict = {
                    "代工單號": new_oem_id,
                    "生產單號": new_production_id,
                    "配方編號": new_formula_id,
                    "客戶名稱": new_customer,
                    "代工數量": new_oem_qty,
                    "代工廠商": new_vendor,
                    "備註": new_remark,
                    "狀態": "🏭 在廠內",
                    "建立時間": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "已交貨": "",
                    "交貨備註": "",
                    "目標載回數量": new_target_qty,
                    "轉換倍率": new_multiplier,
                }
                create_outsourcing_order(DATABASE_CONFIG, new_row_dict)

                # ✅ 直接更新 session_state，不重讀 Sheet
                new_df_row = pd.DataFrame([{
                    "代工單號": new_oem_id,
                    "生產單號": new_production_id,
                    "配方編號": new_formula_id,
                    "客戶名稱": new_customer,
                    "代工數量": new_oem_qty,
                    "目標載回數量": new_target_qty,
                    "轉換倍率": new_multiplier,
                    "代工廠商": new_vendor,
                    "備註":     new_remark,
                    "狀態":     "🏭 在廠內",
                    "建立時間": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "已交貨":   "",
                    "交貨備註": ""
                }])
                st.session_state.df_oem = pd.concat(
                    [st.session_state.df_oem, new_df_row], ignore_index=True
                )
                st.session_state["oem_saved"] = new_oem_id
                st.rerun()

    # ================================================================
    # Tab 2：編輯代工
    # ================================================================
    with tab2:

        if "toast_message" in st.session_state:
            st.toast(
                st.session_state.toast_message["msg"],
                icon=st.session_state.toast_message.get("icon", "ℹ️")
            )
            del st.session_state.toast_message

        if not df_oem.empty:

            df_oem["狀態"] = df_oem["狀態"].astype(str).str.strip()
            df_oem["日期排序"] = df_oem["代工單號"].str.split("-").str[0].apply(tw_to_ad)
            df_oem["日期排序"] = pd.to_datetime(
                df_oem["日期排序"], format="mixed", errors="coerce"
            )

            # Do not rely only on the status field: older orders can have a
            # completed return ledger while their saved status is still stale.
            editable_mask = df_oem.apply(
                lambda row: not is_outsourcing_order_completed(
                    row.to_dict(),
                    sum(
                        _safe_float(event.get("載回數量", 0), 0.0)
                        for event in returns_by_oem.get(
                            _norm_oem_no(row.get("代工單號", "")), []
                        )
                    ),
                ),
                axis=1,
            )
            df_oem_active = df_oem[editable_mask].copy()
            df_oem_active = df_oem_active.sort_values("日期排序", ascending=False)

            oem_options = [_build_oem_dropdown_label(row) for _, row in df_oem_active.iterrows()]

            if not oem_options:
                st.warning("⚠️ 目前沒有可編輯的代工單（全部已結案）")
            else:
                selected_option = customer_display.selectbox(st, "選擇代工單號", [""] + oem_options, key="select_oem_edit")

                if selected_option:
                    selected_oem = selected_option.split(" | ")[0].strip()
                    selected_row_df = df_oem_active[df_oem_active["代工單號"] == selected_oem]
                    if selected_row_df.empty:
                        st.warning("⚠️ 找不到對應代工單資料，請重新整理")
                        st.stop()
                    oem_row = selected_row_df.iloc[0].to_dict()

                    # 🔁 切換代工單時重置編輯欄位，避免沿用上一筆資料
                    VENDOR_OPTIONS = ["", "弘旭", "良輝"]
                    if st.session_state.get("oem_edit_selected_id") != selected_oem:
                        st.session_state.oem_edit_selected_id = selected_oem
                        st.session_state.oem_recipe_id = str(oem_row.get("配方編號", "") or "")
                        st.session_state.oem_customer_name = str(oem_row.get("客戶名稱", "") or "")
                        raw_vendor = str(oem_row.get("代工廠商", "")).strip()
                        st.session_state.oem_vendor = raw_vendor if raw_vendor in VENDOR_OPTIONS else ""
                        _status_options = ["", "⏳ 未載回", "🏭 在廠內", "🔄 進行中", "✅ 已結案"]
                        _raw_status = str(oem_row.get("狀態", "")).strip()
                        st.session_state.oem_status = _raw_status if _raw_status in _status_options else ""
                        st.session_state.oem_remark = oem_row.get("備註", "")
                        st.session_state.oem_multiplier = _safe_float(oem_row.get("轉換倍率", 1), 1.0)
                        st.session_state.oem_target_qty = _safe_float(
                            oem_row.get("目標載回數量", oem_row.get("代工數量", 0)),
                            _safe_float(oem_row.get("代工數量", 0), 0.0)
                        )
                        st.session_state.delivery_qty = 0.0
                        st.session_state.delivery_edit_confirmed = False
                        st.session_state.pending_delivery_edit = False

                    col1, col2, col3 = st.columns(3)
                    st.session_state.setdefault("oem_recipe_id", str(oem_row.get("配方編號", "") or ""))
                    st.session_state.setdefault("oem_customer_name", str(oem_row.get("客戶名稱", "") or ""))
                    new_recipe_id = col1.text_input("配方編號", key="oem_recipe_id").strip()
                    new_customer_name = col2.text_input("客戶名稱", key="oem_customer_name").strip()
                    col3.text_input("代工數量 (kg)", value=oem_row.get("代工數量", ""), disabled=True)
                    identity_valid = bool(new_recipe_id and new_customer_name)
                    if not identity_valid:
                        st.warning("請填寫配方編號與客戶名稱。")

                    col_target, col_ratio, col_vendor, col_status = st.columns([1, 1, 2, 1])
                    new_target_qty = col_target.number_input(
                        "目標載回數量 (kg)",
                        min_value=0.0,
                        step=1.0,
                        key="oem_target_qty"
                    )
                    new_multiplier = col_ratio.number_input(
                        "轉換倍率",
                        min_value=0.01,
                        step=0.01,
                        key="oem_multiplier"
                    )

                    new_vendor = col_vendor.selectbox(
                        "代工廠商",
                        VENDOR_OPTIONS,
                        key="oem_vendor"
                    )
                    status_options = ["", "⏳ 未載回", "🏭 在廠內", "🔄 進行中", "✅ 已結案"]
                    current_status = oem_row.get("狀態", "")
                    # 初始化 session state（避免 default value 衝突）
                    if "oem_status" not in st.session_state:
                        current_status = oem_row.get("狀態", "")
                        if current_status not in status_options:
                            current_status = ""
                        st.session_state.oem_status = current_status
                    
                    new_status = col_status.selectbox(
                        "狀態",
                        status_options,
                        key="oem_status"
                    )
                    
                    new_remark = st.text_area(
                        "備註",
                        key="oem_remark",
                        height=80
                    )

                    # 計算已送達 / 尚餘
                    df_this_delivery = df_delivery[df_delivery["代工單號"] == selected_oem] \
                        if "代工單號" in df_delivery.columns else pd.DataFrame()
                    total_delivered = df_this_delivery["送達數量"].astype(float).sum() \
                        if not df_this_delivery.empty else 0.0
                    oem_qty = float(oem_row.get("代工數量", 0))
                    # 載回量 = 送達量 × 轉換倍率；送達進度須以送達單位計算。
                    delivery_multiplier = float(new_multiplier)
                    delivery_limit = (
                        float(new_target_qty) / delivery_multiplier
                        if float(new_target_qty) > 0 else oem_qty
                    )
                    remaining = delivery_limit - total_delivered

                    render_metric_cards([
                        ("已送達 (kg)", f"{total_delivered:g}", "neutral"),
                        ("尚可送達 (kg)", f"{remaining:g}", "accent"),
                        ("送達上限 (kg)", f"{delivery_limit:g}", "neutral"),
                    ])

                    is_closed = oem_row.get("狀態") == "✅ 已結案"
                    if is_closed:
                        st.warning("⚠️ 此代工單已結案，禁止再修改")

                    def persist_oem_info(vendor, remark, status, target_qty, multiplier):
                        mask = st.session_state.df_oem["代工單號"] == selected_oem
                        payload = st.session_state.df_oem.loc[mask].iloc[0].to_dict()
                        payload.update({"配方編號": new_recipe_id, "客戶名稱": new_customer_name,
                                        "代工廠商": vendor, "備註": remark, "狀態": status,
                                        "目標載回數量": target_qty, "轉換倍率": multiplier})
                        update_outsourcing_order(DATABASE_CONFIG, payload)
                        st.session_state.df_oem.loc[mask, "配方編號"] = new_recipe_id
                        st.session_state.df_oem.loc[mask, "客戶名稱"] = new_customer_name
                        st.session_state.df_oem.loc[mask, "代工廠商"] = vendor
                        st.session_state.df_oem.loc[mask, "備註"] = remark
                        st.session_state.df_oem.loc[mask, "狀態"] = status
                        st.session_state.df_oem.loc[mask, "目標載回數量"] = target_qty
                        st.session_state.df_oem.loc[mask, "轉換倍率"] = multiplier

                    b1, b2, _ = st.columns([1.3, 1.2, 3.5], vertical_alignment="center")

                    with b1:
                        if st.button("💾 更新代工資訊", key="update_oem_info", disabled=not identity_valid,
                                     use_container_width=True):
                            if is_closed:
                                st.error("❌ 已結案代工單不可修改")
                            elif new_target_qty <= 0:
                                st.error("❌ 目標載回數量必須大於 0")
                            else:
                                persist_oem_info(new_vendor, new_remark, new_status, new_target_qty, new_multiplier)
                                st.session_state.toast_message = {"msg": "代工資訊已更新", "icon": "💾"}
                                st.rerun()

                    with b2:
                        if st.button("🗑️ 刪除代工單", key="delete_oem", use_container_width=True):
                            if is_closed:
                                st.error("❌ 已結案代工單不可刪除")
                            else:
                                st.session_state.show_delete_oem_confirm = True

                    st.caption("💡 手動結案請至「載回登入」分頁操作，系統會一併寫入載回紀錄，避免差異計算不一致。")

                    if st.session_state.get("show_delete_oem_confirm", False):
                        st.warning(f"⚠️ 確定刪除 {oem_row['代工單號']}？")
                        c1, c2 = st.columns(2)
                        with c1:
                            if st.button("確認刪除", key="confirm_delete_oem"):
                                deactivate_outsourcing_order(
                                    DATABASE_CONFIG, oem_row["代工單號"], reason="使用者從代工管理停用"
                                )
                                # ✅ 同步 session_state
                                st.session_state.df_oem = st.session_state.df_oem[
                                    st.session_state.df_oem["代工單號"] != oem_row["代工單號"]
                                ].reset_index(drop=True)
                                st.session_state.toast_message = {"msg": "已刪除代工單", "icon": "🗑️"}
                                st.session_state.oem_edit_selected_id = None
                                st.session_state.show_delete_oem_confirm = False
                                st.rerun()
                        with c2:
                            if st.button("取消", key="cancel_delete_oem"):
                                st.session_state.show_delete_oem_confirm = False

                    st.markdown("---")

                    # ── 新增送達 ──
                    col_d1, col_d2 = st.columns(2)
                    delivery_date = col_d1.date_input("送達日期", key="delivery_date")
                    delivery_qty  = col_d2.number_input(
                        "送達數量 (kg)", min_value=0.0, value=0.0, step=1.0, key="delivery_qty"
                    )

                    if st.button("➕ 新增送達", key="add_delivery", disabled=not identity_valid):
                        vendor_changed = (
                            new_recipe_id != str(oem_row.get("配方編號", "")).strip()
                            or new_customer_name != str(oem_row.get("客戶名稱", "")).strip()
                            or str(new_vendor).strip() != str(oem_row.get("代工廠商", "")).strip()
                            or str(new_remark).strip() != str(oem_row.get("備註", "")).strip()
                            or str(new_status).strip() != str(oem_row.get("狀態", "")).strip()
                            or float(new_target_qty) != _safe_float(oem_row.get("目標載回數量", oem_row.get("代工數量", 0)), 0.0)
                            or float(new_multiplier) != _safe_float(oem_row.get("轉換倍率", 1), 1.0)
                        )
                        require_edit_confirm = (
                            vendor_changed
                            and total_delivered > 0
                            and not st.session_state.get("delivery_edit_confirmed", False)
                        )

                        if require_edit_confirm:
                            st.session_state.pending_delivery_edit = True
                        elif remaining <= 0 and delivery_qty > 0:
                            st.error("❌ 已全數送達，無法再新增送達紀錄")
                        elif delivery_qty <= 0 and vendor_changed:
                            if is_closed:
                                st.error("❌ 已結案代工單不可修改")
                            else:
                                persist_oem_info(new_vendor, new_remark, new_status, new_target_qty, new_multiplier)
                                st.session_state.toast_message = {"msg": "已更新代工廠商資訊（未新增送達）", "icon": "🏭"}
                                st.session_state.delivery_edit_confirmed = False
                                st.rerun()
                        elif delivery_qty <= 0:
                            st.warning("⚠️ 請輸入正確的送達數量")
                        elif delivery_qty > remaining:
                            if is_closed:
                                st.error("❌ 已結案代工單不可修改")
                            else:
                                # 以原倍率將送達總量換算成載回目標，保留使用者設定的倍率。
                                adjusted_target_qty = max(
                                    float(new_target_qty),
                                    (total_delivered + delivery_qty) * delivery_multiplier,
                                )
                                adjusted_multiplier = delivery_multiplier
                                persist_oem_info(
                                    new_vendor,
                                    new_remark,
                                    new_status,
                                    adjusted_target_qty,
                                    adjusted_multiplier
                                )
                                st.session_state.oem_edit_selected_id = None
                                st.session_state.toast_message = {
                                    "msg": f"已自動調整目標載回數量為 {adjusted_target_qty:.2f} kg，請再次點擊「新增送達」",
                                    "icon": "📦"
                                }
                                st.rerun()
                        else:
                            if vendor_changed and not is_closed:
                                persist_oem_info(new_vendor, new_remark, new_status, new_target_qty, new_multiplier)
                            saved_delivery = add_outsourcing_delivery(
                                DATABASE_CONFIG, selected_oem,
                                delivery_date.strftime("%Y/%m/%d"), delivery_qty
                            )

                            # ✅ 直接更新 session_state，不重讀 Sheet
                            new_del_df = pd.DataFrame([{
                                "代工單號": selected_oem,
                                "送達日期": delivery_date.strftime("%Y/%m/%d"),
                                "送達數量": delivery_qty,
                                "建立時間": saved_delivery["建立時間"]
                            }])
                            st.session_state.df_delivery = pd.concat(
                                [st.session_state.df_delivery, new_del_df], ignore_index=True
                            )

                            new_total_delivered = total_delivered + delivery_qty
                            new_remaining = delivery_limit - new_total_delivered

                            if new_remaining <= 0 and oem_row.get("狀態") != "✅ 已結案":
                                update_oem_status(selected_oem, "⏳ 未載回")
                                toast_msg = "📦 已全數送達，狀態自動轉為「未載回」"
                            else:
                                toast_msg = f"已新增送達：{delivery_date.strftime('%Y/%m/%d')} / {delivery_qty} kg"

                            st.session_state.toast_message = {"msg": toast_msg, "icon": "🚚"}
                            st.session_state.delivery_edit_confirmed = False
                            st.rerun()

                    if st.session_state.get("pending_delivery_edit", False):
                        st.warning("⚠️ 偵測到本單已有送達紀錄，且代工資訊有異動。是否確認修正後再執行「新增送達」？")
                        dc1, dc2 = st.columns(2)
                        with dc1:
                            if st.button("確認資訊修正", key="confirm_delivery_edit", disabled=not identity_valid):
                                st.session_state.delivery_edit_confirmed = True
                                st.session_state.pending_delivery_edit = False
                                st.info("✅ 已確認資訊修正，請再按一次「新增送達」執行。")
                        with dc2:
                            if st.button("取消", key="cancel_delivery_edit"):
                                st.session_state.delivery_edit_confirmed = False
                                st.session_state.pending_delivery_edit = False

        else:
            st.info("⚠️ 目前沒有代工單，請至「新增代工單」分頁建立")

    # ================================================================
    # Tab 3：載回登入
    # ================================================================
    with tab3:

        if st.session_state.get("toast_msg"):
            st.toast(st.session_state.toast_msg, icon=st.session_state.toast_icon)
            st.session_state.pop("toast_msg")
            st.session_state.pop("toast_icon")

        if df_oem.empty:
            st.info("⚠️ 目前沒有代工單")
        else:
            df_oem["日期排序"] = df_oem["代工單號"].str.split("-").str[0].apply(tw_to_ad)
            df_oem["日期排序"] = pd.to_datetime(
                df_oem["日期排序"], format="mixed", errors="coerce"
            )

            def _render_return_workspace(df_oem_active, *, correction_mode):
                if df_oem_active.empty:
                    empty_message = "目前沒有可更正的載回紀錄" if correction_mode else "目前沒有待載回的代工單"
                    st.info(f"✅ {empty_message}")
                else:
                    oem_options = [_build_oem_dropdown_label(row) for _, row in df_oem_active.iterrows()]
                    selected_option = customer_display.selectbox(st,
                        "選擇代工單號", [""] + oem_options,
                        key=f"select_oem_return_{'correction' if correction_mode else 'pending'}",
                    )

                    if selected_option:
                        selected_oem = selected_option.split(" | ")[0].strip()

                        oem_idx = df_oem[df_oem["代工單號"] == selected_oem].index[0]
                        oem_row = df_oem.loc[oem_idx]

                        total_qty = float(oem_row.get("代工數量", 0))
                        target_qty = _safe_float(oem_row.get("目標載回數量", total_qty), total_qty)
                        if target_qty <= 0:
                            target_qty = total_qty

                        df_this_return  = df_return[df_return["代工單號"] == selected_oem]
                        total_returned  = df_this_return["載回數量"].astype(float).sum() \
                            if not df_this_return.empty else 0.0
                        remaining_qty   = target_qty - total_returned

                        render_metric_cards([
                            ("配方編號", oem_row.get("配方編號", ""), "neutral"),
                            ("代工數量 (kg)", f"{total_qty:g}", "neutral"),
                            ("已載回 (kg)", f"{total_returned:g}", "neutral"),
                            ("尚餘 (kg)", f"{remaining_qty:g}", "accent"),
                        ])

                        if not df_this_return.empty:
                            st.dataframe(
                                customer_display.frame(df_this_return.reindex(columns=["載回日期", "載回數量", "更正原因"]).dropna(axis=1, how="all")),
                                use_container_width=True, hide_index=True
                            )

                        if correction_mode and not df_this_return.empty:
                            with st.expander("✏️ 更正載回紀錄"):
                                st.caption("更正會沿用原紀錄 ID 並留下版本及原因，不會新增一筆重複載回。")
                                correction_rows = df_this_return.reset_index(drop=True)
                                correction_options = {
                                    f"{row.get('載回日期', '')}｜{_safe_float(row.get('載回數量', 0)):g} kg｜{str(row.get('_sync_id', ''))[-8:]}": row
                                    for _, row in correction_rows.iterrows()
                                }
                                correction_label = st.selectbox(
                                    "選擇要更正的紀錄", [""] + list(correction_options),
                                    key=f"return_correction_record_{selected_oem}",
                                )
                                if correction_label:
                                    correction_row = correction_options[correction_label]
                                    correction_id = str(correction_row.get("_sync_id", "")).strip()
                                    original_date = pd.to_datetime(
                                        correction_row.get("載回日期"), errors="coerce"
                                    )
                                    if pd.isna(original_date):
                                        original_date = pd.Timestamp.today()
                                    with st.form(f"return_correction_form_{correction_id}"):
                                        fix_col1, fix_col2 = st.columns(2)
                                        corrected_date = fix_col1.date_input(
                                            "正確載回日期", value=original_date.date()
                                        )
                                        corrected_qty = fix_col2.number_input(
                                            "正確載回數量 (kg)", min_value=0.0, step=1.0,
                                            value=_safe_float(correction_row.get("載回數量", 0)),
                                        )
                                        correction_reason = st.text_input(
                                            "更正原因（必填）", placeholder="例如：數量輸入錯誤"
                                        )
                                        correction_submitted = st.form_submit_button("💾 儲存更正")

                                    if correction_submitted:
                                        if not correction_reason.strip():
                                            st.warning("⚠️ 請輸入更正原因")
                                        else:
                                            correct_outsourcing_return(
                                                DATABASE_CONFIG, correction_id,
                                                corrected_date.strftime("%Y/%m/%d"), corrected_qty,
                                                reason=correction_reason,
                                            )
                                            corrected_total = total_returned \
                                                - _safe_float(correction_row.get("載回數量", 0)) + corrected_qty
                                            corrected_status = compute_oem_progress_status(oem_row, corrected_total)
                                            if corrected_status != str(oem_row.get("狀態", "")):
                                                update_oem_status(selected_oem, corrected_status)
                                            load_oem_data()
                                            st.session_state.toast_msg = "載回紀錄已更正"
                                            st.session_state.toast_icon = "✏️"
                                            st.session_state["rerun_after_return_save"] = True

                        if not correction_mode:
                            st.markdown("---")

                        if not correction_mode:
                            with st.form("return_form"):
                                col_r1, col_r2 = st.columns(2)
                                return_date = col_r1.date_input("載回日期", value=datetime.today(), key="return_date_input")
                                return_qty = col_r2.number_input("載回數量 (kg)", min_value=0.0, step=1.0, key="return_qty_input")

                                action_col1, action_col2, action_col3 = st.columns([1, 1, 3])
                                submitted = action_col1.form_submit_button("➕ 新增載回")
                                manual_close = action_col2.form_submit_button("✅ 手動結案")
                                action_col3.caption("當『已載回』與『目標載回數量』不一致但需結案時可使用。")

                        if not correction_mode and manual_close:
                            if str(oem_row.get("狀態", "")).strip() == "✅ 已結案":
                                st.warning("⚠️ 此代工單已結案")
                            else:
                                pending_qty = float(return_qty or 0)
                                pending_date = return_date
                                appended_zero = False
                                appended_pending = False

                                if pending_qty > 0:
                                    saved_return = add_outsourcing_return(
                                        DATABASE_CONFIG, selected_oem,
                                        pending_date.strftime("%Y/%m/%d"), pending_qty
                                    )
                                    new_ret_df = pd.DataFrame([saved_return])
                                    st.session_state.df_return = pd.concat(
                                        [st.session_state.df_return, new_ret_df], ignore_index=True
                                    )
                                    appended_pending = True
                                else:
                                    appended_zero = ensure_manual_close_return_record(selected_oem)

                                update_oem_status(selected_oem, "✅ 已結案")
                                st.session_state.toast_msg = "已手動結案（適用短收/特例）"
                                if appended_pending:
                                    st.session_state.toast_msg += f"，並登記載回 {pending_qty} kg"
                                elif appended_zero:
                                    st.session_state.toast_msg += "，並補登 0kg 載回紀錄"
                                st.session_state.toast_icon = "✅"
                                st.session_state["rerun_after_return_save"] = True

                        if not correction_mode and submitted:
                            if return_qty <= 0:
                                st.warning("⚠️ 請輸入載回數量")
                            else:
                                saved_return = add_outsourcing_return(
                                    DATABASE_CONFIG, selected_oem,
                                    return_date.strftime("%Y/%m/%d"), return_qty
                                )

                                # ✅ 直接更新 session_state，不重讀 Sheet
                                new_ret_df = pd.DataFrame([saved_return])
                                st.session_state.df_return = pd.concat(
                                    [st.session_state.df_return, new_ret_df], ignore_index=True
                                )

                                new_total = total_returned + return_qty
                                remaining_after = target_qty - new_total

                                if remaining_after <= 0 and target_qty > 0:
                                    update_oem_status(selected_oem, "✅ 已結案")
                                    if new_total > target_qty:
                                        over_qty = new_total - target_qty
                                        st.session_state.toast_msg = f"🎉 載回完成並超收 {over_qty:.2f} kg，代工單已結案"
                                    else:
                                        st.session_state.toast_msg = "🎉 載回完成，代工單已結案"
                                    st.session_state.toast_icon = "✅"
                                else:
                                    st.session_state.toast_msg  = "💾 載回資料已儲存"
                                    st.session_state.toast_icon = "📦"

                                st.session_state["rerun_after_return_save"] = True

            pending_return_tab, correction_return_tab = st.tabs([
                " 待載回代工單", " 更正載回紀錄"
            ])

            with pending_return_tab:
                # 只開放已送達且仍有待載回數量的代工單；尚在廠內與已結案皆不列入。
                pending_return_mask = df_oem.apply(
                    lambda row: has_pending_outsourcing_return(
                        row.to_dict(),
                        sum(
                            _safe_float(event.get("載回數量", 0))
                            for event in returns_by_oem.get(
                                _norm_oem_no(row.get("代工單號", "")), []
                            )
                        ),
                    ),
                    axis=1,
                )
                df_oem_pending = df_oem[pending_return_mask].sort_values(
                    "日期排序", ascending=False
                )
                st.caption("💡 下拉選單只顯示尚有數量未載回的代工單；誤登修改請切換至「更正載回紀錄」。")
                _render_return_workspace(df_oem_pending, correction_mode=False)

            with correction_return_tab:
                # 只列出真的有載回紀錄可修改的代工單，避免歷史空資料塞滿選單。
                return_order_ids = set()
                if not df_return.empty and "代工單號" in df_return.columns:
                    return_order_ids = set(df_return["代工單號"].astype(str))
                df_oem_correction = df_oem[
                    df_oem["代工單號"].astype(str).isin(return_order_ids)
                ].sort_values("日期排序", ascending=False)
                st.caption("💡 此處只顯示有載回紀錄的代工單，包含已結案資料。")
                _render_return_workspace(df_oem_correction, correction_mode=True)

    if st.session_state.get("rerun_after_return_save", False):
        st.session_state["rerun_after_return_save"] = False
        st.rerun()

    # ================================================================
    # Tab 4：代工進度表
    # ================================================================
    with tab4:

        if not df_oem.empty:
            status_order_map = {
                "🏭 在廠內": 1,
                "⏳ 未載回": 2,
                "🔄 進行中": 3,
                "✅ 已結案": 4
            }

            progress_data = []

            # 配方編號 -> 顏色 查詢表，供下面卡片顯示用
            df_recipe_for_color = st.session_state.get("df_recipe", pd.DataFrame())
            recipe_color_map = {}
            if not df_recipe_for_color.empty and "配方編號" in df_recipe_for_color.columns and "顏色" in df_recipe_for_color.columns:
                recipe_color_map = dict(zip(
                    df_recipe_for_color["配方編號"].astype(str),
                    df_recipe_for_color["顏色"].astype(str)
                ))

            progress_build_started_at = time.perf_counter()
            for oem in df_oem.to_dict("records"):
                oem_id = _norm_oem_no(oem["代工單號"])

                delivery_rows = deliveries_by_oem.get(oem_id, ())
                return_rows = returns_by_oem.get(oem_id, ())
                delivery_text = "\n".join(
                    f"{row.get('送達日期', '')} ({row.get('送達數量', '')} kg)"
                    for row in delivery_rows
                )
                return_text = "\n".join(
                    f"{row.get('載回日期', '')} ({row.get('載回數量', '')} kg)"
                    for row in return_rows
                )
                latest_return_date = pd.NaT
                if return_rows:
                    latest_return_date = pd.to_datetime(
                        [row.get("載回日期", "") for row in return_rows], errors="coerce"
                    ).max()

                total_qty      = _safe_float(oem.get("代工數量", 0), 0.0)
                target_qty     = _safe_float(oem.get("目標載回數量", total_qty), total_qty)
                if target_qty <= 0:
                    target_qty = total_qty
                total_returned = sum(_safe_float(row.get("載回數量", 0)) for row in return_rows)
                total_delivered = sum(_safe_float(row.get("送達數量", 0)) for row in delivery_rows)

                manual_status = str(oem.get("狀態", "")).strip()
                if manual_status:
                    status = manual_status
                else:
                    status = compute_oem_progress_status(oem, total_returned)

                # 差異優先採用載回合計；若手動結案僅補了 0kg 載回紀錄，則改用送達量作為差異基準。
                variance_base_qty = total_returned
                use_delivery_estimate = False
                if status == "✅ 已結案" and total_returned <= 0 and total_delivered > 0:
                    variance_base_qty = total_delivered
                    use_delivery_estimate = True
                variance_qty = variance_base_qty - target_qty
                if variance_qty > 0:
                    variance_text = f"超收 {variance_qty:.2f} kg"
                elif variance_qty < 0:
                    variance_text = f"短收 {abs(variance_qty):.2f} kg"
                else:
                    variance_text = "剛好達標"
                if use_delivery_estimate:
                    variance_text += "（送達估算）"
                progress_data.append({
                    "status_order":   status_order_map.get(status, 99),
                    "狀態":           status,
                    "代工單號":       oem_id,
                    "生產單號":       oem.get("生產單號", ""),
                    "代工廠名稱":     oem.get("代工廠商", ""),
                    "配方編號":       oem.get("配方編號", ""),
                    "顏色":           recipe_color_map.get(str(oem.get("配方編號", "")), ""),
                    "客戶名稱":       oem.get("客戶名稱", ""),
                    "代工數量":       f"{oem.get('代工數量', 0)} kg",
                    "目標載回":       f"{target_qty} kg",
                    "差異":           variance_text,
                    "送達日期及數量": delivery_text,
                    "載回日期及數量": return_text if return_text else "（無載回紀錄）",
                    "建立時間":       oem.get("建立時間", ""),
                    "最近載回日期_sort": latest_return_date,
                    "最近進度日期_sort": latest_return_date if pd.notna(latest_return_date) else pd.to_datetime(oem.get("建立時間", ""), errors="coerce"),
                    "已交貨":         oem.get("已交貨", ""),
                    "交貨備註":       oem.get("交貨備註", "")
                })

            df_progress_all = pd.DataFrame(progress_data)
            df_progress_all["建立時間_dt"] = pd.to_datetime(df_progress_all["建立時間"], errors="coerce")
            log_performance("outsourcing_progress_build", progress_build_started_at)

            def _apply_tab4_filters(source_df, key_prefix):
                filtered_df = source_df.copy()
                search_text = st.text_input(
                    label="搜尋代工進度",
                    label_visibility="collapsed",
                    placeholder="輸入關鍵字（可輸入多條件，例如：編號, 公司名, 顏色, 生產單號）",
                    key=f"{key_prefix}_search_text"
                ).strip()
                keywords = _parse_multi_search_keywords(search_text)
                if keywords:
                    filtered_df = _filter_df_by_keywords(
                        filtered_df,
                        keywords,
                        ["客戶名稱", "配方編號", "代工單號", "代工廠名稱"]
                    )

                use_date_filter = st.toggle("啟用建立日期篩選", value=False, key=f"{key_prefix}_use_date_filter")
                if use_date_filter:
                    today_date = datetime.today().date()
                    default_start = today_date - timedelta(days=20)
                    default_end = today_date
                    dcol1, dcol2 = st.columns(2)
                    date_start = dcol1.date_input("建立日期起", value=default_start, key=f"{key_prefix}_start_date")
                    date_end = dcol2.date_input("建立日期迄", value=default_end, key=f"{key_prefix}_end_date")

                    if date_start > date_end:
                        st.warning("⚠️ 日期區間設定錯誤：起日不可大於迄日")
                        return filtered_df.iloc[0:0]

                    _ds = pd.Timestamp(date_start)
                    _de = pd.Timestamp(date_end) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
                    filtered_df = filtered_df[
                        (
                            (filtered_df["建立時間_dt"] >= _ds) &
                            (filtered_df["建立時間_dt"] <= _de)
                        ) |
                        filtered_df["建立時間_dt"].isna()
                    ]

                return filtered_df

            open_tab, closed_tab = st.tabs([" 未結案代工單", " 已結案代工單"])

            with open_tab:
                # 卡片預覽按鈕的開關狀態；預設 False（完全不顯示預覽按鈕）。
                # 這裡先讀出目前值供卡片渲染使用，實際的滑動開關元件放在本頁最底部。
                show_preview_key = "oem_tab4_show_card_preview"
                if show_preview_key not in st.session_state:
                    st.session_state[show_preview_key] = False
                show_card_preview = st.session_state[show_preview_key]

                df_progress_open = df_progress_all[df_progress_all["狀態"] != "✅ 已結案"].copy()
                df_progress_open = _apply_tab4_filters(df_progress_open, "oem_tab4_open")

                if not df_progress_open.empty:
                    df_progress_open["建立時間"] = df_progress_open["建立時間_dt"].dt.strftime("%Y-%m-%d").fillna("")
                    df_progress_open = df_progress_open.sort_values(
                        by=["status_order", "建立時間_dt"], ascending=[True, False]
                    ).drop(columns=["status_order", "已交貨", "交貨備註", "建立時間_dt", "最近載回日期_sort", "最近進度日期_sort"], errors="ignore")

                    # 讀取「生產單」及其配方快照，供卡片上的「👁 預覽」按鈕使用
                    # （即使還沒切過「生產單管理」分頁也能正常預覽）
                    df_order_for_preview = st.session_state.get("df_order")
                    if show_card_preview and (
                        df_order_for_preview is None or "_recipe_snapshot_json" not in df_order_for_preview.columns
                    ):
                        df_order_for_preview = pd.DataFrame(
                            list_production_orders(DATABASE_CONFIG, include_recipe_snapshot=True)
                        )
                    render_oem_status_cards(
                        df_progress_open,
                        df_order=df_order_for_preview,
                        show_preview=show_card_preview,
                    )
                else:
                    st.info("目前沒有符合條件的代工單")

                # ===== 頁面最底部：滑動開關，控制每張卡片是否出現「👁 預覽」按鈕 =====
                st.markdown("<div style='height:18px;'></div>", unsafe_allow_html=True)

                try:
                    preview_toggle_box = st.container(border=True)
                except TypeError:
                    # 較舊版本的 st.container 不支援 border 參數，退回一般容器
                    preview_toggle_box = st.container()

                with preview_toggle_box:
                    label_col, state_col, switch_col = st.columns([5, 1, 1])
                    with label_col:
                        st.markdown(
                            "<div style='padding-top:6px;font-size:14px;color:#e8edf3;'>👁 生產單預覽</div>",
                            unsafe_allow_html=True,
                        )
                    with state_col:
                        state_label = "ON" if show_card_preview else "OFF"
                        state_color = "#ff8a57" if show_card_preview else "#9fb6cc"
                        st.markdown(
                            f"<div style='padding-top:8px;text-align:right;font-size:13px;"
                            f"font-weight:600;color:{state_color};'>{state_label}</div>",
                            unsafe_allow_html=True,
                        )
                    with switch_col:
                        try:
                            st.toggle("生產單預覽開關", key=show_preview_key, label_visibility="collapsed")
                        except TypeError:
                            # 較舊版本不支援 label_visibility 參數
                            st.toggle("生產單預覽開關", key=show_preview_key)

                    st.caption(
                        "關閉時不建立任何預覽按鈕；開啟後才會在每張代工卡片顯示「👁 預覽」。"
                    )

            with closed_tab:
                
                df_closed = df_progress_all[df_progress_all["狀態"] == "✅ 已結案"].copy()
                df_closed = _apply_tab4_filters(df_closed, "oem_tab4_closed")
                df_closed = df_closed.sort_values(by=["最近進度日期_sort", "建立時間_dt"], ascending=[False, False], na_position="last")
                df_closed["建立時間"] = df_closed["建立時間_dt"].dt.strftime("%Y-%m-%d").fillna("")
                df_closed["已交貨"] = df_closed["已交貨"].astype(str).str.strip().isin(
                    ["是", "TRUE", "True", "1", "Y", "y", "✅"]
                )
                closed_cols = [
                    "狀態", "代工單號", "代工廠名稱", "配方編號", "客戶名稱",
                    "代工數量", "目標載回", "差異", "送達日期及數量", "載回日期及數量", "建立時間", "已交貨", "交貨備註"
                ]
                st.dataframe(
                    customer_display.frame(df_closed[closed_cols]),
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "送達日期及數量": st.column_config.TextColumn("送達日期及數量", width="small"),
                        "載回日期及數量": st.column_config.TextColumn("載回日期及數量", width="small"),
                        "交貨備註": st.column_config.TextColumn("交貨備註", width="large"),
                    }
                )

                st.markdown(
                    """
                    <div style="
                        margin-top: 14px;
                        margin-bottom: 10px;
                        padding: 12px 14px;
                        border-radius: 10px;
                        border: 1px solid rgba(244, 232, 255, 0.35);
                        background: linear-gradient(135deg, rgba(123, 44, 191, 0.28), rgba(60, 9, 108, 0.18));
                    ">
                        <div style='font-size:17px; font-weight:700; color:#f4e8ff; margin-bottom:4px;'>📝 已結案交貨註記</div>
                        <div style='font-size:12px; color:#e8d9ff;'>僅做交貨狀態補充，不會變更代工流程與庫存邏輯。</div>
                    </div>
                    """,
                    unsafe_allow_html=True
                )
                show_delivered_closed = st.toggle(
                    "是否顯示已交貨代工單",
                    value=False,
                    key="oem_closed_delivery_show_delivered_tab4",
                    help="關閉時只顯示尚未標記『已交貨』的已結案代工單，避免下拉選單過長。"
                )
                df_closed_for_selector = df_closed.sort_values(
                    by=["最近進度日期_sort", "建立時間_dt"],
                    ascending=[False, False],
                    na_position="last"
                )
                if not show_delivered_closed:
                    df_closed_for_selector = df_closed_for_selector[~df_closed_for_selector["已交貨"]]

                closed_selector_options = []
                for _, row in df_closed_for_selector.iterrows():
                    oem_no = str(row.get("代工單號", "") or "").strip()
                    recipe_no = str(row.get("配方編號", "") or "").strip()
                    customer_name = str(row.get("客戶名稱", "") or "").strip()
                    label = f"{oem_no}｜{recipe_no}｜{customer_name}"
                    closed_selector_options.append(
                        {"label": label, "代工單號": oem_no}
                    )

                if not closed_selector_options:
                    st.info("目前沒有符合條件的已結案代工單")
                else:
                    selected_closed_option = customer_display.selectbox(st,
                        "選擇代工單",
                        closed_selector_options,
                        format_func=lambda x: x["label"],
                        key="oem_closed_delivery_target_id_tab4",
                        help="格式：代工單號｜配方編號｜客戶名稱"
                    )
                    selected_closed_id = selected_closed_option["代工單號"]
                    selected_closed_row = df_closed_for_selector[
                        df_closed_for_selector["代工單號"].astype(str).str.strip() == str(selected_closed_id)
                    ].iloc[0]
                    delivered_default = bool(selected_closed_row.get("已交貨", False))
                    note_default = str(selected_closed_row.get("交貨備註", "") or "")

                    with st.form("oem_closed_delivery_form_tab4"):
                        c1, c2 = st.columns([1, 1.4], vertical_alignment="bottom")
                        with c1:
                            marked_delivered = st.toggle(
                                "已交貨",
                                value=delivered_default,
                                help="僅做註記，不影響其他流程"
                            )
                        with c2:
                            st.caption("可選填備註（例如：交貨日期、簽收人、異常說明）")

                        delivery_note = st.text_area(
                            "交貨備註",
                            value=note_default,
                            height=180,
                            placeholder="例：2026-04-28 已交貨，王先生簽收。"
                        )
                        save_closed_delivery = st.form_submit_button(
                            "💾 儲存已結案交貨註記",
                            use_container_width=True
                        )

                    if save_closed_delivery:
                        oem_no = str(selected_closed_id).strip()
                        sheet_value = "是" if bool(marked_delivered) else ""
                        delivery_note_value = str(delivery_note or "").strip()
                        mask = st.session_state.df_oem["代工單號"] == oem_no
                        if mask.any():
                            payload = st.session_state.df_oem.loc[mask].iloc[0].to_dict()
                            payload.update({"已交貨": sheet_value, "交貨備註": delivery_note_value})
                            update_outsourcing_order(DATABASE_CONFIG, payload)
                            mask = st.session_state.df_oem["代工單號"] == oem_no
                            st.session_state.df_oem.loc[mask, "已交貨"] = sheet_value
                            st.session_state.df_oem.loc[mask, "交貨備註"] = delivery_note_value
                            st.success("✅ 已儲存 1 筆交貨註記")
                        else:
                            st.warning("⚠️ 找不到對應代工單，未更新資料")
                        st.rerun()

    # ================================================================
    # Tab 5：代工歷程查詢
    # ================================================================
    with tab5:

        col1, col2, col3 = st.columns(3)
        search_client = col1.text_input("客戶名稱", key="search_client_history")
        search_recipe = col2.text_input("配方編號", key="search_recipe_history")
        search_oem = col3.text_input("代工單號", key="search_oem_history")
        normalized_search_oem = search_oem.lstrip("-").strip()

        if not search_client and not search_recipe and not search_oem:
            st.info("請輸入客戶名稱、配方編號或代工單號進行查詢")
        else:
            history_columns = ["代工單號", "狀態", "代工廠商", "配方編號", "客戶名稱", "代工數量", "建立時間"]
            df_progress = df_oem.reindex(columns=history_columns).copy()
            for column in history_columns:
                if column not in df_oem:
                    df_progress[column] = 0 if column == "代工數量" else ""

            if search_client:
                df_progress = df_progress[df_progress["客戶名稱"].str.contains(search_client, case=False, na=False)]
            if search_recipe:
                df_progress = df_progress[df_progress["配方編號"].str.contains(search_recipe, case=False, na=False)]
            if search_oem:
                order_numbers = df_progress["代工單號"].astype(str)
                df_progress = df_progress[
                    order_numbers.str.contains(search_oem, case=False, na=False) |
                    order_numbers.str.lstrip("-").str.contains(normalized_search_oem, case=False, na=False)
                ]

            if df_progress.empty:
                st.info("⚠️ 沒有符合條件的代工歷程")
            else:
                df_display = df_progress.rename(columns={"代工廠商": "代工廠名稱"}).copy()
                df_display["status_order"] = df_display["狀態"].eq("✅ 已結案").astype(int)
                df_display["建立時間"] = pd.to_datetime(df_display["建立時間"], errors="coerce")
                df_display = df_display.sort_values(["status_order", "建立時間"], ascending=[True, False])
                df_display["代工數量"] = [f"{qty} kg" for qty in df_display["代工數量"]]
                normalized_order_ids = df_display["代工單號"].map(_norm_oem_no)
                df_display["送達日期及數量"] = [
                    "\n".join(f"{row.get('送達日期', '')} → {row.get('送達數量', '')} kg"
                              for row in deliveries_by_oem.get(order_id, ()))
                    for order_id in normalized_order_ids
                ]
                df_display["載回日期及數量"] = [
                    "\n".join(f"{row.get('載回日期', '')} → {row.get('載回數量', '')} kg"
                              for row in returns_by_oem.get(order_id, ()))
                    for order_id in normalized_order_ids
                ]
                df_display["建立時間"] = df_display["建立時間"].dt.strftime("%Y-%m-%d").fillna("")
                display_cols = ["狀態", "代工單號", "代工廠名稱", "配方編號", "客戶名稱", "代工數量",
                                "送達日期及數量", "載回日期及數量", "建立時間"]
                st.dataframe(customer_display.frame(df_display[display_cols].reset_index(drop=True)), use_container_width=True)

    # ================================================================
    # Tab 6：已結案代工單受控封存／恢復
    # ================================================================
    with tab6:
        st.caption(
            "封存只會從一般畫面與三張 Sheet 移除副本；"
            "Turso 的主檔、送達與載回歷程都會永久保留。"
        )
        # Active rows may have been edited in this run, so combine the live
        # session DataFrame with the cached inactive rows from the initial query.
        inactive_lifecycle_orders = [
            item for item in st.session_state.get("oem_all_lifecycle_orders", [])
            if item.get("生命週期") == "inactive"
        ]
        all_lifecycle_orders = (
            st.session_state.df_oem.to_dict("records") + inactive_lifecycle_orders
        )

        active_closed = [
            item for item in all_lifecycle_orders
            if item.get("生命週期", "active") == "active"
            and str(item.get("狀態", "")).strip() == "✅ 已結案"
        ]
        inactive_orders = [
            item for item in all_lifecycle_orders if item.get("生命週期") == "inactive"
        ]
        all_deliveries = st.session_state.df_delivery.to_dict("records")
        all_returns = st.session_state.df_return.to_dict("records")
        recipe_name_map = {}
        recipe_rows_for_archive = st.session_state.get("df_recipe", pd.DataFrame())
        if (
            isinstance(recipe_rows_for_archive, pd.DataFrame)
            and not recipe_rows_for_archive.empty
            and "配方編號" in recipe_rows_for_archive.columns
        ):
            name_column = "品名" if "品名" in recipe_rows_for_archive.columns else "顏色"
            if name_column in recipe_rows_for_archive.columns:
                recipe_name_map = dict(zip(
                    recipe_rows_for_archive["配方編號"].astype(str).str.strip(),
                    recipe_rows_for_archive[name_column].astype(str).str.strip(),
                ))

        def archive_order_label(item):
            order_id = str(item.get("代工單號", "") or "").strip()
            recipe_id = str(item.get("配方編號", "") or "").strip()
            product_name = str(item.get("品名", "") or "").strip() or recipe_name_map.get(recipe_id, "")
            customer_name = customer_display.name(str(item.get("客戶名稱", "") or "").strip())
            return f"{order_id} ｜ 品名：{product_name or '-'} ｜ 客戶：{customer_name or '-'}"

        archive_tab, restore_tab = st.tabs(["封存已結案代工單", "恢復已封存代工單"])
        with archive_tab:
            if not active_closed:
                st.info("目前沒有可封存的已結案代工單。")
            else:
                archive_by_id = {str(item.get("代工單號", "")): item for item in active_closed}
                archive_id = customer_display.selectbox(st,
                    "選擇已結案代工單", list(archive_by_id), key="archive_oem_id",
                    format_func=lambda value: archive_order_label(archive_by_id[value]),
                )
                delivery_count = sum(str(item.get("代工單號", "")) == archive_id for item in all_deliveries)
                return_count = sum(str(item.get("代工單號", "")) == archive_id for item in all_returns)
                st.info(f"這張代工單包含 {delivery_count} 筆送達、{return_count} 筆載回歷程。")
                reason_col, confirmation_col = st.columns(2)
                archive_reason = reason_col.text_input("封存原因", key="archive_oem_reason")
                archive_phrase = f"ARCHIVE {archive_id}"
                archive_confirmation = confirmation_col.text_input(
                    f"請輸入 {archive_phrase}", key="archive_oem_confirmation"
                )
                if st.button(
                    "封存代工單與 Sheet 副本", type="primary",
                    disabled=not archive_reason.strip() or archive_confirmation.strip() != archive_phrase,
                ):
                    try:
                        counts = archive_outsourcing_order(
                            DATABASE_CONFIG, archive_id, reason=archive_reason.strip()
                        )
                        st.session_state.oem_data_loaded = False
                        st.session_state.toast_message = {
                            "msg": f"已封存 {archive_id}；保留 {counts['deliveries']} 筆送達、{counts['returns']} 筆載回歷程",
                            "icon": "🗄️",
                        }
                        st.rerun()
                    except OutsourcingError as exc:
                        st.error(f"封存失敗：{exc}")

        with restore_tab:
            if not inactive_orders:
                st.info("目前沒有已封存代工單。")
            else:
                restore_by_id = {str(item.get("代工單號", "")): item for item in inactive_orders}
                restore_id = customer_display.selectbox(st,
                    "選擇已封存代工單", list(restore_by_id), key="restore_oem_id",
                    format_func=lambda value: archive_order_label(restore_by_id[value]),
                )
                selected_inactive = restore_by_id[restore_id]
                st.warning(
                    f"封存原因：{selected_inactive.get('停用原因', '') or '未填寫'}｜"
                    f"封存時間：{selected_inactive.get('停用時間', '') or '未記錄'}"
                )
                restore_phrase = f"RESTORE {restore_id}"
                restore_confirmation = st.text_input(
                    f"請輸入 {restore_phrase}", key="restore_oem_confirmation"
                )
                if st.button(
                    "恢復代工單與 Sheet 副本", type="primary",
                    disabled=restore_confirmation.strip() != restore_phrase,
                ):
                    try:
                        counts = restore_outsourcing_order(DATABASE_CONFIG, restore_id)
                        st.session_state.oem_data_loaded = False
                        st.session_state.toast_message = {
                            "msg": f"已恢復 {restore_id}；重新排入 {counts['deliveries']} 筆送達、{counts['returns']} 筆載回副本",
                            "icon": "♻️",
                        }
                        st.rerun()
                    except OutsourcingError as exc:
                        st.error(f"恢復失敗：{exc}")
            
               
# ======== 採購管理分頁 =========
elif menu == "採購管理":
    import pandas as pd
    from datetime import datetime, date

    # ===== 標題 =====
    # st.markdown(
    #     '<h1 style="font-size:24px; font-family:Arial; color:#dbd818;">📥 採購管理</h1>',
    #     unsafe_allow_html=True
    # )

    # ===== Tab 分頁 =====
    from utils.purchase_repository import list_orders
    from utils.purchase_ui import (
        render_code_mapping, render_history, render_order_form, render_pending_receipts,
    )

    purchase_orders = None
    try:
        purchase_orders = list_orders(DATABASE_CONFIG)
    except Exception:
        logging.exception("Could not load purchase orders")
        st.error("暫時無法載入採購單資料，請稍後再試。")

    tab1, tab2, tab3, tab4, order_tab, history_tab, mapping_tab = st.tabs([
        "📥 進貨新增", "🔍 進貨查詢", "✏️ 進貨編輯/刪除", "🏢 供應商管理",
        "採購單", "採購記錄", "供應商料號對照",
    ])

    # ========== Tab 1：進貨新增（Form 版） ==========
    with tab1:
        if purchase_orders is not None:
            render_pending_receipts(DATABASE_CONFIG, purchase_orders, invalidate_inventory_caches)
    
        # ✅ Turso 是庫存 movement 正式資料來源
        records = list_inventory_movements(DATABASE_CONFIG)
        if records:
            df_stock = pd.DataFrame(records)
        else:
            df_stock = pd.DataFrame(
                columns=["類型","色粉編號","日期","數量","單位","廠商編號","廠商名稱","備註","_sync_id"]
            )
    
        # 🔒 舊庫存補時間
        if "日期" in df_stock.columns:
            def fix_stock_datetime(x):
                try:
                    dt = pd.to_datetime(x, errors="coerce")
                    if pd.isna(dt):
                        return x
                    if dt.hour == 0 and dt.minute == 0 and dt.second == 0:
                        return dt + pd.Timedelta(hours=9)
                    return dt
                except:
                    return x
            df_stock["日期"] = df_stock["日期"].apply(fix_stock_datetime)
    
        # 初始化 form_in_stock session_state
        if "form_in_stock" not in st.session_state:
            st.session_state.form_in_stock = {
                "色粉編號": "",
                "數量": 0.0,
                "單位": "g",
                "日期": datetime.today().date(),
                "廠商編號": "",
                "廠商名稱": "",
                "備註": ""
            }
    
        # ===== 使用 st.form =====
        with st.form("form_add_stock"):
            # --- 基本欄位 ---
            col1, col2, col3, col4 = st.columns(4)
            with col1:
                st.session_state.form_in_stock["色粉編號"] = st.text_input(
                    "色粉編號", st.session_state.form_in_stock["色粉編號"]
                )
            with col2:
                st.session_state.form_in_stock["數量"] = st.number_input(
                    "數量", min_value=0.0, value=st.session_state.form_in_stock["數量"], step=1.0
                )
            with col3:
                st.session_state.form_in_stock["單位"] = st.selectbox(
                    "單位", ["g","kg"], index=["g","kg"].index(st.session_state.form_in_stock["單位"])
                )
            with col4:
                st.session_state.form_in_stock["日期"] = st.date_input(
                    "進貨日期", value=st.session_state.form_in_stock["日期"]
                )
    
            # --- 廠商欄位，下拉選單 + 自動帶出名稱 ---
            try:
                df_supplier = pd.DataFrame([
                    {
                        "供應商編號": row.get("supplier_id", ""),
                        "供應商簡稱": row.get("name", ""),
                    }
                    for row in list_suppliers(DATABASE_CONFIG)
                ], columns=["供應商編號", "供應商簡稱"]).fillna("").astype(str)
            except Exception as exc:
                st.error(f"❌ 無法從 Turso 載入供應商：{exc}")
                df_supplier = pd.DataFrame(columns=["供應商編號", "供應商簡稱"])
            for col in ["供應商編號", "供應商簡稱"]:
                if col not in df_supplier.columns:
                    df_supplier[col] = ""
            supplier_name_map = df_supplier.set_index("供應商編號")["供應商簡稱"].to_dict()
            supplier_options = df_supplier["供應商編號"].tolist()
    
            col5, col6 = st.columns(2)
            with col5:
                selected_supplier = st.selectbox(
                    "廠商編號",
                    [""] + supplier_options,
                    key="form_supplier_select",
                    format_func=lambda x: f"{x} - {supplier_name_map.get(x,'')}" if x else ""
                )
    
            # ✅ 同步選單值到表單 state
            st.session_state.form_in_stock["廠商編號"] = selected_supplier
            st.session_state.form_in_stock["廠商名稱"] = supplier_name_map.get(selected_supplier, "")
    
            with col6:
                st.session_state.form_in_stock["廠商名稱"] = supplier_name_map.get(selected_supplier, "")
                st.text_input(
                    "廠商名稱",
                    value=st.session_state.form_in_stock["廠商名稱"],
                    disabled=True
                )
    
            # --- 備註欄 ---
            st.session_state.form_in_stock["備註"] = st.text_input(
                "備註", st.session_state.form_in_stock["備註"]
            )
    
            # --- 新增進貨按鈕 ---
            submitted = st.form_submit_button("新增進貨")
    
            if submitted:
                if not st.session_state.form_in_stock["色粉編號"].strip():
                    st.warning("⚠️ 請輸入色粉編號！")
                else:
                    new_row = {
                        "類型": "進貨",
                        "色粉編號": st.session_state.form_in_stock["色粉編號"].strip(),
                        "日期": st.session_state.form_in_stock["日期"].strftime("%Y/%m/%d"),
                        "數量": st.session_state.form_in_stock["數量"],
                        "單位": st.session_state.form_in_stock["單位"],
                        "廠商編號": st.session_state.form_in_stock["廠商編號"].strip(),
                        "廠商名稱": st.session_state.form_in_stock["廠商名稱"].strip(),
                        "備註": st.session_state.form_in_stock["備註"],
                        "_sync_id": uuid.uuid4().hex,
                    }

                    try:
                        create_inventory_movement(DATABASE_CONFIG, new_row)
                    except InventoryError as exc:
                        st.error(f"❌ {exc}")
                        st.stop()
                    invalidate_inventory_caches()
    
                    # 清空表單
                    st.session_state.form_in_stock = {
                        "色粉編號": "",
                        "數量": 0.0,
                        "單位": "g",
                        "日期": datetime.today().date(),
                        "廠商編號": "",
                        "廠商名稱": "",
                        "備註": ""
                    }
    
                    st.success("✅ 進貨紀錄已新增")
                    st.toast(
                        f"進貨成功｜色粉 {new_row['色粉編號']}｜廠商 {new_row['廠商編號']}",
                        icon="✅"
                    )
    
                               
        st.markdown("---")
        if st.button("📥 重新載入庫存資料", key="reload_stock_tab1_bottom", use_container_width=True):
            invalidate_read_cache(DATABASE_CONFIG)
            try:
                latest_stock_df = pd.DataFrame(list_inventory_movements(DATABASE_CONFIG))
                st.session_state.df_stock = latest_stock_df.copy()
                st.toast("已從 Turso 重新載入庫存資料", icon="🔄")
            except Exception as e:
                st.toast(f"重新載入失敗：{e}", icon="❌")
            st.rerun()

    if purchase_orders is not None:
        with order_tab:
            render_order_form(DATABASE_CONFIG, purchase_orders)
        with history_tab:
            render_history(DATABASE_CONFIG, purchase_orders, records)
        with mapping_tab:
            render_code_mapping(DATABASE_CONFIG)

    # ========== Tab 2：進貨查詢 ==========
    with tab2:
              
        # 讀取庫存記錄表
        try:
            df_stock = pd.DataFrame(list_inventory_movements(DATABASE_CONFIG))
        except:
            df_stock = pd.DataFrame(columns=["類型","色粉編號","日期","數量","單位","備註"])
        
        with st.form("purchase_inventory_search", enter_to_submit=True, border=False):
            col1, col2, col3, col4 = st.columns(4)
            search_code = col1.text_input("色粉編號", key="in_search_code")
            search_start = col2.date_input("進貨日期(起)", key="in_search_start")
            search_end = col3.date_input("進貨日期(迄)", key="in_search_end")
            search_supplier = col4.text_input("廠商（編號或名稱）", key="in_search_supplier")

            include_carwash_transfers = st.toggle(
                "包含洗車廠轉入明細",
                value=False,
                key="purchase_search_include_carwash_transfers",
                help="預設只查看新採購品項；開啟後一併顯示由洗車廠出庫轉入的進貨紀錄。",
            )
            submit_purchase_search = st.form_submit_button("查詢進貨")
        
        if submit_purchase_search:
            df_result = df_stock[df_stock["類型"] == "進貨"].copy()

            # 新採購查詢預設排除系統由洗車廠出庫建立的轉入紀錄。
            if not include_carwash_transfers:
                transfer_notes = df_result.get(
                    "備註", pd.Series("", index=df_result.index, dtype=str)
                ).fillna("").astype(str).str.strip()
                df_result = df_result[
                    ~transfer_notes.str.startswith("洗車廠出庫轉入")
                ]
            
            # 1️⃣ 依色粉編號篩選
            if search_code.strip():
                df_result = df_result[df_result["色粉編號"].astype(str).str.contains(search_code.strip(), case=False)]

            # 1️⃣b 依廠商編號或廠商名稱篩選
            if search_supplier.strip():
                supplier_kw = search_supplier.strip()
                if "廠商編號" not in df_result.columns:
                    df_result["廠商編號"] = ""
                if "廠商名稱" not in df_result.columns:
                    df_result["廠商名稱"] = ""
                supplier_mask = (
                    df_result["廠商編號"].astype(str).str.contains(supplier_kw, case=False, na=False) |
                    df_result["廠商名稱"].astype(str).str.contains(supplier_kw, case=False, na=False)
                )
                df_result = df_result[supplier_mask]
            
            # 2️⃣ 日期欄轉換格式
            df_result["日期_dt"] = pd.to_datetime(df_result["日期"], errors="coerce").dt.normalize()
            
            # 3️⃣ 判斷使用者是否真的有選日期
            today = pd.to_datetime("today").normalize()
            search_start_dt = pd.to_datetime(search_start).normalize() if search_start else None
            search_end_dt = pd.to_datetime(search_end).normalize() if search_end else None
            
            use_date_filter = (
                (search_start_dt is not None and search_start_dt != today) or
                (search_end_dt is not None and search_end_dt != today)
            )
            
            if use_date_filter:
                st.write("🔎 使用日期範圍：", search_start_dt, "～", search_end_dt)
                df_result = df_result[
                    (df_result["日期_dt"] >= search_start_dt) &
                    (df_result["日期_dt"] <= search_end_dt)
                ]
            else:
                st.markdown(
                    '<span style="color:gray; font-size:0.8em;">📅 未選日期 → 顯示所有進貨資料</span>',
                    unsafe_allow_html=True
                )
            
            # 4️⃣ 顯示結果
            if not df_result.empty:
                show_cols = {
                    "色粉編號": "色粉編號",
                    "廠商編號": "廠商編號",
                    "廠商名稱": "供應商簡稱",
                    "日期_dt": "日期",
                    "數量": "數量",
                    "單位": "單位",
                    "備註": "備註",
                    "沖銷狀態": "沖銷狀態",
                }
            
                # ✅ 若舊資料沒有廠商編號/廠商名稱欄位，補空值（避免 KeyError）
                if "廠商編號" not in df_result.columns:
                    df_result["廠商編號"] = ""
                if "廠商名稱" not in df_result.columns:
                    df_result["廠商名稱"] = ""
                for lifecycle_col in ("沖銷狀態",):
                    if lifecycle_col not in df_result.columns:
                        df_result[lifecycle_col] = "有效"
            
                df_display = df_result[list(show_cols.keys())].rename(columns=show_cols)
            
                # 🔄 自動轉換單位
                def format_quantity_unit(row):
                    qty = parse_pack_value(row.get("數量", 0))
                    unit_raw = str(row.get("單位", "") or "").strip()
                    unit = unit_raw.lower()
                    if unit == "g" and qty >= 1000:
                        return pd.Series([qty / 1000, "kg"])
                    else:
                        return pd.Series([qty, unit_raw])
            
                df_display[["數量", "單位"]] = df_display.apply(format_quantity_unit, axis=1)
                df_display["日期"] = df_display["日期"].dt.strftime("%Y/%m/%d")
            
                st.dataframe(customer_display.frame(df_display), use_container_width=True, hide_index=True)
            
            else:
                st.info("ℹ️ 沒有符合條件的進貨資料")
    
    # ========== Tab 3：進貨編輯 / 沖銷 ==========
    with tab3:
        try:
            df_stock = pd.DataFrame(list_inventory_movements(DATABASE_CONFIG))
        except Exception:
            df_stock = pd.DataFrame(columns=["類型","色粉編號","日期","數量","單位","廠商編號","廠商名稱","備註"])

        if df_stock.empty or "類型" not in df_stock.columns:
            st.info("目前沒有可編輯的進貨資料")
        else:
            df_in_edit = df_stock[df_stock["類型"].astype(str).str.strip() == "進貨"].copy()
            # 已沖銷紀錄只保留在查詢歷程，不再塞進「編輯／沖銷」下拉選單。
            # 欄位不存在時代表舊資料，仍視為有效進貨以維持相容性。
            if "沖銷狀態" in df_in_edit.columns:
                df_in_edit = df_in_edit[
                    df_in_edit["沖銷狀態"].fillna("").astype(str).str.strip() != "已沖銷"
                ].copy()
            df_in_edit["_sort_date"] = pd.to_datetime(df_in_edit["日期"], errors="coerce")
            df_in_edit = df_in_edit.sort_values(
                by=["_sort_date", "_sync_id"], ascending=[False, False], na_position="last"
            ).drop(columns=["_sort_date"]).reset_index(drop=True)
            if df_in_edit.empty:
                st.info("目前沒有可編輯的進貨資料")
            else:
                df_in_edit["row_no"] = df_in_edit.index + 2
                record_options = df_in_edit.apply(
                    lambda r: (
                        f"列 {r['row_no']}｜{r.get('色粉編號','')}｜{r.get('日期','')}｜"
                        f"{r.get('數量','')} {r.get('單位','')}｜{r.get('沖銷狀態','有效')}"
                    ),
                    axis=1
                ).tolist()
                selected_record = st.selectbox("選擇進貨記錄", [""] + record_options, key="purchase_edit_record")

                if selected_record:
                    selected_idx = record_options.index(selected_record)
                    target_row = df_in_edit.iloc[selected_idx].to_dict()
                    sync_id = str(target_row.get("_sync_id", "")).strip()
                    is_reversed = str(target_row.get("沖銷狀態", "有效")) == "已沖銷"

                    if is_reversed:
                        st.warning(
                            "此筆進貨已沖銷。原始記錄保留供歷史查閱，不能再修改或重複沖銷。"
                        )

                    try:
                        edit_date = pd.to_datetime(target_row.get("日期", ""), errors="coerce").date()
                    except Exception:
                        edit_date = datetime.today().date()
                    if pd.isna(pd.to_datetime(target_row.get("日期", ""), errors="coerce")):
                        edit_date = datetime.today().date()

                    with st.form("purchase_edit_form"):
                        c1, c2, c3, c4 = st.columns(4)
                        edit_powder = c1.text_input("色粉編號", value=str(target_row.get("色粉編號", "")).strip())
                        edit_qty = c2.number_input(
                            "數量", min_value=0.0, value=float(pd.to_numeric(target_row.get("數量", 0), errors="coerce") or 0.0), step=1.0
                        )
                        edit_unit = c3.selectbox(
                            "單位", ["g", "kg"],
                            index=(["g", "kg"].index(str(target_row.get("單位", "g")).strip()) if str(target_row.get("單位", "g")).strip() in ["g", "kg"] else 0)
                        )
                        edit_in_date = c4.date_input("進貨日期", value=edit_date)

                        c5, c6 = st.columns(2)
                        edit_supplier_id = c5.text_input("廠商編號", value=str(target_row.get("廠商編號", "")).strip())
                        edit_supplier_name = c6.text_input("廠商名稱", value=str(target_row.get("廠商名稱", "")).strip())
                        note_col, reason_col = st.columns(2)
                        edit_note = note_col.text_input("備註", value=str(target_row.get("備註", "")))
                        reversal_reason = reason_col.text_input(
                            "沖銷原因（執行沖銷時必填）",
                            placeholder="例如：進貨登錄錯誤、數量輸入錯誤",
                            disabled=is_reversed,
                        )

                        e1, e2 = st.columns(2)
                        submit_edit = e1.form_submit_button("💾 儲存進貨修改", disabled=is_reversed)
                        submit_reverse = e2.form_submit_button("↩️ 沖銷此筆進貨", disabled=is_reversed)

                    if submit_edit:
                        if not edit_powder.strip():
                            st.warning("⚠️ 請輸入色粉編號！")
                        else:
                            update_inventory_movement(DATABASE_CONFIG, sync_id, {
                                "類型": "進貨", "色粉編號": edit_powder.strip(),
                                "日期": edit_in_date.strftime("%Y/%m/%d"), "數量": edit_qty,
                                "單位": edit_unit, "廠商編號": edit_supplier_id.strip(),
                                "廠商名稱": edit_supplier_name.strip(), "備註": edit_note,
                            })
                            invalidate_inventory_caches()
                            st.success("✅ 進貨紀錄已更新")
                            st.toast(f"已更新進貨：{edit_powder.strip()}", icon="💾")
                            st.rerun()

                    if submit_reverse:
                        try:
                            reversal = reverse_inventory_movement(
                                DATABASE_CONFIG, sync_id, reason=reversal_reason
                            )
                        except InventoryError as exc:
                            st.error(f"❌ {exc}")
                        else:
                            invalidate_inventory_caches()
                            st.success("✅ 已建立沖銷記錄；原始進貨記錄仍保留")
                            st.toast(
                                f"已沖銷 {target_row.get('色粉編號', '')} "
                                f"{target_row.get('數量', '')} {target_row.get('單位', '')}",
                                icon="↩️",
                            )
                            st.rerun()

    # ========== Tab 4：供應商管理 ==========
    with tab4:
    
        columns = ["供應商編號", "供應商簡稱", "備註", "生命週期", "停用原因"]
    
        # 安全初始化 form_supplier
        if "form_supplier" not in st.session_state or not isinstance(st.session_state.form_supplier, dict):
            st.session_state.form_supplier = {col: "" for col in columns}
    
        # 初始化其他 session_state
        init_states({
            "edit_supplier_id": None,
        })
    
        # Turso 是供應商正式資料來源；Sheet 由 outbox PUSH 更新。
        try:
            df = pd.DataFrame([
                {
                    "供應商編號": row.get("supplier_id", ""),
                    "供應商簡稱": row.get("name", ""),
                    "備註": row.get("notes", ""),
                    "生命週期": row.get("lifecycle_status", "active"),
                    "停用原因": row.get("delete_reason", ""),
                }
                for row in list_suppliers(DATABASE_CONFIG, include_inactive=True)
            ], columns=columns).fillna("").astype(str)
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入供應商：{exc}")
            st.stop()
        
        for col in columns:
            if col not in df.columns:
                df[col] = ""
    
        # ===== 計算下一個編號 =====
        import re
        
        def get_next_supplier_code(df, prefix="S", width=3):
            if df.empty or "供應商編號" not in df.columns:
                return f"{prefix}{str(1).zfill(width)}", None
        
            nums = []
        
            for code in df["供應商編號"].dropna():
                m = re.match(rf"{prefix}(\d+)", str(code))
                if m:
                    nums.append(int(m.group(1)))
        
            if not nums:
                return f"{prefix}{str(1).zfill(width)}", None
        
            max_num = max(nums)
            current_code = f"{prefix}{str(max_num).zfill(width)}"
            next_code = f"{prefix}{str(max_num + 1).zfill(width)}"
        
            return next_code, current_code
        
    
        next_code, current_code = get_next_supplier_code(df)
    
        supplier_tab_form, supplier_tab_manage = st.tabs(["➕ 新增供應商", "🛠️ 查詢與維護"])

        with supplier_tab_form:
            st.caption("這裡只用於建立新資料；修改、停用與恢復請到「查詢與維護」。")
            if current_code:
                st.info(f"📌 目前已新增到：{current_code}　➡ 建議下一號：{next_code}")
            else:
                st.info(f"📌 尚無供應商資料，建議從：{next_code} 開始")

            with st.form("form_supplier_create"):
                col1, col2, col3, col4 = st.columns([1.1, 1.1, 1.6, 0.9])
                with col1:
                    st.session_state.form_supplier["供應商編號"] = st.text_input(
                        "供應商編號",
                        st.session_state.form_supplier.get("供應商編號", "")
                    )
                with col2:
                    st.session_state.form_supplier["供應商簡稱"] = st.text_input(
                        "供應商簡稱",
                        st.session_state.form_supplier.get("供應商簡稱", "")
                    )
                with col3:
                    st.session_state.form_supplier["備註"] = st.text_input(
                        "備註",
                        st.session_state.form_supplier.get("備註", ""),
                    )
                with col4:
                    st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                    use_next_code = st.form_submit_button("⬇️ 建議號", use_container_width=True)

                submit = st.form_submit_button("💾 儲存")

            if use_next_code:
                st.session_state.form_supplier["供應商編號"] = next_code
                st.rerun()

            if submit:
                new_data = st.session_state.form_supplier.copy()
                if not new_data["供應商編號"].strip():
                    st.warning("⚠️ 請輸入供應商編號！")
                    st.stop()

                data = SupplierInput(
                    supplier_id=new_data["供應商編號"],
                    name=new_data["供應商簡稱"],
                    notes=new_data["備註"],
                )
                try:
                    create_supplier(DATABASE_CONFIG, data)
                    st.session_state["supplier_toast"] = "已新增至 Turso；等待同步至 Sheet"
                except SupplierAlreadyExists as exc:
                    st.warning(f"⚠️ {exc}")
                    st.stop()
                except SupplierError as exc:
                    st.error(f"❌ {exc}")
                    st.stop()
                except Exception as exc:
                    st.error(f"❌ 儲存 Turso 失敗，未建立同步事件：{exc}")
                    st.stop()
                st.session_state.form_supplier = {col: "" for col in columns}
                st.rerun()
    
        supplier_toast = st.session_state.pop("supplier_toast", None)
        if supplier_toast:
            st.toast(supplier_toast, icon="✅")
        
        with supplier_tab_manage:
            st.caption("搜尋後可直接在本頁修改，不需要切回新增頁。供應商編號為永久 ID，不可修改。")
            keyword = st.text_input(
                "搜尋供應商編號或簡稱",
                st.session_state.get("search_supplier_keyword", ""),
                placeholder="留白即顯示全部供應商",
            )
            st.session_state.search_supplier_keyword = keyword.strip()
            df_filtered = df
            if keyword.strip():
                df_filtered = df[
                    df["供應商編號"].str.contains(keyword, case=False, na=False) |
                    df["供應商簡稱"].str.contains(keyword, case=False, na=False)
                ]

            edit_id = st.session_state.get("edit_supplier_id")
            if edit_id:
                edit_rows = df[df["供應商編號"] == str(edit_id)]
                if edit_rows.empty:
                    st.warning("找不到要修改的供應商，請重新選擇。")
                    st.session_state.edit_supplier_id = None
                else:
                    edit_row = edit_rows.iloc[0]
                    st.markdown(f"#### ✏️ 修改 {edit_id} — {edit_row['供應商簡稱']}")
                    with st.form("form_supplier_edit"):
                        edit_col1, edit_col2, edit_col3 = st.columns([1.1, 1.1, 1.6])
                        with edit_col1:
                            st.text_input("供應商編號", value=str(edit_id), disabled=True)
                        with edit_col2:
                            edit_name = st.text_input("供應商簡稱", value=edit_row["供應商簡稱"])
                        with edit_col3:
                            edit_notes = st.text_input("備註", value=edit_row["備註"])
                        save_edit = st.form_submit_button("💾 儲存修改", type="primary")
                        cancel_edit = st.form_submit_button("取消")

                    if cancel_edit:
                        st.session_state.edit_supplier_id = None
                        st.rerun()
                    if save_edit:
                        try:
                            update_supplier(
                                DATABASE_CONFIG,
                                SupplierInput(str(edit_id), edit_name, edit_notes),
                            )
                        except SupplierError as exc:
                            st.error(f"❌ {exc}")
                        except Exception as exc:
                            st.error(f"❌ 儲存 Turso 失敗，未建立同步事件：{exc}")
                        else:
                            st.session_state.edit_supplier_id = None
                            st.session_state["supplier_toast"] = "已更新 Turso；等待同步至 Sheet"
                            st.rerun()

                    st.markdown("---")

            if df_filtered.empty:
                render_empty_state("查無符合的資料")

            if not df_filtered.empty:
                st.dataframe(customer_display.frame(df_filtered[columns]), use_container_width=True, hide_index=True)
                st.markdown("<hr style='margin-top:10px;margin-bottom:10px;'>", unsafe_allow_html=True)
                for i, row in df_filtered.iterrows():
                    c1, c2, c3 = st.columns([3, 1, 1])
                    with c1:
                        st.markdown(
                            f"<div style='font-family:Arial;color:#FFFFFF;'>🔹 {row['供應商編號']}　{row['供應商簡稱']}　"
                            f"({'啟用' if row['生命週期'] == 'active' else '停用'})</div>",
                            unsafe_allow_html=True
                        )
                    with c2:
                        if st.button("✏️ 改", key=f"edit_supplier_{i}"):
                            st.session_state.edit_supplier_id = row["供應商編號"]
                            st.rerun()
                    with c3:
                        active = row["生命週期"] == "active"
                        if st.button("⏸️ 停用" if active else "▶️ 恢復", key=f"toggle_supplier_{i}"):
                            set_supplier_active(DATABASE_CONFIG, row["供應商編號"], active=not active)
                            st.session_state["supplier_toast"] = f"已{'恢復' if not active else '停用'} {row['供應商編號']}"
                            st.rerun()

# ======== 交叉查詢分頁 =========
if "menu" not in st.session_state:
    st.session_state.menu = "查詢區"
# ======== 查詢區分頁（改為 Tab 架構）=========
elif menu == "查詢區":

    # ===== 縮小整個頁面最上方空白 =====
    st.markdown("""
    <style>
    div.block-container {
        padding-top: 5px;
    }
    </style>
    """, unsafe_allow_html=True)
    
    import pandas as pd

    df_recipe = st.session_state.get("df_recipe", pd.DataFrame())
    from utils.production_inventory import active_production_orders
    df_order = active_production_orders(st.session_state.get("df_order", pd.DataFrame()))

    # ===== 標題 =====
    # st.markdown(
    #     '<h1 style="font-size:24px; font-family:Arial; color:#dbd818;">🔍 查詢區</h1>',
    #     unsafe_allow_html=True
    # )

    # ===== Tab 分頁 =====
    tab1, tab2, tab3, tab4 = st.tabs([
        "♻️ 依色粉編號查配方",
        "🧮 色粉用量查詢",
        "🍭 Pantone色號表",
        "🧪 樣品提交表"
    ])

    if st.session_state.get("sample_toast"):
        st.toast(
            st.session_state["sample_toast"].get("msg", "已完成樣品操作"),
            icon=st.session_state["sample_toast"].get("icon", "✅")
        )
        st.session_state.pop("sample_toast", None)

    # ========== Tab 1：依色粉編號查配方 ==========
    with tab1:
    
        # 使用 form 包裹查詢欄位
        with st.form("form_cross_query"):
            cols = st.columns(5)
            input_vals = []
            for i in range(5):
                # 先用本地變數接收輸入，不直接綁定 session_state
                val = cols[i].text_input(f"色粉編號{i+1}", value="", key=f"cross_color_{i}")
                input_vals.append(val.strip())
    
            # Form 提交按鈕
            submit = st.form_submit_button("查詢配方")
    
        # form 提交後再處理
        if submit:
            # 收集非空值
            inputs = [v for v in input_vals if v]
    
            if not inputs:
                st.warning("⚠️ 請至少輸入一個色粉編號")
            else:
                # 篩選符合的配方
                mask = df_recipe.apply(
                    lambda row: all(
                        inp in row[[f"色粉編號{i}" for i in range(1, 9)]].astype(str).tolist() 
                        for inp in inputs
                    ),
                    axis=1
                )
                matched = df_recipe[mask].copy()
    
                if matched.empty:
                    st.warning("⚠️ 找不到符合的配方")
                    st.toast("查詢完成：沒有符合的配方", icon="⚠️")
                else:
                    results = []
                    for _, recipe in matched.iterrows():
                        # 找最近的生產日期
                        orders = df_order[df_order["配方編號"].astype(str) == str(recipe["配方編號"])]
                        last_date = pd.NaT
                        if not orders.empty and "生產日期" in orders.columns:
                            orders["生產日期"] = pd.to_datetime(orders["生產日期"], errors="coerce")
                            last_date = orders["生產日期"].max()
    
                        # 色粉組成
                        powders = [
                            str(recipe[f"色粉編號{i}"]).strip()
                            for i in range(1, 9)
                            if str(recipe[f"色粉編號{i}"]).strip()
                        ]
                        powder_str = "、".join(powders)
    
                        results.append({
                            "最後生產時間": last_date,
                            "配方編號": recipe["配方編號"],
                            "顏色": recipe["顏色"],
                            "客戶名稱": recipe["客戶名稱"],
                            "色粉組成": powder_str
                        })
    
                    df_result = pd.DataFrame(results)
    
                    if not df_result.empty:
                        # 按最後生產時間排序（由近到遠）
                        df_result = df_result.sort_values(by="最後生產時間", ascending=False)
    
                        # 格式化最後生產時間（避免 NaT 顯示成 NaT）
                        df_result["最後生產時間"] = df_result["最後生產時間"].apply(
                            lambda x: x.strftime("%Y-%m-%d") if pd.notnull(x) else ""
                        )
    
                        st.dataframe(customer_display.frame(df_result), use_container_width=True)
                        st.toast(f"查詢完成：找到 {len(df_result)} 筆配方", icon="✅")

    # ========== Tab 2：色粉用量查詢 ==========
    with tab2:
    
        with st.form("form_powder_usage"):
            st.markdown("**🔍 色粉用量查詢**")
    
            # 四個色粉編號輸入框
            cols = st.columns(4)
            powder_inputs = []
            for i in range(4):
                val = cols[i].text_input(f"色粉編號{i+1}", key=f"usage_color_{i}")
                if val.strip():
                    powder_inputs.append(val.strip())
    
            # 日期區間選擇
            col1, col2 = st.columns(2)
            start_date = col1.date_input("開始日期", key="usage_start_date")
            end_date = col2.date_input("結束日期", key="usage_end_date")
    
            # 提交按鈕
            submit = st.form_submit_button("查詢用量")
    
        if submit and not powder_inputs:
            st.warning("⚠️ 請至少輸入一個色粉編號")
            st.toast("請先輸入色粉編號再查詢", icon="⚠️")

        if submit and powder_inputs:
            results = []
            from utils.production_inventory import active_production_orders
            df_order_local = active_production_orders(st.session_state.get("df_order", pd.DataFrame()))
            df_recipe_local = st.session_state.get("df_recipe", pd.DataFrame()).copy()
    
            # 確保欄位存在，避免 KeyError
            powder_cols = [f"色粉編號{i}" for i in range(1, 9)]
            for c in powder_cols + ["配方編號", "配方類別", "原始配方", "配方名稱", "顏色", "客戶名稱"]:
                if c not in df_recipe_local.columns:
                    df_recipe_local[c] = ""
    
            if "生產日期" in df_order_local.columns:
                df_order_local["生產日期"] = pd.to_datetime(df_order_local["生產日期"], errors="coerce")
            else:
                df_order_local["生產日期"] = pd.NaT
    
            def format_usage(val):
                if val >= 1000:
                    kg = val / 1000
                    return f"{int(kg) if kg == int(kg) else round(kg,2)} kg"
                else:
                    return f"{int(val) if val == int(val) else round(val,2)} g"
    
            def recipe_display_name(rec: dict) -> str:
                name = str(rec.get("配方名稱", "")).strip()
                if name:
                    return name
                rid = str(rec.get("配方編號", "")).strip()
                color = str(rec.get("顏色", "")).strip()
                cust = str(rec.get("客戶名稱", "")).strip()
                if color or cust:
                    parts = [p for p in [color, cust] if p]
                    return f"{rid} ({' / '.join(parts)})"
                return rid
    
            # ---- 以下原本計算邏輯照舊 ----
            for powder_id in powder_inputs:
                powder_kw = powder_id.strip().lower()
                total_usage_g = 0.0
                monthly_usage = {}
    
                # 1) 先從配方管理找出「候選配方」
                if not df_recipe_local.empty:
                    mask = df_recipe_local[powder_cols].astype(str).apply(
                        lambda row: any(powder_kw in str(v).strip().lower() for v in row.values),
                        axis=1
                    )
                    recipe_candidates = df_recipe_local[mask].copy()
                    candidate_ids = set(recipe_candidates["配方編號"].astype(str).tolist())
                else:
                    recipe_candidates = pd.DataFrame()
                    candidate_ids = set()
    
                # 2) 過濾生產單日期區間
                start_dt = pd.to_datetime(start_date)
                end_dt = pd.to_datetime(end_date) + pd.Timedelta(days=1)
                orders_in_range = df_order_local[
                    (df_order_local["生產日期"].notna()) &
                    (df_order_local["生產日期"] >= start_dt) &
                    (df_order_local["生產日期"] < end_dt)
                ]
    
                # 3) 計算用量
                for _, order in orders_in_range.iterrows():
                    order_recipe_id = str(order.get("配方編號", "")).strip()
                    if not order_recipe_id:
                        continue
    
                    recipe_rows = []
                    main_df = df_recipe_local[df_recipe_local["配方編號"].astype(str) == order_recipe_id]
                    if not main_df.empty:
                        recipe_rows.append(main_df.iloc[0].to_dict())
                    add_df = df_recipe_local[
                        (df_recipe_local["配方類別"] == "附加配方") &
                        (df_recipe_local["原始配方"].astype(str) == order_recipe_id)
                    ]
                    if not add_df.empty:
                        recipe_rows.extend(add_df.to_dict("records"))
    
                    order_total_for_powder = 0.0
                    sources_main = set()
                    sources_add = set()
    
                    packs_total = calc_packs_total_kg(order)
    
                    if packs_total <= 0: continue
    
                    for rec in recipe_rows:
                        rec_id = str(rec.get("配方編號", "")).strip()
        
                        # ── 合計類別命中 ──
                        rec_total_type = str(rec.get("合計類別", "")).strip()
                        if rec_total_type.upper() == powder_kw.upper():
                            try:
                                net_weight = float(rec.get("淨重", 0) or 0)
                            except Exception:
                                net_weight = 0.0
                            powder_sum = sum(
                                float(rec.get(f"色粉重量{i}", 0) or 0)
                                for i in range(1, 9)
                            )
                            remainder = net_weight - powder_sum
                            if remainder > 0:
                                contrib = remainder * packs_total
                                order_total_for_powder += contrib
                                disp_name = recipe_display_name(rec)
                                sources_main.add(disp_name)
                            continue  # 已處理，跳過下方一般色粉邏輯
        
                        if rec_id not in candidate_ids: continue
    
                        pvals = [str(rec.get(f"色粉編號{i}", "")).strip() for i in range(1, 9)]
                        match_indexes = [
                            i for i, pval in enumerate(pvals, start=1)
                            if powder_kw in pval.lower()
                        ]
                        if not match_indexes:
                            continue

                        contrib = 0.0
                        for idx in match_indexes:
                            try:
                                powder_weight = float(rec.get(f"色粉重量{idx}", 0) or 0)
                            except Exception:
                                powder_weight = 0.0
                            if powder_weight > 0:
                                contrib += powder_weight * packs_total
                        if contrib <= 0:
                            continue

                        order_total_for_powder += contrib
                        disp_name = recipe_display_name(rec)
                        if str(rec.get("配方類別", "")).strip() == "附加配方":
                            sources_add.add(disp_name)
                        else:
                            sources_main.add(disp_name)
    
                    if order_total_for_powder <= 0: continue
    
                    od = order["生產日期"]
                    if pd.isna(od): continue
                    month_key = od.strftime("%Y/%m")
                    if month_key not in monthly_usage:
                        monthly_usage[month_key] = {"usage": 0.0, "main_recipes": set(), "additional_recipes": set()}
    
                    monthly_usage[month_key]["usage"] += order_total_for_powder
                    monthly_usage[month_key]["main_recipes"].update(sources_main)
                    monthly_usage[month_key]["additional_recipes"].update(sources_add)
                    total_usage_g += order_total_for_powder
    
                # 4) 輸出每月用量 & 總用量
                months_sorted = sorted(monthly_usage.keys())
                for month in months_sorted:
                    data = monthly_usage[month]
                    usage_g = data["usage"]
                    if usage_g <= 0: continue
                    per = pd.Period(month, freq="M")
                    month_start = per.start_time.date()
                    month_end = per.end_time.date()
                    disp_start = max(start_date, month_start)
                    disp_end = min(end_date, month_end)
                    date_disp = month if (disp_start == month_start and disp_end == month_end) else f"{disp_start.strftime('%Y/%m/%d')}~{disp_end.strftime('%m/%d')}"
                    usage_disp = format_usage(usage_g)
                    main_src = ", ".join(sorted(data["main_recipes"])) if data["main_recipes"] else ""
                    add_src  = ", ".join(sorted(data["additional_recipes"])) if data["additional_recipes"] else ""
                    results.append({
                        "色粉編號": powder_id,
                        "來源區間": date_disp,
                        "月用量": usage_disp,
                        "主配方來源": main_src,
                        "附加配方來源": add_src
                    })
    
                total_disp = format_usage(total_usage_g)
                results.append({
                    "色粉編號": powder_id,
                    "來源區間": "總用量",
                    "月用量": total_disp,
                    "主配方來源": "",
                    "附加配方來源": ""
                })
    
            df_usage = pd.DataFrame(results)
    
            def highlight_total_row(s):
                return [
                    'font-weight: bold; background-color: #333333; color: white' if s.name in df_usage.index and df_usage.loc[s.name, "來源區間"] == "總用量" and col in ["色粉編號", "來源區間", "月用量"] else ''
                    for col in s.index
                ]
    
            styled = df_usage.style.apply(highlight_total_row, axis=1)
            st.dataframe(customer_display.frame(styled), use_container_width=True, hide_index=True)
    
    # ========== Tab 3：Pantone色號表 ==========
    with tab3:
    
        # Turso 是 Pantone 對照表正式資料來源；Sheet 由 outbox 同步。
        df_pantone = pd.DataFrame([{
            "Pantone色號": item.get("pantone_code", ""), "配方編號": item.get("formula_id", ""),
            "客戶名稱": item.get("customer_name", ""), "料號": item.get("material_no", ""),
        } for item in list_pantone_records(DATABASE_CONFIG)],
            columns=["Pantone色號", "配方編號", "客戶名稱", "料號"])
    
        pantone_tab_add, pantone_tab_search = st.tabs(["☑️ 新增記錄", "🔍 查詢 Pantone 色號"])

        if st.session_state.get("pantone_tab_toast"):
            st.toast(
                st.session_state["pantone_tab_toast"].get("msg", ""),
                icon=st.session_state["pantone_tab_toast"].get("icon", "✅"),
            )
            st.session_state.pop("pantone_tab_toast", None)

        with pantone_tab_add:
            with st.form("add_pantone_tab"):
                col1, col2, col3, col4 = st.columns([1, 1, 1, 1])
                with col1:
                    pantone_code = st.text_input("Pantone 色號", key="pantone_code_tab")
                with col2:
                    formula_id = st.text_input("配方編號", key="formula_id_tab")
                with col3:
                    customer = st.text_input("客戶名稱", key="customer_tab")
                with col4:
                    material_no = st.text_input("料號", key="material_no_tab")

                submitted = st.form_submit_button("➕ 新增")

                if submitted:
                    if not pantone_code or not formula_id:
                        st.error("❌ Pantone 色號與配方編號必填")
                    else:
                        if formula_id in df_recipe["配方編號"].astype(str).values:
                            st.warning(f"⚠️ 配方編號 {formula_id} 已存在於『配方管理』，不新增")
                        elif formula_id in df_pantone["配方編號"].astype(str).values:
                            st.error(f"❌ 配方編號 {formula_id} 已經在 Pantone 色號表裡")
                        else:
                            try:
                                create_pantone_record(
                                    DATABASE_CONFIG, formula_id=formula_id, pantone_code=pantone_code,
                                    customer_name=customer, material_no=material_no,
                                )
                            except PantoneError as exc:
                                st.error(str(exc))
                                st.stop()
                            st.session_state["pantone_tab_toast"] = {
                                "msg": f"已新增：Pantone {pantone_code}（配方編號 {formula_id}）",
                                "icon": "✅",
                            }
                            st.rerun()
    
        # ====== 統一顯示 Pantone 色號表函式 ======
        def show_pantone_table(df, title="Pantone 色號表"):
            if title:
                st.subheader(title)
            if df is None or not isinstance(df, pd.DataFrame) or df.empty:
                st.info("⚠️ 目前沒有資料")
                return
            df_reset = pd.DataFrame(df).reset_index(drop=True).astype(str)
            st.table(customer_display.frame(df_reset))
    
        with pantone_tab_search:
            c1, c2 = st.columns([2, 1])
            with c1:
                search_code = st.text_input("輸入 Pantone 色號", key="search_pantone_tab")
            with c2:
                search_mode = st.selectbox(
                    "搜尋模式", ["部分匹配", "精準匹配"],
                    key="pantone_search_mode", label_visibility="collapsed",
                )

            if search_code:
                if search_mode == "精準匹配":
                    df_result_pantone = df_pantone[df_pantone["Pantone色號"].str.strip().str.lower() == search_code.strip().lower()]
                else:
                    df_result_pantone = df_pantone[df_pantone["Pantone色號"].str.contains(search_code, case=False, na=False)]

                if not df_recipe.empty and "Pantone色號" in df_recipe.columns:
                    if search_mode == "精準匹配":
                        df_result_recipe = df_recipe[df_recipe["Pantone色號"].str.strip().str.lower() == search_code.strip().lower()]
                    else:
                        df_result_recipe = df_recipe[df_recipe["Pantone色號"].str.contains(search_code, case=False, na=False)]
                else:
                    df_result_recipe = pd.DataFrame()

                if df_result_pantone.empty and df_result_recipe.empty:
                    render_empty_state("查無符合的 Pantone 色號資料")
                else:
                    if not df_result_pantone.empty:
                        st.markdown(
                            '<div style="font-size:14px; font-family:Arial; color:#f0efa2; line-height:1.2; margin:2px 0; font-weight:bold;">📋 Pantone 對照表</div>',
                            unsafe_allow_html=True
                        )
                        show_pantone_table(df_result_pantone, title="")

                    if not df_result_recipe.empty:
                        st.markdown('<div style="margin-top:10px;"></div>', unsafe_allow_html=True)
                        st.markdown(
                            '<div style="font-size:14px; font-family:Arial; color:#f0efa2; line-height:1.2; margin:2px 0; font-weight:bold;">📋 配方管理</div>',
                            unsafe_allow_html=True
                        )
                        st.dataframe(
                            customer_display.frame(df_result_recipe[["配方編號", "顏色", "客戶名稱", "Pantone色號", "配方類別", "狀態"]].reset_index(drop=True)),
                            use_container_width=True,
                        )

        st.markdown("<div style='margin-top:10px;'></div>", unsafe_allow_html=True)
        show_pantone_backfill_reference(df_pantone)
                    
    # ========== Tab 4：樣品記錄表 ==========
    from datetime import datetime, date
    
    # --- 日期安全轉換 ---
    def safe_date(v):
        try:
            if v in ["", None]:
                return datetime.today().date()
            if isinstance(v, pd.Timestamp):
                return v.date()
            if isinstance(v, datetime):
                return v.date()
            if isinstance(v, date):
                return v
            return pd.to_datetime(v).date()
        except:
            return datetime.today().date()
    
    with tab4:
    
        # Turso 是樣品記錄正式資料來源；Sheet 由 outbox 同步。
        df_sample = pd.DataFrame([{
            "日期": item.get("sample_date", ""), "客戶名稱": item.get("customer_name", ""),
            "樣品編號": item.get("sample_id", ""), "樣品名稱": item.get("sample_name", ""),
            "樣品數量": item.get("quantity", ""),
        } for item in list_sample_records(DATABASE_CONFIG)],
            columns=["日期", "客戶名稱", "樣品編號", "樣品名稱", "樣品數量"])
    
        # ===== session_state 初始化 =====
        if "form_sample" not in st.session_state:
            st.session_state.form_sample = {
                "日期": "",
                "客戶名稱": "",
                "樣品編號": "",
                "樣品名稱": "",
                "樣品數量": ""
            }
    
        # 初始化其他 session_state
        init_states({
            "edit_sample_index": None,
            "delete_sample_index": None,
            "show_delete_sample_confirm": False,
            "sample_search_triggered": False,
            "sample_filtered_df": pd.DataFrame(),
            "selected_sample_index": None
        })
    
        sample_subtab_form, sample_subtab_search = st.tabs(["☑️ 新增 / 修改", "🔍 搜尋 / 刪除"])

        # ============================================================
        # 新增 / 修改 / 刪除 樣品（安全版）
        # ============================================================
        with sample_subtab_form:
            st.markdown(
                "<span style='color:#f1f5f2; font-weight:bold;'>☑️ 新增 / 修改 / 刪除 樣品</span>",
                unsafe_allow_html=True
            )
        
            # ===== 狀態初始化 =====
            if "sample_mode" not in st.session_state:
                st.session_state.sample_mode = "add"  # add / edit
            if "edit_sample_index" not in st.session_state:
                st.session_state.edit_sample_index = None
            if "form_sample" not in st.session_state:
                st.session_state.form_sample = {}
            if "last_selected_sample" not in st.session_state:
                st.session_state.last_selected_sample = None
            if "show_delete_sample_confirm" not in st.session_state:
                st.session_state.show_delete_sample_confirm = False
            if "delete_sample_index" not in st.session_state:
                st.session_state.delete_sample_index = None
        
        # ============================================================
        # 表單
        # ============================================================
            with st.form("form_sample_tab4"):
        
                c1, c2, c3 = st.columns(3)
        
                with c1:
                    sample_date = st.date_input(
                        "日期",
                        value=safe_date(st.session_state.form_sample.get("日期")),
                        key="form_sample_date"
                    )
        
                with c2:
                    sample_customer = st.text_input(
                        "客戶名稱",
                        value=st.session_state.form_sample.get("客戶名稱", ""),
                        key="form_sample_customer"
                    )
        
                with c3:
                    sample_code = st.text_input(
                        "樣品編號",
                        value=st.session_state.form_sample.get("樣品編號", ""),
                        key="form_sample_code",
                        disabled=st.session_state.sample_mode == "edit",
                    )
        
                c4, c5 = st.columns(2)
        
                with c4:
                    sample_name = st.text_input(
                        "樣品名稱",
                        value=st.session_state.form_sample.get("樣品名稱", ""),
                        key="form_sample_name"
                    )
        
                with c5:
                    sample_qty = st.text_input(
                        "樣品數量(g)",
                        value=st.session_state.form_sample.get("樣品數量", ""),
                        key="form_sample_qty"
                    )
        
                submit = st.form_submit_button(
                    "💾 儲存修改" if st.session_state.sample_mode == "edit" else "➕ 新增樣品"
                )
        
        # ============================================================
        # 儲存處理
        # ============================================================
            if submit:
                data = {
                    "日期": sample_date,
                    "客戶名稱": sample_customer.strip(),
                    "樣品編號": sample_code.strip(),
                    "樣品名稱": sample_name.strip(),
                    "樣品數量": sample_qty.strip()
                }
        
                if not data["樣品編號"]:
                    st.warning("⚠️ 請輸入樣品編號")
                else:
                    try:
                        save_sample_record(DATABASE_CONFIG, data, create=st.session_state.sample_mode != "edit")
                    except SampleError as exc:
                        st.error(str(exc)); st.stop()
                    st.session_state["sample_toast"] = {
                        "msg": f"樣品 {data['樣品編號']} {'已更新' if st.session_state.sample_mode == 'edit' else '新增完成'}",
                        "icon": "✏️" if st.session_state.sample_mode == "edit" else "🎉",
                    }
        
                    # ===== 重置狀態 =====
                    st.session_state.sample_mode = "add"
                    st.session_state.edit_sample_index = None
                    st.session_state.form_sample = {}
                    st.session_state.last_selected_sample = None
        
                    st.rerun()
        
        # ============================================================
        # 搜尋區 + 修改/刪除分頁
        # ============================================================
        with sample_subtab_search:
            st.markdown('<span style="color:#f1f5f2; font-weight:bold;">🔍 樣品記錄搜尋</span>', unsafe_allow_html=True)

            if "sample_search_code" not in st.session_state:
                st.session_state.sample_search_code = ""
            if "sample_search_customer" not in st.session_state:
                st.session_state.sample_search_customer = ""
            if "sample_search_start" not in st.session_state:
                st.session_state.sample_search_start = None
            if "sample_search_end" not in st.session_state:
                st.session_state.sample_search_end = None
    
            def filter_sample_records(df_raw, code_kw, customer_kw, start_dt, end_dt):
                df_f = df_raw.copy()
    
                if code_kw.strip():
                    df_f = df_f[df_f["樣品編號"].astype(str).str.contains(code_kw.strip(), na=False)]
    
                if customer_kw.strip():
                    df_f = df_f[df_f["客戶名稱"].astype(str).str.contains(customer_kw.strip(), na=False)]
    
                if start_dt is not None:
                    df_f = df_f[pd.to_datetime(df_f["日期"], errors="coerce") >= pd.to_datetime(start_dt)]
    
                if end_dt is not None:
                    df_f = df_f[pd.to_datetime(df_f["日期"], errors="coerce") <= pd.to_datetime(end_dt)]
    
                return df_f.reset_index(drop=False)
    
            with st.form("sample_search_form"):
                s1, s2, s3, s4 = st.columns(4)
                with s1:
                    search_code = st.text_input("樣品編號", value=st.session_state.sample_search_code)
                with s2:
                    search_customer = st.text_input("客戶名稱", value=st.session_state.sample_search_customer)
                with s3:
                    search_start = st.date_input("供樣日期（起）", value=st.session_state.sample_search_start)
                with s4:
                    search_end = st.date_input("供樣日期（迄）", value=st.session_state.sample_search_end)
    
                do_search = st.form_submit_button("🔍 搜尋")
    
            if do_search:
                st.session_state.sample_search_code = search_code
                st.session_state.sample_search_customer = search_customer
                st.session_state.sample_search_start = search_start
                st.session_state.sample_search_end = search_end
                st.session_state.sample_filtered_df = filter_sample_records(
                    df_sample,
                    search_code,
                    search_customer,
                    search_start,
                    search_end,
                )
                st.session_state.sample_search_triggered = True
                st.toast("樣品記錄查詢完成", icon="🔎")
    
            if st.session_state.get("sample_search_triggered", False):
                no_condition_input = (
                    not str(st.session_state.get("sample_search_code", "")).strip()
                    and not str(st.session_state.get("sample_search_customer", "")).strip()
                    and st.session_state.get("sample_search_start") is None
                    and st.session_state.get("sample_search_end") is None
                )
                if no_condition_input:
                    st.session_state.sample_filtered_df = df_sample.reset_index(drop=False)
    
                df_show = st.session_state.sample_filtered_df.copy()
                st.caption(f"目前顯示 {len(df_show)} 筆樣品記錄")
    
                if df_show.empty:
                    render_empty_state("查無資料")
                else:
                    st.dataframe(
                        customer_display.frame(df_show[["日期", "客戶名稱", "樣品編號", "樣品名稱", "樣品數量"]].reset_index(drop=True)),
                        use_container_width=True
                    )
    
                    options = [
                        f"{row['日期']}｜{row['樣品編號']}｜{row['樣品名稱']}"
                        for _, row in df_show.iterrows()
                    ]
    
                    edit_tab, delete_tab = st.tabs(["✏️ 修改", "🗑️ 刪除"])
    
                    with edit_tab:
                        selected_edit = st.selectbox(
                            "選擇要修改的樣品",
                            [""] + options,
                            index=0,
                            key="select_sample_for_edit_tab4",
                        )
                        if st.button("載入到上方表單", key="load_sample_to_form_tab4"):
                            if not selected_edit:
                                st.warning("⚠️ 請先選擇要修改的樣品")
                            else:
                                idx = options.index(selected_edit)
                                real_index = int(df_show.iloc[idx]["index"])
                                st.session_state.sample_mode = "edit"
                                st.session_state.edit_sample_index = real_index
                                st.session_state.form_sample = df_sample.loc[real_index].to_dict()
                                st.session_state["sample_toast"] = {
                                    "msg": "已載入資料，請到上方表單修改後按「💾 儲存修改」",
                                    "icon": "✅"
                                }
                                st.rerun()
    
                    with delete_tab:
                        selected_delete = st.selectbox(
                            "選擇要刪除的樣品",
                            [""] + options,
                            index=0,
                            key="select_sample_for_delete_tab4",
                        )
                        if st.button("🗑️ 刪除選取樣品", key="delete_selected_sample_tab4"):
                            if not selected_delete:
                                st.warning("⚠️ 請先選擇要刪除的樣品")
                            else:
                                idx = options.index(selected_delete)
                                real_index = int(df_show.iloc[idx]["index"])
                                row = df_sample.loc[real_index]
                                try:
                                    archive_sample_record(DATABASE_CONFIG, row["樣品編號"], reason="使用者從樣品記錄停用")
                                except SampleError as exc:
                                    st.error(str(exc)); st.stop()
                                st.session_state.sample_filtered_df = pd.DataFrame()
                                st.session_state.sample_mode = "add"
                                st.session_state.edit_sample_index = None
                                st.session_state.form_sample = {}
                                st.session_state["sample_toast"] = {"msg": f"已刪除樣品 {row['樣品編號']}", "icon": "🗑️"}
                                st.rerun()
            else:
                st.caption("請先設定條件後按「🔍 搜尋」；若條件留白再按搜尋，會顯示全部樣品記錄。")
                        
# ======== 庫存區分頁 =========
elif menu == "庫存區":

    st.markdown("""
    <style>
    div.block-container { padding-top: 5px; }
    </style>
    """, unsafe_allow_html=True)

    import pandas as pd
    from datetime import datetime, date
    import streamlit as st

    inventory_view = st.radio(
        "庫存功能", tuple(INVENTORY_VIEWS), format_func=INVENTORY_VIEWS.__getitem__,
        horizontal=True, key=INVENTORY_VIEW_KEY, label_visibility="collapsed",
    )
    st.caption("分頁對照：📦 初始庫存設定｜📊 庫存查詢｜📋 庫存盤點分析｜🏆 色粉用量排行榜｜🧮 色粉用量查詢｜🧴 色母庫存查詢｜👤 個別客戶庫存")

    df_recipe = st.session_state.get("df_recipe", pd.DataFrame())

    # 「排行」與「用量」也必須能在直接進入庫存區時使用，而不是等使用者先造訪
    # 配方管理或生產單管理後才取得資料。
    if inventory_view in RECIPE_VIEWS and "df_recipe" not in st.session_state:
        try:
            df_recipe = pd.DataFrame(list_recipes(DATABASE_CONFIG)).fillna("")
            st.session_state.df_recipe = df_recipe
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入配方資料：{exc}")

    if inventory_view in ORDER_VIEWS:
        # Refresh lifecycle state even when this session already holds an order frame.
        from utils.production_inventory import prepare_inventory_orders
        try:
            inventory_orders = pd.DataFrame(
                list_production_orders(
                    DATABASE_CONFIG, include_cancelled=True,
                    include_recipe_snapshot=inventory_view in ("query", "audit"),
                    include_inventory_evidence=inventory_view in ("query", "audit"),
                )
            ).fillna("")
            st.session_state.df_order = inventory_orders
            df_order = prepare_inventory_orders(st.session_state, inventory_orders)
        except Exception:
            st.error("無法更新生產單狀態，暫停庫存計算；請稍後重新查詢。")
            st.stop()

    if inventory_view == "master":
        # 庫存區可以從側邊欄直接進入，不能假設使用者曾先開啟「配方管理」。
        # 色粉／色母主檔的正式來源已是 Turso，因此在此頁自行載入並更新 session
        # 快取，避免仍依賴「配方管理」頁面才會建立的 df_color。
        try:
            color_powder_records = list_color_powders(DATABASE_CONFIG)
            df_color = pd.DataFrame([
                {
                    "色粉編號": row.get("colorpowder_id", ""),
                    "國際色號": row.get("international_code", ""),
                    "名稱": row.get("name", ""),
                    "色粉類別": row.get("category", ""),
                    "包裝": row.get("package", ""),
                    "備註": row.get("notes", ""),
                }
                for row in color_powder_records
            ], columns=["色粉編號", "國際色號", "名稱", "色粉類別", "包裝", "備註"]).fillna("")
            st.session_state.df_color = df_color.astype(str)
        except Exception as exc:
            st.error(f"❌ 無法從 Turso 載入色粉管理資料：{exc}")
            # 保留已成功載入過的快取，讓短暫連線異常不會清空整個庫存頁。
            if "df_color" not in st.session_state:
                st.session_state.df_color = pd.DataFrame(
                    columns=["色粉編號", "國際色號", "名稱", "色粉類別", "包裝", "備註"]
                )

    if inventory_view in MOVEMENT_VIEWS:
        st.session_state.pop("stock_need_reload", None)
        try:
            records = list_inventory_movements(DATABASE_CONFIG)
            df_stock = pd.DataFrame(records) if records else pd.DataFrame(
                columns=["類型", "色粉編號", "日期", "數量", "單位", "備註"]
            )
        except Exception:
            df_stock = pd.DataFrame(columns=["類型", "色粉編號", "日期", "數量", "單位", "備註"])

        st.session_state.df_stock = df_stock

    # ================================================================
    # 工具函式（不變，僅集中定義一次）
    # ================================================================
    def to_grams(qty, unit):
        try:
            q = float(qty or 0)
        except Exception:
            q = 0.0
        return q * 1000 if str(unit).lower() == "kg" else q

    def format_usage(val_g):
        try:
            val = float(val_g or 0)
        except Exception:
            val = 0.0
        def _trim_num(num):
            return f"{num:.2f}".rstrip("0").rstrip(".")

        if abs(val) >= 1000:
            return f"{_trim_num(val / 1000)} kg"
        return f"{_trim_num(val)} g"

    def calc_usage_for_stock(powder_id, df_order, df_recipe, start_dt, end_dt):
        """計算指定色粉在 (start_dt, end_dt] 區間的生產用量（g）
        
        修正：除了搜尋色粉編號欄位外，也處理「合計類別」== powder_id 的情況
        合計類別用量 = (淨重 - 所有色粉重量合計) × 包裝總量
        """
        total_usage_g = 0.0
        from utils.production_inventory import active_production_orders
        df_order_local = active_production_orders(df_order)

        def normalize_recipe_id(raw_val):
            return fix_leading_zero(clean_powder_id(str(raw_val or "")))
    
        if "生產時間" not in df_order_local.columns:
            return 0.0
    
        df_order_local["生產時間"] = pd.to_datetime(df_order_local["生產時間"], errors="coerce")
    
        powder_cols = [f"色粉編號{i}" for i in range(1, 9)]
        powder_weight_cols = [f"色粉重量{i}" for i in range(1, 9)]
    
        for c in powder_cols + powder_weight_cols:
            if c not in df_order_local.columns:
                df_order_local[c] = ""
    
        candidate_ids = set()
        candidate_total_ids = set()  # 合計類別為 powder_id 的配方
    
        if not df_recipe.empty:
            recipe_df_copy = df_recipe.copy()
            for c in powder_cols:
                if c not in recipe_df_copy.columns:
                    recipe_df_copy[c] = ""
    
            # 一般色粉欄位搜尋
            mask = recipe_df_copy[powder_cols].astype(str).apply(
                lambda row: powder_id in [s.strip() for s in row.values], axis=1
            )
            candidate_ids = set(
                recipe_df_copy[mask]["配方編號"].map(normalize_recipe_id).tolist()
            )
    
            # 合計類別搜尋（LA/T9/料 等）
            if "合計類別" in recipe_df_copy.columns and "淨重" in recipe_df_copy.columns:
                mask_total = recipe_df_copy["合計類別"].astype(str).str.strip().str.upper() == powder_id.upper()
                candidate_total_ids = set(
                    recipe_df_copy[mask_total]["配方編號"].map(normalize_recipe_id).tolist()
                )
    
        s_dt = pd.to_datetime(start_dt, errors="coerce")
        e_dt = pd.to_datetime(end_dt,   errors="coerce")
    
        orders_in_range = df_order_local[
            df_order_local["生產時間"].notna() &
            (df_order_local["生產時間"] > s_dt) &
            (df_order_local["生產時間"] <= e_dt)
        ]
        if not candidate_ids and not candidate_total_ids:
            if "_inventory_consumption" not in orders_in_range:
                return 0.0
            orders_in_range = orders_in_range[orders_in_range["_inventory_consumption"].notna()]
    
        # 先建一次「主配方 + 附加配方」查找表，避免每筆訂單都重複篩選 DataFrame
        recipe_rows_map = {}
        if not df_recipe.empty and "配方編號" in df_recipe.columns:
            recipe_df_local = df_recipe.copy()
            recipe_df_local["_rid_norm"] = recipe_df_local["配方編號"].map(normalize_recipe_id)

            add_by_base = {}
            if "配方類別" in recipe_df_local.columns and "原始配方" in recipe_df_local.columns:
                add_df = recipe_df_local[
                    recipe_df_local["配方類別"].astype(str).str.strip() == "附加配方"
                ].copy()
                if not add_df.empty:
                    add_df["_base_norm"] = add_df["原始配方"].map(normalize_recipe_id)
                    for base_id, grp in add_df.groupby("_base_norm", dropna=False):
                        add_by_base[base_id] = grp.to_dict("records")

            for rid, grp in recipe_df_local.groupby("_rid_norm", dropna=False):
                if not rid:
                    continue
                rows = [grp.iloc[0].to_dict()]
                rows.extend(add_by_base.get(rid, []))
                recipe_rows_map[rid] = rows

        for _, order in orders_in_range.iterrows():
            recorded = order.get("_inventory_consumption")
            if isinstance(recorded, dict):
                total_usage_g += recorded["pigments"].get(powder_id, 0.0)
                total_usage_g += recorded["categories"].get(powder_id.upper(), 0.0)
                continue

            packs_total_kg = calc_packs_total_kg(order)

            if packs_total_kg <= 0:
                continue

            order_recipe_id = normalize_recipe_id(order.get("配方編號", ""))
            if not order_recipe_id:
                continue

            recipe_rows = recipe_rows_map.get(order_recipe_id, [])

            for rec in recipe_rows:
                rec_id = normalize_recipe_id(rec.get("配方編號", ""))
    
                # ── 一般色粉欄位命中 ──
                if rec_id in candidate_ids:
                    pvals = [str(rec.get(f"色粉編號{i}", "")).strip() for i in range(1, 9)]
                    if powder_id in pvals:
                        idx = pvals.index(powder_id) + 1
                        try:
                            pw = float(rec.get(f"色粉重量{idx}", 0) or 0)
                        except Exception:
                            pw = 0.0
                        if pw > 0:
                            total_usage_g += pw * packs_total_kg
    
                # ── 合計類別命中：用量 = (淨重 - 色粉合計) × 包裝 ──
                if rec_id in candidate_total_ids:
                    rec_total_type = str(rec.get("合計類別", "")).strip()
                    if rec_total_type.upper() == powder_id.upper():
                        try:
                            net_weight = float(rec.get("淨重", 0) or 0)
                        except Exception:
                            net_weight = 0.0
                        powder_sum = 0.0
                        for i in range(1, 9):
                            try:
                                powder_sum += float(rec.get(f"色粉重量{i}", 0) or 0)
                            except Exception:
                                pass
                        remainder = net_weight - powder_sum
                        if remainder > 0:
                            total_usage_g += remainder * packs_total_kg
    
        return total_usage_g

    def safe_calc_usage(pid, df_order, df_recipe, start_dt, end_dt):
        try:
            if pd.isna(start_dt) or pd.isna(end_dt) or start_dt > end_dt:
                return 0.0
            if df_order.empty:
                return 0.0
            return calc_usage_for_stock(pid, df_order, df_recipe, start_dt, end_dt)
        except Exception:
            return 0.0

    def build_stock_summary(stock_powder="", match_mode="部分匹配", query_start=None, query_end=None, category_filter=None):
        """依條件計算庫存摘要（單位 g），可依色粉類別過濾。"""
        df_stock_copy = df_stock.copy()

        def parse_stock_datetime_series(series):
            if series is None:
                return pd.Series(pd.NaT, index=df_stock_copy.index)

            def parse_one(val):
                if pd.isna(val):
                    return pd.NaT

                if isinstance(val, (datetime, pd.Timestamp)):
                    return pd.to_datetime(val, errors="coerce")
                if isinstance(val, date):
                    return pd.Timestamp(val)

                text = str(val).strip()
                if not text:
                    return pd.NaT

                parsed = pd.to_datetime(text, errors="coerce")
                if pd.notna(parsed):
                    return parsed

                numeric_serial = pd.to_numeric(text, errors="coerce")
                if pd.notna(numeric_serial):
                    return pd.to_datetime("1899-12-30") + pd.to_timedelta(numeric_serial, unit="D")

                for fmt in (
                    "%Y/%m/%d %H:%M:%S",
                    "%Y/%m/%d %H:%M",
                    "%Y-%m-%d %H:%M:%S",
                    "%Y-%m-%d %H:%M",
                    "%Y/%m/%d",
                    "%Y-%m-%d",
                ):
                    try:
                        return pd.to_datetime(datetime.strptime(text, fmt))
                    except Exception:
                        continue

                return pd.NaT

            return series.apply(parse_one)

        raw_date_source = df_stock_copy["日期"] if "日期" in df_stock_copy.columns else None
        raw_datetime_source = df_stock_copy["日期時間"] if "日期時間" in df_stock_copy.columns else None

        # 保留原始輸入，避免後續僅靠 Timestamp(00:00:00) 無法判斷是否有「明確填寫時間」
        if raw_date_source is not None:
            df_stock_copy["_raw_日期"] = raw_date_source
        else:
            df_stock_copy["_raw_日期"] = ""

        if raw_datetime_source is not None:
            df_stock_copy["_raw_日期時間"] = raw_datetime_source
        else:
            df_stock_copy["_raw_日期時間"] = ""

        raw_date_dt = parse_stock_datetime_series(raw_date_source)
        raw_datetime_dt = parse_stock_datetime_series(raw_datetime_source)
        df_stock_copy["日期時間"] = raw_datetime_dt.combine_first(raw_date_dt)
        df_stock_copy["日期"] = raw_date_dt.dt.normalize()
        df_stock_copy["數量_g"] = df_stock_copy.apply(lambda r: to_grams(r["數量"], r["單位"]), axis=1)
        df_stock_copy["色粉編號"] = df_stock_copy["色粉編號"].astype(str).str.strip()

        df_order_copy = df_order.copy()

        def get_order_datetime(row):
            # 優先用「生產日期」，其次才是生產時間/建立時間
            if "生產日期" in row and pd.notna(row["生產日期"]):
                dt = pd.to_datetime(row["生產日期"], errors="coerce")
                if pd.notna(dt):
                    return dt + pd.Timedelta(hours=12)

            for col_name in ["生產時間", "建立時間"]:
                if col_name in row and pd.notna(row[col_name]):
                    dt = pd.to_datetime(row[col_name], errors="coerce")
                    if pd.notna(dt):
                        return dt
            return pd.NaT

        if not df_order_copy.empty:
            from utils.production_inventory import recorded_inventory_consumption

            df_order_copy["生產時間"] = df_order_copy.apply(get_order_datetime, axis=1)
            df_order_copy["_inventory_consumption"] = recorded_inventory_consumption(df_order_copy, df_recipe)

        allowed_ids = None
        if category_filter:
            df_color_local = st.session_state.get("df_color", pd.DataFrame()).copy()
            if df_color_local.empty or "色粉編號" not in df_color_local.columns or "色粉類別" not in df_color_local.columns:
                return None, f"⚠️ 缺少色粉管理資料，無法過濾「{category_filter}」類別。"
            allowed_ids = set(
                df_color_local[
                    df_color_local["色粉類別"].astype(str).str.strip() == category_filter
                ]["色粉編號"].astype(str).str.strip().tolist()
            )

        if stock_powder and match_mode == "精準匹配":
            all_pids = [stock_powder]
        else:
            pids_from_stock = (
                df_stock_copy["色粉編號"].dropna().unique().tolist()
                if not df_stock_copy.empty else []
            )
            pids_from_recipe = []
            if not df_recipe.empty:
                for i in range(1, 9):
                    col_name = f"色粉編號{i}"
                    if col_name in df_recipe.columns:
                        pids_from_recipe.extend(
                            df_recipe[col_name].dropna().astype(str).str.strip().tolist()
                        )
            for recorded in df_order_copy.get("_inventory_consumption", ()):
                if isinstance(recorded, dict):
                    pids_from_recipe.extend(recorded["pigments"])

            all_pids_all = sorted(set(pids_from_stock) | set(pids_from_recipe))

            if stock_powder:
                all_pids = [p for p in all_pids_all if stock_powder.lower() in p.lower()]
            else:
                all_pids = all_pids_all

        if allowed_ids is not None:
            all_pids = [p for p in all_pids if p in allowed_ids]

        if not all_pids:
            return [], "⚠️ 查無符合條件的庫存記錄。"

        today_end_dt = pd.Timestamp.today().normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)
        start_dt = pd.to_datetime(query_start).normalize() if query_start else pd.Timestamp.min
        end_dt = (pd.to_datetime(query_end).normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)
                  if query_end else today_end_dt)
        if start_dt > end_dt:
            return None, "❌ 查詢起日不能晚於查詢迄日。"

        if "last_final_stock" not in st.session_state:
            st.session_state["last_final_stock"] = {}

        stock_summary = []
        for pid in all_pids:
            df_pid = df_stock_copy[df_stock_copy["色粉編號"] == pid]

            df_ini = df_pid[df_pid["類型"].astype(str).str.strip() == "初始"]
            if not df_ini.empty:
                latest_ini = pd.Series(
                    latest_initial_inventory_record(df_ini.to_dict("records"))
                )
                ini_value = latest_ini["數量_g"]
                ini_dt = latest_ini["日期時間"]
                if pd.isna(ini_dt) and "日期" in latest_ini and pd.notna(latest_ini["日期"]):
                    ini_dt = pd.to_datetime(latest_ini["日期"], errors="coerce")
                if pd.notna(ini_dt):
                    # ✅ 業務規則：期初庫存採「日期」語意，不採時間點語意
                    # 代表該日清點結束後的期初基準，扣料自次日開始
                    ini_note = f"期初來源：{ini_dt.strftime('%Y/%m/%d')}"
                else:
                    ini_note = "期初來源：未提供日期"
            else:
                ini_value = 0.0
                ini_dt = pd.NaT
                ini_note = "—"

            if pd.notna(ini_dt):
                ini_effective_start_dt = ini_dt.normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)
            else:
                ini_effective_start_dt = ini_dt

            if pd.notna(ini_effective_start_dt):
                calc_start_dt = max(start_dt, ini_effective_start_dt)
            else:
                # 沒有期初時，至少從該色粉最早庫存紀錄日開始，避免從 Timestamp.min 掃描全歷史
                earliest_stock_dt = pd.to_datetime(df_pid["日期時間"], errors="coerce").min()
                if pd.notna(earliest_stock_dt):
                    calc_start_dt = max(start_dt, earliest_stock_dt.normalize())
                else:
                    calc_start_dt = start_dt

            purchase_types = {"進貨", "新增庫存"}
            in_qty = df_pid[
                (df_pid["類型"].astype(str).str.strip().isin(purchase_types)) &
                (df_pid["日期時間"] > calc_start_dt) &
                (df_pid["日期時間"] <= end_dt)
            ]["數量_g"].sum()

            usage_qty = (
                safe_calc_usage(pid, df_order_copy, df_recipe, calc_start_dt, end_dt)
                if not df_order.empty else 0.0
            )

            final_g = ini_value + in_qty - usage_qty
            st.session_state["last_final_stock"][pid] = final_g

            stock_summary.append({
                "色粉編號": pid,
                "期初庫存": format_usage(ini_value),
                "區間進貨": format_usage(in_qty),
                "區間用量": format_usage(usage_qty),
                "期末庫存": format_usage(final_g),
                "備註": ini_note,
            })

        return stock_summary, None

    # ====================================================================
    # Tab 1：初始庫存設定
    # ====================================================================
    # ✅ 優化重點：
    #   舊做法：整表 clear() + update()  → 每次 2 次 API（大量 quota）
    #   新做法：
    #     1. 用 get_cached_sheet_values 找出舊初始記錄的列號
    #     2. 用 delete_rows 逐列刪除（1 次 API / 列）
    #     3. 用 append_row 新增一列（1 次 API）
    #   總計：最多 2 次 API，原本最多 N+2 次
    # ====================================================================
    if inventory_view == "initial":

        init_toast_message = st.session_state.pop("stock_init_toast_message", None)
        if init_toast_message:
            st.toast(init_toast_message, icon="📦")

        with st.container(border=True):
            col1, col2, col3 = st.columns(3)
            ini_powder = col1.text_input("色粉編號", key="ini_color")
            ini_qty    = col2.number_input("數量", min_value=0.0, value=0.0, step=1.0, key="ini_qty")
            ini_unit   = col3.selectbox("單位", ["g", "kg"], key="ini_unit")

            date_col, note_col = st.columns([1, 2])
            ini_date = date_col.date_input("設定日期", value=datetime.today(), key="ini_date")

            ini_note  = note_col.text_input("備註", key="ini_note")
            submit_t1 = st.button("💾 儲存初始庫存")

        if submit_t1:
            entered_powder_id = ini_powder.strip()
            normalized_powder_id = normalize_color_powder_id(entered_powder_id)
            if not normalized_powder_id:
                st.warning("⚠️ 請輸入色粉編號！")
                st.stop()

            try:
                registered_ids = {
                    row["colorpowder_id"]
                    for row in list_color_powders(DATABASE_CONFIG, include_inactive=True)
                }
            except Exception:
                st.error("目前無法讀取色粉主檔，請稍後再儲存初始庫存。")
                st.stop()

            powder_id = entered_powder_id
            if powder_id not in registered_ids:
                matching_ids = [
                    candidate for candidate in registered_ids
                    if normalize_color_powder_id(candidate) == normalized_powder_id
                ]
                if not matching_ids:
                    st.error(f"找不到色粉編號「{entered_powder_id}」，請核對色粉主檔。")
                    st.stop()
                if len(matching_ids) > 1:
                    st.error("有多筆相似的色粉編號，請依色粉主檔輸入完整編號及大小寫。")
                    st.stop()
                powder_id = matching_ids[0]

            try:
                qty_val = float(ini_qty)
            except Exception:
                qty_val = 0.0

            confirm_key = f"_confirm_zero_stock_{powder_id}"
            pending_confirm_key = "_pending_zero_stock_confirm"
            if qty_val == 0 and st.session_state.get(pending_confirm_key) != confirm_key:
                st.session_state[pending_confirm_key] = confirm_key
                st.warning("⚠️ 數量為 0，請再次按下「💾 儲存初始庫存」確認要儲存。")
                st.stop()
            st.session_state.pop(pending_confirm_key, None)

            # 期初庫存採「日期語意」，寫入日期字串即可（不再要求時間欄位）
            ini_datetime = ini_date.strftime("%Y/%m/%d")

            initial_stock_row = {
                "類型": "初始",
                "色粉編號": powder_id,
                "日期": ini_datetime,
                "數量": str(qty_val),
                "單位": ini_unit,
                "備註": ini_note,
                "廠商編號": "",
                "廠商名稱": "",
                "_sync_id": uuid.uuid4().hex,
            }
            existing_initial = df_stock[
                (df_stock.get("類型", "").astype(str).str.strip() == "初始") &
                (df_stock.get("色粉編號", "").astype(str).str.strip() == powder_id)
            ] if not df_stock.empty else pd.DataFrame()
            try:
                if not existing_initial.empty:
                    existing_record = latest_initial_inventory_record(existing_initial.to_dict("records"))
                    existing_sync_id = str((existing_record or {}).get("_sync_id", "")).strip()
                    update_inventory_movement(DATABASE_CONFIG, existing_sync_id, initial_stock_row)
                else:
                    create_inventory_movement(DATABASE_CONFIG, initial_stock_row)
            except InventoryError as exc:
                st.error(f"初始庫存儲存失敗：{exc}")
                st.stop()

            # 初始庫存同時影響查詢、盤點、生產單及色母庫存；所有衍生結果
            # 必須一起失效，不能讓「查詢」繼續顯示儲存前的 session 快照。
            invalidate_inventory_caches()

            st.session_state["stock_init_toast_message"] = f"✅ 初始庫存儲存成功：{powder_id}（{qty_val:g} {ini_unit}）"
            st.success(f"✅ 初始庫存已儲存　色粉：{powder_id}　數量：{qty_val} {ini_unit}")
            st.rerun()

        with st.expander("清理同日完全重複的初始庫存", expanded=False):
            st.caption("只會沖銷同一色粉中，設定日期、數量、單位及備註完全相同的舊紀錄；最後寫入的一筆會保留。")
            cleanup_powder_id = st.text_input(
                "要檢查的色粉編號",
                key="duplicate_initial_powder",
                help="可只檢查單一色粉，或開啟下方選項掃描全部庫存資料。",
            )
            scan_all_initials = st.toggle(
                "掃描全部色粉的初始庫存",
                value=False,
                key="scan_all_duplicate_initials",
            )
            scan_duplicates = scan_all_initials or bool(cleanup_powder_id.strip())
            duplicate_sync_ids = duplicate_initial_inventory_sync_ids(
                df_stock.to_dict("records"), "" if scan_all_initials else cleanup_powder_id,
            ) if scan_duplicates and not df_stock.empty else []
            if scan_duplicates:
                st.info(f"找到 {len(duplicate_sync_ids)} 筆可安全沖銷的完全重複舊紀錄。")
                if duplicate_sync_ids:
                    duplicate_preview = df_stock[
                        df_stock["_sync_id"].astype(str).isin(duplicate_sync_ids)
                    ][["色粉編號", "日期", "數量", "單位", "備註"]].copy()
                    st.dataframe(customer_display.frame(duplicate_preview), use_container_width=True, hide_index=True)
            confirm_duplicate_cleanup = st.toggle(
                "我確認只清理完全相同的重複初始庫存",
                value=False,
                key="confirm_duplicate_initial_cleanup",
            )
            if st.button(
                "清理重複初始庫存",
                disabled=not duplicate_sync_ids or not confirm_duplicate_cleanup,
                key="cleanup_duplicate_initial_stock",
            ):
                for duplicate_sync_id in duplicate_sync_ids:
                    reverse_inventory_movement(
                        DATABASE_CONFIG,
                        duplicate_sync_id,
                        reason="清理同日且資料完全相同的重複初始庫存",
                    )
                invalidate_inventory_caches()
                cleanup_scope = "全部色粉" if scan_all_initials else cleanup_powder_id.strip()
                st.session_state["stock_init_toast_message"] = (
                    f"已清理 {cleanup_scope} 的 {len(duplicate_sync_ids)} 筆重複初始庫存"
                )
                st.rerun()

    # ====================================================================
    # Tab 2：庫存查詢
    # ====================================================================
    # ✅ 優化重點：
    #   1. 送出庫存查詢表單才執行計算
    #   2. 結果快取到 session_state["stock_query_result"]
    #   3. 相同查詢條件（簽名）不重算，直接顯示快取結果
    # ====================================================================
    if inventory_view == "query":
        def normalize_stock_query_error(err_msg):
            """將各種錯誤型態轉成可安全顯示的文字，避免 Streamlit 再次誤判型態。"""
            if isinstance(err_msg, str):
                err_text_local = err_msg
            elif isinstance(err_msg, BaseException):
                err_text_local = f"{type(err_msg).__name__}: {err_msg}"
            elif isinstance(err_msg, dict):
                err_text_local = "；".join(
                    f"{k}={v}" for k, v in err_msg.items()
                )
            elif isinstance(err_msg, (list, tuple, set)):
                parts = [str(x).strip() for x in err_msg if str(x).strip()]
                err_text_local = "；".join(parts)
            else:
                try:
                    err_text_local = str(err_msg)
                except Exception:
                    err_text_local = repr(err_msg)

            if not isinstance(err_text_local, str):
                err_text_local = str(err_text_local)

            err_text_local = err_text_local.replace("\x00", "").strip()
            if not err_text_local:
                err_text_local = "庫存查詢失敗，請稍後再試。"
            return err_text_local

        use_date_range_key = "stock_use_date_range"
        use_date_range = st.toggle(
            "使用日期區間",
            value=st.session_state.get(use_date_range_key, False),
            key=f"{use_date_range_key}_cb",
        )
        st.session_state[use_date_range_key] = use_date_range

        with st.form("stock_query_form", enter_to_submit=True, border=True):
            col1, col2 = st.columns(2)
            query_start = col1.date_input("查詢起日", key="stock_start_query", disabled=not use_date_range)
            query_end   = col2.date_input("查詢迄日", key="stock_end_query", disabled=not use_date_range)

            c_input, c_match = st.columns([3, 1])
            with c_input:
                stock_powder = c_input.text_input("色粉編號", key="stock_powder")
            with c_match:
                match_mode = st.selectbox(
                    "匹配模式", ["部分匹配", "精準匹配"],
                    index=0, key="match_mode"
                )

            submit_t2 = st.form_submit_button("計算庫存")

        if not use_date_range:
            st.caption("ℹ️ 未使用日期區間：預設查詢從期初庫存（若無期初則從最早資料）到今天的庫存。")

        effective_query_start = query_start if use_date_range else None
        effective_query_end = query_end if use_date_range else None

        # ── 計算簽名（避免重複計算）──
        query_signature = f"{use_date_range}|{effective_query_start}|{effective_query_end}|{st.session_state.get('stock_powder','')}|{st.session_state.get('match_mode','')}"

        if submit_t2:
            stock_summary, err_msg = build_stock_summary(
                stock_powder=st.session_state.get("stock_powder", "").strip(),
                match_mode=st.session_state.get("match_mode", "部分匹配"),
                query_start=effective_query_start,
                query_end=effective_query_end,
            )
            if err_msg:
                err_text = normalize_stock_query_error(err_msg)
                if err_text.startswith("⚠️"):
                    st.warning(err_text)
                else:
                    st.error(err_text)
                # 錯誤狀態不再灌空列表，避免下方「查無資料」提示重複顯示一次
                st.session_state["stock_query_result"] = None
            else:
                st.session_state["stock_query_result"] = stock_summary
                st.session_state["stock_query_signature"] = query_signature

        # ── 顯示（快取結果，不重算）──
        cached_result = st.session_state.get("stock_query_result")
        if cached_result is not None:
            if not cached_result:  # 空列表 / 無資料
                render_empty_state("查無符合條件的庫存資料")
            else:
                df_result = pd.DataFrame(cached_result)
                if df_result.empty:
                    render_empty_state("查無符合條件的庫存資料")
                else:
                    st.dataframe(
                        customer_display.frame(df_result),
                        use_container_width=True,
                        hide_index=True,
                        column_config={
                            "備註": st.column_config.TextColumn(width="large"),
                        },
                    )
                    st.caption("ℹ️ 庫存扣除從期初日期次日開始的生產單（期初日期當天不扣料）")
                    st.caption("🌟 期末庫存 = 期初庫存 + 其後進貨 − 其後用量（單位皆以 g 計算）")

    # ====================================================================
    # Tab 3：庫存盤點分析
    # ====================================================================
    if inventory_view == "audit":
        saved_audit_message = st.session_state.pop("stock_audit_saved_message", None)
        if saved_audit_message:
            st.success(saved_audit_message)
        st.markdown(
            """
            <style>
            .stock-audit-hero {
                background:
                    radial-gradient(circle at top left, rgba(90, 173, 255, 0.22), transparent 32%),
                    linear-gradient(135deg, rgba(34, 45, 66, 0.92), rgba(24, 41, 44, 0.86));
                border: 1px solid rgba(148, 178, 205, 0.30);
                border-radius: 18px;
                padding: 16px 18px;
                margin: 2px 0 14px 0;
                box-shadow: 0 12px 28px rgba(0, 0, 0, 0.18);
            }
            .stock-audit-hero h4 { margin: 0 0 6px 0; font-size: 20px; letter-spacing: .02em; }
            .stock-audit-hero p { margin: 0; color: #aeb8c4; font-size: 13px; line-height: 1.45; }
            .stock-audit-badges { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 11px; }
            .stock-audit-badge {
                background: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 999px;
                color: #dbe7f3;
                font-size: 12px;
                padding: 4px 9px;
            }

            /* Keep the audit uploader compact and scoped to this card. */
            .st-key-stock_audit_upload_card {
                padding:8px;border:1px solid #28465d;border-radius:10px;
                background:linear-gradient(145deg,#102235,#0c1926);
                box-shadow:none;
            }
            .st-key-stock_audit_upload_card [data-testid="stWidgetLabel"] p {
                color:#e5f3ff!important;font-size:13px!important;font-weight:500;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"] {
                min-height:0;padding:8px 10px;gap:8px;border:1px dashed #4c82a8;
                border-radius:8px;background:#122b40;transition:background .15s,border-color .15s;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"]:hover,
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"]:focus-within {
                border-color:#83caff;background:#16364f;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzoneInstructions"] {
                min-width:0;gap:8px;color:#e5f3ff;font-size:13px;line-height:1.35;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzoneInstructions"] svg {color:#82caff;width:26px;height:26px;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzoneInstructions"] small {color:#a4bdd0;font-size:12px;line-height:1.3;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"] button {
                flex:0 0 auto;width:auto!important;min-height:30px!important;padding:5px 10px!important;
                background:#1b6fa5!important;border:1px solid #5ca8d7!important;
                border-radius:7px!important;color:#fff!important;font-size:13px!important;font-weight:500;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"] button:hover {background:#2482ba!important;}
            .st-key-stock_audit_upload_card button:focus-visible {outline:2px solid #a3dcff!important;outline-offset:3px;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderFile"] {
                padding:6px 8px;margin-top:4px;border:1px solid #31526b;border-radius:8px;
                background:#102535;color:#c9e4f6;
            }
            .st-key-stock_audit_upload_card .stFileUploaderFileData {min-width:0;flex:1;line-height:1.35;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderFileName"] {color:#edf7ff;font-size:13px!important;font-weight:500;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderFile"] small {color:#9fb7ca;font-size:12px;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDeleteBtn"] button {
                width:28px!important;min-width:28px!important;min-height:28px!important;padding:4px!important;
                border:0!important;border-radius:8px!important;background:transparent!important;color:#b9d2e4!important;
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDeleteBtn"] button:hover {
                background:#492c38!important;color:#ffd4dd!important;
            }
            @media(max-width:640px) {
                .st-key-stock_audit_upload_card {padding:8px;}
                .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzone"] {flex-wrap:wrap;padding:8px 10px;}
                .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzoneInstructions"] {flex-basis:100%;}
            }
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderDropzoneInstructions"] span,
            .st-key-stock_audit_upload_card button p {font-size:13px!important;line-height:1.35!important;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploader"] div:has(> ul) {padding:4px 0 0;}
            .st-key-stock_audit_upload_card [data-testid="stFileUploaderFile"] svg {width:20px;height:20px;}
            .stock-audit-note {
                background: rgba(255, 193, 7, 0.10);
                border-left: 4px solid rgba(255, 193, 7, 0.72);
                border-radius: 10px;
                padding: 9px 11px;
                margin-bottom: 10px;
                color: #8f9aa7;
                font-size: 12px;
                line-height: 1.45;
            }
            .stock-audit-section-title {
                display: inline-flex;
                align-items: center;
                gap: 6px;
                margin: 13px 0 7px 0;
                padding: 5px 10px;
                color: #e06b3a;
                background: rgba(120, 144, 166, 0.12);
                border: 1px solid rgba(120, 144, 166, 0.20);
                border-radius: 999px;
                font-size: 13px;
                font-weight: 700;
            }
            </style>
            <div class="stock-audit-hero">
                <h4>📋 庫存盤點分析</h4>
                <div class="stock-audit-badges">
                    <span class="stock-audit-badge">上傳後才比對</span>
                    <span class="stock-audit-badge">支援 kg / g</span>
                    <span class="stock-audit-badge">可下載完整分析</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.info("試行中・待驗證（先試行一個月）。盤點結果僅供核對，不會回寫或調整正式庫存。")
        AUDIT_NORMAL_LIMIT_KG = 0.5
        AUDIT_WARNING_LIMIT_KG = 2.0
        audit_record_path = Path("inventory_audit.csv")

        def parse_formatted_stock_to_kg(display_value):
            """將庫存查詢顯示文字（例如 1.2 kg / 500 g）轉回 kg。"""
            text = str(display_value or "").strip().lower().replace(",", "")
            if not text or text == "—":
                return 0.0
            match = re.search(r"([-+]?\d+(?:\.\d+)?)", text)
            if not match:
                return 0.0
            qty = float(match.group(1))
            return qty / 1000 if "g" in text and "kg" not in text else qty

        def format_stock_kg(value_kg):
            try:
                value_g = float(value_kg or 0) * 1000
            except Exception:
                value_g = 0.0
            return format_usage(value_g)

        def normalize_inventory_text(raw_value):
            return (
                unicodedata.normalize("NFKC", raw_value)
                .strip()
                .upper()
                .replace("公斤", "K")
                .replace("公克", "G")
                .replace("克", "G")
                .replace("KG", "K")
                .replace("×", "*")
                .replace("X", "*")
                .replace(",", "+")
            )

        def audit_parse_failure(reason):
            return {"kg": 0.0, "ok": False, "說明": "", "失敗原因": reason}

        def parse_inventory_text(raw_value):
            """解析現場常見盤點寫法，回傳 kg 數、計算說明與失敗原因。"""
            original = "" if pd.isna(raw_value) else str(raw_value).strip()
            if not original:
                return {"kg": 0.0, "ok": True, "說明": "空白視為 0", "失敗原因": ""}

            text = normalize_inventory_text(original)
            if re.search(r"半|剩|約|左右|不到|一些|少量", text):
                return audit_parse_failure("含模糊文字，需人工確認")

            # 保留括號內的實際算式，例如 30K(10K*3袋) 以 10K*3 為準。
            paren_exprs = [part for part in re.findall(r"\(([^()]+)\)", text) if re.search(r"\d\s*[KG](?![A-Z])", part)]
            parse_target = "+".join(paren_exprs) if paren_exprs else re.sub(r"\([^()]+\)", "", text)
            parse_target = re.sub(r"\s+", "", parse_target)
            pack_unit = r"(?:桶|箱|袋|包|罐|支|PCS)"
            parse_target = re.sub(rf"([KG]\*\d+(?:\.\d+)?){pack_unit}", r"\1", parse_target)
            parse_target = re.sub(rf"(?<![\d.])0{pack_unit}", "0K", parse_target)
            if re.search(rf"\d{pack_unit}", parse_target):
                return audit_parse_failure("有包裝件數，缺少可換算的重量")

            token_pattern = re.compile(r"(\d+(?:\.\d+)?)\s*([KG])?(?:\s*\*\s*(\d+(?:\.\d+)?))?")
            tokens = token_pattern.findall(parse_target)
            if not tokens:
                return {"kg": 0.0, "ok": False, "說明": "", "失敗原因": "找不到可解析的 kg 或 g 數字"}

            residue = re.sub(token_pattern, "", parse_target).replace("+", "").strip()
            residue = re.sub(r"[A-Za-z一-鿿（）()\[\]{}／/\\_\-:：;；、。.]", "", residue).strip()
            if residue:
                return {"kg": 0.0, "ok": False, "說明": "", "失敗原因": f"含無法解析內容：{residue}"}

            total = 0.0
            explanations = []
            for qty_text, unit_text, multiplier_text in tokens:
                qty = float(qty_text)
                unit = unit_text or "K"
                qty_kg = qty / 1000 if unit == "G" else qty
                multiplier = float(multiplier_text) if multiplier_text else 1.0
                total += qty_kg * multiplier
                unit_label = "g" if unit == "G" else "kg"
                explanations.append(f"{qty:g}{unit_label}×{multiplier:g}" if multiplier_text else f"{qty:g}{unit_label}")

            return {"kg": total, "ok": True, "說明": "+".join(explanations), "失敗原因": ""}

        def parse_audit_packages(raw_value):
            """記錄桶、箱、袋件數，並沿用盤點重量解析。"""
            original = "" if pd.isna(raw_value) else str(raw_value).strip()
            text = re.sub(r"\s+", "", normalize_inventory_text(original))
            counts = {}
            missing_weight = False
            weight = r"\d+(?:\.\d+)?[KG]"
            unit = "[桶箱袋]"
            package_pattern = re.compile(
                rf"(?P<weight>{weight})\*(?P<weight_count>\d+)(?P<weight_unit>{unit})"
                rf"|(?<![\d.])(?P<count>\d+)(?P<unit>{unit})"
                rf"(?:\((?P<annotation>{weight})(?:\*(?P<repeat>\d+)(?P<repeat_unit>{unit})?)?\)"
                rf"|\*(?P<each>{weight}))?"
            )

            def use_package_weight(match):
                nonlocal missing_weight
                kind = match["weight_unit"] or match["unit"]
                count = int(match["weight_count"] or match["count"])
                counts[kind] = counts.get(kind, 0) + count
                if match["weight"] or match["each"]:
                    return f"{match['weight'] or match['each']}*{count}"
                if match["annotation"] and (
                    (match["repeat"] is None and count == 1)
                    or (match["repeat"] is not None and int(match["repeat"]) == count
                        and match["repeat_unit"] in (None, kind))
                ):
                    return f"{match['annotation']}*{count}"
                if count or match["annotation"]:
                    missing_weight = True
                return "0K"

            weight_text = package_pattern.sub(use_package_weight, text)
            if missing_weight:
                parsed = audit_parse_failure("有包裝件數，重量未填或與件數不符")
            else:
                # Each top-level term can have its own parenthetical breakdown.
                # Keep the other terms when a subtotal is replaced by its breakdown.
                terms, depth, start = [], 0, 0
                if "(" in weight_text:
                    for index, char in enumerate(weight_text):
                        if char == "(":
                            depth += 1
                        elif char == ")":
                            depth = max(0, depth - 1)
                        elif char == "+" and depth == 0:
                            terms.append(weight_text[start:index])
                            start = index + 1
                terms.append(weight_text[start:])
                parts = [parse_inventory_text(term) for term in terms if term] or [parse_inventory_text(weight_text)]
                parsed = next((part for part in parts if not part["ok"]), None)
                if parsed is None:
                    parsed = {
                        "kg": sum(part["kg"] for part in parts),
                        "ok": True,
                        "說明": "+".join(part["說明"] for part in parts),
                        "失敗原因": "",
                    }
            parsed["件數"] = "＋".join(f"{counts[kind]}{kind}" for kind in "桶箱袋" if kind in counts)
            return parsed

        def read_audit_upload(uploaded_file):
            file_name = uploaded_file.name.lower()
            uploaded_file.seek(0)
            if file_name.endswith(".csv"):
                return pd.read_csv(uploaded_file)
            if file_name.endswith((".xlsx", ".xls", ".ods")):
                return pd.read_excel(uploaded_file)
            raise ValueError("僅支援 xlsx、csv、ods 檔案。")

        def normalize_audit_columns(raw_df):
            def header_key(value):
                return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value))).casefold()

            df = raw_df.copy()
            df.columns = [str(c).strip() for c in df.columns]
            aliases = {
                "儲位": ["儲位", "位置", "區域", "倉位", "存放位置", "Location", "location"],
                "色粉編號": ["色粉編號", "色粉", "編號", "原料編號", "品號", "貨號", "代號", "色粉代號"],
                "已分裝(流動，kg)": ["已分裝(流動，kg)", "已分裝(流動)", "已分裝", "流動", "流動kg", "已分裝kg", "零散", "零散kg", "流動庫存"],
                "桶／箱 / 袋 (完整)": ["桶／箱 / 袋 (完整)", "桶/箱/袋(完整)", "桶／箱／袋", "完整", "完整包裝", "桶", "箱", "袋", "整桶", "整箱", "整袋"],
                "備註": ["備註", "說明", "memo", "Memo", "Remark", "remark"],
                "核對狀態": ["核對狀態"],
            }
            rename_map = {}
            source_columns = {header_key(col): col for col in df.columns}
            for target, candidates in aliases.items():
                for candidate in candidates:
                    source_col = candidate if candidate in df.columns else source_columns.get(header_key(candidate))
                    if source_col is not None:
                        rename_map[source_col] = target
                        break
            df = df.rename(columns=rename_map)

            # 若人工盤點表欄名與預期完全不同，依常見順序自動補齊：
            # 儲位 / 色粉 / 已分裝 / 完整包裝 / 備註。
            missing_targets = [target for target in aliases if target not in df.columns]
            if missing_targets:
                ordered_targets = ["儲位", "色粉編號", "已分裝(流動，kg)", "桶／箱 / 袋 (完整)", "備註"]
                for idx, target in enumerate(ordered_targets):
                    if target not in df.columns and idx < len(df.columns):
                        source_col = df.columns[idx]
                        if source_col not in aliases:
                            df[target] = df[source_col]

            for col in aliases:
                if col not in df.columns:
                    df[col] = ""
            return df[list(aliases.keys())]

        def build_audit_template():
            # 保持參考表為空白格式，避免使用者只是進入庫存區時就觸發庫存彙總計算。
            return pd.DataFrame(
                [
                    {"儲位": "", "色粉編號": "", "系統庫存": "", "已分裝(流動，kg)": "", "桶／箱 / 袋 (完整)": "", "備註": ""},
                ],
                columns=["儲位", "色粉編號", "系統庫存", "已分裝(流動，kg)", "桶／箱 / 袋 (完整)", "備註"],
            )

        def classify_audit_status(diff_kg, normal_limit_kg, warning_limit_kg):
            abs_diff = abs(diff_kg)
            if abs_diff <= normal_limit_kg:
                return "🟢 正常"
            if abs_diff <= warning_limit_kg:
                return "🟡 注意"
            return "🔴 重盤"

        st.markdown('<div class="stock-audit-section-title">① 上傳並產生分析</div>', unsafe_allow_html=True)
        with st.container(border=True):
            audit_date = st.date_input("盤點日期", value=date.today(), key="stock_audit_date")
            upload_col, normal_col, warning_col = st.columns([3, 1, 1])
            with upload_col, st.container(key="stock_audit_upload_card"):
                current_upload = st.file_uploader(
                    "上傳盤點表（xlsx / csv / ods）",
                    type=["xlsx", "csv", "ods"],
                    key="stock_audit_upload", on_change=remember_audit_upload, args=(st.session_state,),
                    help="可直接上傳你原本的人工盤點表；系統會盡量判定儲位、色粉、已分裝、完整包裝、備註欄位。",
                )
                uploaded_audit_file = st.session_state.get("stock_audit_uploaded_file")
                if current_upload is None and uploaded_audit_file is not None:
                    st.caption(f"已保留盤點表：{uploaded_audit_file.name}")
                    if st.button("移除已保留的盤點表", key="stock_audit_clear_upload"):
                        st.session_state.pop("stock_audit_uploaded_file", None)
                        st.rerun()
            with normal_col:
                normal_limit_kg = st.number_input("容許差異 kg", min_value=0.0, value=AUDIT_NORMAL_LIMIT_KG, step=0.1, key="stock_audit_normal_limit")
            with warning_col:
                warning_limit_kg = st.number_input("注意上限 kg", min_value=0.0, value=AUDIT_WARNING_LIMIT_KG, step=0.1, key="stock_audit_warning_limit")
            option_col1, option_col2 = st.columns(2)
            with option_col1:
                show_only_abnormal = st.toggle("只顯示異常", value=True, key="stock_audit_only_abnormal", help="隱藏 🟢 正常，只看需要處理的項目。")
            with option_col2:
                include_unregistered = st.toggle("包含未建檔色粉", value=False, key="stock_audit_allow_unregistered", help="開啟後會像原本一樣列入所有上傳色粉編號。")
            submit_audit = st.button("產生盤點分析", use_container_width=True)

        if submit_audit:
            if uploaded_audit_file is None:
                st.warning("請先上傳現場填寫後的盤點表。")
            elif warning_limit_kg < normal_limit_kg:
                st.error("注意上限不可小於正常容許差異。")
            else:
                try:
                    raw_audit_df = read_audit_upload(uploaded_audit_file)
                    audit_df = normalize_audit_columns(raw_audit_df)
                    audit_df["色粉編號"] = audit_df["色粉編號"].astype(str).str.strip()
                    audit_df = audit_df[audit_df["色粉編號"] != ""].copy()

                    split_parsed = audit_df["已分裝(流動，kg)"].map(parse_inventory_text).apply(pd.Series).add_prefix("已分裝")
                    pack_parsed = audit_df["桶／箱 / 袋 (完整)"].map(parse_audit_packages).apply(pd.Series).add_prefix("完整包裝")
                    audit_df = pd.concat([audit_df, split_parsed, pack_parsed], axis=1)
                    audit_df["解析成功"] = audit_df["已分裝ok"] & audit_df["完整包裝ok"]
                    audit_df["核對狀態"] = audit_df["核對狀態"].fillna("").astype(str).str.strip()
                    audit_df["備註"] = audit_df["備註"].fillna("").astype(str)
                    audit_df["盤點量_kg"] = (audit_df["已分裝kg"] + audit_df["完整包裝kg"]).where(audit_df["解析成功"])
                    audit_df["計算說明"] = (
                        "已分裝：" + audit_df["已分裝說明"].astype(str) +
                        "；完整：" + audit_df["完整包裝說明"].astype(str)
                    )
                    audit_df["解析失敗原因"] = (
                        audit_df["已分裝失敗原因"].astype(str) + " " + audit_df["完整包裝失敗原因"].astype(str)
                    ).str.strip()

                    stock_summary, err_msg = build_stock_summary(query_start=None, query_end=audit_date)
                    if err_msg:
                        st.error(err_msg)
                    else:
                        system_df = pd.DataFrame(stock_summary)
                        system_df["系統庫存_kg"] = system_df["期末庫存"].map(parse_formatted_stock_to_kg)
                        merged_df = audit_df.merge(
                            system_df[["色粉編號", "期初庫存", "區間進貨", "區間用量", "期末庫存", "系統庫存_kg", "備註"]].rename(columns={"備註": "系統備註"}),
                            on="色粉編號",
                            how="left",
                        )
                        merged_df["是否已建檔"] = merged_df["系統庫存_kg"].notna()
                        if not include_unregistered:
                            merged_df = merged_df[merged_df["是否已建檔"]].copy()
                        merged_df["系統庫存_kg"] = merged_df["系統庫存_kg"].fillna(0)
                        merged_df["期末庫存"] = merged_df["期末庫存"].fillna("0 g")
                        merged_df["差異_kg"] = merged_df["盤點量_kg"] - merged_df["系統庫存_kg"]
                        merged_df["差異率"] = merged_df.apply(
                            lambda r: "—" if not r["解析成功"] or abs(r["系統庫存_kg"]) < 0.000001 else f"{(r['差異_kg'] / r['系統庫存_kg']) * 100:.2f}%",
                            axis=1,
                        )
                        merged_df["狀態"] = merged_df.apply(
                            lambda r: (
                                "⚠️ 待人工確認" if not r["解析成功"]
                                else "⚠️ 來源待確認" if r["核對狀態"] in {"待確認", "待人工確認"}
                                else classify_audit_status(r["差異_kg"], normal_limit_kg, warning_limit_kg)
                            ),
                            axis=1,
                        )
                        merged_df["已確認"] = False
                        merged_df["處理方式"] = ""
                        merged_df["盤點量"] = merged_df["盤點量_kg"].map(format_stock_kg, na_action="ignore").fillna("—")
                        merged_df["系統庫存"] = merged_df["系統庫存_kg"].map(format_stock_kg)
                        merged_df["差異"] = merged_df["差異_kg"].map(format_stock_kg, na_action="ignore").fillna("—")

                        result_cols = [
                            "已確認", "處理方式", "狀態", "儲位", "色粉編號", "是否已建檔", "系統庫存", "盤點量", "差異", "差異率",
                            "核對狀態", "已分裝(流動，kg)", "桶／箱 / 袋 (完整)", "完整包裝件數", "計算說明", "解析失敗原因", "期初庫存", "區間進貨", "區間用量", "系統備註", "備註",
                        ]
                        result_df = merged_df[result_cols].sort_values(["狀態", "儲位", "色粉編號"]).reset_index(drop=True)
                        st.session_state["stock_audit_result"] = result_df
                        st.session_state["stock_audit_date_label"] = audit_date.strftime("%Y-%m-%d")
                        st.session_state["stock_audit_show_only_abnormal"] = show_only_abnormal
                        st.session_state["stock_audit_include_unregistered"] = include_unregistered
                        # data_editor 有固定 key 時會保留上一次的表格狀態，蓋過剛重算的
                        # DataFrame。每次分析使用新 revision，確保畫面顯示最新系統庫存。
                        st.session_state["stock_audit_editor_revision"] = (
                            st.session_state.get("stock_audit_editor_revision", 0) + 1
                        )
                except Exception as e:
                    st.error(f"盤點表解析失敗：{e}")

        audit_result = st.session_state.get("stock_audit_result")
        hidden_confirmed_count = 0
        if audit_result is not None and not audit_result.empty:
            try:
                confirmed_keys = recent_confirmed_audit_keys(
                    audit_record_path,
                    st.session_state.get("stock_audit_date_label", ""),
                )
                if confirmed_keys:
                    confirmed_mask = audit_result.apply(
                        lambda row: (
                            str(row.get("儲位", "") or "").strip(),
                            str(row.get("色粉編號", "") or "").strip(),
                        ) in confirmed_keys,
                        axis=1,
                    )
                    hidden_confirmed_count = int(confirmed_mask.sum())
                    audit_result = audit_result[~confirmed_mask].copy()
                    st.session_state["stock_audit_result"] = audit_result
            except (OSError, UnicodeError, csv.Error) as exc:
                st.warning(f"無法讀取已儲存的盤點確認紀錄，已顯示完整分析：{exc}")

        if audit_result is not None and not audit_result.empty:
            st.markdown('<div class="stock-audit-section-title">② 分析結果</div>', unsafe_allow_html=True)
            st.markdown(f"（{st.session_state.get('stock_audit_date_label', '')}）")
            total_count = len(audit_result)
            abnormal_mask = ~audit_result["狀態"].astype(str).str.startswith("🟢")
            abnormal_count = int(abnormal_mask.sum())
            normal_count = total_count - abnormal_count
            fail_count = int(audit_result["狀態"].astype(str).str.contains("待人工確認", na=False).sum())
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("總筆數", total_count)
            c2.metric("正常筆數", normal_count)
            c3.metric("異常筆數", abnormal_count)
            c4.metric("解析失敗", fail_count)

            location_options = ["全部"] + sorted([x for x in audit_result["儲位"].dropna().astype(str).unique().tolist() if x.strip()])
            selected_location = st.selectbox("依儲位篩選", location_options, key="stock_audit_location_filter")
            display_df = audit_result.copy()
            if selected_location != "全部":
                display_df = display_df[display_df["儲位"].astype(str) == selected_location]
            if st.session_state.get("stock_audit_show_only_abnormal", True):
                display_df = display_df[~display_df["狀態"].astype(str).str.startswith("🟢")]

            editor_revision = st.session_state.get("stock_audit_editor_revision", 0)
            editor_identity = (editor_revision, selected_location, tuple(display_df.index))
            editor_base = st.session_state.get("stock_audit_editor_base")
            if editor_base is None or editor_base[0] != editor_identity:
                editor_draft = st.session_state.get("stock_audit_editor_draft")
                base = editor_draft[1] if editor_draft is not None and editor_draft[0] == editor_identity else display_df
                editor_base = (editor_identity, base)
                st.session_state["stock_audit_editor_base"] = editor_base
            edited_df = st.data_editor(
                editor_base[1],
                use_container_width=True,
                hide_index=True,
                column_config={
                    "已確認": st.column_config.CheckboxColumn("已確認"),
                    "處理方式": st.column_config.SelectboxColumn("處理方式", options=["", "已重盤", "現場確認", "已修正庫存"]),
                    "備註": st.column_config.TextColumn(width="large"),
                    "核對狀態": st.column_config.TextColumn("原表核對狀態", disabled=True),
                    "計算說明": st.column_config.TextColumn(width="large"),
                    "解析失敗原因": st.column_config.TextColumn(width="large"),
                },
                key=f"stock_audit_editor_{editor_revision}",
            )
            st.session_state["stock_audit_editor_draft"] = (editor_identity, edited_df)

            col_save, col_download_view, col_download_full = st.columns(3)
            with col_save:
                if st.button("💾 儲存確認紀錄", use_container_width=True, key="save_stock_audit_confirm"):
                    save_df = edited_df.copy()
                    save_df.insert(0, "盤點日期", st.session_state.get("stock_audit_date_label", ""))
                    save_df.insert(1, "儲存時間", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    confirmed_count = int(save_df["已確認"].fillna(False).astype(bool).sum())
                    if audit_record_path.exists():
                        old_df = pd.read_csv(audit_record_path)
                        save_df = pd.concat([old_df, save_df], ignore_index=True)
                    save_df.to_csv(audit_record_path, index=False, encoding="utf-8-sig")
                    st.session_state["stock_audit_saved_message"] = (
                        f"已儲存確認紀錄；{confirmed_count} 筆已確認品項會在同一盤點日的後續分析中隱藏 24 小時。"
                    )
                    st.session_state["stock_audit_editor_revision"] = (
                        st.session_state.get("stock_audit_editor_revision", 0) + 1
                    )
                    st.rerun()
            with col_download_view:
                st.download_button(
                    "⬇️ 下載目前畫面 CSV",
                    data=display_df.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"stock_audit_current_view_{st.session_state.get('stock_audit_date_label', 'today')}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )
            with col_download_full:
                st.download_button(
                    "⬇️ 下載完整分析 CSV",
                    data=audit_result.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"stock_audit_full_analysis_{st.session_state.get('stock_audit_date_label', 'today')}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

            review_df = audit_result[audit_result["狀態"].isin(["⚠️ 待人工確認", "⚠️ 來源待確認"])]
            if not review_df.empty:
                st.markdown("#### 待人工確認")
                st.dataframe(
                    customer_display.frame(review_df.reindex(columns=[
                        "儲位", "色粉編號", "狀態", "核對狀態", "已分裝(流動，kg)", "桶／箱 / 袋 (完整)", "完整包裝件數", "解析失敗原因", "備註",
                    ])),
                    use_container_width=True,
                    hide_index=True,
                )
        elif hidden_confirmed_count:
            st.success(f"本次分析的 {hidden_confirmed_count} 筆品項皆已確認，24 小時內不再重複顯示。")

        st.markdown('<div class="stock-audit-section-title">③ 格式參考</div>', unsafe_allow_html=True)
        guide_col, template_col = st.columns(2)
        with guide_col:
            with st.expander("支援格式範例", expanded=False):
                st.markdown(
                    '<div class="stock-audit-note">已分裝與完整包裝的重量加總為盤點量。桶、箱、袋件數另列，缺少重量時標示待人工確認。</div>',
                    unsafe_allow_html=True,
                )
                st.dataframe(
                    customer_display.frame(pd.DataFrame([
                        {"儲位": "Ａ", "色粉": "432", "已分裝": "0K", "完整包裝": "", "盤點量": "0 kg"},
                        {"儲位": "Ａ", "色粉": "4353", "已分裝": "已分5K", "完整包裝": "未分4K", "盤點量": "9 kg"},
                        {"儲位": "Ａ", "色粉": "TBG", "已分裝": "樓上500g", "完整包裝": "樓下4K", "盤點量": "4.5 kg"},
                        {"儲位": "Ａ", "色粉": "4356", "已分裝": "16K", "完整包裝": "30K(10K*3袋)", "盤點量": "46 kg"},
                    ])),
                    use_container_width=True,
                    hide_index=True,
                    height=178,
                )

        with template_col:
            with st.expander("下載空白參考表", expanded=False):
                st.markdown(
                    '<div class="stock-audit-note">純空白欄位格式，不會預先讀取或計算庫存資料。</div>',
                    unsafe_allow_html=True,
                )
                template_df = build_audit_template()
                st.download_button(
                    "⬇️ 參考盤點表 CSV",
                    data=template_df.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"月底盤點表參考格式_{date.today().strftime('%Y%m%d')}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )


    # ====================================================================
    # Tab 7：個別客戶庫存（Turso-first）
    # ====================================================================
    if inventory_view == "customer":
        customer_stock_cols = ["_sync_id", "客戶名稱", "配方編號", "顏色", "數量", "單位", "備註", "建立時間", "更新時間"]
        customer_stock_records = list_customer_inventory_records(DATABASE_CONFIG)
        df_customer_stock = pd.DataFrame([{
            "_sync_id": item["record_id"], "客戶名稱": item["customer_name"],
            "配方編號": item["recipe_id"], "顏色": item["color"], "數量": item["quantity"],
            "單位": item["unit"], "備註": item["notes"] or "",
            "建立時間": item["sheet_created_at"] or item["created_at"],
            "更新時間": item["sheet_updated_at"] or item["updated_at"],
        } for item in customer_stock_records], columns=customer_stock_cols)

        customer_choices = sorted({str(v).strip() for v in st.session_state.get("df_customer", pd.DataFrame()).get("客戶名稱", pd.Series(dtype=str)) if str(v).strip()}
                                  | {str(v).strip() for v in df_customer_stock.get("客戶名稱", pd.Series(dtype=str)) if str(v).strip()})
        recipe_choices = sorted({str(v).strip() for v in st.session_state.get("df_recipe", pd.DataFrame()).get("配方編號", pd.Series(dtype=str)) if str(v).strip()}
                                | {str(v).strip() for v in df_customer_stock.get("配方編號", pd.Series(dtype=str)) if str(v).strip()})
        with st.container(key="inventory_customer_details"):
            subtab_form, subtab_query = st.tabs(["庫存維護", "庫存查詢"])

        with subtab_form:
            action_mode = st.radio("作業模式", ["新增", "修改", "封存"], horizontal=True, key="cust_stock_action_mode")
            target_row = None
            if action_mode != "新增" and not df_customer_stock.empty:
                record_options = [""] + df_customer_stock["_sync_id"].tolist()
                selected_id = customer_display.selectbox(st,
                    "選擇資料", record_options, key="cust_stock_edit_pick",
                    format_func=lambda rid: "（請先選擇一筆資料）" if not rid else (
                        lambda row: f"{row['客戶名稱']}｜{row['配方編號']}｜{row['顏色']}｜{row['數量']:g} {row['單位']}"
                    )(df_customer_stock[df_customer_stock["_sync_id"] == rid].iloc[0]),
                )
                if selected_id:
                    target_row = df_customer_stock[df_customer_stock["_sync_id"] == selected_id].iloc[0]
            elif action_mode != "新增":
                st.info("目前沒有可修改或封存的資料。")

            pending_merge = st.session_state.get("customer_stock_pending_merge")
            if pending_merge and action_mode == "新增":
                matching_rows = pending_merge["matching_rows"]
                total_kg = sum(
                    _customer_stock_quantity_in_kg(row["quantity"], row["unit"]) or 0
                    for row in matching_rows
                )
                st.warning(
                    f"廠內已有客戶「{pending_merge['row']['客戶名稱']}」、配方編號"
                    f"「{pending_merge['row']['配方編號']}」的庫存，共 {total_kg:g} kg。是否合併計算？"
                )
                note_preview = [
                    pending_merge["row"].get("備註", ""),
                    *(row.get("notes", "") for row in matching_rows),
                ]
                note_preview = [str(note).strip() for note in note_preview if str(note).strip()]
                if note_preview:
                    st.caption("合併後備註（新到舊）：")
                    st.code("\n".join(note_preview), language=None)
                merge_col, separate_col, cancel_col = st.columns(3)
                if merge_col.button("合併計算", type="primary", use_container_width=True):
                    try:
                        save_customer_inventory_record(
                            DATABASE_CONFIG,
                            _merge_customer_stock(matching_rows[0], pending_merge["row"]),
                            create=False,
                        )
                        del st.session_state["customer_stock_pending_merge"]
                        st.success("已合併數量，備註已依時間由新到舊列出。")
                        st.rerun()
                    except CustomerInventoryError as exc:
                        st.error(str(exc))
                if separate_col.button("不要合併，分開新增", use_container_width=True):
                    try:
                        save_customer_inventory_record(DATABASE_CONFIG, pending_merge["row"], create=True)
                        del st.session_state["customer_stock_pending_merge"]
                        st.success("已分開新增個別客戶庫存。")
                        st.rerun()
                    except CustomerInventoryError as exc:
                        st.error(str(exc))
                if cancel_col.button("取消", use_container_width=True):
                    del st.session_state["customer_stock_pending_merge"]
                    st.rerun()

            form_identity = (action_mode, target_row["_sync_id"] if target_row is not None else None)
            if st.session_state.get("cust_stock_form_identity") != form_identity:
                for key in CUSTOMER_STOCK_INPUTS:
                    st.session_state.pop(key, None)
                st.session_state["cust_stock_form_identity"] = form_identity

            with st.container(border=True):
                customer_col, recipe_col, color_col, qty_col, unit_col = st.columns([1.2, 1.2, 1, 1, 0.7])
                customer_input = customer_display.selectbox(customer_col,
                    "客戶名稱", [""] + customer_choices, key="cust_stock_form_customer",
                    index=([""] + customer_choices).index(str(target_row["客戶名稱"])) if target_row is not None and str(target_row["客戶名稱"]) in customer_choices else 0,
                )
                recipe_input = recipe_col.selectbox(
                    "配方編號", [""] + recipe_choices, key="cust_stock_form_recipe",
                    index=([""] + recipe_choices).index(str(target_row["配方編號"])) if target_row is not None and str(target_row["配方編號"]) in recipe_choices else 0,
                )
                color_input = color_col.text_input("顏色", key="cust_stock_form_color", value="" if target_row is None else str(target_row["顏色"]))

                qty_input = qty_col.number_input("數量", key="cust_stock_form_quantity", min_value=0.0, value=0.0 if target_row is None else float(target_row["數量"]), step=1.0)
                units = ["g", "kg", "桶", "罐", "箱", "包"]
                current_unit = "g" if target_row is None else str(target_row["單位"])
                unit_input = unit_col.selectbox("單位", units, key="cust_stock_form_unit", index=units.index(current_unit) if current_unit in units else 0)
                note_input = st.text_input("備註", key="cust_stock_form_note", value="" if target_row is None else str(target_row["備註"]))
                submitted = st.button(f"✅ {action_mode}")

            if submitted:
                try:
                    if action_mode == "封存":
                        if target_row is None:
                            raise CustomerInventoryError("請先選擇要封存的資料")
                        archive_customer_inventory_record(
                            DATABASE_CONFIG, target_row["_sync_id"], reason="使用者從個別客戶庫存封存",
                        )
                        st.success("已封存客戶庫存。")
                    else:
                        if action_mode == "修改" and target_row is None:
                            raise CustomerInventoryError("請先選擇要修改的資料")
                        now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        stock_row = {
                            "_sync_id": "" if target_row is None else target_row["_sync_id"],
                            "客戶名稱": customer_input, "配方編號": recipe_input,
                            "顏色": color_input, "數量": qty_input, "單位": unit_input,
                            "備註": note_input, "建立時間": "" if target_row is None else target_row["建立時間"],
                            "更新時間": now_text,
                        }
                        matching_rows = _find_matching_customer_stock(
                            customer_stock_records, customer_input, recipe_input,
                        ) if action_mode == "新增" else []
                        if matching_rows:
                            st.session_state["customer_stock_pending_merge"] = {
                                "row": stock_row, "matching_rows": matching_rows,
                            }
                            st.rerun()
                        save_customer_inventory_record(
                            DATABASE_CONFIG, stock_row, create=action_mode == "新增"
                        )
                        st.success(f"已{action_mode}客戶庫存。")
                    st.rerun()
                except CustomerInventoryError as exc:
                    st.error(str(exc))

        with subtab_query:
            q1, q2, q3 = st.columns(3)
            selected_recipes = q1.multiselect("配方編號（可多選）", recipe_choices, key="cust_stock_query_recipes")
            customer_keyword = q2.text_input("客戶名稱搜尋", key="cust_stock_query_customer")
            color_keyword = q3.text_input("顏色搜尋", key="cust_stock_query_color")
            query_df = df_customer_stock.copy()
            if selected_recipes:
                query_df = query_df[query_df["配方編號"].isin(selected_recipes)]
            if customer_keyword.strip():
                query_df = query_df[query_df["客戶名稱"].str.contains(customer_keyword.strip(), case=False, na=False)]
            if color_keyword.strip():
                query_df = query_df[query_df["顏色"].str.contains(color_keyword.strip(), case=False, na=False)]
            if query_df.empty:
                render_empty_state("查無符合條件的個別客戶庫存資料")
            else:
                summary = (query_df.groupby(["客戶名稱", "配方編號", "顏色", "單位"], as_index=False)
                           .agg(數量=("數量", "sum"), 備註=("備註", lambda values: "，".join(v for v in map(str, values) if v.strip())),
                                更新時間=("更新時間", "max")))
                st.dataframe(customer_display.frame(summary), use_container_width=True, hide_index=True)

    # ====================================================================
    # Tab 6：色母庫存查詢（修復版）
    # ====================================================================
    if inventory_view == "master":
        st.caption("ℹ️ 不選擇日期區間時，會顯示截至今日的累積庫存。")

        use_date_range = st.toggle(
            "使用日期區間",
            value=st.session_state.get("_tab5_use_date_range", False),
            key="_tab5_use_date_range_cb"
        )
        st.session_state["_tab5_use_date_range"] = use_date_range

        with st.form("master_stock_search", enter_to_submit=True):
            col1, col2 = st.columns(2)
            master_start = col1.date_input(
                "查詢起日", key="master_stock_start",
                disabled=not use_date_range
            )
            master_end = col2.date_input(
                "查詢迄日", key="master_stock_end",
                disabled=not use_date_range
            )

            c_input, c_match = st.columns([3, 1])
            with c_input:
                master_powder = st.text_input("色母編號（留空=全部）", key="master_powder")
            with c_match:
                master_match_mode = st.selectbox(
                    "匹配模式", ["部分匹配", "精準匹配"],
                    index=0, key="master_match_mode"
                )

            b1, b2 = st.columns(2)
            submit_master_query = b1.form_submit_button("計算色母庫存")
            submit_master_all   = b2.form_submit_button("顯示全部色母")

        if submit_master_query or submit_master_all:

            # ★ 核心修復：不勾選時強制 None，不用 date_input 的預設值
            query_start = master_start if use_date_range else None
            query_end   = master_end   if use_date_range else None

            powder_keyword = "" if submit_master_all else master_powder.strip()

            # ── Step 1: 色母編號清單 ──
            df_color_local = st.session_state.get("df_color", pd.DataFrame()).copy()

            if (df_color_local.empty
                    or "色粉編號"  not in df_color_local.columns
                    or "色粉類別" not in df_color_local.columns):
                st.warning("⚠️ 缺少色粉管理資料，請先至「色粉管理」建立色母資料。")
                master_ids_all = set()
            else:
                master_ids_all = set(
                    df_color_local[
                        df_color_local["色粉類別"].astype(str).str.strip() == "色母"
                    ]["色粉編號"].astype(str).str.strip().tolist()
                )

            if not master_ids_all and not df_color_local.empty:
                st.warning("⚠️ 色粉管理中沒有「色母」類別的資料。")

            if powder_keyword:
                if master_match_mode == "精準匹配":
                    master_ids_filtered = {p for p in master_ids_all if p == powder_keyword}
                else:
                    master_ids_filtered = {
                        p for p in master_ids_all if powder_keyword.upper() in p.upper()
                    }
            else:
                master_ids_filtered = master_ids_all

            if master_ids_all and not master_ids_filtered:
                st.warning(f"⚠️ 找不到符合「{powder_keyword}」的色母編號。")

            # ── Step 2: 生產單 ──
            from utils.production_inventory import active_production_orders
            df_order_local = active_production_orders(st.session_state.get("df_order", pd.DataFrame()))

            if not df_order_local.empty:
                df_order_local["生產日期_dt"] = pd.to_datetime(
                    df_order_local.get("生產日期", pd.Series(dtype=str)),
                    errors="coerce"
                ).dt.normalize()

            # ── Step 3: 配方管理 ──
            df_recipe_local = st.session_state.get("df_recipe", pd.DataFrame()).copy()

            for c in [f"色粉編號{i}" for i in range(1, 9)] + \
                     [f"色粉重量{i}" for i in range(1, 9)] + \
                     ["配方編號", "配方類別", "原始配方"]:
                if c not in df_recipe_local.columns:
                    df_recipe_local[c] = ""

            def normalize_recipe_id(raw_val):
                return fix_leading_zero(clean_powder_id(str(raw_val or "")))

            # ── Step 4: 建立「配方 → 含哪些色母及用量」快取 ──
            # key = 配方編號（附加配方用原始配方ID）
            recipe_powder_map = {}

            for _, rec in df_recipe_local.iterrows():
                rid = str(rec.get("配方編號", "")).strip()
                if not rid:
                    continue
                cat = str(rec.get("配方類別", "")).strip()
                key_rid = str(rec.get("原始配方", "")).strip() if cat == "附加配方" else rid
                key_rid = normalize_recipe_id(key_rid)
                if not key_rid:
                    continue

                for i in range(1, 9):
                    pid = str(rec.get(f"色粉編號{i}", "")).strip()
                    if not pid or pid not in master_ids_all:
                        continue
                    try:
                        pw = float(rec.get(f"色粉重量{i}", 0) or 0)
                    except Exception:
                        pw = 0.0
                    if pw > 0:
                        recipe_powder_map.setdefault(key_rid, []).append((pid, pw))

            # ── Step 5: 預計算每張生產單的色母用量 ──
            # (date_dt, pid, usage_g)
            order_usage_records = []

            if not df_order_local.empty:
                for _, order in df_order_local.iterrows():
                    order_date_dt = order.get("生產日期_dt")
                    if pd.isna(order_date_dt):
                        order_date_dt = pd.to_datetime(order.get("建立時間", ""), errors="coerce")
                        if pd.isna(order_date_dt):
                            continue
                        order_date_dt = order_date_dt.normalize()

                    recipe_id = normalize_recipe_id(order.get("配方編號", ""))
                    if not recipe_id or recipe_id not in recipe_powder_map:
                        continue

                    packs_total_kg = calc_packs_total_kg(order)

                    if packs_total_kg <= 0:
                        continue

                    pid_usage = {}
                    for pid, pw in recipe_powder_map[recipe_id]:
                        pid_usage[pid] = pid_usage.get(pid, 0.0) + pw * packs_total_kg

                    for pid, usage_g in pid_usage.items():
                        if usage_g > 0:
                            order_usage_records.append((order_date_dt, pid, usage_g))

            # ── Step 6: 庫存記錄 ──
            try:
                df_stock_local = pd.DataFrame(list_inventory_movements(DATABASE_CONFIG))
            except Exception:
                df_stock_local = pd.DataFrame()

            if not df_stock_local.empty:
                raw_date  = pd.to_datetime(
                    df_stock_local.get("日期",    pd.Series(dtype=str)), errors="coerce"
                )
                raw_dtime = pd.to_datetime(
                    df_stock_local.get("日期時間", pd.Series(dtype=str)), errors="coerce"
                )
                df_stock_local["日期_dt"]  = raw_dtime.combine_first(raw_date)
                df_stock_local["數量_g"]   = df_stock_local.apply(
                    lambda r: to_grams(r.get("數量", 0), r.get("單位", "g")), axis=1
                )
                df_stock_local["色粉編號"] = df_stock_local["色粉編號"].astype(str).str.strip()
                df_stock_local["類型"] = df_stock_local.get("類型", "").astype(str).str.strip()

            # ── Step 7: 逐色母計算 ──
            today_dt = pd.Timestamp.today().normalize()

            # ★ 查詢結束點：有指定用指定日，否則用今天
            range_end_global = pd.Timestamp(query_end).normalize() if query_end else today_dt

            stock_summary = []

            for pid in sorted(master_ids_filtered):

                # 7a. 期初庫存
                ini_value = 0.0
                ini_dt    = pd.Timestamp.min
                ini_note  = "無期初記錄"

                if not df_stock_local.empty:
                    df_pid = df_stock_local[df_stock_local["色粉編號"] == pid]
                    df_ini = df_pid[df_pid["類型"].astype(str).str.strip() == "初始"]
                    if not df_ini.empty:
                        latest_ini = pd.Series(
                            latest_initial_inventory_record(df_ini.to_dict("records"))
                        )
                        ini_value  = latest_ini["數量_g"]
                        ini_dt_raw = latest_ini["日期_dt"]
                        ini_dt     = ini_dt_raw if pd.notna(ini_dt_raw) else pd.Timestamp.min
                        ini_remark = str(latest_ini.get("備註", "")).strip()
                        if ini_dt != pd.Timestamp.min:
                            ini_note = f"期初：{ini_dt.strftime('%Y/%m/%d')}"
                        else:
                            raw_str  = str(latest_ini.get("日期", "")).strip()
                            ini_note = f"期初：{raw_str[:10]}" if raw_str else "期初：—"
                        if ini_remark:
                            ini_note = f"{ini_note} | {ini_remark}"
                else:
                    df_pid = pd.DataFrame()

                # 7b. 計算起點與結束點
                # ─────────────────────────────────────────────────────
                # 有期初記錄：
                #   range_start = max(期初日, 查詢起日)
                #   若期初日 > 查詢結束日 → 期初庫存=0、進貨=0、用量=0、期末=0
                # 無期初記錄：
                #   range_start = 查詢起日（無指定則不限）
                #   期初庫存 = 0，但進貨與用量照常計算，期末可為負
                # ─────────────────────────────────────────────────────
                ini_dt_norm = ini_dt.normalize() if ini_dt != pd.Timestamp.min else pd.Timestamp.min
                has_ini = (ini_dt_norm != pd.Timestamp.min)

                range_end = range_end_global

                # qs_dt = 查詢起日（含當天）；ini_dt_norm = 期初日（嚴格大於）
                qs_dt = pd.Timestamp(query_start).normalize() if query_start else None

                if has_ini and ini_dt_norm > range_end:
                    # 期初日在查詢結束後 → 整段為 0
                    stock_summary.append({
                        "色母編號": pid,
                        "期初庫存": format_usage(0),
                        "區間進貨": format_usage(0),
                        "區間用量": format_usage(0),
                        "期末庫存": format_usage(0),
                        "備註": f"期初（{ini_dt.strftime('%Y/%m/%d')}）在查詢區間結束後",
                    })
                    continue

                # 7c. 進貨量
                # 嚴格大於期初日（避免重算期初當天）AND 大於等於查詢起日（含當天）
                in_qty = 0.0
                if not df_pid.empty:
                    purchase_types = {"進貨", "新增庫存"}
                    mask_in = df_pid["類型"].astype(str).str.strip().isin(purchase_types)
                    if has_ini:
                        mask_in &= df_pid["日期_dt"].dt.normalize() > ini_dt_norm
                    if qs_dt is not None:
                        mask_in &= df_pid["日期_dt"].dt.normalize() >= qs_dt
                    mask_in &= df_pid["日期_dt"].dt.normalize() <= range_end
                    in_qty = df_pid[mask_in]["數量_g"].sum()

                # 7d. 生產用量
                # 嚴格大於期初日 AND 大於等於查詢起日（含當天）
                usage_qty = 0.0
                for rec_date, rec_pid, rec_usage in order_usage_records:
                    if rec_pid != pid:
                        continue
                    if has_ini and rec_date <= ini_dt_norm:
                        continue
                    if qs_dt is not None and rec_date < qs_dt:
                        continue
                    if rec_date > range_end:
                        continue
                    usage_qty += rec_usage

                # 7e. 期末庫存
                final_g = ini_value + in_qty - usage_qty
                st.session_state.setdefault("last_final_stock", {})[pid] = final_g

                stock_summary.append({
                    "色母編號": pid,
                    "期初庫存": format_usage(ini_value),
                    "區間進貨": format_usage(in_qty),
                    "區間用量": format_usage(usage_qty),
                    "期末庫存": format_usage(final_g),
                    "備註":     ini_note,
                })

            st.session_state["master_stock_query_result"] = stock_summary

        # ── 顯示結果 ──
        cached = st.session_state.get("master_stock_query_result")
        if cached is not None:
            df_result = pd.DataFrame(cached)
            if df_result.empty:
                render_empty_state("查無符合條件的色母庫存資料")
            else:
                # 只顯示另一存放地點的個別數量，不併入廠內色母庫存計算。
                carwash_balances = _calculate_carwash_inventory_balances(
                    list_carwash_inventory_movements(DATABASE_CONFIG)
                )
                carwash_quantity_labels = {
                    product_id: f"{format_optional_decimals(quantity)} {unit}"
                    for product_id, (quantity, unit) in carwash_balances.items()
                }
                df_result["洗車廠數量"] = df_result["色母編號"].map(
                    lambda powder_id: carwash_quantity_labels.get(
                        str(powder_id).strip().casefold(), ""
                    )
                )
                st.dataframe(
                    df_result,
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "色母編號": st.column_config.TextColumn("色母編號", width="medium"),
                        "期初庫存": st.column_config.TextColumn("期初庫存", width="small"),
                        "區間進貨": st.column_config.TextColumn("區間進貨", width="small"),
                        "區間用量": st.column_config.TextColumn("區間用量", width="small"),
                        "期末庫存": st.column_config.TextColumn("期末庫存", width="small"),
                        "備註":     st.column_config.TextColumn("備註",     width="medium"),
                        "洗車廠數量": st.column_config.TextColumn("洗車廠數量", width="small"),
                    },
                )
                st.caption("🌟 條件：色粉管理「色粉類別」= 色母")
                st.caption("📅 期末庫存 = 期初庫存 + 期初後進貨 − 期初後用量")
                if use_date_range:
                    st.caption(f"📅 查詢區間：{master_start} ～ {master_end}")
                else:
                    st.caption("📅 未指定日期區間，計算截至今日的累積庫存")

    # ====================================================================
    # Tab 4：色粉用量排行榜
    # ====================================================================
    # ✅ 優化重點：
    #   1. 全程使用 session_state 的 df_order / df_recipe，不重讀 Sheet
    #   2. 排行結果快取到 session_state["rank_result"]，相同條件不重算
    # ====================================================================
    if inventory_view == "rank":

        col1, col2, suffix_col = st.columns([1, 1, 1.2], vertical_alignment="bottom")
        rank_start = col1.date_input("開始日期（排行榜）", key="rank_start_date")
        rank_end   = col2.date_input("結束日期（排行榜）", key="rank_end_date")
        show_rank_suffixes = suffix_col.toggle(
            "顯示尾數為 01／001 的色粉", value=True, key="rank_show_01_001",
        )

        if st.button("生成排行榜", key="btn_powder_rank"):

            rank_signature = f"{rank_start}|{rank_end}"
            if st.session_state.get("rank_signature") == rank_signature and \
               st.session_state.get("rank_result") is not None:
                # 相同條件 → 直接跳到顯示（不重算）
                pass
            else:
                # ── 純記憶體計算，不打 API ──
                df_order_copy  = df_order.copy()
                df_recipe_copy = df_recipe.copy()

                powder_cols = [f"色粉編號{i}" for i in range(1, 9)]
                weight_cols = [f"色粉重量{i}" for i in range(1, 9)]
                for c in powder_cols + weight_cols + ["配方編號", "配方類別", "原始配方"]:
                    if c not in df_recipe_copy.columns:
                        df_recipe_copy[c] = ""

                if "生產日期" in df_order_copy.columns:
                    df_order_copy["生產日期"] = pd.to_datetime(df_order_copy["生產日期"], errors="coerce")
                else:
                    df_order_copy["生產日期"] = pd.NaT

                orders_in_range = df_order_copy[
                    df_order_copy["生產日期"].notna() &
                    (df_order_copy["生產日期"] >= pd.to_datetime(rank_start)) &
                    (df_order_copy["生產日期"] <= pd.to_datetime(rank_end))
                ]

                pigment_usage = {}

                for _, order in orders_in_range.iterrows():
                    order_recipe_id = str(order.get("配方編號", "")).strip()
                    if not order_recipe_id:
                        continue

                    recipe_rows = []
                    main_df = df_recipe_copy[df_recipe_copy["配方編號"].astype(str) == order_recipe_id]
                    if not main_df.empty:
                        recipe_rows.append(main_df.iloc[0].to_dict())
                    add_df = df_recipe_copy[
                        (df_recipe_copy["配方類別"] == "附加配方") &
                        (df_recipe_copy["原始配方"].astype(str) == order_recipe_id)
                    ]
                    if not add_df.empty:
                        recipe_rows.extend(add_df.to_dict("records"))

                    packs_total = calc_packs_total_kg(order)

                    if packs_total <= 0:
                        continue

                    for rec in recipe_rows:
                        for i in range(1, 9):
                            pid = str(rec.get(f"色粉編號{i}", "")).strip()
                            try:
                                pw = float(rec.get(f"色粉重量{i}", 0) or 0)
                            except Exception:
                                pw = 0.0
                            if pid and pw > 0:
                                pigment_usage[pid] = pigment_usage.get(pid, 0.0) + pw * packs_total

                df_rank = pd.DataFrame([
                    {"色粉編號": k, "總用量_g": v} for k, v in pigment_usage.items()
                ])
                if not df_rank.empty:
                    df_rank = df_rank.sort_values("總用量_g", ascending=False).reset_index(drop=True)
                    df_rank["總用量"] = df_rank["總用量_g"].map(format_usage)
                    df_rank = df_rank[["色粉編號", "總用量"]]

                # 快取
                st.session_state["rank_result"]    = df_rank
                st.session_state["rank_signature"] = rank_signature
                st.session_state["rank_pigment"]   = pigment_usage

        # ── 顯示（快取）──
        df_rank = st.session_state.get("rank_result")
        pigment_usage = st.session_state.get("rank_pigment", {})
        if df_rank is not None and not df_rank.empty and not show_rank_suffixes:
            df_rank = df_rank[
                ~df_rank["色粉編號"].astype(str).str.strip().str.endswith(("01", "001"))
            ]

        if df_rank is not None:
            if not df_rank.empty:
                st.dataframe(customer_display.frame(df_rank), use_container_width=True, hide_index=True)
                from decimal import Decimal, ROUND_HALF_UP

                export_rank = df_rank[["色粉編號"]].copy()
                export_rank["總用量(kg)"] = export_rank["色粉編號"].map(
                    lambda powder_id: (Decimal(str(pigment_usage[powder_id])) / 1000).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP,
                    )
                )
                csv = export_rank.to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    label="⬇️ 下載排行榜 CSV",
                    data=csv,
                    file_name=f"powder_rank_{st.session_state.get('rank_start_date')}_{st.session_state.get('rank_end_date')}.csv",
                    mime="text/csv"
                )
            else:
                render_empty_state("查無用量資料")

    # ====================================================================
    # Tab 5：色粉用量查詢
    # ====================================================================
    # ✅ 優化重點：
    #   1. 全程使用 session_state 的 df_order / df_recipe，不重讀 Sheet
    #   2. 結果快取到 session_state["tab4_usage_result"]，相同條件不重算
    # ====================================================================
    if inventory_view == "usage":

        with st.form("pigment_usage_search", enter_to_submit=True):
            st.markdown("**🔍 色粉用量查詢**")

            cols = st.columns(4)
            powder_inputs_raw = []
            for i in range(4):
                val = cols[i].text_input(f"色粉編號{i+1}", key=f"usage_color_{i}")
                if val.strip():
                    powder_inputs_raw.append(val.strip())

            col1, col2 = st.columns(2)
            start_date = col1.date_input("開始日期", key="usage_start_date")
            end_date   = col2.date_input("結束日期",  key="usage_end_date")

            submit_t4 = st.form_submit_button("查詢用量")

        if submit_t4:
            powder_inputs = powder_inputs_raw

            if not powder_inputs:
                st.warning("⚠️ 請至少輸入一個色粉編號")
                st.stop()

            t4_signature = f"{'|'.join(powder_inputs)}|{start_date}|{end_date}"
            if (st.session_state.get("tab4_signature") == t4_signature and
                    st.session_state.get("tab4_usage_result") is not None):
                pass  # 相同條件 → 直接顯示快取
            else:
                results = []
                # ── 純記憶體計算，不打 API ──
                df_order_local  = df_order.copy()
                df_recipe_local = df_recipe.copy()

                powder_cols = [f"色粉編號{i}" for i in range(1, 9)]
                for c in powder_cols + ["配方編號", "配方類別", "原始配方", "配方名稱", "顏色", "客戶名稱"]:
                    if c not in df_recipe_local.columns:
                        df_recipe_local[c] = ""

                if "生產日期" in df_order_local.columns:
                    df_order_local["生產日期"] = pd.to_datetime(df_order_local["生產日期"], errors="coerce")
                else:
                    df_order_local["生產日期"] = pd.NaT

                def recipe_display_name(rec):
                    name = str(rec.get("配方名稱", "")).strip()
                    if name:
                        return name
                    rid   = str(rec.get("配方編號", "")).strip()
                    color = str(rec.get("顏色",     "")).strip()
                    cust  = str(rec.get("客戶名稱", "")).strip()
                    if color or cust:
                        return f"{rid} ({' / '.join([p for p in [color, cust] if p])})"
                    return rid

                for powder_id in powder_inputs:
                    powder_id_clean = powder_id.strip()
                    powder_kw = powder_id_clean.lower()
                    total_usage_g = 0.0
                    monthly_usage = {}

                    # 候選配方：與庫存查詢一致，採「完整色粉編號」命中；
                    # 避免輸入 S 時把 AS、S-01 等包含 S 的色粉也算入 S。
                    if not df_recipe_local.empty:
                        mask = df_recipe_local[powder_cols].astype(str).apply(
                            lambda row: any(str(v).strip().lower() == powder_kw for v in row.values),
                            axis=1
                        )
                        candidate_ids = set(df_recipe_local[mask]["配方編號"].astype(str).str.strip().tolist())
                    else:
                        candidate_ids = set()

                    start_dt = pd.to_datetime(start_date)
                    end_dt = pd.to_datetime(end_date) + pd.Timedelta(days=1)
                    orders_in_range = df_order_local[
                        df_order_local["生產日期"].notna() &
                        (df_order_local["生產日期"] >= start_dt) &
                        (df_order_local["生產日期"] < end_dt)
                    ]

                    for _, order in orders_in_range.iterrows():
                        order_recipe_id = str(order.get("配方編號", "")).strip()
                        if not order_recipe_id:
                            continue

                        recipe_rows = []
                        main_df = df_recipe_local[df_recipe_local["配方編號"].astype(str).str.strip() == order_recipe_id]
                        if not main_df.empty:
                            recipe_rows.append(main_df.iloc[0].to_dict())
                        add_df = df_recipe_local[
                            (df_recipe_local["配方類別"].astype(str).str.strip() == "附加配方") &
                            (df_recipe_local["原始配方"].astype(str).str.strip() == order_recipe_id)
                        ]
                        if not add_df.empty:
                            recipe_rows.extend(add_df.to_dict("records"))

                        packs_total = calc_packs_total_kg(order)

                        if packs_total <= 0:
                            continue

                        order_total = 0.0
                        sources_main, sources_add = set(), set()

                        for rec in recipe_rows:
                            rec_id = str(rec.get("配方編號", "")).strip()

                            # ── 合計類別命中 ──
                            rec_total_type = str(rec.get("合計類別", "")).strip()
                            if rec_total_type.upper() == powder_kw.upper():
                                try:
                                    net_weight = float(rec.get("淨重", 0) or 0)
                                except Exception:
                                    net_weight = 0.0
                                powder_sum = sum(
                                    float(rec.get(f"色粉重量{i}", 0) or 0)
                                    for i in range(1, 9)
                                )
                                remainder = net_weight - powder_sum
                                if remainder > 0:
                                    contrib = remainder * packs_total
                                    order_total += contrib
                                    name = recipe_display_name(rec)
                                    sources_main.add(name)
                                continue

                            if rec_id not in candidate_ids:
                                continue
                                
                            pvals = [str(rec.get(f"色粉編號{i}", "")).strip() for i in range(1, 9)]
                            match_indexes = [
                                i for i, pval in enumerate(pvals, start=1)
                                if pval.strip().lower() == powder_kw
                            ]
                            if not match_indexes:
                                continue
                            contrib = 0.0
                            for idx_r in match_indexes:
                                try:
                                    pw = float(rec.get(f"色粉重量{idx_r}", 0) or 0)
                                except Exception:
                                    pw = 0.0
                                if pw > 0:
                                    contrib += pw * packs_total
                            if contrib <= 0:
                                continue
                            order_total += contrib
                            name = recipe_display_name(rec)
                            if str(rec.get("配方類別", "")).strip() == "附加配方":
                                sources_add.add(name)
                            else:
                                sources_main.add(name)

                        if order_total <= 0:
                            continue

                        od = order["生產日期"]
                        if pd.isna(od):
                            continue
                        month_key = od.strftime("%Y/%m")
                        if month_key not in monthly_usage:
                            monthly_usage[month_key] = {
                                "usage": 0.0, "main_recipes": set(), "additional_recipes": set()
                            }
                        monthly_usage[month_key]["usage"] += order_total
                        monthly_usage[month_key]["main_recipes"].update(sources_main)
                        monthly_usage[month_key]["additional_recipes"].update(sources_add)
                        total_usage_g += order_total

                    for month in sorted(monthly_usage.keys()):
                        data    = monthly_usage[month]
                        usage_g = data["usage"]
                        if usage_g <= 0:
                            continue
                        per        = pd.Period(month, freq="M")
                        disp_start = max(start_date, per.start_time.date())
                        disp_end   = min(end_date,   per.end_time.date())
                        date_disp  = (
                            month
                            if (disp_start == per.start_time.date() and disp_end == per.end_time.date())
                            else f"{disp_start.strftime('%Y/%m/%d')}~{disp_end.strftime('%m/%d')}"
                        )
                        results.append({
                            "色粉編號":      powder_id,
                            "來源區間":      date_disp,
                            "月用量":        format_usage(usage_g),
                            "主配方來源":    ", ".join(sorted(data["main_recipes"])),
                            "附加配方來源":  ", ".join(sorted(data["additional_recipes"])),
                        })

                    results.append({
                        "色粉編號": powder_id, "來源區間": "總用量",
                        "月用量": format_usage(total_usage_g),
                        "主配方來源": "", "附加配方來源": ""
                    })

                st.session_state["tab4_usage_result"] = results
                st.session_state["tab4_signature"]    = t4_signature

        # ── 顯示（快取結果）──
        cached_t4 = st.session_state.get("tab4_usage_result")
        if cached_t4 is not None:
            if not cached_t4:  # 空列表 / 無資料
                render_empty_state("查無符合條件的用量資料")
            else:
                df_usage = pd.DataFrame(cached_t4)

                def highlight_total_row(s):
                    return [
                        "font-weight:bold; background-color:#333333; color:white"
                        if (s.name in df_usage.index and
                            df_usage.loc[s.name, "來源區間"] == "總用量" and
                            col_n in ["色粉編號", "來源區間", "月用量"])
                        else ""
                        for col_n in s.index
                    ]

                styled = df_usage.style.apply(highlight_total_row, axis=1)
                st.dataframe(customer_display.frame(styled), use_container_width=True, hide_index=True)

# ======== 洗車廠庫存分頁 =========
elif menu == "洗車廠庫存":

    st.markdown("""
    <style>
    div.block-container { padding-top: 5px; }
    </style>
    """, unsafe_allow_html=True)

    st.caption("ℹ️ Turso 是洗車廠庫存正式資料來源；Google Sheet 僅為同步副本。")
    carwash_headers = [
        "類型", "初始庫存日期", "初始數量", "貨品編號", "入庫日期", "出庫日期",
        "數量", "單位", "登記人", "備註", "_sync_id"
    ]

    if st.session_state.get("carwash_toast"):
        st.toast(
            st.session_state["carwash_toast"].get("msg", ""),
            icon=st.session_state["carwash_toast"].get("icon", "ℹ️")
        )
        st.session_state.pop("carwash_toast", None)

    from utils.carwash_product_repository import list_carwash_aliases, canonical_name
    from utils.carwash_query import carwash_query_rows, group_carwash_rows
    from utils.carwash_merge_ui import render_carwash_merge
    carwash_aliases = list_carwash_aliases(DATABASE_CONFIG)
    alias_signature = repr(carwash_aliases)
    if st.session_state.get("cw_alias_signature") != alias_signature:
        st.session_state.pop("cw_inventory_result_df", None)
        st.session_state.pop("cw_inventory_result_message", None)
        st.session_state["cw_alias_signature"] = alias_signature
    carwash_movements = list_carwash_inventory_movements(DATABASE_CONFIG)
    df_carwash = pd.DataFrame([{
        "類型": item["movement_type"], "初始庫存日期": item["initial_date"] or "",
        "初始數量": item["initial_quantity"] if item["initial_quantity"] is not None else "",
        "貨品編號": item["product_id"], "入庫日期": item["inbound_date"] or "",
        "出庫日期": item["outbound_date"] or "",
        "數量": item["quantity"] if item["quantity"] is not None else "",
        "單位": item["unit"], "登記人": item["registrar"] or "",
        "備註": item["notes"] or "", "_sync_id": item["movement_id"],
    } for item in carwash_movements], columns=carwash_headers).fillna("")

    carwash_save_notice = st.session_state.pop("cw_save_notice", None)
    if carwash_save_notice:
        show_carwash_save_notice(carwash_save_notice, carwash_movements, aliases=carwash_aliases)

    def _to_date(s):
        return pd.to_datetime(s, errors="coerce").date() if str(s).strip() else None

    def _to_float(v):
        try:
            return float(v)
        except Exception:
            return 0.0

    def _normalize_product_name(value):
        return re.sub(r"[^A-Z0-9]", "", str(value).upper().strip())

    def _is_similar_product_name(current_name, existing_name):
        cur_norm = _normalize_product_name(current_name)
        ex_norm = _normalize_product_name(existing_name)
        if not cur_norm or not ex_norm or cur_norm == ex_norm:
            return False
        return (cur_norm in ex_norm) or (ex_norm in cur_norm)



    tab_c1, tab_c2, tab_c3, tab_c4, tab_c5 = st.tabs([
        "洗車廠初始庫存",
        "入/出庫登錄",
        "洗車廠庫存查詢",
        "資料修改",
        "編號合併"
    ])

    with tab_c5:
        render_carwash_merge(DATABASE_CONFIG, carwash_movements, carwash_aliases)

    # ── Tab C1：初始庫存 ──
    with tab_c1:
        with st.form("carwash_initial_form"):
            c1, c2, c3 = st.columns([2, 1, 1])
            product_id = c1.text_input("貨品編號", key="cw_init_product_id").strip()
            init_date = c2.date_input("初始庫存日期", key="cw_init_date")
            registrar = c3.selectbox("登記人", ["德", "Q"], key="cw_init_registrar")

            c4, c5, c6 = st.columns([1, 1, 2])
            init_qty = c4.number_input("數量", min_value=0.0, step=1.0, key="cw_init_qty")
            init_unit = c5.selectbox("單位", ["KG", "包"], key="cw_init_unit")
            note = c6.text_input("備註", key="cw_init_note")

            submit_init = st.form_submit_button("💾 儲存初始庫存")

        if submit_init:
            if not product_id:
                st.warning("⚠️ 請輸入貨品編號")
            elif init_qty < 0:
                st.warning("⚠️ 數量不可小於 0")
            elif init_qty == 0:
                zero_confirm_key = "cw_init_zero_confirm"
                expected_signature = (
                    f"{product_id}|{init_date.strftime('%Y-%m-%d')}|"
                    f"{init_unit}|{registrar}|{note.strip()}"
                )
                if st.session_state.get(zero_confirm_key) == expected_signature:
                    st.session_state.pop(zero_confirm_key, None)
                    save_carwash_inventory_movement(DATABASE_CONFIG, {
                        "類型": "初始庫存", "初始庫存日期": init_date.strftime("%Y-%m-%d"),
                        "初始數量": init_qty, "貨品編號": product_id, "單位": init_unit,
                        "登記人": registrar, "備註": note,
                    }, create=True)
                    st.session_state["carwash_toast"] = {
                        "msg": f"✅ 已儲存 {product_id} 初始庫存：{init_qty} {init_unit}",
                        "icon": "📦"
                    }
                    st.rerun()
                else:
                    st.session_state[zero_confirm_key] = expected_signature
                    st.warning("⚠️ 數量為 0，請再次按下「💾 儲存初始庫存」確認資料無誤。")
                    st.stop()
            else:
                save_carwash_inventory_movement(DATABASE_CONFIG, {
                    "類型": "初始庫存", "初始庫存日期": init_date.strftime("%Y-%m-%d"),
                    "初始數量": init_qty, "貨品編號": product_id, "單位": init_unit,
                    "登記人": registrar, "備註": note,
                }, create=True)
                st.session_state["carwash_toast"] = {
                    "msg": f"✅ 已儲存 {product_id} 初始庫存：{init_qty} {init_unit}",
                    "icon": "📦"
                }
                st.rerun()

    # ── Tab C2：入/出庫登錄 ──
    with tab_c2:
        # ⚠️ 這個選單故意放在表單外面：它會決定下面日期欄位跟
        # 「同步轉廠內」checkbox 是否可以勾選/編輯，如果放在表單裡，
        # 選了「出庫」也要等表單送出才會生效，checkbox 會一直卡在舊的
        # disabled 狀態、看起來永遠點不動。
        type_col, in_date_col, out_date_col, existing_col = st.columns([1, 1, 1, 1.4])
        io_type = type_col.selectbox("出/入庫", ["入庫", "出庫"], key="cw_io_type")
        in_date = in_date_col.date_input("入庫日期", key="cw_in_date", disabled=(io_type == "出庫"))
        out_date = out_date_col.date_input("出庫日期", key="cw_out_date", disabled=(io_type == "入庫"))

        def fill_existing_carwash():
            chosen = st.session_state.get("cw_io_existing_name")
            if chosen and chosen != "自行輸入":
                st.session_state["cw_io_product_id"] = chosen

        existing_names = sorted({canonical_name(row["product_id"], carwash_aliases) for row in carwash_movements})
        existing_col.selectbox("帶入既有編號", ["自行輸入"] + existing_names,
                           key="cw_io_existing_name", on_change=fill_existing_carwash)
        with st.form("carwash_inout_form"):
            r1c1, r1c2, r1c3 = st.columns(3)
            io_product_id = r1c1.text_input("貨品編號", key="cw_io_product_id")
            io_qty = r1c2.number_input("數量", min_value=0.0, step=1.0, key="cw_io_qty")
            io_unit = r1c3.selectbox("單位", ["KG", "包"], key="cw_io_unit")

            registrar_col, note_col = st.columns([1, 2])
            io_registrar = registrar_col.selectbox("登記人", ["德", "Q"], key="cw_io_registrar")
            io_note = note_col.text_input("備註", key="cw_io_note")

            transfer_to_stock = st.toggle(
                "🔁 出庫後同步轉入廠內色粉庫存區（自動新增一筆「進貨」記錄到【庫存區】）",
                key="cw_io_transfer_to_stock",
                disabled=(io_type == "入庫"),
                help="僅「出庫」時可勾選；勾選後會以相同貨品編號與數量，在【庫存區】的庫存記錄中新增一筆類型為「進貨」的紀錄。若單位為「包」，因無法自動換算為 g/kg，請改到【庫存區】手動新增進貨記錄。"
            )

            submit_io    = st.form_submit_button("💾 儲存入/出庫")

        if io_product_id.strip() and canonical_name(io_product_id, carwash_aliases) != io_product_id.strip():
            st.info(f"{io_product_id.strip()} 已歸戶至 {canonical_name(io_product_id, carwash_aliases)}；原始登錄編號保留，查詢可合併顯示。")
        if submit_io:
            io_product_id = io_product_id.strip()
            if not io_product_id:
                st.warning("⚠️ 請輸入貨品編號")
            elif io_qty <= 0:
                st.warning("⚠️ 數量需大於 0")
            else:
                existing_product_ids = sorted({
                    str(v).strip() for v in df_carwash["貨品編號"].tolist()
                    if str(v).strip()
                })
                similar_ids = [
                    pid for pid in existing_product_ids
                    if _is_similar_product_name(io_product_id, pid)
                    and canonical_name(io_product_id, carwash_aliases) != canonical_name(pid, carwash_aliases)
                ]
                confirm_key = "cw_io_similar_confirm"
                if similar_ids:
                    confirm_signature = (
                        f"{io_type}|{io_product_id}|{io_qty}|{io_unit}|"
                        f"{io_registrar}|{io_note.strip()}|{'|'.join(similar_ids)}"
                    )
                    if st.session_state.get(confirm_key) != confirm_signature:
                        st.session_state[confirm_key] = confirm_signature
                        st.warning(
                            "⚠️ 偵測到相似貨品編號，請再次按下「💾 儲存入/出庫」確認："
                            + "、".join(similar_ids)
                        )
                        st.stop()
                st.session_state.pop(confirm_key, None)
                save_carwash_inventory_movement(DATABASE_CONFIG, {
                    "類型": io_type, "貨品編號": io_product_id,
                    "入庫日期": in_date.strftime("%Y-%m-%d") if io_type == "入庫" else "",
                    "出庫日期": out_date.strftime("%Y-%m-%d") if io_type == "出庫" else "",
                    "數量": io_qty, "單位": io_unit, "登記人": io_registrar, "備註": io_note,
                }, create=True)

                transfer_note = ""
                if io_type == "出庫" and transfer_to_stock:
                    if io_unit == "包":
                        st.warning("⚠️ 單位為「包」，無法自動換算轉入色粉庫存區，請至【庫存區】手動新增進貨記錄。")
                    else:
                        transfer_stock_note = "洗車廠出庫轉入" + (f"（{io_note}）" if io_note.strip() else "")
                        stock_field_map = {
                            "類型": "進貨",
                            "色粉編號": io_product_id,
                            "日期": out_date.strftime("%Y/%m/%d"),
                            "數量": io_qty,
                            "單位": "kg" if io_unit == "KG" else io_unit,
                            "廠商編號": "",
                            "廠商名稱": "",
                            "備註": transfer_stock_note,
                            "_sync_id": uuid.uuid4().hex,
                        }
                        create_inventory_movement(DATABASE_CONFIG, stock_field_map)
                        invalidate_inventory_caches()
                        transfer_note = f"，並已轉入色粉庫存區 +{io_qty:g} {stock_field_map['單位']}"

                st.session_state["carwash_toast"] = {
                    "msg": f"✅ 已登錄 {io_type}：{io_product_id} {io_qty} {io_unit}{transfer_note}",
                    "icon": "🧾"
                }
                st.session_state["cw_save_notice"] = {
                    "product_id": io_product_id, "movement_type": io_type,
                    "quantity": io_qty, "unit": io_unit,
                    "movement_date": (in_date if io_type == "入庫" else out_date).isoformat(),
                    "transfer_note": transfer_note,
                }
                st.rerun()
                
    # ── Tab C3：庫存查詢 ──
    with tab_c3:
        with st.form("cw_query_form"):
            c1, c2 = st.columns([5, 1])
            q_pid = c1.text_input("產品編號（留空顯示全部）", key="cw_query_pid")
    
            merged_view = st.selectbox("顯示方式", ["合併編號", "原編號明細"], key="cw_query_view") == "合併編號" if carwash_aliases else False
            show_zero_inventory = st.toggle(
                "顯示數量為 0 之庫存",
                value=False,
                key="cw_query_show_zero_inventory"
            )
    
            do_query = c2.form_submit_button("搜尋")
    
        if do_query:
            q_pid = q_pid.strip()
            st.session_state["cw_inventory_result_message"] = ""
    
            # 取得要查詢的 ID 清單
            if q_pid:
                pid_series = df_carwash["貨品編號"].astype(str).str.strip()
                query_ids = sorted({
                    pid for pid in pid_series.tolist()
                    if pid and q_pid.lower() in pid.lower()
                })
            else:
                query_ids = sorted({
                    str(v).strip() for v in df_carwash["貨品編號"].tolist()
                    if str(v).strip()
                })
    
            if merged_view and q_pid:
                roots = {canonical_name(pid, carwash_aliases) for pid in query_ids}
                roots.update(canonical_name(pid, carwash_aliases) for pid in df_carwash["貨品編號"].astype(str)
                             if q_pid.casefold() in canonical_name(pid, carwash_aliases).casefold())
                query_ids = sorted({str(pid).strip() for pid in df_carwash["貨品編號"]
                                    if canonical_name(pid, carwash_aliases) in roots})
            if not query_ids:
                st.session_state["cw_inventory_result_df"] = pd.DataFrame()
                st.session_state["cw_inventory_result_message"] = "目前沒有可查詢的洗車廠庫存資料。"
    
            else:
                result_df = carwash_query_rows(df_carwash, query_ids=query_ids)
                if merged_view:
                    result_df = group_carwash_rows(result_df, carwash_aliases)
    
                # A manual product search must explicitly show a zero balance.
                if q_pid:
                    zero_rows = result_df[result_df["_目前庫存數值"] == 0]
                    if not zero_rows.empty:
                        st.session_state["cw_inventory_result_message"] = "查詢結果：" + "；".join(
                            f"{row['產品編號']} 目前庫存：0 {row['單位']}"
                            for _, row in zero_rows.iterrows()
                        )
                elif not show_zero_inventory:
                    result_df = result_df[result_df["_目前庫存數值"] != 0]
    
                result_df = result_df.drop(columns=[column for column in result_df if column.startswith("_")], errors="ignore")
                st.session_state["cw_inventory_result_df"] = result_df

                if result_df.empty:
                    st.session_state["cw_inventory_result_message"] = "目前查無符合條件的資料（已隱藏庫存為 0 的產品）。"
    
        result_df = st.session_state.get("cw_inventory_result_df")

        if result_df is not None:
            if result_df.empty:
                render_empty_state(st.session_state.get("cw_inventory_result_message", "目前查無符合條件的資料"))

            else:
                if st.session_state.get("cw_inventory_result_message"):
                    st.info(st.session_state["cw_inventory_result_message"])
                styled_result_df = (
                    result_df.style
                    .map(
                        lambda _: "font-weight: 700;",
                        subset=["產品編號"],
                    )
                    .map(
                        lambda _: "background-color: rgba(255, 215, 0, 0.25); font-weight: 700; color: #ffffff; text-align: right;",
                        subset=["目前庫存"],
                    )
                )

                carwash_inventory_column_config = {
                    "產品編號": st.column_config.TextColumn("產品編號", width="small"),
                    "期初庫存": st.column_config.TextColumn("期初庫存", width="small"),
                    "區間入庫": st.column_config.TextColumn("區間入庫", width="small"),
                    "區間出庫": st.column_config.TextColumn("區間出庫", width="small"),
                    "目前庫存": st.column_config.TextColumn("目前庫存", width="small"),
                    "單位": st.column_config.TextColumn("單位", width="small"),
                    "出入庫歷程": st.column_config.TextColumn("出入庫歷程", width="large"),
                    "備註": st.column_config.TextColumn("備註", width="medium"),
                }

                st.dataframe(
                    customer_display.frame(styled_result_df),
                    use_container_width=True,
                    hide_index=True,
                    column_config=carwash_inventory_column_config,
                )

                export_csv = result_df.to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    "⬇️ 匯出庫存查詢 CSV",
                    data=export_csv,
                    file_name=f"carwash_inventory_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
                    mime="text/csv",
                    use_container_width=True,
                    key="cw_inventory_export_csv",
                )
                    
    # ── Tab C4：資料修改 ──
    with tab_c4:
        edit_tab1, edit_tab2 = st.tabs(["初始庫存修改", "出/入庫記錄修改"])

        with edit_tab1:
            init_df = df_carwash[df_carwash["類型"].astype(str).str.strip() == "初始庫存"].copy()

            if init_df.empty:
                st.info("目前沒有可修改的初始庫存資料。")
            else:
                init_df["sheet_idx"] = init_df.index
                init_df = init_df.reset_index(drop=True)
                init_df["row_no"] = init_df["sheet_idx"] + 2
                init_df["選擇標籤"] = init_df.apply(
                    lambda r: f"列 {r['row_no']}｜{str(r.get('貨品編號', '')).strip()}｜{str(r.get('初始庫存日期', '')).strip()}｜{str(r.get('初始數量', '')).strip()} {str(r.get('單位', '')).strip()}",
                    axis=1
                )

                selected_init_label = st.selectbox(
                    "選擇要修改的初始庫存記錄",
                    options=init_df["選擇標籤"].tolist(),
                    key="cw_edit_init_select"
                )

                selected_init_row = init_df[init_df["選擇標籤"] == selected_init_label].iloc[0]
                selected_init_date = _to_date(selected_init_row.get("初始庫存日期", "")) or datetime.now().date()
                selected_init_qty = _to_float(selected_init_row.get("初始數量", 0))

                with st.form("cw_edit_initial_form"):
                    c1, c2, c3 = st.columns([2, 1, 1])
                    edit_product_id = c1.text_input("貨品編號", value=str(selected_init_row.get("貨品編號", "")).strip())
                    edit_init_date = c2.date_input("初始庫存日期", value=selected_init_date)
                    edit_registrar = c3.selectbox(
                        "登記人",
                        ["德", "Q"],
                        index=0 if str(selected_init_row.get("登記人", "德")).strip() != "Q" else 1
                    )

                    c4, c5, c6 = st.columns([1, 1, 2])
                    edit_init_qty = c4.number_input("數量", min_value=0.0, value=float(selected_init_qty), step=1.0)
                    edit_init_unit = c5.selectbox(
                        "單位",
                        ["KG", "包"],
                        index=0 if str(selected_init_row.get("單位", "KG")).strip() != "包" else 1
                    )
                    edit_note = c6.text_input("備註", value=str(selected_init_row.get("備註", "")).strip())

                    submit_edit_init = st.form_submit_button("💾 儲存初始庫存修改")

                if submit_edit_init:
                    edit_product_id = edit_product_id.strip()
                    if not edit_product_id:
                        st.warning("⚠️ 貨品編號不可空白")
                    else:
                        save_carwash_inventory_movement(DATABASE_CONFIG, {
                            "_sync_id": selected_init_row["_sync_id"], "類型": "初始庫存",
                            "初始庫存日期": edit_init_date.strftime("%Y-%m-%d"),
                            "初始數量": edit_init_qty, "貨品編號": edit_product_id,
                            "單位": edit_init_unit, "登記人": edit_registrar, "備註": edit_note,
                        }, create=False)
                        st.session_state["carwash_toast"] = {
                            "msg": f"✅ 已更新初始庫存：{edit_product_id}",
                            "icon": "🛠️"
                        }
                        st.rerun()

        with edit_tab2:
            io_df = df_carwash[df_carwash["類型"].astype(str).str.strip().isin(["入庫", "出庫"])].copy()

            if io_df.empty:
                st.info("目前沒有可修改的出/入庫記錄。")
            else:
                io_df["sheet_idx"] = io_df.index
                io_df["row_no"] = io_df["sheet_idx"] + 2
                io_df["紀錄日期"] = io_df.apply(
                    lambda r: str(r.get("入庫日期", "")).strip() if str(r.get("類型", "")).strip() == "入庫"
                    else str(r.get("出庫日期", "")).strip(),
                    axis=1
                )
                # 修改區只保留日期最新的五筆；相同日期時，後建立的記錄排在前面。
                io_df["紀錄日期排序"] = pd.to_datetime(io_df["紀錄日期"], errors="coerce")
                io_df = (
                    io_df.sort_values(
                        ["紀錄日期排序", "sheet_idx"],
                        ascending=[False, False],
                        na_position="last",
                    )
                    .head(5)
                    .reset_index(drop=True)
                )
                io_df["選擇標籤"] = io_df.apply(
                    lambda r: f"列 {r['row_no']}｜{str(r.get('類型', '')).strip()}｜{str(r.get('貨品編號', '')).strip()}｜{str(r.get('紀錄日期', '')).strip()}｜{str(r.get('數量', '')).strip()} {str(r.get('單位', '')).strip()}",
                    axis=1
                )

                selected_io_label = st.selectbox(
                    "選擇要修改或刪除的出/入庫記錄（最近五筆）",
                    options=io_df["選擇標籤"].tolist(),
                    key="cw_edit_io_select"
                )
                st.caption("僅列出最近五筆出/入庫資料，並依紀錄日期由近到遠排列。")
                selected_io_row = io_df[io_df["選擇標籤"] == selected_io_label].iloc[0]
                selected_io_type = str(selected_io_row.get("類型", "入庫")).strip() or "入庫"
                selected_io_qty = _to_float(selected_io_row.get("數量", 0))
                selected_io_in_date = _to_date(selected_io_row.get("入庫日期", "")) or datetime.now().date()
                selected_io_out_date = _to_date(selected_io_row.get("出庫日期", "")) or datetime.now().date()

                with st.form("cw_edit_inout_form"):
                    c1, c2, c3, c4 = st.columns(4)
                    edit_io_type = c1.selectbox("出/入庫", ["入庫", "出庫"], index=0 if selected_io_type == "入庫" else 1)
                    edit_io_product_id = c2.text_input("貨品編號", value=str(selected_io_row.get("貨品編號", "")).strip())
                    edit_io_qty = c3.number_input("數量", min_value=0.0, value=float(selected_io_qty), step=1.0)
                    edit_io_unit = c4.selectbox(
                        "單位",
                        ["KG", "包"],
                        index=0 if str(selected_io_row.get("單位", "KG")).strip() != "包" else 1
                    )

                    c5, c6, c7, c8 = st.columns(4)
                    edit_io_in_date = c5.date_input("入庫日期", value=selected_io_in_date, disabled=(edit_io_type == "出庫"))
                    edit_io_out_date = c6.date_input("出庫日期", value=selected_io_out_date, disabled=(edit_io_type == "入庫"))
                    edit_io_registrar = c7.selectbox(
                        "登記人",
                        ["德", "Q"],
                        index=0 if str(selected_io_row.get("登記人", "德")).strip() != "Q" else 1
                    )
                    edit_io_note = c8.text_input("備註", value=str(selected_io_row.get("備註", "")).strip())
                    submit_edit_io = st.form_submit_button("💾 儲存出/入庫修改")

                if submit_edit_io:
                    edit_io_product_id = edit_io_product_id.strip()
                    if not edit_io_product_id:
                        st.warning("⚠️ 貨品編號不可空白")
                    elif edit_io_qty <= 0:
                        st.warning("⚠️ 數量需大於 0")
                    else:
                        save_carwash_inventory_movement(DATABASE_CONFIG, {
                            "_sync_id": selected_io_row["_sync_id"], "類型": edit_io_type,
                            "貨品編號": edit_io_product_id,
                            "入庫日期": edit_io_in_date.strftime("%Y-%m-%d") if edit_io_type == "入庫" else "",
                            "出庫日期": edit_io_out_date.strftime("%Y-%m-%d") if edit_io_type == "出庫" else "",
                            "數量": edit_io_qty, "單位": edit_io_unit,
                            "登記人": edit_io_registrar, "備註": edit_io_note,
                        }, create=False)
                        st.session_state["carwash_toast"] = {
                            "msg": f"✅ 已更新{edit_io_type}記錄：{edit_io_product_id}",
                            "icon": "🛠️"
                        }
                        st.rerun()

                st.divider()
                st.caption("刪除後會同步移除該筆資料，庫存數量也會重新計算；請只刪除確認為重覆新增的記錄。")
                confirm_delete_io = st.toggle(
                    "我確認這筆是重覆新增的資料",
                    key=f"cw_confirm_delete_io_{selected_io_row['_sync_id']}",
                )
                if st.button(
                    "🗑️ 刪除這筆出/入庫記錄",
                    type="primary",
                    disabled=not confirm_delete_io,
                    key=f"cw_delete_io_{selected_io_row['_sync_id']}",
                ):
                    archive_carwash_inventory_movement(
                        DATABASE_CONFIG,
                        selected_io_row["_sync_id"],
                        reason="使用者刪除重覆新增的出入庫資料",
                    )
                    st.session_state["carwash_toast"] = {
                        "msg": f"已刪除重覆的{selected_io_type}記錄：{str(selected_io_row.get('貨品編號', '')).strip()}",
                        "icon": "🗑️",
                    }
                    st.rerun()



def parse_formula_root(code):
    raw = clean_powder_id(code)
    m = re.match(r"^(\d+)([A-Z])$", raw)
    return m.group(1) if m else raw




def has_linked_order_record(formula_code):
    """僅檢查是否有對應生產單記錄（不含會計收款判斷）。"""
    try:
        df_order_chk = pd.DataFrame(list_production_orders(DATABASE_CONFIG))
    except Exception:
        return False
    if df_order_chk.empty or "配方編號" not in df_order_chk.columns:
        return False
    code = clean_powder_id(formula_code)
    hit = df_order_chk[df_order_chk["配方編號"].astype(str).map(clean_powder_id) == code]
    return not hit.empty

def to_roc_date_text(d):
    if not d:
        return ""
    if isinstance(d, str):
        dt = pd.to_datetime(d, errors="coerce")
    else:
        dt = pd.to_datetime(d)
    if pd.isna(dt):
        return ""
    return f"{dt.year - 1911:03d}/{dt.month:02d}/{dt.day:02d}"



if menu == "試色記錄分析":
    trial_cols = TRIAL_COLS
    materials = TRIAL_MATERIALS

    st.caption("ℹ️ Turso 是試色登錄正式資料來源；Google Sheet 僅為同步副本。")
    df_trial = trial_dataframe()
    if df_trial.empty:
        df_trial = pd.DataFrame(columns=trial_cols)
    for c in trial_cols:
        if c not in df_trial.columns:
            df_trial[c] = ""

    # 試色分析參數同樣由 Turso 保存，不再直接寫入試色參數 Sheet。
    param_map = get_trial_settings(DATABASE_CONFIG)

    threshold_default = int(float(param_map.get("收費門檻百分比", "20") or 20))
    min_samples_default = int(float(param_map.get("最小樣本數", "10") or 10))
    pending_days_default = int(float(param_map.get("未採購追蹤天數", "30") or 30))

    sub1, sub2, sub3 = st.tabs(["試色登錄", "記錄分析", "參數設定"])

    with sub1:
        pending_msgs = st.session_state.pop("trial_accounting_reminders", [])
        for _msg in pending_msgs:
            st.warning(_msg)
            st.toast("請確認這筆試色是否已轉成正式訂單", icon="🧾")

        t1, t2, t3 = st.tabs(["新增", "轉單確認", "封存／恢復"])
        with t1:
            with st.form("trial_add_form"):
                c1, c2, c3 = st.columns(3)
                formula_code = c1.text_input("配方編號").strip().upper()

                cust_df_form = customer_dataframe()
                if not cust_df_form.empty:
                    cust_df_form.columns = cust_df_form.columns.astype(str).str.strip()

                # 與「新增配方」相同格式：客戶編號 - 客戶簡稱
                cust_opts = [""]
                cust_map = {}
                if not cust_df_form.empty and "客戶編號" in cust_df_form.columns:
                    name_col = "客戶名稱" if "客戶名稱" in cust_df_form.columns else ("客戶簡稱" if "客戶簡稱" in cust_df_form.columns else None)
                    if name_col:
                        clean_cust = cust_df_form[["客戶編號", name_col]].copy().fillna("")
                        clean_cust["客戶編號"] = clean_cust["客戶編號"].astype(str).str.strip()
                        clean_cust[name_col] = clean_cust[name_col].astype(str).str.strip()
                        clean_cust = clean_cust[(clean_cust["客戶編號"] != "") | (clean_cust[name_col] != "")]
                        clean_cust = clean_cust.drop_duplicates(subset=["客戶編號", name_col])
                        for _, rr in clean_cust.iterrows():
                            cid = rr["客戶編號"]
                            cname = rr[name_col]
                            label = f"{cid} - {cname}" if cname else cid
                            cust_opts.append(label)
                            cust_map[label] = {"id": cid, "name": cname}

                selected_customer = customer_display.selectbox(c2,
                    "客戶編號",
                    cust_opts,
                    index=0,
                    key="trial_selected_customer",
                    help="可輸入客戶編號或名稱搜尋，下拉格式與新增配方一致。",
                )

                customer_id = ""
                customer_name_from_input = ""
                if selected_customer and selected_customer in cust_map:
                    customer_id = cust_map[selected_customer]["id"]
                    customer_name_from_input = cust_map[selected_customer]["name"]

                trial_date = c3.date_input("試色日期")
                c4, c5, c6, c7, c8 = st.columns(5)
                material = c4.selectbox("原料", materials)
                purchased = c5.selectbox("已轉單", ["否", "是"])
                date_precision = c6.selectbox("日期精度", ["精確", "僅年度"], index=0)
                backfill = c7.selectbox("歷史補登", ["否", "是"], index=0, help="歷史補登建議日期填該年度 1/1")
                purchase_date = c8.date_input("轉單日期", disabled=(purchased != "是"), key="trial_purchase_date")
                submitted = st.form_submit_button("💾 新增試色")

            if material in df_trial["原料"].values:
                last_code = df_trial[df_trial["原料"] == material]["配方編號"].dropna().astype(str).tail(1)
                if len(last_code):
                    st.caption(f"提示：原料 {material} 最後登錄編號：{last_code.iloc[0]}")

            show_trial_backfill_reference(df_trial)

            if submitted:
                if not formula_code or not customer_id:
                    st.warning("請填寫配方編號與客戶編號"); st.toast("請填寫必填欄位", icon="⚠️")
                elif formula_code in df_trial["配方編號"].astype(str).str.upper().values:
                    st.toast(f"配方編號 {formula_code} 已存在，請勿重複", icon="🚫")
                else:
                    recipe_df_check = pd.DataFrame(list_recipes(DATABASE_CONFIG))
                    if not recipe_df_check.empty and "配方編號" in recipe_df_check.columns:
                        existing_recipe_codes = set(recipe_df_check["配方編號"].astype(str).map(clean_powder_id))
                        if clean_powder_id(formula_code) in existing_recipe_codes:
                            st.warning(f"配方 {formula_code} 已存在於配方管理，請先確認是否要登錄為已轉單。")
                            st.toast("已在配方管理找到同編號，請人工確認轉單狀態", icon="⚠️")
                    cust_df = customer_dataframe()
                    cust_name = customer_name_from_input
                    if not cust_name and not cust_df.empty and "客戶編號" in cust_df.columns and "客戶名稱" in cust_df.columns:
                        hit = cust_df[cust_df["客戶編號"].astype(str).str.strip() == customer_id]
                        if not hit.empty:
                            cust_name = str(hit.iloc[0]["客戶名稱"]).strip()
                    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    record = {
                        "配方編號": formula_code,
                        "主配方編號": parse_formula_root(formula_code),
                        "客戶編號": customer_id,
                        "客戶名稱": cust_name,
                        "試色日期": trial_date.strftime("%Y-%m-%d"),
                        "日期精度": date_precision,
                        "歷史補登": backfill,
                        "原料": material,
                        "已採購": purchased,
                        "採購日期": purchase_date.strftime("%Y-%m-%d") if purchased == "是" else "",
                        "建立時間": now_text,
                        "更新時間": now_text,
                    }
                    try:
                        create_trial_record(DATABASE_CONFIG, record)
                        st.toast(f"已新增試色記錄：{formula_code}", icon="✅")
                        st.rerun()
                    except TrialError as exc:
                        st.error(str(exc))

        with t2:
            t2c1, t2c2 = st.columns(2)
            code_update = t2c1.text_input("要確認轉單的配方編號").strip().upper()
            manual_date = t2c2.date_input("轉單日期", key="manual_purchase_date")
            if st.button("✅ 確認轉單", use_container_width=True):
                try:
                    mark_trial_purchased(DATABASE_CONFIG, code_update, manual_date.strftime("%Y-%m-%d"))
                    st.toast(f"已確認轉單：{code_update}", icon="🧾")
                    st.info("已將這筆試色標記為客戶已轉單。")
                    st.rerun()
                except TrialError as exc:
                    st.warning(str(exc)); st.toast("轉單確認失敗", icon="⚠️")

        with t3:
            st.caption("封存會從 Sheet 副本移除資料，但 Turso 永久保留歷史；需要時可受控恢復。")
            lifecycle_df = trial_dataframe(include_inactive=True)
            active_trials = lifecycle_df[lifecycle_df["生命週期"] == "active"]
            inactive_trials = lifecycle_df[lifecycle_df["生命週期"] == "inactive"]
            archive_col, restore_col = st.columns(2)
            with archive_col:
                st.markdown("#### 封存有效記錄")
                archive_options = [""] + active_trials["_sync_id"].tolist()
                archive_id = customer_display.selectbox(st,
                    "選擇要封存的試色記錄", archive_options, key="trial_archive_id",
                    format_func=lambda value: "（請選擇）" if not value else (
                        lambda row: f"{row['配方編號']}｜{row['客戶名稱']}｜{row['試色日期']}"
                    )(active_trials[active_trials["_sync_id"] == value].iloc[0]),
                )
                archive_reason = st.text_input("封存原因", key="trial_archive_reason")
                archive_confirmation = st.text_input("請輸入 ARCHIVE", key="trial_archive_confirmation")
                if st.button(
                    "封存試色記錄", key="trial_archive_button", type="primary",
                    disabled=not archive_id or not archive_reason.strip() or archive_confirmation.strip() != "ARCHIVE",
                ):
                    try:
                        archive_trial_record(DATABASE_CONFIG, archive_id, reason=archive_reason)
                        st.toast("試色記錄已封存", icon="🗄️")
                        st.rerun()
                    except TrialError as exc:
                        st.error(str(exc))
            with restore_col:
                st.markdown("#### 恢復封存記錄")
                restore_options = [""] + inactive_trials["_sync_id"].tolist()
                restore_id = customer_display.selectbox(st,
                    "選擇要恢復的試色記錄", restore_options, key="trial_restore_id",
                    format_func=lambda value: "（請選擇）" if not value else (
                        lambda row: f"{row['配方編號']}｜{row['客戶名稱']}｜{row['停用原因']}"
                    )(inactive_trials[inactive_trials["_sync_id"] == value].iloc[0]),
                )
                restore_confirmation = st.text_input("請輸入 RESTORE", key="trial_restore_confirmation")
                if st.button(
                    "恢復試色記錄", key="trial_restore_button",
                    disabled=not restore_id or restore_confirmation.strip() != "RESTORE",
                ):
                    try:
                        restore_trial_record(DATABASE_CONFIG, restore_id)
                        st.toast("試色記錄已恢復", icon="♻️")
                        st.rerun()
                    except TrialError as exc:
                        st.error(str(exc))

    with sub2:
        st.markdown("<div style='background:#141a22;border:1px solid #2f3c4d;border-radius:10px;padding:10px 12px;margin-bottom:8px;font-size:13px;color:#9aa4b2;'>分析視圖（精簡版）：可依日期區間與客戶篩選，並切換是否納入歷史補登資料。</div>", unsafe_allow_html=True)
        c1, c2, c3 = st.columns([2,1,1])
        cust_df_q = customer_dataframe()
        cust_opts_q = [""]
        if not cust_df_q.empty and "客戶編號" in cust_df_q.columns:
            name_col_q = "客戶名稱" if "客戶名稱" in cust_df_q.columns else ("客戶簡稱" if "客戶簡稱" in cust_df_q.columns else None)
            if name_col_q:
                qq = cust_df_q[["客戶編號", name_col_q]].fillna("")
                for _, r in qq.iterrows():
                    cid = str(r["客戶編號"]).strip(); cn = str(r[name_col_q]).strip()
                    if cid or cn:
                        cust_opts_q.append(f"{cid} - {cn}" if cn else cid)
        selected_q_customer = customer_display.selectbox(c1, "客戶（可輸入編號或名稱搜尋）", cust_opts_q, index=0, key="analysis_customer_select")
        keyword = selected_q_customer.split(" - ",1)[0].strip() if selected_q_customer else ""
        dfv_seed = df_trial.copy()
        if not dfv_seed.empty and "試色日期" in dfv_seed.columns:
            seed_dates = pd.to_datetime(dfv_seed["試色日期"], errors="coerce").dropna()
            if len(seed_dates) > 0:
                default_start = seed_dates.min().date()
                default_end = datetime.now().date()
            else:
                default_start = datetime.now().date()
                default_end = datetime.now().date()
        else:
            default_start = datetime.now().date()
            default_end = datetime.now().date()

        start_d = c2.date_input("起日", key="analysis_start", value=default_start)
        end_d = c3.date_input("迄日", key="analysis_end", value=default_end)
        c3.caption(f"預設區間：{default_start} ~ {default_end}")
        include_backfill = st.toggle("分析包含歷史補登", value=True)

        dfv = df_trial.copy()
        rec_csv_df = pd.DataFrame(columns=["客戶顯示", "試色次數", "轉單筆數", "主配方數", "已轉單主配方數", "試色轉單率", "多次修色比例", "建議收費"])
        seg_csv = "".encode("utf-8-sig")
        pending_df = pd.DataFrame()
        show = pd.DataFrame()
        if not keyword:
            st.info("請先選擇客戶，分析資料將保持空白。")
        elif start_d > end_d:
            st.warning("起日不可晚於迄日"); st.toast("請調整日期區間", icon="⚠️")
        elif not dfv.empty:
            dfv["試色日期"] = pd.to_datetime(dfv["試色日期"], errors="coerce")
            dfv = dfv[(dfv["試色日期"] >= pd.to_datetime(start_d)) & (dfv["試色日期"] <= pd.to_datetime(end_d))]
            if keyword:
                m = dfv["客戶名稱"].astype(str).str.contains(keyword, case=False, na=False) | dfv["客戶編號"].astype(str).str.contains(keyword, case=False, na=False)
                dfv = dfv[m]
            if not include_backfill:
                if "歷史補登" in dfv.columns:
                    dfv = dfv[dfv["歷史補登"].astype(str) != "是"]
                if "日期精度" in dfv.columns:
                    dfv = dfv[dfv["日期精度"].astype(str) == "精確"]

            trial_recipe_count = dfv["主配方編號"].astype(str).replace("", pd.NA).dropna().nunique()
            trial_count = len(dfv)
            purchase_count = int((dfv["已採購"].astype(str) == "是").sum())
            root_counts = dfv["主配方編號"].astype(str).value_counts()
            grouped_root_count = int((root_counts > 1).sum())
            group_ratio = (grouped_root_count / trial_recipe_count * 100) if trial_recipe_count else 0
            group_count = dfv["主配方編號"].astype(str).replace("", pd.NA).dropna().nunique()
            group_purchase = dfv[dfv["已採購"].astype(str)=="是"]["主配方編號"].astype(str).replace("", pd.NA).dropna().nunique()

            st.markdown("<div style='background:#1a2330;border:1px solid #32465f;border-radius:10px;padding:8px 10px;margin:6px 0 8px 0;'>", unsafe_allow_html=True)
            k0, k1, k2, k3, k4 = st.columns(5)
            k0.metric("試色配方數", trial_recipe_count)
            k1.metric("試色次數", trial_count)
            k2.metric("轉單筆數", purchase_count)
            k3.metric("試色轉單率", f"{(purchase_count/trial_recipe_count*100):.1f}%" if trial_recipe_count else "0%")
            k4.metric("多次修色比例", f"{group_ratio:.1f}%")
            st.markdown("</div>", unsafe_allow_html=True)
            st.markdown("<div style='font-size:11px;color:#8a8a8a;'>ⓘ 試色轉單率＝轉單筆數 ÷ 試色配方數。ⓘ 多次修色比例＝有 A/B 等族群的主配方數 ÷ 試色配方數。</div>", unsafe_allow_html=True)

            dup_groups = dfv.groupby("主配方編號").size().reset_index(name="試色次數")
            dup_groups = dup_groups[dup_groups["試色次數"] > 1]
            if not dup_groups.empty:
                extra = int((dup_groups["試色次數"] - 1).sum())
                st.info(f"期間內有 {len(dup_groups)} 組主配方發生重複試色，額外增加 {extra} 次試色成本。")
                grp_tbl = dup_groups.rename(columns={"主配方編號":"族群主配方","試色次數":"族群筆數"})
                with st.expander("族群明細", expanded=False):
                    render_paginated_df(grp_tbl, "trial_grouped", page_size=5)

            st.markdown("<div style='background:#1f2b22;padding:8px 10px;border-radius:8px;color:#d8f3dc;font-size:14px;font-weight:600;margin:6px 0;'>原料別轉單率</div>", unsafe_allow_html=True)
            mat = dfv.groupby("原料").agg(
                試色筆數=("配方編號","count"),
                試色配方數=("主配方編號", lambda x: x.astype(str).replace("", pd.NA).dropna().nunique()),
                轉單筆數=("已採購", lambda x: (x.astype(str)=="是").sum())
            ).reset_index()
            mat["轉單率數值"] = (mat["轉單筆數"] / mat["試色筆數"] * 100).fillna(0)
            mat["轉單率"] = mat["轉單率數值"].round(1).astype(str) + "%"
            pie_df = mat[mat["試色筆數"] > 0].copy()
            if not pie_df.empty:
                st.vega_lite_chart(
                    pie_df,
                    {
                        "width": 240,
                        "height": 260,
                        "autosize": {"type": "fit", "contains": "padding"},
                        "padding": {"top": 30, "bottom": 46, "left": 12, "right": 12},
                        "mark": {"type": "arc", "innerRadius": 28, "outerRadius": 84},
                        "encoding": {
                            "theta": {"field": "試色筆數", "type": "quantitative"},
                            "color": {"field": "原料", "type": "nominal", "legend": {"title": "原料", "orient": "bottom", "columns": 4}},
                            "tooltip": [
                                {"field": "原料", "type": "nominal"},
                                {"field": "試色筆數", "type": "quantitative"},
                                {"field": "試色配方數", "type": "quantitative"},
                                {"field": "轉單筆數", "type": "quantitative"},
                                {"field": "轉單率", "type": "nominal"}
                            ],
                        },
                    },
                    use_container_width=True,
                )
            st.markdown(f"<div style='font-size:11px;color:#8a8a8a;'>ⓘ 試色配方數：{trial_recipe_count}（族群視為同一配方）。</div>", unsafe_allow_html=True)
            with st.expander("查看原料別表格", expanded=False):
                render_paginated_df(mat[["原料","試色筆數","試色配方數","轉單筆數","轉單率"]], "trial_mat", page_size=5)

            with st.expander("追蹤清單（含篩選與明細）", expanded=False):
                show_purchased = st.toggle("是否顯示已轉單", value=False, key="trial_show_purchased")
                track_df = dfv.copy()
                if not show_purchased:
                    track_df = track_df[track_df["已採購"].astype(str) != "是"]
                    if "歷史補登" in track_df.columns:
                        track_df = track_df[track_df["歷史補登"].astype(str) != "是"]
                    if "日期精度" in track_df.columns:
                        track_df = track_df[track_df["日期精度"].astype(str) == "精確"]
                pending_df = track_df.copy()
                if not pending_df.empty and "試色日期" in pending_df.columns:
                    pending_df["天數"] = (pd.Timestamp.now().normalize() - pd.to_datetime(pending_df["試色日期"], errors="coerce")).dt.days
                    pending_df = pending_df[pending_df["天數"].fillna(0) >= pending_days_default]
                for col in ["日期精度", "歷史補登", "採購日期", "客戶名稱", "原料", "主配方編號", "已採購"]:
                    if col not in pending_df.columns:
                        pending_df[col] = ""
                pending_df["試色日期"] = pd.to_datetime(pending_df["試色日期"], errors="coerce").dt.strftime("%Y-%m-%d")
                pending_df.loc[pending_df["已採購"].astype(str) != "是", "採購日期"] = ""

                if pending_df.empty:
                    st.caption("目前沒有符合條件的資料。")
                else:
                    render_paginated_df(
                        pending_df[["配方編號","主配方編號","客戶名稱","原料","試色日期","日期精度","歷史補登","已採購","採購日期"]]
                        .rename(columns={"已採購": "已轉單", "採購日期": "轉單日期"}),
                        "trial_detail", page_size=5,
                    )


            with st.expander("客戶月趨勢（近12月）", expanded=False):
                trend_df = dfv.copy()
                trend_df["月份"] = pd.to_datetime(trend_df["試色日期"], errors="coerce").dt.to_period("M").astype(str)
                monthly = trend_df.groupby("月份").agg(
                    試色配方數=("主配方編號", lambda x: x.astype(str).replace("", pd.NA).dropna().nunique()),
                    試色次數=("配方編號", "count"),
                    轉單筆數=("已採購", lambda x: (x.astype(str)=="是").sum()),
                ).reset_index().sort_values("月份").tail(12)
                monthly["試色轉單率"] = (monthly["轉單筆數"] / monthly["試色配方數"] * 100).fillna(0)

                if not monthly.empty:
                    bar_long = monthly.melt(id_vars=["月份"], value_vars=["試色配方數","轉單筆數"], var_name="指標", value_name="數值")
                    mc1, mc2 = st.columns([2, 1.4])
                    with mc1:
                        st.vega_lite_chart(
                            bar_long,
                            {
                                "mark": "bar",
                                "encoding": {
                                    "x": {"field": "月份", "type": "ordinal", "axis": {"labelAngle": -25}},
                                    "y": {"field": "數值", "type": "quantitative"},
                                    "color": {"field": "指標", "type": "nominal"},
                                    "xOffset": {"field": "指標"},
                                    "tooltip": [{"field":"月份"},{"field":"指標"},{"field":"數值"}],
                                },
                                "height": 260,
                            },
                            use_container_width=True,
                        )
                    with mc2:
                        st.vega_lite_chart(
                            monthly,
                            {
                                "mark": {"type": "line", "point": True},
                                "encoding": {
                                    "x": {"field": "月份", "type": "ordinal", "axis": {"labelAngle": -25}},
                                    "y": {"field": "試色轉單率", "type": "quantitative"},
                                    "tooltip": [{"field":"月份"},{"field":"試色轉單率"}],
                                },
                                "height": 260,
                            },
                            use_container_width=True,
                        )

            with st.expander("客戶分層（A/B/C）", expanded=False):
                seg = dfv.copy()
                seg["客戶顯示"] = seg["客戶名稱"].astype(str).str.strip()
                seg.loc[seg["客戶顯示"] == "", "客戶顯示"] = seg["客戶編號"].astype(str).str.strip()
                seg_stats = seg.groupby("客戶顯示", dropna=False).agg(
                    試色配方數=("主配方編號", lambda x: x.astype(str).replace("", pd.NA).dropna().nunique()),
                    轉單筆數=("已採購", lambda x: (x.astype(str)=="是").sum())
                ).reset_index()
                seg_stats["試色轉單率"] = (seg_stats["轉單筆數"] / seg_stats["試色配方數"] * 100).fillna(0)

                def _tier(r):
                    if r["試色配方數"] >= 10 and r["試色轉單率"] >= 40:
                        return "A"
                    if r["試色配方數"] >= 5 and r["試色轉單率"] >= 20:
                        return "B"
                    return "C"

                seg_stats["客戶分層"] = seg_stats.apply(_tier, axis=1)
                tier_counts = seg_stats["客戶分層"].value_counts().rename_axis("分層").reset_index(name="客戶數")
                if not tier_counts.empty:
                    st.vega_lite_chart(
                        tier_counts,
                        {
                            "width": 260,
                            "height": 260,
                            "padding": {"top": 18, "bottom": 50, "left": 14, "right": 14},
                            "mark": {"type":"arc","innerRadius":30,"outerRadius":88},
                            "encoding": {
                                "theta": {"field":"客戶數","type":"quantitative"},
                                "color": {"field":"分層","type":"nominal","legend":{"orient":"bottom","columns":3}},
                                "tooltip": [{"field":"分層"},{"field":"客戶數"}],
                            },
                        },
                        use_container_width=True,
                    )
                st.markdown("<div style='font-size:11px;color:#8a8a8a;'>ⓘ 客戶分層說明：A＝試色配方數≥10 且 試色轉單率≥40%；B＝試色配方數≥5 且 試色轉單率≥20%；其餘為 C。</div>", unsafe_allow_html=True)
                seg_csv = seg_stats.to_csv(index=False).encode("utf-8-sig")

            show = dfv.copy()
            for col in ["日期精度", "歷史補登", "採購日期", "客戶名稱", "原料", "主配方編號", "已採購"]:
                if col not in show.columns:
                    show[col] = ""
            show["試色日期"] = pd.to_datetime(show["試色日期"], errors="coerce").dt.strftime("%Y-%m-%d")
            show.loc[show["已採購"].astype(str) != "是", "採購日期"] = ""
            display_column_names = {"已採購": "已轉單", "採購日期": "轉單日期"}
            csv = show.rename(columns=display_column_names).to_csv(index=False).encode("utf-8-sig")
            pending_csv = (
                pending_df.rename(columns=display_column_names).to_csv(index=False).encode("utf-8-sig")
                if not pending_df.empty else "".encode("utf-8-sig")
            )
            rec_csv = rec_csv_df.to_csv(index=False).encode("utf-8-sig")
            d1, d2, d3, d4 = st.columns(4)
            d1.download_button("匯出分析 CSV", data=csv, file_name=f"trial_analysis_{start_d}_{end_d}.csv", mime="text/csv", use_container_width=True)
            d2.download_button("匯出未轉單追蹤 CSV", data=pending_csv, file_name=f"trial_pending_{start_d}_{end_d}.csv", mime="text/csv", use_container_width=True)
            d3.download_button("匯出客戶收費建議 CSV", data=rec_csv, file_name=f"trial_fee_recommendation_{start_d}_{end_d}.csv", mime="text/csv", use_container_width=True)
            d4.download_button("匯出客戶分層 CSV", data=seg_csv if 'seg_csv' in locals() else ''.encode('utf-8-sig'), file_name=f"trial_customer_tier_{start_d}_{end_d}.csv", mime="text/csv", use_container_width=True)

    with sub3:
        st.markdown("<span style='color:#8a8a8a;font-size:11px;'>ⓘ 調整下列門檻後，會直接影響「記錄分析」中的收費建議與未轉單追蹤名單。</span>", unsafe_allow_html=True)
        with st.form("trial_param_form"):
            p1, p2, p3 = st.columns(3)
            fee_threshold = p1.slider("收費門檻百分比", min_value=0, max_value=100, value=threshold_default, step=1)
            p1.markdown("<span style='color:#8a8a8a;font-size:10px;'>ⓘ 配方族群轉換率低於此百分比時，系統會建議評估收費。</span>", unsafe_allow_html=True)
            min_samples_ui = p2.number_input("最小樣本數", min_value=1, max_value=500, value=min_samples_default, step=1)
            p2.markdown("<span style='color:#8a8a8a;font-size:10px;'>ⓘ 至少達到此試色筆數，才會觸發收費建議判斷。</span>", unsafe_allow_html=True)
            pending_days_ui = p3.number_input("未轉單追蹤天數", min_value=0, max_value=3650, value=pending_days_default, step=1)
            p3.markdown("<span style='color:#8a8a8a;font-size:10px;'>ⓘ 只顯示未轉單且天數大於等於此值的追蹤資料。</span>", unsafe_allow_html=True)
            save_param = st.form_submit_button("💾 儲存參數")

        if save_param:
            now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            updates = {
                "收費門檻百分比": str(fee_threshold),
                "最小樣本數": str(int(min_samples_ui)),
                "未採購追蹤天數": str(int(pending_days_ui)),
            }
            try:
                save_trial_settings(DATABASE_CONFIG, updates)
                st.toast("試色分析參數已更新", icon="⚙️")
                st.rerun()
            except TrialError as exc:
                st.error(f"參數儲存失敗：{exc}"); st.toast("參數儲存失敗", icon="❌")


# ===== Turso / Google Sheets 唯讀同步檢查 =====
if st.session_state.menu == "同步檢查":
    st.markdown(
        """
        <style>
        .sync-page-title {
            background: #0d1b2a;
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 10px;
            padding: 10px 14px;
            margin: 0 0 0.65rem;
            color: #ffffff;
            font-size: 1rem;
            font-weight: 650;
            line-height: 1.35;
        }
        .sync-section-title {
            font-size: 1rem;
            font-weight: 650;
            line-height: 1.35;
            margin: 1.1rem 0 0.35rem;
            color: inherit;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="sync-page-title">🔄 Sheet ↔ Turso 同步檢查</div>',
        unsafe_allow_html=True,
    )

    def render_sync_section_title(title):
        st.markdown(f'<h4 class="sync-section-title">{title}</h4>', unsafe_allow_html=True)

    st.caption(
        "所有檢查預設唯讀；Sheet → Turso 使用 APPLY，Turso → Sheet 色粉同步使用 PUSH，"
        "兩者都必須通過最新 preflight 並輸入指定確認文字才會寫入。"
    )

    database_is_healthy = (
        DATABASE_HEALTH.select_1_ok and DATABASE_HEALTH.main_tables_exist
    )
    # 跟「代工進度表」共用同一套小型摘要卡，不再使用 st.metric 的超大數字。
    render_metric_cards([
        ("DATABASE BACKEND", DATABASE_BACKEND, "neutral"),
        ("DATABASE HEALTH", "OK" if database_is_healthy else "FAILED",
         "neutral" if database_is_healthy else "warn"),
        ("SCHEMA VERSION", DATABASE_HEALTH.schema_version or "—", "neutral"),
    ])

    # Keep this non-essential diagnostic out of the startup import list.  A
    # rolling Streamlit deployment can briefly run a new app.py process while
    # an older utils.database module is still cached; that must not prevent the
    # entire application from starting.
    get_latest_sync_log = getattr(database_utils, "get_latest_sync_log", None)
    latest_outbound_sync = (
        get_latest_sync_log(
            DATABASE_CONFIG, direction="turso_to_google_sheets"
        )
        if get_latest_sync_log is not None
        else None
    )
    if latest_outbound_sync:
        finished_at = datetime.fromisoformat(latest_outbound_sync["finished_at"])
        if finished_at.tzinfo is None:
            finished_at = finished_at.replace(tzinfo=timezone.utc)
        finished_at = finished_at.astimezone(timezone.utc)
        elapsed_seconds = max(
            0, int((datetime.now(timezone.utc) - finished_at).total_seconds())
        )
        elapsed_minutes = elapsed_seconds // 60
        elapsed_label = (
            f"{elapsed_minutes // 60} 小時 {elapsed_minutes % 60} 分鐘"
            if elapsed_minutes >= 60
            else f"{elapsed_minutes} 分鐘"
        )
        taipei_finished_at = finished_at.astimezone(ZoneInfo("Asia/Taipei"))
        sync_status = str(latest_outbound_sync.get("status") or "unknown")
        render_metric_cards([
            ("最近 TURSO → SHEET 同步",
             taipei_finished_at.strftime("%Y/%m/%d %H:%M:%S"), "neutral"),
            ("距今", elapsed_label, "neutral"),
            ("最近同步狀態", "成功" if sync_status == "success" else sync_status,
             "neutral" if sync_status == "success" else "warn"),
        ])
        st.caption(f"最近完成項目：{latest_outbound_sync['sync_name']}")
        if sync_status != "success":
            st.warning(
                f"最近一次 Turso → Sheet 同步狀態為 {sync_status}；請先查看同步頁面的"
                " conflict/error，或檢查 GitHub Actions 執行紀錄。"
            )
        elif elapsed_minutes > 90:
            st.warning(
                "最近一次 Turso → Sheet 同步已超過 90 分鐘；資料本身可能沒有問題，"
                "但 GitHub Actions 排程可能延遲或未觸發，請查看 safe Turso to Sheets sync。"
            )
        else:
            st.caption("最近 outbound sync 在 90 分鐘內完成；GitHub 排程目前沒有逾時跡象。")
    elif get_latest_sync_log is None:
        st.info("同步狀態診斷尚未載入；應用程式其他功能可正常使用，請重新整理後再查看。")
    else:
        st.warning("尚無 Turso → Sheet 完成紀錄；請確認 GitHub Actions 排程至少成功執行一次。")

    if DATABASE_BACKEND != "turso":
        st.error("目前 backend 不是 Turso。請先確認 TURSO_DATABASE_URL 與 TURSO_AUTH_TOKEN secrets。")
    else:
        st.success("Turso 連線與 schema 健康檢查正常。")

    completed_import = st.session_state.pop("sync_import_success", None)
    if completed_import:
        st.success(
            f"首次正式匯入完成：{completed_import['sheet_name']} 寫入 "
            f"{completed_import['written']} 筆；匯入後驗證 unchanged="
            f"{completed_import['unchanged']}。"
        )
    completed_apply = st.session_state.pop("sync_apply_success", None)
    if completed_apply:
        st.success(
            f"增量套用完成：{completed_apply['sheet_name']} 寫入 {completed_apply['written']} 筆；"
            f"匯入後驗證 unchanged={completed_apply['unchanged']}。"
        )

    completed_push = st.session_state.pop("sync_push_success", None)
    if completed_push:
        if completed_push.get("already_delivered"):
            st.success(
                f"{completed_push['sheet_name']} 的事件已由排程 worker 或另一位管理者安全推送；"
                "最新驗證 queued=0，不需要重複 PUSH。"
            )
        else:
            st.success(
                f"Turso → Sheet 推送完成：{completed_push['sheet_name']} 寫入 "
                f"{completed_push['written']} 筆；驗證後 queued={completed_push['queued']}。"
            )

    render_sync_section_title("同步 Conflict 管理")
    st.caption(
        "這裡只管理 conflict 的人工處理紀錄，不會自動選擇 Turso 或 Sheet 覆寫另一方。"
        "請先依 run report 修正資料並重新 preflight，確認安全後才將 conflict 標記結案。"
    )
    conflict_status_label = st.radio(
        "顯示狀態",
        options=["未結案", "已結案", "全部"],
        horizontal=True,
        key="sync_conflict_status_filter",
    )
    conflict_status = {"未結案": "open", "已結案": "resolved", "全部": "all"}[
        conflict_status_label
    ]
    try:
        sync_conflicts = list_sync_conflicts(
            DATABASE_CONFIG, status=conflict_status, limit=100
        )
    except Exception as exc:
        sync_conflicts = []
        st.error(f"讀取 conflict 失敗：{type(exc).__name__}: {exc}")

    open_conflict_count = sum(item["status"] == "open" for item in sync_conflicts)
    c1, c2 = st.columns(2)
    c1.metric("目前顯示", len(sync_conflicts))
    c2.metric("顯示中的未結案", open_conflict_count)
    if not sync_conflicts:
        st.info("目前沒有符合篩選條件的 conflict。")
    for conflict in sync_conflicts:
        state_text = "未結案" if conflict["status"] == "open" else "已結案"
        with st.expander(
            f"#{conflict['id']}｜{state_text}｜{conflict['entity_type']}｜{conflict['entity_id']}",
            expanded=False,
        ):
            st.write(f"**偵測時間：** {conflict['detected_at']}")
            st.write(f"**原因：** {conflict['reason']}")
            payload_left, payload_right = st.columns(2)
            with payload_left:
                st.markdown("**Turso payload**")
                st.json(conflict["turso_payload"])
            with payload_right:
                st.markdown("**Sheet payload**")
                st.json(conflict["sheet_payload"])

            if conflict["status"] == "open":
                resolution_action = st.radio(
                    "結案方式",
                    options=[
                        "只記錄結案，不重送",
                        "已手動修正 Sheet，重新排入 Turso → Sheet",
                        "保留 Turso，安全覆寫 Sheet",
                    ],
                    key=f"conflict_resolution_action_{conflict['id']}",
                )
                retry_outbox = resolution_action != "只記錄結案，不重送"
                overwrite_sheet = resolution_action.startswith("保留 Turso")
                if overwrite_sheet:
                    st.warning(
                        "系統會核准畫面中的 Sheet 快照並重新排入 outbox，讓 Turso 覆寫該列。"
                        "worker 執行前若 Sheet 又被修改，仍會再次阻擋，不會覆蓋新的人工編輯。"
                    )
                elif retry_outbox:
                    st.warning(
                        "只有在 Sheet 已修正回正確內容，且要讓 Turso 再次推送時才能選此項。"
                        "系統只重新排入 outbox；下一次 worker 仍會重新檢查 baseline。"
                    )
                resolution_notes = st.text_area(
                    "人工處理紀錄（必填）",
                    key=f"conflict_resolution_notes_{conflict['id']}",
                    placeholder="例如：已保留 Turso 值，並將 Sheet 修正後重新 preflight 通過。",
                )
                if overwrite_sheet:
                    required_resolution_confirmation = f"OVERWRITE {conflict['id']}"
                elif retry_outbox:
                    required_resolution_confirmation = f"RETRY {conflict['id']}"
                else:
                    required_resolution_confirmation = f"RESOLVE {conflict['id']}"
                resolution_confirmation = st.text_input(
                    f"請輸入 {required_resolution_confirmation}",
                    key=f"conflict_resolution_confirmation_{conflict['id']}",
                )
                if st.button(
                    "標記已人工處理",
                    key=f"resolve_conflict_{conflict['id']}",
                    disabled=(
                        not resolution_notes.strip()
                        or resolution_confirmation.strip() != required_resolution_confirmation
                    ),
                ):
                    try:
                        requeued = resolve_sync_conflict(
                            DATABASE_CONFIG,
                            conflict["id"],
                            notes=resolution_notes,
                            resolution=(
                                "overwrite_sheet"
                                if overwrite_sheet
                                else "retry_outbox" if retry_outbox else "acknowledge"
                            ),
                        )
                        toast_text = f"Conflict #{conflict['id']} 已標記結案"
                        if requeued:
                            toast_text += f"；已重新排入 {requeued} 筆 outbox event"
                        st.toast(toast_text, icon="✅")
                        st.rerun()
                    except ConflictError as exc:
                        st.error(str(exc))
            else:
                st.write(f"**結案時間：** {conflict['resolved_at'] or '—'}")
                st.write(f"**處理紀錄：** {conflict['resolution_notes'] or '—'}")
                if st.button(
                    "重新開啟",
                    key=f"reopen_conflict_{conflict['id']}",
                ):
                    try:
                        reopen_sync_conflict(DATABASE_CONFIG, conflict["id"])
                        st.toast(f"Conflict #{conflict['id']} 已重新開啟", icon="↩️")
                        st.rerun()
                    except ConflictError as exc:
                        st.error(str(exc))

    render_sync_section_title("Turso → Sheet：色粉 outbox")
    st.caption(
        "先執行唯讀 preflight；只有輸入 PUSH 色粉管理才會把安全的 pending event 寫入 Sheet。"
        "若 Sheet 同一列已被人工修改，系統會建立 conflict 並停止覆蓋。"
    )
    run_color_push_audit = st.button(
        "檢查待推送色粉（唯讀）",
        disabled=DATABASE_BACKEND != "turso",
        key="color_push_dry_run",
    )
    if run_color_push_audit:
        try:
            with st.spinner("正在比對色粉 outbox 與 Google Sheet..."):
                color_push_values = get_cached_sheet_values("色粉管理", force_reload=True)
                color_push_result = sync_color_powder_outbox(
                    get_cached_worksheet("色粉管理"),
                    color_push_values,
                    db_config=DATABASE_CONFIG,
                    dry_run=True,
                    initialize_schema=False,
                )
            st.session_state["color_push_result"] = color_push_result
        except Exception as exc:
            st.session_state.pop("color_push_result", None)
            st.error(f"色粉推送 preflight 失敗：{type(exc).__name__}: {exc}")

    color_push_result = st.session_state.get("color_push_result")
    if color_push_result is not None:
        push_metrics = [
            ("Queued", color_push_result.queued),
            ("新增至 Sheet", color_push_result.to_insert),
            ("更新 Sheet", color_push_result.to_update),
            ("從 Sheet 移除", color_push_result.to_delete),
            ("內容已一致", color_push_result.unchanged),
            ("Conflict", color_push_result.conflicts),
            ("Errors", len(color_push_result.errors)),
        ]
        for column, (label, value) in zip(st.columns(len(push_metrics)), push_metrics):
            column.metric(label, value)

        if color_push_result.ok:
            if color_push_result.queued:
                st.success("Preflight 完成：待推送事件沒有偵測到衝突。")
            else:
                st.info("目前沒有待推送的色粉事件。")
        else:
            st.warning("Preflight 發現衝突或錯誤；PUSH 已停用，請勿直接修改或重送。")

        for title, details in (
            ("Errors", color_push_result.errors),
            ("Warnings", color_push_result.warnings),
        ):
            if details:
                with st.expander(f"{title}（{len(details)}）", expanded=True):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)

        push_report = {
            "backend": DATABASE_BACKEND,
            "direction": "turso_to_google_sheets",
            "sheet_name": "色粉管理",
            "dry_run": True,
            "queued": color_push_result.queued,
            "insert": color_push_result.to_insert,
            "update": color_push_result.to_update,
            "delete": color_push_result.to_delete,
            "unchanged": color_push_result.unchanged,
            "written": color_push_result.written,
            "conflicts": color_push_result.conflicts,
            "errors": color_push_result.errors,
            "warnings": color_push_result.warnings,
        }
        st.download_button(
            "下載色粉推送 Preflight JSON",
            data=json.dumps(push_report, ensure_ascii=False, indent=2),
            file_name="turso_to_sheet_color_powders.json",
            mime="application/json",
        )

        if color_push_result.ok and color_push_result.queued > 0:
            push_confirmation = st.text_input(
                "請輸入 PUSH 色粉管理",
                key="color_push_confirmation",
            )
            push_color_powders = st.button(
                "推送色粉新增／修改／停用到 Sheet",
                type="primary",
                disabled=push_confirmation.strip() != "PUSH 色粉管理",
            )
            if push_color_powders:
                write_started = False
                try:
                    with st.spinner("重新 preflight 並推送色粉到 Google Sheet..."):
                        latest_values = get_cached_sheet_values("色粉管理", force_reload=True)
                        worksheet = get_cached_worksheet("色粉管理")
                        preflight = sync_color_powder_outbox(
                            worksheet,
                            latest_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=True,
                            initialize_schema=False,
                        )
                        if not preflight.ok:
                            st.session_state["color_push_result"] = preflight
                            raise RuntimeError("最新 preflight 出現 conflict 或 error；推送已取消。")
                        if preflight.queued == 0:
                            raise RuntimeError("最新 preflight 已沒有 pending event，請重新檢查。")
                        write_started = True
                        applied = sync_color_powder_outbox(
                            worksheet,
                            latest_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=False,
                            initialize_schema=False,
                        )
                        if not applied.ok:
                            st.session_state["color_push_result"] = applied
                            raise RuntimeError("推送期間偵測到 conflict 或 error，請檢查報告。")
                        invalidate_sheet_cache("色粉管理")
                        verification_values = get_cached_sheet_values("色粉管理", force_reload=True)
                        verification = sync_color_powder_outbox(
                            worksheet,
                            verification_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=True,
                            initialize_schema=False,
                        )
                        if not verification.ok or verification.queued != 0:
                            raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
                    st.session_state["color_push_result"] = verification
                    st.session_state["sync_push_success"] = {
                        "sheet_name": "色粉管理",
                        "written": applied.written,
                        "queued": verification.queued,
                    }
                    st.rerun()
                except Exception as exc:
                    if write_started:
                        st.error(
                            "推送可能已部分寫入 Google Sheet；請勿再次按 PUSH，先重新執行唯讀檢查。"
                            f"錯誤：{type(exc).__name__}: {exc}"
                        )
                    else:
                        st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    render_sync_section_title("Turso → Sheet：供應商 outbox")
    st.caption("供應商編號是永久 ID；停用 PUSH 會從 Sheet 移除列，Turso 仍保留歷史與 aliases。")
    if st.button(
        "檢查待推送供應商（唯讀）",
        disabled=DATABASE_BACKEND != "turso",
        key="supplier_push_dry_run",
    ):
        try:
            supplier_values = get_cached_sheet_values("供應商管理", force_reload=True)
            st.session_state["supplier_push_result"] = sync_supplier_outbox(
                get_cached_worksheet("供應商管理"), supplier_values,
                db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
            )
        except Exception as exc:
            st.session_state.pop("supplier_push_result", None)
            st.error(f"供應商推送 preflight 失敗：{type(exc).__name__}: {exc}")

    supplier_push_result = st.session_state.get("supplier_push_result")
    if supplier_push_result is not None:
        supplier_metrics = [
            ("Queued", supplier_push_result.queued),
            ("新增至 Sheet", supplier_push_result.to_insert),
            ("更新 Sheet", supplier_push_result.to_update),
            ("從 Sheet 移除", supplier_push_result.to_delete),
            ("內容已一致", supplier_push_result.unchanged),
            ("Conflict", supplier_push_result.conflicts),
            ("Errors", len(supplier_push_result.errors)),
        ]
        for column, (label, value) in zip(st.columns(len(supplier_metrics)), supplier_metrics):
            column.metric(label, value)
        if supplier_push_result.ok and supplier_push_result.queued:
            st.success("供應商 preflight 完成：待推送事件沒有偵測到衝突。")
        elif supplier_push_result.ok:
            st.info("目前沒有待推送的供應商事件。")
        else:
            st.warning("供應商 preflight 發現衝突或錯誤；PUSH 已停用。")
        for title, details in (("Errors", supplier_push_result.errors), ("Warnings", supplier_push_result.warnings)):
            if details:
                with st.expander(f"供應商 {title}（{len(details)}）", expanded=True):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
        supplier_report = {
            "backend": DATABASE_BACKEND,
            "direction": "turso_to_google_sheets",
            "sheet_name": "供應商管理",
            "dry_run": True,
            "queued": supplier_push_result.queued,
            "insert": supplier_push_result.to_insert,
            "update": supplier_push_result.to_update,
            "delete": supplier_push_result.to_delete,
            "unchanged": supplier_push_result.unchanged,
            "written": supplier_push_result.written,
            "conflicts": supplier_push_result.conflicts,
            "errors": supplier_push_result.errors,
            "warnings": supplier_push_result.warnings,
        }
        st.download_button(
            "下載供應商推送 Preflight JSON",
            data=json.dumps(supplier_report, ensure_ascii=False, indent=2),
            file_name="turso_to_sheet_suppliers.json",
            mime="application/json",
        )
        if supplier_push_result.ok and supplier_push_result.queued > 0:
            supplier_confirmation = st.text_input(
                "請輸入 PUSH 供應商管理", key="supplier_push_confirmation"
            )
            if st.button(
                "推送供應商新增／修改／停用到 Sheet",
                type="primary",
                disabled=supplier_confirmation.strip() != "PUSH 供應商管理",
            ):
                write_started = False
                try:
                    latest_values = get_cached_sheet_values("供應商管理", force_reload=True)
                    worksheet = get_cached_worksheet("供應商管理")
                    preflight = sync_supplier_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=True, initialize_schema=False,
                    )
                    if not preflight.ok or preflight.queued == 0:
                        st.session_state["supplier_push_result"] = preflight
                        raise RuntimeError("最新 preflight 不安全或已沒有 pending event；推送已取消。")
                    write_started = True
                    applied = sync_supplier_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=False, initialize_schema=False,
                    )
                    if not applied.ok:
                        st.session_state["supplier_push_result"] = applied
                        raise RuntimeError("推送期間偵測到 conflict 或 error。")
                    invalidate_sheet_cache("供應商管理")
                    verification = sync_supplier_outbox(
                        worksheet,
                        get_cached_sheet_values("供應商管理", force_reload=True),
                        db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
                    )
                    if not verification.ok or verification.queued != 0:
                        raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
                    st.session_state["supplier_push_result"] = verification
                    st.session_state["sync_push_success"] = {
                        "sheet_name": "供應商管理", "written": applied.written,
                        "queued": verification.queued,
                    }
                    st.rerun()
                except Exception as exc:
                    if write_started:
                        st.error(
                            "推送可能已部分寫入 Google Sheet；請勿再次按 PUSH，先重新執行唯讀檢查。"
                            f"錯誤：{type(exc).__name__}: {exc}"
                        )
                    else:
                        st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    render_sync_section_title("Turso → Sheet：配方 outbox")
    st.caption("每筆配方的主資料與最多 8 筆 components 已在 Turso transaction 內完成；PUSH 只更新該配方 Sheet row。")
    if st.button("檢查待推送配方（唯讀）", disabled=DATABASE_BACKEND != "turso", key="recipe_push_dry_run"):
        try:
            recipe_values = get_cached_sheet_values("配方管理", force_reload=True)
            st.session_state["recipe_push_result"] = sync_recipe_outbox(
                get_cached_worksheet("配方管理"), recipe_values,
                db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
            )
        except Exception as exc:
            st.session_state.pop("recipe_push_result", None)
            st.error(f"配方推送 preflight 失敗：{type(exc).__name__}: {exc}")

    recipe_push_result = st.session_state.get("recipe_push_result")
    if recipe_push_result is not None:
        recipe_metrics = [
            ("Queued", recipe_push_result.queued), ("新增至 Sheet", recipe_push_result.to_insert),
            ("更新 Sheet", recipe_push_result.to_update), ("內容已一致", recipe_push_result.unchanged),
            ("從 Sheet 移除", recipe_push_result.to_delete),
            ("Conflict", recipe_push_result.conflicts), ("Errors", len(recipe_push_result.errors)),
        ]
        for column, (label, value) in zip(st.columns(len(recipe_metrics)), recipe_metrics):
            column.metric(label, value)
        if recipe_push_result.ok and recipe_push_result.queued:
            st.success("配方 preflight 完成：待推送事件沒有偵測到衝突。")
        elif recipe_push_result.ok:
            st.info("目前沒有待推送的配方事件。")
        else:
            st.warning("配方 preflight 發現衝突或錯誤；PUSH 已停用。")
        for title, details in (("Errors", recipe_push_result.errors), ("Warnings", recipe_push_result.warnings)):
            if details:
                with st.expander(f"配方 {title}（{len(details)}）", expanded=True):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
        recipe_report = {
            "backend": DATABASE_BACKEND, "direction": "turso_to_google_sheets",
            "sheet_name": "配方管理", "dry_run": True, "queued": recipe_push_result.queued,
            "insert": recipe_push_result.to_insert, "update": recipe_push_result.to_update,
            "delete": recipe_push_result.to_delete,
            "unchanged": recipe_push_result.unchanged, "written": recipe_push_result.written,
            "conflicts": recipe_push_result.conflicts, "errors": recipe_push_result.errors,
            "warnings": recipe_push_result.warnings,
        }
        st.download_button(
            "下載配方推送 Preflight JSON", data=json.dumps(recipe_report, ensure_ascii=False, indent=2),
            file_name="turso_to_sheet_recipes.json", mime="application/json",
        )
        if recipe_push_result.ok and recipe_push_result.queued > 0:
            recipe_confirmation = st.text_input("請輸入 PUSH 配方管理", key="recipe_push_confirmation")
            if st.button(
                "推送配方新增／修改／停用到 Sheet", type="primary",
                disabled=recipe_confirmation.strip() != "PUSH 配方管理",
            ):
                write_started = False
                try:
                    latest_values = get_cached_sheet_values("配方管理", force_reload=True)
                    worksheet = get_cached_worksheet("配方管理")
                    preflight = sync_recipe_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=True, initialize_schema=False,
                    )
                    if not preflight.ok or preflight.queued == 0:
                        st.session_state["recipe_push_result"] = preflight
                        raise RuntimeError("最新 preflight 不安全或已沒有 pending event；推送已取消。")
                    write_started = True
                    applied = sync_recipe_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=False, initialize_schema=False,
                    )
                    if not applied.ok:
                        raise RuntimeError("推送期間偵測到 conflict 或 error。")
                    invalidate_sheet_cache("配方管理")
                    verification = sync_recipe_outbox(
                        worksheet, get_cached_sheet_values("配方管理", force_reload=True),
                        db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
                    )
                    if not verification.ok or verification.queued != 0:
                        raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
                    st.session_state["recipe_push_result"] = verification
                    st.session_state["sync_push_success"] = {
                        "sheet_name": "配方管理", "written": applied.written, "queued": verification.queued,
                    }
                    st.rerun()
                except Exception as exc:
                    if write_started:
                        st.error("推送可能已部分寫入 Sheet；請勿重按，先重新唯讀檢查。" f"錯誤：{type(exc).__name__}: {exc}")
                    else:
                        st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    render_sync_section_title("Turso → Sheet：庫存 outbox")
    st.caption("每筆 movement 使用永久 _sync_id；沖銷 PUSH 會移除 Sheet 原列，Turso 保留完整沖銷稽核軌跡。")
    if st.button("檢查待推送庫存（唯讀）", disabled=DATABASE_BACKEND != "turso", key="inventory_push_dry_run"):
        try:
            inventory_values = get_cached_sheet_values("庫存記錄", force_reload=True)
            st.session_state["inventory_push_result"] = sync_inventory_outbox(
                get_cached_worksheet("庫存記錄"), inventory_values,
                db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
            )
        except Exception as exc:
            st.session_state.pop("inventory_push_result", None)
            st.error(f"庫存推送 preflight 失敗：{type(exc).__name__}: {exc}")
    inventory_push_result = st.session_state.get("inventory_push_result")
    if inventory_push_result is not None:
        values = [
            ("Queued", inventory_push_result.queued), ("新增至 Sheet", inventory_push_result.to_insert),
            ("更新 Sheet", inventory_push_result.to_update), ("內容已一致", inventory_push_result.unchanged),
            ("從 Sheet 移除", inventory_push_result.to_delete),
            ("Conflict", inventory_push_result.conflicts), ("Errors", len(inventory_push_result.errors)),
        ]
        for column, (label, value) in zip(st.columns(len(values)), values):
            column.metric(label, value)
        if inventory_push_result.ok and inventory_push_result.queued:
            st.success("庫存 preflight 完成：永久 ID 與待推送事件安全。")
        elif inventory_push_result.ok:
            st.info("目前沒有待推送的庫存事件。")
        else:
            st.warning("庫存 preflight 發現衝突或錯誤；PUSH 已停用。")
        for title, details in (("Errors", inventory_push_result.errors), ("Warnings", inventory_push_result.warnings)):
            if details:
                with st.expander(f"庫存 {title}（{len(details)}）", expanded=True):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
        if inventory_push_result.ok and inventory_push_result.queued > 0:
            confirmation = st.text_input("請輸入 PUSH 庫存記錄", key="inventory_push_confirmation")
            if st.button(
                "推送庫存新增／修改／沖銷到 Sheet", type="primary",
                disabled=confirmation.strip() != "PUSH 庫存記錄",
            ):
                write_started = False
                try:
                    latest_values = get_cached_sheet_values("庫存記錄", force_reload=True)
                    worksheet = get_cached_worksheet("庫存記錄")
                    preflight = sync_inventory_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=True, initialize_schema=False,
                    )
                    if not preflight.ok or preflight.queued == 0:
                        raise RuntimeError("最新 preflight 不安全或已沒有 pending event；推送已取消。")
                    write_started = True
                    applied = sync_inventory_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=False, initialize_schema=False,
                    )
                    if not applied.ok:
                        raise RuntimeError("推送期間偵測到 conflict 或 error。")
                    invalidate_sheet_cache("庫存記錄")
                    verification = sync_inventory_outbox(
                        worksheet, get_cached_sheet_values("庫存記錄", force_reload=True),
                        db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
                    )
                    if not verification.ok or verification.queued != 0:
                        raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
                    st.session_state["inventory_push_result"] = verification
                    st.session_state["sync_push_success"] = {
                        "sheet_name": "庫存記錄", "written": applied.written, "queued": verification.queued,
                    }
                    st.rerun()
                except Exception as exc:
                    if write_started:
                        st.error("推送可能已部分寫入 Sheet；請勿重按，先重新唯讀檢查。" f"錯誤：{type(exc).__name__}: {exc}")
                    else:
                        st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    render_sync_section_title("Turso → Sheet：生產單 outbox")
    st.caption("生產單保存 recipe version/snapshot；取消 PUSH 會移除 Sheet 列，Turso 仍保留完整歷史。")
    if st.button("檢查待推送生產單（唯讀）", disabled=DATABASE_BACKEND != "turso", key="production_push_dry_run"):
        try:
            order_values = get_cached_sheet_values("生產單", force_reload=True)
            st.session_state["production_push_result"] = sync_production_order_outbox(
                get_cached_worksheet("生產單"), order_values,
                db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
            )
        except Exception as exc:
            st.session_state.pop("production_push_result", None)
            st.error(f"生產單推送 preflight 失敗：{type(exc).__name__}: {exc}")
    production_push_result = st.session_state.get("production_push_result")
    if production_push_result is not None:
        values = [
            ("Queued", production_push_result.queued), ("新增至 Sheet", production_push_result.to_insert),
            ("更新 Sheet", production_push_result.to_update), ("內容已一致", production_push_result.unchanged),
            ("從 Sheet 移除", production_push_result.to_delete),
            ("Conflict", production_push_result.conflicts), ("Errors", len(production_push_result.errors)),
        ]
        for column, (label, value) in zip(st.columns(len(values)), values):
            column.metric(label, value)
        if production_push_result.ok and production_push_result.queued:
            st.success("生產單 preflight 完成：待推送事件安全。")
        elif production_push_result.ok:
            st.info("目前沒有待推送的生產單事件。")
        else:
            st.warning("生產單 preflight 發現衝突或錯誤；PUSH 已停用。")
        for title, details in (("Errors", production_push_result.errors), ("Warnings", production_push_result.warnings)):
            if details:
                with st.expander(f"生產單 {title}（{len(details)}）", expanded=True):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
        if production_push_result.ok and production_push_result.queued > 0:
            confirmation = st.text_input("請輸入 PUSH 生產單", key="production_push_confirmation")
            if st.button(
                "推送生產單新增／修改／取消到 Sheet", type="primary",
                disabled=confirmation.strip() != "PUSH 生產單",
            ):
                write_started = False
                try:
                    latest_values = get_cached_sheet_values("生產單", force_reload=True)
                    worksheet = get_cached_worksheet("生產單")
                    preflight = sync_production_order_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=True, initialize_schema=False,
                    )
                    if not preflight.ok or preflight.queued == 0:
                        raise RuntimeError("最新 preflight 不安全或已沒有 pending event；推送已取消。")
                    write_started = True
                    applied = sync_production_order_outbox(
                        worksheet, latest_values, db_config=DATABASE_CONFIG,
                        dry_run=False, initialize_schema=False,
                    )
                    if not applied.ok:
                        raise RuntimeError("推送期間偵測到 conflict 或 error。")
                    invalidate_sheet_cache("生產單")
                    verification = sync_production_order_outbox(
                        worksheet, get_cached_sheet_values("生產單", force_reload=True),
                        db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
                    )
                    if not verification.ok or verification.queued != 0:
                        raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
                    st.session_state["production_push_result"] = verification
                    st.session_state["sync_push_success"] = {
                        "sheet_name": "生產單", "written": applied.written, "queued": verification.queued,
                    }
                    st.rerun()
                except Exception as exc:
                    if write_started:
                        st.error("推送可能已部分寫入 Sheet；請勿重按，先重新唯讀檢查。" f"錯誤：{type(exc).__name__}: {exc}")
                    else:
                        st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    def render_outsourcing_push_section(sheet_name, sync_function, label):
        """Render one guarded outsourcing outbox preflight/PUSH workflow."""
        state_key = f"outsourcing_push_result_{sheet_name}"
        render_sync_section_title(f"Turso → Sheet：{sheet_name} outbox")
        st.caption(
            f"{label}。所有寫入都會先比對 Sheet baseline；若 Sheet 已被人工修改，會阻擋並建立 conflict。"
        )
        if st.button(
            f"檢查待推送{sheet_name}（唯讀）",
            disabled=DATABASE_BACKEND != "turso",
            key=f"outsourcing_push_dry_run_{sheet_name}",
        ):
            try:
                latest_values = get_cached_sheet_values(sheet_name, force_reload=True)
                st.session_state[state_key] = sync_function(
                    get_cached_worksheet(sheet_name), latest_values,
                    db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
                )
            except Exception as exc:
                st.session_state.pop(state_key, None)
                st.error(f"{sheet_name} preflight 失敗：{type(exc).__name__}: {exc}")

        push_result = st.session_state.get(state_key)
        if push_result is None:
            return
        metrics = [
            ("Queued", push_result.queued), ("新增至 Sheet", push_result.to_insert),
            ("更新 Sheet", push_result.to_update), ("內容已一致", push_result.unchanged),
            ("從 Sheet 移除", push_result.to_delete), ("Conflict", push_result.conflicts),
            ("Errors", len(push_result.errors)),
        ]
        for column, (metric_label, value) in zip(st.columns(len(metrics)), metrics):
            column.metric(metric_label, value)
        if push_result.ok and push_result.queued:
            st.success(f"{sheet_name} preflight 完成：待推送事件安全。")
        elif push_result.ok:
            st.info(f"目前沒有待推送的{sheet_name}事件。")
        else:
            st.warning(f"{sheet_name} preflight 發現 conflict 或 error；PUSH 已停用。")
        for title, details in (("Errors", push_result.errors), ("Warnings", push_result.warnings)):
            if details:
                with st.expander(f"{sheet_name} {title}（{len(details)}）", expanded=title == "Errors"):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
        if not push_result.ok or push_result.queued == 0:
            return

        required_confirmation = f"PUSH {sheet_name}"
        confirmation = st.text_input(
            f"請輸入 {required_confirmation}", key=f"outsourcing_push_confirmation_{sheet_name}"
        )
        if not st.button(
            f"推送{sheet_name}到 Sheet", type="primary",
            disabled=confirmation.strip() != required_confirmation,
            key=f"outsourcing_push_apply_{sheet_name}",
        ):
            return
        write_started = False
        try:
            worksheet = get_cached_worksheet(sheet_name)
            latest_values = get_cached_sheet_values(sheet_name, force_reload=True)
            preflight = sync_function(
                worksheet, latest_values, db_config=DATABASE_CONFIG,
                dry_run=True, initialize_schema=False,
            )
            if not preflight.ok:
                st.session_state[state_key] = preflight
                raise RuntimeError("最新 preflight 偵測到 conflict 或 error；推送已取消。")
            if preflight.queued == 0:
                # A scheduled worker or another administrator may have safely
                # delivered the event after the displayed preflight. Treat that
                # race as an idempotent success rather than a frightening error.
                st.session_state[state_key] = preflight
                st.session_state["sync_push_success"] = {
                    "sheet_name": sheet_name, "written": 0, "queued": 0,
                    "already_delivered": True,
                }
                st.rerun()
            write_started = True
            applied = sync_function(
                worksheet, latest_values, db_config=DATABASE_CONFIG,
                dry_run=False, initialize_schema=False,
            )
            if not applied.ok:
                raise RuntimeError("推送期間偵測到 conflict 或 error。")
            invalidate_sheet_cache(sheet_name)
            verification = sync_function(
                worksheet, get_cached_sheet_values(sheet_name, force_reload=True),
                db_config=DATABASE_CONFIG, dry_run=True, initialize_schema=False,
            )
            if not verification.ok or verification.queued != 0:
                raise RuntimeError("Sheet 已寫入，但驗證仍有 pending/conflict；請勿重按 PUSH。")
            st.session_state[state_key] = verification
            st.session_state["sync_push_success"] = {
                "sheet_name": sheet_name, "written": applied.written, "queued": 0,
            }
            st.rerun()
        except Exception as exc:
            if write_started:
                st.error(f"推送可能已部分寫入 Sheet；請勿重按，先重新唯讀檢查。錯誤：{type(exc).__name__}: {exc}")
            else:
                st.error(f"推送已安全停止：{type(exc).__name__}: {exc}")

    render_outsourcing_push_section(
        "客戶名單", sync_customer_outbox, "改號會新增新編號並排入舊編號刪除；停用只移除 Sheet 副本"
    )
    render_outsourcing_push_section(
        "Pantone色號表", sync_pantone_outbox, "配方編號是 Pantone 對照表永久 ID"
    )
    render_outsourcing_push_section(
        "樣品記錄", sync_sample_outbox, "樣品編號是永久 ID，停用只移除 Sheet 副本"
    )
    render_outsourcing_push_section(
        "個別客戶庫存", sync_customer_inventory_outbox, "_sync_id 是每筆庫存的永久 ID，封存只移除 Sheet 副本"
    )
    render_outsourcing_push_section(
        "洗車廠庫存", sync_carwash_inventory_outbox, "_sync_id 是每筆初始／入／出庫 movement 的永久 ID"
    )
    render_outsourcing_push_section(
        "試色登錄", sync_trial_outbox, "_sync_id 是每筆試色記錄的永久 ID"
    )
    render_outsourcing_push_section(
        "代工管理", sync_outsourcing_order_outbox, "代工單號是永久 ID，停用只移除 Sheet 副本"
    )
    render_outsourcing_push_section(
        "代工送達記錄", sync_outsourcing_delivery_outbox, "送達 ledger 使用永久 _sync_id"
    )
    render_outsourcing_push_section(
        "代工載回記錄", sync_outsourcing_return_outbox, "載回 ledger 使用永久 _sync_id"
    )

    st.divider()
    render_sync_section_title("Sheet → Turso")
    st.info(
        "色粉類別校正路徑：① 選擇「色粉管理」→ ② 執行唯讀 Dry-run → "
        "③ 確認 Conflict 為 0 且『修改』筆數合理 → ④ 輸入 APPLY 色粉管理並套用。"
        "Dry-run 不會寫入 Turso；只有最後的 APPLY 會更新資料。"
    )

    selected_sync_sheet = st.selectbox(
        "① 選擇要檢查的工作表",
        options=list(SHEET_KEY_COLUMNS.keys()),
        key="sync_audit_sheet",
        help="大型工作表一次只檢查一張，避免同時讀取所有 Sheet。",
    )
    prefer_sheet_for_color_powders = False
    if selected_sync_sheet == "色粉管理":
        prefer_sheet_for_color_powders = st.toggle(
            "以 Sheet「色粉管理」為準，校正 Turso 現有值",
            value=False,
            help=(
                "勾選後，Dry-run 會比較實際欄位，不受既有 outbox 保護影響；"
                "APPLY 會以 Sheet 覆寫不同的 Turso 色粉主檔值，並結束被取代的舊 outbox 事件。"
            ),
        )
        st.caption(
            "目前要把 Turso 色粉類別校正成 Sheet 時，請勾選此項後重新執行 Dry-run。"
        )
    sync_id_message = st.session_state.pop("inventory_sync_id_message", None)
    if sync_id_message:
        st.success(sync_id_message)

    if selected_sync_sheet in {"庫存記錄", "個別客戶庫存", "洗車廠庫存", "試色登錄"}:
        with st.expander("準備庫存永久 _sync_id", expanded=True):
            st.caption(
                "只會替有資料且 _sync_id 空白的列產生永久 ID；不修改既有 ID 或其他欄位。"
                "排序、插列或移動資料後，這個 ID 仍保持不變。"
            )
            prepare_confirmation = st.text_input(
                f"請輸入 PREPARE {selected_sync_sheet}",
                key="inventory_sync_id_confirmation",
            )
            prepare_sync_ids = st.button(
                "批次補齊空白 _sync_id",
                disabled=prepare_confirmation.strip() != f"PREPARE {selected_sync_sheet}",
            )
            if prepare_sync_ids:
                try:
                    with st.spinner("正在檢查並補齊庫存 _sync_id..."):
                        inventory_values = get_cached_sheet_values(selected_sync_sheet, force_reload=True)
                        if inventory_values and "_sync_id" not in [str(v).strip() for v in inventory_values[0]]:
                            inventory_ws = get_cached_worksheet(selected_sync_sheet)
                            inventory_ws.update_cell(1, len(inventory_values[0]) + 1, "_sync_id")
                            invalidate_sheet_cache(selected_sync_sheet)
                            inventory_values = get_cached_sheet_values(selected_sync_sheet, force_reload=True)
                        id_updates = missing_inventory_sync_id_updates(inventory_values)
                        if id_updates:
                            inventory_ws = get_cached_worksheet(selected_sync_sheet)
                            batch_size = 200
                            for start in range(0, len(id_updates), batch_size):
                                batch = id_updates[start:start + batch_size]
                                inventory_ws.batch_update(
                                    [
                                        {
                                            "range": gspread.utils.rowcol_to_a1(row_number, column_number),
                                            "values": [[sync_id]],
                                        }
                                        for row_number, column_number, sync_id in batch
                                    ],
                                    value_input_option="RAW",
                                )
                            invalidate_sheet_cache(selected_sync_sheet)
                            st.session_state["inventory_sync_id_message"] = (
                                f"已補齊 {len(id_updates)} 筆 _sync_id；既有 ID 與其他欄位未修改。"
                            )
                            st.rerun()
                        else:
                            st.success("所有有資料的庫存列都已具備 _sync_id，不需要修改。")
                except Exception as exc:
                    st.error(f"補齊 _sync_id 失敗：{type(exc).__name__}: {exc}")

    if selected_sync_sheet in {"代工送達記錄", "代工載回記錄"}:
        with st.expander("準備代工歷程永久 _sync_id", expanded=True):
            st.caption(
                "只會新增缺少的 _sync_id header，並替有資料但 ID 空白的列產生永久 ID；"
                "不會修改既有 ID 或其他業務欄位。"
            )
            required_prepare = f"PREPARE {selected_sync_sheet}"
            prepare_confirmation = st.text_input(
                f"請輸入 {required_prepare}", key="outsourcing_sync_id_confirmation"
            )
            if st.button(
                "批次補齊代工歷程 _sync_id",
                disabled=prepare_confirmation.strip() != required_prepare,
            ):
                try:
                    worksheet = get_cached_worksheet(selected_sync_sheet)
                    ledger_values = get_cached_sheet_values(selected_sync_sheet, force_reload=True)
                    if not ledger_values:
                        raise ValueError(f"{selected_sync_sheet} 沒有 header")
                    headers = [str(value).strip() for value in ledger_values[0]]
                    if "_sync_id" not in headers:
                        worksheet.update_cell(1, len(headers) + 1, "_sync_id")
                        invalidate_sheet_cache(selected_sync_sheet)
                        ledger_values = get_cached_sheet_values(selected_sync_sheet, force_reload=True)
                    id_updates = missing_outsourcing_sync_id_updates(
                        ledger_values,
                        id_prefix="delivery" if selected_sync_sheet == "代工送達記錄" else "return",
                    )
                    for start in range(0, len(id_updates), 200):
                        batch = id_updates[start:start + 200]
                        worksheet.batch_update(
                            [{
                                "range": gspread.utils.rowcol_to_a1(row_number, column_number),
                                "values": [[sync_id]],
                            } for row_number, column_number, sync_id in batch],
                            value_input_option="RAW",
                        )
                    invalidate_sheet_cache(selected_sync_sheet)
                    st.success(f"已補齊 {len(id_updates)} 筆永久 _sync_id。")
                except Exception as exc:
                    st.error(f"補齊代工歷程 _sync_id 失敗：{type(exc).__name__}: {exc}")

    st.info(
        "大型 Sheet 需要讀取所選工作表的 used range 才能計算 row hash；"
        "檢查只在按下按鈕後執行，且不會整表寫回。Google 暫時回傳 502/503/429 時會自動重試。"
    )

    run_sync_audit = st.button(
        "② 執行唯讀 Dry-run",
        type="primary",
        disabled=DATABASE_BACKEND != "turso",
        use_container_width=False,
    )
    if run_sync_audit:
        try:
            with st.spinner(f"正在讀取「{selected_sync_sheet}」並比對 Turso..."):
                audit_started = time.perf_counter()
                sheet_values = get_cached_sheet_values(selected_sync_sheet, force_reload=True)
                audit_result = import_sheet_values(
                    selected_sync_sheet,
                    sheet_values,
                    db_config=DATABASE_CONFIG,
                    dry_run=True,
                    initialize_schema=False,
                    prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                )
                audit_elapsed = time.perf_counter() - audit_started
            st.session_state["sync_audit_result"] = audit_result
            st.session_state["sync_audit_result_sheet"] = selected_sync_sheet
            st.session_state["sync_audit_elapsed"] = audit_elapsed
            st.session_state["sync_audit_prefer_sheet_color"] = (
                prefer_sheet_for_color_powders
            )
        except Exception as exc:
            st.session_state.pop("sync_audit_result", None)
            st.error(f"Dry-run 失敗：{type(exc).__name__}: {exc}")

    audit_result = st.session_state.get("sync_audit_result")
    audit_sheet = st.session_state.get("sync_audit_result_sheet")
    if (
        audit_result is not None
        and audit_sheet == selected_sync_sheet
        and st.session_state.get("sync_audit_prefer_sheet_color", False)
        == prefer_sheet_for_color_powders
    ):
        st.markdown(f"#### 檢查結果：{audit_sheet}")
        st.caption(f"耗時 {st.session_state.get('sync_audit_elapsed', 0):.2f} 秒；written 永遠應為 0。")

        metric_values = [
            ("Sheet 筆數", audit_result.sheet_rows),
            ("Turso 已知筆數", audit_result.sqlite_rows),
            ("新增", audit_result.to_insert),
            ("修改", audit_result.to_update),
            ("未變更", audit_result.unchanged),
        ]
        for column, (label, value) in zip(st.columns(len(metric_values)), metric_values):
            column.metric(label, value)

        risk_values = [
            ("實際寫入（應為 0）", audit_result.inserted_or_updated),
            ("錯誤", len(audit_result.errors)),
            ("Duplicate", len(audit_result.duplicate_ids)),
            ("Conflict", audit_result.conflicts),
            ("庫存重複風險", audit_result.inventory_duplicate_risk),
        ]
        for column, (label, value) in zip(st.columns(len(risk_values)), risk_values):
            column.metric(label, value)

        if audit_sheet == "色粉管理":
            st.markdown("#### 色粉類別實際值核對")
            sheet_category_counts = getattr(audit_result, "sheet_category_counts", None)
            database_category_counts = getattr(
                audit_result, "database_category_counts", None
            )
            if sheet_category_counts is None or database_category_counts is None:
                st.info("這是更新前保留的 Dry-run 結果；請重新執行 Dry-run 以顯示類別核對。")
            else:
                category_names = sorted(
                    set(sheet_category_counts) | set(database_category_counts)
                )
                st.dataframe(
                    customer_display.frame(pd.DataFrame([
                        {
                            "色粉類別": category,
                            "Sheet 筆數": sheet_category_counts.get(category, 0),
                            "Turso 啟用筆數": database_category_counts.get(category, 0),
                        }
                        for category in category_names
                    ])),
                    hide_index=True,
                    use_container_width=True,
                )
                st.caption(
                    "Turso 僅統計啟用資料，停用但保留歷史的主檔不列入。"
                    f"依色粉編號逐筆比較後，色粉類別不一致共 "
                    f"{getattr(audit_result, 'category_mismatches', 0)} 筆。"
                    "下拉選單中存在某個選項，不代表 Sheet 實際資料列有使用該類別。"
                )

        if audit_result.inserted_or_updated != 0:
            st.error("Dry-run 出現非零寫入計數，請停止後續操作並檢查程式。")
        elif audit_result.ok:
            st.success("Dry-run 完成：沒有 validation error、duplicate 或 conflict。")
        else:
            st.warning("Dry-run 完成，但有需要人工確認的項目；目前沒有寫入 Turso。")

        detail_groups = [
            ("Errors", audit_result.errors),
            ("Duplicate IDs", audit_result.duplicate_ids),
            ("Warnings", audit_result.warnings),
        ]
        for title, details in detail_groups:
            if details:
                with st.expander(f"{title}（{len(details)}）", expanded=title != "Warnings"):
                    for detail in details[:100]:
                        st.code(str(detail), language=None)
                    if len(details) > 100:
                        st.caption(f"畫面只顯示前 100 筆；完整 {len(details)} 筆請下載 JSON 報告。")

        report = {
            "backend": DATABASE_BACKEND,
            "sheet_name": audit_sheet,
            "dry_run": True,
            "sheet_rows": audit_result.sheet_rows,
            "database_rows": audit_result.sqlite_rows,
            "insert": audit_result.to_insert,
            "update": audit_result.to_update,
            "unchanged": audit_result.unchanged,
            "written": audit_result.inserted_or_updated,
            "errors": audit_result.errors,
            "duplicate_ids": audit_result.duplicate_ids,
            "conflicts": audit_result.conflicts,
            "inventory_duplicate_risk": audit_result.inventory_duplicate_risk,
            "warnings": audit_result.warnings,
            "sheet_category_counts": getattr(audit_result, "sheet_category_counts", {}),
            "database_category_counts": getattr(
                audit_result, "database_category_counts", {}
            ),
            "category_mismatches": getattr(audit_result, "category_mismatches", 0),
        }
        st.download_button(
            "下載 Dry-run 報告",
            data=json.dumps(report, ensure_ascii=False, indent=2),
            file_name=f"turso_dry_run_{audit_sheet}.json",
            mime="application/json",
        )

        can_initial_import = (
            DATABASE_BACKEND == "turso"
            and audit_result.ok
            and audit_result.inserted_or_updated == 0
            and audit_result.sqlite_rows == 0
        )
        if can_initial_import:
            st.divider()
            st.markdown("#### 第一次正式匯入")
            st.warning(
                "此動作會建立 Turso 正式資料與 Sheet row-hash baseline，但不會修改 Google Sheets。"
                "按下後會重新讀取 Sheet、再次 dry-run；任何 error、duplicate 或 conflict 都會整批 rollback。"
            )
            backup_confirmed = st.toggle(
                "我已備份 Google Sheet，並確認上方 dry-run 結果正確",
                key=f"sync_import_backup_{audit_sheet}",
            )
            required_confirmation = f"IMPORT {audit_sheet}"
            confirmation_text = st.text_input(
                f"請輸入 {required_confirmation}",
                key=f"sync_import_confirmation_{audit_sheet}",
            )
            start_initial_import = st.button(
                "建立 Turso 初始資料與同步 baseline",
                type="primary",
                disabled=not backup_confirmed or confirmation_text.strip() != required_confirmation,
            )
            if start_initial_import:
                write_committed = False
                try:
                    with st.spinner(f"重新檢查並正式匯入「{audit_sheet}」..."):
                        latest_values = get_cached_sheet_values(audit_sheet, force_reload=True)
                        preflight = import_sheet_values(
                            audit_sheet,
                            latest_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=True,
                            initialize_schema=False,
                            prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                        )
                        if not preflight.ok or preflight.sqlite_rows != 0:
                            st.session_state["sync_audit_result"] = preflight
                            st.session_state["sync_audit_result_sheet"] = audit_sheet
                            raise RuntimeError(
                                "最新 preflight 已改變或 baseline 已存在；正式匯入已取消，請重新檢查報告。"
                            )
                        write_result = import_sheet_values(
                            audit_sheet,
                            latest_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=False,
                            initialize_schema=False,
                            abort_on_issues=True,
                            prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                        )
                        write_committed = True
                        verification = import_sheet_values(
                            audit_sheet,
                            latest_values,
                            db_config=DATABASE_CONFIG,
                            dry_run=True,
                            initialize_schema=False,
                            prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                        )
                        if (
                            not verification.ok
                            or verification.to_insert != 0
                            or verification.to_update != 0
                            or verification.unchanged != verification.sheet_rows
                        ):
                            raise RuntimeError(
                                "正式匯入已完成，但匯入後驗證未完全 unchanged；請下載最新報告並停止後續匯入。"
                            )
                    st.session_state["sync_audit_result"] = verification
                    st.session_state["sync_audit_result_sheet"] = audit_sheet
                    st.session_state["sync_import_success"] = {
                        "sheet_name": audit_sheet,
                        "written": write_result.inserted_or_updated,
                        "unchanged": verification.unchanged,
                    }
                    st.rerun()
                except ImportAbortedError as exc:
                    st.session_state["sync_audit_result"] = exc.result
                    st.session_state["sync_audit_result_sheet"] = audit_sheet
                    st.error(f"正式匯入已完整 rollback：{exc}")
                except Exception as exc:
                    if write_committed:
                        st.error(
                            "正式匯入 transaction 已提交，但匯入後驗證失敗。請勿再次按正式匯入；"
                            f"請重新執行唯讀 Dry-run。錯誤：{type(exc).__name__}: {exc}"
                        )
                    else:
                        st.error(f"正式匯入已停止：{type(exc).__name__}: {exc}")
        elif (
            audit_result.ok
            and audit_result.sqlite_rows > 0
            and audit_sheet in set(SHEET_KEY_COLUMNS)
        ):
            pending_changes = audit_result.to_insert + audit_result.to_update
            if pending_changes == 0:
                st.info(
                    "此工作表已存在 Turso baseline，且目前沒有需要套用的新增或修改；"
                    "因此不會顯示 APPLY 輸入框，也不需要按套用。"
                )
            else:
                st.divider()
                st.markdown("#### ③ 套用 Sheet 增量變更到 Turso")
                st.warning(
                    f"本次預計新增 {audit_result.to_insert} 筆、修改 {audit_result.to_update} 筆。"
                    "此功能不處理 Sheet 刪除；按下後會重新讀取並再次 preflight，"
                    "任何 error、duplicate 或 conflict 都會整批 rollback。"
                )
                required_apply_confirmation = f"APPLY {audit_sheet}"
                apply_confirmation = st.text_input(
                    f"請輸入 {required_apply_confirmation}",
                    key=f"sync_apply_confirmation_{audit_sheet}",
                )
                apply_changes = st.button(
                    "套用新增／修改到 Turso",
                    type="primary",
                    disabled=apply_confirmation.strip() != required_apply_confirmation,
                )
                if apply_changes:
                    apply_committed = False
                    try:
                        with st.spinner(f"重新檢查並套用「{audit_sheet}」增量變更..."):
                            latest_values = get_cached_sheet_values(audit_sheet, force_reload=True)
                            preflight = import_sheet_values(
                                audit_sheet,
                                latest_values,
                                db_config=DATABASE_CONFIG,
                                dry_run=True,
                                initialize_schema=False,
                                prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                            )
                            if not preflight.ok:
                                st.session_state["sync_audit_result"] = preflight
                                st.session_state["sync_audit_result_sheet"] = audit_sheet
                                raise RuntimeError(
                                    "最新 preflight 出現 error、duplicate 或 conflict；增量套用已取消。"
                                )
                            if preflight.to_insert + preflight.to_update == 0:
                                raise RuntimeError("最新 preflight 已沒有待套用變更，請重新執行 dry-run。")
                            apply_result = import_sheet_values(
                                audit_sheet,
                                latest_values,
                                db_config=DATABASE_CONFIG,
                                dry_run=False,
                                initialize_schema=False,
                                abort_on_issues=True,
                                prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                            )
                            apply_committed = True
                            verification = import_sheet_values(
                                audit_sheet,
                                latest_values,
                                db_config=DATABASE_CONFIG,
                                dry_run=True,
                                initialize_schema=False,
                                prefer_sheet_for_color_powders=prefer_sheet_for_color_powders,
                            )
                            if (
                                not verification.ok
                                or verification.to_insert != 0
                                or verification.to_update != 0
                                or verification.unchanged != verification.sheet_rows
                            ):
                                raise RuntimeError(
                                    "增量 transaction 已提交，但套用後驗證未完全 unchanged；請勿重按。"
                                )
                        st.session_state["sync_audit_result"] = verification
                        st.session_state["sync_audit_result_sheet"] = audit_sheet
                        st.session_state["sync_apply_success"] = {
                            "sheet_name": audit_sheet,
                            "written": apply_result.inserted_or_updated,
                            "unchanged": verification.unchanged,
                        }
                        st.rerun()
                    except ImportAbortedError as exc:
                        st.session_state["sync_audit_result"] = exc.result
                        st.session_state["sync_audit_result_sheet"] = audit_sheet
                        st.error(f"增量套用已完整 rollback：{exc}")
                    except Exception as exc:
                        if apply_committed:
                            st.error(
                                "增量 transaction 已提交，但驗證失敗。請勿再次按套用；"
                                f"請重新執行唯讀 Dry-run。錯誤：{type(exc).__name__}: {exc}"
                            )
                        else:
                            st.error(f"增量套用已停止：{type(exc).__name__}: {exc}")
        elif audit_result.ok and audit_result.sqlite_rows > 0:
            st.info("此工作表目前只建立與檢查 row-hash baseline，尚未開放業務資料增量套用。")


# ===== 外部系統連結 =====
# 舊 session 若停留在已移除的頁面，直接導向新的外部連結頁。
if st.session_state.menu == "匯入備份":
    st.session_state.menu = "外部連結"

if st.session_state.menu == "外部連結":

    # 📌 標題
    # st.markdown(
    #     '<h2 style="font-size:22px; font-family:Arial; color:#dbd818;">📊 匯入備份</h2>',
    #     unsafe_allow_html=True
    # )

    # 📌 前往收帳查詢系統
    st.markdown(
        """
        <a href="https://paylist.streamlit.app/" target="_blank">
            <div style="
                display:inline-block;
                padding:6px 12px;
                background:#124466;
                color:#ffffff;
                border-radius:6px;
                margin-bottom:10px;
            ">
                🔗 前往收帳查詢系統
            </div>
        </a>
        """,
        unsafe_allow_html=True
    )
  # 📌 前往色板查詢
    st.markdown(
        """
        <a href="https://color-match-ai.streamlit.app/" target="_blank">
            <div style="
                display:inline-block;
                padding:6px 12px;
                background:#c6582f;
                color:#ffffff;
                border-radius:6px;
                margin-bottom:10px;
            ">
                🔗 前往色板查詢系統
            </div>
        </a>
        """,
        unsafe_allow_html=True
    )
# 讓重新載入按鍵高度與字體比例一致（避免文字擠壓）
st.markdown(
    """
    <style>
    /* trial compact buttons */
    div[data-testid="stButton"] > button {font-size:0.86rem !important; padding-top:0.3rem !important; padding-bottom:0.3rem !important;}
    div[data-testid="stButton"] > button[kind="secondary"] {
        min-height: 2.35rem;
        font-size: 0.98rem;
        line-height: 1.2;
        padding-top: 0.45rem;
        padding-bottom: 0.45rem;
    }
    </style>
    """,
    unsafe_allow_html=True
)

log_performance("page_render", page_render_started_at, menu=menu)
log_performance("total_authenticated_run", APP_RUN_STARTED_AT, menu=menu)
page_load_status.empty()
