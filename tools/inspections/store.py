"""Inspections state (SQLite on the Render disk, next to the other tools' databases).

Tables:
  settings  - switches the dashboard can flip without a redeploy (autorun, sharing mode, alerts on)
  events    - the activity log shown on the dashboard and through the MCP (runs, alerts, shares, errors)
  alerts    - one row per RentCheck inspection already posted to Slack, so nothing posts twice
  shares    - every sharing change made in Rentvine, with before/after, for audit and undo
"""
import os, json, sqlite3, tempfile, datetime, threading


def _default_path():
    if os.getenv("INSPECTIONS_DB"):
        return os.getenv("INSPECTIONS_DB")
    if os.getenv("RENEWALS_DB"):
        return os.path.join(os.path.dirname(os.getenv("RENEWALS_DB")), "inspections.db")
    return os.path.join(tempfile.gettempdir(), "inspections.db")


DB_PATH = _default_path()
_lock = threading.Lock()

DEFAULTS = {
    "autorun": "0",            # hourly background run on/off
    "sharing_mode": "preview",  # off | preview | live
    "alerts": "1",              # post flag alerts to Slack
    "alerts_since": "",         # only alert on inspections completed on/after this date (set at first run)
    "share_path": "",           # Rentvine endpoint confirmed for changing an attachment's sharing
    "movein_mode": "preview",   # off | preview | live: the hub creating move-in inspections in RentCheck
    "newprop_mode": "review",   # off | review | auto: new-property data (filters, shutoff, appliances) to Rentvine
}


def _conn():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def init():
    with _lock, _conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, ok INTEGER,
            ref TEXT, summary TEXT, detail TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS alerts (
            inspection_id TEXT PRIMARY KEY, ts TEXT, address TEXT, template TEXT, items INTEGER,
            slack_ts TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS shares (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, file_id TEXT, attachment_id TEXT,
            title TEXT, object_type_id INTEGER, owner_was INTEGER, tenant_was INTEGER,
            owner INTEGER, tenant INTEGER, ok INTEGER, error TEXT)""")
        c.execute("CREATE INDEX IF NOT EXISTS events_ts ON events(ts)")
        c.execute("""CREATE TABLE IF NOT EXISTS movein_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, address TEXT, due_date TEXT, invite_date TEXT,
            note TEXT, author TEXT, status TEXT, inspection_id TEXT, detail TEXT, updated TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS movein_created (
            lease_id TEXT PRIMARY KEY, ts TEXT, address TEXT, unit_id TEXT, rc_property_id TEXT,
            inspection_id TEXT, invite_date TEXT, due_date TEXT, sent_to TEXT, status TEXT, detail TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS newprop (
            inspection_id TEXT PRIMARY KEY, ts TEXT, address TEXT, template TEXT, completed TEXT, unit_id TEXT,
            property_id TEXT, url TEXT, status TEXT, proposal TEXT, applied TEXT, detail TEXT, updated TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, updated TEXT, lease_id TEXT, unit_id TEXT,
            address TEXT, kind TEXT, start TEXT, "end" TEXT, staff_id TEXT, tenants TEXT, key_entry INTEGER,
            status TEXT, notes TEXT, gcal_event_id TEXT, gcal_link TEXT, calendar_error TEXT, token TEXT,
            reminder_sent TEXT, reminder_tries INTEGER DEFAULT 0, created_by TEXT, history TEXT,
            tenant_request TEXT)""")
        c.execute("CREATE INDEX IF NOT EXISTS appointments_start ON appointments(start)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS appointments_token ON appointments(token)")
        c.execute("""CREATE TABLE IF NOT EXISTS offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, updated TEXT, batch TEXT, lease_id TEXT,
            unit_id TEXT, address TEXT, kind TEXT, staff_id TEXT, tenants TEXT, windows TEXT, cap INTEGER,
            token TEXT, status TEXT, chosen TEXT, appt_id INTEGER, sent_at TEXT, reminder_at TEXT,
            flagged_at TEXT, tenant_message TEXT, notes TEXT, created_by TEXT, history TEXT)""")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS offers_token ON offers(token)")
        c.execute("CREATE INDEX IF NOT EXISTS offers_batch ON offers(batch)")
        cols = {r[1] for r in c.execute("PRAGMA table_info(appointments)")}
        if "window" not in cols:     # added Dec 2026: booked from tenant time options (arrival window)
            c.execute('ALTER TABLE appointments ADD COLUMN "window" INTEGER DEFAULT 0')
        if "offer_id" not in cols:
            c.execute("ALTER TABLE appointments ADD COLUMN offer_id INTEGER")
        if "rentcheck_error" not in cols:
            c.execute("ALTER TABLE appointments ADD COLUMN rentcheck_error TEXT DEFAULT ''")
        c.execute("""CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, lease_id TEXT, address TEXT, kind TEXT,
            text TEXT, author TEXT)""")


def persistent():
    return bool(os.getenv("INSPECTIONS_DB") or os.getenv("RENEWALS_DB"))


# ---------- settings ----------
def get(key):
    with _conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else DEFAULTS.get(key, "")


def set(key, value):
    with _lock, _conn() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))


def all_settings():
    out = dict(DEFAULTS)
    with _conn() as c:
        for r in c.execute("SELECT key, value FROM settings"):
            out[r["key"]] = r["value"]
    return out


# ---------- events ----------
def log(kind, summary, ok=True, ref="", detail=None):
    with _lock, _conn() as c:
        c.execute("INSERT INTO events(ts,kind,ok,ref,summary,detail) VALUES(?,?,?,?,?,?)",
                  (_now(), kind, 1 if ok else 0, str(ref or ""), summary[:500],
                   json.dumps(detail)[:20000] if detail is not None else None))
        c.execute("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 2000)")


def events(limit=100, kind=None):
    q, args = "SELECT * FROM events", []
    if kind:
        q += " WHERE kind=?"; args.append(kind)
    q += " ORDER BY id DESC LIMIT ?"; args.append(int(limit))
    with _conn() as c:
        rows = [dict(r) for r in c.execute(q, args)]
    for r in rows:
        r["ok"] = bool(r["ok"])
        try:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else None
        except ValueError:
            pass
    return rows


# ---------- alerts ----------
def alerted(inspection_id):
    with _conn() as c:
        return c.execute("SELECT 1 FROM alerts WHERE inspection_id=?", (str(inspection_id),)).fetchone() is not None


def mark_alerted(inspection_id, address, template, items, slack_ts=""):
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO alerts VALUES(?,?,?,?,?,?)",
                  (str(inspection_id), _now(), address, template, int(items), slack_ts or ""))


def recent_alerts(limit=50):
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?", (int(limit),))]


# ---------- shares ----------
def record_share(change, title, ok, error=""):
    with _lock, _conn() as c:
        c.execute("""INSERT INTO shares(ts,file_id,attachment_id,title,object_type_id,owner_was,tenant_was,
                     owner,tenant,ok,error) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (_now(), str(change.get("file_id")), str(change["attachment_id"]), title,
                   int(change.get("object_type_id") or 0), int(change["owner_was"]), int(change["tenant_was"]),
                   int(change["owner"]), int(change["tenant"]), 1 if ok else 0, error[:500]))


def recent_shares(limit=100):
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM shares ORDER BY id DESC LIMIT ?", (int(limit),))]


# ---------- inspector / staff notes on a lease (e.g. an unauthorized pet seen on site) ----------
NOTE_KINDS = {"unauthorized_pet": "Unauthorized pet", "access": "Access / scheduling", "note": "Note"}


def add_note(lease_id, address, kind, text, author=""):
    if kind not in NOTE_KINDS:
        kind = "note"
    with _lock, _conn() as c:
        c.execute("INSERT INTO notes(ts,lease_id,address,kind,text,author) VALUES(?,?,?,?,?,?)",
                  (_now(), str(lease_id), address, kind, text.strip()[:2000], (author or "").strip()[:80]))
    log("note", "%s at %s%s: %s" % (NOTE_KINDS[kind], address, (" (" + author.strip() + ")") if author else "",
                                     text.strip()[:200]), ref=lease_id)


def notes_by_lease():
    out = {}
    with _conn() as c:
        for r in c.execute("SELECT * FROM notes ORDER BY id DESC LIMIT 2000"):
            d = dict(r)
            d["label"] = NOTE_KINDS.get(d["kind"], "Note")
            out.setdefault(d["lease_id"], []).append(d)
    return out


# ---------- units taken off the inspection schedule (e.g. being sold) ----------
def schedule_skips():
    try:
        return json.loads(get("schedule_skip") or "[]")
    except ValueError:
        return []


def skip_unit(address, reason="", author=""):
    items = [x for x in schedule_skips() if x["address"].lower() != address.lower()]
    items.append({"address": address, "reason": reason.strip()[:200], "author": (author or "").strip()[:80],
                  "ts": _now()})
    set("schedule_skip", json.dumps(items))
    log("schedule", "Took %s off the inspection schedule%s" % (address, (": " + reason.strip()) if reason else ""))


def unskip_unit(address):
    items = [x for x in schedule_skips() if x["address"].lower() != address.lower()]
    set("schedule_skip", json.dumps(items))
    log("schedule", "Put %s back on the inspection schedule" % address)


# ---------- move-in inspection exceptions (e.g. lease starts 12/01, move-in 01/01, due 01/05) ----------
def add_movein_override(address, due_date, invite_date="", note="", author=""):
    with _lock, _conn() as c:
        # a newer exception for the same address replaces any pending one
        c.execute("UPDATE movein_overrides SET status='replaced', updated=? WHERE lower(address)=lower(?) AND "
                  "status='pending'", (_now(), address))
        cur = c.execute("INSERT INTO movein_overrides(ts,address,due_date,invite_date,note,author,status,updated) "
                        "VALUES(?,?,?,?,?,?, 'pending', ?)", (_now(), address, due_date, invite_date or "",
                                                              (note or "").strip()[:300], (author or "").strip()[:80],
                                                              _now()))
        return cur.lastrowid


def movein_overrides(status=None, limit=100, oid=None):
    q, args = "SELECT * FROM movein_overrides", []
    if oid:
        q += " WHERE id=?"; args.append(int(oid))
    elif status:
        q += " WHERE status=?"; args.append(status)
    q += " ORDER BY id DESC LIMIT ?"; args.append(int(limit))
    with _conn() as c:
        return [dict(r) for r in c.execute(q, args)]


def update_movein_override(oid, status, inspection_id=None, detail=None):
    with _lock, _conn() as c:
        c.execute("UPDATE movein_overrides SET status=?, inspection_id=COALESCE(?, inspection_id), "
                  "detail=COALESCE(?, detail), updated=? WHERE id=?", (status, inspection_id, detail, _now(), int(oid)))


# ---------- move-in inspections the hub created (one per lease) ----------
def record_movein(lease_id, address, unit_id, rc_property_id, inspection_id, invite_date, due_date, sent_to,
                  status, detail=""):
    with _lock, _conn() as c:
        c.execute("""INSERT INTO movein_created(lease_id,ts,address,unit_id,rc_property_id,inspection_id,
                     invite_date,due_date,sent_to,status,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(lease_id) DO UPDATE SET ts=excluded.ts, address=excluded.address,
                     unit_id=excluded.unit_id, rc_property_id=excluded.rc_property_id,
                     inspection_id=excluded.inspection_id, invite_date=excluded.invite_date,
                     due_date=excluded.due_date, sent_to=excluded.sent_to, status=excluded.status,
                     detail=excluded.detail""",
                  (str(lease_id), _now(), address, str(unit_id or ""), str(rc_property_id or ""),
                   str(inspection_id or ""), invite_date or "", due_date or "", sent_to or "", status, detail or ""))


def movein_created_for(lease_id):
    with _conn() as c:
        r = c.execute("SELECT * FROM movein_created WHERE lease_id=?", (str(lease_id),)).fetchone()
    return dict(r) if r else None


def movein_created(limit=30):
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM movein_created ORDER BY ts DESC LIMIT ?", (int(limit),))]


# ---------- new-property data proposals (one per RentCheck inspection) ----------
def _newprop_row(r):
    d = dict(r)
    for k in ("proposal", "applied"):
        try:
            d[k] = json.loads(d[k]) if d.get(k) else None
        except ValueError:
            d[k] = None
    return d


def save_newprop(d):
    with _lock, _conn() as c:
        c.execute("""INSERT INTO newprop(inspection_id,ts,address,template,completed,unit_id,property_id,url,status,
                     proposal,applied,detail,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(inspection_id) DO UPDATE SET address=excluded.address, template=excluded.template,
                     completed=excluded.completed, unit_id=excluded.unit_id, property_id=excluded.property_id,
                     url=excluded.url, status=excluded.status, proposal=excluded.proposal, detail=excluded.detail,
                     updated=excluded.updated""",
                  (str(d["inspection_id"]), _now(), d.get("address") or "", d.get("template") or "",
                   d.get("completed") or "", str(d.get("unit_id") or ""), str(d.get("property_id") or ""),
                   d.get("url") or "", d.get("status") or "pending",
                   json.dumps(d["proposal"]) if d.get("proposal") is not None else None, None,
                   d.get("detail") or "", _now()))


def update_newprop(inspection_id, status=None, applied=None, proposal=None):
    sets, args = ["updated=?"], [_now()]
    if status:
        sets.append("status=?"); args.append(status)
    if applied is not None:
        sets.append("applied=?"); args.append(json.dumps(applied))
    if proposal is not None:
        sets.append("proposal=?"); args.append(json.dumps(proposal))
    args.append(str(inspection_id))
    with _lock, _conn() as c:
        c.execute("UPDATE newprop SET %s WHERE inspection_id=?" % ", ".join(sets), args)


def newprop_for(inspection_id):
    with _conn() as c:
        r = c.execute("SELECT * FROM newprop WHERE inspection_id=?", (str(inspection_id),)).fetchone()
    return _newprop_row(r) if r else None


def newprops(limit=30):
    with _conn() as c:
        return [_newprop_row(r) for r in c.execute("SELECT * FROM newprop ORDER BY completed DESC, ts DESC LIMIT ?",
                                                   (int(limit),))]


# ---------- appointments (inspection visits booked with tenants) ----------
_APPT_JSON = ("tenants", "history", "tenant_request")


def _appt(r):
    d = dict(r)
    for k in _APPT_JSON:
        try:
            d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "tenant_request" else None)
        except ValueError:
            d[k] = [] if k != "tenant_request" else None
    d["key_entry"] = bool(d.get("key_entry"))
    d["window"] = bool(d.get("window"))
    return d


def add_appointment(d):
    with _lock, _conn() as c:
        cur = c.execute("""INSERT INTO appointments(created,updated,lease_id,unit_id,address,kind,start,"end",
                           staff_id,tenants,key_entry,status,notes,token,created_by,history,"window",offer_id)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (_now(), _now(), str(d.get("lease_id") or ""), str(d.get("unit_id") or ""), d["address"],
                         d.get("kind") or "", d["start"], d["end"], d.get("staff_id") or "",
                         json.dumps(d.get("tenants") or []), 1 if d.get("key_entry") else 0,
                         d.get("status") or "scheduled", d.get("notes") or "", d["token"], d.get("created_by") or "",
                         json.dumps(d.get("history") or []), 1 if d.get("window") else 0, d.get("offer_id")))
        return cur.lastrowid


def update_appointment(appt_id, **fields):
    if not fields:
        return
    sets, args = ["updated=?"], [_now()]
    for k, v in fields.items():
        col = '"%s"' % k if k in ("end", "window") else k
        if k in _APPT_JSON:
            v = json.dumps(v)
        if k in ("key_entry", "window"):
            v = 1 if v else 0
        sets.append("%s=?" % col)
        args.append(v)
    args.append(int(appt_id))
    with _lock, _conn() as c:
        c.execute("UPDATE appointments SET %s WHERE id=?" % ", ".join(sets), args)


def appointment(appt_id=None, token=None):
    with _conn() as c:
        if token is not None:
            r = c.execute("SELECT * FROM appointments WHERE token=?", (str(token),)).fetchone()
        else:
            r = c.execute("SELECT * FROM appointments WHERE id=?", (int(appt_id),)).fetchone()
    return _appt(r) if r else None


def appointments(start_from=None, start_to=None, lease_id=None, statuses=None, limit=500):
    q, args = "SELECT * FROM appointments WHERE 1=1", []
    if start_from:
        q += " AND start >= ?"; args.append(start_from)
    if start_to:
        q += " AND start < ?"; args.append(start_to)
    if lease_id:
        q += " AND lease_id = ?"; args.append(str(lease_id))
    if statuses:
        q += " AND status IN (%s)" % ",".join("?" * len(statuses)); args.extend(statuses)
    q += " ORDER BY start LIMIT ?"; args.append(int(limit))
    with _conn() as c:
        return [_appt(r) for r in c.execute(q, args)]


DEFAULT_STAFF = [{"id": "brooks", "name": "Brooks", "role": "Inspector", "email": "", "phone": ""}]


def staff():
    try:
        rows = json.loads(get("staff") or "null")
    except ValueError:
        rows = None
    return rows if isinstance(rows, list) and rows else list(DEFAULT_STAFF)


def save_staff(rows):
    clean = []
    for r in rows or []:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        sid = (r.get("id") or "").strip() or "".join(ch for ch in name.lower() if ch.isalnum())[:20]
        clean.append({"id": sid, "name": name[:60], "role": (r.get("role") or "").strip()[:40],
                      "email": (r.get("email") or "").strip()[:120], "phone": (r.get("phone") or "").strip()[:30],
                      "rentcheck_email": (r.get("rentcheck_email") or "").strip()[:120]})
    set("staff", json.dumps(clean))
    return clean


# ---------- time offers (a few windows texted to the tenant, who picks one) ----------
_OFFER_JSON = ("tenants", "windows", "history")


def _offer(r):
    d = dict(r)
    for k in _OFFER_JSON:
        try:
            d[k] = json.loads(d[k]) if d.get(k) else []
        except ValueError:
            d[k] = []
    return d


def add_offer(d):
    with _lock, _conn() as c:
        cur = c.execute("""INSERT INTO offers(created,updated,batch,lease_id,unit_id,address,kind,staff_id,tenants,
                           windows,cap,token,status,sent_at,notes,created_by,history)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (_now(), _now(), d["batch"], str(d.get("lease_id") or ""), str(d.get("unit_id") or ""),
                         d["address"], d.get("kind") or "", d.get("staff_id") or "", json.dumps(d.get("tenants") or []),
                         json.dumps(d["windows"]), int(d.get("cap") or 2), d["token"], d.get("status") or "open",
                         d.get("sent_at") or "", d.get("notes") or "", d.get("created_by") or "",
                         json.dumps(d.get("history") or [])))
        return cur.lastrowid


def update_offer(offer_id, **fields):
    if not fields:
        return
    sets, args = ["updated=?"], [_now()]
    for k, v in fields.items():
        if k in _OFFER_JSON:
            v = json.dumps(v)
        sets.append("%s=?" % k)
        args.append(v)
    args.append(int(offer_id))
    with _lock, _conn() as c:
        c.execute("UPDATE offers SET %s WHERE id=?" % ", ".join(sets), args)


def offer(offer_id=None, token=None):
    with _conn() as c:
        if token is not None:
            r = c.execute("SELECT * FROM offers WHERE token=?", (str(token),)).fetchone()
        else:
            r = c.execute("SELECT * FROM offers WHERE id=?", (int(offer_id),)).fetchone()
    return _offer(r) if r else None


def offers(statuses=None, lease_id=None, batch=None, since=None, limit=300):
    q, args = "SELECT * FROM offers WHERE 1=1", []
    if statuses:
        q += " AND status IN (%s)" % ",".join("?" * len(statuses)); args.extend(statuses)
    if lease_id:
        q += " AND lease_id = ?"; args.append(str(lease_id))
    if batch:
        q += " AND batch = ?"; args.append(batch)
    if since:
        q += " AND created >= ?"; args.append(since)
    q += " ORDER BY id DESC LIMIT ?"; args.append(int(limit))
    with _conn() as c:
        return [_offer(r) for r in c.execute(q, args)]


def window_taken(batch, window_id):
    """How many households in this batch hold this window (picked it, or are booking it right now)."""
    with _conn() as c:
        r = c.execute("SELECT COUNT(*) n FROM offers WHERE batch=? AND chosen=? AND status IN ('booking','booked')",
                      (batch, window_id)).fetchone()
    return int(r["n"])


def claim_window(offer_id, window_id, cap):
    """Atomically hold a window for this household if the batch still has room. True if held."""
    with _lock:
        c = _conn()
        c.isolation_level = None          # we run the transaction ourselves
        try:
            c.execute("BEGIN IMMEDIATE")
            o = c.execute("SELECT batch, status FROM offers WHERE id=?", (int(offer_id),)).fetchone()
            if not o or o["status"] not in ("open", "no_response", "none_work"):
                c.execute("ROLLBACK")
                return False
            n = c.execute("SELECT COUNT(*) n FROM offers WHERE batch=? AND chosen=? AND status IN ('booking','booked')",
                          (o["batch"], window_id)).fetchone()["n"]
            if n >= int(cap):
                c.execute("ROLLBACK")
                return False
            c.execute("UPDATE offers SET status='booking', chosen=?, updated=? WHERE id=?",
                      (window_id, _now(), int(offer_id)))
            c.execute("COMMIT")
            return True
        except Exception:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            c.close()
