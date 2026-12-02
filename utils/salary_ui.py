"""Streamlit salary-management page; business rules and persistence live elsewhere."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
import logging
from time import perf_counter
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from .salary_calculator import (calculate_annual_leave_balance, calculate_monthly_extra_totals,
                                calculate_salary, default_salary_period, generate_salary_note)
from .salary_calculator import reclassify_annual_leave_when_exhausted
from .salary_excel import generate_salary_workbook, salary_report_signature
from .salary_repository import (delete_salary, get_annual_leave_contexts,
                                get_annual_leave_setting, get_employee_salary_note, get_employee_salary_notes,
                                get_month_salaries, get_rules,
                                get_salary_monthly_extras, list_employees, list_salaries,
                                move_salary_drafts,
                                save_annual_leave_setting, save_employee, save_employee_salary_note,
                                save_rules, save_salary, save_salaries, save_salary_monthly_extras,
                                set_employee_active, settle_salary_month)


MONEY_FIELDS = ("base_salary", "attendance_bonus", "cooling_allowance", "allowance", "position_allowance", "insurance")
SALARY_WORKBOOK_LAYOUT_VERSION = 2
SALARY_REFERENCE_CACHE_SECONDS = 10
LOGGER = logging.getLogger(__name__)
SALARY_TAB_LABELS = (
    "👤 員工薪資設定",
    "📅 每月薪資",
    "📚 薪資歷史",
    "⚙️ 薪資規則",
)


MONTHLY_SALARY_STYLE = """
<style>
.st-key-salary_monthly_layout {
    max-width:72rem;
}
.st-key-salary_monthly_layout [data-testid="stExpander"] details {
    border-radius:8px;
}
.st-key-salary_monthly_layout [data-testid="stExpander"] summary {
    background:var(--secondary-background-color, transparent);
    min-height:2.5rem;
}
.st-key-salary_monthly_layout [data-testid="stTabs"] [role="tablist"] {
    gap:.5rem;
}
.st-key-salary_monthly_layout [data-testid="stTabs"] [role="tab"] {
    min-height:2rem;
    padding-block:.25rem;
}
.st-key-salary_monthly_layout [data-testid="stCaptionContainer"] {
    margin-block:0!important;
}
.st-key-salary_monthly_layout [data-testid="stCaptionContainer"] p {
    margin:0!important;
    line-height:1.5;
}
.st-key-salary_monthly_layout [data-testid="stMetricValue"] {
    font-size:clamp(1.25rem, 2.5vw, 1.75rem);
    font-variant-numeric:tabular-nums;
    line-height:1.3;
}
.st-key-salary_monthly_layout [data-testid="stForm"] {
    border-radius:8px;
}
body:has(.st-key-salary_monthly_layout [data-testid="stSelectbox"]:focus-within)
    [data-baseweb="popover"] [role="listbox"] {
    max-height:min(15rem, 42vh)!important;
    overflow-y:auto!important;
}
</style>
"""


def _render_salary_tab_persistence():
    """Keep the selected salary tab active across Streamlit reruns."""
    components.html(
        """
        <script>
        (function () {
          const storageKey = "salary_mgmt_active_tab";
          const tabTexts = [
            "👤 員工薪資設定", "📅 每月薪資", "📚 薪資歷史", "⚙️ 薪資規則"
          ];

          function bindSalaryTabs() {
            const doc = window.parent.document;
            const tablist = Array.from(doc.querySelectorAll('div[role="tablist"]')).find(candidate => {
              const labels = Array.from(candidate.querySelectorAll('button[role="tab"]'))
                .map(tab => tab.textContent.trim());
              return labels.length === tabTexts.length
                && tabTexts.every((label, idx) => labels[idx] === label);
            });
            if (!tablist) return false;

            const tabs = Array.from(tablist.querySelectorAll('button[role="tab"]'));
            tabs.forEach((tab, idx) => {
              if (tab.dataset.salaryPersistBound === '1') return;
              tab.dataset.salaryPersistBound = '1';
              tab.addEventListener('click', () => {
                window.parent.sessionStorage.setItem(storageKey, String(idx));
              });
            });

            const savedIndex = Number.parseInt(
              window.parent.sessionStorage.getItem(storageKey), 10
            );
            if (Number.isInteger(savedIndex) && tabs[savedIndex]
                && tabs[savedIndex].getAttribute('aria-selected') !== 'true') {
              tabs[savedIndex].click();
            }
            return true;
          }

          if (!bindSalaryTabs()) {
            const observer = new MutationObserver(() => {
              if (bindSalaryTabs()) observer.disconnect();
            });
            observer.observe(window.parent.document.body, { childList: true, subtree: true });
            window.setTimeout(() => observer.disconnect(), 10000);
          }
        })();
        </script>
        """,
        height=0,
        width=0,
    )


@st.cache_data(show_spinner=False)
def _cached_salary_workbook(year, month, salaries, monthly_extras, layout_version):
    """Cache workbook rendering, explicitly scoped to its current layout."""
    del layout_version  # Its value is part of Streamlit's cache key.
    return generate_salary_workbook(year, month, salaries, monthly_extras)


def _should_reload_salary_blocks(state, period):
    """Reload persisted drafts when the period changes or session data is lost."""
    return state.get("salary_period") != period or "salary_blocks" not in state


def _salary_reference_read(config, key, loader):
    """Briefly reuse reference data within one session, never payroll snapshots."""
    started = perf_counter()
    cache = st.session_state.setdefault("salary_reference_cache", {})
    if cache.get("config") != config:
        cache.clear()
        cache["config"] = config
    entries = cache.setdefault("entries", {})
    entry = entries.get(key)
    cached = entry is not None and started - entry[0] < SALARY_REFERENCE_CACHE_SECONDS
    if not cached:
        value = loader()
        entries = {item_key: item for item_key, item in entries.items()
                   if perf_counter() - item[0] < SALARY_REFERENCE_CACHE_SECONDS}
        entries[key] = (perf_counter(), deepcopy(value))
        cache["entries"] = entries
    else:
        value = entry[1]
    LOGGER.warning(
        "[PERF] stage=salary_reference_read group=%s cached=%s elapsed_ms=%.1f",
        key[0], cached, (perf_counter() - started) * 1000,
    )
    return deepcopy(value)


def _invalidate_salary_reference_cache():
    st.session_state.pop("salary_reference_cache", None)
    st.session_state.pop("salary_month_context", None)


def _salary_master_data(config):
    with ThreadPoolExecutor(max_workers=2) as executor:
        employees = executor.submit(list_employees, config, include_inactive=True)
        rules = executor.submit(get_rules, config)
    return employees.result(), rules.result()


def _employee_annual_details(config, employee_id, year):
    with ThreadPoolExecutor(max_workers=2) as executor:
        setting = executor.submit(get_annual_leave_setting, config, employee_id, year)
        note = executor.submit(get_employee_salary_note, config, employee_id, year)
    return setting.result(), note.result()


def _annual_leave_editor_rows(records):
    """Return rows suitable for the batch annual-leave editor."""
    columns = ["日期（可留空）", "日數", "時數", "備註"]
    rows = [{
        "日期（可留空）": record.get("date") or "",
        "日數": float(record.get("days")) if record.get("days") else None,
        # Keep zero hours blank in the editor, while allowing entered values to
        # retain two decimal places (for example, 1.25 hours).
        "時數": float(record.get("hours")) if record.get("hours") else None,
        "備註": record.get("note") or "",
    } for record in records]
    return pd.DataFrame(rows, columns=columns)


def _annual_leave_editor_key(period, index, employee_id):
    """Return an editor key scoped to the employee occupying a salary block."""
    return f"leave_editor_{period}_{index}_{employee_id}"


def _annual_leave_totals(records):
    """Return the day and hour totals currently shown in the leave editor."""
    return (
        sum(float(record.get("days") or 0) for record in records),
        sum(float(record.get("hours") or 0) for record in records),
    )


def _sync_generated_note_state(
    state, note_key, generated_note, saved_note="", *, force_refresh=False,
    ensure_leave_summary=False,
):
    """Refresh an untouched generated note while preserving a user's edits."""
    saved_note = str(saved_note or "")
    generated_key = f"{note_key}_source"
    previous_generated = state.get(generated_key)
    if force_refresh:
        state[note_key] = generated_note
    elif note_key not in state:
        state[note_key] = (
            generated_note
            if ensure_leave_summary and "特休" not in saved_note
            else saved_note or generated_note
        )
    elif (ensure_leave_summary and previous_generated is None
          and "特休" not in str(state[note_key])):
        # Upgrade notes loaded from drafts saved before zero-use leave summaries
        # were generated. Once a source is recorded, later user edits remain intact.
        state[note_key] = generated_note
    elif state[note_key] == previous_generated:
        state[note_key] = generated_note
    state[generated_key] = generated_note


def _salary_report_rows(config, rows, year, notes_by_employee=None):
    """Attach the per-employee notes required by the salary workbook."""
    report_rows = []
    missing_notes = []
    if notes_by_employee is None:
        notes_by_employee = get_employee_salary_notes(
            config, (salary["employee_id"] for salary in rows), year,
        )
    for salary in rows:
        personal_note = notes_by_employee.get(salary["employee_id"], {})
        report_rows.append({
            **salary,
            "company_cost_note": personal_note.get("company_cost_note", ""),
            "annual_leave_personal_note": personal_note.get("annual_leave_note", ""),
        })
        if not personal_note:
            missing_notes.append(salary["employee_name_snapshot"])
    return report_rows, missing_notes


def _deduplicate_salary_blocks(blocks):
    """Remove repeated employees while retaining their first salary block."""
    seen = set()
    unique = []
    for block in blocks:
        employee_id = block.get("employee_id")
        if employee_id in seen:
            continue
        seen.add(employee_id)
        unique.append(block)
    return unique


def _monthly_context(config, year, month, employees=None, rules=None, leave_contexts=None):
    """Load all monthly-page dependencies before any branch reads them."""
    employees = list_employees(config) if employees is None else employees
    previous_year, previous_month = (year - 1, 12) if month == 1 else (year, month - 1)
    with ThreadPoolExecutor(max_workers=5) as executor:
        leave_future = executor.submit(
            get_annual_leave_contexts, config, employees, year, month,
        ) if leave_contexts is None else None
        salaries_future = executor.submit(get_month_salaries, config, year, month)
        extras_future = executor.submit(get_salary_monthly_extras, config, year, month)
        previous_extras_future = executor.submit(
            get_salary_monthly_extras, config, previous_year, previous_month,
        )
        rules_future = executor.submit(get_rules, config) if rules is None else None
    return {
        "employees": employees,
        "employees_by_id": {employee["employee_id"]: employee for employee in employees},
        "leave_contexts": leave_future.result() if leave_future is not None else leave_contexts,
        "saved_salaries": salaries_future.result(),
        "rules": rules_future.result() if rules_future is not None else rules,
        "monthly_extras": extras_future.result(),
        "previous_extras": previous_extras_future.result(),
    }


def _parse_annual_leave_date(value, default_year):
    """Parse YYYY-MM-DD, M/D, MMDD, or their Chinese equivalents."""
    if pd.isna(value) or not str(value).strip():
        return ""
    text = str(value).strip().replace("年", "-").replace("月", "-").replace("日", "")
    text = text.replace("/", "-")
    if text.isdigit() and len(text) == 4:
        parts = [str(default_year), text[:2], text[2:]]
    elif text.isdigit() and len(text) == 8:
        parts = [text[:4], text[4:6], text[6:]]
    else:
        parts = [part.strip() for part in text.split("-") if part.strip()]
    if len(parts) == 2:
        parts.insert(0, str(default_year))
    if len(parts) != 3:
        raise ValueError(f"日期「{value}」格式不正確，請輸入 08/07、0807 或 2026-08-07")
    try:
        return date(*(int(part) for part in parts)).isoformat()
    except ValueError as error:
        raise ValueError(f"日期「{value}」不是有效日期") from error


def _annual_leave_records_from_editor(rows, default_year=None):
    """Normalize batch-editor rows and discard its completely empty rows."""
    records = []
    for row in rows.to_dict("records") if isinstance(rows, pd.DataFrame) else rows:
        record_date = _parse_annual_leave_date(row.get("日期（可留空）"), default_year or date.today().year)
        days = 0.0 if pd.isna(row.get("日數")) else float(row.get("日數") or 0)
        hours = 0.0 if pd.isna(row.get("時數")) else float(row.get("時數") or 0)
        raw_note = row.get("備註")
        note = "" if pd.isna(raw_note) else str(raw_note).strip()
        if record_date or days or hours or note:
            records.append({"date": record_date, "days": days, "hours": hours, "note": note})
    return records


def _employee_tab(config, all_employees=None):
    today = date.today()
    mode = st.radio("員工資料操作", ["新增員工", "修改員工"], horizontal=True)
    search_col, employee_col = st.columns(2) if mode == "修改員工" else (st, st)
    search = search_col.text_input("搜尋員工編號／姓名", key="salary_employee_search") if mode == "修改員工" else ""
    if all_employees is None:
        all_employees = list_employees(config, include_inactive=True)
    normalized_search = search.strip().casefold()
    employees = [
        employee for employee in all_employees
        if not normalized_search
        or normalized_search in str(employee["employee_id"]).casefold()
        or normalized_search in str(employee["name"]).casefold()
    ]
    if mode == "修改員工" and not employees:
        st.info("找不到可修改的員工資料。")
        return
    current = {}
    if mode == "修改員工":
        selected_id = employee_col.selectbox("選擇要修改的員工", [x["employee_id"] for x in employees],
                                   format_func=lambda value: next(f"{x['employee_id']}｜{x['name']} {'(停用)' if not x['active'] else ''}" for x in employees if x["employee_id"] == value))
        current = next(x for x in employees if x["employee_id"] == selected_id)
    current_leave_context = (
        _salary_reference_read(
            config, ("employee_leave", current["employee_id"], today.year, today.month),
            lambda: get_annual_leave_contexts(config, [current], today.year, today.month),
        )[current["employee_id"]]
        if current else {"setting": None, "balance": 0.0}
    )
    current_leave_setting = current_leave_context["setting"] or {}
    current_leave_default = current_leave_context["balance"]
    employee_key = current.get("employee_id", "new")
    with st.form(f"employee_salary_setting_{employee_key}"):
        profile_tab, leave_tab, defaults_tab = st.tabs([
            "👤 基本／薪資", "🌿 年度特休", "⚙️ 每月預設",
        ])
        with profile_tab:
            a, b, c, d = st.columns(4)
            employee_id = a.text_input("員工編號", value=str(current.get("employee_id", "")), disabled=bool(current), key=f"employee_id_{employee_key}")
            name = b.text_input("姓名", value=current.get("name", ""), key=f"employee_name_{employee_key}")
            join_date = c.date_input("到職日", value=date.fromisoformat(current.get("join_date") or date.today().isoformat()), key=f"employee_join_{employee_key}")
            active = d.toggle("在職狀態", value=bool(current.get("active", 1)), key=f"employee_active_{employee_key}")
            values = {}
            columns = st.columns(3)
            names = {"base_salary":"底薪", "attendance_bonus":"全勤", "cooling_allowance":"涼水", "allowance":"固定津貼", "position_allowance":"職務津貼", "insurance":"勞健保扣款"}
            for idx, field in enumerate(MONEY_FIELDS):
                values[field] = columns[idx % 3].number_input(names[field], min_value=0, step=100, value=int(current.get(field, 0)), key=f"employee_{field}_{employee_key}")
            standard_hours = st.number_input("每日標準工時", min_value=0.5, value=float(current.get("standard_hours", 8)), key=f"employee_hours_{employee_key}")
        with leave_tab:
            st.markdown(f"##### {today.year} 年特休")
            st.caption("填寫目前實際剩餘天數；從本月起，每月會接續上月餘額並扣除當月使用量。")
            leave_columns = st.columns(3)
            current_leave_balance = leave_columns[0].number_input(
                "目前剩餘特休天數", min_value=0.0,
                value=float(current_leave_default),
                key=f"employee_current_leave_{employee_key}",
            )
            annual_leave_entitlement = leave_columns[1].number_input(
                "本年度核定特休天數", min_value=0.0,
                value=float(current_leave_setting.get("annual_entitlement", current.get("annual_leave_base", 0))),
                key=f"employee_leave_entitlement_{employee_key}",
            )
            leave_columns[2].text_input(
                "餘額開始計算月份", value=f"{today.month} 月", disabled=True,
                key=f"employee_leave_month_{employee_key}",
                help="目前餘額會從本月開始計算；下個月自動承接扣除後的餘額。",
            )
        with defaults_tab:
            st.markdown("##### 每月預設彈性項目")
            enabled_col, ca, cn = st.columns([1.2, 1, 2])
            add_enabled = enabled_col.toggle("預設啟用特別加給", value=bool(current.get("special_addition_enabled", 0)), key=f"employee_special_enabled_{employee_key}")
            add_amount = ca.number_input("特別加給預設金額", min_value=0, value=int(current.get("special_addition_amount", 0)), key=f"employee_special_amount_{employee_key}")
            add_note = cn.text_input("特別加給預設說明", value=current.get("special_addition_note") or "", key=f"employee_special_note_{employee_key}")
            enabled_col, da, dn = st.columns([1.2, 1, 2])
            deduct_enabled = enabled_col.toggle("預設啟用扣除額", value=bool(current.get("default_deduction_enabled", 0)), key=f"employee_deduct_enabled_{employee_key}")
            deduct_amount = da.number_input("扣除額預設金額", min_value=0, value=int(current.get("default_deduction_amount", 0)), key=f"employee_deduct_amount_{employee_key}")
            deduct_note = dn.text_input("扣除額預設說明", value=current.get("default_deduction_note") or "", key=f"employee_deduct_note_{employee_key}")
            note = st.text_area("備註", value=current.get("note", ""), key=f"employee_note_{employee_key}")
        submit_label = "新增員工" if not current else "儲存修改"
        if st.form_submit_button(submit_label, type="primary"):
            save_employee(config, {"employee_id":employee_id, "name":name, "join_date":join_date.isoformat(), "active":active,
                **values, "standard_hours":standard_hours, "annual_leave_base":current_leave_balance,
                "special_addition_enabled":add_enabled, "special_addition_amount":add_amount, "special_addition_note":add_note,
                "default_deduction_enabled":deduct_enabled, "default_deduction_amount":deduct_amount,
                "default_deduction_note":deduct_note, "note":note})
            save_annual_leave_setting(
                config, employee_id, today.year, annual_leave_entitlement,
                current_leave_balance, today.month, current_leave_setting.get("note", ""),
            )
            _invalidate_salary_reference_cache()
            st.toast("員工目前設定已儲存；歷史快照不受影響"); st.rerun()
    if current and st.button("停用／離職" if current.get("active") else "恢復在職"):
        set_employee_active(config, current["employee_id"], not current.get("active"))
        _invalidate_salary_reference_cache()
        st.rerun()
    active_count = sum(bool(employee.get("active")) for employee in all_employees)
    st.caption(f"目前共有 {active_count} 筆在職的員工資料。為保護薪資隱私，本頁不直接攤開完整清單；請使用上方「修改員工」搜尋及選取。")


def _new_block(employee, annual_setting=None, leave_balance=0):
    adjustments = []
    if employee.get("special_addition_enabled"):
        adjustments.append({"type":"addition", "item_name":"特別加給", "amount":employee.get("special_addition_amount", 0), "note":employee.get("special_addition_note") or ""})
    if employee.get("default_deduction_enabled"):
        adjustments.append({"type":"deduction", "item_name":"扣除額", "amount":employee.get("default_deduction_amount", 0), "note":employee.get("default_deduction_note") or ""})
    entitlement = ((annual_setting or {}).get("annual_entitlement")
                   if annual_setting else employee.get("annual_leave_base", 0))
    return {"employee_id": employee["employee_id"], "employee_name_snapshot": employee["name"],
            **{f"{k}_snapshot": employee[k] for k in MONEY_FIELDS}, "standard_hours_snapshot": employee["standard_hours"],
            "annual_leave_entitlement_snapshot": entitlement or 0,
            "annual_leave_note_snapshot": (annual_setting or {}).get("note", ""),
            "annual_leave_balance_before": leave_balance, "annual_leave_balance_after": leave_balance,
            "leave_days":0.0, "leave_hours":0.0,
            "annual_leave_days":0.0, "annual_leave_hours":0.0, "late_deduction":0, "manual_note":"",
            "annual_leave_records":[], "adjustments":adjustments}


def _refresh_draft_leave_context(block, employee, leave_context):
    """Refresh derived opening leave values without changing settled snapshots."""
    if block.get("status") == "settled":
        return False
    previous_values = (
        block.get("annual_leave_entitlement_snapshot"),
        block.get("annual_leave_note_snapshot"),
        block.get("annual_leave_balance_before"),
    )
    setting = leave_context.get("setting") or {}
    block["annual_leave_entitlement_snapshot"] = (
        setting.get("annual_entitlement")
        if setting else employee.get("annual_leave_base", 0)
    ) or 0
    block["annual_leave_note_snapshot"] = setting.get("note", "")
    block["annual_leave_balance_before"] = leave_context.get("balance", 0)
    return previous_values != (
        block["annual_leave_entitlement_snapshot"],
        block["annual_leave_note_snapshot"],
        block["annual_leave_balance_before"],
    )


_MONTHLY_ADJUSTMENT_TYPES = (("addition", "特別加給"), ("deduction", "扣除額"))


def _apply_monthly_adjustments(state, block, key):
    adjustments = block["adjustments"]
    for kind, title in _MONTHLY_ADJUSTMENT_TYPES:
        item = next((item for item in adjustments if item["type"] == kind), None)
        if state[f"{kind}_enabled_{key}"]:
            if item is None:
                item = {"type": kind}
                adjustments.append(item)
            item.update(
                item_name=title,
                amount=state[f"{kind}_amount_{key}"],
                note=state[f"{kind}_note_{key}"],
            )
        elif item is not None:
            adjustments.remove(item)
    block["manual_note"] = state[f"manual_{key}"]


@st.fragment
def _monthly_tab(config, employees=None, rules=None):
    now = date.today()
    default_year, default_month = default_salary_period(now)
    available_years = list(range(now.year - 5, now.year + 3))
    ycol, mcol = st.columns(2)
    year = ycol.selectbox(
        "薪資歸屬年份", available_years, index=available_years.index(default_year), key="salary_year"
    )
    month = mcol.selectbox(
        "薪資歸屬月份", range(1, 13), index=default_month - 1, key="salary_month",
        help="請選薪資歸屬月份，與操作日或發薪日無關。例如 9 月處理 8 月薪資，請選 8 月。",
    )
    period = f"{year:04d}-{month:02d}"
    st.caption(f"目前編製 **{period} 薪資**")
    # Initialize this unconditionally. Streamlit reruns with an existing period
    # still need these values; defining context only in the reload branch caused
    # the monthly page to fail before the tab bar could finish rendering.
    leave_contexts = (
        _salary_reference_read(
            config, ("monthly_leave", year, month, tuple(employee["employee_id"] for employee in employees)),
            lambda: get_annual_leave_contexts(config, employees, year, month),
        ) if employees is not None else None
    )
    context = _monthly_context(
        config, year, month, employees=employees, rules=rules, leave_contexts=leave_contexts,
    )
    if _should_reload_salary_blocks(st.session_state, period):
        st.session_state.salary_period = period
        st.session_state.salary_blocks = context["saved_salaries"]
    blocks = st.session_state.setdefault("salary_blocks", [])
    unique_blocks = _deduplicate_salary_blocks(blocks)
    if len(unique_blocks) != len(blocks):
        blocks[:] = unique_blocks
        st.toast("已自動移除重複新增的薪資人員")
    employees = context["employees"]
    by_id = context["employees_by_id"]
    leave_contexts = context["leave_contexts"]

    def new_month_block(employee):
        leave_context = leave_contexts[employee["employee_id"]]
        return _new_block(employee, leave_context["setting"], leave_context["balance"])
    # Opening leave values are derived from earlier months. Always refresh them
    # for drafts because a draft may have been created before the previous month
    # was saved or settled. Settled snapshots remain immutable.
    refreshed_leave_employee_ids = set()
    for block in blocks:
        employee = by_id.get(block.get("employee_id"))
        if employee and _refresh_draft_leave_context(
                block, employee, leave_contexts[employee["employee_id"]],
        ):
            refreshed_leave_employee_ids.add(employee["employee_id"])
    rules = context["rules"]
    existing_employee_ids = {block.get("employee_id") for block in blocks}
    available_employees = [x for x in employees if x["employee_id"] not in existing_employee_ids]
    if st.button("＋ 新增人員", disabled=not available_employees,
                 help="所有在職員工都已加入" if employees and not available_employees else None):
        new_block = new_month_block(available_employees[0])
        new_block.update(calculate_salary(new_block, rules=rules))
        new_block["system_note"] = generate_salary_note(new_block)
        new_block["salary_id"] = save_salary(
            config, {**new_block, "year": year, "month": month}, new_block["adjustments"],
            annual_leave_records=[],
        )
        _invalidate_salary_reference_cache()
        blocks.append(new_block)
        st.toast("新增人員已自動儲存為草稿")
        st.rerun()
    form_drafts = []
    for index, block in enumerate(list(blocks)):
        employee_label = block.get("employee_name_snapshot") or by_id.get(
            block.get("employee_id"), {"name": block.get("employee_id", "未指定員工")}
        )["name"]
        status_label = "已結算" if block.get("status") == "settled" else "草稿"
        with st.expander(
            f"{employee_label}｜{status_label}",
            expanded=False,
        ):
            current_id = block.get("employee_id")
            _, remove = st.columns([5, 2])
            if remove.button("－ 移除此人員", key=f"sal_remove_{period}_{index}"):
                removed_block = blocks.pop(index)
                if removed_block.get("salary_id") and removed_block.get("status") != "settled":
                    delete_salary(config, removed_block["salary_id"])
                    _invalidate_salary_reference_cache()
                st.rerun()
            pay_tab, leave_tab, adjustment_tab = st.tabs([
                "💵 薪資基礎", "🌿 請假／特休", "➕ 加扣／備註",
            ])
            with pay_tab:
                labels = [("base_salary_snapshot","底薪"),("attendance_bonus_snapshot","全勤"),("cooling_allowance_snapshot","涼水"),("allowance_snapshot","固定津貼"),("position_allowance_snapshot","職務津貼"),("insurance_snapshot","勞健保")]
                cols = st.columns(3)
                for pos, (field, label) in enumerate(labels): block[field] = cols[pos % 3].number_input(label, min_value=0, value=int(block.get(field, 0)), key=f"{field}_{period}_{index}")
            with leave_tab:
                cols = st.columns(2)
                for pos, (field, label) in enumerate((("leave_days","請假日數"),("leave_hours","請假時數"))):
                    block[field] = cols[pos].number_input(label, min_value=0.0, value=float(block.get(field, 0)), key=f"{field}_{period}_{index}")
                st.markdown("##### 特休日期明細")
                records = block.setdefault("annual_leave_records", [])
                st.caption("編輯後即時計算。按「儲存特休明細」寫入草稿。")
                edited_records = st.data_editor(
                    _annual_leave_editor_rows(records),
                    key=_annual_leave_editor_key(period, index, block.get("employee_id")),
                    num_rows="dynamic",
                    hide_index=True,
                    use_container_width=True,
                    column_config={
                        "日期（可留空）": st.column_config.TextColumn(
                            "日期（可留空）",
                            help="可留空，或輸入 08/07、0807、2026-08-07。不限於薪資月份。",
                        ),
                        "日數": st.column_config.NumberColumn(
                            "日數", min_value=0.0, step=0.0001, format="%.15g",
                            help="可輸入至小數點後 4 位；省略多餘的小數零，0 會保持空白。",
                        ),
                        "時數": st.column_config.NumberColumn(
                            "時數", min_value=0.0, step=0.01, format="%.2f",
                            help="可輸入至小數點後 2 位；0 會保持空白。",
                        ),
                        "備註": st.column_config.TextColumn("備註"),
                    },
                )
                annual_leave_applied = False
                leave_editor_valid = True
                try:
                    visible_records = _annual_leave_records_from_editor(edited_records, year)
                except ValueError as error:
                    st.error(str(error))
                    visible_records = records
                    leave_editor_valid = False
                if st.button(
                    "儲存特休明細",
                    type="primary",
                    key=f"save_leave_{period}_{index}",
                    disabled=not leave_editor_valid,
                ):
                    records[:] = visible_records
                    annual_leave_applied = True
                if visible_records:
                    block["annual_leave_days"], block["annual_leave_hours"] = _annual_leave_totals(
                        visible_records
                    )
                elif block.get("salary_id") and (block.get("annual_leave_days") or block.get("annual_leave_hours")):
                    st.warning("此筆為舊有月合計，尚無日期明細；目前保留原合計。新增日期紀錄後將改以逐筆明細自動合計。")
                else:
                    block["annual_leave_days"] = 0.0
                    block["annual_leave_hours"] = 0.0
                before = calculate_annual_leave_balance(block.get("annual_leave_balance_before", 0), 0, 0)
                block["annual_leave_balance_before"] = before
                requested_annual_leave = bool(
                    block["annual_leave_days"] or block["annual_leave_hours"]
                )
                if before == 0 and requested_annual_leave:
                    (block["leave_days"], block["leave_hours"],
                     block["annual_leave_days"], block["annual_leave_hours"]) = (
                        reclassify_annual_leave_when_exhausted(
                            before, block["leave_days"], block["leave_hours"],
                            block["annual_leave_days"], block["annual_leave_hours"],
                        )
                    )
                    records.clear()
                    refreshed_leave_employee_ids.add(current_id)
                    if annual_leave_applied:
                        visible_records = []
                    st.warning("可用特休為 0 日，本次輸入已自動改列為請假並計算請假扣款。")
                block["late_deduction"] = st.number_input("遲到扣款", min_value=0, value=int(block.get("late_deduction", 0)), key=f"late_{period}_{index}")
                used = block["annual_leave_days"] + block["annual_leave_hours"] / float(block.get("standard_hours_snapshot") or 8)
                block["annual_leave_balance_after"] = calculate_annual_leave_balance(
                    before, block["annual_leave_days"], block["annual_leave_hours"],
                    block.get("standard_hours_snapshot") or 8,
                )
                entitlement = float(block.get("annual_leave_entitlement_snapshot", 0))
                if used > before:
                    st.warning(f"本月特休使用 {used:g} 日已超過可用的 {before:g} 日，剩餘天數以 0 日計算。")
                st.caption(f"年度核定 {entitlement:g} 日；本月使用 {used:g} 日；使用前 {before:g} 日，使用後 {block['annual_leave_balance_after']:g} 日")
            with adjustment_tab:
                adjustment_key = f"{period}_{index}_{current_id}"
                additions = [item for item in block["adjustments"] if item["type"] == "addition"]
                deductions = [item for item in block["adjustments"] if item["type"] == "deduction"]
                block.update(calculate_salary(block, additions, deductions, rules))
                generated_note = generate_salary_note(block, additions, deductions)
                system_note_key = f"system_note_{adjustment_key}"
                _sync_generated_note_state(
                    st.session_state, system_note_key, generated_note, block.get("system_note", ""),
                    force_refresh=current_id in refreshed_leave_employee_ids,
                    ensure_leave_summary=True,
                )
                block["system_note"] = st.session_state[system_note_key]
                manual_note_key = f"manual_{adjustment_key}"
                st.session_state.setdefault(manual_note_key, block.get("manual_note", ""))
                with st.form(f"salary_adjustments_{adjustment_key}", enter_to_submit=False):
                    st.markdown("##### 當月彈性項目")
                    st.caption("勾選需要的項目，再套用或儲存草稿。")
                    for kind, title in _MONTHLY_ADJUSTMENT_TYPES:
                        item = next((item for item in block["adjustments"] if item["type"] == kind), None)
                        enabled_key = f"{kind}_enabled_{adjustment_key}"
                        amount_key = f"{kind}_amount_{adjustment_key}"
                        note_key = f"{kind}_note_{adjustment_key}"
                        st.session_state.setdefault(enabled_key, item is not None)
                        st.session_state.setdefault(amount_key, int((item or {}).get("amount", 0)))
                        st.session_state.setdefault(note_key, (item or {}).get("note") or "")
                        toggle_col, amount_col, note_col = st.columns([1.2, 1, 2], vertical_alignment="bottom")
                        toggle_col.toggle(f"啟用{title}", key=enabled_key)
                        amount_col.number_input(f"{title}金額", min_value=0, step=1, key=amount_key)
                        note_col.text_input(f"{title}說明", key=note_key)
                    manual_col, generated_col = st.columns(2)
                    manual_col.text_area("人工備註", key=manual_note_key)
                    generated_col.text_area(
                        "自動生成備註", key=system_note_key,
                        placeholder="本月目前沒有自動生成的備註內容。",
                        help="套用後會更新未手動修改的自動備註。",
                    )
                    apply_col, save_col = st.columns(2)
                    apply_col.form_submit_button(
                        "套用加扣／備註", type="primary",
                        on_click=_apply_monthly_adjustments,
                        args=(st.session_state, block, adjustment_key),
                    )
                    if save_col.form_submit_button(
                        "套用並儲存此人草稿",
                        disabled=block.get("status") == "settled",
                        on_click=_apply_monthly_adjustments,
                        args=(st.session_state, block, adjustment_key),
                    ):
                        form_drafts.append(block)
            if annual_leave_applied:
                block["salary_id"] = save_salary(
                    config, {**block, "year": year, "month": month}, block["adjustments"],
                    annual_leave_records=records,
                )
                _invalidate_salary_reference_cache()
                st.toast("特休明細已套用並自動儲存草稿")
            if block["manual_note"].strip():
                st.caption(f"人工備註預覽：{block['manual_note'].strip()}")
            if block.get("status") != "settled":
                st.caption("一般修改請按「儲存草稿」。特休明細另行儲存。")
            total_col, state_col = st.columns([2, 1])
            total_col.metric("本月薪資總計", f"{block['final_salary']:,} 元")
            state_col.metric("目前狀態", status_label)
    monthly_extras = context["monthly_extras"]
    previous_extras = context["previous_extras"]
    previous_default = float(
        previous_extras.get("monthly_total", 0)
        if previous_extras.get("created_at") else monthly_extras.get("previous_value", 0)
    )
    with st.expander("每月附加數值區"):
        st.caption("上月餘額優先沿用前月，首次使用或前月無資料時可手填。")
        employee_values = {}
        extra_columns = st.columns(3)
        for position, employee in enumerate(employees):
            employee_values[employee["employee_id"]] = extra_columns[position % 3].number_input(
                employee["name"], value=float(monthly_extras["employee_values"].get(employee["employee_id"], 0)),
                key=f"monthly_extra_employee_{period}_{employee['employee_id']}",
            )
        previous_col, addition_col, total_col = st.columns(3)
        previous_value = previous_col.number_input(
            "上月", value=previous_default, key=f"monthly_extra_previous_{period}",
        )
        monthly_addition, monthly_total = calculate_monthly_extra_totals(previous_value, employee_values)
        addition_col.metric("+本月新增（員工總和）", f"{monthly_addition:g}")
        total_col.metric("餘本月總計", f"{monthly_total:g}")
        if st.button("儲存每月附加數值", key=f"save_monthly_extras_{period}"):
            save_salary_monthly_extras(
                config, year, month, employee_values, previous_value, monthly_addition, monthly_total,
            )
            _invalidate_salary_reference_cache()
            context["monthly_extras"] = {
                **monthly_extras,
                "employee_values": employee_values,
                "previous_value": previous_value,
                "monthly_addition": monthly_addition,
                "monthly_total": monthly_total,
                "created_at": monthly_extras.get("created_at") or "saved",
            }
            st.toast("每月附加數值已儲存，Excel 將使用最新數值")
            st.rerun()

    current_monthly_extras = {
        **monthly_extras,
        "employee_values": employee_values,
        "previous_value": previous_value,
        "monthly_addition": monthly_addition,
        "monthly_total": monthly_total,
    }
    report_employee_ids = tuple(sorted({
        row["employee_id"] for row in [*blocks, *context["saved_salaries"]]
    }))
    notes_by_employee = _salary_reference_read(
        config, ("report_notes", year, report_employee_ids),
        lambda: get_employee_salary_notes(config, report_employee_ids, year),
    )
    c1, c2, c3 = st.columns(3)
    draft_blocks = [block for block in blocks if block.get("status") != "settled"]
    if c1.button("儲存草稿", disabled=not draft_blocks):
        form_drafts = draft_blocks
    if form_drafts:
        salary_ids = save_salaries(
            config, [{**block, "year": year, "month": month} for block in form_drafts],
        )
        for block, salary_id in zip(form_drafts, salary_ids):
            block["salary_id"] = salary_id
        st.toast("草稿已儲存")
        _invalidate_salary_reference_cache()
    preview_rows, _ = _salary_report_rows(config, blocks, year, notes_by_employee)
    if c2.button("結算薪資", type="primary", disabled=not blocks):
        replaces_settlement = any(block.get("status") == "settled" for block in blocks)
        salary_ids = settle_salary_month(
            config, year, month, blocks, current_monthly_extras,
        )
        _invalidate_salary_reference_cache()
        for block, salary_id in zip(blocks, salary_ids):
            block["salary_id"] = salary_id
            # Keep session state aligned with the persisted snapshot. Otherwise
            # a subsequent Streamlit rerun sees the stale "draft" value and its
            # automatic draft save silently reverses the settlement.
            block["status"] = "settled"
        st.toast(
            "本月薪資已重新結算，前一版結算資料已覆蓋"
            if replaces_settlement else "本月薪資已結算"
        )
        st.rerun()
    if blocks:
        c3.download_button(
            "草稿預覽（Excel）",
            _cached_salary_workbook(
                year, month, preview_rows, current_monthly_extras,
                SALARY_WORKBOOK_LAYOUT_VERSION,
            ),
            f"{year}年{month:02d}月薪資草稿預覽.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            on_click="ignore",
            help="使用已套用的畫面內容產生預覽，不必先結算。",
        )
    else:
        c3.button("草稿預覽（Excel）", disabled=True, help="請先新增薪資人員。")

    with st.expander("搬移本月草稿到其他歸屬月份"):
        st.caption("搬移本月全部草稿，保留內容與特休明細。已結算薪資不搬移。")
        target_year_col, target_month_col = st.columns(2)
        suggested_year, suggested_month = default_salary_period(date(year, month, 1))
        target_years = list(range(now.year - 10, now.year + 3))
        target_year = target_year_col.selectbox(
            "搬移至年份", target_years, index=target_years.index(suggested_year),
            key=f"salary_move_year_{period}",
        )
        target_month = target_month_col.selectbox(
            "搬移至月份", range(1, 13), index=suggested_month - 1,
            key=f"salary_move_month_{period}",
        )
        if st.button("確認搬移全部草稿", disabled=not draft_blocks, key=f"salary_move_{period}"):
            try:
                moved = move_salary_drafts(config, year, month, target_year, target_month)
            except ValueError as error:
                st.error(str(error))
            else:
                st.session_state.salary_blocks = get_month_salaries(config, year, month)
                _invalidate_salary_reference_cache()
                st.toast(f"已將 {moved} 筆草稿搬移至 {target_year:04d}-{target_month:02d}")
                st.rerun()

    # 月份層級報表：重用本次從資料庫載入的快照，避免重複查詢。
    month_rows = context["saved_salaries"]
    settled_rows = [row for row in month_rows if row["status"] == "settled"]
    payroll_employee_ids = {employee["employee_id"] for employee in employees}
    payroll_employee_ids.update(row["employee_id"] for row in month_rows)
    total_people = len(payroll_employee_ids)
    settled_people = len({row["employee_id"] for row in settled_rows})
    st.divider()
    st.markdown("<div style='font-size:16px;font-weight:700;'>本月薪資表</div>", unsafe_allow_html=True)
    st.caption(f"當月已結算 {settled_people} / 總人數 {total_people}")
    if settled_people < total_people:
        st.warning("目前仍有人尚未結算；下載的 Excel 僅包含已結算人員。")
    if settled_rows:
        preview_order = {row["employee_id"]: index for index, row in enumerate(preview_rows)}
        settled_rows.sort(key=lambda row: preview_order.get(row["employee_id"], len(preview_order)))
        report_rows, missing_notes = _salary_report_rows(config, settled_rows, year, notes_by_employee)
        report_changed = salary_report_signature(month, preview_rows, current_monthly_extras) != salary_report_signature(
            month, report_rows, monthly_extras,
        )
        if report_changed:
            st.warning("目前畫面與已結算薪資表的欄位或備註不同，請確認草稿預覽後重新按「結算薪資」再下載。")
        if missing_notes:
            st.warning(f"尚未設定 {year} 年個人薪資說明：{'、'.join(missing_notes)}；仍可結算與下載，Excel 將留白。")
        st.download_button(
            "下載本月薪資表",
            _cached_salary_workbook(
                year, month, report_rows, monthly_extras,
                SALARY_WORKBOOK_LAYOUT_VERSION,
            ),
            f"{year}年{month:02d}月薪資.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            disabled=report_changed,
        )
    else:
        st.button("下載本月薪資表", disabled=True, help="目前沒有已結算薪資可供下載。")


def _history_tab(config, employees=None):
    query_mode = st.selectbox("查詢方式", ["請選擇", "全部", "依月份", "依員工"], key="salary_history_query_mode")
    if query_mode == "請選擇":
        return
    if query_mode == "全部":
        rows = list_salaries(config)
    elif query_mode == "依月份":
        y, m = st.columns(2)
        year = y.selectbox("年份", range(date.today().year - 10, date.today().year + 3), index=10,
                           key="salary_history_year")
        month = m.selectbox("月份", range(1, 13), index=date.today().month - 1, key="salary_history_month")
        rows = list_salaries(config, year, month)
    else:
        if employees is None:
            employees = list_employees(config, include_inactive=True)
        if not employees:
            st.info("目前沒有員工資料。")
            return
        employee_id = st.selectbox("員工姓名", [item["employee_id"] for item in employees],
                                   format_func=lambda value: next(f"{item['employee_id']}｜{item['name']}" for item in employees if item["employee_id"] == value),
                                   key="salary_history_employee")
        rows = list_salaries(config, employee_id=employee_id)
    rows = [row for row in rows if row["status"] == "settled"]
    if not rows:
        st.info("查無已結算薪資資料。草稿請回「每月薪資」繼續修改。")
        return
    display = pd.DataFrame([{ "年月":f"{x['year']}/{x['month']:02d}", "姓名":x["employee_name_snapshot"], "當月底薪":x["base_salary_snapshot"], "加給":x["total_additions"], "扣除":x["total_deductions"], "請假":x["leave_deduction"], "特休":f"{x['annual_leave_days']}日{x['annual_leave_hours']}時", "薪資總計":x["final_salary"], "說明":x["system_note"], "狀態":x["status"], "最後修改":x["updated_at"]} for x in rows])
    st.dataframe(display, use_container_width=True, hide_index=True)
    chosen = st.selectbox("選擇薪資", range(len(rows)), format_func=lambda i:f"{rows[i]['year']}/{rows[i]['month']:02d} {rows[i]['employee_name_snapshot']}｜{rows[i]['salary_id']}")
    selected_salary = rows[chosen]
    pending_id = st.session_state.get("salary_delete_pending")
    if pending_id != selected_salary["salary_id"]:
        if st.button("刪除薪資"):
            st.session_state.salary_delete_pending = selected_salary["salary_id"]
            st.rerun()
        return
    st.warning(f"確定刪除「{selected_salary['employee_name_snapshot']} {selected_salary['year']}年{selected_salary['month']:02d}月」已結算薪資？")
    st.caption("刪除後，此筆資料將不再納入薪資歷史與本月 Excel，可回「每月薪資」重新建立。")
    confirm, cancel = st.columns(2)
    if confirm.button("確認刪除", type="primary"):
        delete_salary(config, selected_salary["salary_id"])
        _invalidate_salary_reference_cache()
        st.session_state.pop("salary_delete_pending", None)
        period = f"{selected_salary['year']:04d}-{selected_salary['month']:02d}"
        if st.session_state.get("salary_period") == period:
            st.session_state.salary_blocks = get_month_salaries(config, selected_salary["year"], selected_salary["month"])
        st.toast("薪資已刪除，可回每月薪資重新建立")
        st.rerun()
    if cancel.button("取消"):
        st.session_state.pop("salary_delete_pending", None)
        st.rerun()


def _rules_tab(config, rules=None, employees=None):
    rules = get_rules(config) if rules is None else rules
    with st.form("salary_rules"):
        days_col, hours_col = st.columns(2)
        days = days_col.number_input("每月計薪天數", min_value=1.0, value=float(rules.get("monthly_days",30)))
        hours = hours_col.number_input("預設每日標準工時", min_value=0.5, value=float(rules.get("standard_hours",8)))
        attendance_col, cooling_col, allowance_col = st.columns(3)
        attendance = attendance_col.toggle("請假影響全勤", value=bool(rules.get("leave_affects_attendance")))
        cooling = cooling_col.toggle("請假影響涼水", value=bool(rules.get("leave_affects_cooling")))
        allowance = allowance_col.toggle("請假影響津貼", value=bool(rules.get("leave_affects_allowance")))
        if st.form_submit_button("儲存薪資規則", type="primary"):
            save_rules(config, {"monthly_days":days,"standard_hours":hours,"leave_affects_attendance":attendance,"leave_affects_cooling":cooling,"leave_affects_allowance":allowance})
            _invalidate_salary_reference_cache()
            st.toast("薪資規則已儲存")

    st.divider()
    st.markdown("<div style='font-size:16px;font-weight:700;'>員工個人薪資說明設定</div>", unsafe_allow_html=True)
    st.caption("公司負擔與歷年制特休說明均以員工＋年度保存，不會套用至其他員工。每月使用量與剩餘量仍由每月薪資快照管理。")
    employees = (
        list_employees(config, include_inactive=True)
        if employees is None else employees
    )
    if not employees:
        st.info("請先至「員工薪資設定」建立員工資料。")
        return
    selector_year, selector_employee = st.columns(2)
    leave_year = selector_year.selectbox(
        "年度", range(date.today().year - 5, date.today().year + 3), index=5,
        key="rules_annual_leave_year",
    )
    employee_id = selector_employee.selectbox(
        "員工", [item["employee_id"] for item in employees],
        format_func=lambda value: next(
            f"{item['employee_id']}｜{item['name']}" for item in employees if item["employee_id"] == value
        ),
        key="rules_annual_leave_employee",
    )
    selected_employee = next(item for item in employees if item["employee_id"] == employee_id)
    saved_setting, personal_note = _salary_reference_read(
        config, ("annual_details", employee_id, leave_year),
        lambda: _employee_annual_details(config, employee_id, leave_year),
    )
    personal_note = personal_note or {}
    setting = saved_setting or {
        "annual_entitlement": selected_employee.get("annual_leave_base", 0),
        "opening_balance": selected_employee.get("annual_leave_base", 0),
        "opening_month": 1,
        "note": "",
    }
    with st.form(f"rules_annual_leave_setting_{employee_id}_{leave_year}"):
        c1, c2, c3 = st.columns(3)
        entitlement = c1.number_input(
            "當年度特休總天數", min_value=0.0, value=float(setting.get("annual_entitlement", 0))
        )
        opening_balance = c2.number_input(
            "期初剩餘天數", min_value=0.0, value=float(setting.get("opening_balance", 0)),
            help="系統於年度中導入時，填寫截至導入月份的實際剩餘天數。",
        )
        opening_month = c3.selectbox(
            "開始計算月份", range(1, 13), index=int(setting.get("opening_month", 1)) - 1
        )
        company_note_col, leave_note_col = st.columns(2)
        company_cost_note = company_note_col.text_area(
            "公司負擔說明", value=personal_note.get("company_cost_note") or "",
            help="例如：勞保2582+健保1428+勞退1770+職保62=5842。此文字不會自動計算。",
        )
        leave_note = leave_note_col.text_area(
            "歷年制特休說明", value=personal_note.get("annual_leave_note") or setting.get("note") or "",
            help="例如：歷年制特休14日。此文字只屬於目前選擇的員工與年度。",
        )
        if st.form_submit_button("儲存員工年度特休說明", type="primary"):
            save_annual_leave_setting(
                config, employee_id, leave_year, entitlement, opening_balance, opening_month, leave_note
            )
            save_employee_salary_note(config, employee_id, leave_year, company_cost_note, leave_note)
            _invalidate_salary_reference_cache()
            st.toast("員工個人薪資說明已儲存／更新")
            st.rerun()


def render_salary_management(config):
    st.markdown("<div style='font-size:20px;font-weight:700;margin:0 0 0.6rem;'>人力｜薪資管理</div>", unsafe_allow_html=True)
    if config.backend == "turso":
        st.caption("薪資草稿儲存在雲端資料庫，更新程式不會清除已儲存草稿。")
    else:
        st.warning("目前使用本機資料庫；程式更新不會主動刪除草稿，但部署平台若重建磁碟，未使用雲端資料庫的資料可能遺失。")
    # Streamlit renders every tab on each rerun. Load shared dependencies once so
    # remote databases do not receive the same employee/rule queries per tab.
    all_employees, rules = _salary_reference_read(
        config, ("master",), lambda: _salary_master_data(config),
    )
    active_employees = [employee for employee in all_employees if employee.get("active")]

    # Keep the same top-level tab pattern used by 代工管理 so the four salary
    # sections remain visible as page tabs rather than falling back to a menu.
    # Salary actions such as adding a person trigger a rerun, so restore the
    # selected tab instead of letting Streamlit return to the first tab.
    _render_salary_tab_persistence()
    employee_tab, monthly_tab, history_tab, rules_tab = st.tabs(SALARY_TAB_LABELS)
    with employee_tab:
        _employee_tab(config, all_employees)
    with monthly_tab, st.container(key="salary_monthly_layout"):
        st.html(MONTHLY_SALARY_STYLE)
        _monthly_tab(config, active_employees, rules)
    with history_tab:
        _history_tab(config, all_employees)
    with rules_tab:
        _rules_tab(config, rules, all_employees)
