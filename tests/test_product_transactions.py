from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from utils.customer_repository import CustomerInput, create_customer
from utils.database import DatabaseConfig, connect_from_config, initialize_database
from utils.product_transaction_report import product_transactions, product_price_changes
from utils.product_transaction_ui import taiwan_timestamp
from utils.recipe_repository import create_recipe
from utils.scheduled_quote_repository import save_scheduled_quote
from utils.shipment_repository import ShipmentError, blank_shipment, save_shipment, void_shipment


@pytest.fixture
def config(tmp_path):
    config = DatabaseConfig(backend='sqlite', path=tmp_path / 'product-history.db')
    initialize_database(config.path)
    for code in ('C01', 'C02', 'C03'):
        create_customer(config, CustomerInput(code, '客戶' + code))
    return config


def shipment(config, number, customer='C01', day='2026-10-01', code='P1', count=1,
             price='160', unit='包', tax_mode='外加'):
    doc = dict(blank_shipment(), shipment_number=number, number_mode='manual', customer_id=customer,
               customer_name='客戶' + customer, shipment_date=day, tax_mode=tax_mode)
    doc['items'] = [dict(code=code, name='歷史品名', quantity='1.125', unit=unit, price=price,
                         notes='明細說明', order_number='PO001')] * count
    return save_shipment(config, doc)


def test_history_all_dates_exact_codes_customers_lines_and_void(config):
    shipment(config, '001', day='2025-01-01', count=2)
    shipment(config, '002', customer='C02', day='2026-10-16')
    shipment(config, '003', code='P10')
    cancelled = shipment(config, '004', customer='C03')
    void_shipment(config, cancelled['id'], cancelled['version'], '取消')
    rows = product_transactions(config, ' p1 ')
    assert len(rows) == 3
    assert [r['shipment_number'] for r in rows] == ['002', '001', '001']
    assert {r['customer_id'] for r in rows} == {'C01', 'C02'}
    assert {r['line_number'] for r in rows if r['shipment_number'] == '001'} == {1, 2}
    assert rows[0]['quantity'] == '1.125' and rows[0]['name'] == '歷史品名'
    assert rows[0]['notes'] == '明細說明' and rows[0]['order_number'] == 'PO001'
    assert rows[0]['created_at']
    assert not product_transactions(config, "P1' OR 1=1 --")


def test_history_optional_date_boundaries_and_validation(config):
    for number, day in [('01', '2026-09-30'), ('02', '2026-10-01'), ('03', '2026-10-31'), ('04', '2026-11-01')]:
        shipment(config, number, day=day, code='R1')
    assert len(product_transactions(config, 'R1')) == 4
    assert len(product_transactions(config, 'R1', start='2026-10-01')) == 3
    assert len(product_transactions(config, 'R1', end='2026-10-31')) == 3
    assert len(product_transactions(config, 'R1', start='2026-10-01', end='2026-10-31')) == 2
    with pytest.raises(ShipmentError, match='編號'):
        product_transactions(config, '')
    with pytest.raises(ShipmentError, match='晚於'):
        product_transactions(config, 'R1', '2026-11-01', '2026-10-01')
    with pytest.raises(ShipmentError, match='有效'):
        product_transactions(config, 'R1', 'invalid')


def test_history_timestamps_are_original_registration_times_in_taiwan(config):
    doc = shipment(config, '001', day='2020-01-01')
    with connect_from_config(config) as conn:
        conn.execute('UPDATE shipment_orders SET created_at=? WHERE id=?', ('2026-10-16T17:20:30+00:00', doc['id']))
    row = product_transactions(config, 'P1')[0]
    assert row['shipment_date'] == '2020-01-01'
    assert taiwan_timestamp(row['created_at']) == '2026-10-17 01:20:30'
    assert taiwan_timestamp('2026-10-16T17:20:30Z') == '2026-10-17 01:20:30'
    assert taiwan_timestamp(None) == ''


def history_app(config):
    root = str(Path(__file__).resolve().parents[1])
    return AppTest.from_string(f'''import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from utils.database import DatabaseConfig
from utils.product_transaction_ui import render_product_transactions
render_product_transactions(DatabaseConfig(backend='sqlite',path=Path({str(config.path)!r})))
''').run(timeout=30)


def search(app, code):
    app.text_input(key='product_history_code').set_value(code)
    next(w for w in app.button if w.label == '查詢').click().run()


def customer_toggles(app):
    return [toggle for toggle in app.toggle if toggle.key.startswith("product_history_customer_")]


def test_quantity_summary():
    from utils.product_transaction_ui import quantity_summary
    rows = [dict(quantity=q, unit='kg') for q in (6000.0, 4800, 9600, 8000, 3200)]
    assert quantity_summary(rows) == '31,600 kg'
    rows.extend([dict(quantity='0.1', unit=' KG '), dict(quantity=0.2, unit='kg'),
                 dict(quantity=10, unit='包')])
    assert quantity_summary(rows) == '31,600.3 kg　·　10 包'
    assert quantity_summary([]) == '0'


def test_history_customer_toggles_filter_union_clear_and_reset(config, monkeypatch):
    shipment(config, '001', customer='C01', count=2)
    shipment(config, '002', customer='C02')
    shipment(config, '003', customer='C03', code='R2')
    import utils.product_transaction_ui as ui
    calls = []
    original = ui.product_transactions
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(ui, 'product_transactions', counted)
    app = history_app(config)
    assert not app.exception and not calls
    assert all(w.value is None for w in app.date_input)
    search(app, 'P1')
    assert not app.exception and len(customer_toggles(app)) == 2
    assert len(app.dataframe[0].value) == 3
    first_key, second_key = [toggle.key for toggle in customer_toggles(app)]
    assert any('總數量：3.375 包' in m.value for m in app.markdown)
    app.toggle(key=first_key).set_value(True).run()
    assert any('總數量：2.25 包' in m.value for m in app.markdown)
    assert set(app.dataframe[0].value['客戶編號']) == {'C01'}
    app.toggle(key=second_key).set_value(True).run()
    assert len(app.dataframe[0].value) == 3
    app.toggle(key=first_key).set_value(False).run()
    assert set(app.dataframe[0].value['客戶編號']) == {'C02'}
    app.toggle(key=second_key).set_value(False).run()
    assert len(app.dataframe[0].value) == 3 and len(calls) == 1
    app.toggle(key=first_key).set_value(True).run()
    search(app, 'R2')
    assert not app.exception and not customer_toggles(app)
    assert set(app.dataframe[0].value['客戶編號']) == {'C03'}
    search(app, 'P1')
    assert not any(w.value for w in customer_toggles(app))
    assert len(app.dataframe[0].value) == 3


def test_history_dates_single_customer_empty_and_invalid_clear_old_results(config):
    shipment(config, '001', day='2025-01-01')
    shipment(config, '002', customer='C02', day='2026-10-16')
    app = history_app(config)
    app.date_input(key='product_history_start').set_value(date(2026, 10, 1))
    search(app, 'P1')
    assert not app.exception and not customer_toggles(app)
    assert len(app.dataframe[0].value) == 1
    app.date_input(key='product_history_end').set_value(date(2026, 9, 1))
    search(app, 'P1')
    assert app.error and not app.dataframe
    app.date_input(key='product_history_start').set_value(None)
    app.date_input(key='product_history_end').set_value(None)
    search(app, 'UNKNOWN')
    assert app.info and not customer_toggles(app) and not app.dataframe


def test_price_history_exact_comparisons_groups_reversals_and_void(config):
    for number, price in [('01', '100'), ('02', '100.000'), ('03', '100.125'),
                          ('04', '100.125'), ('05', '95'), ('06', '100')]:
        shipment(config, number, day=f'2026-10-{number}', price=price)
    shipment(config, '07', customer='C02', price='200')
    shipment(config, '08', unit='kg', price='300')
    shipment(config, '09', tax_mode='內含', price='400')
    cancelled = shipment(config, '10', day='2026-10-10', price='900')
    void_shipment(config, cancelled['id'], cancelled['version'], '取消')
    rows = product_transactions(config, 'P1')
    before = [dict(row) for row in rows]
    changes = product_price_changes(rows)
    base = [r for r in changes if r['customer_id'] == 'C01' and r['unit'] == '包' and r['tax_mode'] == '外加']
    assert [r['shipment_number'] for r in base] == ['06', '05', '03', '01']
    assert [r['price_event'] for r in base] == ['調漲', '調降', '調漲', '初始售價']
    assert base[-1]['previous_price'] == base[-1]['price_change'] == '—'
    assert base[2]['previous_price'] == '100' and base[2]['price_change'] == '+0.125'
    assert base[1]['price_change'] == '-5.125'
    assert len(changes) == 7 and sum(r['price_event'] == '初始售價' for r in changes) == 4
    assert rows == before


def test_price_history_same_day_line_order_is_deterministic(config):
    row = product_transactions(config, 'P1')
    assert product_price_changes(row) == []
    shipment(config, '01')
    row = product_transactions(config, 'P1')[0]
    rows = [dict(row, line_number=i, price=p) for i, p in [(3, '11'), (1, '0'), (2, '11')]]
    changes = product_price_changes(rows)
    assert [(r['line_number'], r['price_event']) for r in changes] == [(2, '調漲'), (1, '初始售價')]
    assert changes[0]['previous_price'] == '0'


def test_price_tab_uses_earlier_baseline_and_shares_customer_filter(config, monkeypatch):
    shipment(config, '01', day='2026-09-01', price='100')
    shipment(config, '02', day='2026-10-01', price='100')
    shipment(config, '03', day='2026-10-02', price='120')
    shipment(config, '04', day='2026-10-03', price='120')
    shipment(config, '05', customer='C02', day='2026-10-04', price='150')
    import utils.product_transaction_ui as ui
    calls = []
    original = ui.product_transactions
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(ui, 'product_transactions', counted)
    app = history_app(config)
    app.date_input(key='product_history_start').set_value(date(2026, 10, 1))
    search(app, 'P1')
    assert not app.exception and [tab.label for tab in app.tabs] == ['交易明細', '售價異動']
    prices = app.tabs[1].dataframe[0].value
    assert prices['異動類型'].tolist() == ['初始售價', '調漲']
    assert prices.iloc[1]['原單價'] == '100' and prices.iloc[1]['漲跌'] == '+20'
    customer_toggles(app)[0].set_value(True).run()
    assert set(app.tabs[1].dataframe[0].value['客戶編號']) == {'C01'}
    assert len(calls) == 1
    customer_toggles(app)[0].set_value(False).run()
    app.date_input(key='product_history_start').set_value(None)
    search(app, 'P1')
    assert sum(app.tabs[1].dataframe[0].value['異動類型'] == '初始售價') == 2


def test_price_notice_prefers_dated_quotes_and_falls_back_to_first_sale(config, monkeypatch):
    from utils import product_transaction_report as report

    monkeypatch.setattr(report, "quote_today", lambda: date(2026, 11, 24))
    for number, customer, day, price in (
        ("01", "C01", "2026-03-20", "800"), ("02", "C01", "2026-10-01", "700"),
        ("03", "C02", "2026-05-01", "780"), ("04", "C02", "2026-10-02", "900"),
    ):
        shipment(config, number, customer=customer, day=day, code="32336B", unit="kg", price=price)
    for code, day, price in (
        ("32336B", "2026-04-01", "880"), ("32336B", "2026-11-24", "950"),
        ("32336B", "2026-12-01", "999"), ("32336A", "2026-11-24", "777"),
    ):
        save_scheduled_quote(config, dict(customer_id="C01", product_code=code, effective_date=day,
                                          price=price, unit="KG", tax_mode="外加"))

    app = history_app(config)
    app.date_input(key="product_history_start").set_value(date(2026, 10, 1))
    search(app, "32336B")
    assert not app.exception
    assert any("最近價格調整日</span><strong>2026-11-24" in row.value for row in app.markdown)
    assert any("115/11/24 價格調整" in notice.value and "從 880 元/kg 調為 950 元/kg" in notice.value
               for notice in app.info)
    assert any("從 800 元/kg 調為 880 元/kg" in row.value for row in app.markdown)
    assert not any("999 元/kg" in row.value or "777 元/kg" in row.value for row in app.markdown)
    assert set(app.tabs[0].dataframe[0].value["單價"]) == {"700", "900"}

    next(toggle for toggle in customer_toggles(app) if toggle.label.startswith("C02")).set_value(True).run()
    assert any("115/05/01 最早成交價" in notice.value and "780 元/kg" in notice.value for notice in app.info)
    assert not any("價格調整" in notice.value for notice in app.info)


def test_related_suffix_codes_are_explicit_safe_and_exclude_void(config):
    for number, code in [("001", "69960"), ("002", "69960A"), ("003", "69960M"),
                         ("004", "699600"), ("005", "69960-1"), ("006", "69960_1")]:
        shipment(config, number, code=code)
    dead = shipment(config, "007", code="69960B")
    void_shipment(config, dead["id"], dead["version"], "取消")
    assert {r["code"] for r in product_transactions(config, "69960")} == {"69960"}
    for query in ("69960", "69960a", "69960M"):
        assert {r["code"] for r in product_transactions(config, query, include_related=True)} == {"69960", "69960A", "69960M"}
    shipment(config, "008", code="MA")
    shipment(config, "009", code="MAM")
    assert {r["code"] for r in product_transactions(config, "MA", include_related=True)} == {"MA"}
    assert not product_transactions(config, "69960%", include_related=True)
    assert not product_transactions(config, "69960_", include_related=True)
    assert not product_transactions(config, "69960' OR 1=1 --", include_related=True)


def test_expanded_recipe_search_displays_all_codes_and_their_own_prices(config, monkeypatch):
    from utils import product_transaction_report as report

    monkeypatch.setattr(report, "quote_today", lambda: date(2026, 11, 26))
    family_codes = {"52814", "52814A", "52814B", "82814M", "82814M-1"}
    unrelated_codes = {"82815M", "X2814M", "528140", "52814M-X", "152814M"}
    for index, code in enumerate(sorted(family_codes | unrelated_codes)):
        shipment(config, f"TEST-{index}", code=code, price="100")
    cancelled = shipment(config, "VOID", code="82814M-2")
    void_shipment(config, cancelled["id"], cancelled["version"], "取消")
    for code, price in (("82814M-1", "150"), ("82815M", "900")):
        save_scheduled_quote(config, dict(customer_id="C01", product_code=code, effective_date="2026-11-01",
                                          price=price, unit="包", tax_mode="外加"))

    app = history_app(config)
    search(app, "52814")
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"52814"}
    app.toggle(key="product_history_expand_family").set_value(True).run()
    for query in (None, "82814m-1"):
        if query:
            search(app, query)
        assert not app.exception and not app.error
        assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == family_codes
        assert set(app.tabs[1].dataframe[0].value["貨品／配方編號"]) == family_codes
        assert any("82814M-1" in item.value and "從 100 元/包 調為 150 元/包" in item.value for item in app.info)
        assert "82815M" not in {item["code"] for item in app.session_state["product_history_result"]["price_notices"]}

    app.toggle(key="product_history_expand_family").set_value(False).run()
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"82814M-1"}


@pytest.mark.parametrize("main", ["C10499", "B00886", "A1434"])
def test_expanded_recipe_search_keeps_letter_prefix_in_main_code(config, main):
    excluded = "Z" + main[1:]
    codes = {main, main + "A", main + "M-1"}
    for index, code in enumerate(sorted(codes | {excluded, main[1:], main + "0"})):
        shipment(config, f"LETTER-{index}", code=code)
    for query in (main, main + "M-1"):
        assert {row["code"] for row in product_transactions(config, query, expand_family=True)} == codes


def test_expanded_search_follows_saved_original_recipe_links(config, monkeypatch):
    from utils import product_transaction_report as report

    monkeypatch.setattr(report, "quote_today", lambda: date(2026, 11, 26))
    for code, parent in (("C10499", ""), ("MIX-RED", "C10499"), ("PREMIX", "MIX-RED")):
        create_recipe(config, {"配方編號": code, "原始配方": parent,
                               "配方類別": "附加配方" if parent else "原始配方"})
    for index, code in enumerate(("C10499", "MIX-RED", "PREMIX", "C10499M-1")):
        shipment(config, f"LINK-{index}", code=code, price="100")
    save_scheduled_quote(config, dict(customer_id="C01", product_code="PREMIX", effective_date="2026-11-01",
                                      price="150", unit="包", tax_mode="外加"))
    for query in ("C10499", "C10499M-1"):
        rows = product_transactions(config, query, expand_family=True)
        assert {row["code"] for row in rows} == {"C10499", "MIX-RED", "PREMIX", "C10499M-1"}
        notices = report.product_price_notices(config, query, rows, expand_family=True)
        assert any(notice["code"] == "PREMIX" and notice["kind"] == "價格調整" for notice in notices)
    assert {row["code"] for row in product_transactions(config, "PREMIX", expand_family=True)} == {
        "C10499", "MIX-RED", "PREMIX",
    }


def test_related_code_picker_all_customers_latest_and_price_groups(config, monkeypatch):
    shipment(config, "001", code="69960", day="2026-10-01", price="100")
    shipment(config, "002", code="69960A", day="2026-10-02", price="200")
    shipment(config, "003", code="69960M", day="2026-11-01", price="300")
    shipment(config, "004", customer="C02", code="69960A", day="2026-10-03", price="250")
    shipment(config, "005", code="699600", day="2026-11-02")
    import utils.product_transaction_ui as ui
    calls = []
    original = ui.product_transactions
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(ui, "product_transactions", counted)
    app = history_app(config)
    search(app, "69960")
    assert not app.exception
    picker = app.selectbox(key=f"product_history_variant_{app.session_state['product_history_epoch']}")
    assert picker.value == "69960"
    assert any("69960M" in notice.value and "2026-11-01" in notice.value for notice in app.info)
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"69960"}
    customer_toggles(app)[0].set_value(True).run()
    assert any("所選客戶最近一筆出貨：C01 · 69960M" in item.value for item in app.caption)
    app.selectbox(key=picker.key).set_value("69960M").run()
    assert any('class="history-product"' in item.value and "69960M" in item.value and "2026-11-01" in item.value
               for item in app.markdown)
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"69960M"}
    app.selectbox(key=picker.key).set_value("__all__").run()
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"69960", "69960A", "69960M"}
    prices = app.tabs[1].dataframe[0].value
    assert set(prices["貨品／配方編號"]) == {"69960", "69960A", "69960M"}
    assert set(prices["異動類型"]) == {"初始售價"}
    customer_toggles(app)[0].set_value(False).run()
    assert len(app.tabs[0].dataframe[0].value) == 4 and len(calls) == 1
    search(app, "69960M")
    assert app.selectbox(key=f"product_history_variant_{app.session_state['product_history_epoch']}").value == "69960M"
    assert not any(toggle.value for toggle in customer_toggles(app))


def test_single_suffix_match_shows_actual_code_in_details_and_prices(config):
    shipment(config, "001", code="69960A", day="2026-11-01")
    app = history_app(config)
    search(app, "69960")
    assert not app.exception
    assert any("相近編號 69960A" in item.value for item in app.info)
    assert set(app.tabs[0].dataframe[0].value["貨品／配方編號"]) == {"69960A"}
    assert set(app.tabs[1].dataframe[0].value["貨品／配方編號"]) == {"69960A"}


def test_product_card_exact_master_and_unfiltered_dates(config):
    from utils.product_repository import save_product

    save_product(config, dict(product_id="P1", name="藍色粉", category="色粉", base_unit="KG", sales_unit="包"))
    app = history_app(config)
    search(app, "p1")
    card = next(item.value for item in app.markdown if 'class="history-product"' in item.value)
    assert "藍色粉" in card and ">色粉<" in card and ">KG<" in card
    assert card.count("尚無紀錄") == 2
    shipment(config, "01", day="2026-08-10")
    app.date_input(key="product_history_end").set_value(date(2026, 7, 1))
    search(app, "P1")
    card = next(item.value for item in app.markdown if 'class="history-product"' in item.value)
    assert "2026-08-10" in card and "藍色粉" in card and "歷史品名" not in card
    assert not app.dataframe
    search(app, "UNKNOWN")
    assert any("查無貨品主檔" in item.value and "藍色粉" not in item.value for item in app.markdown)
