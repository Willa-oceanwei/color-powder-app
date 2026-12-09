"""Shipment documents, exact decimal calculations and atomic persistence."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from .read_cache import cached_read
from .customer_repository import CONTACT_FIELDS, _mapping, _mappings
from .database import connect_from_config, utc_now_iso
from .shipment_codes import display_code_options

TAX_MODES = ("外加", "內含", "免稅", "零稅率")
HEADER_FIELDS = ("shipment_date", "customer_id", "customer_name", "recipient_id", "recipient_name",
                 "address", "tax_mode", "tax_rate", "account_date", "payment_terms", "notes", "order_number", "number_mode",
                 "contact", "phone", "fax", "tax_id", "paid_in_full")
ITEM_FIELDS = ("code", "name", "quantity", "unit", "price", "order_number", "notes")
INVOICE_FIELDS = ("date", "number", "method", "type", "amount")
SIGNED_RETURNED_SQL = """COALESCE(json_extract(shipment_orders.payload_json,'$.signed_returned'), EXISTS(
    SELECT 1 FROM shipment_order_items i WHERE i.shipment_id=shipment_orders.id
    AND TRIM(json_extract(i.payload_json,'$.notes'), char(32,9,10,13))='V'))"""


class ShipmentError(ValueError):
    pass


def decimal_value(value, label, *, maximum=None):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ShipmentError(f"{label}必須是有效數字") from None
    if not number.is_finite() or number < 0 or (maximum is not None and number > maximum):
        raise ShipmentError(f"{label}超出可用範圍")
    if number.as_tuple().exponent < -3:
        raise ShipmentError(f"{label}最多三位小數")
    if number > Decimal('1000000000000'):
        raise ShipmentError(f"{label}超出可用範圍")
    return number


def money(value):
    return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def item_exempt(item):
    value = item.get("tax_exempt", False)
    if value in (False, None, "", 0):
        return False
    if value in (True, 1):
        return True
    raise ShipmentError("品項免稅須為勾選或未勾選")


def is_blank_price(value):
    return value is None or str(value).strip() == ""


def calculate(items, tax_mode, tax_rate):
    if tax_mode not in TAX_MODES:
        raise ShipmentError("請選擇課稅類別")
    rate = decimal_value(tax_rate, "稅率", maximum=100) / 100
    lines = []
    for item in items:
        quantity = decimal_value(item.get("quantity"), "數量")
        if quantity <= 0:
            raise ShipmentError("品項數量必須大於 0")
        price = item.get("price")
        lines.append(None if is_blank_price(price) else money(quantity * decimal_value(price, "單價")))
    subtotal = sum((amount for amount in lines if amount is not None), Decimal(0))
    exemptions = [item_exempt(item) for item in items]
    taxable = sum((amount for exempt, amount in zip(exemptions, lines)
                   if not exempt and amount is not None), Decimal(0))
    tax = money(taxable * rate) if tax_mode == "外加" else taxable - money(taxable / (1 + rate)) if tax_mode == "內含" else Decimal(0)
    net = subtotal - tax if tax_mode == "內含" else subtotal
    return {"line_amounts": ["" if x is None else str(x) for x in lines], "net_amount": str(net),
            "tax_amount": str(tax), "total_amount": str(net + tax)}


def blank_shipment():
    today = date.today().isoformat()
    return {"shipment_number": "", "number_mode": "date", "shipment_date": today, "customer_id": "", "customer_name": "",
            "recipient_id": "", "recipient_name": "", "address": "", "tax_mode": "外加", "tax_rate": "5",
            "account_date": today, "payment_terms": "", "notes": "", "order_number": "", "items": [], "paid_in_full": False,
            "invoice": {"date": "", "number": "", "method": "", "type": "", "amount": ""}}


def copy_shipment(document):
    result = blank_shipment()
    result.update({key: deepcopy(document.get(key, result.get(key, ""))) for key in HEADER_FIELDS})
    result["items"] = deepcopy(document["items"])
    result["number_mode"] = "date"
    result["paid_in_full"] = False
    return result


@cached_read
def list_shipment_recipes(config, customer_id=None):
    """Load sales-facing recipe fields without powder/component data."""
    if customer_id == "":
        return []
    with connect_from_config(config) as conn:
        return _mappings(conn.execute(
            "SELECT recipe_id,color,measurement_unit FROM recipes WHERE lifecycle_status='active' "
            "AND (? IS NULL OR customer_id=? OR COALESCE(customer_id,'')='') ORDER BY recipe_id", (customer_id, customer_id)))


def shipment_price_history(config, customer_id, shipment_date, exclude_id=""):
    """Load latest price/default rows, retaining historical names for matching."""
    if not customer_id or not shipment_date:
        return []
    with connect_from_config(config) as conn:
        return _mappings(conn.execute(
            "WITH history AS (SELECT json_extract(i.payload_json,'$.code') AS code,"
            "json_extract(i.payload_json,'$.unit') AS unit,json_extract(i.payload_json,'$.price') AS price,"
            "json_extract(i.payload_json,'$.name') AS name,COALESCE(json_extract(i.payload_json,'$.tax_exempt'),0) AS tax_exempt,"
            "CASE WHEN json_extract(i.payload_json,'$.tax_exempt')=1 THEN '免稅' ELSE json_extract(s.payload_json,'$.tax_mode') END AS tax_mode,"
            "s.shipment_number,s.shipment_date,s.updated_at,s.created_at,i.line_number "
            "FROM shipment_orders s JOIN shipment_order_items i ON i.shipment_id=s.id "
            "WHERE s.status='draft' AND s.customer_id=? AND s.id<>? AND s.shipment_date<=?), "
            "ranked AS (SELECT *,ROW_NUMBER() OVER ("
            "PARTITION BY UPPER(TRIM(code)),UPPER(TRIM(unit)),tax_mode,UPPER(name),COALESCE(TRIM(price),'')='' "
            "ORDER BY shipment_date DESC,updated_at DESC,created_at DESC,shipment_number DESC,line_number DESC) AS price_rank "
            "FROM history) "
            "SELECT code,unit,price,name,tax_exempt,tax_mode,shipment_number,shipment_date FROM ranked "
            "WHERE price_rank=1 "
            "ORDER BY shipment_date DESC,updated_at DESC,created_at DESC,shipment_number DESC,line_number DESC",
            (customer_id, exclude_id or "", shipment_date)))


def customer_purchase_history(config, customer_id, code=""):
    """Saved non-void customer lines, across all dates and units."""
    customer_id, code = str(customer_id or "").strip(), str(code or "").strip()
    if not customer_id:
        return []
    condition = " AND UPPER(TRIM(json_extract(i.payload_json,'$.code')))=UPPER(?)" if code else ""
    args = (customer_id, code) if code else (customer_id,)
    with connect_from_config(config) as conn:
        return _mappings(conn.execute(
            "SELECT s.shipment_number,s.shipment_date,json_extract(i.payload_json,'$.code') AS code,"
            "json_extract(i.payload_json,'$.name') AS name,json_extract(i.payload_json,'$.quantity') AS quantity,"
            "json_extract(i.payload_json,'$.unit') AS unit,json_extract(i.payload_json,'$.price') AS price,"
            "json_extract(i.payload_json,'$.amount') AS amount,json_extract(i.payload_json,'$.order_number') AS order_number,"
            "CASE WHEN json_extract(i.payload_json,'$.tax_exempt')=1 THEN '免稅' ELSE json_extract(s.payload_json,'$.tax_mode') END AS tax_mode "
            "FROM shipment_orders s JOIN shipment_order_items i ON i.shipment_id=s.id "
            "WHERE s.status='draft' AND s.customer_id=?" + condition +
            " ORDER BY s.shipment_date DESC,s.created_at DESC,s.shipment_number DESC,i.line_number", args))


def recent_shipment_price(config, customer_id, code, unit, *, shipment_date, tax_mode, exclude_id="", history=None):
    """Use saved, non-void documents on or before the new shipment date."""
    if not all((customer_id, code, unit)):
        return None
    # Exempt and externally taxed lines both store a tax-exclusive unit price.
    compatible_modes = ("外加", "免稅", "零稅率") if tax_mode in ("外加", "免稅", "零稅率") else (tax_mode,)
    if history is not None:
        return next((row for row in history if str(row["code"]).strip().upper() == code.strip().upper()
                     and str(row["unit"]).strip().upper() == unit.strip().upper()
                     and row["tax_mode"] in compatible_modes and not is_blank_price(row["price"])), None)
    placeholders = ",".join("?" for _ in compatible_modes)
    with connect_from_config(config) as conn:
        return _mapping(conn.execute(
            "SELECT json_extract(i.payload_json,'$.price') AS price,s.shipment_number,s.shipment_date "
            "FROM shipment_orders s JOIN shipment_order_items i ON i.shipment_id=s.id "
            "WHERE s.status='draft' AND s.customer_id=? AND s.id<>? AND s.shipment_date<=? "
            "AND UPPER(TRIM(json_extract(i.payload_json,'$.code')))=UPPER(TRIM(?)) "
            "AND UPPER(TRIM(json_extract(i.payload_json,'$.unit')))=UPPER(TRIM(?)) "
            "AND COALESCE(TRIM(json_extract(i.payload_json,'$.price')),'') <> '' "
            f"AND (CASE WHEN json_extract(i.payload_json,'$.tax_exempt')=1 THEN '免稅' ELSE json_extract(s.payload_json,'$.tax_mode') END) IN ({placeholders}) "
            "ORDER BY s.shipment_date DESC,s.created_at DESC,s.shipment_number DESC,i.line_number DESC LIMIT 1",
            (customer_id, exclude_id or "", shipment_date, code, unit, *compatible_modes)))


def _valid_date(value, label, optional=False):
    if optional and not value:
        return ""
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (ValueError, TypeError):
        raise ShipmentError(f"請填寫有效的{label}") from None


def _validated(document):
    header = {key: str(document.get(key) or "").strip() for key in HEADER_FIELDS}
    cleared = document.get("_cleared_contacts")
    if isinstance(cleared, dict):
        explicit_blanks = {field: True for field in CONTACT_FIELDS if cleared.get(field) and not header[field]}
        if explicit_blanks:
            header["_cleared_contacts"] = explicit_blanks
    header["paid_in_full"] = document.get("paid_in_full") in (True, 1)
    header["number_mode"] = document.get("number_mode") or ("manual" if document.get("shipment_number") else "date")
    if header["number_mode"] not in ("manual", "date"):
        raise ShipmentError("請選擇單號方式")
    header["shipment_date"] = _valid_date(header["shipment_date"], "出貨日期")
    header["account_date"] = _valid_date(header["account_date"], "帳款日期")
    if not header["customer_id"] or not header["customer_name"]:
        raise ShipmentError("請選擇客戶")
    items = []
    for source in document.get("items", []):
        item = {key: str(source.get(key) if source.get(key) is not None else "").strip() for key in ITEM_FIELDS}
        item["tax_exempt"] = item_exempt(source)
        display_code = str(source.get("display_code") or "").strip()
        if display_code and display_code not in display_code_options(item["code"]):
            raise ShipmentError("顯示編號必須是貨品完整編號或省略 C 的同一編號")
        if display_code and display_code != item["code"]:
            item["display_code"] = display_code
        if not all(item[key] for key in ("code", "name", "unit")):
            raise ShipmentError("每筆品項須填寫貨品編號、品名及單位")
        items.append(item)
    if not items:
        raise ShipmentError("至少需要一筆出貨品項")
    amounts = calculate(items, header["tax_mode"], header["tax_rate"])
    for item, amount in zip(items, amounts.pop("line_amounts")):
        item["amount"] = amount
    invoice = {key: str(document.get("invoice", {}).get(key) or "").strip() for key in INVOICE_FIELDS}
    invoice["date"] = _valid_date(invoice["date"], "發票日期", optional=not invoice["number"])
    if invoice["amount"]:
        invoice["amount"] = str(money(decimal_value(invoice["amount"], "發票金額")))
    return header, items, invoice, amounts


@cached_read
def list_shipments(config, *, query="", start=None, end=None, include_void=False, customer_start="", customer_end="",
                   summary=False, newest_first=False, signed_returned=None):
    if start:
        start = _valid_date(start, "起始出貨日期")
    if end:
        end = _valid_date(end, "結束出貨日期")
    if start and end and start > end:
        raise ShipmentError("起始日期不可晚於結束日期")
    customer_start, customer_end = str(customer_start or "").strip(), str(customer_end or "").strip()
    if customer_start and customer_end and customer_start > customer_end:
        raise ShipmentError("起始客戶編號不可大於結束編號")
    clauses, args = [], []
    if not include_void or signed_returned is not None:
        clauses.append("status='draft'")
    if signed_returned is not None:
        clauses.append(f"{SIGNED_RETURNED_SQL}=?")
        args.append(int(signed_returned))
    if query:
        clauses.append("(shipment_number LIKE ? OR customer_id LIKE ? OR customer_name LIKE ? OR id IN "
                       "(SELECT i.shipment_id FROM shipment_order_items i WHERE json_extract(i.payload_json,'$.code') LIKE ?) "
                       "OR customer_id IN (SELECT a.customer_id FROM customer_aliases a WHERE a.alias LIKE ?))")
        args.extend([f"%{query}%"] * 5)
    for value, operator in ((start, ">="), (end, "<=")):
        if value:
            clauses.append(f"shipment_date {operator} ?")
            args.append(str(value))
    for value, operator in ((customer_start, ">="), (customer_end, "<=")):
        if value:
            clauses.append(f"customer_id {operator} ?")
            args.append(value)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    fields = "id,shipment_number,shipment_date,customer_id,customer_name,net_amount,status,version" if summary else "*"
    fields += ",COALESCE(json_extract(payload_json,'$.paid_in_full'),0) AS paid_in_full"
    fields += f",{SIGNED_RETURNED_SQL} AS signed_returned"
    order = "shipment_date DESC,shipment_number DESC,id DESC" if newest_first else "shipment_date,shipment_number,id"
    with connect_from_config(config) as conn:
        return _mappings(conn.execute(f"SELECT {fields} FROM shipment_orders {where} ORDER BY {order}", tuple(args)))


def get_shipment(config, shipment_id):
    with connect_from_config(config) as conn:
        rows = _mappings(conn.execute(
            "SELECT s.*,i.payload_json AS item_payload,v.payload_json AS invoice_payload "
            "FROM shipment_orders s LEFT JOIN shipment_order_items i ON i.shipment_id=s.id "
            "LEFT JOIN shipment_invoices v ON v.shipment_id=s.id WHERE s.id=? ORDER BY i.line_number", (shipment_id,)))
        if not rows:
            raise ShipmentError("出貨單不存在")
        row = dict(rows[0])
        invoice = row.pop("invoice_payload")
        row.pop("item_payload")
        return _shipment_document(row,
            [json.loads(item["item_payload"]) for item in rows if item["item_payload"] is not None],
            json.loads(invoice) if invoice else blank_shipment()["invoice"])


def _signed_returned(header, items):
    saved = header.get("signed_returned")
    if saved is not None:
        return bool(saved)
    return any(str(item.get("notes", "")).strip(" \t\n\r") == "V" for item in items)


def _shipment_document(row, items, invoice):
    row = dict(row)
    result = json.loads(row.pop("payload_json"))
    result.setdefault("paid_in_full", False)
    result["signed_returned"] = _signed_returned(result, items)
    result.update(row)
    result["items"] = items
    result["invoice"] = invoice
    return result


def _next_number(conn, shipment_date):
    prefix = date.fromisoformat(shipment_date).strftime("%y%m%d")
    # Reserve in the same transaction as the document; include manual/void numbers.
    row = _mapping(conn.execute("""SELECT COALESCE(MAX(CAST(substr(shipment_number,7,4) AS INTEGER)),0) AS maximum
                   FROM shipment_orders WHERE length(shipment_number)=10 AND shipment_number LIKE ?
                   AND shipment_number NOT GLOB '*[^0-9]*'""", (prefix + "%",)))
    reserved = _mapping(conn.execute("""INSERT INTO shipment_number_sequences(date_prefix,last_number) VALUES (?,?)
                         ON CONFLICT(date_prefix) DO UPDATE SET last_number=MAX(last_number+1,excluded.last_number)
                         RETURNING last_number""", (prefix, int(row["maximum"]) + 1)))
    if reserved["last_number"] > 9999:
        raise ShipmentError("當日流水號已滿 9999 筆，請使用手動單號")
    return prefix + f"{reserved['last_number']:04d}"


def save_shipment(config, document, *, sync_products=False, fill_missing_contacts=()):
    from .customer_repository import CustomerError, require_current_customer_code
    header, items, invoice, amounts = _validated(document)
    shipment_id, now = document.get("id") or str(uuid4()), utc_now_iso()
    number = str(document.get("shipment_number") or "").strip()
    with connect_from_config(config) as conn:
        existing = _mapping(conn.execute(
            """SELECT s.*,
               (SELECT name FROM customers WHERE customer_id=s.customer_id
                AND lifecycle_status='active') AS current_customer_name,
               (SELECT COALESCE(SUM(CAST(amount AS INTEGER)),0) FROM shipment_receipts
                WHERE shipment_id=s.id AND status='active') AS saved_paid,
               EXISTS(SELECT 1 FROM sales_returns WHERE shipment_id=s.id AND status='active') AS has_returns,
               (SELECT json_group_array(payload_json) FROM
                (SELECT payload_json FROM shipment_order_items WHERE shipment_id=s.id ORDER BY line_number)) AS saved_items,
               (SELECT payload_json FROM shipment_invoices WHERE shipment_id=s.id) AS saved_invoice
               FROM shipment_orders s WHERE s.id=?""", (shipment_id,))) if document.get("id") else None
        paid = existing.pop("saved_paid") if existing else 0
        current_customer_name = existing.pop("current_customer_name") if existing else None
        old_items = [json.loads(value) for value in json.loads(existing.pop("saved_items"))] if existing else []
        old_invoice = json.loads(existing.pop("saved_invoice") or "{}") if existing else {}
        if document.get("id") and not existing:
            raise ShipmentError("原出貨單已不存在，不能另存為新單")
        if existing and existing["status"] != "draft":
            raise ShipmentError("已作廢出貨單不可修改")
        if existing and existing["version"] != document.get("version"):
            raise ShipmentError("單據已被其他人修改或作廢，請取消編輯後重新讀取")
        header["signed_returned"] = _signed_returned(json.loads(existing["payload_json"]), old_items) if existing else False
        try:
            if not existing or header["customer_id"] != existing["customer_id"]:
                require_current_customer_code(conn, header["customer_id"], allow_closed=False)
            if not existing or header.get("recipient_id", "") != json.loads(existing["payload_json"]).get("recipient_id", ""):
                require_current_customer_code(conn, header.get("recipient_id", ""), allow_closed=False)
        except CustomerError as error:
            raise ShipmentError(str(error)) from error
        if existing:
            if paid and (header["customer_id"] != existing["customer_id"]
                         or Decimal(amounts["total_amount"]) < paid):
                raise ShipmentError("已有收款，不可變更客戶或將總額減至已收款以下；請先作廢相關收款")
        if header["number_mode"] == "date" and not number:
            prior_mode = json.loads(existing["payload_json"]).get("number_mode", "manual") if existing else None
            if existing and prior_mode == "date" and header["shipment_date"] == existing["shipment_date"]:
                number = existing["shipment_number"]
            else:
                number = _next_number(conn, header["shipment_date"])
        elif not number:
            raise ShipmentError("請輸入出貨單號")
        if existing and existing.pop("has_returns"):
            prior = json.loads(existing["payload_json"])
            protected = ("shipment_date", "customer_id", "account_date", "tax_mode", "tax_rate")
            line_fields = ("code", "name", "unit", "quantity", "price", "tax_exempt")
            previous_lines = [tuple(item.get(key, False) for key in line_fields) for item in old_items]
            new_lines = [tuple(item.get(key, False) for key in line_fields) for item in items]
            if (number != existing["shipment_number"] or any(header[key] != prior.get(key) for key in protected)
                    or previous_lines != new_lines or invoice != old_invoice):
                raise ShipmentError("已有有效退回，不可變更原出貨的單號、日期、客戶、品項、稅別或發票資料")
        if len(number) > 40 or any(char in number for char in ('/', '\\', '\n', '\r')):
            raise ShipmentError("出貨單號最多 40 字，不能含斜線或換行")
        if not existing or number != existing["shipment_number"]:
            duplicate = _mapping(conn.execute("SELECT id FROM shipment_orders WHERE shipment_number=? AND id!=?", (number, shipment_id)))
            if duplicate:
                raise ShipmentError("出貨單號已存在，請使用其他單號")
        same_customer = existing is not None and existing["customer_id"] == header["customer_id"]
        if not same_customer or fill_missing_contacts:
            customer = _mapping(conn.execute(
                "SELECT name,lifecycle_status,address,phone,fax,contact,tax_id FROM customers WHERE customer_id=?",
                (header["customer_id"],),
            ))
            active_customer = customer and customer["lifecycle_status"] == "active"
            if not same_customer and not active_customer:
                raise ShipmentError("請選擇有效客戶")
            if active_customer:
                header["customer_name"] = customer["name"]
                same_recipient = header["recipient_id"] in ("", header["customer_id"])
                for field in CONTACT_FIELDS:
                    if (field in fill_missing_contacts and not header[field]
                            and not header.get("_cleared_contacts", {}).get(field)
                            and (field != "address" or same_recipient)):
                        header[field] = str(customer.get(field) or "").strip()
        elif current_customer_name:
            header["customer_name"] = current_customer_name
        if existing:
            if existing["status"] != "draft":
                raise ShipmentError("已作廢出貨單不可修改")
            changed = _mapping(conn.execute(
                """UPDATE shipment_orders SET shipment_number=?,shipment_date=?,customer_id=?,customer_name=?,payload_json=?,
                   net_amount=?,tax_amount=?,total_amount=?,version=version+1,updated_at=?
                   WHERE id=? AND version=? AND status='draft' RETURNING *""",
                (number, header["shipment_date"], header["customer_id"], header["customer_name"], json.dumps(header, ensure_ascii=False),
                 amounts["net_amount"], amounts["tax_amount"], amounts["total_amount"], now, shipment_id, document.get("version"))))
            if not changed:
                raise ShipmentError("單據已被其他人修改，請取消編輯後重新讀取")
            stored = changed
        else:
            if document.get("id"):
                raise ShipmentError("原出貨單已不存在，不能另存為新單")
            stored = _mapping(conn.execute("""INSERT INTO shipment_orders(id,shipment_number,shipment_date,customer_id,customer_name,
                         payload_json,net_amount,tax_amount,total_amount,created_at,updated_at)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
                         (shipment_id, number, header["shipment_date"], header["customer_id"], header["customer_name"],
                          json.dumps(header, ensure_ascii=False), amounts["net_amount"], amounts["tax_amount"], amounts["total_amount"], now, now)))
        if not existing or items != old_items:
            if existing:
                conn.execute("DELETE FROM shipment_order_items WHERE shipment_id=?", (shipment_id,))
            # One round trip per batch, with a conservative 600 SQL parameters at most.
            for offset in range(0, len(items), 200):
                batch = items[offset:offset + 200]
                parameters = tuple(value for line, item in enumerate(batch, offset + 1)
                                   for value in (shipment_id, line, json.dumps(item, ensure_ascii=False)))
                conn.execute("INSERT INTO shipment_order_items VALUES " + ",".join(["(?,?,?)"] * len(batch)), parameters)
        if not existing or invoice != old_invoice:
            owner = _mapping(conn.execute("SELECT shipment_id FROM shipment_invoices WHERE invoice_number=? AND shipment_id!=?",
                                          (invoice["number"], shipment_id))) if invoice["number"] and invoice["number"] != old_invoice.get("number") else None
            if owner:
                raise ShipmentError("此發票編號已用於其他出貨單；第一版採一單一張發票")
            conn.execute("""INSERT INTO shipment_invoices(shipment_id,invoice_number,payload_json) VALUES (?,?,?)
                         ON CONFLICT(shipment_id) DO UPDATE SET invoice_number=excluded.invoice_number,payload_json=excluded.payload_json""",
                         (shipment_id, invoice["number"] or None, json.dumps(invoice, ensure_ascii=False)))
        if sync_products:
            from .shipment_catalog import sync_shipment_products
            sync_shipment_products(config, conn, items, header["tax_mode"])
    # Return only after the context manager has committed successfully.
    return _shipment_document(stored, items, invoice)




def update_shipment_signed_returned(config, shipment_id, version, signed_returned):
    """Persist a paper delivery receipt status without editing the shipment contents."""
    with connect_from_config(config) as conn:
        changed = _mapping(conn.execute(
            "UPDATE shipment_orders SET payload_json=json_set(payload_json,'$.signed_returned',?),"
            "version=version+1 WHERE id=? AND version=? AND status='draft' RETURNING version",
            (int(signed_returned), shipment_id, version)))
        if not changed:
            raise ShipmentError("單據已被其他人修改或作廢，請確認目前的簽回狀態後再試一次")
    return changed["version"]


def update_shipment_notes(config, shipment_id, version, notes):
    """Change only the document note and return its committed version."""
    if not isinstance(notes, str):
        raise ShipmentError("備註資料無效")
    with connect_from_config(config) as conn:
        existing = _mapping(conn.execute("SELECT * FROM shipment_orders WHERE id=?", (shipment_id,)))
        if not existing:
            raise ShipmentError("出貨單不存在")
        if existing["status"] != "draft":
            raise ShipmentError("已作廢出貨單不可修改")
        if existing["version"] != version:
            raise ShipmentError("單據已被其他人修改或作廢，請重新讀取後再修改備註")
        header = json.loads(existing["payload_json"])
        if header.get("notes", "") == notes:
            return version
        header["notes"] = notes
        changed = _mapping(conn.execute(
            "UPDATE shipment_orders SET payload_json=?,version=version+1,updated_at=? "
            "WHERE id=? AND version=? AND status='draft' RETURNING id",
            (json.dumps(header, ensure_ascii=False), utc_now_iso(), shipment_id, version)))
        if not changed:
            raise ShipmentError("單據已被其他人修改或作廢，請重新讀取後再修改備註")
    return version + 1


def update_shipment_item_notes(config, shipment_id, version, notes_by_row):
    """Update only item notes under an optimistic lock, returning the committed version."""
    with connect_from_config(config) as conn:
        existing = _mapping(conn.execute("SELECT * FROM shipment_orders WHERE id=?", (shipment_id,)))
        if not existing:
            raise ShipmentError("出貨單不存在")
        if existing["status"] != "draft":
            raise ShipmentError("已作廢出貨單不可修改")
        if existing["version"] != version:
            raise ShipmentError("單據已被其他人修改或作廢，請重新讀取後再修改附註")
        rows = _mappings(conn.execute(
            "SELECT line_number,payload_json FROM shipment_order_items WHERE shipment_id=? ORDER BY line_number",
            (shipment_id,)))
        changes = []
        for index, note in notes_by_row.items():
            if type(index) is not int or not 0 <= index < len(rows) or not isinstance(note, str):
                raise ShipmentError("附註資料無效，請重新讀取後再修改")
            item = json.loads(rows[index]["payload_json"])
            if item.get("notes", "") != note:
                item["notes"] = note
                changes.append((json.dumps(item, ensure_ascii=False), shipment_id, rows[index]["line_number"]))
        if not changes:
            return version
        changed = _mapping(conn.execute(
            "UPDATE shipment_orders SET version=version+1,updated_at=? "
            "WHERE id=? AND version=? AND status='draft' RETURNING id",
            (utc_now_iso(), shipment_id, version)))
        if not changed:
            raise ShipmentError("單據已被其他人修改或作廢，請重新讀取後再修改附註")
        for parameters in changes:
            conn.execute("UPDATE shipment_order_items SET payload_json=? WHERE shipment_id=? AND line_number=?",
                         parameters)
    return version + 1


def void_shipment(config, shipment_id, version, reason):
    if not str(reason).strip():
        raise ShipmentError("請填寫作廢原因")
    with connect_from_config(config) as conn:
        changed = _mapping(conn.execute("""UPDATE shipment_orders SET status='void',void_reason=?,
                  version=version+1,updated_at=? WHERE id=? AND version=? AND status='draft'
                  AND NOT EXISTS (SELECT 1 FROM shipment_receipts r WHERE r.shipment_id=shipment_orders.id AND r.status='active')
                  AND NOT EXISTS (SELECT 1 FROM sales_returns r WHERE r.shipment_id=shipment_orders.id AND r.status='active')
                  RETURNING id""",
                  (str(reason).strip(), utc_now_iso(), shipment_id, version)))
        if not changed:
            raise ShipmentError("單據已修改、作廢或有有效的收款／退回紀錄，請重新讀取並先處理相關單據")


def printable_shipment(document, *, show_prices=True, orientation="landscape", feed_rotation=0, hole_margin=0, paper_stock="standard", output_mode="print"):
    from .shipment_print import render_shipment_print
    return render_shipment_print(document, show_prices=show_prices, orientation=orientation, feed_rotation=feed_rotation, hole_margin=hole_margin, paper_stock=paper_stock, output_mode=output_mode)



