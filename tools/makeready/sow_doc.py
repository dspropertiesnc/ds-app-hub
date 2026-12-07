"""Scope of Work .docx: the D&S look (black and gold, serif headings).

Layout: header (kind, address, logo) -> gold rule -> info strip (inspector,
completed, generated) -> access / notes -> how to read it -> sections, each a
dark bar, then per room/trade an item table (check, task, [location], qty,
price) -> photos per section -> bid totals and contractor sign-off -> footer
with page numbers.
"""
import os
from docx import Document
from docx.shared import Pt, RGBColor, Inches, Emu
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

INK, GOLD, GOLD_DARK, SAND, LINE, MUTED = "1A1A1A", "A78147", "6B4F22", "F6F1E8", "E2D8C6", "6B6B6B"
RED, TC = "B3261E", "5A3D12"
SERIF, SANS = "Georgia", "Calibri"
WIDTH = 7.3  # inches of content


def _rgb(h):
    return RGBColor.from_string(h)


def _font(run, size, bold=False, color=INK, font=SANS, italic=False, spacing=None):
    run.font.size = Pt(size); run.bold = bold; run.italic = italic
    run.font.color.rgb = _rgb(color); run.font.name = font
    rpr = run._element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts"); rpr.insert(0, rf)
    for k in ("w:ascii", "w:hAnsi", "w:cs"):
        rf.set(qn(k), font)
    if spacing:
        sp = OxmlElement("w:spacing"); sp.set(qn("w:val"), str(int(spacing * 20))); rpr.append(sp)
    return run


def _para(container, before=0, after=0, align=None, line=None):
    p = container.add_paragraph() if hasattr(container, "add_paragraph") else container
    pf = p.paragraph_format; pf.space_before = Pt(before); pf.space_after = Pt(after)
    if line:
        pf.line_spacing = line
    if align:
        p.alignment = align
    return p


def _cell_shade(cell, hx):
    tcPr = cell._tc.get_or_add_tcPr()
    sh = OxmlElement("w:shd"); sh.set(qn("w:val"), "clear"); sh.set(qn("w:color"), "auto"); sh.set(qn("w:fill"), hx)
    tcPr.append(sh)


def _cell_borders(cell, **edges):
    """edges: top/bottom/left/right = (size_eighths_pt, color) or None for none."""
    tcPr = cell._tc.get_or_add_tcPr()
    b = tcPr.find(qn("w:tcBorders"))
    if b is None:
        b = OxmlElement("w:tcBorders"); tcPr.append(b)
    for edge in ("top", "left", "bottom", "right"):
        v = edges.get(edge, "none")
        el = OxmlElement("w:" + edge)
        if v in ("none", None):
            el.set(qn("w:val"), "nil")
        else:
            el.set(qn("w:val"), "single"); el.set(qn("w:sz"), str(v[0])); el.set(qn("w:color"), v[1]); el.set(qn("w:space"), "0")
        b.append(el)


def _cell_margins(cell, top=60, bottom=60, left=90, right=90):
    tcPr = cell._tc.get_or_add_tcPr()
    m = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        e = OxmlElement("w:" + k); e.set(qn("w:w"), str(v)); e.set(qn("w:type"), "dxa"); m.append(e)
    tcPr.append(m)


def _table(doc, cols, widths):
    t = doc.add_table(rows=0, cols=cols)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    tblPr = t._tbl.tblPr
    lay = OxmlElement("w:tblLayout"); lay.set(qn("w:type"), "fixed"); tblPr.append(lay)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement("w:" + edge); e.set(qn("w:val"), "nil"); borders.append(e)
    tblPr.append(borders)
    grid = t._tbl.tblGrid
    for i, gc in enumerate(grid.findall(qn("w:gridCol"))):
        gc.set(qn("w:w"), str(int(widths[i] * 1440)))
    t._widths = widths
    return t


def _row(t, cant_split=True, header=False):
    r = t.add_row()
    trPr = r._tr.get_or_add_trPr()
    if cant_split:
        trPr.append(OxmlElement("w:cantSplit"))
    if header:
        trPr.append(OxmlElement("w:tblHeader"))
    for i, c in enumerate(r.cells):
        c.width = Inches(t._widths[i])
    return r


def _keep_next(p):
    p.paragraph_format.keep_with_next = True


def _p_border(p, edge, size, color, space=4):
    pPr = p._p.get_or_add_pPr()
    b = pPr.find(qn("w:pBdr"))
    if b is None:
        b = OxmlElement("w:pBdr"); pPr.append(b)
    e = OxmlElement("w:" + edge); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(size))
    e.set(qn("w:space"), str(space)); e.set(qn("w:color"), color); b.append(e)


def _field(run, instr):
    for kind, text in (("begin", None), (None, instr), ("separate", None), (None, "1"), ("end", None)):
        if kind:
            f = OxmlElement("w:fldChar"); f.set(qn("w:fldCharType"), kind); run._r.append(f)
        elif text == instr:
            it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = " %s " % instr; run._r.append(it)
        else:
            t = OxmlElement("w:t"); t.text = text; run._r.append(t)


# --------------------------------------------------------------------------
def _header(doc, d, logo):
    t = _table(doc, 2, [5.2, 2.1])
    r = _row(t, cant_split=False)
    left, right = r.cells
    for c in (left, right):
        c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.BOTTOM; _cell_margins(c, 0, 40, 0, 0)
    p = _para(left.paragraphs[0])
    _font(p.add_run(d["kind"].upper()), 9, True, GOLD, SANS, spacing=2)
    p = _para(left, 2, 0)
    _font(p.add_run(d["address"]), 22, True, INK, SERIF)
    rp = _para(right.paragraphs[0], align=WD_ALIGN_PARAGRAPH.RIGHT)
    if logo and os.path.exists(logo):
        try:
            rp.add_run().add_picture(logo, width=Inches(1.75))
        except Exception:
            pass
    rule = _para(doc, 0, 8)
    _p_border(rule, "bottom", 12, GOLD, 1)

    # info strip
    meta = [m for m in d["meta"] if m[1]]
    if meta:
        w = WIDTH / len(meta)
        t = _table(doc, len(meta), [w] * len(meta))
        r = _row(t)
        for c, (k, v) in zip(r.cells, meta):
            _cell_shade(c, SAND); _cell_margins(c, 90, 90, 140, 100)
            _font(_para(c.paragraphs[0]).add_run(k.upper()), 7.5, True, MUTED, SANS, spacing=1)
            _font(_para(c, 2, 0).add_run(v), 10.5, True, INK, SANS)
    for label, text in (("Access", d.get("access")), ("Notes from the inspection", d.get("notes"))):
        if text:
            _para(doc, 0, 0).paragraph_format.space_after = Pt(4)
            t = _table(doc, 1, [WIDTH])
            c = _row(t).cells[0]
            _cell_shade(c, "FFFFFF"); _cell_margins(c, 80, 80, 140, 100)
            _cell_borders(c, left=(18, GOLD))
            _font(_para(c.paragraphs[0]).add_run(label.upper()), 7.5, True, GOLD_DARK, SANS, spacing=1)
            for i, line in enumerate([x for x in text.splitlines() if x.strip()]):
                _font(_para(c, 1, 0).add_run(line.strip()), 10, False, INK, SANS)


def _legend(doc, d):
    p = _para(doc, 12, 3)
    _font(p.add_run("HOW TO READ THIS SCOPE"), 7.5, True, MUTED, SANS, spacing=1)
    parts = [[("** ", 11, True, RED), ("Required", 9, True, RED)],
             [("* ", 11, True, INK), ("Strongly recommended", 9, True, INK)]]
    if d.get("has_tc"):
        parts.append([("TENANT CHARGE  ", 7.5, True, TC), ("Price each separately for the deposit deduction", 8.5, False, INK)])
    if d.get("has_added"):
        parts.append([("Added after original scope  ", 8.5, True, INK), ("Separate bid", 8.5, False, INK)])
    ws = {2: [1.6, 5.7], 3: [1.25, 1.9, 4.15], 4: [1.15, 1.75, 2.45, 1.95]}[len(parts)]
    t = _table(doc, len(parts), ws)
    r = _row(t)
    for c, part in zip(r.cells, parts):
        _cell_shade(c, SAND); _cell_margins(c, 80, 80, 120, 80)
        c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        pp = _para(c.paragraphs[0], line=1.05)
        for text, size, bold, color in part:
            _font(pp.add_run(text), size, bold, color, SANS)
    p = _para(doc, 4, 0)
    _font(p.add_run("Write a price on every line. Quantity is per line; the room heading (or the Location column) says where."),
          8.5, False, MUTED, SANS, italic=True)


def _p_shade(p, hx):
    pPr = p._p.get_or_add_pPr()
    sh = OxmlElement("w:shd"); sh.set(qn("w:val"), "clear"); sh.set(qn("w:color"), "auto"); sh.set(qn("w:fill"), hx)
    pPr.append(sh)


def _section_bar(doc, name, note=None):
    p = _para(doc, 14, 2)
    _p_shade(p, INK)
    for edge in ("top", "bottom"):
        _p_border(p, edge, 24, INK, 3)        # thickens the bar evenly above and below the text
    p.paragraph_format.tab_stops.add_tab_stop(Inches(WIDTH - 0.12), WD_TAB_ALIGNMENT.RIGHT)
    _keep_next(p)
    _font(p.add_run(" " + name.upper()), 11.5, True, "D9B77E", SERIF, spacing=1.5)
    if note:
        _font(p.add_run("\t" + note.upper()), 8, True, "D9B77E", SANS, spacing=1)


def _group_title(doc, name):
    p = _para(doc, 9, 3)
    _keep_next(p)
    _font(p.add_run(name), 11, True, GOLD_DARK, SERIF)


def _items(doc, rows, where=False):
    widths = [0.32, 3.55, 1.45, 0.6, 1.38] if where else [0.32, 5.0, 0.6, 1.38]
    t = _table(doc, len(widths), widths)
    h = _row(t, header=True)
    heads = ["", "TASK"] + (["LOCATION"] if where else []) + ["QTY", "PRICE"]
    for i, (c, txt) in enumerate(zip(h.cells, heads)):
        _cell_margins(c, 30, 40, 70, 70)
        _cell_borders(c, bottom=(6, INK))
        p = _para(c.paragraphs[0], align=WD_ALIGN_PARAGRAPH.CENTER if txt in ("QTY",) else None)
        _keep_next(p)
        _font(p.add_run(txt), 7, True, MUTED, SANS, spacing=1)
    for k, it in enumerate(rows):
        r = _row(t)
        last = k == len(rows) - 1
        for c in r.cells:
            _cell_margins(c, 70, 70, 70, 70)
            _cell_borders(c, bottom=(6 if last else 4, LINE))
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
        cells = list(r.cells)
        # check
        cp = _para(cells[0].paragraphs[0], align=WD_ALIGN_PARAGRAPH.CENTER)
        box = _font(cp.add_run("☑" if it.get("done") else "☐"), 12, False, GOLD_DARK, "Segoe UI Symbol")
        # task
        tp = _para(cells[1].paragraphs[0], line=1.1)
        pr = it.get("priority") or 0
        if pr:
            _font(tp.add_run("*" * pr + " "), 11, True, RED if pr == 2 else INK, SANS)
        _font(tp.add_run(it["task"]), 10, False, RED if pr == 2 else INK, SANS)
        if it.get("tc"):
            _font(tp.add_run("   TENANT CHARGE"), 7, True, TC, SANS, spacing=0.5)
        if it.get("note"):
            _font(_para(cells[1], 2, 0).add_run(it["note"]), 8.5, False, MUTED, SANS, italic=True)
        if it.get("done"):
            _font(_para(cells[1], 2, 0).add_run(it["done"]), 8.5, True, "3F7D53", SANS)
        ci = 2
        if where:
            _font(_para(cells[2].paragraphs[0], line=1.1).add_run(it.get("where") or ""), 9, False, INK, SANS)
            ci = 3
        _font(_para(cells[ci].paragraphs[0], align=WD_ALIGN_PARAGRAPH.CENTER).add_run(str(it.get("qty") or 1)), 10, True, INK, SANS)
        _font(_para(cells[ci + 1].paragraphs[0]).add_run("$"), 9, False, "B5AA98", SANS)


def _photos(doc, photos):
    if not photos:
        return
    p = _para(doc, 10, 4)
    _keep_next(p)
    _font(p.add_run("PHOTOS"), 7.5, True, MUTED, SANS, spacing=1)
    cols = 3
    w = WIDTH / cols
    t = _table(doc, cols, [w] * cols)
    for i in range(0, len(photos), cols):
        r = _row(t)
        for j, c in enumerate(r.cells):
            _cell_margins(c, 40, 120, 50, 50)
            if i + j >= len(photos):
                continue
            path, label, taken = photos[i + j]
            pp = _para(c.paragraphs[0], align=WD_ALIGN_PARAGRAPH.CENTER)
            try:
                pp.add_run().add_picture(path, width=Inches(w - 0.15))
            except Exception:
                pass
            _font(_para(c, 3, 0).add_run(label), 7.5, True, INK, SANS)
            if taken:
                _font(_para(c, 0, 0).add_run(taken), 7, False, MUTED, SANS)


def _totals(doc, d):
    rows = [("Repairs and turn work", False)]
    if d.get("has_tc"):
        rows.append(("Tenant charge items (priced separately)", False))
    if d.get("has_added"):
        rows.append(("Added after original scope", False))
    rows.append(("Total bid", True))
    p = _para(doc, 16, 4)
    _keep_next(p)
    _font(p.add_run("BID SUMMARY"), 7.5, True, MUTED, SANS, spacing=1)
    t = _table(doc, 4, [2.45, 2.45, 0.6, 1.8])
    for label, strong in rows:
        r = _row(t)
        a = r.cells[0].merge(r.cells[1]).merge(r.cells[2]); b = r.cells[3]
        for c in (a, b):
            _cell_margins(c, 60, 60, 90, 90)
            _cell_borders(c, bottom=(8 if strong else 4, INK if strong else LINE))
        pa = _para(a.paragraphs[0], align=WD_ALIGN_PARAGRAPH.RIGHT); _keep_next(pa)
        _font(pa.add_run(label), 10.5 if strong else 9.5, strong, INK, SERIF if strong else SANS)
        pb = _para(b.paragraphs[0]); _keep_next(pb)
        _font(pb.add_run("$"), 10, strong, "B5AA98", SANS)
    labels = ("Contractor / company", "Phone or email", "Date")
    r = _row(t)
    cells = [r.cells[0], r.cells[1], r.cells[2].merge(r.cells[3])]
    for c in cells:
        _cell_margins(c, 380, 30, 60, 160); _cell_borders(c, bottom=(6, INK))
        _keep_next(_para(c.paragraphs[0]))
    r = _row(t)
    cells = [r.cells[0], r.cells[1], r.cells[2].merge(r.cells[3])]
    for c, label in zip(cells, labels):
        _cell_margins(c, 30, 30, 60, 160)
        _font(_para(c.paragraphs[0]).add_run(label.upper()), 7, True, MUTED, SANS, spacing=1)


def _footer(doc, d):
    for s in doc.sections:
        f = s.footer
        p = f.paragraphs[0] if f.paragraphs else f.add_paragraph()
        for pos in (3.25, 6.5):
            p.paragraph_format.tab_stops.add_tab_stop(Inches(pos), WD_TAB_ALIGNMENT.CLEAR)
        p.paragraph_format.tab_stops.add_tab_stop(Inches(WIDTH), WD_TAB_ALIGNMENT.RIGHT)
        _p_border(p, "top", 4, LINE, 6)
        _font(p.add_run("Doss & Spaulding Properties  ·  %s  ·  %s" % (d["kind"], d["address"])), 8, False, MUTED, SANS)
        _font(p.add_run("\tPage "), 8, False, MUTED, SANS)
        _field(_font(p.add_run(), 8, True, MUTED, SANS), "PAGE")
        _font(p.add_run(" of "), 8, False, MUTED, SANS)
        _field(_font(p.add_run(), 8, True, MUTED, SANS), "NUMPAGES")


def build(d, out_path, logo_path=None):
    doc = Document()
    st = doc.styles["Normal"]; st.font.name = SANS; st.font.size = Pt(10)
    st.paragraph_format.space_after = Pt(0)
    for s in doc.sections:
        s.page_width = Inches(8.5); s.page_height = Inches(11)
        s.top_margin = Inches(0.55); s.bottom_margin = Inches(0.6)
        s.left_margin = Inches(0.6); s.right_margin = Inches(0.6)
        s.footer_distance = Inches(0.3)
    # the document's first paragraph is empty: use it as the header spacer
    _header(doc, d, logo_path)
    _legend(doc, d)
    for sec in d["sections"]:
        _section_bar(doc, sec["name"], sec.get("note"))
        for g in sec["groups"]:
            _group_title(doc, g["name"])
            _items(doc, g["rows"], where=bool(g.get("where")))
        _photos(doc, sec.get("photos") or [])
    _totals(doc, d)
    _footer(doc, d)
    doc.save(out_path)
    return out_path
