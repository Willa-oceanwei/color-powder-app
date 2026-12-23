"""Schedule customer price notices and surface due quotes in shipment drafts."""

from datetime import date

import pandas as pd
import streamlit as st

from .customer_repository import customer_display_name, list_customers
from .product_repository import list_products
from .read_cache import invalidate_read_cache
from .scheduled_quote_repository import (
    QuoteError, effective_quote_notices, list_scheduled_quotes, quote_today, save_scheduled_quote,
)
from .shipment_repository import TAX_MODES


REMINDER_HELP_STYLE = """
<span id="scheduled-quote-page"></span><style>
.stApp:has(.erp-title) .stMain:has(#scheduled-quote-page) .block-container {padding-top:72px!important;}
:is(.st-key-scheduled_quote_reminder_create, .st-key-scheduled_quote_reminder_edit) [data-testid="stHorizontalBlock"] {
    flex-wrap: nowrap !important;
    gap: 0.5rem !important;
}
:is(.st-key-scheduled_quote_reminder_create, .st-key-scheduled_quote_reminder_edit) [data-testid="stHorizontalBlock"] > :is([data-testid="stColumn"], [data-testid="column"]) {
    flex: 0 0 auto !important;
    width: auto !important;
    min-width: 0 !important;
}
:is(.st-key-scheduled_quote_reminder_create, .st-key-scheduled_quote_reminder_edit) [data-testid="stPopover"] button {
    width: 1.75rem;
    min-height: 1.75rem;
    padding: 0 !important;
    border-radius: 50% !important;
}
:is(.st-key-scheduled_quote_reminder_create, .st-key-scheduled_quote_reminder_edit) [data-testid="stPopover"] button svg {
    display: none;
}
[data-testid="stPopoverBody"]:has([class*="st-key-scheduled_quote_reminder_help_"]) {
    width: min(22rem, calc(100vw - 2rem)) !important;
    box-sizing: border-box;
}
</style>
"""


PRODUCT_LOOKUP_LIMIT = 50
PRODUCT_LOOKUP_STATE = "scheduled_quote_product_lookup"


def _use_product_code(prefix, lookup_key):
    lookup = st.session_state.get(lookup_key, {})
    code = st.session_state.get(prefix + "product_choice")
    if lookup.get("prefix") == prefix and code in lookup["choices"]:
        st.session_state[prefix + "code"] = code


def _render_product_lookup(config, prefix, lookup_key):
    lookup = st.session_state.get(lookup_key, {})
    if lookup.get("prefix") != prefix:
        lookup = {}
        st.session_state.pop(lookup_key, None)
    with st.expander("用品名或貨號查詢", expanded=bool(lookup)):
        keyword_col, search_col = st.columns([3, 1], vertical_alignment="bottom")
        keyword = keyword_col.text_input("搜尋貨品", key=prefix + "product_keyword",
                                         placeholder="例如：分散劑").strip()
        if search_col.form_submit_button("搜尋貨品"):
            lookup = {}
            st.session_state.pop(lookup_key, None)
            st.session_state.pop(prefix + "product_choice", None)
            if not keyword:
                st.info("請先輸入品名、貨號或規格。")
            else:
                try:
                    products = list_products(config, query=keyword)
                except Exception:
                    st.error("貨品資料暫時無法讀取，請再搜尋一次。")
                else:
                    choices = {}
                    for product in products[:PRODUCT_LOOKUP_LIMIT]:
                        code = product["product_id"]
                        details = [code, product["name"], product["specification"], product["sales_unit"]]
                        choices[code] = " · ".join(detail for detail in details if detail)
                    lookup = dict(prefix=prefix, keyword=keyword, choices=choices, count=len(products))
                    st.session_state[lookup_key] = lookup
        if lookup:
            choices = lookup["choices"]
            if not choices:
                st.info(f"找不到符合「{lookup['keyword']}」的在用貨品。可換關鍵字或手填貨號。")
            else:
                if lookup["count"] > PRODUCT_LOOKUP_LIMIT:
                    st.caption(f"顯示前 {PRODUCT_LOOKUP_LIMIT} 筆，請輸入更完整的關鍵字縮小範圍。")
                result_col, apply_col = st.columns([3, 1], vertical_alignment="bottom")
                result_col.selectbox("搜尋結果", list(choices), index=None, format_func=choices.__getitem__,
                                     key=prefix + "product_choice", placeholder="選擇要帶入的貨品")
                apply_col.form_submit_button("帶入貨品編號", on_click=_use_product_code, args=(prefix, lookup_key))


def render_scheduled_quotes(config):
    st.html(REMINDER_HELP_STYLE)
    title_col, reload_col = st.columns([6, 1], vertical_alignment="center")
    title_col.subheader("預告報價")
    if reload_col.button("重讀報價", key="scheduled_quote_reload", use_container_width=True):
        invalidate_read_cache(config)
    st.caption("生效日到達後，相同客戶的出貨單輸入相同貨號會提醒新報價；單價由你確認填入。")
    if message := st.session_state.pop("scheduled_quote_saved", None):
        st.success(message)
    try:
        customers = list_customers(config, include_inactive=True)
        quotes = list_scheduled_quotes(config, include_inactive=True)
    except Exception:
        st.error("報價資料讀取失敗，請稍後重讀")
        return
    names = {c["customer_id"]: customer_display_name(c) for c in customers}
    by_id = {q["quote_id"]: q for q in quotes}
    def quote_label(key):
        q = by_id[key]
        customer = names.get(q["customer_id"], q["customer_name"])
        return (f"{q['customer_id']} {customer} · {q['product_code']} · {q['effective_date']} · "
                f"{q['price']} / {q['unit']} · {q['tax_mode']}" + ("（停用）" if not q["active"] else ""))

    create_tab, edit_tab = st.tabs(["新增預告報價", "修改預告報價"])
    with create_tab:
        _render_quote_form(config, {}, customers, names)
    with edit_tab:
        if quotes:
            selected = st.selectbox("選擇要修改的報價", list(by_id), index=None,
                placeholder="輸入客戶名稱、客戶編號或貨品編號搜尋", format_func=quote_label,
                key="scheduled_quote_edit_selected")
            if selected in by_id:
                _render_quote_form(config, by_id[selected], customers, names)
        else:
            st.info("尚無可修改的報價，請先到「新增預告報價」新增。")
    _render_quote_table(quotes, names)


def _render_quote_form(config, current, customers, names):
    selected = current.get("quote_id", "")
    mode = "edit" if current else "create"
    prefix = f"quote_{selected}_{current.get('version', 0)}_"
    options = [""] + [c["customer_id"] for c in customers if c["lifecycle_status"] == "active"]
    if current.get("customer_id") and current["customer_id"] not in options:
        options.append(current["customer_id"])
    with st.form(f"scheduled_quote_form_{mode}", enter_to_submit=False):
        cols = st.columns(2)
        customer_id = cols[0].selectbox("客戶", options,
            index=options.index(current.get("customer_id", "")), key=prefix + "customer",
            format_func=lambda value: f"{value} · {names.get(value, value)}" if value else "請選擇客戶")
        code = cols[1].text_input("貨品編號", value=current.get("product_code", ""), key=prefix + "code")
        _render_product_lookup(config, prefix, f"{PRODUCT_LOOKUP_STATE}_{mode}")
        cols = st.columns(3)
        price = cols[0].text_input("新單價", value=current.get("price", ""), key=prefix + "price")
        unit = cols[1].text_input("單位", value=current.get("unit", "KG"), key=prefix + "unit")
        tax_mode = cols[2].selectbox("課稅方式", TAX_MODES,
            index=TAX_MODES.index(current.get("tax_mode", "外加")), key=prefix + "tax")
        effective_date = st.date_input("生效日期", value=date.fromisoformat(current["effective_date"]) if current else quote_today(), key=prefix + "date")
        notes = st.text_area("備註", value=current.get("notes", ""), key=prefix + "notes")
        with st.container(key=f"scheduled_quote_reminder_{mode}"):
            reminder_col, help_col = st.columns(2, vertical_alignment="center")
            active = reminder_col.toggle("啟用此報價提醒", value=bool(current.get("active", True)), key=prefix + "active")
            with help_col.popover("?", help="報價提醒說明"), st.container(key=f"scheduled_quote_reminder_help_{mode}"):
                st.markdown(
                    "**補登已出貨的報價**　請保持啟用並填寫實際生效日，"
                    "之後可在「貨品&交易明細」查到這筆價格紀錄。\n\n"
                    "**啟用後**　報價生效後，編輯相同客戶、相同貨號的出貨單會顯示提醒，"
                    "單價由你確認。\n\n"
                    "**停用後**　這筆資料仍保留在「預告報價」管理頁。"
                )
        submitted = st.form_submit_button("儲存修改" if current else "儲存預告報價", type="primary")
    if submitted:
        try:
            save_scheduled_quote(config, dict(current, customer_id=customer_id, product_code=code,
                price=price, unit=unit, tax_mode=tax_mode, effective_date=effective_date.isoformat(), notes=notes, active=active))
        except QuoteError as error:
            st.error(str(error))
        except Exception:
            st.error("儲存失敗，請確認資料庫連線後重試")
        else:
            st.session_state.scheduled_quote_saved = "預告報價已修改" if current else "預告報價已儲存"
            st.rerun()


def _render_quote_table(quotes, names):
    if quotes:
        st.dataframe(pd.DataFrame([{
            "客戶": f"{q['customer_id']} · {names.get(q['customer_id'], q['customer_name'])}",
            "貨品編號": q["product_code"], "新單價": q["price"], "單位": q["unit"],
            "課稅方式": q["tax_mode"], "生效日期": q["effective_date"],
            "狀態": "停用" if not q["active"] else "已生效" if q["effective_date"] <= quote_today().isoformat() else "待生效",
            "備註": q["notes"],
        } for q in quotes]), hide_index=True, use_container_width=True)
    else:
        st.info("尚未設定預告報價")


def render_shipment_quote_notices(config, document):
    try:
        quotes = effective_quote_notices(config, document.get("customer_id"), document.get("items", []))
    except Exception:
        st.warning("預告報價提醒暫時無法讀取，請重試或至「預告報價」確認。")
        return
    seen = set(st.session_state.get("shipment_quote_notices_seen", ()))
    current = set()
    for quote in quotes:
        identity = (repr(config), st.session_state.get("shipment_epoch", 0),
                    document.get("customer_id"), quote["quote_id"], quote["version"])
        current.add(identity)
        text = (f"已有新報價｜客戶 {quote['customer_id']}｜貨號 {quote['product_code']}｜"
                f"新單價 {quote['price']} / {quote['unit']}（{quote['tax_mode']}）｜"
                f"生效日 {quote['effective_date']}")
        st.warning(text + (f"｜{quote['notes']}" if quote["notes"] else "") + "。請確認出貨單單價。")
        if identity not in seen:
            st.toast(text, icon="🔔")
    st.session_state.shipment_quote_notices_seen = current
