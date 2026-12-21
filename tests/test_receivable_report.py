from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from utils.customer_repository import CustomerInput, create_customer, update_customer
from utils.database import SCHEMA_VERSION, DatabaseConfig, connect, initialize_database, database_health_check
from utils.receipt_repository import list_receipts, save_receipt, void_receipt
from utils.receivable_report import build_statements, render_statement_print, statement_pages
from utils.sales_return_repository import save_sales_return
from utils.shipment_repository import ShipmentError, blank_shipment, get_shipment, list_shipments, save_shipment, void_shipment


@pytest.fixture
def config(tmp_path):
    config = DatabaseConfig(backend="sqlite", path=tmp_path / "receivable.db")
    initialize_database(config.path)
    for code in ("A01", "A02", "A03"):
        create_customer(config, CustomerInput(code, "客戶 " + code))
    return config


def shipment(config, customer="A01", account_date="2026-10-01", count=2, shipment_date="2026-10-01"):
    d = blank_shipment()
    d.update(customer_id=customer, customer_name="客戶 " + customer, shipment_date=shipment_date, account_date=account_date)
    d["items"] = [dict(code="P1", name="藍", quantity="1", unit="包", price="100", notes="", order_number="")] * count
    return save_shipment(config, d)


def receipt(config, d, amount=50, receipt_date="2026-10-02", token=None):
    return save_receipt(config, receipt_id=token or str(uuid4()), shipment_id=d["id"], shipment_version=d["version"],
                        receipt_date=receipt_date, amount=amount, method="現金")


def test_statement_uses_updated_customer_contacts_without_rewriting_shipments(config):
    document = shipment(config)
    document.update(contact="Old contact", phone="Old phone", fax="Old fax", tax_id="11111111")
    saved = save_shipment(config, document)
    update_customer(config, CustomerInput("A01", "新版公司", contact="New contact", phone="06-1234567",
                                          fax="06-7654321", tax_id="22222222"))
    rows = build_statements(config, "2026-10-01", "2026-10-31")
    statement = rows[0]
    assert statement["customer_name"] == "新版公司"
    for key, value in (("contact", "New contact"), ("phone", "06-1234567"), ("fax", "06-7654321"), ("tax_id", "22222222")):
        assert statement[key] == value
        assert value in render_statement_print(statement_pages(rows))
    assert get_shipment(config, saved["id"]) == saved
    # Clearing a field in the master must not resurrect the historical value.
    update_customer(config, CustomerInput("A01", "新版公司", contact="", phone="", fax="", tax_id=""))
    cleared = build_statements(config, "2026-10-01", "2026-10-31")[0]
    assert all(cleared[key] == "" for key in ("contact", "phone", "fax", "tax_id"))
    assert get_shipment(config, saved["id"]) == saved


def test_preview_controls_only_refresh_report_when_requested(config, monkeypatch):
    from utils import receivable_ui as ui

    shipment(config)
    shipment(config, "A02")
    calls = []
    original = ui.build_statements

    def capture(*args, **kwargs):
        calls.append(args[1:])
        return original(*args, **kwargs)

    monkeypatch.setattr(ui, "build_statements", capture)
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.receivable_ui import render_report
render_report(DatabaseConfig(backend="sqlite", path=Path({str(config.path)!r})))
''').run(timeout=30)
    assert not app.exception
    assert not app.get("form")
    assert calls == []
    next(w for w in app.date_input if w.label == "起始帳款日期").set_value(date(2026, 10, 1)).run()
    next(w for w in app.date_input if w.label == "結束帳款日期").set_value(date(2026, 10, 31)).run()
    assert calls == []
    app.button(key="receivable_preview").click().run()
    assert not app.exception and len(calls) == 1
    assert len(app.session_state["receivable_pages"]) == 2
    scope = app.session_state["receivable_report_scope"]
    next(w for w in app.selectbox if w.label == "結束客戶編號").set_value("A01").run()
    assert len(calls) == 1
    assert len(app.session_state["receivable_pages"]) == 2
    assert app.session_state["receivable_report_scope"] == scope
    app.button(key="receivable_preview").click().run()
    assert not app.exception and len(calls) == 2
    assert len(app.session_state["receivable_pages"]) == 1
    assert "A01" in app.session_state["receivable_report_scope"]


def test_report_orders_customer_codes_and_can_show_all_unsettled_current_month(config, monkeypatch):
    from utils import receivable_ui as ui

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 24, tzinfo=tz)

    monkeypatch.setattr(ui, "datetime", FixedDatetime)
    documents = {}
    for code, day in (("LA10", "2026-11-30"), ("LA2", "2026-11-01"), ("LA9", "2026-11-20"),
                      ("LA11", "2026-11-28")):
        create_customer(config, CustomerInput(code, "客戶 " + code))
        documents[code] = shipment(config, code, shipment_date=day)
    prior = shipment(config, "LA9", shipment_date="2026-10-31")
    shipment(config, "LA9", shipment_date="2026-12-01")
    receipt(config, shipment(config, "A01", shipment_date="2026-11-02"), 210, "2026-11-03")
    marked = shipment(config, "A02", shipment_date="2026-11-04")
    save_shipment(config, dict(marked, paid_in_full=True))
    fully_returned = shipment(config, "A03", shipment_date="2026-11-05")
    receipt(config, documents["LA9"], 50, "2026-11-22")
    for document, quantities in ((documents["LA9"], {1: "1"}), (prior, {1: "1"}), (fully_returned, {1: "1", 2: "1"})):
        latest = get_shipment(config, document["id"])
        save_sales_return(config, return_id=str(uuid4()), shipment_id=latest["id"], shipment_version=latest["version"],
                          return_date="2026-11-23", reason="Test return", quantities=quantities)
    assert [row["customer_id"] for row in build_statements(config, "2026-11-01", "2026-11-30", "LA2", "LA10")] == [
        "LA2", "LA9", "LA10",
    ]
    app = AppTest.from_string(f'''from pathlib import Path
from utils.database import DatabaseConfig
from utils.receivable_ui import render_report
render_report(DatabaseConfig(backend="sqlite", path=Path({str(config.path)!r})))
''').run()

    for name in ("起始客戶編號", "結束客戶編號"):
        picker = next(widget for widget in app.selectbox if widget.label == name)
        assert [option.split(" · ")[0] for option in picker.options][-4:] == ["LA2", "LA9", "LA10", "LA11"]
    next(widget for widget in app.selectbox if widget.label == "起始客戶編號").set_value("LA2")
    next(widget for widget in app.selectbox if widget.label == "結束客戶編號").set_value("LA10")
    app.date_input(key="receivable_report_start").set_value(date(2026, 11, 10))
    app.date_input(key="receivable_report_end").set_value(date(2026, 11, 15)).run()
    app.toggle(key="receivable_whole_month").set_value(True).run()
    assert "receivable_pages" not in app.session_state
    app.button(key="receivable_preview").click().run()
    assert not app.exception and not app.error
    assert "全部客戶 · 2026/11/01 ～ 2026/11/30" in app.session_state["receivable_report_scope"]
    statements = [page["statement"] for page in app.session_state["receivable_pages"]]
    assert [row["customer_id"] for row in statements] == ["LA2", "LA9", "LA10", "LA11"]
    assert [row["balance"] for row in statements] == ["210", "55", "210", "210"]
    assert [document["date"] for row in statements for document in row["documents"]] == [
        "2026-11-01", "2026-11-20", "2026-11-23", "2026-11-30", "2026-11-28",
    ]
    report_html = next(item.proto.srcdoc for item in app.get("iframe") if "本期合計" in item.proto.srcdoc)
    assert "營業稅" in report_html and "本期總計" in report_html
    assert "截至期末已登錄收款" not in report_html and "帳面未收餘額" not in report_html
    app.toggle(key="receivable_whole_month").set_value(False).run()
    assert app.selectbox(key="receivable_customer_start").value == "LA2"
    assert app.selectbox(key="receivable_customer_end").value == "LA10"
    assert app.date_input(key="receivable_report_start").value == date(2026, 11, 10)
    assert app.date_input(key="receivable_report_end").value == date(2026, 11, 15)


def test_unsettled_report_includes_zero_and_unquoted_shipment_lines(config):
    def save(number, customer, *prices, paid_in_full=False):
        document = blank_shipment()
        document.update(shipment_number=number, number_mode="manual", customer_id=customer,
                        customer_name="客戶 " + customer,
                        shipment_date="2026-10-01", account_date="2026-10-01", paid_in_full=paid_in_full)
        document["items"] = [
            dict(code=f"{number}-{index}", name="測試貨品", quantity="2", unit="KG", price=price)
            for index, price in enumerate(prices, 1)
        ]
        return save_shipment(config, document)

    def return_items(document, quantities):
        save_sales_return(config, return_id=str(uuid4()), shipment_id=document["id"],
                          shipment_version=document["version"], return_date="2026-10-03",
                          reason="Test return", quantities=quantities)

    zero = save("ZERO", "A01", "0.00")
    return_items(zero, {1: "1"})
    save("BLANK", "A02", "")
    mixed = save("MIXED", "A03", "100", "0")
    receipt(config, mixed, 210)
    save("PAID", "A01", "0", paid_in_full=True)
    return_items(save("RETURNED", "A02", "0"), {1: "2"})
    voided = save("VOIDED", "A03", "0")
    void_shipment(config, voided["id"], voided["version"], "測試作廢")

    statements = build_statements(config, "2026-10-01", "2026-10-31", only_unsettled=True)

    assert [row["customer_id"] for row in statements] == ["A01", "A02", "A03"]
    assert [row["balance"] for row in statements] == ["0", "0", "0"]
    assert [[document["number"] for document in row["documents"] if "original_number" not in document]
            for row in statements] == [["ZERO"], ["BLANK"], ["MIXED"]]
    assert statements[0]["quantities"] == {"KG": "1"}
    assert [item["price"] for item in statements[2]["documents"][0]["items"]] == ["100", "0"]

    html = render_statement_print(statement_pages(statements))
    for code in ("ZERO-1", "BLANK-1", "MIXED-2"):
        assert code in html
    for code in ("PAID-1", "RETURNED-1", "VOIDED-1"):
        assert code not in html


def test_filter_shipment_date_customer_range_void_and_mixed_units(config):
    first = shipment(config)
    second = shipment(config, "A02")
    other = shipment(config, "A03", account_date="2026-09-01", shipment_date="2026-09-01")
    void_shipment(config, second["id"], second["version"], "取消")
    pages = build_statements(config, "2026-10-01", "2026-10-31", "A01", "A02")
    assert len(pages) == 1
    assert pages[0]["total"] == "210"  # Header counted once, not per line.
    assert pages[0]["net"] == "200" and pages[0]["tax"] == "10"
    assert len(build_statements(config, "2026-10-01", "2026-10-31", hide_empty=False)) == 3
    assert pages[0]["documents"][0]["date"] == "2026-10-01"
    first["items"].append(dict(code="P2", name="白", quantity="3", unit="KG", price="20", notes="", order_number=""))
    save_shipment(config, first)
    summary = build_statements(config, "2026-10-01", "2026-10-31")[0]
    assert summary["quantities"] == {"包": "2", "KG": "3"}


@pytest.mark.parametrize("start,end,lower,upper", [("2026-11-01", "2026-10-01", "", ""),
                                                 ("bad", "2026-10-01", "", ""),
                                                 ("2026-10-01", "2026-10-31", "A03", "A01")])
def test_invalid_filters(config, start, end, lower, upper):
    with pytest.raises(ShipmentError):
        build_statements(config, start, end, lower, upper)


def test_changed_shipment_date_moves_statement_month_without_changing_account_date(config):
    d = shipment(config)
    assert build_statements(config, "2026-10-01", "2026-10-31")[0]["documents"][0]["id"] == d["id"]
    d["shipment_date"] = "2026-09-30"
    saved = save_shipment(config, d)
    assert saved["account_date"] == "2026-10-01"
    assert not build_statements(config, "2026-10-01", "2026-10-31")
    september = build_statements(config, "2026-09-01", "2026-09-30")
    assert september[0]["documents"][0]["date"] == "2026-09-30"
    assert september[0]["total"] == saved["total_amount"]
    saved["shipment_date"] = "2026-10-31"
    saved = save_shipment(config, saved)
    assert not build_statements(config, "2026-09-01", "2026-09-30")
    assert build_statements(config, "2026-10-01", "2026-10-31")[0]["documents"][0]["date"] == "2026-10-31"
    assert get_shipment(config, d["id"])["account_date"] == "2026-10-01"


def test_shipment_period_boundaries_ignore_different_account_dates(config):
    for day in ("2026-09-30", "2026-10-01", "2026-10-31", "2026-11-01"):
        shipment(config, shipment_date=day, account_date="2026-09-01")
    result = build_statements(config, "2026-10-01", "2026-10-31")
    assert [d["date"] for d in result[0]["documents"]] == ["2026-10-01", "2026-10-31"]
    assert result[0]["net"] == "400" and result[0]["tax"] == "20"
    for d in result[0]["documents"]:
        assert "2026-10-01" <= d["date"] <= "2026-10-31"


def test_shipment_customer_date_ranges_and_intersection(config):
    first = shipment(config, shipment_date="2026-09-28")
    second = shipment(config, "A02", shipment_date="2026-09-28")
    third = shipment(config, "A03")
    third["shipment_date"] = "2026-10-02"
    save_shipment(config, third)
    assert [r["customer_id"] for r in list_shipments(config, customer_start="A01", customer_end="A02")] == ["A01", "A02"]
    assert len(list_shipments(config, start="2026-09-28", end="2026-09-28")) == 2
    assert not list_shipments(config, start="2026-10-01", customer_end="A02")
    assert len(list_shipments(config, customer_start="A02")) == 2
    with pytest.raises(ShipmentError):
        list_shipments(config, customer_start="A03", customer_end="A01")


def test_shipment_search_ui_and_hidden_order_fields(config):
    shipment(config)
    shipment(config, "A02")
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.shipment_ui import render_shipment_management
render_shipment_management(DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r})))
''').run(timeout=30)
    assert not app.exception
    assert not any(w.label == "訂單編號" for w in app.text_input)
    next(w for w in app.text_input if w.label == "起始客戶編號").set_value("A02")
    next(w for w in app.text_input if w.label == "結束客戶編號").set_value("A02")
    next(w for w in app.button if w.label == "查詢").click().run()
    assert not app.exception
    assert app.session_state["shipment_customer_start"] == "A02"
    assert app.table[0].value["客戶編號"].tolist() == ["A02"]
    assert "查詢結果 · 1 筆" in [w.label for w in app.expander]
    next(w for w in app.text_input if w.label == "起始客戶編號").set_value("A03")
    next(w for w in app.button if w.label == "查詢").click().run()
    assert app.error and app.session_state["shipment_customer_start"] == "A02"


def test_receipts_partial_idempotent_cutoff_and_void(config):
    d = shipment(config)
    token = str(uuid4())
    r = receipt(config, d, token=token)
    assert receipt(config, d, token=token)["id"] == r["id"]
    with pytest.raises(ShipmentError):
        receipt(config, d, amount=51, token=token)
    d = get_shipment(config, d["id"])
    receipt(config, d, amount=60, receipt_date="2026-11-01")
    summary = build_statements(config, "2026-10-01", "2026-10-31")[0]
    assert summary["received"] == "50" and summary["balance"] == "160"
    void_receipt(config, r["id"], "誤登")
    assert len(list_receipts(config, d["id"])) == 2
    summary = build_statements(config, "2026-10-01", "2026-10-31")[0]
    assert summary["received"] == "0" and summary["balance"] == "210"
    with pytest.raises(ShipmentError):
        void_receipt(config, r["id"], "重複作廢")


@pytest.mark.parametrize("amount", [0, -1, "NaN", "0.5", 211])
def test_invalid_or_overpayment_rolls_back(config, amount):
    d = shipment(config)
    with pytest.raises(ShipmentError):
        receipt(config, d, amount=amount)
    assert not list_receipts(config, d["id"])
    assert get_shipment(config, d["id"])["version"] == d["version"]


def test_receipt_conflicts_and_shipment_guards(config):
    d = shipment(config)
    r = receipt(config, d, amount=100)
    with pytest.raises(ShipmentError):
        receipt(config, d, amount=50)  # stale shipment version
    with pytest.raises(ShipmentError):
        save_shipment(config, d)
    d = get_shipment(config, d["id"])
    with pytest.raises(ShipmentError):
        void_shipment(config, d["id"], d["version"], "取消")
    smaller = deepcopy(d)
    smaller["items"] = [dict(smaller["items"][0], price="1")]
    with pytest.raises(ShipmentError):
        save_shipment(config, smaller)
    moved = dict(d, customer_id="A02")
    with pytest.raises(ShipmentError):
        save_shipment(config, moved)
    void_receipt(config, r["id"], "誤登")
    d = get_shipment(config, d["id"])
    void_shipment(config, d["id"], d["version"], "取消")
    with pytest.raises(ShipmentError):
        receipt(config, get_shipment(config, d["id"]))


def test_pagination_escape_totals_and_no_mutation(config):
    d = shipment(config, count=40)
    d["items"][0]["notes"] = "<script>bad</script>" + "測試" * 50
    d["items"][0]["order_number"] = "<script>bad</script>"
    d = save_shipment(config, d)
    receipt(config, d)
    statements = build_statements(config, "2026-10-01", "2026-10-31")
    original = deepcopy(statements)
    pages = statement_pages(statements)
    assert len(pages) >= 2 and all(len(p["rows"]) <= 32 for p in pages)
    assert all(page["paper_size"] == "A4" for page in pages)
    assert statements == original
    html = render_statement_print(pages)
    assert "<script>bad" not in html and "&lt;script&gt;" in html
    assert "size:A5 landscape" in html and "列印全部" in html
    assert "截至期末已登錄收款" not in html and "帳面未收餘額" not in html and "收款狀態" not in html
    assert html.count('class="sheet') == len(pages)
    assert "佳咊實業有限公司" in html
    visible = render_statement_print(pages, show_receipts=True)
    assert visible.count("截至期末已登錄收款") == 1 and "帳面未收餘額" in visible and "收款狀態" in visible
    assert "符合寬度" in html and "整頁" in html and "overflow:auto" in html
    assert all(page["rows"][0][0] == "出貨" for page in pages)
    embedded = render_statement_print(pages, embedded=True)
    assert '>上一頁</button>' not in embedded and '列印全部' in embedded


def test_schema_26_upgrade_preserves_data(config):
    d = shipment(config)
    with connect(config.path) as conn:
        conn.execute("DROP TABLE shipment_receipts")
        conn.execute("DELETE FROM schema_migrations WHERE version=26")
    initialize_database(config.path)
    assert database_health_check(config).schema_version == SCHEMA_VERSION
    assert get_shipment(config, d["id"])["total_amount"] == "210"
    assert not list_receipts(config, d["id"])


def test_quantity_display_trims_zero_fraction_without_rounding(config):
    d = shipment(config)
    d["items"] = [dict(d["items"][0], quantity="6.000"), dict(d["items"][1], quantity="6.500")]
    save_shipment(config, d)
    statements = build_statements(config, "2026-10-01", "2026-10-31")
    pages = statement_pages(statements)
    assert [row[5] for row in pages[0]["rows"][1:]] == ["6", "6.5"]
    html = render_statement_print(pages)
    assert 'class="quantity-value">12.5</span>' in html and 'class="quantity-unit">包</span>' in html
    assert statements[0]["quantities"] == {"包": "12.500"}


def test_report_auto_and_manual_paper_sizes_match_pdf(config):
    from utils.accounting_export import statement_pdf
    shipment(config, count=1)
    shipment(config, 'A02', count=20)
    statements = build_statements(config, '2026-10-01', '2026-10-31')
    pages = statement_pages(statements)
    assert [page['paper_size'] for page in pages] == ['A5', 'A4']
    pdf = statement_pdf(pages)
    assert b'595.2756 419.5276' in pdf
    assert b'595.2756 841.8898' in pdf
    html = render_statement_print(pages)
    assert '@page a4{size:A4 portrait' in html and 'class="sheet a4' in html
    assert 'class="period"' in html and 'class="date-start"' in html
    assert all(page['paper_size'] == 'A5' and len(page['rows']) <= 10 for page in statement_pages(statements, paper_size='A5'))
    assert all(page['paper_size'] == 'A4' for page in statement_pages(statements, paper_size='A4'))


def test_invalid_report_page_configuration():
    with pytest.raises(ValueError):
        statement_pages([], capacity=1)
    with pytest.raises(ValueError):
        statement_pages([], paper_size='A3')


def test_report_ui_navigation_optional_receipt_and_validation(config, monkeypatch):
    import utils.receivable_ui as ui
    headings = []
    export_calls = []
    def pdf(*args, **kwargs):
        export_calls.append(('pdf', kwargs))
        return b'%PDF-test'
    def excel(*args, **kwargs):
        export_calls.append(('xlsx', kwargs))
        return b'PK-test'
    monkeypatch.setattr(ui, 'statement_pdf', pdf)
    monkeypatch.setattr(ui, 'statement_excel', excel)
    original = ui.render_statement_print
    def capture(*args, **kwargs):
        headings.append(kwargs.get('company_name'))
        return original(*args, **kwargs)
    monkeypatch.setattr(ui, 'render_statement_print', capture)
    d = shipment(config)
    shipment(config, "A02")
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.receivable_ui import render_receivable_statement
render_receivable_statement(DatabaseConfig(backend="sqlite",path=Path({str(config.path)!r})))
''').run(timeout=30)
    assert not app.exception
    next(w for w in app.date_input if w.label == "起始帳款日期").set_value(date(2026, 10, 1))
    next(w for w in app.date_input if w.label == "結束帳款日期").set_value(date(2026, 10, 31))
    next(w for w in app.button if w.label == "預覽").click().run()
    assert len(app.session_state["receivable_pages"]) == 2
    assert not app.toggle(key='receivable_alternate_company').value
    assert headings[-1] == '佳咊實業有限公司'
    app.toggle(key='receivable_alternate_company').set_value(True).run()
    assert not app.exception and headings[-1] == '加舜企業有限公司'
    app.toggle(key='receivable_alternate_company').set_value(False).run()
    assert not app.exception and headings[-1] == '佳咊實業有限公司'
    # Navigation is local to the iframe and never calls a Streamlit widget.
    assert not any(w.label in ('首頁', '上一頁', '下一頁', '末頁') for w in app.button)
    assert export_calls == []
    app.button(key='receivable_prepare_pdf').click().run()
    app.button(key='receivable_prepare_excel').click().run()
    assert not app.exception
    assert [kind for kind, _ in export_calls] == ['pdf', 'xlsx']
    assert set(app.session_state['receivable_exports']) == {'signature', 'pdf', 'xlsx'}
    # A normal rerun reuses prepared bytes; changing output settings discards them.
    app.run()
    assert len(export_calls) == 2
    assert not any(w.label == '顯示收款資訊' for w in app.toggle)
    assert all(not settings['show_receipts'] for _, settings in export_calls)
    app.toggle(key='receivable_alternate_company').set_value(True).run()
    assert set(app.session_state['receivable_exports']) == {'signature'}
    app.button(key='receivable_prepare_excel').click().run()
    assert export_calls[-1][1]['company_name'] == '加舜企業有限公司'
    next(w for w in app.button if w.label == '預覽').click().run()
    assert set(app.session_state['receivable_exports']) == {'signature'}
    next(w for w in app.date_input if w.label == "收款日期").set_value(date(2026, 10, 31))
    next(w for w in app.number_input if w.label == "本次收款金額").set_value(50)
    next(w for w in app.button if w.label == "登錄收款").click().run()
    assert not app.exception
    assert list_receipts(config, d["id"])[0]["amount"] == "50"
    assert next(w for w in app.number_input if w.label == "本次收款金額").value == 0
    assert next(w for w in app.date_input if w.label == "起始帳款日期").value == date(2026, 10, 1)
    assert next(w for w in app.date_input if w.label == "結束帳款日期").value == date(2026, 10, 31)
    next(w for w in app.button if w.label == "預覽").click().run()
    assert app.session_state["receivable_pages"][0]["statement"]["received"] == "50"
    next(w for w in app.text_input if w.label == "作廢收款原因").set_value("測試誤登")
    next(w for w in app.toggle if w.label == "確認作廢此收款").set_value(True)
    next(w for w in app.button if w.label == "作廢收款").click().run()
    assert not app.exception
    assert list_receipts(config, d["id"])[0]["status"] == "void"


def test_browser_navigation_preserves_full_print_snapshot(config):
    shipment(config)
    shipment(config, 'A02', count=30)
    pages = statement_pages(build_statements(config, '2026-10-01', '2026-10-31'), paper_size='A4')
    for stock in ('standard', 'a4_driver'):
        html = render_statement_print(pages, paper_stock=stock)
        assert html.count('data-customer-id=') == len(pages)
        for label in ('首頁', '上一頁', '下一頁', '末頁', '列印全部'):
            assert '>' + label + '</button>' in html
        assert 'button.disabled=' in html
        assert 'customer.dataset.customerId' in html
        assert '.sheet{display:block!important' in html
        assert 'fetch(' not in html and 'window.parent.postMessage' not in html


def test_paid_filter_uses_month_end_without_extending_statement_dates(config):
    paid = shipment(config)
    partial = shipment(config)
    later = shipment(config, "A02")
    shipment(config, "A03", shipment_date="2026-10-20")
    receipt(config, paid, 60, "2026-10-03")
    final = receipt(config, get_shipment(config, paid["id"]), 150, "2026-10-31")
    receipt(config, partial, 90, "2026-10-25")
    receipt(config, later, 210, "2026-11-01")

    def preview(hide=True):
        return {d["id"]: d for row in build_statements(config, "2026-10-01", "2026-10-10",
                                                      hide_paid=hide) for d in row["documents"]}

    assert set(preview()) == {partial["id"], later["id"]}
    assert preview()[partial["id"]]["received"] == "0"
    assert preview(False)[paid["id"]]["received"] == "60"
    void_receipt(config, final["id"], "誤登")
    assert paid["id"] in preview()


def test_month_paid_after_return_excludes_paired_credit(config):
    d = shipment(config)
    save_sales_return(config, return_id=str(uuid4()), shipment_id=d["id"], shipment_version=d["version"],
                      return_date="2026-10-02", reason="Test return", quantities={1: "1"})
    receipt(config, get_shipment(config, d["id"]), 105, "2026-10-28")
    assert not build_statements(config, "2026-10-01", "2026-10-10", hide_paid=True)
    assert len(build_statements(config, "2026-10-01", "2026-10-10")[0]["documents"]) == 2


def test_switching_report_does_not_reuse_unfiltered_transaction_preview(config):
    receipt(config, shipment(config), 210, "2026-10-29")
    root = str(Path(__file__).resolve().parents[1])
    app = AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
import streamlit as st
from utils.database import DatabaseConfig
from utils.receivable_ui import render_report
title = st.radio("Report", {["客戶交易明細", "應收帳款明細表"]!a})
render_report(DatabaseConfig(backend="sqlite", path=Path({str(config.path)!r})), title=title)
''').run(timeout=30)
    assert not app.exception, [e.value for e in app.exception]
    app.date_input[0].set_value(date(2026, 10, 1))
    app.date_input[1].set_value(date(2026, 10, 5))
    app.button(key="receivable_preview").click().run()
    assert len(app.session_state["receivable_pages"]) == 1
    app.radio[0].set_value("應收帳款明細表").run()
    assert "receivable_pages" not in app.session_state
    assert "receivable_exports" not in app.session_state
    app.button(key="receivable_preview").click().run()
    assert not app.exception and app.session_state["receivable_pages"] == []
    assert "排除已付清" in app.session_state["receivable_report_scope"]
