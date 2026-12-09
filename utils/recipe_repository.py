"""Turso-first recipe persistence with atomic component and outbox updates."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from .read_cache import cached_read
from .database import DatabaseConfig, connect_from_config, enqueue_sheet_sync, utc_now_iso
from .sheet_export import color_powder_sheet_payload

RECIPE_COMPONENT_POSITIONS = range(1, 9)


class RecipeError(RuntimeError):
    pass


class RecipeAlreadyExists(RecipeError):
    pass


class RecipeNotFound(RecipeError):
    pass


def normalize_color_powder_id(value: Any) -> str:
    """Apply the same whitespace/case normalization used by the recipe UI."""
    if value is None:
        return ""
    return str(value).strip().replace("\u3000", "").replace(" ", "").upper()


def _mapping(cursor) -> dict[str, Any] | None:
    row = cursor.fetchone()
    if row is None:
        return None
    if hasattr(row, "keys"):
        return {key: row[key] for key in row.keys()}
    return dict(zip((column[0] for column in cursor.description), row))


def _mappings(cursor) -> list[dict[str, Any]]:
    rows = cursor.fetchall()
    if not rows:
        return []
    if hasattr(rows[0], "keys"):
        return [{key: row[key] for key in row.keys()} for row in rows]
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def _text(row: dict[str, Any], key: str) -> str:
    return str(row.get(key, "") or "").strip()


def _number(value: Any, default: float = 0) -> float:
    try:
        number = float(str(value).replace(",", "").strip() or default)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def _validated_payload(conn, row: dict[str, Any]) -> tuple[dict[str, str], list[tuple[int, str, float]]]:
    from .customer_repository import CustomerError, require_current_customer_code
    payload = {str(key): _text(row, str(key)) for key in row}
    try:
        require_current_customer_code(conn, payload.get("客戶編號", ""))
    except CustomerError as error:
        raise RecipeError(str(error)) from error
    recipe_id = payload.get("配方編號", "")
    if not recipe_id:
        raise RecipeError("請輸入配方編號")
    if payload.get("配方類別") == "附加配方" and not payload.get("原始配方"):
        raise RecipeError("附加配方必須填寫原始配方")
    requested = [payload.get(f"色粉編號{position}", "") for position in RECIPE_COMPONENT_POSITIONS]
    requested = list(dict.fromkeys(code for code in requested if code))
    known = {row["colorpowder_id"] for row in _mappings(conn.execute(
        "SELECT colorpowder_id FROM color_powders WHERE colorpowder_id IN ("
        + ",".join(["?"] * len(requested)) + ")", tuple(requested)
    ))} if requested else set()
    components = []
    for position in RECIPE_COMPONENT_POSITIONS:
        powder_id = payload.get(f"色粉編號{position}", "")
        weight_text = payload.get(f"色粉重量{position}", "")
        if not powder_id:
            if _number(weight_text):
                raise RecipeError(f"色粉重量{position}有值但色粉編號{position}空白")
            continue
        if powder_id not in known:
            raise RecipeError(f"找不到色粉編號 {powder_id}")
        components.append((position, powder_id, _number(weight_text)))
    return payload, components


def _save_recipe(
    config: DatabaseConfig,
    row: dict[str, Any],
    *,
    create: bool,
    original_recipe_id: str | None = None,
) -> dict[str, str]:
    now = utc_now_iso()
    with connect_from_config(config) as conn:
        payload, components = _validated_payload(conn, row)
        recipe_id = payload["配方編號"]
        lookup_id = str(original_recipe_id or recipe_id).strip()
        existing = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (lookup_id,)))
        if create and existing is not None:
            raise RecipeAlreadyExists(f"配方編號 {recipe_id} 已存在")
        if not create and existing is None:
            raise RecipeNotFound(f"找不到配方編號 {lookup_id}")
        renaming = not create and lookup_id != recipe_id
        if renaming and _mapping(
            conn.execute("SELECT recipe_id FROM recipes WHERE recipe_id=?", (recipe_id,))
        ) is not None:
            raise RecipeAlreadyExists(f"配方編號 {recipe_id} 已存在")
        version = 1 if existing is None else int(existing["version"]) + 1
        created_at = now if existing is None else existing["created_at"]
        renamed_dependents: list[str] = []
        if renaming:
            # The component and production-order foreign keys use ON UPDATE CASCADE.
            # Keep additional recipes that point at this recipe consistent as well.
            conn.execute("UPDATE recipes SET recipe_id=? WHERE recipe_id=?", (recipe_id, lookup_id))
            renamed_dependents = [
                str(item["recipe_id"])
                for item in _mappings(conn.execute(
                    "SELECT recipe_id FROM recipes WHERE original_recipe=?", (lookup_id,)
                ))
            ]
            conn.execute(
                "UPDATE recipes SET original_recipe=?, version=version+1, updated_at=? WHERE original_recipe=?",
                (recipe_id, now, lookup_id),
            )
        conn.execute(
            """INSERT INTO recipes(
                   recipe_id, color, customer_id, customer_name, recipe_category, status,
                   original_recipe, powder_category, measurement_unit, pantone_code,
                   ratio1, ratio2, ratio3, net_weight, net_weight_unit, total_category,
                   sheet_created_at, notes, important_notice, oem_multiplier, source, version,
                   created_at, updated_at, last_synced_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       'app', ?, ?, ?, NULL)
               ON CONFLICT(recipe_id) DO UPDATE SET
                   color=excluded.color, customer_id=excluded.customer_id,
                   customer_name=excluded.customer_name, recipe_category=excluded.recipe_category,
                   status=excluded.status, original_recipe=excluded.original_recipe,
                   powder_category=excluded.powder_category, measurement_unit=excluded.measurement_unit,
                   pantone_code=excluded.pantone_code, ratio1=excluded.ratio1,
                   ratio2=excluded.ratio2, ratio3=excluded.ratio3, net_weight=excluded.net_weight,
                   net_weight_unit=excluded.net_weight_unit, total_category=excluded.total_category,
                   sheet_created_at=excluded.sheet_created_at, notes=excluded.notes,
                   important_notice=excluded.important_notice, oem_multiplier=excluded.oem_multiplier,
                   source='app', version=excluded.version, updated_at=excluded.updated_at""",
            (
                recipe_id, payload.get("顏色", ""), payload.get("客戶編號", ""),
                payload.get("客戶名稱", ""), payload.get("配方類別", ""), payload.get("狀態", ""),
                payload.get("原始配方", ""), payload.get("色粉類別", ""), payload.get("計量單位", ""),
                payload.get("Pantone色號", ""), payload.get("比例1", ""), payload.get("比例2", ""),
                payload.get("比例3", ""), _number(payload.get("淨重")), payload.get("淨重單位", ""),
                payload.get("合計類別", ""), payload.get("建檔時間", ""), payload.get("備註", ""),
                payload.get("重要提醒", ""), _number(payload.get("代工倍率"), 1) or 1,
                version, created_at, now,
            ),
        )
        conn.execute("DELETE FROM recipe_components WHERE recipe_id=?", (recipe_id,))
        if components:
            # Up to eight components: one remote execute instead of eight.
            parameters = tuple(value for position, powder_id, weight in components
                               for value in (recipe_id, position, powder_id, weight, now, now))
            conn.execute(
                "INSERT INTO recipe_components(recipe_id, position, colorpowder_id, weight, created_at, updated_at) VALUES "
                + ",".join(["(?,?,?,?,?,?)"] * len(components)),
                parameters,
            )
        operation = "insert" if create or renaming else "update"
        enqueue_sheet_sync(
            conn, sheet_name="配方管理", row_key=recipe_id, operation=operation,
            payload=payload, entity_version=version,
        )
        if renaming:
            # A Sheet key cannot be updated in place by the outbox protocol: remove
            # the old keyed row and insert the renamed recipe as a new keyed row.
            enqueue_sheet_sync(
                conn, sheet_name="配方管理", row_key=lookup_id, operation="delete",
                payload=None, entity_version=version,
            )
            for dependent_id in renamed_dependents:
                dependent = _mapping(conn.execute(
                    "SELECT * FROM recipes WHERE recipe_id=?", (dependent_id,)
                ))
                dependent_components = _mappings(conn.execute(
                    """SELECT position, colorpowder_id, weight FROM recipe_components
                       WHERE recipe_id=? ORDER BY position""", (dependent_id,)
                ))
                enqueue_sheet_sync(
                    conn, sheet_name="配方管理", row_key=dependent_id, operation="update",
                    payload=_recipe_sheet_payload(dependent, dependent_components),
                    entity_version=int(dependent["version"]),
                )
        return payload


def create_recipe(config: DatabaseConfig, row: dict[str, Any]) -> dict[str, str]:
    return _save_recipe(config, row, create=True)


def update_recipe(
    config: DatabaseConfig, row: dict[str, Any], *, original_recipe_id: str | None = None
) -> dict[str, str]:
    """Update a recipe, optionally changing its permanent key from ``original_recipe_id``."""
    return _save_recipe(
        config, row, create=False, original_recipe_id=original_recipe_id
    )


def _recipe_sheet_payload(entity: dict[str, Any], components: list[dict[str, Any]]) -> dict[str, str]:
    row = {
        "配方編號": entity["recipe_id"], "顏色": entity.get("color") or "",
        "客戶編號": entity.get("customer_id") or "", "客戶名稱": entity.get("customer_name") or "",
        "配方類別": entity.get("recipe_category") or "", "狀態": entity.get("status") or "",
        "原始配方": entity.get("original_recipe") or "", "色粉類別": entity.get("powder_category") or "",
        "計量單位": entity.get("measurement_unit") or "", "Pantone色號": entity.get("pantone_code") or "",
        "代工倍率": str(entity.get("oem_multiplier") or 1), "比例1": entity.get("ratio1") or "",
        "比例2": entity.get("ratio2") or "", "比例3": entity.get("ratio3") or "",
        "淨重": str(entity.get("net_weight") or ""), "淨重單位": entity.get("net_weight_unit") or "",
        "合計類別": entity.get("total_category") or "", "重要提醒": entity.get("important_notice") or "",
        "備註": entity.get("notes") or "", "建檔時間": entity.get("sheet_created_at") or "",
        "生命週期": entity.get("lifecycle_status") or "active",
        "停用時間": entity.get("deleted_at") or "", "停用原因": entity.get("delete_reason") or "",
    }
    for component in components:
        position = int(component["position"])
        row[f"色粉編號{position}"] = str(component["colorpowder_id"])
        row[f"色粉重量{position}"] = str(component["weight"])
    return row


@cached_read
def list_recipes(config: DatabaseConfig, *, include_inactive: bool = False) -> list[dict[str, str]]:
    # A single round trip returns native SQLite values and carries recipe
    # metadata only once, even when a recipe has several component rows.
    recipe_fields = (
        "color customer_id customer_name recipe_category status original_recipe powder_category "
        "measurement_unit pantone_code oem_multiplier ratio1 ratio2 ratio3 net_weight net_weight_unit "
        "total_category important_notice notes sheet_created_at lifecycle_status deleted_at delete_reason"
    ).split()
    fields = ", ".join(recipe_fields)
    empty_fields = ", ".join(["NULL"] * len(recipe_fields))
    where = "" if include_inactive else "WHERE r.lifecycle_status='active'"
    with connect_from_config(config) as conn:
        rows = conn.execute(f"""
            SELECT r.recipe_id, NULL AS position, NULL AS colorpowder_id, NULL AS weight, {fields}
            FROM recipes AS r {where}
            UNION ALL
            SELECT c.recipe_id, c.position, c.colorpowder_id, c.weight, {empty_fields}
            FROM recipe_components AS c
            JOIN recipes AS r ON r.recipe_id=c.recipe_id {where}
            ORDER BY recipe_id, position
        """).fetchall()
    recipes = {}
    by_recipe = {}
    for row in rows:
        recipe_id, position, powder_id, weight = row[:4]
        if position is None:
            recipes[recipe_id] = {"recipe_id": recipe_id, **dict(zip(recipe_fields, row[4:]))}
        else:
            by_recipe.setdefault(recipe_id, []).append({
                "position": position, "colorpowder_id": powder_id, "weight": weight,
            })
    return [
        _recipe_sheet_payload(entity, by_recipe.get(recipe_id, []))
        for recipe_id, entity in recipes.items()
    ]


def find_recipes_using_color_powder(
    config: DatabaseConfig, colorpowder_id: str
) -> list[dict[str, Any]]:
    """Return one preview row per recipe whose component ID exactly normalizes to the ID."""
    target = normalize_color_powder_id(colorpowder_id)
    if not target:
        raise RecipeError("請輸入舊色粉編號")
    with connect_from_config(config) as conn:
        rows = _mappings(conn.execute(
            """SELECT r.recipe_id, r.customer_name, r.color, c.position, c.colorpowder_id
               FROM recipes AS r JOIN recipe_components AS c ON c.recipe_id=r.recipe_id
               ORDER BY r.recipe_id, c.position"""
        ))
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        if normalize_color_powder_id(row["colorpowder_id"]) != target:
            continue
        recipe_id = str(row["recipe_id"])
        item = grouped.setdefault(recipe_id, {
            "配方編號": recipe_id,
            "客戶": str(row.get("customer_name") or ""),
            "顏色": str(row.get("color") or ""),
            "使用位置": [],
        })
        item["使用位置"].append(f"色粉{int(row['position'])}")
    return [
        {**item, "使用位置": "、".join(item["使用位置"])}
        for item in grouped.values()
    ]


def replace_color_powder_in_recipes(
    config: DatabaseConfig, old_colorpowder_id: str, new_colorpowder_id: str,
    replacement_date: date,
) -> list[dict[str, str]]:
    """Atomically replace current recipe components, append notices, and queue Sheet updates."""
    old_normalized = normalize_color_powder_id(old_colorpowder_id)
    new_normalized = normalize_color_powder_id(new_colorpowder_id)
    if not old_normalized or not new_normalized:
        raise RecipeError("請輸入舊色粉編號與新色粉編號")
    if old_normalized == new_normalized:
        raise RecipeError("新舊色粉編號不可相同")
    if not isinstance(replacement_date, date):
        raise RecipeError("更換日期格式不正確")

    notice = (
        f"{replacement_date.year - 1911:03d}/{replacement_date.month:02d}/{replacement_date.day:02d}"
        f"原色粉編號{old_normalized}更換成{new_normalized}"
    )
    now = utc_now_iso()
    with connect_from_config(config) as conn:
        powders = _mappings(conn.execute(
            "SELECT colorpowder_id, lifecycle_status FROM color_powders"
        ))
        old_matches = [p for p in powders if normalize_color_powder_id(p["colorpowder_id"]) == old_normalized]
        new_matches = [p for p in powders if normalize_color_powder_id(p["colorpowder_id"]) == new_normalized]
        if not old_matches:
            raise RecipeError(f"找不到舊色粉編號 {old_normalized}")
        if not new_matches:
            raise RecipeError(
                f"找不到新色粉編號 {new_normalized}，請先至「色粉資料管理」建立此色粉。"
            )
        if len(old_matches) != 1 or len(new_matches) != 1:
            raise RecipeError("色粉主檔有標準化後重複的編號，請先整理主檔")
        old_id = str(old_matches[0]["colorpowder_id"])
        new_id = str(new_matches[0]["colorpowder_id"])

        components = _mappings(conn.execute(
            """SELECT recipe_id, position, colorpowder_id FROM recipe_components
               ORDER BY recipe_id, position"""
        ))
        affected: dict[str, list[int]] = {}
        for component in components:
            if normalize_color_powder_id(component["colorpowder_id"]) == old_normalized:
                affected.setdefault(str(component["recipe_id"]), []).append(int(component["position"]))

        if not affected:
            return []

        if new_matches[0].get("lifecycle_status") != "active":
            conn.execute(
                """UPDATE color_powders SET lifecycle_status='active', deleted_at=NULL,
                          delete_reason=NULL, source='app', version=version+1, updated_at=?
                   WHERE colorpowder_id=?""",
                (now, new_id),
            )
            new_entity = _mapping(conn.execute(
                "SELECT * FROM color_powders WHERE colorpowder_id=?", (new_id,)
            ))
            enqueue_sheet_sync(
                conn, sheet_name="色粉管理", row_key=new_id, operation="update",
                payload=color_powder_sheet_payload(new_entity),
                entity_version=int(new_entity["version"]),
            )

        results: list[dict[str, str]] = []
        for recipe_id, positions in affected.items():
            recipe = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (recipe_id,)))
            if recipe is None:
                raise RecipeError(f"找不到配方編號 {recipe_id}")
            existing_notice = str(recipe.get("important_notice") or "").strip()
            notice_lines = existing_notice.splitlines()
            updated_notice = existing_notice if notice in notice_lines else "\n".join(
                part for part in (existing_notice, notice) if part
            )
            conn.execute(
                """UPDATE recipe_components SET colorpowder_id=?, updated_at=?
                   WHERE recipe_id=? AND colorpowder_id=?""",
                (new_id, now, recipe_id, old_id),
            )
            conn.execute(
                """UPDATE recipes SET important_notice=?, source='app', version=version+1,
                          updated_at=? WHERE recipe_id=?""",
                (updated_notice, now, recipe_id),
            )
            updated_recipe = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (recipe_id,)))
            updated_components = _mappings(conn.execute(
                """SELECT position, colorpowder_id, weight FROM recipe_components
                   WHERE recipe_id=? ORDER BY position""", (recipe_id,)
            ))
            enqueue_sheet_sync(
                conn, sheet_name="配方管理", row_key=recipe_id, operation="update",
                payload=_recipe_sheet_payload(updated_recipe, updated_components),
                entity_version=int(updated_recipe["version"]),
            )
            results.append({
                "配方編號": recipe_id,
                "客戶": str(recipe.get("customer_name") or ""),
                "顏色": str(recipe.get("color") or ""),
                "更換欄位": "、".join(f"色粉{position}" for position in positions),
                "重要提醒新增內容": notice,
            })

        if old_matches[0].get("lifecycle_status") == "active":
            conn.execute(
                """UPDATE color_powders SET lifecycle_status='inactive', deleted_at=?,
                          delete_reason=?, source='app', version=version+1, updated_at=?
                   WHERE colorpowder_id=?""",
                (now, f"色粉編號替代為 {new_id}", now, old_id),
            )
            old_entity = _mapping(conn.execute(
                "SELECT * FROM color_powders WHERE colorpowder_id=?", (old_id,)
            ))
            enqueue_sheet_sync(
                conn, sheet_name="色粉管理", row_key=old_id, operation="delete",
                payload=None, entity_version=int(old_entity["version"]),
            )
        return results


def set_recipe_active(config: DatabaseConfig, recipe_id: str, *, active: bool, reason: str = "") -> dict[str, Any]:
    """Soft-disable or restore a recipe; components and order snapshots remain readable."""
    recipe_id = str(recipe_id or "").strip()
    now = utc_now_iso()
    with connect_from_config(config) as conn:
        existing = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (recipe_id,)))
        if existing is None:
            raise RecipeNotFound(f"找不到配方編號 {recipe_id}")
        if active and conn.execute(
            """SELECT 1 FROM customer_recipe_dispositions AS d
               JOIN customer_closures AS c ON c.customer_id=d.source_customer_id AND c.reopened_at IS NULL
               WHERE d.recipe_id=? AND d.source_customer_id=?""",
            (recipe_id, existing["customer_id"]),
        ).fetchone():
            raise RecipeError("此配方已有停業處理紀錄，請先到【客戶名單】交接配方或恢復客戶")
        conn.execute(
            """UPDATE recipes SET lifecycle_status=?, deleted_at=?, delete_reason=?,
                      version=version+1, updated_at=? WHERE recipe_id=?""",
            ("active" if active else "inactive", None if active else now,
             None if active else str(reason or "").strip(), now, recipe_id),
        )
        entity = _mapping(conn.execute("SELECT * FROM recipes WHERE recipe_id=?", (recipe_id,)))
        components = _mappings(conn.execute(
            """SELECT position, colorpowder_id, weight FROM recipe_components
               WHERE recipe_id=? ORDER BY position""",
            (recipe_id,),
        ))
        enqueue_sheet_sync(
            conn, sheet_name="配方管理", row_key=recipe_id,
            operation="update" if active else "delete",
            payload=_recipe_sheet_payload(entity, components) if active else None,
            entity_version=int(entity["version"]),
        )
        return entity

