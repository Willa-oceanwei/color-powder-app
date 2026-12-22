"""Compact product history filters and optional customer checkboxes."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html import escape

import pandas as pd
import streamlit as st

from .product_repository import ProductError, get_product
from .product_transaction_report import product_transactions, product_price_changes, product_price_notices
from .shipment_print import display_price
from .shipment_repository import ShipmentError
from .shipment_ui import COMPACT_STYLE
from .transaction_shortcuts import submit_on_enter


def quantity_summary(rows):
    totals = Counter()
    for row in rows:
        unit = str(row["unit"] or "").strip() or "未標示單位"
        if unit.lower() == "kg":
            unit = "kg"
        totals[unit] += Decimal(str(row["quantity"] or 0))
    parts = []
    for unit, total in totals.items():
        number = format(total, ",f")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        parts.append(f"{number} {unit}")
    return "　·　".join(parts) or "0"


def taiwan_timestamp(value):
    if not value:
        return ""
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _query_help():
    with st.popover("查詢說明", use_container_width=True):
        st.write("基本資料只顯示單一編號。選擇全部時採輸入的編號。最近出貨日與調價日涵蓋所有客戶及全部期間，調價日只計已生效且價格有變動的預告報價。")
        st.write("以出貨明細查詢；同主編號有不同字母尾碼時，可選單一編號或全部列出，作廢單不列入。")
        st.write("勾選「包含相關配方」，會納入已登記原始配方的關聯，以及字母和 -1 等尾碼。"
                 "五位數的主編號按後四碼找相關配方，例如 52814 會查到 82814M-1。"
                 "有字首的主編號會保留字首，例如 C10499、B00886、A1434。")
        st.write("日期留白會查全部期間；登錄時間顯示台灣時間。")
        st.write("右側客戶可複選，未勾選時顯示全部客戶。")
        st.write("售價異動依同一編號、客戶、單位、課稅方式比較成交單價；保留初始售價，相同價格不重複列出。")
        st.write("日期範圍只篩選顯示結果，比價仍會參照較早的交易；這不是舊單修改前後的稽核紀錄。")
        st.write("價格提示採「預告報價」的生效日。沒有已生效報價時，顯示該客戶最早有單價的出貨紀錄。")


def _price_notice_text(notice):
    day = date.fromisoformat(notice["date"])
    unit = "kg" if notice["unit"] == "KG" else notice["unit"]
    suffix = f"元/{unit}" if unit else "元"
    price = f"{display_price(notice['price'])} {suffix}"
    if notice["previous_price"] is not None:
        price = f"從 {display_price(notice['previous_price'])} {suffix} 調為 {price}"
    return (f"{day.year - 1911}/{day:%m/%d} {notice['kind']} · "
            f"{notice['code']} · {notice['customer_id']} {notice['customer_name']} · {price}（{notice['tax_mode']}）")


def _render_price_notices(notices, chosen_code, customers=()):
    if notices is None:
        st.warning("價格提示暫時無法讀取，可繼續查閱交易明細。")
        return
    notices = [notice for notice in notices if (chosen_code == "__all__" or notice["code"] == chosen_code)
               and (not customers or notice["customer_id"] in customers)]
    if notices:
        st.info(_price_notice_text(notices[0]))
    if len(notices) > 1:
        with st.expander(f"其他價格紀錄（{len(notices) - 1} 筆）"):
            for notice in notices[1:]:
                st.write(_price_notice_text(notice))


def _render_product_card(config, result, code, latest, notices):
    # Keep only display fields, scoped to this search and exact product.
    products = result.setdefault("product_summaries", {})
    if code not in products:
        try:
            product = get_product(config, code)
            products[code] = {key: product.get(key) for key in ("name", "category", "base_unit")}
        except ProductError:
            products[code] = {}
        except Exception:
            products[code] = None
    summary = products[code]
    product = summary or {}
    name = product.get("name") or latest.get("name") or ""
    adjustment = max((item["date"] for item in notices or []
                      if item["code"] == code and item["kind"] == "價格調整"), default="尚無紀錄")
    fields = (
        ("類別", product.get("category") or "—"),
        ("基本單位", product.get("base_unit") or "—"),
        ("最近出貨日", latest.get("shipment_date") or "尚無紀錄"),
        ("最近價格調整日", adjustment if notices is not None else "讀取失敗"),
    )
    note = ""
    if summary is None:
        note = "主檔讀取失敗"
    elif not summary:
        note = "查無貨品主檔，品名取自最近出貨單" if name else "查無貨品主檔"
    values = "".join(f"<div><span>{label}</span><strong>{escape(str(value))}</strong></div>"
                     for label, value in fields)
    identity = f"<strong>{escape(code)}　{escape(str(name))}</strong>"
    if note:
        identity += f"<small>{note}</small>"
    st.markdown(f'<div class="history-product"><div><span>貨品編號／品名</span>{identity}</div>'
                f'{values}</div>', unsafe_allow_html=True)


def render_product_transactions(config):
    st.html(COMPACT_STYLE.replace("shipment-page", "product-history-page"))
    st.html('''<style>
    .main:has(#product-history-page) .block-container,
    .stApp:has(.erp-title) .main:has(#product-history-page) .block-container {margin-top:0!important;padding-top:28px!important;}
    .main:has(#product-history-page) :is([data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"]) {margin:0!important;display:flow-root;}
    .stMain:has(#product-history-page) [data-testid="stForm"] {
        background:transparent!important;border:0!important;padding:4px 0 10px!important;}
    .stMain:has(#product-history-page) [data-testid="stForm"] [data-testid="stElementContainer"]:has(iframe) {
        display:none!important;}
    @media(min-width:769px) {
        .stMain:has(#product-history-page) [data-testid="stForm"] [data-testid="stHorizontalBlock"] {
            display:grid!important;grid-template-columns:1fr 1fr 1fr minmax(88px,0.45fr);align-items:end;}
        .stMain:has(#product-history-page) [data-testid="stForm"] [data-testid="stColumn"] {
            width:100%!important;min-width:0!important;}
    }
    .history-counts {padding:8px 0 18px;color:#b6cada;font-size:14px;line-height:20px;}
    .stMain:has(#product-history-page) .st-key-product_history_expand_family label p {color:#d5e5f0!important;}
    .history-product {display:grid;grid-template-columns:1.6fr 1fr .8fr 1fr 1.15fr;
        align-items:start;gap:14px;background:#112332;border:1px solid #2c4354;border-radius:8px;
        padding:14px 18px;margin:4px 0 12px;overflow-wrap:anywhere;line-height:1.4;}
    .history-product span,.history-product small {display:block;color:#a5bac9;font-size:13px;}
    .history-product strong {display:block;color:#f3f8fb;font-size:16px;margin-top:4px;}
    .history-product small {margin-top:3px;font-size:12px;}
    @media(max-width:1050px) {
        .history-product {grid-template-columns:repeat(2,minmax(0,1fr));}
        .history-product > div:first-child {grid-column:1/-1;}
    }
    </style>''')
    title, related, help_col = st.columns([4, 1.6, 1], vertical_alignment="center")
    title.subheader("貨品&交易明細")
    expand_family = related.toggle("包含相關配方", key="product_history_expand_family")
    with help_col:
        _query_help()
    with st.form("product_history_filters", enter_to_submit=True):
        code_col, start_col, end_col, submit_col = st.columns([2, 1, 1, 0.7], vertical_alignment="bottom")
        code = code_col.text_input("貨品／配方編號", key="product_history_code",
                                   placeholder="輸入編號後按 Enter 查詢").strip()
        start = start_col.date_input("起始出貨日期（選填）", value=None, key="product_history_start")
        end = end_col.date_input("結束出貨日期（選填）", value=None, key="product_history_end")
        submitted = submit_col.form_submit_button("查詢", use_container_width=True)
        submit_on_enter(
            ".st-key-product_history_start, .st-key-product_history_end",
            '[data-testid="stFormSubmitButton"] button',
        )
    previous = st.session_state.get("product_history_result")
    scope_changed = (previous and previous["config"] == repr(config)
                     and expand_family != previous.get("expand_family", False))
    if submitted or scope_changed:
        if not submitted:
            code, start, end = previous["code"], previous["start"], previous["end"]
        try:
            all_rows = product_transactions(config, code, start, end, include_prior=True,
                                            include_related=True, expand_family=expand_family)
            in_period = lambda row: (not start or row["shipment_date"] >= start.isoformat()) and (
                not end or row["shipment_date"] <= end.isoformat())
            rows = [row for row in all_rows if in_period(row)]
            prices = [row for row in product_price_changes(all_rows) if in_period(row)]
        except ShipmentError as error:
            st.session_state.pop("product_history_result", None)
            st.error(str(error))
        except Exception:
            st.session_state.pop("product_history_result", None)
            st.error("交易明細讀取失敗，請稍後重新查詢")
        else:
            try:
                notices = product_price_notices(config, code, all_rows, expand_family=expand_family)
            except Exception:
                notices = None
            epoch = st.session_state.get("product_history_epoch", 0) + 1
            st.session_state.product_history_epoch = epoch
            st.session_state.product_history_result = {
                "config": repr(config), "code": code.upper(), "start": start, "end": end, "expand_family": expand_family,
                "rows": rows, "all_rows": all_rows, "price_changes": prices, "price_notices": notices, "epoch": epoch}
    result = st.session_state.get("product_history_result")
    if not result or result["config"] != repr(config):
        return
    family_rows = result["rows"]
    rows = family_rows
    latest_by_code = {}
    for row in result.get("all_rows", family_rows):
        latest_by_code.setdefault(str(row["code"]).strip().upper(), row)
    price_notices = result.get("price_notices", [])
    matching_codes = list(dict.fromkeys([*latest_by_code, *(notice["code"] for notice in price_notices or [])]))
    chosen_code = result["code"] if result["code"] in matching_codes or not matching_codes else matching_codes[0]
    if len(matching_codes) > 1:
        notice_col, choice_col = st.columns([3, 2], vertical_alignment="center")
        latest = next(iter(latest_by_code.values()), None)
        caption = f"找到 {len(matching_codes)} 個相近編號"
        if latest:
            caption += f"；最近出貨：{latest['code']} · {latest['shipment_date']}（全部期間）"
        notice_col.info(caption)
        options = ["__all__"] + matching_codes
        default = 0 if result.get("expand_family") or result["code"] not in options else options.index(result["code"])
        chosen_code = choice_col.selectbox(
            "選擇查詢編號", options, index=default, key=f"product_history_variant_{result['epoch']}",
            format_func=lambda value: "全部相近編號" if value == "__all__" else
                f"{value} · 最近 {latest_by_code[value]['shipment_date']}" if value in latest_by_code else f"{value} · 有價格紀錄")
        rows = [row for row in family_rows if chosen_code == "__all__"
                or str(row["code"]).strip().upper() == chosen_code]
    elif chosen_code != result["code"]:
        latest = latest_by_code.get(chosen_code)
        hint = f"最近出貨：{latest['shipment_date']}" if latest else "有價格紀錄"
        st.info(f"查無 {result['code']} 的交易；相近編號 {chosen_code} {hint}")
    card_code = result["code"] if chosen_code == "__all__" or len(matching_codes) < 2 else chosen_code
    _render_product_card(config, result, card_code, latest_by_code.get(card_code, {}), price_notices)
    if not family_rows:
        _render_price_notices(price_notices, chosen_code)
        st.info("沒有符合條件的出貨記錄")
        return
    customers = {}
    for row in family_rows:
        customers.setdefault(row["customer_id"], row["customer_name"])
    selected = []
    if len(customers) > 1:
        table_col, customer_col = st.columns([3, 1])
        with customer_col:
            st.markdown("**客戶篩選**")
            st.caption("可複選；未勾選顯示全部客戶" + ("（筆數含相近編號）" if len(latest_by_code) > 1 else ""))
            counts = Counter(row["customer_id"] for row in family_rows)
            with st.container(height=min(360, max(160, 56 * len(customers) + 24)), border=True):
                for index, customer_id in enumerate(sorted(customers)):
                    if st.toggle(f"{customer_id} · {customers[customer_id]}（{counts[customer_id]} 筆）",
                                 key=f"product_history_customer_{result['epoch']}_{index}"):
                        selected.append(customer_id)
    else:
        table_col = st.container()
    visible = [row for row in rows if not selected or row["customer_id"] in selected]
    with table_col:
        if selected and len(latest_by_code) > 1:
            latest_customer = next((row for row in result.get("all_rows", family_rows) if row["customer_id"] in selected), None)
            if latest_customer:
                st.caption(f"所選客戶最近一筆出貨：{latest_customer['customer_id']} · {latest_customer['code']} · {latest_customer['shipment_date']}（全部期間）")
        stats = ((len(visible), "筆明細"), (len({r['shipment_id'] for r in visible}), "張出貨單"),
                 (len({r['customer_id'] for r in visible}), "位客戶"))
        counts_text = "　·　".join(f"{count} {label}" for count, label in stats)
        st.markdown(f'<div class="history-counts">{counts_text}</div>', unsafe_allow_html=True)
        labels = {"shipment_date": "出貨日期", "created_at": "登錄時間（台灣）", "shipment_number": "出貨單號",
                  "customer_id": "客戶編號", "customer_name": "客戶名稱", "code": "貨品／配方編號", "name": "品名",
                  "quantity": "數量", "unit": "單位", "price": "單價", "amount": "明細金額", "tax_mode": "課稅方式",
                  "order_number": "採購單號", "notes": "明細備註"}
        detail_tab, price_tab = st.tabs(["交易明細", "售價異動"])
        with detail_tab:
            frame = pd.DataFrame(visible, columns=list(labels))
            frame["created_at"] = frame["created_at"].map(taiwan_timestamp)
            st.dataframe(frame.rename(columns=labels), hide_index=True, use_container_width=True,
                         height=min(550, max(150, 36 * (len(visible) + 1))))
            st.markdown(f"**總數量：{quantity_summary(visible)}**")
        with price_tab:
            _render_price_notices(price_notices, chosen_code, selected)
            st.caption("同一編號、客戶、單位及課稅方式分別比較；第一筆註記初始售價，後續僅列變價記錄。")
            changes = [row for row in result.get("price_changes", [])
                       if (not selected or row["customer_id"] in selected)
                       and (chosen_code == "__all__" or str(row["code"]).strip().upper() == chosen_code)]
            if not changes:
                st.info("此期間沒有初始售價或售價異動記錄。")
            else:
                price_labels = {"shipment_date": "日期", "code": "貨品／配方編號", "price_event": "異動類型",
                                "customer_id": "客戶編號", "customer_name": "客戶名稱",
                                "previous_price": "原單價", "price": "新單價", "price_change": "漲跌",
                                "unit": "單位", "tax_mode": "課稅方式", "shipment_number": "出貨單號"}
                st.dataframe(pd.DataFrame(changes, columns=list(price_labels)).rename(columns=price_labels),
                             hide_index=True, use_container_width=True,
                             height=min(550, max(150, 36 * (len(changes) + 1))))
