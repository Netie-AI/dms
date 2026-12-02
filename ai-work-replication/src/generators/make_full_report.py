#!/usr/bin/env python3
"""Jian Hong's full report: Word (纪要/学习总结 style) + companion Excel, from one JSON spec.
Usage: python make_full_report.py spec.json OUT_BASENAME  ->  OUT_BASENAME.docx, OUT_BASENAME.xlsx"""
import json, sys
from docx import Document
from docx.shared import Pt, RGBColor, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import FormulaRule

YH = "Microsoft YaHei"; NAVY = "1F3864"; BLUE = "2E75B6"; GREY = "595959"; LIGHT = "EEF2F8"; CALL = "F7F9FC"

# ---------------- Word ----------------
def font(run, size=10.5, bold=False, color=None):
    run.font.name = YH; run.font.size = Pt(size); run.font.bold = bold
    run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), YH)
    if color: run.font.color.rgb = RGBColor.from_string(color)
    return run

def para(doc_or_cell, text="", size=10.5, bold=False, color=None, align=None, before=0, after=6):
    p = doc_or_cell.add_paragraph()
    p.paragraph_format.space_before = Pt(before); p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.line_spacing = 1.25
    if align: p.alignment = align
    if text: font(p.add_run(text), size, bold, color)
    return p

def shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr(); s = OxmlElement("w:shd")
    s.set(qn("w:val"), "clear"); s.set(qn("w:color"), "auto"); s.set(qn("w:fill"), fill); tcPr.append(s)

def cell_borders(cell, **sides):  # sides: top=(val,size,color)
    tcPr = cell._tc.get_or_add_tcPr(); b = OxmlElement("w:tcBorders")
    for side, (val, sz, color) in sides.items():
        e = OxmlElement(f"w:{side}"); e.set(qn("w:val"), val); e.set(qn("w:sz"), str(sz)); e.set(qn("w:color"), color); b.append(e)
    tcPr.append(b)

def cell_margin(cell, tb=80, lr=110):
    tcPr = cell._tc.get_or_add_tcPr(); m = OxmlElement("w:tcMar")
    for side, v in (("top", tb), ("bottom", tb), ("left", lr), ("right", lr)):
        e = OxmlElement(f"w:{side}"); e.set(qn("w:w"), str(v)); e.set(qn("w:type"), "dxa"); m.append(e)
    tcPr.append(m)

def repeat_header(row):
    trPr = row._tr.get_or_add_trPr(); e = OxmlElement("w:tblHeader"); e.set(qn("w:val"), "true"); trPr.append(e)

def set_widths(table, cms):  # Word reads cell widths, LibreOffice/WPS read tblGrid: set both
    table.autofit = False
    for gc, w in zip(table._tbl.tblGrid.findall(qn("w:gridCol")), cms): gc.set(qn("w:w"), str(int(w * 567)))
    for row in table.rows:
        for c, w in zip(row.cells, cms): c.width = Cm(w)

def fill_cell(cell, text, size=10, bold=False, color=None, align=None):
    cell.text = ""; p = cell.paragraphs[0]; p.paragraph_format.space_after = Pt(0); p.paragraph_format.line_spacing = 1.2
    if align: p.alignment = align
    lines = str(text).split("\n")
    for i, line in enumerate(lines):
        if i: p = cell.add_paragraph(); p.paragraph_format.space_after = Pt(0); p.paragraph_format.line_spacing = 1.2
        font(p.add_run(line), size, bold, color)

def grid_table(doc, headers, rows, widths):
    t = doc.add_table(rows=1, cols=len(headers)); t.style = "Table Grid"; t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for c, h in zip(t.rows[0].cells, headers):
        fill_cell(c, h, 10, True, "FFFFFF"); shade(c, NAVY); cell_margin(c)
    repeat_header(t.rows[0])
    for r in rows:
        row = t.add_row(); cs = OxmlElement("w:cantSplit"); row._tr.get_or_add_trPr().append(cs)
        cells = row.cells
        for c, v in zip(cells, r): fill_cell(c, v, 10); cell_margin(c)
    set_widths(t, widths); para(doc, after=4)
    return t

def stats(doc, items):
    t = doc.add_table(rows=1, cols=len(items)); t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for c, (num, label) in zip(t.rows[0].cells, items):
        shade(c, LIGHT); cell_margin(c, 160, 120)
        cell_borders(c, top=("nil", 0, "FFFFFF"), bottom=("nil", 0, "FFFFFF"), left=("single", 24, "FFFFFF"), right=("single", 24, "FFFFFF"))
        fill_cell(c, num, 18, True, NAVY, WD_ALIGN_PARAGRAPH.CENTER)
        p = c.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; font(p.add_run(label), 9, False, GREY)
    set_widths(t, [16.0 / len(items)] * len(items)); para(doc, after=4)

def callout(doc, label, text):
    t = doc.add_table(rows=1, cols=1); c = t.rows[0].cells[0]; shade(c, CALL); cell_margin(c, 120, 160)
    cell_borders(c, left=("single", 24, BLUE), top=("nil", 0, "FFFFFF"), bottom=("nil", 0, "FFFFFF"), right=("nil", 0, "FFFFFF"))
    c.text = ""; p = c.paragraphs[0]; p.paragraph_format.line_spacing = 1.25
    font(p.add_run(label + "："), 10, True, BLUE); font(p.add_run(text), 10)
    set_widths(t, [16.0]); para(doc, after=4)

def bullets(doc, items, leads=False):
    for it in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(4); p.paragraph_format.line_spacing = 1.25
        if leads: font(p.add_run(it[0]), 10.5, True); font(p.add_run(it[1]), 10.5)
        else: font(p.add_run(it), 10.5)

def build_docx(s, out):
    doc = Document(); sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(2.29); sec.left_margin = sec.right_margin = Cm(2.54)
    st = doc.styles["Normal"]; st.font.name = YH; st.font.size = Pt(10.5)
    st.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), YH)
    hp = sec.header.paragraphs[0]; hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT; font(hp.add_run(s["header"]), 8, False, "7F7F7F")
    fp = sec.footer.paragraphs[0]; fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = font(fp.add_run(), 9, False, GREY)
    for tag, txt in (("begin", None), (None, "PAGE"), ("end", None)):
        if tag: e = OxmlElement("w:fldChar"); e.set(qn("w:fldCharType"), tag)
        else: e = OxmlElement("w:instrText"); e.text = txt
        r._r.append(e)
    para(doc, s["title"], 22, True, NAVY, after=4)
    for m in s.get("meta", []): para(doc, m, 10, False, GREY, after=2)
    if s.get("intro"):
        para(doc, "写在前面", 12, True, BLUE, before=10, after=4)
        for t in s["intro"]: para(doc, t)
    if s.get("stats"): stats(doc, s["stats"])
    for b in s["blocks"]:
        k = b["type"]
        if k == "h1": para(doc, b["text"], 15, True, NAVY, before=18, after=8).paragraph_format.keep_with_next = True
        elif k == "h2": para(doc, b["text"], 12, True, BLUE, before=11, after=5).paragraph_format.keep_with_next = True
        elif k == "p": para(doc, b["text"])
        elif k == "note": para(doc, b["text"], 9, False, GREY)
        elif k == "bullets": bullets(doc, b["items"])
        elif k == "leads": bullets(doc, b["items"], leads=True)
        elif k == "table": grid_table(doc, b["headers"], b["rows"], b["widths"])
        elif k == "callout": callout(doc, b["label"], b["text"])
        elif k == "image":
            doc.add_picture(b["path"], width=Cm(b.get("width", 16))); doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            if b.get("caption"): para(doc, b["caption"], 9, False, GREY, align=WD_ALIGN_PARAGRAPH.CENTER)
        elif k == "pagebreak": doc.add_page_break()
    doc.save(out)

# ---------------- Excel ----------------
THIN = Side(style="thin", color="BFBFBF"); BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
def xf(size=10, bold=False, color=None): return Font(name=YH, size=size, bold=bold, color=color)
def xfill(c): return PatternFill("solid", fgColor=c)
WRAP = Alignment(wrap_text=True, vertical="top")

def build_xlsx(s, out):
    wb = openpyxl.Workbook(); ov = wb.active; ov.title = "概览"; ov.sheet_view.showGridLines = False
    o = s["overview"]
    for col, w in zip("ABCD", (24, 46, 14, 50)): ov.column_dimensions[col].width = w
    ov["A1"] = o["title"]; ov["A1"].font = xf(16, True, NAVY); r = 3
    for k, v in o["kv"]:
        ov.cell(r, 1, k).font = xf(12, True); c = ov.cell(r, 2, v); c.font = xf(12); c.alignment = WRAP
        ov.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4); r += 1
    def band(r, text):
        c = ov.cell(r, 1, text); c.font = xf(12, True, "FFFFFF")
        for col in range(1, 5): ov.cell(r, col).fill = xfill(NAVY)
        return r + 1
    def line(r, text):
        ov.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)
        c = ov.cell(r, 1, text); c.font = xf(12); c.alignment = WRAP
        ov.row_dimensions[r].height = max(20, 18 * (1 + len(text) // 60)); return r + 1
    r = band(r + 1, "一句话总结"); r = line(r, o["summary"])
    r = band(r + 1, "下一阶段")
    for n in o["next"]: r = line(r, "• " + n)
    for sh in s["sheets"]:
        ws = wb.create_sheet(sh["name"][:31]); hdr = sh["headers"]
        for i, (h, w) in enumerate(zip(hdr, sh["widths"]), 1):
            c = ws.cell(1, i, h); c.font = xf(10, True, "FFFFFF"); c.fill = xfill(NAVY); c.border = BOX
            c.alignment = Alignment(wrap_text=True, vertical="center"); ws.column_dimensions[c.column_letter].width = w
        for ri, row in enumerate(sh["rows"], 2):
            for ci, v in enumerate(row, 1):
                c = ws.cell(ri, ci, v); c.font = xf(10); c.alignment = WRAP; c.border = BOX
                if ri % 2 == 1: c.fill = xfill(LIGHT)
            longest = max(len(str(v)) / max(sh["widths"][ci] / 2.0, 1) for ci, v in enumerate(row))
            ws.row_dimensions[ri].height = max(18, 15 * (1 + int(longest)))
        ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
        if sh.get("status_col"):  # colour status words, like the email table
            col = sh["status_col"]; rng = f"{col}2:{col}{len(sh['rows']) + 1}"
            for words, bg, fg in ((("进行中", "待确认", "部分"), "FFEB9C", "9C5700"), (("未开始", "延期", "未通过"), "FFC7CE", "9C0006"), (("完成", "通过", "已落地"), "C6EFCE", "006100")):
                cond = "OR(" + ",".join(f'ISNUMBER(SEARCH("{w}",{col}2))' for w in words) + ")"
                ws.conditional_formatting.add(rng, FormulaRule(formula=[cond], fill=xfill(bg), font=Font(name=YH, bold=True, color=fg), stopIfTrue=True))
        if sh.get("days_left"):  # 剩余天数 = 截止 - 今天, blank when done or no date
            d, stc, out_col = sh["days_left"]
            for ri in range(2, len(sh["rows"]) + 2):
                ws[f"{out_col}{ri}"] = f'=IF(OR({stc}{ri}="完成",NOT(ISNUMBER({d}{ri}))),"",{d}{ri}-TODAY())'
    for ws in wb:  # print/PDF: one page wide, landscape for the wide sheets
        ws.page_setup.paperSize = 9; ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        if ws.title != "概览": ws.page_setup.orientation = "landscape"
    wb.save(out)

if __name__ == "__main__":
    spec = json.load(open(sys.argv[1], encoding="utf-8")); base = sys.argv[2]
    build_docx(spec["docx"], base + ".docx")
    if "xlsx" in spec: build_xlsx(spec["xlsx"], base + ".xlsx")
    print("ok", base)
