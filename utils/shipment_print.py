"""A5 landscape shipment printout, with amounts omitted at the source when requested."""

from html import escape
from decimal import Decimal
from unicodedata import east_asian_width
from .shipment_codes import printed_code
from .print_stock import stock_sheet, stock_style

COMPANY = {"name": "佳咊實業有限公司", "address": "台南市永康區中正南路309號",
           "phone": "06-2536526", "fax": "06-2537869"}


def purchase_order_text(value):
    return ' '.join(str(value or '').splitlines())


PURCHASE_ORDER_FIT = '''<script id="purchase-order-fit">
function fitPurchaseOrders(){
document.querySelectorAll('.sheet').forEach(sheet=>{
const stock=sheet.closest('.stock-page'),oldSheet=sheet.style.display,oldStock=stock?stock.style.display:'';
sheet.style.display='block';if(stock)stock.style.display='block';
sheet.querySelectorAll('[data-purchase-order]').forEach(span=>{
const cell=span.parentElement,style=getComputedStyle(cell);
const available=cell.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)-1;
span.style.fontSize='';const base=parseFloat(getComputedStyle(span).fontSize),width=span.scrollWidth;
if(available>0&&width>available)span.style.fontSize=(base*available/width)+'px';
});
sheet.style.display=oldSheet;if(stock)stock.style.display=oldStock;
});}
addEventListener('resize',fitPurchaseOrders);addEventListener('beforeprint',fitPurchaseOrders);
if(document.fonts)document.fonts.ready.then(fitPurchaseOrders);fitPurchaseOrders();
</script>'''


def _wrap(value, width):
    lines, line, used = [], '', 0
    for char in str(value if value is not None else ''):
        size = 2 if east_asian_width(char) in ('W', 'F') else 1
        if char == '\n' or (line and used + size > width):
            lines.append(line)
            line, used = '', 0
        if char != '\n':
            line += char
            used += size
    return lines + [line]


def _text(value):
    return escape(str(value if value is not None else ''))


def display_price(value):
    if value is None or value == '':
        return ''
    text = format(Decimal(str(value)), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def display_amount(value):
    return '' if value is None or value == '' else f'{int(value):,}'


def render_shipment_print(document, *, show_prices=True, orientation="landscape", feed_rotation=0, hole_margin=0, paper_stock="standard", output_mode="print"):
    if output_mode not in ("print", "pdf"):
        raise ValueError("Invalid output mode")
    if paper_stock not in ("standard", "triplicate", "a4_driver"):
        raise ValueError("Invalid paper stock")
    if paper_stock in ("triplicate", "a4_driver"):
        orientation = "landscape"
    if paper_stock == "a4_driver":
        feed_rotation = 0
    if orientation not in ("landscape", "portrait"):
        raise ValueError("Invalid print orientation")
    if feed_rotation not in (0, 90) or not 0 <= hole_margin <= 25:
        raise ValueError("Invalid feed settings")
    portrait = orientation == "portrait"
    capacity = (12 if portrait else 6) if feed_rotation and hole_margin else (14 if portrait else 7)
    fields = [('code', '貨品編號', 16), ('name', '品名', 38), ('quantity', '數量', 10), ('unit', '單位', 6)]
    fields.extend([('price', '單價', 12), ('amount', '金額', 14)])
    fields.append(('order_number', '採購單號', 20))
    if portrait:
        fields = [(key, label, max(6, int(width * .67))) for key, label, width in fields]
    pages, page_rows, used = [], [], 0
    for item in document['items']:
        cells = [_wrap('' if not show_prices and key in ('price', 'amount') else display_price(item[key]) if key in ('price', 'quantity') else
                       display_amount(item[key]) if key == 'amount' else printed_code(item) if key == 'code' else item.get(key, ''), width) for key, _, width in fields]
        cells[-1] = [purchase_order_text(item.get('order_number', ''))]
        name_lines = len(cells[1])
        if item.get('notes'):
            cells[1].extend(_wrap(item['notes'], fields[1][2]))
        height = max(map(len, cells))
        offset = 0
        while offset < height:
            if used == capacity:
                pages.append(page_rows)
                page_rows, used = [], 0
            take = min(height - offset, capacity - used)
            page_rows.append(([cell[offset:offset + take] for cell in cells], max(0, name_lines - offset)))
            used += take
            offset += take
    if page_rows or not pages:
        pages.append(page_rows)
    notes = _wrap(document.get('notes', ''), 40 if portrait else 65)
    note_pages = [notes[index:index + 3] for index in range(0, len(notes), 3)]
    while len(pages) < len(note_pages):
        pages.append([])
    def render_cell(key, cell, remaining_names):
        if key == 'order_number':
            return f'<span data-purchase-order>{_text(cell[0]) if cell else ""}</span>'
        return '<br>'.join(
            f'<span data-shipment-name>{_text(line)}</span>'
            if key == 'name' and i < remaining_names else _text(line)
            for i, line in enumerate(cell)
        )

    output = []
    for page_index, rows in enumerate(pages):
        invoice = document.get('invoice', {})
        table_rows = ''.join('<tr>' + ''.join(f'<td class="{key}">' +
                            render_cell(key, cell, remaining_names) +
                            '</td>' for (key, _, _), cell in zip(fields, row)) + '</tr>' for row, remaining_names in rows)
        headings = ''.join(f'<th class="{key}">{label}</th>' for key, label, _ in fields)
        widths = (13, 32, 7, 6, 10, 12, 20)
        if portrait:
            widths = (16, 29, 9, 8, 10, 14, 14)
        columns = ''.join(f'<col style="width:{width}%">' for width in widths)
        total = ''
        if show_prices and page_index == len(pages) - 1:
            total = '<div class="totals">' + ''.join(f'<div><span>{label}：</span><span>{int(document[key]):,}</span></div>' for label, key in
                    (('合計', 'net_amount'), ('稅額', 'tax_amount'), ('總計', 'total_amount'))) + '</div>'
        footer_note = '<br>'.join(_text(line) for line in (note_pages[page_index] if page_index < len(note_pages) else []))
        output.append(f'''<section class="sheet" aria-label="出貨單第 {page_index + 1} 頁">
<header><div><h1>{_text(COMPANY['name'])}</h1><div class="company-address">{_text(COMPANY['address'])}</div><div class="company-contact">Tel：{_text(COMPANY['phone'])}　Fax：{_text(COMPANY['fax'])}</div></div><h2><span>出</span><span>貨</span><span>單</span></h2></header>
<div class="metadata"><div>
<div>客戶名稱：{_text(document['customer_id'])}　{_text(document['customer_name'])}</div>
<div class="pair"><span>聯絡人：{_text(document.get('contact', ''))}</span><span>統一編號：{_text(document.get('tax_id', ''))}</span></div>
<div class="pair"><span>聯絡電話：{_text(document.get('phone', ''))}</span><span>傳真號碼：{_text(document.get('fax', ''))}</span></div>
</div><div><div>頁　次：{page_index + 1} / {len(pages)}</div><div>貨單日期：{_text(document['shipment_date'].replace('-', '/'))}</div><div>貨單編號：{_text(document['shipment_number'])}</div></div></div>
<div class="delivery-row"><div>送貨地址：{_text(document.get('address', ''))}</div><div class="invoice-number">發票號碼：{_text(invoice.get('number', ''))}</div></div>
<table><colgroup>{columns}</colgroup><thead><tr>{headings}</tr></thead><tbody>{table_rows}</tbody></table>
<div class="end-marker">--------------以下空白--------------</div>
<footer><div class="footer-top"><div class="notes"><span class="notes-label">備註：</span><span class="notes-content">{footer_note}</span></div>{total}</div><div class="signatures"><span>審核：</span><span>經辦：</span><strong>簽收：</strong></div></footer>
</section>''')
    if paper_stock in ("triplicate", "a4_driver"):
        output = [stock_sheet(sheet) for sheet in output]
    html = '''<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>出貨單</title>
<style>
@page {size:A5 landscape;margin:0;}
* {box-sizing:border-box;}
body {margin:0;background:#e5e7eb;color:#000;font-family:"Microsoft JhengHei","Noto Sans CJK TC","PingFang TC",sans-serif;font-size:13pt;letter-spacing:0;}
.print-toolbar {padding:8px;font-family:sans-serif;}
.print-toolbar button {padding:6px 14px;}
.sheet {width:210mm;height:148mm;padding:9mm 10mm;background:#fff;position:relative;margin:10px auto;break-after:page;page-break-after:always;}
.sheet:last-child {break-after:auto;page-break-after:auto;}
header {display:grid;grid-template-columns:1fr 48mm;gap:4mm;min-height:18mm;line-height:5mm;}
header h1,header h2 {font-family:"DFKai-SB","BiauKai","KaiTi",serif;}
h1 {margin:0;font-size:21pt;font-weight:700;line-height:8mm;}
h2 {display:flex;justify-content:space-between;align-items:start;margin:3mm 2mm 0 0;font-size:20pt;font-weight:400;line-height:9mm;}
.company-address {font-size:9pt;font-family:"DFKai-SB","BiauKai","KaiTi",serif;}
.company-contact {font-size:11pt;}
.metadata {display:grid;grid-template-columns:1fr 56mm;gap:4mm;margin:2mm 0 .7mm;font-size:12pt;line-height:5.5mm;overflow-wrap:anywhere;}
.delivery-row {display:grid;grid-template-columns:1fr 56mm;gap:4mm;font-size:12pt;line-height:5.5mm;margin-bottom:2mm;overflow-wrap:anywhere;}
.pair {display:grid;grid-template-columns:1fr 1fr;gap:2mm;}
table {width:100%;border-collapse:collapse;table-layout:fixed;line-height:5.5mm;font-variant-numeric:tabular-nums;}
th {font-weight:400;text-align:left;border-top:.3mm solid #000;border-bottom:.3mm solid #000;}
th,td {padding:.3mm .7mm;vertical-align:top;overflow-wrap:anywhere;}
th {padding-top:.65mm;padding-bottom:.65mm;}
.quantity,.price,.amount {text-align:right;}.unit {text-align:center;}
.order_number {padding-left:4mm;}
[data-purchase-order] {display:inline-block;white-space:nowrap;overflow-wrap:normal;}
.end-marker {margin:0 .7mm;line-height:5.5mm;}
footer {position:absolute;bottom:6mm;left:10mm;right:10mm;border-top:.3mm solid #000;padding-top:1mm;}
.footer-top {display:grid;grid-template-columns:1fr 48mm;gap:4mm;min-height:19mm;line-height:5.5mm;}
.notes {display:grid;grid-template-columns:max-content minmax(0,1fr);align-items:start;overflow-wrap:anywhere;}.notes-label {white-space:nowrap;}.notes-content {min-width:0;}.totals>div {display:flex;justify-content:space-between;}
.signatures {display:grid;grid-template-columns:21% 25% 54%;padding:.5mm .7mm 0;line-height:6mm;}
.signatures strong {font-size:15pt;}
@media screen {.sheet{zoom:.86;}}
@media print {body{background:#fff;}.sheet{margin:0;zoom:1;}.print-toolbar{display:none;}}
</style></head><body><div class="print-toolbar"><button onclick="window.print()">列印 A5</button></div>''' + ''.join(output) + '</body></html>'
    if portrait:
        html = html.replace("size:A5 landscape", "size:A5 portrait").replace("width:210mm;height:148mm", "width:148mm;height:210mm")
        html = html.replace("font-size:13pt", "font-size:10pt").replace("1fr 48mm", "1fr 40mm").replace("1fr 56mm", "1fr 40mm")
        html = html.replace("</style>", "table,.metadata,.delivery-row,.footer-top{font-size:10pt;line-height:4.5mm}.metadata,.delivery-row{font-size:9pt}header{font-size:10pt}.company-contact{font-size:8pt}.pair{grid-template-columns:1fr;gap:0}th{white-space:nowrap}</style>")
    margin = max(10, hole_margin)
    if paper_stock in ("triplicate", "a4_driver"):
        rules = stock_style(feed_rotation, hole_margin, offset=-25 if paper_stock == "a4_driver" and output_mode == "print" else 0, a4_driver=paper_stock == "a4_driver")
        if paper_stock == "a4_driver":
            rules += ".stock-page>.sheet{width:222mm}"
            if output_mode == "pdf":
                rules += f".stock-page{{width:210mm}}.stock-page>.sheet{{transform:translate(5mm,0mm) rotate(0deg) scale({200 / 222:.9f})}}"
        html = html.replace("列印 A5", "列印三聯紙")
    elif feed_rotation:
        width, height = (210, 148) if portrait else (148, 210)
        html = html.replace(f"size:A5 {orientation}", f"size:A5 {'landscape' if portrait else 'portrait'}")
        html = html.replace('<section class="sheet"', '<div class="feed-page"><section class="sheet"').replace('</section>', '</section></div>')
        rules = f""".feed-page{{width:{width}mm;height:{height}mm;position:relative;margin:10px auto;overflow:hidden;break-after:page}}
.feed-page .sheet{{margin:0;zoom:1;transform-origin:0 0;transform:translateX({width}mm) rotate(90deg);padding-top:{margin}mm;padding-bottom:{margin}mm;}}
.feed-page footer{{bottom:{margin}mm;}}
@media print{{.feed-page{{margin:0;page-break-after:always}}.feed-page:last-child{{page-break-after:auto;break-after:auto}}}}"""
    else:
        rules = f".sheet{{padding-right:{margin}mm;padding-left:{margin}mm}}footer{{right:{margin}mm;left:{margin}mm}}"
    rules += "@media screen{.sheet,.feed-page{zoom:var(--shipment-preview-zoom,.86)}.feed-page .sheet{zoom:1}}"
    if output_mode == "pdf":
        html = html.replace("列印三聯紙", "另存 PDF").replace("列印 A5", "另存 PDF")
    fit_script = '''<script id="shipment-preview-fit">function fitShipment(){const paper=document.querySelector('.stock-page')||document.querySelector('.feed-page')||document.querySelector('.sheet');
const scale=Math.min(.86,Math.max(.2,(document.documentElement.clientWidth-16)/(paper?paper.offsetWidth:794)));
document.documentElement.style.setProperty('--shipment-preview-zoom',scale);}
function fitShipmentNames(){
    for(const name of document.querySelectorAll('[data-shipment-name]')){
        const cell=name.parentElement, style=getComputedStyle(cell);
        const available=cell.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
        name.style.fontSize='';
        name.style.whiteSpace='nowrap';
        const width=name.offsetWidth, base=parseFloat(getComputedStyle(name).fontSize);
        if(width<=available) continue;
        // Keep longer names readable by allowing natural wrapping below 80%.
        const ratio=(available-1)/width;
        if(ratio>=.80){
            name.style.fontSize=(base*ratio)+'px';
            if(name.offsetWidth<=available) continue;
        }
        name.style.fontSize='';
        name.style.whiteSpace='';
    }
}
addEventListener('resize',fitShipment);fitShipment();
for(const event of ['resize','beforeprint','afterprint']) addEventListener(event,fitShipmentNames);
if(document.fonts) document.fonts.ready.then(fitShipmentNames);
fitShipmentNames();</script>'''
    return html.replace("</style>", rules + "</style>").replace("</body>", PURCHASE_ORDER_FIT + fit_script + "</body>")

