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
S["task"] = ParagraphStyle("task", fontName="Helvetica-Bold", fontSize=9.8, leading=12.8)
S["note"] = ParagraphStyle("note", fontName="Helvetica-Oblique", fontSize=9, leading=12, textColor=colors.HexColor("#333333"))
S["room"] = ParagraphStyle("room", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=colors.white)
S["statn"] = ParagraphStyle("sn", fontName="Helvetica-Bold", fontSize=16, leading=19, alignment=1)
S["statl"] = ParagraphStyle("sl", fontName="Helvetica", fontSize=7.8, leading=10, alignment=1, textColor=MUTED)
S["cap"] = ParagraphStyle("cap", fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=MUTED)

# Same words as the scope and the phone (John, Dec 18 2026): ** = Required (red), * = Strongly recommended (gold).
PRIORITY = {2: ("REQUIRED", "#b3261e"), 1: ("STRONGLY RECOMMENDED", "#8a6420")}


def _pill(text, bg):
    return '<font name="Helvetica-Bold" size="7.2" color="#ffffff" backColor="%s">&nbsp;%s&nbsp;</font>' % (bg, escape(text))


def _p(t, st="body"):
    return Paragraph(escape(str(t or "")).replace("\n", "<br/>"), S[st])


def _thumb(path, w=2.15 * inch):
    """A photo scaled to width w, as a small JPEG FILE next to the original (photos/thumbs/).
    Given a file, reportlab copies the JPEG into the PDF as is. Given an in-memory image it decodes every photo
    to raw pixels and holds them all until the PDF is written: about 3 MB a photo, which pushed a big inspection
    past the server's 512 MB and restarted it (Dec 18 2026). Thumbnails are made once and reused."""
    try:
        tdir = os.path.join(os.path.dirname(path), "thumbs")
        tpath = os.path.join(tdir, os.path.basename(path))
        if not os.path.exists(tpath) or os.path.getmtime(tpath) < os.path.getmtime(path):
            os.makedirs(tdir, exist_ok=True)
            with Image.open(path) as im:
                im.draft("RGB", (700, 700))
                im.thumbnail((700, 700))
                im.convert("RGB").save(tpath + ".tmp", "JPEG", quality=70)
            os.replace(tpath + ".tmp", tpath)
        with Image.open(tpath) as im:
            iw, ih = im.size
        return RLImage(tpath, width=w, height=w * ih / iw)
    except Exception:
        return None


def _crop_thumb(path, w):
    """Same as _thumb but center-cropped to 4:3, so tall and wide photos line up in a tidy grid."""
    try:
        tdir = os.path.join(os.path.dirname(path), "thumbs")
        tpath = os.path.join(tdir, os.path.basename(path)[:-4] + "_43.jpg")
        if not os.path.exists(tpath) or os.path.getmtime(tpath) < os.path.getmtime(path):
            os.makedirs(tdir, exist_ok=True)
            with Image.open(path) as im:
                im.draft("RGB", (800, 800))
                im = im.convert("RGB")
                iw, ih = im.size
                tw, th = (iw, iw * 3 // 4) if ih * 4 >= iw * 3 else (ih * 4 // 3, ih)
                l, t = (iw - tw) // 2, (ih - th) // 2
                im = im.crop((l, t, l + tw, t + th))
                im.thumbnail((640, 480))
                im.save(tpath + ".tmp", "JPEG", quality=72)
            os.replace(tpath + ".tmp", tpath)
        return RLImage(tpath, width=w, height=w * 0.75)
    except Exception:
        return None


def _crop_grid(paths, cols, w, gap=4):
    cells = [x for x in (_crop_thumb(p, w) for p in paths) if x]
    if not cells:
        return None
    rows = [cells[i:i + cols] + [""] * (cols - len(cells[i:i + cols])) for i in range(0, len(cells), cols)]
    t = Table(rows, colWidths=[w + gap] * cols, hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), gap)]))
    return t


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
    filters = [] if u.get("filters_nf") else [
        {"size": (f.get("size") or "").strip(), "location": (f.get("location") or "").strip()}
        for f in u.get("filters") or [] if (f.get("size") or "").strip() or (f.get("location") or "").strip()]
    shut = (u.get("water_shutoff") or {})
    appl = []
    for d in specs:
        if d["kind"] != "appliance":
            continue
        a = (u.get("appl") or {}).get(d["id"]) or {}
        nf = bool(a.get("nf")) and not a.get("none")
        fuel = a.get("fuel") or ""
        appl.append({"id": d["id"], "name": d["name"], "type": d["type"], "none": bool(a.get("none")), "notfound": nf,
                     "noplate": bool(a.get("noplate")), "brand": "" if nf else (a.get("brand") or "").strip(),
                     "model": "" if nf else (a.get("model") or "").strip(),
                     "serial": "" if nf else (a.get("serial") or "").strip(),
                     "fuel": "" if nf or fuel == "Not sure" else fuel, "fuel_unsure": fuel == "Not sure" and not nf,
                     "photos": [] if nf else list(a.get("p") or [])})
    shut_nf = bool(shut.get("nf")) and not (shut.get("v") or "").strip()
    return {"filters": filters, "filters_notfound": bool(u.get("filters_nf")),
            "water_shutoff": (shut.get("v") or "").strip(), "water_shutoff_notfound": shut_nf,
            "shutoff_photos": list(shut.get("p") or []), "appliances": appl}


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
    allf = walk + adds
    stats = [(flagged, "NEED ATTENTION", "#1a1a1a"),
             (sum(1 for l in allf if l["priority"] == 2), "REQUIRED", "#b3261e"),
             (sum(1 for l in allf if l["priority"] == 1), "STRONGLY RECOMMENDED", "#8a6420"),
             (sum(1 for l in allf if l["tc"]), "TENANT CHARGES", "#5a3d12")]
    cells = [[Paragraph('<font color="%s">%d</font>' % (c, n), S["statn"]), Paragraph(lbl, S["statl"])] for n, lbl, c in stats]
    st = Table([cells], colWidths=[7.3 * inch / 4] * 4)
    st.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), SUB), ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                            ("LINEBEFORE", (1, 0), (-1, -1), 0.6, RULE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story.append(Spacer(1, 10)); story.append(st); story.append(Spacer(1, 4))
    story.append(_p("%d items checked, %d marked N/A, %d supplies logged." % (
        total, na, sum(int(x.get("qty") or 1) for x in state.get("supplies") or [] if not x.get("deleted"))), "small"))

    # Unit data
    us = unit_summary(state)
    story.append(_p("Unit information (entered in Rentvine)", "h2"))
    if us["filters"]:
        story.append(_table([["#", "Filter size", "Location"]] +
                            [[str(i + 1), f["size"], f["location"]] for i, f in enumerate(us["filters"])],
                            [0.4 * inch, 1.6 * inch, 5.0 * inch]))
    story.append(Spacer(1, 6))
    if us.get("filters_notfound"):
        story.append(Paragraph("<b>HVAC filters:</b> couldn't find them during the inspection (follow up)", S["body"]))
    story.append(Paragraph("<b>Water shutoff:</b> " + escape(us["water_shutoff"] or (
        "couldn't find it during the inspection (follow up)" if us.get("water_shutoff_notfound") else "not recorded")), S["body"]))
    if us["appliances"]:
        story.append(Spacer(1, 6))
        rows = [["Appliance", "Brand", "Model #", "Serial #", "Fuel"]]
        for a in us["appliances"]:
            if a["none"]:
                rows.append([a["name"], "None in unit", "", "", ""])
            elif a.get("notfound"):
                rows.append([a["name"], "Couldn't find it (follow up)", "", "", ""])
            else:
                rows.append([a["name"], a["brand"], a["model"] or ("label unreadable" if a["noplate"] else ""),
                             a["serial"], a["fuel"] or ("not sure" if a.get("fuel_unsure") else "")])
        story.append(_table(rows, [2.0 * inch, 1.2 * inch, 1.6 * inch, 1.5 * inch, 0.8 * inch]))
    plate_photos = [ph(x) for a in us["appliances"] for x in a["photos"][-1:]] + [ph(x) for x in us["shutoff_photos"][:2]]
    grid = _crop_grid([p for p in plate_photos if os.path.exists(p)], 5, 1.4 * inch)
    if grid:
        story.append(Spacer(1, 6)); story.append(_p("Labels and shutoff", "small")); story.append(grid)

    # Findings by area
    story.append(_p("Needs attention", "h2"))
    if not walk and not adds:
        story.append(_p("Nothing flagged.", "body"))
    by_room = {}
    for l in walk + adds:
        by_room.setdefault(l["room"], []).append(l)
    TW, PW = 3.35 * inch, 3.95 * inch          # text column, photo column (3 photos across)
    for room, ls in by_room.items():
        ls = sorted(ls, key=lambda l: -l["priority"])            # high priority first, order kept otherwise
        bar = Table([[Paragraph(escape(room), S["room"])]], colWidths=[7.3 * inch])
        bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), H2C), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        rows = []
        for l in ls:
            left = []
            tags = []
            if l["priority"] in PRIORITY:
                tags.append(_pill(*PRIORITY[l["priority"]]))
            if l["tc"]:
                tags.append(_pill("TENANT CHARGE", "#5a3d12"))
            if l.get("added"):
                tags.append(_pill("ADDED AFTER SCOPE", "#6b6b6b"))
            if tags:
                left.append(Paragraph("&nbsp;".join(tags), S["body"])); left.append(Spacer(1, 3))
            left.append(Paragraph(escape(l["task"].rstrip(".") + ".") + (
                ' <font name="Helvetica" color="#5f5f5f">(Qty %d)</font>' % l["qty"] if l["qty"] and l["qty"] > 1 else ""), S["task"]))
            if l["note"]:
                left.append(Spacer(1, 2)); left.append(Paragraph("Inspector: " + escape(l["note"]), S["note"]))
            pics = _crop_grid([ph(x) for x in l["photos"][:6] if os.path.exists(ph(x))], 3, 1.25 * inch)
            rows.append([left, pics or ""])
        t = Table(rows, colWidths=[TW, PW])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
                               ("RIGHTPADDING", (0, 0), (0, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 7),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("LINEBELOW", (0, 0), (-1, -2), 0.5, RULE)]))
        story.append(Spacer(1, 8))
        bar.keepWithNext = 1             # a room heading never sits alone at the bottom of a page
        story.append(bar)
        story.append(t)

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
        # one continuous grid, 4 across, each photo captioned with its room (no half-empty rows per room)
        w = 1.76 * inch
        tiles = []
        for name, pids in rooms:
            for i, x in enumerate(pid for pid in pids[:8] if os.path.exists(ph(pid))):
                im = _crop_thumb(ph(x), w)
                if im:
                    tiles.append([im, Paragraph(escape(name) + ("" if i == 0 else " (%d)" % (i + 1)), S["cap"])])
        if tiles:
            rows = [tiles[i:i + 4] + [""] * (4 - len(tiles[i:i + 4])) for i in range(0, len(tiles), 4)]
            g = Table(rows, colWidths=[w + 6] * 4, hAlign="LEFT")
            g.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
            story.append(g)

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
