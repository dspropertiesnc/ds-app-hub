"""Fill in missing Rentvine unit data from the RentCheck inspections already on file.

For every active Rentvine unit, see what's blank: Filter 1-3 Size and Location, Water Shutoff Location (plus any
other "Unit Information" fields named in the backfill_extra_fields setting) and appliances with no brand, model,
serial or gas/electric note. Then read the unit's completed RentCheck inspections, newest first, with the same
Claude extraction the new-property step uses (report PDF with photos, plus the typed answers), and fill only the
blanks:

  - A field or appliance detail that already has a value in Rentvine is never changed.
  - Newer inspections win: an older report only fills what the newer ones left blank.
  - A new filter slot or a new appliance only comes from the newest report that shows that kind of thing, or from a
    New Vacant/Occupied Property inspection (which inventories them on purpose). So an appliance replaced since an
    old report doesn't get added back.
  - Details from a report only go on an appliance when the brand, model and serial don't disagree with what's
    already known about it.

Steps (Inspections page, "Fill in missing unit data"):
  1. Check: reads Rentvine only and lists what's missing per unit.
  2. Read inspections: a dry run. Builds the list of fills; nothing is written.
  3. Apply: writes the fills (re-checking each field is still blank first) and records every change, so a unit
     can be undone.

The web worker restarts itself every ~60 requests, so progress is saved per unit and the scheduler picks an
interrupted run back up.
"""
import copy, datetime, json, os, re, threading, time, traceback
from concurrent.futures import ThreadPoolExecutor
from . import rentcheck, rv, store, newprop
from .. import claude_model

FIELDS = newprop.FIELDS
CORE_FIELDS = ["Filter 1 Size", "Filter 1 Location", "Water Shutoff Location"]
FUEL_TYPES = {2, 7, 9, 11, 13, 15}          # dryer, HVAC, oven, stove, water heater, furnace
MAX_READS = int(os.getenv("BACKFILL_MAX_READS", "3"))      # inspections read per unit
WORKERS = int(os.getenv("BACKFILL_WORKERS", "4"))
FAMILIES = {7: "hvac", 15: "hvac", 16: "hvac", 17: "hvac", 9: "cook", 11: "cook"}
NEW_PROP_RX = re.compile(r"new\s+(vacant|occupied)\s+property", re.I)

_state_lock = threading.Lock()
_runner = {"thread": None}
_runner_lock = threading.Lock()


# ---------- storage ----------
def _init():
    with store._lock, store._conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS backfill (
            unit_id TEXT PRIMARY KEY, property_id TEXT, address TEXT, status TEXT, missing TEXT, inspections TEXT,
            proposal TEXT, applied TEXT, detail TEXT, updated TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS extract_cache (
            inspection_id TEXT PRIMARY KEY, ts TEXT, data TEXT)""")


_JSON_COLS = ("missing", "inspections", "proposal", "applied")


def _row(r):
    d = dict(r)
    for k in _JSON_COLS:
        try:
            d[k] = json.loads(d[k]) if d.get(k) else None
        except ValueError:
            d[k] = None
    return d


def rows(status=None):
    _init()
    with store._conn() as c:
        q = "SELECT * FROM backfill"
        args = ()
        if status:
            q += " WHERE status IN (%s)" % ",".join("?" * len(status))
            args = tuple(status)
        return [_row(r) for r in c.execute(q + " ORDER BY address", args)]


def row(unit_id):
    _init()
    with store._conn() as c:
        r = c.execute("SELECT * FROM backfill WHERE unit_id=?", (str(unit_id),)).fetchone()
    return _row(r) if r else None


def _save(unit_id, **kw):
    _init()
    kw["updated"] = store._now()
    cols = ["unit_id"] + list(kw)
    vals = [str(unit_id)] + [json.dumps(v) if k in _JSON_COLS and v is not None else v for k, v in kw.items()]
    with store._lock, store._conn() as c:
        c.execute("INSERT INTO backfill(%s) VALUES(%s) ON CONFLICT(unit_id) DO UPDATE SET %s" % (
            ",".join(cols), ",".join("?" * len(cols)), ",".join("%s=excluded.%s" % (k, k) for k in kw)), vals)


def _cached(inspection_id):
    _init()
    with store._conn() as c:
        r = c.execute("SELECT data FROM extract_cache WHERE inspection_id=?", (str(inspection_id),)).fetchone()
    try:
        return json.loads(r["data"]) if r else None
    except ValueError:
        return None


def _cache(inspection_id, data):
    _init()
    with store._lock, store._conn() as c:
        c.execute("INSERT INTO extract_cache(inspection_id,ts,data) VALUES(?,?,?) ON CONFLICT(inspection_id) DO "
                  "UPDATE SET ts=excluded.ts, data=excluded.data", (str(inspection_id), store._now(),
                                                                     json.dumps(data)))


def state():
    try:
        d = json.loads(store.get("backfill_state") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _set_state(**kw):
    with _state_lock:
        s = state()
        s.update(kw)
        store.set("backfill_state", json.dumps(s))
        return s


def _add_usage(inp, out):
    with _state_lock:
        s = state()
        s["tokens_in"] = int(s.get("tokens_in") or 0) + int(inp or 0)
        s["tokens_out"] = int(s.get("tokens_out") or 0) + int(out or 0)
        store.set("backfill_state", json.dumps(s))


def extra_fields():
    try:
        v = json.loads(store.get("backfill_extra_fields") or "[]")
        return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []
    except ValueError:
        return []


def _stop_requested():
    return state().get("stop") is True


# ---------- what's missing ----------
def _fuel_known(desc):
    return bool(re.search(r"\b(gas|electric|propane|lp|heat pump)\b", desc or "", re.I))


def missing_for(fields, appliances):
    """What's blank on a unit. fields: {name: (id, cat, value)}; appliances: newprop.unit_appliances()."""
    targets = FIELDS + [f for f in extra_fields() if f not in FIELDS]
    blank = [f for f in targets if f in fields and not str(fields[f][2] or "").strip()]
    absent = [f for f in targets if f not in fields]
    gaps = []
    for a in appliances:
        need = [k for k in ("brand", "model", "serial") if not (a.get(k) or "").strip()]
        if a["type_id"] in FUEL_TYPES and not _fuel_known(a.get("description")):
            need.append("gas/electric")
        if need:
            gaps.append({"type": newprop.APPLIANCE_TYPES.get(a["type_id"], "Other"), "needs": need})
    core = [f for f in CORE_FIELDS + extra_fields() if f in blank]
    return {"blank": blank, "absent": absent, "core_blank": core, "appliances": len(appliances),
            "appliance_gaps": gaps, "all_fields": sorted(fields),
            "complete": bool(not core and appliances and not gaps)}


# ---------- RentCheck inspections per Rentvine unit ----------
def _active_units():
    out = []
    for it in rv._items(rv._get("/properties/units/export", {"pageSize": 2000})):
        u, p = it.get("unit") or {}, it.get("property") or {}
        if str(u.get("isActive", "1")) != "1" or str(p.get("isActive", "1")) != "1":
            continue
        addr = " ".join(x for x in ((u.get("address") or p.get("address") or "").strip(),
                                    (u.get("address2") or "").strip()) if x)
        out.append({"unit_id": str(u.get("unitID")), "property_id": str(p.get("propertyID") or u.get("propertyID")),
                    "address": addr})
    return out


def _inspections_by_unit(units, progress=None):
    """{rentvine unit id: [inspection summaries, newest first]} for every completed/approved RentCheck inspection."""
    from .schedule import norm_address
    rows_ = rentcheck.list_inspections(page_size=100, max_pages=20)
    try:
        cmap = json.loads(store.get("backfill_rc_map") or "{}")
    except ValueError:
        cmap = {}
    by_addr = {}
    for u in units:
        by_addr.setdefault(norm_address(u["address"]), u["unit_id"])
    out = {}
    for i, r in enumerate(rows_):
        prop = r.get("property") or {}
        pid = str(prop.get("id") or "")
        if pid and pid not in cmap:
            if progress and i % 10 == 0:
                progress("Matching RentCheck units to Rentvine (%d of %d inspections)" % (i, len(rows_)))
            rc = {}
            try:
                rc = rentcheck._data(rentcheck.get("/v1/units/%s" % pid)) or {}
            except Exception:
                rc = {}
            m = re.match(r"unit-(\d+)$", str((rc.get("sync_data") or prop.get("sync_data") or {}).get("id") or ""))
            if m:
                cmap[pid] = m.group(1)
            else:
                key = norm_address("%s %s" % (rc.get("address") or prop.get("address") or "",
                                              rc.get("address_2") or prop.get("address_2") or ""))
                cmap[pid] = by_addr.get(key) or ""
        uid = cmap.get(pid)
        if not uid:
            continue
        s = rentcheck.summary(r)
        out.setdefault(uid, []).append({"id": s["id"], "template": s.get("template") or "",
                                        "completed": (s.get("completed") or s.get("approved") or "")[:10],
                                        "address": s.get("address") or "", "unit": s.get("unit") or "",
                                        "url": s.get("url")})
    store.set("backfill_rc_map", json.dumps(cmap))
    for uid in out:
        out[uid].sort(key=lambda x: x["completed"], reverse=True)
    return out


# ---------- reading one inspection ----------
EXTRA_PROMPT = """
This report may be a move-in, move-out, turn or routine walkthrough rather than a new-property inspection, so many
answers won't be typed out. Read filter sizes printed on the filter frames in the photos and in the notes. Give a
filter location only when the report says it (feature name, note or answer) or the photo makes it plain. Leave the
water shutoff empty unless the report shows where it is. Don't guess; an empty answer is better than a wrong one.
"""


def _tool(extra):
    tool = copy.deepcopy(newprop.EXTRACT_TOOL)
    props = tool["input_schema"]["properties"]
    props["filters"]["items"]["properties"]["confidence"] = {"type": "string", "enum": ["high", "medium", "low"]}
    props["water_shutoff_confidence"] = {"type": "string", "enum": ["high", "medium", "low"]}
    if extra:
        props["other_fields"] = {"type": "array", "description": "Only these unit facts, and only when the report "
                                 "clearly shows them: " + ", ".join(extra), "items": {
                                     "type": "object", "required": ["field", "value"], "properties": {
                                         "field": {"type": "string", "enum": list(extra)},
                                         "value": {"type": "string"},
                                         "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}}}
    return tool


_pdf_index = {"files": None, "at": 0}
_pdf_lock = threading.Lock()


def _report_files():
    with _pdf_lock:
        if _pdf_index["files"] is None or time.time() - _pdf_index["at"] > 1800:
            _pdf_index["files"] = rv.inspection_files(limit=5000)
            _pdf_index["at"] = time.time()
        return _pdf_index["files"]


def _tkey(t):
    return re.sub(r"[^a-z]", "", (t or "").lower().replace("&", ""))


def find_pdf(insp):
    """The final report PDF in Rentvine for this RentCheck inspection, or None."""
    from .schedule import norm_address
    keys = {norm_address(insp["address"]), norm_address("%s %s" % (insp["address"], insp.get("unit") or ""))}
    best = None
    for f in _report_files():
        p = f["parsed"]
        if not p["final"] or norm_address(p["address"]) not in keys or _tkey(p.get("template")) != _tkey(insp["template"]):
            continue
        if insp["completed"] and p.get("date"):
            try:
                gap = abs((datetime.date.fromisoformat(p["date"]) - datetime.date.fromisoformat(insp["completed"])).days)
            except ValueError:
                gap = 0
            if gap > 10:
                continue
        if not best or f["created"] > best["created"]:
            best = f
    return best


PHOTO_RX = re.compile(r"filter|shut.?off|water heater|furnace|hvac|air handler|condenser|heat pump|a/?c unit|"
                      r"fridge|refrig|freezer|oven|stove|range|cooktop|microwave|dishwash|disposal|washer|dryer|"
                      r"appliance", re.I)
ROOM_RX = re.compile(r"laundry|utility|mechanical|garage|basement|crawl", re.I)
SKIP_RX = re.compile(r"wall|floor|ceiling|window|door|light|outlet|switch|cabinet|counter|sink|faucet|shelf|"
                     r"closet|paint|trim", re.I)
MAX_PHOTOS = int(os.getenv("BACKFILL_MAX_PHOTOS", "36"))


def feature_photos(inspection_id, per_feature=4, max_total=MAX_PHOTOS):
    """[(label, image url)] for the features that show filters, the water shutoff and appliances. RentCheck's v1
    features endpoint returns signed image links (the v2 one only gives storage paths)."""
    import urllib.parse
    d = rentcheck.get("/v1/inspections/%s/features" % urllib.parse.quote(str(inspection_id)), {"page_size": 500})
    feats = rentcheck._list(d, "features")
    picked = []
    for f in feats:
        sec = f.get("section") or {}
        secname = (sec.get("name_with_ordinal") or sec.get("label") or sec.get("name") or "") if isinstance(sec, dict) \
            else str(sec)
        name = f.get("name") or ""
        imgs = [u for u in f.get("images") or [] if isinstance(u, str) and u.startswith("http")]
        if not imgs or f.get("not_applicable") in (True, "true"):
            continue
        if PHOTO_RX.search(name):
            rank = 0 if re.search(r"filter|shut|heater|furnace|hvac|condenser|air handler", name, re.I) else 1
        elif ROOM_RX.search(secname) and not SKIP_RX.search(name):
            rank = 2
        else:
            continue
        picked.append((rank, "%s > %s" % (secname, name), imgs[:per_feature]))
    picked.sort(key=lambda x: x[0])
    out = []
    for _, label, imgs in picked:
        for i, u in enumerate(imgs):
            if len(out) >= max_total:
                return out
            out.append(("%s%s" % (label, (" (%d)" % (i + 1)) if len(imgs) > 1 else ""), u))
    return out


def _image_block(url, max_px=1200):
    import base64, io, urllib.request
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(url + sep + "fit=inside&width=%d&height=%d" % (max_px, max_px),
                                 headers={"User-Agent": "ds-tools"})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if max(im.size) > max_px:
            im.thumbnail((max_px, max_px))
        if im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=72)
        data = buf.getvalue()
    except Exception:
        pass
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(data).decode()}}


def _rentcheck_pdf(inspection_id):
    """The report PDF RentCheck keeps for the inspection, when its link can be downloaded."""
    import urllib.request, urllib.parse
    rec = rentcheck.get_inspection(inspection_id) or {}
    url = rec.get("pdf_report_location") or ""
    if not url.startswith("http"):
        return None
    parts = urllib.parse.urlsplit(url)
    url = urllib.parse.urlunsplit(parts._replace(path=urllib.parse.quote(parts.path)))
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ds-tools"}), timeout=120) as r:
        data = r.read()
    return data if data[:4] == b"%PDF" else None


def _useful_answers(rows_):
    return [a for a in rows_ if (a["answer"] and a["answer"] not in ("(blank)", "not applicable") and
                                 not re.fullmatch(r"(yes|no|true|false|\[\]|null)", a["answer"].lower()))
            or a["notes"]]


CACHE_VERSION = 2


def read_inspection(insp, extra):
    """Claude's reading of one inspection (cached). {extracted, source, detail} or {skipped: reason}.

    What Claude sees, best first: the photos of the filter, shutoff and appliance items (with the typed answers);
    if RentCheck has no photos for them, the report PDF (Rentvine's copy, else RentCheck's); else the typed
    answers alone."""
    have = _cached(insp["id"])
    if have and have.get("v") == CACHE_VERSION and (have.get("extracted") is not None or have.get("skipped")) and \
            sorted(have.get("extra") or []) == sorted(extra):
        return have
    import anthropic, base64
    answer_rows = newprop.answers(insp["id"])
    media, source, detail = [], "answers", "Typed answers only"
    try:
        photos = feature_photos(insp["id"])
    except Exception as e:
        photos, detail = [], "Couldn't list the photos (%s)" % str(e)[:100]
    if photos:
        for label, url in photos:
            try:
                block = _image_block(url)
            except Exception:
                continue
            media += [{"type": "text", "text": "Photo: " + label}, block]
        if media:
            source, detail = "photos", "Read %d photos of the filters, shutoff and appliances" % (len(media) // 2)
    if not media:
        pdf_bytes, how = None, ""
        pdf = find_pdf(insp)
        try:
            if pdf:
                pdf_bytes, how = newprop.download_pdf(pdf["file_id"]), "Rentvine"
            else:
                pdf_bytes, how = _rentcheck_pdf(insp["id"]), "RentCheck"
        except Exception as e:
            detail = "Couldn't open the report PDF (%s)" % str(e)[:100]
        if pdf_bytes:
            trimmed, kept, total = newprop.trim_pdf(pdf_bytes, max_pages=40)
            if len(trimmed) > 28 * 1024 * 1024:
                trimmed, kept, total = newprop.trim_pdf(pdf_bytes, max_pages=25, max_px=1000, quality=55)
            media = [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                      "data": base64.b64encode(trimmed).decode()}}]
            source, detail = "pdf", "Read %d of %d report pages (%s copy)" % (kept, total, how)
    if not media and not _useful_answers(answer_rows):
        res = {"skipped": "No photos, report or typed details for these items", "extra": extra, "v": CACHE_VERSION}
        _cache(insp["id"], res)
        return res
    lines = "\n".join("- %s > %s%s: %s%s" % (a["section"], a["feature"], (" | " + a["question"]) if a["question"]
                                               else "", a["answer"] or "(blank)",
                                               (" [notes: %s]" % a["notes"]) if a["notes"] else "")
                       for a in answer_rows) or "(none)"
    prompt = newprop.PROMPT.format(address=insp["address"] + ((" " + insp["unit"]) if insp.get("unit") else ""),
                                   template=insp["template"], completed=insp["completed"], answers=lines)
    if source == "photos":
        prompt += ("\nThe photos above are the inspection's pictures of the filter, water shutoff and appliance "
                   "items, each labeled with its room and item. Read data plates, filter frames and logos from them.\n")
    if not NEW_PROP_RX.search(insp["template"]):
        prompt += EXTRA_PROMPT
    prompt += ("\nBrand: use the logo or data plate when a photo shows it; otherwise leave it empty.\n")
    if extra:
        prompt += "\nAlso fill other_fields for these, only when the report clearly shows them: %s\n" % ", ".join(extra)
    content = media + [{"type": "text", "text": prompt}]
    client = anthropic.Anthropic()
    msg = None
    for attempt in range(4):
        try:
            msg = claude_model.create(client, newprop.MODEL, max_tokens=4000, tools=[_tool(extra)],
                                         tool_choice={"type": "tool", "name": "record_property_data"},
                                         messages=[{"role": "user", "content": content}])
            break
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError):
            if attempt == 3:
                raise
            time.sleep(20 * (attempt + 1))
    usage = getattr(msg, "usage", None)
    _add_usage(getattr(usage, "input_tokens", 0), getattr(usage, "output_tokens", 0))
    extracted = next((b.input for b in msg.content if getattr(b, "type", "") == "tool_use"), None)
    if extracted is None:
        raise RuntimeError("Claude didn't return the property data")
    res = {"extracted": extracted, "source": source, "detail": detail, "extra": extra, "v": CACHE_VERSION}
    _cache(insp["id"], res)
    return res


# ---------- merging readings, fill-only ----------
JUNK_RX = re.compile(r"^\W*(n/?a|none|unknown|unk|not applicable|not shown|not visible|not available|not found|"
                     r"not legible|illegible|unreadable|tbd|blank|-+|\?+)\W*$", re.I)


def _junk(v):
    return not (v or "").strip() or bool(JUNK_RX.match(v.strip())) or "<unknown>" in v.lower()


def _n(v):
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


def _brand_ok(a, b):
    a, b = _n(a), _n(b)
    if not a or not b:
        return True
    aliases = {"ge": "generalelectric", "generalelectric": "ge"}
    return a == b or a.startswith(b) or b.startswith(a) or aliases.get(a) == b


def _label(insp):
    return "%s %s" % ((insp["template"] or "").replace("D&S ", "").replace("D&S - ", ""), insp["completed"])


def merge(fields, appliances, readings, extra=()):
    """Fill-only proposal from readings (newest first): [(inspection, extracted)].

    fields: {name: (id, cat, value)}; appliances: newprop.unit_appliances() rows.
    Returns {fields: [{field, value, source}], appliances: [...], conflicts: [...]}.
    """
    now = {k: str(v[2] or "").strip() for k, v in fields.items()}
    fills, conflicts = [], []
    apps = [dict(a, origin="rentvine", fill={}, source="") for a in appliances]
    filters_seen, types_seen = False, set()

    def fill_field(name, value, src):
        value = (value or "").strip()
        if _junk(value) or name not in fields:
            return
        if now.get(name):
            if _n(now[name]) != _n(value) and not newprop.similar_text(now[name], value) and not (
                    "Size" in name and newprop.same_size(now[name], value)):
                conflicts.append({"field": name, "rentvine": now[name], "report": value, "source": src})
            return
        now[name] = value
        fills.append({"field": name, "value": value, "source": src})

    for insp, ex in readings:
        src = _label(insp)
        is_np = bool(NEW_PROP_RX.search(insp["template"]))
        # filters
        found = [{"size": (f.get("size") or "").strip(), "location": (f.get("location") or "").strip()}
                 for f in ex.get("filters") or [] if (f.get("size") or f.get("location")) and
                 f.get("confidence") != "low"]
        if found:
            before = {i: bool(now.get("Filter %d Size" % i) or now.get("Filter %d Location" % i)) for i in (1, 2, 3)}
            pairs, leftover = newprop._match_filters(found, now)
            matched_old = {i for i in pairs if before[i]}
            unmatched_old = {i for i in (1, 2, 3) if before[i]} - matched_old
            # A filter goes into an empty slot only when this report agrees with every filter already on file
            # (so it's a genuinely extra filter, not the same one described differently), and only from a
            # new-property inspection or the newest report that shows filters.
            allow_new = (is_np or not filters_seen) and not unmatched_old
            for i, f in sorted(pairs.items()):
                if not before[i] and not allow_new:
                    conflicts.append({"field": "Filter %d" % i, "rentvine": "(empty)",
                                      "report": " ".join(x for x in (f["size"], f["location"]) if x),
                                      "source": src + " (doesn't match the filters already in Rentvine)"})
                    continue
                fill_field("Filter %d Size" % i, f["size"], src)
                fill_field("Filter %d Location" % i, f["location"], src)
            filters_seen = True
        # water shutoff and other fields
        if ex.get("water_shutoff_confidence") != "low":
            fill_field("Water Shutoff Location", ex.get("water_shutoff"), src)
        for o in ex.get("other_fields") or []:
            if o.get("field") in extra and o.get("confidence") != "low":
                fill_field(o["field"], o.get("value"), src)
        # appliances
        items = []
        for a in ex.get("appliances") or []:
            tid = newprop._type_id(a.get("type"))
            low = a.get("confidence") == "low"
            it = {"type_id": tid, "brand": (a.get("brand") or "").strip(),
                  "model": "" if low else (a.get("model") or "").strip(),
                  "serial": "" if low else (a.get("serial") or "").strip(),
                  "description": newprop._fuel_text(a.get("fuel"))}
            for k in ("brand", "model", "serial"):
                if _junk(it[k]):
                    it[k] = ""
            if it["model"] and _n(it["model"]) == _n(it["brand"]):
                it["model"] = ""
            items.append(it)
        used = set()

        def match(it):
            for k, t in enumerate(apps):              # same model or serial
                if k in used:
                    continue
                if (it["serial"] and _n(t["serial"]) == _n(it["serial"])) or \
                        (it["model"] and _n(t["model"]) == _n(it["model"]) and t["type_id"] == it["type_id"]):
                    return k
            for fam in (False, True):                 # same type, then same family (HVAC, cooking)
                for k, t in enumerate(apps):
                    if k in used:
                        continue
                    if t["type_id"] == it["type_id"] or (fam and FAMILIES.get(t["type_id"]) and
                                                         FAMILIES.get(t["type_id"]) == FAMILIES.get(it["type_id"])):
                        return k
            return None

        ordered = sorted(items, key=lambda x: (not (x["serial"] or x["model"])))
        for it in ordered:
            k = match(it)
            fam = FAMILIES.get(it["type_id"]) or it["type_id"]
            if k is not None:
                used.add(k)
                t = apps[k]
                clash = [x for x in ("model", "serial") if it[x] and t[x] and _n(it[x]) != _n(t[x])]
                if not _brand_ok(t["brand"], it["brand"]):
                    clash.append("brand")
                if clash:
                    if t["origin"] == "rentvine":
                        conflicts.append({"appliance": newprop.APPLIANCE_TYPES.get(t["type_id"]), "differs": clash,
                                          "rentvine": {x: t[x] for x in ("brand", "model", "serial")},
                                          "report": {x: it[x] for x in ("brand", "model", "serial")}, "source": src})
                    continue
                for x in ("brand", "model", "serial", "description"):
                    if it[x] and not (t[x] or "").strip():
                        if x == "description" and _fuel_known(t["description"]):
                            continue
                        t[x] = it[x]
                        t["fill"][x] = it[x]
                        t.setdefault("sources", {})[x] = src
            else:
                if fam in types_seen and not is_np:
                    continue                          # a newer report already covered this kind of appliance
                if not (it["brand"] or it["model"] or it["serial"] or it["description"]):
                    continue
                apps.append(dict(it, id=None, origin="new", fill={}, source=src))
                used.add(len(apps) - 1)
        types_seen |= {FAMILIES.get(i["type_id"]) or i["type_id"] for i in items}

    out_apps = []
    for t in apps:
        name = newprop.APPLIANCE_TYPES.get(t["type_id"], "Other")
        if t["origin"] == "new":
            out_apps.append({"action": "create", "type_id": t["type_id"], "type": name, "brand": t["brand"],
                             "model": t["model"], "serial": t["serial"], "description": t["description"],
                             "source": t["source"]})
        elif t["fill"]:
            out_apps.append({"action": "update", "appliance_id": t["id"], "type_id": t["type_id"], "type": name,
                             "fill": t["fill"], "sources": t.get("sources") or {},
                             "current": {x: t[x] for x in ("brand", "model", "serial", "description")
                                         if x not in t["fill"]}})
    return {"fields": fills, "appliances": out_apps, "conflicts": conflicts}


# ---------- one unit ----------
def process_unit(r, insps):
    uid, pid = r["unit_id"], r["property_id"]
    extra = extra_fields()
    fields = newprop.unit_fields(uid)
    apps = newprop.unit_appliances(pid, uid)
    miss = missing_for(fields, apps)
    readings, used, notes = [], [], []
    have_np = any(NEW_PROP_RX.search(i["template"]) for i in insps)
    chosen = insps[:MAX_READS]
    if have_np and not any(NEW_PROP_RX.search(i["template"]) for i in chosen):
        chosen = insps[:MAX_READS - 1] + [next(i for i in insps if NEW_PROP_RX.search(i["template"]))]
    for insp in chosen:
        if _stop_requested():
            raise InterruptedError("stopped")
        try:
            res = read_inspection(insp, extra)
        except InterruptedError:
            raise
        except Exception as e:
            notes.append("%s: couldn't read (%s)" % (_label(insp), str(e)[:150]))
            used.append(dict(insp, read="failed"))
            continue
        if res.get("skipped"):
            used.append(dict(insp, read="skipped", detail=res["skipped"]))
            continue
        readings.append((insp, res["extracted"]))
        used.append(dict(insp, read=res["source"], detail=res.get("detail"),
                         notes=(res["extracted"].get("notes") or "")[:300]))
    prop = merge(fields, apps, readings, extra)
    prop["notes"] = notes
    changes = len(prop["fields"]) + len(prop["appliances"])
    status = "ready" if changes else ("failed" if notes and not readings else "nothing_found")
    _save(uid, property_id=pid, address=r["address"], status=status, missing=miss, inspections=used,
          proposal=prop, detail="%d change%s" % (changes, "" if changes == 1 else "s"))
    return status


# ---------- apply / undo ----------
def _new_id(resp):
    if isinstance(resp, dict):
        for k in ("applianceID",):
            if resp.get(k):
                return str(resp[k])
        for v in resp.values():
            if isinstance(v, dict) and v.get("applianceID"):
                return str(v["applianceID"])
    return ""


def apply_unit(unit_id, author=""):
    r = row(unit_id)
    if not r or not r.get("proposal"):
        return {"written": [], "errors": ["Nothing to apply"]}
    uid, pid, prop = r["unit_id"], r["property_id"], r["proposal"]
    prev = r.get("applied") or {}                     # a retry: keep what already went in
    if prev.get("undone") is not None:
        prev = {}
    written, errors = [], []
    record = {"fields": dict(prev.get("fields") or {}), "created": list(prev.get("created") or []),
              "filled": list(prev.get("filled") or []), "by": author, "at": store._now()}
    done = {(str(c["body"].get("applianceTypeID")), _n(c["body"].get("brand")), _n(c["body"].get("modelNumber")),
             _n(c["body"].get("serialNumber"))) for c in record["created"] if c.get("body")}
    # fields: only those still blank right now
    cur = newprop.unit_fields(uid)
    by_cat = {}
    for f in prop.get("fields") or []:
        c = cur.get(f["field"])
        if not c:
            errors.append("No '%s' field on this unit in Rentvine" % f["field"])
            continue
        if str(c[2] or "").strip() or _junk(f["value"]):
            continue                                   # filled since the dry run (leave it), or not a real value
        by_cat.setdefault(c[1], []).append((c[0], f["field"], f["value"]))
    for cat, items in by_cat.items():
        body = {fid: v for fid, _, v in items}
        body["customFieldCategoryID"] = cat
        status, resp = rv._send("POST", "/custom-fields/values/%d/%s" % (newprop.UNIT_FIELD_OBJECT, int(uid)), body)
        if status >= 300:
            errors.append("Unit fields: Rentvine said %s %s" % (status, str(resp)[:200]))
        else:
            for fid, name, v in items:
                record["fields"][name] = v
                written.append("%s: %s" % (name, v))
    # appliances
    now = {a["id"]: a for a in newprop.unit_appliances(pid, uid)}
    keymap = {"brand": "brand", "model": "modelNumber", "serial": "serialNumber", "description": "description"}
    for a in prop.get("appliances") or []:
        if a["action"] == "update":
            t = now.get(str(a["appliance_id"]))
            if not t:
                errors.append("%s: the appliance is no longer in Rentvine" % a["type"])
                continue
            body = {keymap[k]: v for k, v in a["fill"].items() if not _junk(v) and not (t.get(k) or "").strip()}
            if not body:
                continue
            status, resp = rv._send("POST", "/properties/%s/units/%s/appliances/%s" % (int(pid), int(uid),
                                                                                    int(a["appliance_id"])), body)
            if status >= 300:
                errors.append("%s: Rentvine said %s %s" % (a["type"], status, str(resp)[:200]))
            else:
                record["filled"].append({"id": str(a["appliance_id"]), "keys": body})
                written.append("Updated %s: %s" % (a["type"], " / ".join(body.values())))
        else:
            if (str(a["type_id"]), _n(a["brand"]), _n(a["model"]), _n(a["serial"])) in done:
                continue                               # went in on an earlier try
            dup = next((t for t in now.values() if (a["serial"] and _n(t["serial"]) == _n(a["serial"])) or
                        (a["model"] and _n(t["model"]) == _n(a["model"]))), None)
            if dup:
                continue                               # added since the dry run
            body = {"applianceTypeID": str(a["type_id"]), "brand": a["brand"], "modelNumber": a["model"],
                    "serialNumber": a["serial"], "description": a["description"]}
            status, resp = rv._send("POST", "/properties/%s/units/%s/appliances" % (int(pid), int(uid)), body)
            if status >= 300:
                errors.append("%s: Rentvine said %s %s" % (a["type"], status, str(resp)[:200]))
            else:
                record["created"].append({"id": _new_id(resp), "type": a["type"], "body": body})
                written.append("Added %s: %s" % (a["type"], " / ".join(x for x in (a["brand"], a["model"],
                                                                                  a["serial"], a["description"]) if x)))
    record["written"], record["errors"] = list(prev.get("written") or []) + written, errors
    st = "applied" if not errors else ("partial" if record["written"] else "failed")
    _save(uid, status=st, applied=record, detail="Wrote %d item%s%s" % (
        len(written), "" if len(written) == 1 else "s", ("; %d failed" % len(errors)) if errors else ""))
    store.log("backfill", "%s: filled %d item%s in Rentvine from past inspections%s" % (
        r["address"], len(written), "" if len(written) == 1 else "s",
        (" (%d failed: %s)" % (len(errors), "; ".join(errors)[:200])) if errors else ""), ok=not errors, ref=uid)
    return {"written": written, "errors": errors}


def _delete_appliance(pid, uid, aid):
    status, resp = 404, ""
    for path in ("/properties/units/appliances/%s", "/properties/%s/units/%s/appliances/%s",
                 "/appliances/%s", "/properties/appliances/%s"):
        args = (int(aid),) if path.count("%s") == 1 else (int(pid), int(uid), int(aid))
        status, resp = rv._send("DELETE", path % args, {})
        if status not in (404, 405):
            break
    return status, resp


def repair_unit(unit_id, dry=True):
    """Rebuild a unit's record of what the fill wrote from Rentvine itself, and (unless dry) remove extra copies of
    an appliance the fill added more often than its list called for. For a run that wrote a unit twice."""
    r = row(unit_id)
    if not r or not r.get("proposal"):
        return {"unit": unit_id, "error": "no proposal"}
    uid, pid, prop = r["unit_id"], r["property_id"], r["proposal"]
    apps = newprop.unit_appliances(pid, uid)
    key = lambda tid, b, m, sn: (str(tid), _n(b), _n(m), _n(sn))
    want = {}
    for a in prop.get("appliances") or []:
        if a["action"] == "create":
            k = key(a["type_id"], a["brand"], a["model"], a["serial"])
            want[k] = want.get(k, 0) + 1
    have = {}
    for a in sorted(apps, key=lambda x: int(x["id"])):
        k = key(a["type_id"], a["brand"], a["model"], a["serial"])
        if k in want:
            have.setdefault(k, []).append(a)
    extra, keep = [], []
    for k, lst in have.items():
        keep += lst[:want[k]]
        extra += lst[want[k]:]
    out = {"unit": r["address"], "extra": [{"id": a["id"], "type": newprop.APPLIANCE_TYPES.get(a["type_id"]),
                                           "brand": a["brand"]} for a in extra], "deleted": [], "errors": []}
    if dry:
        return out
    for a in extra:
        status, resp = _delete_appliance(pid, uid, a["id"])
        (out["deleted"] if status < 300 else out["errors"]).append(a["id"] if status < 300 else
                                                                    "%s: %s" % (a["id"], status))
    cur = newprop.unit_fields(uid)
    fields = {f["field"]: f["value"] for f in prop.get("fields") or []
              if f["field"] in cur and _n(cur[f["field"]][2]) == _n(f["value"])}
    by_id = {a["id"]: a for a in apps}
    keymap = {"brand": "brand", "model": "modelNumber", "serial": "serialNumber", "description": "description"}
    filled = []
    for a in prop.get("appliances") or []:
        if a["action"] == "update" and str(a["appliance_id"]) in by_id:
            t = by_id[str(a["appliance_id"])]
            ks = {keymap[k]: v for k, v in a["fill"].items() if _n(t.get(k)) == _n(v)}
            if ks:
                filled.append({"id": str(a["appliance_id"]), "keys": ks})
    created = [{"id": a["id"], "type": newprop.APPLIANCE_TYPES.get(a["type_id"]),
                "body": {"applianceTypeID": str(a["type_id"]), "brand": a["brand"], "modelNumber": a["model"],
                         "serialNumber": a["serial"], "description": a["description"]}} for a in keep]
    rec = dict(r.get("applied") or {}, fields=fields, created=created, filled=filled, errors=out["errors"],
               written=["%s: %s" % (k, v) for k, v in fields.items()] +
               ["Added %s: %s" % (c["type"], " / ".join(x for x in (c["body"]["brand"], c["body"]["modelNumber"],
                                                                     c["body"]["serialNumber"],
                                                                     c["body"]["description"]) if x)) for c in created] +
               ["Updated appliance %s: %s" % (f["id"], " / ".join(f["keys"].values())) for f in filled],
               repaired=store._now())
    _save(uid, applied=rec, status="applied" if not out["errors"] else "partial",
          detail="Wrote %d items" % len(rec["written"]))
    if out["deleted"]:
        store.log("backfill", "%s: removed %d duplicate appliance%s added twice by the fill" % (
            r["address"], len(out["deleted"]), "" if len(out["deleted"]) == 1 else "s"), ref=uid)
    return out


def undo_unit(unit_id, author=""):
    """Put back what apply_unit wrote, where Rentvine still shows our value."""
    r = row(unit_id)
    rec = (r or {}).get("applied") or {}
    if not rec:
        return {"undone": [], "errors": ["Nothing applied on this unit"]}
    uid, pid = r["unit_id"], r["property_id"]
    undone, errors = [], []
    cur = newprop.unit_fields(uid)
    by_cat = {}
    for name, v in (rec.get("fields") or {}).items():
        c = cur.get(name)
        if c and _n(c[2]) == _n(v):
            by_cat.setdefault(c[1], []).append((c[0], name))
    for cat, items in by_cat.items():
        body = {fid: "" for fid, _ in items}
        body["customFieldCategoryID"] = cat
        status, resp = rv._send("POST", "/custom-fields/values/%d/%s" % (newprop.UNIT_FIELD_OBJECT, int(uid)), body)
        if status >= 300:
            errors.append("Unit fields: Rentvine said %s %s" % (status, str(resp)[:200]))
        else:
            undone += [n for _, n in items]
    for c in rec.get("created") or []:
        if not c.get("id"):
            errors.append("%s: no id recorded, remove it by hand" % c.get("type"))
            continue
        status, resp = _delete_appliance(pid, uid, c["id"])
        if status >= 300:
            errors.append("%s: Rentvine said %s %s" % (c.get("type"), status, str(resp)[:200]))
        else:
            undone.append("Removed %s" % c.get("type"))
    for f in rec.get("filled") or []:
        body = {k: "" for k in f["keys"]}
        status, resp = rv._send("POST", "/properties/%s/units/%s/appliances/%s" % (int(pid), int(uid), int(f["id"])),
                                body)
        if status >= 300:
            errors.append("Appliance %s: Rentvine said %s %s" % (f["id"], status, str(resp)[:200]))
        else:
            undone.append("Cleared %s on appliance %s" % (", ".join(f["keys"]), f["id"]))
    _save(uid, status="undone" if not errors else "partial", detail="Undid %d item%s%s" % (
        len(undone), "" if len(undone) == 1 else "s", ("; %d failed" % len(errors)) if errors else ""),
          applied=dict(rec, undone=undone, undo_errors=errors, undone_by=author, undone_at=store._now()))
    store.log("backfill", "%s: undid %d item%s" % (r["address"], len(undone), "" if len(undone) == 1 else "s"),
              ok=not errors, ref=uid)
    return {"undone": undone, "errors": errors}


# ---------- runs ----------
def _check(progress):
    units = _active_units()
    progress("Finding RentCheck inspections for %d units" % len(units))
    insp = _inspections_by_unit(units, progress)
    keep = {r["unit_id"]: r for r in rows()}
    counts = {"units": len(units), "complete": 0, "no_inspections": 0, "to_read": 0}
    for i, u in enumerate(units):
        if _stop_requested():
            break
        if i % 5 == 0:
            progress("Checking Rentvine: %d of %d units" % (i, len(units)))
        old = keep.get(u["unit_id"]) or {}
        if old.get("status") in ("applied", "partial", "apply_queued"):
            continue                                   # keep the record of what was written
        fields = newprop.unit_fields(u["unit_id"])
        apps = newprop.unit_appliances(u["property_id"], u["unit_id"])
        miss = missing_for(fields, apps)
        found = insp.get(u["unit_id"]) or []
        if not found:
            st = "complete" if miss["complete"] else "no_inspections"
        else:
            st = "complete" if miss["complete"] else "to_read"
        counts[st] = counts.get(st, 0) + 1
        _save(u["unit_id"], property_id=u["property_id"], address=u["address"], status=st, missing=miss,
              inspections=found, proposal=None, applied=None, detail="")
    active = {u["unit_id"] for u in units}
    for uid, r in keep.items():
        if uid not in active and r.get("status") not in ("applied", "partial"):
            _save(uid, status="inactive")
    return counts


def _read(progress):
    todo = rows(["to_read", "queued", "reading"])
    only = state().get("only")
    if only:
        todo = [r for r in todo if r["unit_id"] in set(only)]
    total = len(todo)
    done = [0]
    lock = threading.Lock()

    def one(r):
        if _stop_requested():
            return
        _save(r["unit_id"], status="reading")
        try:
            process_unit(r, r.get("inspections") or [])
        except InterruptedError:
            _save(r["unit_id"], status="to_read")
            return
        except Exception as e:
            _save(r["unit_id"], status="failed", detail=str(e)[:300])
            store.log("backfill", "%s: %s" % (r["address"], e), ok=False, ref=r["unit_id"])
        with lock:
            done[0] += 1
            progress("Reading inspections: %d of %d units" % (done[0], total))

    with ThreadPoolExecutor(max_workers=max(1, WORKERS)) as pool:
        list(pool.map(one, todo))
    return {"read": done[0], "of": total}


def _apply(progress):
    todo = rows(["apply_queued"])
    n = 0
    for i, r in enumerate(todo):
        if _stop_requested():
            break
        progress("Writing to Rentvine: %d of %d units" % (i, len(todo)))
        try:
            res = apply_unit(r["unit_id"], author=state().get("by") or "")
            n += len(res["written"])
        except Exception as e:
            _save(r["unit_id"], status="failed", detail="Apply failed: %s" % str(e)[:250])
    return {"units": len(todo), "written": n}


PHASES = {"check": _check, "read": _read, "apply": _apply}


def _run(phase):
    def progress(msg):
        _set_state(progress=msg, beat=store._now())
    try:
        res = PHASES[phase](progress)
        s = state()
        stopped = s.get("stop") is True
        if phase == "read" and not stopped and s.get("then") == "apply":
            # "Read, then write": queue every unit that came back with something to fill and write them now
            for r in rows(["ready"]):
                _save(r["unit_id"], status="apply_queued")
            _set_state(phase="apply", then=None, progress="Writing to Rentvine")
            res = {"read": res, "write": _apply(progress)}
            stopped = state().get("stop") is True
        _set_state(status="idle", stop=False, progress="Stopped" if stopped else "Done", result=res,
                   finished=store._now())
        store.log("backfill", "%s %s: %s" % (phase.capitalize(), "stopped" if stopped else "finished",
                                             json.dumps(res)[:300]))
    except Exception as e:
        _set_state(status="idle", stop=False, progress="Failed: %s" % str(e)[:200], finished=store._now())
        store.log("backfill", "%s failed: %s" % (phase, e), ok=False, detail=traceback.format_exc()[-1500:])


def _alive():
    t = _runner["thread"]
    return bool(t and t.is_alive())


def start(phase, by="", unit_ids=None):
    """Start a phase in the background. Returns False if one is already running."""
    if phase not in PHASES:
        raise ValueError("unknown step")
    with _runner_lock:
        if _alive():
            return False
        if phase == "apply":
            ids = set(str(u) for u in unit_ids) if unit_ids else None
            for r in rows(["ready", "partial"]):
                if ids is None or r["unit_id"] in ids:
                    _save(r["unit_id"], status="apply_queued")
        if phase == "read" and unit_ids:
            for u in unit_ids:
                r = row(u)
                if r and r.get("inspections"):
                    _save(u, status="to_read")
        _set_state(status="running", phase=phase, started=store._now(), by=by, stop=False, progress="Starting",
                   result=None, only=[str(u) for u in unit_ids] if (phase == "read" and unit_ids) else None)
        t = threading.Thread(target=_run, args=(phase,), daemon=True, name="backfill-" + phase)
        _runner["thread"] = t
        t.start()
        return True


def then_write(on=True):
    """While reading, write everything found as soon as the reading finishes."""
    _set_state(then="apply" if on else None)
    return state().get("then")


def stop():
    if _alive() or state().get("status") == "running":
        _set_state(stop=True, progress="Stopping after the current unit")
        if not _alive():
            _set_state(status="idle", stop=False, progress="Stopped")
        return True
    return False


def resume():
    """Called by the scheduler: pick up a run the web worker restart cut off."""
    s = state()
    if s.get("status") != "running" or _alive() or s.get("stop"):
        return False
    phase = s.get("phase")
    if phase not in PHASES:
        return False
    with _runner_lock:
        if _alive():
            return False
        store.log("backfill", "Picked the %s step back up after a restart" % phase)
        t = threading.Thread(target=_run, args=(phase,), daemon=True, name="backfill-" + phase)
        _runner["thread"] = t
        t.start()
        return True


def summary():
    rs = rows()
    by = {}
    for r in rs:
        by[r["status"]] = by.get(r["status"], 0) + 1
    blanks = {}
    for r in rs:
        if r["status"] == "inactive":
            continue
        for f in (r.get("missing") or {}).get("blank") or []:
            blanks[f] = blanks.get(f, 0) + 1
    fields_seen = sorted({f for r in rs for f in ((r.get("missing") or {}).get("all_fields") or [])})
    s = state()
    tin, tout = int(s.get("tokens_in") or 0), int(s.get("tokens_out") or 0)
    return {"state": dict(s, running=s.get("status") == "running"), "counts": by, "blank_fields": blanks,
            "fields_seen": fields_seen, "extra_fields": extra_fields(),
            "cost_usd": round(tin * 3 / 1e6 + tout * 15 / 1e6, 2)}
