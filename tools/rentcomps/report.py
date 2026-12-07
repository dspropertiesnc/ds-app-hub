"""Rent Comps PDF report, built from the results already on the page (no new API calls).

Two modes:
  internal (default)  names RentCast and Rentometer, includes the RentCast value estimate if it was run.
  owner-facing        no data source names and no value estimate, matching the renewal PDFs' rule that owners
                      see ranges and comps only. An AVM value never goes to a client as an estimate of value.
"""
import os, re, datetime
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table, TableStyle,
                                CondPageBreak, PageBreak)

W, H = letter
M = 48
CW = W - 2 * M
INK = colors.HexColor("#1F1F1F")
MUTED = colors.HexColor("#5F5F5F")
BODY = colors.HexColor("#4A4A4A")
GOLD = colors.HexColor("#B08A4A")
GOLD_TEXT = colors.HexColor("#8A6A2F")
GOLD_LIGHT = colors.HexColor("#D9C29A")
RULE = colors.HexColor("#E6DCC8")
CREAM = colors.HexColor("#F8F4EC")
RED = colors.HexColor("#B3261E")
HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.normpath(os.path.join(HERE, "..", "..", "static", "logo.png"))
CONTACT = os.getenv("RENEWALS_CONTACT_LINE", "336-494-1710 · info@dspropertiesnc.com · dspropertiesnc.com")
HEADER_BOTTOM = H - 36 - 160 * 303 / 1009 - 10      # y of the gold rule under the logo

ST = {
    "kicker": ParagraphStyle("k", fontName="Helvetica-Bold", fontSize=8.5, textColor=GOLD_TEXT, leading=11,
                             spaceAfter=2),
    "title": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=22, textColor=INK, leading=26),
    "sub": ParagraphStyle("s", fontName="Helvetica", fontSize=10.5, textColor=BODY, leading=15),
    "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=13, textColor=INK, leading=17, spaceBefore=4,
                         spaceAfter=6),
    "body": ParagraphStyle("b", fontName="Helvetica", fontSize=9.5, textColor=BODY, leading=13.5),
    "note": ParagraphStyle("n", fontName="Helvetica-Oblique", fontSize=8.5, textColor=MUTED, leading=12),
    "cell": ParagraphStyle("c", fontName="Helvetica", fontSize=8.5, textColor=INK, leading=10.5),
    "lab": ParagraphStyle("l", fontName="Helvetica-Bold", fontSize=7.5, textColor=GOLD_LIGHT, leading=10),
    "big": ParagraphStyle("g", fontName="Helvetica-Bold", fontSize=20, textColor=colors.white, leading=24),
    "small": ParagraphStyle("sm", fontName="Helvetica", fontSize=8.5, textColor=colors.HexColor("#CFCFCF"),
                            leading=11.5),
}


# ---------- formatting ----------
def _n(v):
    try:
        return float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def money(v):
    v = _n(v)
    return "—" if v is None else "${:,.0f}".format(v)


def rng(lo, hi):
    return "%s – %s" % (money(lo), money(hi)) if _n(lo) is not None and _n(hi) is not None else "—"


def _txt(v, dash="—"):
    return dash if v in (None, "") else str(v)


def _baths(b):
    b = _n(b)
    return "—" if b is None else (("%d" % b) if b == int(b) else ("%g" % b))


def _int(v):
    v = _n(v)
    return "—" if not v else "{:,.0f}".format(v)


def _p(text, style="body"):
    return Paragraph(escape(_txt(text, "")), ST[style])


def safe_name(address):
    street = (address or "Property").split(",")[0].strip() or "Property"
    return re.sub(r"[^A-Za-z0-9 ._-]", "", street).strip() or "Property"


# ---------- building blocks ----------
def _cards(cells):
    """Dark summary band: list of (label, big, small)."""
    row = []
    for lab, big, small in cells:
        row.append([Paragraph(escape(lab.upper()), ST["lab"]), Paragraph(escape(big), ST["big"]),
                    Paragraph(escape(small or " "), ST["small"])])
    t = Table([row], colWidths=[CW / len(cells)] * len(cells))
    style = [("BACKGROUND", (0, 0), (-1, -1), INK), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LEFTPADDING", (0, 0), (-1, -1), 14), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
             ("TOPPADDING", (0, 0), (-1, -1), 12), ("BOTTOMPADDING", (0, 0), (-1, -1), 12)]
    for i in range(1, len(cells)):
        style.append(("LINEBEFORE", (i, 0), (i, 0), 0.75, colors.HexColor("#555555")))
    t.setStyle(TableStyle(style))
    return t


def _h2(text):
    """Section heading that moves to the next page rather than sit alone at the bottom of one."""
    return [CondPageBreak(110), Paragraph(escape(text), ST["h2"])]


def _table(header, rows, widths, right=(), flag_col=None, flags=()):
    """Striped comps table. right = column indexes to right-align. Rows whose flags[i] is true get flag_col in red."""
    data = [[Paragraph("<b>%s</b>" % escape(h.upper()), ParagraphStyle("h", parent=ST["cell"], fontSize=7,
                                                                     textColor=MUTED)) for h in header]]
    red = ParagraphStyle("r", parent=ST["cell"], textColor=RED, fontName="Helvetica-Bold")
    for n, r in enumerate(rows):
        flagged = flag_col is not None and n < len(flags) and flags[n]
        data.append([_txt(c) if i in right else
                     Paragraph(escape(_txt(c)), red if (flagged and i == flag_col) else ST["cell"])
                     for i, c in enumerate(r)])
    t = Table(data, colWidths=[CW * w for w in widths], repeatRows=1)
    style = [("FONT", (0, 1), (-1, -1), "Helvetica", 8.5), ("TEXTCOLOR", (0, 1), (-1, -1), INK),
             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 1.5, GOLD),
             ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
             ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    for i in right:
        style.append(("ALIGN", (i, 1), (i, -1), "RIGHT"))
    for i in range(1, len(data)):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), CREAM))
    t.setStyle(TableStyle(style))
    return t


def _status(c, stale):
    s = (c.get("status") or "").lower()
    if s == "active":
        return "Active, stale" if c.get("formattedAddress") in stale else "Active"
    return "Off market %s" % c["removedDate"] if c.get("removedDate") else "Off market"


def _subject_line(s):
    bits = ["%s bd / %s ba" % (_txt(s.get("bedrooms")), _baths(s.get("bathrooms")))]
    if s.get("squareFootage"):
        bits.append("%s sq ft" % _int(s["squareFootage"]))
    if s.get("propertyType"):
        bits.append(s["propertyType"])
    if s.get("yearBuilt"):
        bits.append("built %s" % s["yearBuilt"])
    return " · ".join(bits)


# ---------- sections ----------
def _rent_section(story, cmp_, owner):
    S, E = cmp_.get("sources") or {}, cmp_.get("errors") or {}
    rc, rm, rmc = S.get("rentcast"), S.get("rentometer"), S.get("rentometer_comps")
    a_name = "Rent model" if owner else "RentCast estimate"
    b_name = "Area rent survey" if owner else "Rentometer median"
    cells = []
    if rc:
        cells.append((a_name, money(rc.get("rent")), "Range " + rng(rc.get("rent_low"), rc.get("rent_high"))))
    if rm:
        cells.append((b_name, money(rm.get("median")),
                      "Middle half %s · %s listings within %s mi" % (rng(rm.get("percentile_25"), rm.get("percentile_75")),
                                                                    _txt(rm.get("samples")), _txt(rm.get("radius_miles")))))
    st = (rc or {}).get("comp_stats") or {}
    if st.get("count"):
        cells.append(("Comparable median", money(st.get("median")),
                      "%s comps, %s to %s" % (st["count"], money(st.get("low")), money(st.get("high")))))
    story += _h2("Market rent")
    if cells:
        story += [_cards(cells), Spacer(1, 8)]
    gap = (cmp_.get("summary") or {}).get("gap")
    if gap is not None:
        pct = (cmp_["summary"].get("gap_pct") or 0)
        story.append(_p("The two sources are %s apart (%s%%). %s" % (
            money(gap), pct, "That's a wide gap, so the comps and the home's condition carry more weight."
            if pct > 10 else "They roughly agree.")))
    if not owner:
        for k, v in E.items():
            story.append(Paragraph("<font color='#B3261E'>%s: %s</font>" % (escape(k), escape(v)), ST["body"]))
    story.append(Spacer(1, 10))

    if rc and rc.get("comparables"):
        stale = {x.get("address") for x in st.get("stale_actives") or []}
        rows, flags = [], []
        for c in rc["comparables"]:
            rows.append([c.get("formattedAddress"), "%s / %s" % (_txt(c.get("bedrooms")), _baths(c.get("bathrooms"))),
                         _int(c.get("squareFootage")), money(c.get("price")), _status(c, stale),
                         _txt(c.get("daysOnMarket")), "%s mi" % _txt(c.get("distance"))])
            flags.append(c.get("formattedAddress") in stale)
        story += _h2("Comparable rentals" if owner else "RentCast comps")
        story.append(_table(["Address", "Bd/Ba", "Sq ft", "Rent", "Status", "DOM", "Dist"], rows,
                            [.36, .08, .08, .1, .2, .07, .11], right=(2, 3, 5, 6),
                            flag_col=4, flags=flags))
        story.append(Spacer(1, 4))
        story.append(_p("\"Active, stale\" means still listed after 60+ days, a sign the asking rent is above the "
                        "market. Listings that went off market in a day or two are often relists, not leases.", "note"))
        story.append(Spacer(1, 10))

    if rmc and rmc.get("comparables"):
        rows = [[c.get("address") + (" (outlier)" if c.get("outlier") else ""),
                 "%s / %s" % (_txt(c.get("bedrooms")), _txt(c.get("baths"))), _int(c.get("sqft")),
                 money(c.get("price")), _txt(c.get("last_seen")), "%s mi" % _txt(c.get("distance"))]
                for c in rmc["comparables"]]
        story += _h2("More comparable rentals" if owner else "Rentometer comps")
        story.append(_table(["Address", "Bd/Ba", "Sq ft", "Rent", "Last seen", "Dist"], rows,
                            [.42, .1, .1, .12, .14, .12], right=(2, 3, 5)))
        story.append(Spacer(1, 10))


def _value_section(story, v):
    st = v.get("comp_stats") or {}
    cells = [("RentCast value (AVM)", money(v.get("value")), "Range " + rng(v.get("value_low"), v.get("value_high")))]
    if v.get("value_per_sqft"):
        cells.append(("Value per sq ft", money(v["value_per_sqft"]), "subject at %s sq ft" %
                      _int((v.get("subject") or {}).get("squareFootage"))))
    if st.get("count"):
        cells.append(("Sale comp median", money(st.get("median")),
                      "%s comps%s" % (st["count"], ", %s/sq ft" % money(st["median_price_per_sqft"])
                                      if st.get("median_price_per_sqft") else "")))
    story += _h2("Value estimate (internal only)")
    story += [_cards(cells), Spacer(1, 6)]
    story.append(_p("Automated model from sale listings, not an appraisal. For deal analysis only: client-facing "
                    "pricing shows a suggested range from comps and condition, never an estimate of value. "
                    "Multi-Family values are for the whole building.", "note"))
    story.append(Spacer(1, 6))
    stale = {x.get("address") for x in st.get("stale_actives") or []}
    rows, flags = [], []
    for c in v.get("comparables") or []:
        lt = c.get("listingType")
        rows.append([c.get("formattedAddress") + (" (%s)" % lt if lt and lt != "Standard" else ""),
                     "%s / %s" % (_txt(c.get("bedrooms")), _baths(c.get("bathrooms"))), _int(c.get("squareFootage")),
                     money(c.get("price")), money(c.get("pricePerSqft")), _status(c, stale),
                     _txt(c.get("daysOnMarket")), "%s mi" % _txt(c.get("distance"))])
        flags.append(c.get("formattedAddress") in stale)
    if rows:
        story.append(_table(["Address", "Bd/Ba", "Sq ft", "Price", "$/sq ft", "Status", "DOM", "Dist"], rows,
                            [.32, .08, .08, .1, .09, .17, .06, .1], right=(2, 3, 4, 6, 7),
                            flag_col=5, flags=flags))
        story.append(Spacer(1, 4))
        story.append(_p("\"Active, stale\" on sale comps means listed 90+ days.", "note"))
    story.append(Spacer(1, 10))


def _market_section(story, m, owner):
    story += _h2("ZIP %s rental market" % _txt(m.get("zip")))
    story.append(_p("Median %s · average %s · %s listings · %s average days on market%s" % (
        money(m.get("median_rent")), money(m.get("average_rent")), _txt(m.get("total_listings")),
        _txt(m.get("average_days_on_market")), "" if owner else " (RentCast, updated %s)" % _txt(m.get("updated")))))
    story.append(Spacer(1, 6))
    rows = [["%s bd" % _txt(b.get("bedrooms")), money(b.get("medianRent")), money(b.get("averageRent")),
             rng(b.get("minRent"), b.get("maxRent")), _txt(b.get("averageDaysOnMarket")), _txt(b.get("totalListings"))]
            for b in m.get("by_bedrooms") or []]
    if rows:
        story.append(_table(["Beds", "Median", "Average", "Range", "Avg DOM", "Listings"], rows,
                            [.12, .16, .16, .26, .14, .16], right=(1, 2, 4, 5)))
    story.append(Spacer(1, 10))


# ---------- document ----------
def build_pdf(data, path):
    """data: {address, compare?, value?, market?, owner_facing?, prepared_for?}."""
    cmp_, val, mkt = data.get("compare"), data.get("value"), data.get("market")
    owner = bool(data.get("owner_facing"))
    if not (cmp_ or val or mkt):
        raise ValueError("Run the comps (or the value estimate) first, then download the report.")
    if owner:
        val = None
        if not cmp_:
            raise ValueError("An owner-facing report needs the rent comps. Click Get comps first.")
    subj = {}
    for src in (((cmp_ or {}).get("sources") or {}).get("rentcast"), val):
        if src and src.get("subject"):
            subj = src["subject"]
            break
    address = subj.get("formattedAddress") or data.get("address") or "Property"
    today = datetime.date.today().strftime("%B %-d, %Y")
    title = "Rental Market Analysis" if owner else "Rent Comps Report"
    who = (data.get("prepared_for") or "").strip()

    def on_page(cv, doc):
        y = H - 36
        if os.path.exists(LOGO):
            lw, lh = 160, 160 * 303 / 1009
            cv.drawImage(LOGO, M, y - lh, width=lw, height=lh, mask="auto")
        else:
            lh = 48
            cv.setFont("Helvetica-Bold", 14); cv.setFillColor(INK); cv.drawString(M, y - 30, "Doss & Spaulding Properties")
        cv.setFont("Helvetica", 9); cv.setFillColor(MUTED)
        right = title + (" · Prepared for %s" % who if who else ("" if owner else " · Internal"))
        cv.drawRightString(W - M, y - lh / 2 - 3, right)
        cv.setStrokeColor(GOLD); cv.setLineWidth(1.5); cv.line(M, HEADER_BOTTOM, W - M, HEADER_BOTTOM)
        cv.setStrokeColor(RULE); cv.setLineWidth(0.75); cv.line(M, 44, W - M, 44)
        cv.setFont("Helvetica", 8.5); cv.setFillColor(MUTED)
        cv.drawString(M, 30, CONTACT)
        cv.drawRightString(W - M, 30, "Market data as of %s · Page %d" % (today, doc.page))

    doc = BaseDocTemplate(path, pagesize=letter, title="%s - %s" % (title, address), author="Doss & Spaulding Properties")
    frame = Frame(M, 56, CW, HEADER_BOTTOM - 14 - 56, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=on_page)])

    story = [Paragraph(escape(title.upper()), ST["kicker"]), Paragraph(escape(address), ST["title"])]
    if subj:
        line = _subject_line(subj)
        if subj.get("lastSalePrice") and not owner:
            line += " · last sold %s for %s" % (_txt(subj.get("lastSaleDate")), money(subj["lastSalePrice"]))
        story.append(_p(line, "sub"))
    story.append(Spacer(1, 12))
    if cmp_:
        _rent_section(story, cmp_, owner)
    if val:
        if cmp_:
            story.append(PageBreak())   # the value estimate always starts its own page, apart from the rent comps
        _value_section(story, val)
    if mkt:
        _market_section(story, mkt, owner)
    story.append(_p("Rents shown are advertised asking rents from listings, not signed leases, and assume average "
                    "condition. Condition, updates and days on market matter more than any one number." +
                    ("" if owner else " Sources: RentCast and Rentometer."), "note"))
    doc.build(story)
    return path
