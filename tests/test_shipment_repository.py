from copy import deepcopy
from contextlib import contextmanager
from decimal import Decimal

import pytest

from utils.customer_repository import CustomerInput, create_customer, update_customer
from utils.database import DatabaseConfig, SCHEMA_VERSION, connect, initialize_database, initialize_database_with_health
from utils.shipment_repository import (
    ShipmentError, blank_shipment, calculate, copy_shipment, get_shipment,
    list_shipments, printable_shipment, save_shipment, void_shipment,
    list_shipment_recipes, recent_shipment_price, update_shipment_signed_returned,
)


@pytest.fixture
def config(tmp_path):
    path = tmp_path / 'shipments.db'
    initialize_database(path)
    config = DatabaseConfig(backend='sqlite', path=path)
    create_customer(config, CustomerInput('C01', '範例客戶'))
    return config


def document():
    result = blank_shipment()
    result.update(customer_id='C01', customer_name='範例客戶', recipient_id='R01', recipient_name='收貨方',
                  shipment_date='2026-10-01', account_date='2026-10-01')
    result['items'] = [dict(code='69570M', name='藍', quantity='50', unit='KG', price='260', order_number='O1', notes=''),
                       dict(code='69960M', name='白', quantity='100', unit='KG', price='241', order_number='O1', notes='')]
    return result


def test_signed_return_preserves_legacy_notes_print_and_document_identity(config):
    source = document()
    source["items"][1]["notes"] = "V"
    saved = save_shipment(config, source)
    shipment_id = saved["id"]
    with connect(config.path) as conn:
        conn.execute("UPDATE shipment_orders SET payload_json=json_remove(payload_json,'$.signed_returned') WHERE id=?",
                     (shipment_id,))

    legacy = get_shipment(config, shipment_id)
    assert legacy["signed_returned"]
    assert [row["id"] for row in list_shipments(config, summary=True, signed_returned=True)] == [shipment_id]
    assert not list_shipments(config, signed_returned=False)
    assert not save_shipment(config, copy_shipment(legacy))["signed_returned"]

    version = update_shipment_signed_returned(config, shipment_id, legacy["version"], False)
    with pytest.raises(ShipmentError, match="其他人修改"):
        update_shipment_signed_returned(config, shipment_id, legacy["version"], True)
    unsigned = get_shipment(config, shipment_id)
    assert unsigned["version"] == version
    assert not unsigned["signed_returned"]
    assert unsigned["items"] == legacy["items"]
    assert printable_shipment(unsigned) == printable_shipment(legacy)
    saved = save_shipment(config, dict(unsigned, notes="已確認"))
    assert not saved["signed_returned"]
    assert not list_shipments(config, signed_returned=True)

    void_shipment(config, shipment_id, saved["version"], "測試")
    voided = get_shipment(config, shipment_id)
    with pytest.raises(ShipmentError, match="作廢"):
        update_shipment_signed_returned(config, shipment_id, voided["version"], True)


def test_resave_fills_new_customer_contacts_and_respects_explicit_blanks(config):
    original = save_shipment(config, document())
    update_customer(config, CustomerInput(
        "C01", "範例客戶", address="客戶地址", contact="新聯絡人", phone="02-12345678",
    ))
    edited = dict(original, _cleared_contacts={"phone": True})
    saved = save_shipment(config, edited, fill_missing_contacts=("address", "contact", "phone"))
    assert saved["address"] == ""  # The document has a separate recipient.
    assert saved["contact"] == "新聯絡人" and saved["phone"] == ""
    assert get_shipment(config, saved["id"])["_cleared_contacts"] == {"phone": True}


def test_compact_price_history_preserves_prices_defaults_and_old_names(config):
    from utils.shipment_repository import shipment_price_history
    from utils.shipment_catalog import matching_products, recent_item_defaults
    from utils.database import connect_from_config
    # Repeated transactions, changing names, units and tax bases must retain
    # identical automatic prices/defaults and historical name matching.
    saved = []
    for index, mode in enumerate(("外加", "免稅", "零稅率", "內含", "外加", "外加")):
        doc = document()
        doc.update(number_mode="manual", shipment_number=f"H{index}", tax_mode=mode,
                   shipment_date=f"2026-10-{index + 1:02}")
        doc['items'] = [dict(doc['items'][0], code=code, unit=unit, name=name,
                             tax_exempt=exempt, price=str(index * 100 + line))
                        for line, (code, unit, name, exempt) in enumerate([
                            ('69570M', 'KG', '舊藍' if index < 2 else '新藍', False),
                            ('69570M', '包', '藍包', False),
                            ('69960M', 'KG', '白', True),
                            ('69570M', 'KG', '新藍', False)] * 10)]
        saved.append(save_shipment(config, doc))
    void_shipment(config, saved[-1]['id'], saved[-1]['version'], 'test')
    for cutoff, exclude in [('2026-10-31', ''), ('2026-10-04', saved[3]['id']), ('2026-09-30', '')]:
        with connect_from_config(config) as conn:
            full = [dict(row) for row in conn.execute(
                "SELECT json_extract(i.payload_json,'$.code') AS code,"
                "json_extract(i.payload_json,'$.unit') AS unit,json_extract(i.payload_json,'$.price') AS price,"
                "json_extract(i.payload_json,'$.name') AS name,COALESCE(json_extract(i.payload_json,'$.tax_exempt'),0) AS tax_exempt,"
                "CASE WHEN json_extract(i.payload_json,'$.tax_exempt')=1 THEN '免稅' ELSE json_extract(s.payload_json,'$.tax_mode') END AS tax_mode,"
                "s.shipment_number,s.shipment_date FROM shipment_orders s JOIN shipment_order_items i ON i.shipment_id=s.id "
                "WHERE s.status='draft' AND s.customer_id=? AND s.id<>? AND s.shipment_date<=? "
                "ORDER BY s.shipment_date DESC,s.updated_at DESC,s.created_at DESC,s.shipment_number DESC,i.line_number DESC",
                ('C01', exclude, cutoff)).fetchall()]
        compact = shipment_price_history(config, 'C01', cutoff, exclude)
        assert len(compact) <= len(full)
        if full:
            assert len(compact) < len(full) / 5
        for code in ('69570M', '69960M'):
            assert recent_item_defaults(compact, code) == recent_item_defaults(full, code)
            for unit in ('KG', '包', 'L'):
                for mode in ('外加', '免稅', '零稅率', '內含'):
                    args = dict(shipment_date=cutoff, tax_mode=mode, exclude_id=exclude)
                    assert recent_shipment_price(config, 'C01', code, unit, history=compact, **args) == recent_shipment_price(
                        config, 'C01', code, unit, history=full, **args)
        choices = {'69570M': {'name': '新藍'}, '69960M': {'name': '白'}}
        for name in ('舊藍', '新藍', '藍包', '白'):
            assert matching_products(choices, name, by_name=True, history=compact) == matching_products(
                choices, name, by_name=True, history=full)
    assert shipment_price_history(config, 'C02', '2026-10-31') == []


@pytest.mark.parametrize("item_count", [1, 25, 201, 401])
def test_save_batches_items_and_returns_committed_snapshot_without_reread(config, monkeypatch, item_count):
    from utils import shipment_repository as repo
    original = repo.connect_from_config
    connections, inserts = [], []
    @contextmanager
    def spy(config):
        connections.append(1)
        with original(config) as conn:
            class Spy:
                def execute(self, sql, args=()):
                    if sql.startswith("INSERT INTO shipment_order_items"):
                        inserts.append(len(args))
                    return conn.execute(sql, args)
            yield Spy()
    monkeypatch.setattr(repo, "connect_from_config", spy)
    doc = document()
    doc.update(number_mode="manual", shipment_number="BATCH")
    doc["items"] = [dict(doc["items"][0], code=f"P{i:04}") for i in range(item_count)]
    for version in (1, 2):
        connections.clear()
        inserts.clear()
        saved = repo.save_shipment(config, doc)
        assert len(connections) == 1
        assert len(inserts) == (item_count + 199) // 200 and max(inserts) <= 600
        assert saved["version"] == version
        assert [r["code"] for r in saved["items"]] == [r["code"] for r in doc["items"]]
        assert repo.get_shipment(config, saved["id"]) == saved
        doc = deepcopy(saved)
        doc["notes"] = "Updated"
        doc["items"].reverse()
        doc["items"][0]["name"] = "Changed batch"


def test_batched_edit_rolls_back_every_item_and_version_on_invoice_conflict(config):
    first = document()
    first["invoice"].update(number="INV-FIRST", date="2026-10-01")
    saved = save_shipment(config, first)
    second = document()
    second["invoice"].update(number="INV-SECOND", date="2026-10-01")
    save_shipment(config, second)
    edit = deepcopy(saved)
    edit["items"] = [dict(edit["items"][0], code=f"NEW{i}") for i in range(201)]
    edit["invoice"]["number"] = "INV-SECOND"
    with pytest.raises(ShipmentError, match="發票編號"):
        save_shipment(config, edit)
    assert get_shipment(config, saved["id"]) == saved


def test_save_does_not_return_success_when_commit_fails(config, monkeypatch):
    from utils import shipment_repository as repo
    original = repo.connect_from_config
    @contextmanager
    def fail_at_commit(config):
        with original(config) as conn:
            yield conn
            raise RuntimeError("commit failed")
    monkeypatch.setattr(repo, "connect_from_config", fail_at_commit)
    with pytest.raises(RuntimeError, match="commit failed"):
        repo.save_shipment(config, document())
    monkeypatch.setattr(repo, "connect_from_config", original)
    assert list_shipments(config) == []


@pytest.mark.parametrize("query", ["", "69570", "C01", "範例"])
def test_summary_search_preserves_matches_without_shipping_full_payload(config, query):
    doc = document()
    doc["notes"] = "Long shipment notes " * 100
    saved = save_shipment(config, doc)
    full = list_shipments(config, query=query)
    summary = list_shipments(config, query=query, summary=True)
    assert len(full) == len(summary) == 1 and summary[0]["id"] == saved["id"]
    assert "payload_json" not in summary[0]
    assert summary == [{key: row[key] for key in summary[0]} for row in full]


def test_customer_purchase_history_dates_units_customer_and_voids(config):
    from utils.shipment_repository import customer_purchase_history
    first = save_shipment(config, document())
    later = document()
    later["shipment_date"] = "2026-10-03"
    later["items"][0].update(name="外部品名", unit="桶", quantity="2", price="300.5", tax_exempt=True)
    second = save_shipment(config, later)
    doomed = save_shipment(config, later)
    void_shipment(config, doomed["id"], doomed["version"], "test")
    create_customer(config, CustomerInput("OTHER", "Other customer"))
    other = document()
    other.update(customer_id="OTHER", customer_name="Other customer")
    save_shipment(config, other)
    rows = customer_purchase_history(config, "C01", " 69570m ")
    assert len(rows) == 2
    assert [r["shipment_number"] for r in rows] == [second["shipment_number"], first["shipment_number"]]
    assert rows[0]["unit"] == "桶" and rows[0]["name"] == "外部品名"
    assert rows[0]["price"] == "300.5" and rows[0]["amount"] == "601"
    assert rows[0]["tax_mode"] == "免稅" and rows[0]["order_number"] == "O1"
    assert rows[1]["shipment_date"] == "2026-10-01"
    assert len(customer_purchase_history(config, "C01")) == 4
    assert customer_purchase_history(config, "C01", "69570") == []
    assert customer_purchase_history(config, "") == []
    assert customer_purchase_history(config, "C01", "' OR 1=1 --") == []


def test_document_header_items_and_invoice_use_one_read(config, monkeypatch):
    from contextlib import contextmanager
    from utils import shipment_repository as repo
    doc = document()
    doc["invoice"].update(number="AB12345678", date="2026-10-01")
    saved = save_shipment(config, doc)
    original = repo.connect_from_config
    calls = []
    @contextmanager
    def spy(config):
        with original(config) as connection:
            class Spy:
                def execute(self, sql, args=()):
                    calls.append(sql)
                    return connection.execute(sql, args)
            yield Spy()
    monkeypatch.setattr(repo, "connect_from_config", spy)
    result = get_shipment(config, saved["id"])
    assert len(calls) == 1
    assert [r["code"] for r in result["items"]] == ["69570M", "69960M"]
    assert result["invoice"]["number"] == "AB12345678"
    assert "item_payload" not in result and "invoice_payload" not in result
    with pytest.raises(ShipmentError, match="不存在"):
        get_shipment(config, "missing")


def test_customer_recipe_unit_price_history(config):
    from utils.recipe_repository import create_recipe
    create_recipe(config, {"配方編號": "69570M", "顏色": "藍", "客戶編號": "C01"})
    create_recipe(config, {"配方編號": "OTHER", "顏色": "白", "客戶編號": "C02"})
    assert [row['recipe_id'] for row in list_shipment_recipes(config, 'C01')] == ['69570M']
    first = save_shipment(config, document())
    args = dict(shipment_date='2026-10-07', tax_mode='外加')
    assert recent_shipment_price(config, 'C01', '69570m', 'kg', **args)['price'] == '260'
    assert recent_shipment_price(config, 'C02', '69570M', 'KG', **args) is None
    assert recent_shipment_price(config, 'C01', '69570M', '包', **args) is None
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', shipment_date='2026-09-30', tax_mode='外加') is None
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', shipment_date='2026-10-07', tax_mode='內含') is None
    second_doc = document()
    second_doc['shipment_date'] = '2026-10-02'
    second_doc['items'][0]['price'] = '0'
    second = save_shipment(config, second_doc)
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', **args)['price'] == '0'
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', exclude_id=second['id'], **args)['price'] == '260'
    void_shipment(config, second['id'], second['version'], 'test')
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', **args)['shipment_number'] == first['shipment_number']


@pytest.mark.parametrize("saved_mode", ["外加", "免稅", "零稅率", "內含"])
@pytest.mark.parametrize("new_mode", ["外加", "免稅", "零稅率", "內含"])
def test_history_price_respects_tax_price_basis(config, saved_mode, new_mode):
    original = document()
    original.update(tax_mode=saved_mode, tax_rate="0" if saved_mode in ("免稅", "零稅率") else "5")
    save_shipment(config, original)
    history = recent_shipment_price(config, "C01", "69570M", "KG",
                                    shipment_date="2026-10-01", tax_mode=new_mode)
    compatible = (saved_mode == "內含") == (new_mode == "內含")
    assert bool(history) == compatible
    if compatible:
        assert history["price"] == "260"


def test_reference_totals_and_half_up():
    d = document()
    assert calculate(d['items'], '外加', '5')['total_amount'] == '38955'
    assert calculate([dict(quantity='1', price='0.5')], '外加', '0')['net_amount'] == '1'
    assert calculate([dict(quantity='1', price='105')], '內含', '5')['tax_amount'] == '5'
    for mode in ('免稅', '零稅率'):
        assert calculate(d['items'], mode, '5')['tax_amount'] == '0'


@pytest.mark.parametrize('mode,expected', [('外加', ('200', '5', '205')), ('內含', ('195', '5', '200')), ('免稅', ('200', '0', '200'))])
def test_mixed_line_exemption(mode, expected):
    items = [dict(quantity='1', price='100'), dict(quantity='1', price='100', tax_exempt=True)]
    totals = calculate(items, mode, '5')
    assert tuple(totals[key] for key in ('net_amount', 'tax_amount', 'total_amount')) == expected


def test_line_exemption_roundtrip_history_and_copy(config):
    from utils.shipment_repository import shipment_price_history
    d = document()
    d['items'][0]['tax_exempt'] = True
    saved = save_shipment(config, d)
    assert saved['tax_amount'] == '1205'
    assert get_shipment(config, saved['id'])['items'][0]['tax_exempt'] is True
    assert copy_shipment(saved)['items'][0]['tax_exempt'] is True
    history = shipment_price_history(config, 'C01', '2026-10-01')
    row = next(row for row in history if row['code'] == '69570M')
    assert row['tax_mode'] == '免稅' and row['tax_exempt'] == 1
    assert recent_shipment_price(config, 'C01', '69570M', 'KG', shipment_date='2026-10-01', tax_mode='免稅')['price'] == '260'


def test_invalid_line_exemption_is_rejected():
    with pytest.raises(ShipmentError, match='免稅'):
        calculate([dict(quantity='1', price='10', tax_exempt='false')], '外加', '5')


@pytest.mark.parametrize('orientation,dimensions', [('portrait', 'width:148mm;height:210mm'), ('landscape', 'width:210mm;height:148mm')])
def test_print_orientation_and_shared_address_invoice_row(config, orientation, dimensions):
    d = document()
    d['invoice'].update(number='AB123', date='2026-10-01')
    html = printable_shipment(save_shipment(config, d), orientation=orientation)
    assert f'size:A5 {orientation}' in html and dimensions in html
    assert 'font-size:20pt' in html
    assert '<div class="delivery-row"><div>送貨地址：' in html
    assert '</div><div class="invoice-number">發票號碼：AB123</div></div>' in html


@pytest.mark.parametrize('quantity,price,rate', [('0', '1', '5'), ('NaN', '1', '5'),
                        ('1', '-1', '5'), ('1', '1', '101'), ('1.0001', '1', '5')])
def test_reject_invalid_numbers(quantity, price, rate):
    with pytest.raises(ShipmentError):
        calculate([dict(quantity=quantity, price=price)], '外加', rate)


def test_roundtrip_filter_copy_and_historical_snapshot(config):
    d = document()
    d['shipment_number'] = '025619'
    d['number_mode'] = 'manual'
    saved = save_shipment(config, d)
    assert saved['shipment_number'] == '025619'
    assert saved['items'][0]['amount'] == '13000'
    assert 'source_reference' not in saved['items'][0]
    update_customer(config, CustomerInput('C01', '新名稱'))
    assert get_shipment(config, saved['id'])['customer_name'] == '範例客戶'
    assert len(list_shipments(config, query='69570M')) == 1
    assert not list_shipments(config, start='2026-10-02')
    copied = copy_shipment(saved)
    assert 'id' not in copied and copied['shipment_number'] == ''
    assert copied['invoice']['number'] == ''


def test_optimistic_conflict_does_not_replace_items(config):
    saved = save_shipment(config, document())
    stale = deepcopy(saved)
    saved['items'][0]['quantity'] = '60'
    updated = save_shipment(config, saved)
    with pytest.raises(ShipmentError, match='其他人修改'):
        save_shipment(config, stale)
    assert get_shipment(config, updated['id'])['items'][0]['quantity'] == '60'


def test_invoice_conflict_rolls_back_entire_update(config):
    first = document()
    first['invoice'].update(number='AB12345678', date='2026-10-01', amount='38955')
    save_shipment(config, first)
    second = save_shipment(config, document())
    second['items'][0]['quantity'] = '99'
    second['invoice'].update(number='AB12345678', date='2026-10-01')
    with pytest.raises(ShipmentError, match='其他出貨單'):
        save_shipment(config, second)
    actual = get_shipment(config, second['id'])
    assert actual['version'] == 1
    assert actual['items'][0]['quantity'] == '50'
    assert actual['invoice']['number'] == ''


def test_invoice_and_blank_invoice_amount(config):
    d = document()
    d['invoice']['number'] = 'AB12345678'
    with pytest.raises(ShipmentError, match='發票日期'):
        save_shipment(config, d)
    d['invoice'].update(date='2026-10-01', method='紙本', type='三聯式', amount='0')
    saved = save_shipment(config, d)
    assert saved['invoice']['amount'] == '0'
    assert saved['invoice']['method'] == '紙本'


def test_void_preserves_history_and_blocks_update(config):
    saved = save_shipment(config, document())
    with pytest.raises(ShipmentError, match='原因'):
        void_shipment(config, saved['id'], 1, '')
    void_shipment(config, saved['id'], 1, '誤建')
    assert not list_shipments(config)
    assert len(list_shipments(config, include_void=True)) == 1
    with pytest.raises(ShipmentError, match='已作廢'):
        save_shipment(config, saved)
    assert get_shipment(config, saved['id'])['items']


def test_upgrade_preserves_existing_data(config):
    with connect(config.path) as conn:
        for table in ('shipment_invoices', 'shipment_order_items', 'shipment_orders', 'shipment_number_sequences'):
            conn.execute(f'DROP TABLE {table}')
        conn.execute('DELETE FROM schema_migrations WHERE version=25')
        conn.execute("INSERT OR IGNORE INTO schema_migrations VALUES (22,'2026-10-01')")
    _, health = initialize_database_with_health(config)
    assert health.schema_version == SCHEMA_VERSION
    assert health.schema_compatible
    with connect(config.path) as conn:
        assert conn.execute("SELECT name FROM customers WHERE customer_id='C01'").fetchone()[0] == '範例客戶'


def test_print_escapes_user_text(config):
    d = document()
    d['notes'] = '<script>alert(1)</script>'
    html = printable_shipment(save_shipment(config, d))
    assert '<script>' not in html
    assert '&lt;script&gt;' in html
    assert '依據單號' not in html


def test_date_sequences_and_manual_numbers(config):
    d = document()
    d['shipment_date'] = '2026-10-07'
    first = save_shipment(config, d)
    assert first['shipment_number'] == '2610070001'
    assert save_shipment(config, d)['shipment_number'] == '2610070002'
    d.update(number_mode='manual', shipment_number='2610070009')
    save_shipment(config, d)
    d.update(number_mode='date', shipment_number='')
    assert save_shipment(config, d)['shipment_number'] == '2610070010'
    assert save_shipment(config, first)['shipment_number'] == '2610070001'
    first['number_mode'] = 'manual'
    first['shipment_number'] = '000123'
    first['version'] = 2
    assert save_shipment(config, first)['shipment_number'] == '000123'
    d['shipment_date'] = '2026-10-08'
    assert save_shipment(config, d)['shipment_number'] == '2610080001'


def test_manual_duplicate_and_empty_number(config):
    d = document()
    d.update(number_mode='manual', shipment_number='')
    with pytest.raises(ShipmentError, match='輸入出貨單號'):
        save_shipment(config, d)
    d['shipment_number'] = '000012'
    save_shipment(config, d)
    with pytest.raises(ShipmentError, match='已存在'):
        save_shipment(config, d)


def test_automatic_number_reservation_rolls_back(config):
    d = document()
    d['invoice'].update(number='X1', date='2026-10-01')
    save_shipment(config, d)
    with pytest.raises(ShipmentError):
        save_shipment(config, d)
    d['invoice']['number'] = ''
    assert save_shipment(config, d)['shipment_number'] == '2610010002'


def test_a5_price_free_print_and_pagination(config):
    d = document()
    d['items'][0]['price'] = '9876543'
    d['items'] *= 12
    saved = save_shipment(config, d)
    html = printable_shipment(saved, show_prices=False)
    assert 'size:A5 landscape' in html
    assert '佳咊實業有限公司' in html
    assert '單價' in html and '<span>合計' not in html and '<span>稅額' not in html
    assert '<td class="price"></td>' in html and '<td class="amount"></td>' in html
    assert '9876543' not in html
    assert saved['total_amount'] not in html
    assert html.count('class="sheet"') == 4
    assert html.count('69570M') == 12
    assert '簽收' in html and '採購單號' in html


def test_print_black_font_fixed_columns_and_grouped_amounts(config):
    d = document()
    d['items'] = [dict(code='0863A', name='珍珠灰黑(115/07/02 220/包)', quantity='80',
                       unit='包', price='220', order_number='CD2026100504', notes='')]
    d['notes'] = '一\n二\n三\n四'
    html = printable_shipment(save_shipment(config, d))
    assert '佳咊實業有限公司' in html and '佳味' not in html
    assert 'body {margin:0;background:#e5e7eb;color:#000;font-family:"Microsoft JhengHei"' in html
    assert 'header h1,header h2 {font-family:"DFKai-SB","BiauKai","KaiTi",serif;}' in html
    assert 'font-size:13pt' in html and '<colgroup>' in html
    assert '17,600' in html and '18,480' in html
    assert html.count('class="sheet"') == 2
    assert '珍珠灰黑(115/07/02 220/包)' in html




@pytest.mark.parametrize("change, expected_calls", [("header", 2), ("item", 4), ("invoice", 3)])
def test_edit_save_only_writes_changed_sections(config, monkeypatch, change, expected_calls):
    from utils import shipment_repository as repo
    doc = document()
    doc["invoice"].update(number="INV-SPEED", date="2026-10-01")
    saved = save_shipment(config, doc)
    edit = deepcopy(saved)
    if change == "header":
        edit["notes"] = "New note"
    elif change == "item":
        edit["items"][0]["quantity"] = "51"
    else:
        edit["invoice"]["method"] = "月結開立"
    original = repo.connect_from_config
    statements = []
    @contextmanager
    def counted(config):
        with original(config) as conn:
            class Spy:
                def execute(self, sql, args=()):
                    statements.append(sql)
                    return conn.execute(sql, args)
            yield Spy()
    monkeypatch.setattr(repo, "connect_from_config", counted)
    updated = repo.save_shipment(config, edit)
    assert len(statements) == expected_calls
    monkeypatch.setattr(repo, "connect_from_config", original)
    assert updated == get_shipment(config, saved["id"])
    assert updated["version"] == saved["version"] + 1
    assert updated["notes"] == edit["notes"]
    assert updated["items"][0]["quantity"] == edit["items"][0]["quantity"]
    assert updated["invoice"]["method"] == edit["invoice"]["method"]


def test_blank_price_is_not_a_zero_price_or_a_source_for_later_orders(config):
    from utils.product_transaction_report import product_price_changes, product_transactions
    from utils.shipment_repository import printable_shipment, recent_shipment_price, shipment_price_history

    document = blank_shipment()
    document.update(customer_id='C01', customer_name='範例客戶', shipment_date='2026-10-01')
    document['items'] = [dict(code='P1', name='Blue', unit='KG', quantity='2', price='0')]
    save_shipment(config, document)

    document.update(shipment_date='2026-10-02')
    document['items'][0]['price'] = ''
    document['items'].append(dict(code='P2', name='White', unit='KG', quantity='2', price='15'))
    saved = save_shipment(config, document)

    assert saved['items'][0]['price'] == saved['items'][0]['amount'] == ''
    assert saved['items'][1]['amount'] == '30'
    assert saved['total_amount'] == '32'
    assert 'Blue' in printable_shipment(saved)
    args = dict(shipment_date='2026-10-03', tax_mode='外加')
    history = shipment_price_history(config, 'C01', args['shipment_date'])
    assert recent_shipment_price(config, 'C01', 'P1', 'KG', **args)['price'] == '0'
    assert recent_shipment_price(config, 'C01', 'P1', 'KG', history=history, **args)['price'] == '0'
    rows = product_transactions(config, 'P1')
    assert len(rows) == 2
    assert [row['price'] for row in product_price_changes(rows)] == ['0']

