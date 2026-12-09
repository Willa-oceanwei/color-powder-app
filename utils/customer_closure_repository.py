"""Per-recipe decisions for a closed customer's former business."""

from datetime import date

from .customer_repository import CustomerError, _mapping, _mappings
from .database import connect_from_config, enqueue_sheet_sync, utc_now_iso
from .read_cache import invalidate_read_cache
from .recipe_repository import _recipe_sheet_payload

ACTIONS = {"archive": "封存", "reference": "報價參考", "transfer": "接手生產"}

RECIPE_COPY_FIELDS = (
    "color", "recipe_category", "original_recipe", "powder_category", "measurement_unit",
    "pantone_code", "ratio1", "ratio2", "ratio3", "net_weight", "net_weight_unit",
    "total_category", "sheet_created_at", "notes", "important_notice", "oem_multiplier",
)


def list_closure_recipes(config, customer_id):
    with connect_from_config(config) as conn:
        return _mappings(conn.execute(
            """SELECT r.recipe_id,r.color,r.version,r.customer_id,r.lifecycle_status,
                      COALESCE(d.original_recipe_code,r.recipe_id) AS original_recipe_code,
                      d.action,d.target_customer_id,d.target_recipe_id,d.effective_on,d.note
               FROM recipes AS r LEFT JOIN customer_recipe_dispositions AS d
                 ON d.recipe_id=r.recipe_id AND d.source_customer_id=?
               WHERE r.customer_id=? OR d.recipe_id IS NOT NULL
               ORDER BY r.recipe_id""",
            (customer_id, customer_id),
        ))


def _sync_recipe(conn, recipe_id, operation):
    recipe = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (recipe_id,)))
    payload = None
    if operation != "delete":
        components = _mappings(conn.execute(
            "SELECT position,colorpowder_id,weight FROM recipe_components WHERE recipe_id=? ORDER BY position",
            (recipe_id,),
        ))
        payload = _recipe_sheet_payload(recipe, components)
    enqueue_sheet_sync(conn, sheet_name="配方管理", row_key=recipe_id, operation=operation,
                       payload=payload, entity_version=recipe["version"])


def _archive_recipe(conn, recipe_id, now, reason):
    conn.execute(
        """UPDATE recipes SET lifecycle_status='inactive',deleted_at=?,delete_reason=?,
           source='app',version=version+1,updated_at=? WHERE recipe_id=?""",
        (now, reason, now, recipe_id),
    )
    _sync_recipe(conn, recipe_id, "delete")


def _transfer_recipe(conn, recipe, target, target_code, now):
    original_code = recipe["recipe_id"]
    target_values = (target["customer_id"], target["name"], now)
    if target_code == original_code:
        conn.execute(
            """UPDATE recipes SET customer_id=?,customer_name=?,status='啟用',lifecycle_status='active',
                      deleted_at=NULL,delete_reason=NULL,source='app',version=version+1,updated_at=?
               WHERE recipe_id=?""", (*target_values, original_code),
        )
        _sync_recipe(conn, target_code, "update")
        return

    if conn.execute(
        "SELECT 1 FROM recipes WHERE recipe_id=? COLLATE NOCASE UNION ALL "
        "SELECT 1 FROM products WHERE product_id=? COLLATE NOCASE UNION ALL "
        "SELECT 1 FROM color_powders WHERE colorpowder_id=? COLLATE NOCASE LIMIT 1",
        (target_code, target_code, target_code),
    ).fetchone():
        raise CustomerError(f"接手配方編號 {target_code} 已被使用")
    fields = ",".join(RECIPE_COPY_FIELDS)
    placeholders = ",".join("?" for _ in RECIPE_COPY_FIELDS)
    conn.execute(
        f"""INSERT INTO recipes(recipe_id,customer_id,customer_name,updated_at,created_at,status,source,{fields})
            VALUES (?,?,?,?,?,'啟用','app',{placeholders})""",
        (target_code, *target_values, now, *(recipe[field] for field in RECIPE_COPY_FIELDS)),
    )
    conn.execute(
        """INSERT INTO recipe_components(recipe_id,position,colorpowder_id,weight,created_at,updated_at)
           SELECT ?,position,colorpowder_id,weight,?,? FROM recipe_components WHERE recipe_id=?""",
        (target_code, now, now, original_code),
    )
    _sync_recipe(conn, target_code, "insert")
    _archive_recipe(conn, original_code, now, "客戶停業，配方已由其他客戶接手")


def record_recipe_disposition(config, source_id, recipe_id, action, effective_on, *,
                              expected_version, target_id=None, target_code="", note=""):
    if action not in ACTIONS or type(effective_on) is not date:
        raise CustomerError("請選擇配方處理方式與生效日期")
    if action != "transfer":
        target_id, target_code = None, ""
    now = utc_now_iso()
    with connect_from_config(config) as conn:
        # Acquire the write lock and check the source version before any related writes.
        recipe = _mapping(conn.execute(
            """UPDATE recipes SET version=version WHERE recipe_id=? AND customer_id=? AND version=? RETURNING *""",
            (recipe_id, source_id, expected_version),
        ))
        if recipe is None:
            raise CustomerError("配方已變更或已交接，請重新讀取")
        if not conn.execute(
            "SELECT 1 FROM customer_closures WHERE customer_id=? AND reopened_at IS NULL", (source_id,),
        ).fetchone():
            raise CustomerError("請先將來源客戶標記為停業")
        applied = _mapping(conn.execute(
            "SELECT action FROM customer_recipe_dispositions WHERE source_customer_id=? AND recipe_id=?",
            (source_id, recipe_id),
        ))
        if applied and applied["action"] == "transfer":
            raise CustomerError("這筆配方已有接手紀錄")
        if action == "transfer":
            target = _mapping(conn.execute(
                "SELECT customer_id,name FROM customers WHERE customer_id=? AND lifecycle_status='active'", (target_id,),
            ))
            if not target or target["customer_id"] == source_id:
                raise CustomerError("請選擇其他營業中的客戶接手")
            target_code = target_code.strip() or recipe_id
            _transfer_recipe(conn, recipe, target, target_code, now)
        else:
            _archive_recipe(conn, recipe_id, now, f"客戶停業：{ACTIONS[action]}")
        conn.execute(
            """INSERT INTO customer_recipe_dispositions(
                   source_customer_id,recipe_id,original_recipe_code,action,target_customer_id,target_recipe_id,effective_on,note)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(source_customer_id,recipe_id) DO UPDATE SET
                   action=excluded.action,target_customer_id=excluded.target_customer_id,
                   target_recipe_id=excluded.target_recipe_id,effective_on=excluded.effective_on,note=excluded.note""",
            (source_id, recipe_id, recipe_id, action, target_id, target_code or None, effective_on.isoformat(), note.strip()),
        )
    invalidate_read_cache(config)
