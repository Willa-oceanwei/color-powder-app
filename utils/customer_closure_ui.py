"""Customer closure and recipe disposition controls."""

from datetime import datetime, timedelta, timezone

import streamlit as st

from .customer_closure_repository import ACTIONS, list_closure_recipes, record_recipe_disposition
from .customer_repository import CustomerError, customer_display_name, set_customer_active
from .shipment_repository import customer_purchase_history


def _today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def render_mark_closed(config, customer_id, on_change):
    today = _today()
    with st.expander(f"標記為停業｜{customer_id}"):
        with st.form(f"closure_{customer_id}"):
            closed_on = st.date_input("停業日期", value=today, max_value=today)
            note = st.text_area("停業備註", max_chars=500)
            st.caption("原編號和歷史單據保留；新增出貨單的客戶選單會隱藏此客戶。")
            if st.form_submit_button("確認標記停業"):
                try:
                    set_customer_active(config, customer_id, active=False, closed_on=closed_on, closure_note=note)
                except CustomerError as exc:
                    st.error(str(exc))
                else:
                    on_change(f"已標記 {customer_id} 停業")


def render_closed_customers(config, customers, on_status_change, on_recipe_change):
    closed = [customer for customer in customers if customer.get("closed_on")]
    expanded = bool(st.session_state.get("customer_closed_selection") or st.session_state.get("customer_closed_search"))
    with st.expander(f"已停業客戶（{len(closed)}）", expanded=expanded):
        if not closed:
            st.info("目前沒有已標記停業的客戶。")
            return
        names = {row["customer_id"]: f"{row['customer_id']} · {customer_display_name(row)}" for row in closed}
        query = st.text_input("搜尋已停業客戶", placeholder="輸入編號、全名或簡稱",
                              key="customer_closed_search").strip().casefold()
        matches = {row["customer_id"]: row for row in closed if not query or any(
            query in str(row.get(field) or "").casefold()
            for field in ("customer_id", "name", "short_name")
        )}
        if not matches:
            st.info("沒有符合條件的停業客戶。")
            return
        st.dataframe([{
            "客戶編號": row["customer_id"], "客戶名稱": row["name"],
            "停業日期": row["closed_on"], "停業備註": row["closure_note"],
        } for row in matches.values()], hide_index=True, use_container_width=True)
        source_id = st.selectbox("選擇停業客戶", list(matches), index=None, format_func=names.get,
                                 key="customer_closed_selection")
        if source_id is None:
            return
        if st.button("恢復為營業中", key=f"reopen_{source_id}"):
            try:
                set_customer_active(config, source_id, active=True)
            except CustomerError as exc:
                st.error(str(exc))
            else:
                on_status_change(f"已恢復 {source_id}；配方處理紀錄保留")
        _render_recipes(config, matches[source_id], customers, on_recipe_change)


def _render_recipes(config, source, customers, on_change):
    source_id = source["customer_id"]
    rows = list_closure_recipes(config, source_id)
    if not rows:
        st.info("此客戶名下沒有配方。")
        return
    st.dataframe([{
        "原配方編號": row["original_recipe_code"], "顏色": row["color"],
        "處理狀態": ACTIONS.get(row["action"], "待處理"),
        "接手客戶": row["target_customer_id"] or "", "接手配方": row["target_recipe_id"] or "",
        "生效日期": row["effective_on"] or "", "備註": row["note"] or "",
    } for row in rows], hide_index=True, use_container_width=True)
    by_id = {row["recipe_id"]: row for row in rows}
    selected = st.selectbox("選擇要查看或處理的配方", list(by_id), index=None, key=f"closure_recipe_{source_id}")
    if selected is None:
        return
    recipe = by_id[selected]
    if st.toggle("查看原客戶歷史出貨價格", key=f"closure_price_{source_id}_{selected}"):
        prices = customer_purchase_history(config, source_id, recipe["original_recipe_code"])
        if prices:
            st.dataframe([{
                "出貨日期": row["shipment_date"], "出貨單號": row["shipment_number"],
                "單位": row["unit"], "單價": row["price"], "稅別": row["tax_mode"],
            } for row in prices], hide_index=True, use_container_width=True)
        else:
            st.info("這個原配方編號沒有出貨價格紀錄。")
    if recipe["action"] == "transfer" or recipe["customer_id"] != source_id:
        st.caption("接手資料已留存。請到【配方管理】維護接手客戶的配方。")
        return
    _render_disposition(config, source, recipe, customers, on_change)


def _render_disposition(config, source, recipe, customers, on_change):
    source_id, recipe_id = source["customer_id"], recipe["recipe_id"]
    key = f"closure_disposition_{source_id}_{recipe_id}_{recipe['version']}"
    action = st.selectbox("配方處理方式", list(ACTIONS), index=None, format_func=ACTIONS.get, key=f"{key}_action")
    if action is None:
        return
    today = _today()
    with st.form(f"{key}_{action}"):
        target_id, target_code = None, ""
        if action == "transfer":
            operating = {row["customer_id"]: f"{row['customer_id']} · {customer_display_name(row)}"
                         for row in customers if row["lifecycle_status"] == "active"}
            target_id = st.selectbox("接手客戶", list(operating), index=None, format_func=operating.get)
            target_code = st.text_input("接手配方編號", value=recipe_id,
                                        help="沿用原編號會將配方交給接手客戶；填入新編號會複製配方，並封存原配方。")
        effective = st.date_input("生效日期", value=today, max_value=today)
        note = st.text_area("處理備註", max_chars=500)
        if st.form_submit_button("儲存配方處理"):
            try:
                record_recipe_disposition(config, source_id, recipe_id, action, effective,
                                          expected_version=recipe["version"], target_id=target_id,
                                          target_code=target_code, note=note)
            except CustomerError as exc:
                st.error(str(exc))
            else:
                on_change(f"已儲存 {recipe_id} 的{ACTIONS[action]}紀錄")
