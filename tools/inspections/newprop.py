"""New-property data: when a "D&S New Vacant Property Inspection" or "D&S New Occupied Property Inspection" is
completed, read the HVAC filter sizes and locations, the water shutoff location and the appliances (brand, model,
serial, gas or electric) and put them on the Rentvine unit.

Sources, in order of trust:
  1. The report PDF that RentCheck syncs to Rentvine. Its photos include the appliance data plates, which carry the
     real model and serial numbers (the "Model Number" answers are often a brand name or a misread label).
     Claude reads the relevant pages (filters, water shutoff, kitchen appliances, laundry, HVAC, water heater).
  2. The typed answers in RentCheck (GET /v2/inspections/{id}/features), passed to Claude alongside the PDF and
     used alone when the PDF hasn't synced after PDF_WAIT_HOURS.

Where it goes in Rentvine:
  - Unit custom fields (category "Unit Information"): Filter 1-3 Size, Filter 1-3 Location, Water Shutoff Location.
    GET/POST /custom-fields/values/6/{unitID} (6 = unit for custom fields).
  - Appliance records: GET/POST /properties/{propertyID}/units/{unitID}/appliances. Gas or electric goes in the
    appliance description ("Gas" / "Electric").

Modes (setting newprop_mode): off; review (default: every proposal waits on the Inspections page for a person to
check and apply it); auto (fills blank fields and adds missing appliances right away; anything that would
overwrite a value already in Rentvine still waits for review).
"""
import os, io, re, json, base64, datetime, urllib.request, urllib.error
from . import rentcheck, rv, store, rules
from .. import claude_model

TEMPLATE_RX = re.compile(r"new\s+(vacant|occupied)\s+property", re.I)
PDF_WAIT_HOURS = int(os.getenv("NEWPROP_PDF_WAIT_HOURS", "48"))
MODEL = claude_model.configured("INSPECTIONS_EXTRACT_MODEL", "INSPECTIONS_CHAT_MODEL")  # None = newest Sonnet
UNIT_FIELD_OBJECT = 6          # custom-field object type for units
FILTER_SLOTS = (1, 2, 3, 4)    # Filter 4 Size / Location added Dec 2026 (the Make-Ready captures up to 4)
FIELDS = [n for i in FILTER_SLOTS for n in ("Filter %d Size" % i, "Filter %d Location" % i)] + ["Water Shutoff Location"]
APPLIANCE_TYPES = {2: "Dryer", 3: "Washer", 4: "Washer Dryer Combo", 5: "Dishwasher", 6: "Garbage Disposal",
                   7: "HVAC", 8: "Microwave", 9: "Oven", 10: "Refrigerator", 11: "Stove", 12: "Sump Pump",
                   13: "Water Heater", 14: "Other", 15: "Furnace", 16: "Central Air Conditioning",
                   17: "Window Air Conditioner"}
PAGE_RX = re.compile(r"air filter|water shut|fridge|refrigerat|freezer|oven|stove|range|microwave|dishwash|"
                     r"disposal|washer|dryer|hvac|furnace|water heater|thermostat|model number|serial", re.I)
MAX_PAGES = 60


def mode():
    m = store.get("newprop_mode")
    return m if m in ("off", "review", "auto") else "review"


def is_new_property(template_name):
    return bool(TEMPLATE_RX.search(template_name or ""))


# ---------- reading the inspection ----------
def answers(inspection_id):
    """The typed answers that matter, from RentCheck: [{section, feature, question, answer, notes}]."""
    out = []
    keep = re.compile(r"filter|shut|fridge|refrig|freezer|oven|stove|range|microwave|dishwash|disposal|washer|"
                      r"dryer|hvac|furnace|heater|thermostat", re.I)
    for f in rentcheck.features(inspection_id):
        name, sec = f.get("name") or "", (f.get("section") or {}).get("name") or ""
        if not (keep.search(name) or keep.search(sec)):
            continue
        if f.get("not_applicable"):
            out.append({"section": sec, "feature": name, "question": "", "answer": "not applicable", "notes": ""})
            continue
        resp = f.get("responses") or []
        for i, q in enumerate(f.get("questions") or []):
            title = (q.get("title") or "").strip()
            a = resp[i] if i < len(resp) else ""
            a = a if isinstance(a, str) else json.dumps(a)
            if re.search(r"outlet|clean|properly|damage|free from|changed within|work", title, re.I):
                continue
            out.append({"section": sec, "feature": name, "question": title, "answer": a.strip(),
                        "notes": (f.get("notes") or "").strip()})
        if not f.get("questions") and f.get("notes"):
            out.append({"section": sec, "feature": name, "question": "", "answer": "", "notes": f["notes"].strip()})
    return out


def find_pdf(address, template, completed):
    """The final report PDF in Rentvine for this inspection (completed or approved), or None."""
    from .schedule import norm_address
    key = norm_address(address)
    best = None
    for f in rv.inspection_files(limit=400):
        p = f["parsed"]
        if not p["final"] or norm_address(p["address"]) != key:
            continue
        if not TEMPLATE_RX.search(p.get("template") or ""):
            continue
        if completed and p.get("date") and abs((datetime.date.fromisoformat(p["date"]) -
                                                 datetime.date.fromisoformat(completed[:10])).days) > 10:
            continue
        if not best or f["created"] > best["created"]:
            best = f
    return best


def download_pdf(file_id):
    """Bytes of a Rentvine file (GET /files/{id}/download; follows the redirect to storage)."""
    url = "https://%s.rentvine.com/api/manager/files/%s/download" % (rv.base.ACCOUNT, int(file_id))
    auth = base64.b64encode(("%s:%s" % (rv.base.KEY, rv.base.SECRET)).encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + auth, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
        ctype = r.headers.get("Content-Type", "")
    if data[:4] != b"%PDF":
        # some accounts answer with JSON holding a signed link
        try:
            link = json.loads(data.decode()).get("url") or json.loads(data.decode()).get("downloadUrl")
        except Exception:
            link = None
        if not link:
            raise RuntimeError("Rentvine didn't return a PDF (%s)" % ctype)
        with urllib.request.urlopen(link, timeout=120) as r:
            data = r.read()
    return data


def trim_pdf(data, max_pages=MAX_PAGES, max_px=1400, quality=70):
    """Only the pages about filters, the water shutoff and appliances (plus the page after each, where the
    photos often land), with the photos shrunk so the request stays small. Returns (bytes, kept, total)."""
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(io.BytesIO(data))
    total = len(reader.pages)
    keep = []
    for i, page in enumerate(reader.pages):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if PAGE_RX.search(text):
            for j in (i, i + 1):
                if j < total and j not in keep:
                    keep.append(j)
    keep = sorted(keep)[:max_pages] or list(range(min(total, max_pages)))
    writer = PdfWriter()
    for i in keep:
        writer.add_page(reader.pages[i])
    try:
        from PIL import Image
        for page in writer.pages:
            for img in page.images:
                try:
                    im = img.image
                    if max(im.size) > max_px:
                        im.thumbnail((max_px, max_px))
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    img.replace(im, quality=quality)
                except Exception:
                    continue
    except ImportError:
        pass
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue(), len(keep), total


# ---------- Claude ----------
EXTRACT_TOOL = {
    "name": "record_property_data",
    "description": "Record what the inspection shows about this unit's filters, water shutoff and appliances.",
    "input_schema": {"type": "object", "required": ["filters", "water_shutoff", "appliances"], "properties": {
        "filters": {"type": "array", "description": "HVAC return-air filters, in the report's order (Air Filter #1, "
                    "#2, #3). Skip filters with neither a size nor a location.", "items": {
            "type": "object", "properties": {
                "size": {"type": "string", "description": "Like 20x20x1. Add the thickness only if the report or a "
                         "photo shows it. Empty if unknown (e.g. 'could not reach')."},
                "location": {"type": "string", "description": "Short and clear, e.g. 'Upstairs hallway ceiling'."}}}},
        "water_shutoff": {"type": "string", "description": "Where the main water shutoff is, short and clear."},
        "appliances": {"type": "array", "items": {"type": "object", "required": ["type"], "properties": {
            "type": {"type": "string", "enum": list(APPLIANCE_TYPES.values())},
            "brand": {"type": "string"},
            "model": {"type": "string", "description": "Exactly as printed on the data plate. Empty if not "
                      "visible. Never a phone number, a brand name or label text."},
            "serial": {"type": "string", "description": "Exactly as printed on the data plate. Empty if not "
                       "visible."},
            "fuel": {"type": "string", "enum": ["gas", "electric", "unknown"], "description": "For furnaces, "
                     "HVAC, water heaters, stoves/ovens/ranges and dryers. 'unknown' when the report and "
                     "photos don't show it."},
            "evidence": {"type": "string", "description": "What this is based on, e.g. 'data plate photo, "
                         "Kitchen > Dishwasher' or 'typed answer only'."},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}}},
        "notes": {"type": "string", "description": "Anything staff should double-check, in one or two short "
                  "sentences. Empty if nothing."}}}}

PROMPT = """This is a rental property inspection from RentCheck for {address} ({template}, completed {completed}).
Fill in record_property_data for the property manager's records.

Rules:
- Read model and serial numbers from the data-plate photos when they're there; they beat the typed "Model Number"
  answers, which are often a brand name or a misread label. Copy characters exactly. If a plate is blurry or not
  shown, leave model/serial empty rather than guess.
- One appliance per physical unit. A range (oven with cooktop) is one "Stove". A separate wall oven is "Oven"
  and a separate cooktop is "Stove". The outdoor condenser is "Central Air Conditioning"; an indoor gas or
  electric furnace/air handler is "Furnace"; a heat pump system can be "HVAC".
- Gas vs electric: look for gas burners/grates, a gas line or flue, a pilot or gas valve, "natural gas"/"LP" on
  plates; electric coils/glass tops, heating elements, kW ratings. Say unknown when it isn't clear.
- Include only appliances that belong to the property. If a "Who owns the washer/dryer?" answer says Tenant (or
  "No washer"/"No dryer"), leave that appliance out. Otherwise, in an occupied property, include a washer/dryer only
  if nothing suggests it's the tenant's, and mention it in notes.
- Use the typed "gas or electric" answers for fuel when they're there. "Heat pump" for the outdoor unit means the
  heat is electric (type "HVAC").
- Filters: keep the report's order and words for the location, cleaned up (capitalized, no trailing period).

Typed answers from the inspection:
{answers}
"""


def extract(address, template, completed, answer_rows, pdf_bytes=None):
    import anthropic
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY isn't set on the hub.")
    lines = "\n".join("- %s > %s%s: %s%s" % (a["section"], a["feature"], (" | " + a["question"]) if a["question"]
                                              else "", a["answer"] or "(blank)",
                                              (" [notes: %s]" % a["notes"]) if a["notes"] else "")
                      for a in answer_rows) or "(none)"
    content = []
    if pdf_bytes:
        content.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                        "data": base64.b64encode(pdf_bytes).decode()}})
    content.append({"type": "text", "text": PROMPT.format(address=address, template=template,
                                                          completed=completed, answers=lines)})
    client = anthropic.Anthropic()
    msg = claude_model.create(client, MODEL, max_tokens=4000, tools=[EXTRACT_TOOL],
                                 tool_choice={"type": "tool", "name": "record_property_data"},
                                 messages=[{"role": "user", "content": content}])
    for block in msg.content:
        if getattr(block, "type", "") == "tool_use":
            return block.input
    raise RuntimeError("Claude didn't return the property data.")


# ---------- Rentvine ----------
_UNITS = {"at": 0.0, "rows": None}


def _units_export(max_age=300):
    """All Rentvine units (one export call), reused for a few minutes: the Make-Ready finish screen checks the
    address as it's typed."""
    import time
    if _UNITS["rows"] is None or time.time() - _UNITS["at"] > max_age:
        _UNITS["rows"] = list(rv._items(rv._get("/properties/units/export", {"pageSize": 2000})))  # default page is 25
        _UNITS["at"] = time.time()
    return _UNITS["rows"]


def unit_for(rc_property):
    """(propertyID, unitID, address) in Rentvine for a RentCheck unit, from its Rentvine sync id."""
    sync = str((rc_property.get("sync_data") or {}).get("id") or "")
    m = re.match(r"unit-(\d+)$", sync)
    from .schedule import norm_address
    key = norm_address("%s %s" % (rc_property.get("address") or "", rc_property.get("address_2") or ""))
    loose = []
    for it in _units_export():
        u, p = it.get("unit") or {}, it.get("property") or {}
        hit = (str(p.get("propertyID") or u.get("propertyID")), str(u.get("unitID")), u.get("address"))
        if m and str(u.get("unitID")) == m.group(1):
            return hit
        if not m:
            full = norm_address("%s %s" % (u.get("address") or "", u.get("address2") or ""))
            if full == key:
                return hit
            if _no_suffix(full) == _no_suffix(key):
                loose.append(hit)
    # Typed addresses often leave off the street type ("5401 Guida" for 5401 Guida Drive, Dec 18 2026):
    # accept that only when exactly one Rentvine unit matches.
    if not m and len(loose) == 1:
        return loose[0]
    return None, None, None


_STREET_TYPES = {"dr", "st", "ave", "rd", "ln", "ct", "cir", "pl", "blvd", "pkwy", "trl", "ter", "way", "hwy", "loop",
                 "run", "pt", "sq", "xing", "drive", "street", "avenue", "road", "lane", "court", "circle", "place",
                 "boulevard", "parkway", "trail", "terrace", "highway"}


def _no_suffix(norm):
    """'5401 guida dr' -> '5401 guida'; keeps a unit after the street type ('1010 idlewood dr b' -> '1010 idlewood b')."""
    return " ".join(w for w in norm.split() if w not in _STREET_TYPES)


def unit_fields(unit_id):
    """{field name: (customFieldID, categoryID, value)} for the unit's custom fields."""
    out = {}
    for cat in rv._get("/custom-fields/values/%d/%s" % (UNIT_FIELD_OBJECT, int(unit_id))) or []:
        for f in cat.get("fields") or []:
            out[(f.get("name") or "").strip()] = (str(f.get("customFieldID")), str(cat.get("customFieldCategoryID")),
                                                  f.get("value") or "")
    return out


def unit_appliances(property_id, unit_id):
    rows = rv._get("/properties/%s/units/%s/appliances" % (int(property_id), int(unit_id))) or []
    out = []
    for r in rows if isinstance(rows, list) else rv._items(rows):
        a = r.get("appliance") if isinstance(r, dict) and "appliance" in r else r
        out.append({"id": str(a.get("applianceID")), "type_id": int(a.get("applianceTypeID") or 14),
                    "brand": a.get("brand") or "", "model": a.get("modelNumber") or "",
                    "serial": a.get("serialNumber") or "", "description": a.get("description") or ""})
    return out


def _norm(v):
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


def _fuel_text(f):
    return {"gas": "Gas", "electric": "Electric", "heat pump": "Heat pump"}.get((f or "").lower(), "")


def _type_id(name):
    for k, v in APPLIANCE_TYPES.items():
        if v.lower() == (name or "").lower():
            return k
    return 14


# ---------- the proposal ----------
_STOP = {"the", "in", "of", "a", "an", "on", "at", "from", "by", "near", "to", "for", "and", "house", "home",
         "unit", "located", "is", "it", "across"}
_SYN = {"stairs": "stair", "stairwell": "stair", "stairway": "stair", "staircase": "stair", "master": "primary",
        "hall": "hallway", "closet": "closet", "upstairs": "upstairs", "2nd": "second", "1st": "first"}


def _words(text):
    out = set()
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w in _STOP:
            continue
        w = _SYN.get(w, w)
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def similar_text(a, b, threshold=0.6):
    """Same place described differently ("Stairwell" / "Above stairs")? Overlap of the meaningful words,
    relative to the shorter description."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / float(min(len(wa), len(wb))) >= threshold


def _dims(size):
    """'20x20x1' -> ('20', '20', '1'); '20 x 20' -> ('20', '20', '')."""
    nums = re.findall(r"\d+(?:\.\d+)?", size or "")
    return (nums + ["", "", ""])[:3] if len(nums) >= 2 else None


def same_size(a, b):
    da, db = _dims(a), _dims(b)
    if not da or not db:
        return _norm(a) == _norm(b)
    return sorted(da[:2]) == sorted(db[:2]) and (not da[2] or not db[2] or da[2] == db[2])


def _field_item(name, cur, new, size=False):
    cur = cur or ""
    if not new:
        return None
    if not cur.strip():
        action = "set"
    elif (same_size(cur, new) if size else (_norm(cur) == _norm(new) or similar_text(cur, new))):
        action = "same"
    else:
        action = "replace"
    return {"field": name, "current": cur, "proposed": new, "action": action}


def _match_filters(found, current):
    """Pair each filter from the report with the Rentvine slot that describes the same filter (same size or
    same place), whatever order staff entered them in. Unpaired filters go into empty slots, known sizes first.
    Returns {slot number: filter}."""
    slots = {i: {"size": current.get("Filter %d Size" % i, ""), "location": current.get("Filter %d Location" % i, "")}
             for i in FILTER_SLOTS}
    pairs, free = {}, list(FILTER_SLOTS)
    scored = []
    for fi, f in enumerate(found):
        for i, sl in slots.items():
            if not (sl["size"] or sl["location"]):
                continue
            score = 0
            if f.get("size") and sl["size"] and same_size(f["size"], sl["size"]):
                score += 2
            if f.get("location") and sl["location"] and similar_text(f["location"], sl["location"]):
                score += 2
            if score:
                scored.append((-score, fi, i))
    used_f = set()
    for _, fi, i in sorted(scored):
        if fi in used_f or i not in free:
            continue
        pairs[i] = found[fi]
        used_f.add(fi)
        free.remove(i)
    rest = sorted([f for fi, f in enumerate(found) if fi not in used_f], key=lambda f: not f.get("size"))
    empty = [i for i in free if not (slots[i]["size"] or slots[i]["location"])]
    for f, i in zip(rest, empty):
        pairs[i] = f
    leftover = rest[len(empty):]
    return pairs, leftover


def propose(extracted, current_fields, current_appliances):
    """Field and appliance changes for review. Each item has an action: set (Rentvine is blank), replace
    (Rentvine has something else), same (already matches), create / update (appliances)."""
    cur = {k: (v[2] if isinstance(v, (tuple, list)) else v) or "" for k, v in current_fields.items()}
    found = [{"size": (f.get("size") or "").strip(), "location": (f.get("location") or "").strip()}
             for f in (extracted.get("filters") or []) if (f.get("size") or f.get("location"))]
    pairs, leftover = _match_filters(found, cur)
    fields = []
    for i in FILTER_SLOTS:
        f = pairs.get(i)
        if not f:
            continue
        for kind in ("Size", "Location"):
            name = "Filter %d %s" % (i, kind)
            item = _field_item(name, cur.get(name, ""), f[kind.lower()], size=(kind == "Size"))
            if item:
                item["available"] = name in current_fields
                fields.append(item)
    shut = (extracted.get("water_shutoff") or "").strip()
    item = _field_item("Water Shutoff Location", cur.get("Water Shutoff Location", ""), shut)
    if item:
        item["available"] = "Water Shutoff Location" in current_fields
        fields.append(item)
    notes = extracted.get("notes") or ""
    if leftover:
        notes = (notes + " " if notes else "") + "More than %d filters in the report; not placed: %%s." % len(FILTER_SLOTS) % "; ".join(
            " ".join(x for x in (f["size"], f["location"]) if x) for f in leftover)
    apps, used = [], set()
    for a in extracted.get("appliances") or []:
        tid = _type_id(a.get("type"))
        item = {"type_id": tid, "type": APPLIANCE_TYPES.get(tid, "Other"), "brand": (a.get("brand") or "").strip(),
                "model": (a.get("model") or "").strip(), "serial": (a.get("serial") or "").strip(),
                "description": _fuel_text(a.get("fuel")), "evidence": a.get("evidence") or "",
                "confidence": a.get("confidence") or ""}
        match = next((c for c in current_appliances if c["id"] not in used and
                      ((item["model"] and _norm(c["model"]) == _norm(item["model"])) or c["type_id"] == tid)), None)
        if match:
            used.add(match["id"])
            fill = {k: item[k] for k in ("brand", "model", "serial", "description") if item[k] and not match[k]}
            differ = [k for k in ("brand", "model", "serial") if item[k] and match[k] and
                      _norm(item[k]) != _norm(match[k])]
            item.update(appliance_id=match["id"], current={k: match[k] for k in ("brand", "model", "serial",
                                                                                   "description")})
            item["action"] = "update" if fill else "same"
            item["fill"] = fill
            if differ:
                item["differs"] = differ
        else:
            item["action"] = "create"
        apps.append(item)
    return {"fields": fields, "appliances": apps, "notes": notes}


# ---------- applying ----------
def apply(review, only=None, author=""):
    """Write the selected items to Rentvine. `only`: {"fields": [names], "appliances": [indexes]} with optional
    edited values; None = every item that isn't 'same'. Returns what was written."""
    prop = review["proposal"]
    unit_id, property_id = review["unit_id"], review["property_id"]
    written, errors = [], []
    sel_fields = {f["field"]: f for f in prop["fields"] if f["action"] in ("set", "replace")}
    if only is not None:
        edits = {e["field"]: e for e in only.get("fields") or []}
        sel_fields = {k: dict(v, proposed=edits[k].get("proposed", v["proposed"])) for k, v in sel_fields.items()
                      if k in edits}
    if sel_fields:
        cur = unit_fields(unit_id)
        by_cat = {}
        for name, f in sel_fields.items():
            if name not in cur:
                errors.append("Rentvine has no '%s' field on this unit" % name)
                continue
            fid, cat, _ = cur[name]
            by_cat.setdefault(cat, []).append((fid, name, f["proposed"]))
        for cat, items in by_cat.items():
            body = {fid: value for fid, _, value in items}
            body["customFieldCategoryID"] = cat
            status, resp = rv._send("POST", "/custom-fields/values/%d/%s" % (UNIT_FIELD_OBJECT, int(unit_id)), body)
            if status >= 300:
                errors.append("Unit fields: Rentvine said %s %s" % (status, str(resp)[:200]))
            else:
                written += ["%s: %s" % (name, value) for _, name, value in items]
    idxs = [i for i, a in enumerate(prop["appliances"]) if a["action"] in ("create", "update")]
    edits = {}
    if only is not None:
        edits = {int(e["index"]): e for e in only.get("appliances") or []}
        idxs = [i for i in idxs if i in edits]
    existing = unit_appliances(property_id, unit_id) if idxs else []
    for i in idxs:
        a = dict(prop["appliances"][i])
        if a["action"] == "create" and any(
                (a.get("serial") and _norm(e["serial"]) == _norm(a["serial"])) or
                (a.get("model") and _norm(e["model"]) == _norm(a["model"])) or
                (e["type_id"] == a["type_id"] and (not a.get("model") or not e["model"]))
                for e in existing):
            continue                     # already in Rentvine (e.g. added from the unit-data fill since this review)
        for k in ("brand", "model", "serial", "description"):
            if k in edits.get(i, {}):
                a[k] = edits[i][k]
        body = {"applianceTypeID": str(a["type_id"]), "brand": a["brand"], "modelNumber": a["model"],
                "serialNumber": a["serial"], "description": a["description"]}
        if a["action"] == "update":
            body = {k: v for k, v in body.items() if v and k != "applianceTypeID"}
            fills = {"brand": "brand", "modelNumber": "model", "serialNumber": "serial", "description": "description"}
            body = {k: v for k, v in body.items() if not (a.get("current") or {}).get(fills[k])}
            if not body:
                continue
            path = "/properties/%s/units/%s/appliances/%s" % (int(property_id), int(unit_id), int(a["appliance_id"]))
        else:
            path = "/properties/%s/units/%s/appliances" % (int(property_id), int(unit_id))
        status, resp = rv._send("POST", path, body)
        if status >= 300:
            errors.append("%s: Rentvine said %s %s" % (a["type"], status, str(resp)[:200]))
        else:
            written.append("%s %s: %s" % ("Added" if a["action"] == "create" else "Updated", a["type"],
                                         " / ".join(x for x in (a["brand"], a["model"], a["serial"],
                                                                a["description"]) if x)))
    status = "applied" if written and not errors else ("partial" if written else ("failed" if errors else "applied"))
    store.update_newprop(review["inspection_id"], status=status, applied={"written": written, "errors": errors,
                                                                         "by": author,
                                                                         "at": store._now()})
    store.log("newprop", "%s: wrote %d item%s to Rentvine%s" % (
        review["address"], len(written), "" if len(written) == 1 else "s",
        (" (%d failed: %s)" % (len(errors), "; ".join(errors)[:200])) if errors else ""),
        ok=not errors, ref=review["inspection_id"])
    return {"written": written, "errors": errors, "status": status}


# ---------- the hourly step ----------
def process(insp_row, force=False):
    """Build (or rebuild) the proposal for one RentCheck inspection row."""
    s = rentcheck.summary(insp_row)
    iid = s["id"]
    have = store.newprop_for(iid)
    if have and have["status"] not in ("waiting_pdf", "failed") and not force:
        return have
    rc_prop = rentcheck._data(rentcheck.get("/v1/units/%s" % (insp_row.get("property") or {}).get("id"))) or {}
    property_id, unit_id, rv_addr = unit_for(rc_prop or insp_row.get("property") or {})
    address = "%s%s" % (s.get("address") or "", (" " + s["unit"]) if s.get("unit") else "")
    completed = (s.get("approved") or s.get("completed") or "")[:10]
    base = {"inspection_id": iid, "address": address, "template": s.get("template") or "",
            "completed": completed, "unit_id": unit_id or "", "property_id": property_id or "", "url": s.get("url")}
    if not unit_id:
        store.save_newprop(dict(base, status="failed", detail="No matching unit in Rentvine"))
        return store.newprop_for(iid)
    pdf = find_pdf(s.get("address") or address, s.get("template"), completed)
    pdf_bytes, source, detail = None, "answers", ""
    if pdf:
        try:
            raw = download_pdf(pdf["file_id"])
            pdf_bytes, kept, total = trim_pdf(raw)
            source, detail = "pdf", "Read %d of %d report pages (photos included)" % (kept, total)
            if len(pdf_bytes) > 28 * 1024 * 1024:
                pdf_bytes, kept, total = trim_pdf(raw, max_pages=30, max_px=1000, quality=55)
                detail = "Read %d of %d report pages (photos shrunk)" % (kept, total)
        except Exception as e:
            pdf_bytes, detail = None, "Couldn't read the PDF (%s); used the typed answers" % e
    else:
        done_at = datetime.datetime.fromisoformat(completed) if completed else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        if (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - done_at).total_seconds() < PDF_WAIT_HOURS * 3600 and not force:
            store.save_newprop(dict(base, status="waiting_pdf", detail="Waiting for the report PDF to sync to "
                                                                       "Rentvine"))
            return store.newprop_for(iid)
        detail = "The report PDF isn't in Rentvine; used the typed answers only"
    rows = answers(iid)
    extracted = extract(address, s.get("template"), completed, rows, pdf_bytes)
    proposal = propose(extracted, unit_fields(unit_id), unit_appliances(property_id, unit_id))
    proposal["source"], proposal["source_detail"] = source, detail
    proposal["pdf_file_id"] = (pdf or {}).get("file_id")
    store.save_newprop(dict(base, status="pending", proposal=proposal, detail=detail))
    pending = sum(1 for f in proposal["fields"] if f["action"] != "same") + \
        sum(1 for a in proposal["appliances"] if a["action"] != "same")
    store.log("newprop", "%s: %d item%s to enter in Rentvine from the %s (%s)" % (
        address, pending, "" if pending == 1 else "s", s.get("template"), source), ref=iid)
    return store.newprop_for(iid)


def auto_apply(rev):
    """Auto mode: fill blank fields and add or complete appliances; anything that would overwrite a value
    already in Rentvine stays for review."""
    safe = {"fields": [{"field": f["field"]} for f in rev["proposal"]["fields"] if f["action"] == "set"],
            "appliances": [{"index": i} for i, a in enumerate(rev["proposal"]["appliances"])
                           if a["action"] in ("create", "update")]}
    res = {"written": [], "errors": [], "status": "applied"}
    if safe["fields"] or safe["appliances"]:
        res = apply(rev, only=safe, author="auto")
        left = [f for f in rev["proposal"]["fields"] if f["action"] == "replace"]
        if left and res["status"] != "failed":
            store.update_newprop(rev["inspection_id"], status="partial")
    return res


def from_makeready(job, address, completed, summary, author=""):
    """A completed Make-Ready Inspection (DS Tools): its typed unit data -> the same Rentvine proposal as a
    RentCheck new-property report, then applied like the setting says (auto = blanks filled right away)."""
    iid = "mr-%s" % job
    street = (address or "").split(",")[0].strip()
    base = {"inspection_id": iid, "address": address, "template": "Make-Ready Inspection (DS Tools)",
            "completed": (completed or "")[:10], "url": "/makeready/"}
    m = mode()
    if m == "off":
        return {"status": "off", "detail": "Rentvine data entry is switched off in Inspections > Automation."}
    if not rv.configured():
        return {"status": "failed", "detail": "Rentvine isn't connected"}
    property_id, unit_id, _ = unit_for({"address": street})
    if not unit_id:
        store.save_newprop(dict(base, status="failed", detail="No Rentvine unit matches '%s'" % street))
        return store.newprop_for(iid)
    appl = []
    for a in summary.get("appliances") or []:
        if a.get("none") or a.get("notfound") or not (a.get("model") or a.get("brand") or a.get("serial") or a.get("fuel")):
            continue
        typ = "HVAC" if (a["type"] == "Furnace" and (a.get("fuel") or "").lower() == "heat pump") else a["type"]
        appl.append({"type": typ, "brand": a.get("brand") or "", "model": a.get("model") or "",
                     "serial": a.get("serial") or "", "fuel": (a.get("fuel") or "").lower(),
                     "evidence": "Make-Ready label photo", "confidence": "high" if a.get("model") else "low"})
    extracted = {"filters": summary.get("filters") or [], "water_shutoff": summary.get("water_shutoff") or "",
                 "appliances": appl, "notes": ""}
    proposal = propose(extracted, unit_fields(unit_id), unit_appliances(property_id, unit_id))
    proposal["source"], proposal["source_detail"] = "makeready", "Typed in the Make-Ready Inspection by %s" % (author or "the inspector")
    store.save_newprop(dict(base, unit_id=unit_id, property_id=property_id, status="pending", proposal=proposal,
                            detail=proposal["source_detail"]))
    rev = store.newprop_for(iid)
    if m == "auto":
        res = auto_apply(rev)
        store.log("newprop", "%s: Make-Ready data, wrote %d item%s to Rentvine" % (
            address, len(res["written"]), "" if len(res["written"]) == 1 else "s"), ok=not res["errors"], ref=iid)
    return store.newprop_for(iid)


def run(days=14):
    """Hourly: find completed new-property inspections and build proposals; in auto mode apply the safe part."""
    m = mode()
    if m == "off":
        return {"mode": m}
    if not rentcheck.configured() or not rv.configured():
        return {"mode": m, "skipped": "RentCheck or Rentvine isn't connected"}
    since = store.get("newprop_since")
    if not since:
        since = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        store.set("newprop_since", since)
    rows = [r for r in rentcheck.list_inspections(completed_from=since, page_size=100, max_pages=5)
            if is_new_property((r.get("inspection_template") or {}).get("name"))]
    built, applied, errors = 0, 0, []
    for r in rows:
        before = store.newprop_for(r.get("id"))
        if before and before["status"] not in ("waiting_pdf", "failed"):
            continue
        if before and before["status"] == "failed" and before.get("updated") and \
                (datetime.datetime.now(datetime.timezone.utc) -
                 datetime.datetime.fromisoformat(before["updated"])).total_seconds() < 6 * 3600:
            continue                                   # failed recently: try again in a few hours, not every hour
        try:
            rev = process(r)
            if rev and rev["status"] == "pending":
                built += 1
                if m == "auto":
                    applied += len(auto_apply(rev)["written"])
        except Exception as e:
            errors.append("%s: %s" % ((r.get("property") or {}).get("address"), e))
            store.save_newprop({"inspection_id": r.get("id"), "address": (r.get("property") or {}).get("address")
                                or "", "template": (r.get("inspection_template") or {}).get("name") or "",
                                "status": "failed", "detail": str(e)[:300]})
            store.log("newprop", "Couldn't read %s: %s" % ((r.get("property") or {}).get("address"), e), ok=False,
                      ref=r.get("id"))
    return {"mode": m, "inspections": len(rows), "built": built, "applied": applied, "errors": errors}
