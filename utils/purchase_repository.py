"""Purchase orders, supplier cross-references, and atomic shipment receipts."""

from datetime import date
from decimal import Decimal, InvalidOperation
import json

from .database import connect_from_config
from .inventory_repository import InventoryError, insert_inventory_movement

COMPANIES = ("佳咊實業有限公司", "加舜企業有限公司")
PURCHASE_SYNC_PREFIX = "purchase-"
UNITS = ("g", "kg")


class PurchaseError(ValueError):
    pass


def _decimal(value, label):
    try:
        number = Decimal(str(value))
        if number.is_finite() and 0 <= number <= Decimal("999999999999"):
            return number
    except InvalidOperation:
        pass
    raise PurchaseError(f"{label}請填寫有效的非負數字")


def _item_code(value):
    return str(value or "").strip().upper()


def _date(value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise PurchaseError("請填寫有效日期") from exc


def list_item_codes(config, supplier_id):
    with connect_from_config(config) as conn:
        return dict(conn.execute(
            "SELECT supplier_code, powder_id FROM supplier_item_codes WHERE supplier_id=? ORDER BY supplier_code",
            (supplier_id,),
        ).fetchall())


def save_item_code(config, supplier_id, supplier_code, powder_id):
    supplier_code = _item_code(supplier_code)
    powder_id = powder_id.strip()
    if not supplier_code or not powder_id:
        raise PurchaseError("請填寫供應商料號及內部色粉編號")
    with connect_from_config(config) as conn:
        if conn.execute("SELECT 1 FROM suppliers WHERE supplier_id=?", (supplier_id,)).fetchone() is None:
            raise PurchaseError("找不到供應商")
        if conn.execute("SELECT 1 FROM color_powders WHERE colorpowder_id=?", (powder_id,)).fetchone() is None:
            raise PurchaseError("找不到內部色粉編號")
        conn.execute(
            """INSERT INTO supplier_item_codes VALUES (?, ?, ?)
               ON CONFLICT(supplier_id, supplier_code) DO UPDATE SET powder_id=excluded.powder_id""",
            (supplier_id, supplier_code, powder_id),
        )


def create_order(config, order_id, number, company, supplier_id, order_date, notes, rows):
    number = number.strip()
    if not number or not supplier_id or company not in COMPANIES:
        raise PurchaseError("請填寫採購單號、開單公司及供應商")
    mapping = list_item_codes(config, supplier_id)
    items = []
    for row in rows:
        code = str(row.get("supplier_code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code and not name and not row.get("quantity") and row.get("price") in (None, ""):
            continue
        quantity = _decimal(row.get("quantity"), "採購數量")
        unit = row.get("unit")
        if not (code or name) or not quantity or unit not in UNITS:
            raise PurchaseError("每筆品項須填寫料號或品名、正數數量與單位")
        price = row.get("price")
        items.append({
            "supplier_code": code, "name": name, "powder_id": mapping.get(_item_code(code), ""),
            "quantity": str(quantity), "unit": unit,
            "price": None if price in (None, "") else str(_decimal(price, "單價")),
        })
    if not items:
        raise PurchaseError("請至少加入一筆採購品項")
    with connect_from_config(config) as conn:
        supplier = conn.execute("SELECT name FROM suppliers WHERE supplier_id=?", (supplier_id,)).fetchone()
        if supplier is None:
            raise PurchaseError("找不到供應商")
        inserted = conn.execute(
            """INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT DO NOTHING RETURNING id""",
            (order_id, number, company, supplier_id, supplier[0], _date(order_date), notes.strip(),
             json.dumps(items, ensure_ascii=False)),
        ).fetchone()
        if inserted is None:
            existing = conn.execute("SELECT id FROM purchase_orders WHERE order_number=?", (number,)).fetchone()
            if existing is None or existing[0] != order_id:
                raise PurchaseError("採購單號已存在")


def _order(row):
    order_id, number, company, supplier_id, supplier_name, ordered, notes, items = row
    return {
        "id": order_id, "number": number, "company": company, "supplier_id": supplier_id,
        "supplier_name": supplier_name, "date": ordered, "notes": notes, "items": json.loads(items),
        "shipments": [],
    }


def _shipment(row):
    shipment_id, order_id, shipped, items, received, actual = row
    return {
        "id": shipment_id, "order_id": order_id, "date": shipped, "items": json.loads(items),
        "received_date": received, "actual": json.loads(actual) if actual is not None else None,
    }


def list_orders(config):
    with connect_from_config(config) as conn:
        orders = [_order(row) for row in conn.execute(
            "SELECT * FROM purchase_orders ORDER BY order_date DESC, order_number DESC"
        ).fetchall()]
        by_id = {order["id"]: order for order in orders}
        for row in conn.execute("SELECT * FROM purchase_shipments ORDER BY shipped_date, id").fetchall():
            shipment = _shipment(row)
            if shipment["order_id"] in by_id:
                by_id[shipment["order_id"]]["shipments"].append(shipment)
        return orders


def remaining_quantities(order):
    remaining = [Decimal(item["quantity"]) for item in order["items"]]
    for shipment in order["shipments"]:
        for item in shipment["items"]:
            remaining[item["line"]] -= Decimal(item["quantity"])
    return remaining


def order_status(order):
    remaining = remaining_quantities(order)
    if not any(remaining):
        return "全部出貨"
    return "部分出貨" if order["shipments"] else "待出貨"


def register_shipment(config, shipment_id, order_id, shipped_date, quantities):
    shipped_date = _date(shipped_date)
    with connect_from_config(config) as conn:
        # Acquire the write lock before reading totals so simultaneous batches cannot over-ship.
        stored = conn.execute(
            "UPDATE purchase_orders SET id=id WHERE id=? RETURNING *", (order_id,)
        ).fetchone()
        if stored is None:
            raise PurchaseError("找不到採購單")
        if conn.execute("SELECT 1 FROM purchase_shipments WHERE id=? AND order_id=?",
                        (shipment_id, order_id)).fetchone() is not None:
            return
        order = _order(stored)
        if shipped_date < order["date"]:
            raise PurchaseError("出貨日期不可早於採購日期")
        order["shipments"] = [
            _shipment(row) for row in conn.execute(
                "SELECT * FROM purchase_shipments WHERE order_id=?", (order_id,)
            ).fetchall()
        ]
        remaining = remaining_quantities(order)
        if len(quantities) != len(remaining):
            raise PurchaseError("出貨品項與採購單不符")
        items = []
        for index, (raw, available) in enumerate(zip(quantities, remaining)):
            quantity = _decimal(raw, "出貨數量")
            if quantity > available:
                raise PurchaseError(f"第 {index + 1} 項超過待出貨數量")
            if quantity:
                items.append({"line": index, "quantity": str(quantity)})
        if not items:
            raise PurchaseError("請填寫至少一筆出貨數量")
        conn.execute(
            "INSERT INTO purchase_shipments(id, order_id, shipped_date, items_json) VALUES (?, ?, ?, ?)",
            (shipment_id, order_id, shipped_date, json.dumps(items)),
        )


def receive_shipment(config, shipment_id, received_date, received_rows):
    received_date = _date(received_date)
    with connect_from_config(config) as conn:
        claimed = conn.execute(
            "UPDATE purchase_shipments SET received_date=? WHERE id=? AND received_date IS NULL RETURNING *",
            (received_date, shipment_id),
        ).fetchone()
        if claimed is None:
            raise PurchaseError("此批貨已入庫或已不存在")
        shipment = _shipment(claimed)
        if received_date < shipment["date"]:
            raise PurchaseError("到貨日期不可早於出貨日期")
        order = _order(conn.execute(
            "SELECT * FROM purchase_orders WHERE id=?", (shipment["order_id"],)
        ).fetchone())
        if len(received_rows) != len(shipment["items"]):
            raise PurchaseError("實收品項與出貨批次不符")
        actual = []
        for shipped, entry in zip(shipment["items"], received_rows):
            line = shipped["line"]
            item = order["items"][line]
            quantity = _decimal(entry["quantity"], "實收數量")
            powder_id = entry["powder_id"].strip()
            if quantity and not powder_id:
                raise PurchaseError(f"請填寫第 {line + 1} 項的內部色粉編號")
            record = {"line": line, "quantity": str(quantity), "powder_id": powder_id}
            if quantity:
                sync_id = f"{PURCHASE_SYNC_PREFIX}{shipment_id}-{line}"
                try:
                    insert_inventory_movement(conn, {
                        "類型": "進貨", "色粉編號": powder_id, "日期": received_date.replace("-", "/"),
                        "數量": float(quantity), "單位": item["unit"],
                        "廠商編號": order["supplier_id"], "廠商名稱": order["supplier_name"],
                        "備註": f"採購單 {order['number']}｜出貨批次 {shipment_id[:8]}",
                    }, sync_id=sync_id)
                except InventoryError as exc:
                    raise PurchaseError(str(exc)) from exc
                record["sync_id"] = sync_id
            actual.append(record)
        conn.execute(
            "UPDATE purchase_shipments SET received_items_json=? WHERE id=?",
            (json.dumps(actual, ensure_ascii=False), shipment_id),
        )
