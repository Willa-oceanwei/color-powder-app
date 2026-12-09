"""Streamlit views for purchase orders and shipment intake."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
import uuid

import pandas as pd
import streamlit as st

from .inventory_repository import is_carwash_transfer_inventory_movement
from .purchase_pdf import purchase_pdf
from .purchase_repository import (
    COMPANIES, PURCHASE_SYNC_PREFIX, UNITS, PurchaseError, companies_with_stamps, create_order,
    list_item_codes, order_stamp, order_status, receive_shipment, register_shipment,
    remaining_quantities, save_company_stamp, save_item_code,
)
from .supplier_repository import list_suppliers


def _today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def _supplier_select(config, key):
    try:
        suppliers = {row["supplier_id"]: row["name"] for row in list_suppliers(config)}
    except Exception:
        logging.exception("Could not load purchase suppliers")
        st.error("暫時無法載入供應商，請稍後再試。")
        return None
    return st.selectbox("供應商", list(suppliers), index=None, placeholder="選擇供應商",
                        format_func=lambda code: f"{code}｜{suppliers[code]}", key=key)


def _download(config, order, key):
    try:
        stamp = order_stamp(config, order["id"])
    except Exception:
        logging.exception("Could not load purchase order stamp")
        st.error("暫時無法確認採購單的章圖，請稍後再匯出 PDF。")
        return
    show_prices = st.toggle("顯示單價與金額", key=f"{key}_prices")
    suffix = "含價格" if show_prices else "不含價格"
    if stamp is None:
        st.caption("這張採購單開立時未設定確認章。")
    st.download_button("下載採購單 PDF", purchase_pdf(order, show_prices, stamp_png=stamp),
                       file_name=f"採購單-{order['number']}-{suffix}.pdf", mime="application/pdf",
                       key=f"{key}_download", on_click="ignore")


def render_order_form(config, orders):
    supplier_id = _supplier_select(config, "po_new_supplier")
    draft = st.session_state.setdefault("po_draft", uuid.uuid4().hex)
    with st.form(f"po_form_{draft}"):
        company_col, date_col, number_col = st.columns(3)
        company = company_col.selectbox("開單公司", COMPANIES)
        order_date = date_col.date_input("採購日期", _today())
        default_number = f"PO-{_today():%Y%m%d}-{draft[:8].upper()}"
        number = number_col.text_input("採購單號", default_number, max_chars=60)
        columns = {
            "supplier_code": st.column_config.TextColumn("供應商料號"),
            "name": st.column_config.TextColumn("品名及規格"),
            "quantity": st.column_config.NumberColumn("數量", min_value=0),
            "unit": st.column_config.SelectboxColumn("單位", options=UNITS, default="kg"),
            "price": st.column_config.NumberColumn("單價", min_value=0),
        }
        initial = pd.DataFrame([{"supplier_code": "", "name": "", "quantity": 0.0, "unit": "kg",
                                 "price": None}]).astype({"price": "Float64"})
        edited = st.data_editor(initial, num_rows="dynamic", hide_index=True, column_config=columns,
                                use_container_width=True, key=f"po_items_{draft}")
        notes = st.text_area("採購單備註", max_chars=2000)
        if st.form_submit_button("儲存採購單", type="primary"):
            try:
                rows = edited.astype(object).where(edited.notna(), None).to_dict("records")
                create_order(config, draft, number, company, supplier_id, order_date, notes, rows)
            except PurchaseError as exc:
                st.error(str(exc))
            else:
                st.session_state["po_saved"] = draft
                del st.session_state["po_draft"]
                st.rerun()
    saved = next((order for order in orders if order["id"] == st.session_state.get("po_saved")), None)
    if saved:
        st.success(f"已儲存採購單 {saved['number']}")
        _download(config, saved, f"po_new_{saved['id']}")
    _render_stamp_settings(config)


def _render_stamp_settings(config):
    with st.expander("確認章設定"):
        try:
            configured = companies_with_stamps(config)
        except Exception:
            logging.exception("Could not load purchase company stamp settings")
            st.error("暫時無法載入確認章設定，請稍後再試。")
            return
        for company in COMPANIES:
            status = "已存章圖" if company in configured else "尚未設定"
            st.caption(f"{company}｜{status}")
        with st.form("po_stamp_settings"):
            company = st.selectbox("確認章所屬公司", COMPANIES, index=None, placeholder="選擇公司抬頭")
            image = st.file_uploader("確認章圖片", type=["png", "jpg", "jpeg"],
                                     help="單張最多 3 MB，建議使用透明背景的 PNG。")
            st.caption("新開的採購單會沿用開立當時的章圖。")
            if st.form_submit_button("儲存確認章"):
                try:
                    save_company_stamp(config, company, image.getvalue() if image else b"")
                except PurchaseError as exc:
                    st.error(str(exc))
                else:
                    st.toast(f"已儲存 {company} 的確認章")
                    st.rerun()


def render_code_mapping(config):
    supplier_id = _supplier_select(config, "po_mapping_supplier")
    if not supplier_id:
        return
    codes = list_item_codes(config, supplier_id)
    with st.form(f"po_codes_{supplier_id}"):
        left, right = st.columns(2)
        supplier_code = left.text_input("供應商料號")
        powder_id = right.text_input("內部色粉編號")
        if st.form_submit_button("儲存或更新料號對照"):
            try:
                save_item_code(config, supplier_id, supplier_code, powder_id)
                st.toast("料號對照已儲存")
                st.rerun()
            except PurchaseError as exc:
                st.error(str(exc))
    if codes:
        st.dataframe([{"供應商料號": code, "內部色粉編號": powder} for code, powder in codes.items()],
                     hide_index=True, use_container_width=True)


def _matches(query, values):
    return not query or any(query in str(value).casefold() for value in values)


def render_history(config, orders, movements):
    query_col, source_col, status_col = st.columns(3)
    query = query_col.text_input("搜尋單號、供應商或料號", key="po_history_search").strip().casefold()
    source = source_col.selectbox("來源", ["全部", "採購單", "電話／手動進貨"], key="po_history_source")
    status = status_col.selectbox("採購單出貨狀態", ["全部", "待出貨", "部分出貨", "全部出貨"],
                                  key="po_history_status", disabled=source == "電話／手動進貨")
    visible_orders = []
    history = []
    if source != "電話／手動進貨":
        for order in orders:
            codes = [item[key] for item in order["items"] for key in ("supplier_code", "powder_id", "name")]
            codes.extend(item["powder_id"] for shipment in order["shipments"] for item in shipment["actual"] or [])
            state = order_status(order)
            if (status == "全部" or status == state) and _matches(
                query, [order["number"], order["supplier_name"], order["supplier_id"], *codes]
            ):
                visible_orders.append(order)
                history.append({
                    "日期": order["date"], "來源": "採購單", "採購單號": order["number"],
                    "供應商": order["supplier_name"], "品項": "、".join(
                        item["supplier_code"] or item["name"] for item in order["items"]
                    ), "出貨狀態": state,
                })
    if source == "電話／手動進貨" or (source == "全部" and status == "全部"):
        for move in movements:
            if (move["類型"] != "進貨" or move.get("沖銷狀態", "有效") != "有效"
                    or move["_sync_id"].startswith(PURCHASE_SYNC_PREFIX)
                    or is_carwash_transfer_inventory_movement(move)):
                continue
            if _matches(query, [move["廠商編號"], move["廠商名稱"], move["色粉編號"]]):
                history.append({
                    "日期": move["日期"][:10].replace("/", "-"), "來源": "電話／手動進貨", "採購單號": "",
                    "供應商": move["廠商名稱"] or move["廠商編號"],
                    "品項": f"{move['色粉編號']} × {move['數量']} {move['單位']}", "出貨狀態": "已入庫",
                })
    if not history:
        st.info("沒有符合條件的採購記錄")
        return
    st.dataframe(sorted(history, key=lambda row: row["日期"], reverse=True),
                 hide_index=True, use_container_width=True)
    if visible_orders:
        by_id = {order["id"]: order for order in visible_orders}
        order_id = st.selectbox("查看採購單明細", list(by_id), index=None, key="po_history_detail",
                                format_func=lambda key: by_id[key]["number"])
        if order_id:
            _render_order_detail(config, by_id[order_id])


def _render_order_detail(config, order):
    remaining = remaining_quantities(order)
    st.dataframe([{
        "供應商料號": item["supplier_code"], "內部色粉編號": item["powder_id"],
        "品名及規格": item["name"], "單位": item["unit"], "採購數量": item["quantity"],
        "已出貨": str(Decimal(item["quantity"]) - rest), "待出貨": str(rest),
    } for item, rest in zip(order["items"], remaining)], hide_index=True, use_container_width=True)
    _download(config, order, f"po_history_{order['id']}")
    if order["shipments"]:
        st.dataframe([{
            "批次": shipment["id"][:8], "出貨日期": shipment["date"],
            "出貨品項": _shipment_summary(order, shipment["items"]),
            "進貨狀態": "已核對" if shipment["received_date"] else "待核對入庫",
            "到貨日期": shipment["received_date"] or "",
            "實收品項": _shipment_summary(order, shipment["actual"] or []),
        } for shipment in order["shipments"]], hide_index=True, use_container_width=True)
    if not any(remaining):
        return
    order_id = order["id"]
    draft_key = f"po_shipment_draft_{order_id}"
    draft = st.session_state.setdefault(draft_key, uuid.uuid4().hex)
    with st.form(f"po_ship_{draft}"):
        shipped_date = st.date_input("出貨日期", _today())
        quantities = []
        for index, (item, rest) in enumerate(zip(order["items"], remaining)):
            label = item["supplier_code"] or item["name"]
            if rest:
                quantities.append(st.number_input(
                    f"{index + 1}. {label}｜本次出貨量（{item['unit']}，待出貨 {rest}）",
                    min_value=0.0, max_value=float(rest), step=0.01, format="%.6f",
                ))
            else:
                quantities.append(0)
        if st.form_submit_button("確認出貨並帶入進貨"):
            try:
                register_shipment(config, draft, order_id, shipped_date, quantities)
            except PurchaseError as exc:
                st.error(str(exc))
            else:
                del st.session_state[draft_key]
                st.session_state["po_select_new_receipt"] = draft
                st.toast("已登記出貨，可在【進貨新增】核對入庫")
                st.rerun()


def _shipment_summary(order, items):
    labels = []
    for row in items:
        item = order["items"][row["line"]]
        label = row.get("powder_id") or item["supplier_code"] or item["name"]
        labels.append(f"{label} × {row['quantity']} {item['unit']}")
    return "、".join(labels)


def render_pending_receipts(config, orders, invalidate_inventory):
    pending = {
        shipment["id"]: (order, shipment)
        for order in orders for shipment in order["shipments"] if not shipment["received_date"]
    }
    if not pending:
        st.session_state.pop("po_receipt_batch", None)
        return
    new_batch = st.session_state.pop("po_select_new_receipt", None)
    if new_batch in pending:
        st.session_state["po_receipt_batch"] = new_batch
    elif st.session_state.get("po_receipt_batch") not in pending:
        st.session_state.pop("po_receipt_batch", None)
    with st.expander(f"採購單待核對入庫（{len(pending)} 批）", expanded=True):
        batch = st.selectbox(
            "出貨批次", list(pending), index=None, key="po_receipt_batch",
            format_func=lambda value: f"{pending[value][0]['number']}｜{pending[value][0]['supplier_name']}｜"
                                      f"{pending[value][1]['date']}｜{value[:8]}",
        )
        if not batch:
            return
        order, shipment = pending[batch]
        codes = list_item_codes(config, order["supplier_id"])
        with st.form(f"po_receive_{batch}"):
            received_date = st.date_input("實際到貨日期", _today())
            st.caption(f"供應商 {order['supplier_name']}｜出貨日期 {shipment['date']}")
            rows = []
            for shipped in shipment["items"]:
                line = shipped["line"]
                item = order["items"][line]
                label = item["supplier_code"] or item["name"]
                left, right = st.columns(2)
                powder = left.text_input(f"{line + 1}. {label}｜內部色粉編號",
                                         value=item["powder_id"] or codes.get(item["supplier_code"].upper(), ""))
                actual = right.number_input(
                    f"{line + 1}. {label}｜實收量（{item['unit']}，出貨 {shipped['quantity']}）",
                    min_value=0.0, value=float(shipped["quantity"]), step=0.01, format="%.6f",
                )
                rows.append({"powder_id": powder, "quantity": actual})
            if st.form_submit_button("確認入庫", type="primary"):
                try:
                    receive_shipment(config, batch, received_date, rows)
                except PurchaseError as exc:
                    st.error(str(exc))
                else:
                    invalidate_inventory()
                    st.toast("已完成實收核對，庫存已更新")
                    st.rerun()
