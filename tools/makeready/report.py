"""Make-Ready Inspection Report PDF: the record of the walk, filed in Drive when the inspection is completed.

Unlike the Scope of Work (what a contractor bids), this is the full record: unit data (filters, water shutoff,
appliances with model / serial / fuel), every flagged item with its note and photos, items marked N/A, the room
photos, added items, supplies used and the inspector's notes.
"""
import io, os, datetime
from xml.sax.saxutils import escape
from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage,
                                KeepTogether)
from . import checklist as CL
from . import sow

ACCENT = colors.HexColor("#a78147")
H2C = colors.HexColor("#6b4f22")
SUB = colors.HexColor("#f6f1e7")
RULE = colors.HexColor("#e6dcc8")
MUTED = colors.HexColor("#5f5f5f")
BAD = colors.HexColor("#b3261e")

S = {
    "title": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=colors.black),
    "meta": ParagraphStyle("m", fontName="Helvetica", fontSize=9.5, leading=13, textColor=MUTED),
    "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=H2C, spaceBefore=12,
                         spaceAfter=4),
    "h3": ParagraphStyle("h3", fontName="Helvetica-Bold", fontSize=10.5, leading=14, spaceBefore=8, spaceAfter=2),
    "body": ParagraphStyle("b", fontName="Helvetica", fontSize=9.5, leading=13),
    "small": ParagraphStyle("s", fontName="Helvetica", fontSize=8.5, leading=11, textColor=MUTED),
    "cell": ParagraphStyle("c", fontName="Helvetica", fontSize=9, leading=11.5),
    "cellb": ParagraphStyle("cb", fontName="Helvetica-Bold", fontSize=9, leading=11.5),
}


S["h2"].keepWithNext = 1
S["h3"].keepWithNext = 1


def _p(t, st="body"):
    return Paragraph(escape(str(t or "")).replace("\n", "<br/>"), S[st])


def _thumb(path, w=2.15 * inch):
    """A photo scaled to width w (kept small so a 40-photo report stays a few MB)."""
    try:
        im = Image.open(path)
        im.thumbnail((700, 700))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=70)
        buf.seek(0)
        h = w * im.height / im.width
        return RLImage(buf, width=w, height=h)
    except Exception:
        return None


def _photo_grid(paths, cols=3, w=2.15 * inch):
    cells = [x for x in (_thumb(p, w) for p in paths) if x]
    if not cells:
        return None
    rows = [cells[i:i + cols] + [""] * (cols - len(cells[i:i + cols])) for i in range(0, len(cells), cols)]
    t = Table(rows, colWidths=[w + 6] * cols, hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def _table(rows, widths, head=True):
    data = [[(_p(c, "cellb" if (head and r == 0) else "cell") if not hasattr(c, "wrap") else c) for c in row]
            for r, row in enumerate(rows)]
    t = Table(data, colWidths=widths, hAlign="LEFT", repeatRows=1 if head else 0)
    style = [("GRID", (0, 0), (-1, -1), 0.5, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if head:
        style.append(("BACKGROUND", (0, 0), (-1, 0), SUB))
    t.setStyle(TableStyle(style))
    return t


def unit_summary(state):
    """The unit data as plain values (used by the report, the email and the Rentvine entry)."""
    p = dict(CL.PROFILE_DEFAULTS); p.update(state.get("profile") or {})
    u = state.get("unit") or {}
    specs = [d for sec in state.get("sections") or [] for d in sec.get("data") or []]
    filters = [{"size": (f.get("size") or "").strip(), "location": (f.get("location") or "").strip()}
               for f in u.get("filters") or [] if (f.get("size") or "").strip() or (f.get("location") or "").strip()]
    shut = (u.get("water_shutoff") or {})
    appl = []
    for d in specs:
        if d["kind"] != "appliance":
            continue
        a = (u.get("appl") or {}).get(d["id"]) or {}
        appl.append({"id": d["id"], "name": d["name"], "type": d["type"], "none": bool(a.get("none")),
                     "noplate": bool(a.get("noplate")), "brand": (a.get("brand") or "").strip(),
                     "model": (a.get("model") or "").strip(), "serial": (a.get("serial") or "").strip(),
                     "fuel": a.get("fuel") or "", "photos": list(a.get("p") or [])})
    return {"filters": filters, "water_shutoff": (shut.get("v") or "").strip(), "shutoff_photos": list(shut.get("p") or []),
            "appliances": appl}


def build(state, photo_dir, out_path, logo_path=None):
    def ph(pid):
        return os.path.join(photo_dir, pid + ".jpg")

    marks = state.get("marks") or {}
    story = []
    head = [_p("Make-Ready Inspection Report", "title"),
            _p(state.get("address") or "", "h3"),
            _p("Inspector: %s  |  Started %s  |  Completed %s" % (
                state.get("inspector") or "", sow.fmt_ts(state.get("createdAt")),
                sow.fmt_ts(state.get("completedAt")) or "not yet"), "meta")]
    if logo_path and os.path.exists(logo_path):
        try:
            im = Image.open(logo_path); w = 1.3 * inch
            logo = RLImage(logo_path, width=w, height=w * im.height / im.width)
            t = Table([[head, logo]], colWidths=[5.6 * inch, 1.5 * inch])
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
            story.append(t)
        except Exception:
            story += head
    else:
        story += head

    std, walk, adds = sow.lines(state)
    flagged = len(walk) + len(adds)
    total = sum(len(s.get("items") or []) for s in state.get("sections") or [])
    na = sum(1 for s in state.get("sections") or [] for it in s.get("items") or [] if (marks.get(it["key"]) or {}).get("s") == "na")
    story.append(Spacer(1, 6))
    story.append(_p("%d items checked: %d need attention, %d N/A. %d supplies logged." % (
        total, flagged, na, sum(int(x.get("qty") or 1) for x in state.get("supplies") or [] if not x.get("deleted"))),
        "body"))

    # Unit data
    us = unit_summary(state)
    story.append(_p("Unit information (entered in Rentvine)", "h2"))
    if us["filters"]:
        story.append(_table([["#", "Filter size", "Location"]] +
                            [[str(i + 1), f["size"], f["location"]] for i, f in enumerate(us["filters"])],
                            [0.4 * inch, 1.6 * inch, 5.0 * inch]))
    story.append(Spacer(1, 6))
    story.append(Paragraph("<b>Water shutoff:</b> " + escape(us["water_shutoff"] or "not recorded"), S["body"]))
    if us["appliances"]:
        story.append(Spacer(1, 6))
        rows = [["Appliance", "Brand", "Model #", "Serial #", "Fuel"]]
        for a in us["appliances"]:
            if a["none"]:
                rows.append([a["name"], "None in unit", "", "", ""])
            else:
                rows.append([a["name"], a["brand"], a["model"] or ("label unreadable" if a["noplate"] else ""),
                             a["serial"], a["fuel"]])
        story.append(_table(rows, [2.0 * inch, 1.2 * inch, 1.6 * inch, 1.5 * inch, 0.8 * inch]))
    plate_photos = [ph(x) for a in us["appliances"] for x in a["photos"][-1:]] + [ph(x) for x in us["shutoff_photos"][:2]]
    grid = _photo_grid([p for p in plate_photos if os.path.exists(p)], cols=4, w=1.6 * inch)
    if grid:
        story.append(Spacer(1, 6)); story.append(_p("Labels and shutoff", "small")); story.append(grid)

    # Findings by area
    story.append(_p("Needs attention", "h2"))
    if not walk and not adds:
        story.append(_p("Nothing flagged.", "body"))
    by_room = {}
    for l in walk + adds:
        by_room.setdefault(l["room"], []).append(l)
    for room, ls in by_room.items():
        block = [_p(room, "h3")]
        for l in ls:
            bits = [escape(l["task"].rstrip(".") + ".")]
            if l["qty"] and l["qty"] > 1:
                bits.append("Qty %d." % l["qty"])
            if l["note"]:
                bits.append("<i>%s</i>" % escape(l["note"]))
            if l["tc"]:
                bits.append('<font color="#b3261e"><b>Tenant charge.</b></font>')
            if l["priority"]:
                bits.append("<b>%s</b>" % ("Urgent" if l["priority"] == 1 else "High priority"))
            block.append(Paragraph(" ".join(bits), S["body"]))
            g = _photo_grid([ph(x) for x in l["photos"][:6] if os.path.exists(ph(x))])
            if g:
                block.append(g)
        story.append(KeepTogether(block[:2]) if len(block) > 1 else block[0])
        story += block[2:]

    # N/A items
    na_rows = [(s["name"], it["label"]) for s in state.get("sections") or [] for it in s.get("items") or []
               if (marks.get(it["key"]) or {}).get("s") == "na"]
    if na_rows:
        story.append(_p("Marked N/A", "h2"))
        story.append(_p("; ".join("%s: %s" % r for r in na_rows), "small"))

    # Supplies
    sup = [x for x in state.get("supplies") or [] if not x.get("deleted")]
    if sup:
        story.append(_p("Supplies used (bill to owner)", "h2"))
        story.append(_table([["Item", "Qty", "Detail", "By"]] +
                            [[x.get("name"), str(x.get("qty") or 1), x.get("detail") or "", x.get("by") or ""] for x in sup],
                            [2.0 * inch, 0.5 * inch, 3.3 * inch, 1.2 * inch]))
    if (state.get("extra") or "").strip():
        story.append(_p("Inspector notes", "h2"))
        story.append(_p(state["extra"].strip(), "body"))

    # Room photos (the move-out record)
    ov = state.get("overview") or {}
    rooms = [(s["name"], ov.get(s["id"]) or []) for s in state.get("sections") or [] if ov.get(s["id"])]
    if rooms:
        story.append(_p("Room photos", "h2"))
        for name, pids in rooms:
            g = _photo_grid([ph(x) for x in pids[:6] if os.path.exists(ph(x))])
            if g:
                story.append(KeepTogether([_p(name, "h3"), g]))

    def footer(c, d):
        c.saveState(); c.setFont("Helvetica", 8); c.setFillColor(MUTED)
        c.drawString(0.6 * inch, 0.45 * inch, "Doss & Spaulding Properties  |  Make-Ready Inspection  |  %s" % (state.get("address") or ""))
        c.drawRightString(letter[0] - 0.6 * inch, 0.45 * inch, "Page %d" % d.page)
        c.restoreState()

    doc = SimpleDocTemplate(out_path, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.55 * inch, bottomMargin=0.7 * inch,
                            title="Make-Ready Inspection - %s" % (state.get("address") or ""))
    doc.build([x for x in story if x is not None], onFirstPage=footer, onLaterPages=footer)
    return out_path


def file_name(state):
    """'Make-Ready Inspection - MM.DD.YY - Address.pdf' (D&S file naming: document, date, address)."""
    day = sow.fmt_date(state.get("completedAt") or sow.now_iso())        # 12/18/2026, Eastern time
    mm, dd, yyyy = (day.split("/") + ["", "", ""])[:3]
    addr = " ".join((state.get("address") or "Property").replace("/", "-").split())
    return "Make-Ready Inspection - %s.%s.%s - %s.pdf" % (mm, dd, yyyy[-2:], addr)
