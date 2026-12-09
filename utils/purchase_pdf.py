"""Supplier-facing purchase-order PDF."""

from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .accounting_export import _company_pdf_font


def purchase_pdf(order, show_prices, *, stamp_png=None):
    output = BytesIO()
    ink = colors.HexColor("#17283A")
    muted = colors.HexColor("#47596B")
    blue = colors.HexColor("#EDF3F8")
    font = "PurchaseNotoSansTC"
    if font not in pdfmetrics.getRegisteredFontNames():
        font_path = Path(__file__).resolve().parents[1] / "assets/fonts/NotoSansTC-Regular.ttf"
        pdfmetrics.registerFont(TTFont(font, str(font_path)))
    normal = ParagraphStyle("purchase_body", fontName=font, fontSize=10, leading=15,
                            textColor=ink, wordWrap="CJK")
    right = ParagraphStyle("purchase_value", parent=normal, alignment=TA_RIGHT)
    company_style = ParagraphStyle("purchase_company", parent=normal, fontName=_company_pdf_font(),
                                   fontSize=13, leading=20)
    title_style = ParagraphStyle("purchase_title", parent=normal, fontSize=26, leading=38)

    def cell(value, style=normal):
        return Paragraph(escape(str(value)).replace("\n", "<br/>"), style)

    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=44, rightMargin=44,
                                 topMargin=45, bottomMargin=47, title=f"採購單 {order['number']}")
    header = [
        cell(order["company"], company_style),
        cell("採購單", title_style),
        Spacer(1, 12),
        cell(f"採購單號　{order['number']}"),
        cell(f"採購日期　{order['date']}"),
        cell(f"供應商　{order['supplier_name']}"),
    ]
    if stamp_png:
        stamp = Image(BytesIO(stamp_png), mask="auto", hAlign="RIGHT")
        scale = min(84 / stamp.imageWidth, 76 / stamp.imageHeight)
        stamp.drawWidth = stamp.imageWidth * scale
        stamp.drawHeight = stamp.imageHeight * scale
        header_table = Table([[header, [cell("確認章", right), Spacer(1, 4), stamp]]],
                             colWidths=[395, 100], hAlign="LEFT")
        header_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        story = [header_table]
    else:
        story = header
    story.append(Spacer(1, 20))
    headings = ["項次", "供應商料號", "品名及規格", "數量", "單位"]
    widths = [40, 108, 226, 72, 49]
    if show_prices:
        headings += ["單價", "金額"]
        widths = [37, 91, 142, 58, 35, 62, 70]
    data = [[cell(heading) for heading in headings]]
    totals = []
    for index, item in enumerate(order["items"], start=1):
        quantity = Decimal(item["quantity"])
        values = [cell(index), cell(item["supplier_code"]), cell(item["name"]),
                  cell(format(quantity.normalize(), "f"), right), cell(item["unit"])]
        if show_prices:
            price = item["price"]
            if price is None:
                values += [cell(""), cell("")]
            else:
                rate = Decimal(price)
                amount = (rate * quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                totals.append(amount)
                values += [cell(format(rate.normalize(), ",f"), right), cell(f"{amount:,.2f}", right)]
        data.append(values)

    table = LongTable(data, colWidths=widths, repeatRows=1, splitInRow=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), blue),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, muted),
        ("LINEBELOW", (0, 1), (-1, -1), 0.35, colors.HexColor("#CDD9E3")),
    ]))
    story.append(table)
    if show_prices and len(totals) == len(order["items"]):
        story += [Spacer(1, 9), cell(f"合計　{sum(totals):,.2f}", right)]
    if order["notes"]:
        story += [Spacer(1, 16), cell("備註"), cell(order["notes"])]

    def footer(canvas, doc):
        canvas.setFillColor(muted)
        canvas.setFont(font, 9)
        canvas.drawRightString(A4[0] - 44, 29, f"第 {doc.page} 頁")

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
