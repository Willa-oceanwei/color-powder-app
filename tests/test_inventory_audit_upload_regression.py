"""Exercise the stocktake upload screen without production connections."""
import ast
from io import BytesIO
from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest


SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text(encoding="utf-8")


def run_upload(tmp_path, monkeypatch, records, *, excel=False):
    monkeypatch.chdir(tmp_path)
    block = next(
        node for node in ast.walk(ast.parse(SOURCE))
        if isinstance(node, ast.If) and ast.unparse(node.test) == "inventory_view == 'audit'"
    )
    preamble = """
import csv
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import streamlit as st

def remember_audit_upload(state):
    pass

def recent_confirmed_audit_keys(*args):
    return set()

def build_stock_summary(**kwargs):
    return [{
        "色粉編號": code, "期初庫存": "0 g", "區間進貨": "0 g",
        "區間用量": "0 g", "期末庫存": total, "備註": "",
    } for code, total in st.session_state["test_stock"].items()], None

def format_usage(value):
    return f"{value / 1000:g} kg"

customer_display = SimpleNamespace(frame=lambda df: df)
"""
    app = AppTest.from_string(preamble + "\n" + ast.unparse(ast.Module(body=block.body, type_ignores=[]))).run()
    frame = pd.DataFrame(records)
    upload = BytesIO()
    if excel:
        frame.to_excel(upload, index=False, engine="openpyxl")
        upload.name = "audit.xlsx"
    else:
        upload.write(frame.to_csv(index=False).encode("utf-8"))
        upload.name = "audit.csv"
    upload.seek(0)
    app.session_state["stock_audit_uploaded_file"] = upload
    app.session_state["test_stock"] = {"T1": "40 kg", "T2": "36 kg", "T3": "10 kg", "T4": "46 kg"}
    next(button for button in app.button if button.label == "產生盤點分析").click().run()
    assert not app.exception
    assert not app.error
    return app


def row(code, loose, packages):
    return {"儲位": "A", "色粉編號": code, "已分裝": loose, "完整包裝": packages, "備註": ""}


def test_mixed_packages_keep_weight_and_counts(tmp_path, monkeypatch):
    app = run_upload(tmp_path, monkeypatch, [
        row("T1", "", "30K(10K*3袋)+1桶(10K)"),
        row("T2", "6K", "1袋(10K)+1桶(20K)"),
        row("T3", "", "3K*3袋+1K"),
        row("T4", "16K", "30K(10K*3袋)"),
    ])
    results = app.session_state["stock_audit_result"].set_index("色粉編號")
    assert results["盤點量"].to_dict() == {"T1": "40 kg", "T2": "36 kg", "T3": "10 kg", "T4": "46 kg"}
    assert results.at["T1", "完整包裝件數"] == "1桶＋3袋"
    assert all(results["狀態"].str.startswith("🟢"))


def test_excel_source_review_is_visible_even_when_weight_matches(tmp_path, monkeypatch):
    flagged = dict(row("T1", "", "40K"), 核對狀態="待確認", 備註="零散重量字跡不清")
    app = run_upload(tmp_path, monkeypatch, [
        flagged, row("T2", "", "36K"), row("T3", "", "1桶"),
    ], excel=True)
    results = app.session_state["stock_audit_result"].set_index("色粉編號")
    assert results.at["T1", "核對狀態"] == "待確認"
    assert results.at["T1", "備註"] == "零散重量字跡不清"
    assert results.at["T1", "狀態"] == "⚠️ 來源待確認"
    assert not results.at["T1", "已確認"]
    assert results.at["T3", "狀態"] == "⚠️ 待人工確認"
    visible = app.session_state["stock_audit_editor_draft"][1]
    assert set(visible["色粉編號"]) == {"T1", "T3"}
    assert next(metric for metric in app.metric if metric.label == "解析失敗").value == "1"
