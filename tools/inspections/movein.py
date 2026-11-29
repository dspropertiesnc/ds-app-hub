"""Move-in inspections: the tenant's move-in inspection goes out on the lease start date, due 5 days after the
move-in date, full detail. Exceptions (e.g. 1401 Pebble Dr: lease starts 12/01 but they move in 01/01, so the
inspection goes out 01/01 and is due 01/05) are stored here and used when the inspection is created, or pushed
onto it if it already exists.

Why the hub creates them: RentCheck's plan allows 2 automations, and both are used by the walkthroughs (Post
Move-In: 90 days after lease start; Pre-Renewal: 90 days before lease end; set 11/29, Fast-Track on). A third
automation is refused with "Upgrade to access additional inspection automations." So every hour the hub reads
Rentvine for leases starting in the next few days (or the last few, as a catch-up), keeps the real move-ins
(renewals keep their old move-in date and are skipped), and creates the inspection with POST /v2/inspections:
D&S Move-in template, invite on the lease start date, assigned to the lease's residents (falling back to the
tenants' emails from Rentvine when RentCheck hasn't synced them yet), Fast-Track off.

Modes (setting movein_mode): off, preview (list what it would create, create nothing), live.
Due dates can only be changed while the inspection is Scheduled or In Progress (PUT /v1/inspections/{id}).
"""
import os, re, json, datetime
from . import rentcheck, store

DUE_DAYS = int(os.getenv("MOVEIN_DUE_DAYS", "5"))
LOOKAHEAD_DAYS = int(os.getenv("MOVEIN_LOOKAHEAD_DAYS", "3"))    # create this many days before the lease starts
CATCHUP_DAYS = int(os.getenv("MOVEIN_CATCHUP_DAYS", "5"))        # and still create one this many days after
RENEWAL_GAP_DAYS = 30        # a move-in date this long before the lease start means a renewal, not a move-in
OPEN_STATUSES = ("Scheduled", "Not Started", "Started")
TZ = "America/New_York"


def _is_movein(name):
    t = re.sub(r"[^a-z]", "", (name or "").lower())
    return "movein" in t and "post" not in t


def _d(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10]) if s and not str(s).startswith("0000") else None
    except (TypeError, ValueError):
        return None



def mode():
    m = store.get("movein_mode")
    return m if m in ("off", "preview", "live") else "preview"


# ---------- RentCheck lookups ----------
def automations():
    rows = rentcheck._list(rentcheck.get("/v1/automations"), "automations")
    return [r for r in rows if isinstance(r, dict)]


def movein_template():
    """The D&S move-in template (id, name). Cached in settings after the first lookup."""
    cached = store.get("movein_template")
    if cached:
        try:
            t = json.loads(cached)
            if t.get("id"):
                return t
        except ValueError:
            pass
    found = []
    try:
        for t in rentcheck._list(rentcheck.get("/v1/inspection-templates"), "templates"):
            if isinstance(t, dict) and _is_movein(t.get("name")) and t.get("is_published") is not False:
                found.append({"id": t.get("id"), "name": t.get("name") or ""})
    except Exception:
        found = []
    if not found:      # older accounts: learn it from recent move-in inspections
        for row in rentcheck.list_inspections(statuses=None, page_size=100, max_pages=5):
            t = row.get("inspection_template") or {}
            if t.get("id") and _is_movein(t.get("name")):
                found.append({"id": t["id"], "name": t.get("name") or ""})
    if not found:
        return None
    best = sorted(found, key=lambda t: (not t["name"].lower().startswith("d&s"), t["name"]))[0]
    store.set("movein_template", json.dumps(best))
    return best


def rc_property(unit_id, address):
    """The RentCheck unit for a Rentvine unit: matched on RentCheck's Rentvine sync id ("unit-125"), or the
    address when the sync id isn't there."""
    from .schedule import norm_address
    rows = rentcheck._list(rentcheck.get("/v3/properties/units", {"search": address}), "units")
    want = "unit-%s" % unit_id
    for r in rows:
        if str((r.get("sync_data") or {}).get("id") or "") == want:
            return r
    key = norm_address(address)
    same = [r for r in rows if norm_address("%s %s" % (r.get("address") or "", r.get("address_2") or "")) == key
            or norm_address(r.get("address")) == key]
    return same[0] if len(same) == 1 else None


def existing_movein(rc_property_id, address, since):
    """A move-in inspection already on this unit: any open one, or one due/completed since `since`."""
    for r in rentcheck.list_inspections(statuses=None, search=address, page_size=25, max_pages=1):
        if str((r.get("property") or {}).get("id") or "") != str(rc_property_id):
            continue
        if not _is_movein((r.get("inspection_template") or {}).get("name")):
            continue
        status = r.get("inspection_status") or ""
        when = _d(r.get("completed_date")) or _d(r.get("effective_due_date"))
        if status in OPEN_STATUSES or (when and when >= since):
            return {"id": r.get("id"), "status": status, "due": str(r.get("effective_due_date") or "")[:10]}
    return None


# ---------- planning ----------
def _matching_override(address, overrides):
    from .schedule import norm_address
    key = norm_address(address)
    for o in overrides:
        k = norm_address(o["address"])
        if k == key or key.startswith(k + " ") or k.startswith(key + " "):
            return o
    return None


def plan(today=None, leases=None):
    """Every new move-in starting soon (or just started), with the dates the inspection would get and whether
    it still needs creating. Reads Rentvine leases, then RentCheck for each candidate."""
    from . import schedule
    today = today or datetime.date.today()
    lo, hi = today - datetime.timedelta(days=CATCHUP_DAYS), today + datetime.timedelta(days=LOOKAHEAD_DAYS)
    overrides = store.movein_overrides(status="pending")
    skips = store.schedule_skips()
    out = []
    for L in (leases if leases is not None else schedule._current_leases()):
        lease, unit, prop = L["lease"], L["unit"], L["property"]
        start, move_in = _d(lease.get("startDate")), _d(lease.get("moveInDate"))
        if not start or not (lo <= start <= hi):
            continue
        address = schedule._unit_label(unit, prop)
        row = {"lease_id": str(lease.get("leaseID") or ""), "unit_id": str(unit.get("unitID") or lease.get("unitID")
                                                                            or ""),
               "address": address, "start": start.isoformat(), "move_in": move_in.isoformat() if move_in else "",
               "lease_status": {"1": "pending", "2": "active"}.get(str(lease.get("primaryLeaseStatusID")), ""),
               "action": "create", "reason": "", "tenants": [], "override_id": None}
        if move_in and move_in < start - datetime.timedelta(days=RENEWAL_GAP_DAYS):
            continue                                  # renewal: same tenant, no move-in inspection
        if schedule.SKIP_UNITS.search(address) or schedule.SKIP_UNITS.search(unit.get("name") or ""):
            continue                                  # rooms for rent aren't inspected
        if any(a in address.lower() for a in schedule.ANNUAL) or schedule.is_skipped(address, skips):
            continue
        done = store.movein_created_for(row["lease_id"])
        o = _matching_override(address, overrides)
        invite = _d(o["invite_date"]) if o and o.get("invite_date") else start
        due = _d(o["due_date"]) if o else max(start, move_in or start) + datetime.timedelta(days=DUE_DAYS)
        if not o and due < today + datetime.timedelta(days=2):
            due = today + datetime.timedelta(days=2)  # catch-up: give them at least 2 days
        row.update({"invite": invite.isoformat(), "due": due.isoformat(), "override_id": o["id"] if o else None,
                    "override_note": (o or {}).get("note") or ""})
        if done and done.get("status") == "created":
            row.update(action="created", inspection_id=done.get("inspection_id"),
                       reason="Created %s" % (done.get("ts") or "")[:10])
            out.append(row)
            continue
        try:
            tenants, _, _ = schedule._lease_detail(row["lease_id"])
            row["tenants"] = [{"name": t["name"], "email": t["email"]} for t in tenants if not t.get("cosigner")]
        except Exception as e:
            row["reason"] = "Couldn't read the tenants: %s" % e
        try:
            rc = rc_property(row["unit_id"], address)
            if not rc:
                row.update(action="skip", reason="No matching unit in RentCheck yet (it syncs from Rentvine)")
            else:
                row["rc_property_id"] = rc.get("id")
                have = existing_movein(rc["id"], address, start - datetime.timedelta(days=30))
                if have:
                    row.update(action="exists", inspection_id=have["id"],
                               reason="RentCheck already has a move-in (%s, due %s)" % (have["status"], have["due"]))
        except Exception as e:
            row.update(action="skip", reason="RentCheck lookup failed: %s" % e)
        out.append(row)
    out.sort(key=lambda r: (r["start"], r["address"]))
    return out


# ---------- creating ----------
def _body(row, template_id, recipients):
    today = datetime.date.today()
    body = {"inspection_template_id": template_id, "property_ids": [row["rc_property_id"]],
            "due_date": "%s 23:59:00" % row["due"], "user_timezone": TZ, "fast_track": False,
            "recipients": recipients}
    if _d(row["invite"]) and _d(row["invite"]) > today:
        body["invite_date"] = "%s 09:00:00" % row["invite"]   # before that it goes out right away
    return body


def _post(body):
    """POST /v2/inspections. Returns (inspection_id, error). Raises when the outcome is unknown (timeout, 5xx),
    so a retry with other recipients can't double-create."""
    try:
        res = rentcheck._data(rentcheck.request("POST", "/v2/inspections", body)) or {}
    except Exception as e:
        if re.search(r"\b4\d\d\b", str(e)):        # RentCheck refused it: nothing was created
            return None, str(e)
        raise
    ok = res.get("success") or []
    if ok:
        return (ok[0].get("inspection") or {}).get("id") or "?", None
    errs = res.get("errors") or []
    return None, "; ".join(str(e.get("reason") or e) for e in errs) or "RentCheck created nothing"


def create(row, template=None):
    """Create one move-in inspection from a plan() row."""
    template = template or movein_template()
    if not template:
        raise RuntimeError("Couldn't find the D&S Move-in template in RentCheck.")
    who = "future" if _d(row["start"]) > datetime.date.today() else "current"
    insp, err = _post(_body(row, template["id"], {"type": "residents", "resident_type": who}))
    sent_to = "the lease's residents"
    if not insp:
        emails = sorted({t["email"].strip().lower() for t in row.get("tenants") or [] if t.get("email")})
        if not emails:
            raise RuntimeError("%s (and no tenant emails in Rentvine to fall back on)" % err)
        first_err = err
        insp, err = _post(_body(row, template["id"], {"type": "emails", "emails": emails}))
        sent_to = "%d tenant email%s from Rentvine" % (len(emails), "" if len(emails) == 1 else "s")
        if not insp:
            raise RuntimeError("%s / %s" % (first_err, err))
    when = "on %s" % row["invite"] if _d(row["invite"]) > datetime.date.today() else "now"
    store.record_movein(row["lease_id"], row["address"], row.get("unit_id"), row.get("rc_property_id"), insp,
                        row["invite"], row["due"], sent_to, "created")
    store.log("movein", "Created the move-in inspection for %s: goes to %s %s, due %s" % (
        row["address"], sent_to, when, row["due"]), ref=insp)
    if row.get("override_id"):
        store.update_movein_override(row["override_id"], "applied", inspection_id=insp,
                                     detail="Created with send %s, due %s" % (row["invite"], row["due"]))
    return {"inspection_id": insp, "sent_to": sent_to, "when": when}


def run(live=None, today=None):
    """Hourly: plan, then create what's missing when the mode is live."""
    m = mode()
    if m == "off" and live is None:
        return {"mode": m}
    if not rentcheck.configured():
        return {"mode": m, "skipped": "RentCheck isn't connected"}
    live = (m == "live") if live is None else live
    rows = plan(today=today)
    todo = [r for r in rows if r["action"] == "create"]
    made, failed = [], []
    if live:
        tmpl = movein_template() if todo else None
        for r in todo:
            try:
                made.append(dict(r, **create(r, tmpl)))
            except Exception as e:
                failed.append(r["address"])
                store.record_movein(r["lease_id"], r["address"], r.get("unit_id"), r.get("rc_property_id"), "",
                                    r["invite"], r["due"], "", "failed", detail=str(e)[:300])
                store.log("movein", "Couldn't create the move-in inspection for %s: %s" % (r["address"], e),
                          ok=False, ref=r["lease_id"])
    elif todo:
        store.log("movein", "Preview: would create %d move-in inspection%s (%s)" % (
            len(todo), "" if len(todo) == 1 else "s", ", ".join(r["address"] for r in todo)))
    return {"mode": m, "live": live, "planned": rows, "created": len(made), "failed": failed}


def status():
    tmpl = None
    try:
        t = store.get("movein_template")
        tmpl = json.loads(t) if t else None
    except ValueError:
        pass
    return {"mode": mode(), "template": tmpl, "due_days": DUE_DAYS, "lookahead_days": LOOKAHEAD_DAYS,
            "catchup_days": CATCHUP_DAYS, "created": store.movein_created(limit=30)}


# ---------- exceptions (overrides) ----------
def _norm(a):
    from .schedule import norm_address
    return norm_address(a)


def find_open_movein(address):
    """The open (not yet completed) move-in inspection for an address, newest first."""
    rows = rentcheck.list_inspections(statuses=OPEN_STATUSES, search=address, page_size=25, max_pages=1)
    key = _norm(address)
    hits = []
    for r in rows:
        s = rentcheck.summary(r)
        if not _is_movein(s.get("template")):
            continue
        full = _norm("%s %s" % (s.get("address") or "", s.get("unit") or ""))
        if full == key or full.startswith(key + " ") or key.startswith(full + " ") or _norm(s.get("address")) == key:
            hits.append((s, r))
    hits.sort(key=lambda h: str(h[1].get("effective_due_date") or ""), reverse=True)
    return hits[0] if hits else (None, None)


def _valid_date(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def add_override(address, due_date, invite_date=None, note="", author=""):
    due = _valid_date(due_date)
    if not address or not due:
        raise ValueError("An address and a due date (YYYY-MM-DD) are required.")
    inv = _valid_date(invite_date) if invite_date else None
    oid = store.add_movein_override(address.strip(), due.isoformat(), inv.isoformat() if inv else "", note, author)
    store.log("movein", "Move-in exception for %s: due %s%s%s" % (
        address, due.isoformat(), (", send on " + inv.isoformat()) if inv else "", (" (" + note + ")") if note else ""),
        ref=str(oid))
    try:
        apply_overrides(only_id=oid)
    except Exception as e:
        store.log("movein", "Couldn't apply the %s exception yet: %s" % (address, e), ok=False, ref=str(oid))
    return store.movein_overrides(limit=1, oid=oid)[0]


def apply_overrides(only_id=None):
    """Push pending exceptions onto RentCheck once the inspection exists. Runs every hour."""
    if not rentcheck.configured():
        return {"skipped": "RentCheck isn't connected"}
    done, waiting, failed = 0, 0, 0
    today = datetime.date.today()
    for o in store.movein_overrides(status="pending"):
        if only_id and o["id"] != only_id:
            continue
        try:
            summ, row = find_open_movein(o["address"])
            if not summ:
                if _valid_date(o["due_date"]) and _valid_date(o["due_date"]) < today:
                    store.update_movein_override(o["id"], "expired", detail="No open move-in inspection was found "
                                                 "before the new due date passed.")
                else:
                    waiting += 1
                continue
            body = {"due_date": "%s 23:59:00" % o["due_date"]}
            if o.get("invite_date") and summ.get("status") == "Scheduled":
                body["invite_date"] = "%sT13:00:00.000Z" % o["invite_date"]
            rentcheck.request("PUT", "/v1/inspections/%s" % summ["id"], body)
            store.update_movein_override(o["id"], "applied", inspection_id=summ["id"],
                                         detail="Set due %s%s on the RentCheck inspection" % (
                                             o["due_date"], (", invite " + o["invite_date"]) if "invite_date" in body
                                             else ""))
            store.log("movein", "Applied the move-in exception at %s: RentCheck inspection now due %s" % (
                o["address"], o["due_date"]), ref=summ["id"])
            done += 1
        except Exception as e:
            failed += 1
            store.log("movein", "Move-in exception at %s failed: %s" % (o["address"], e), ok=False, ref=str(o["id"]))
    return {"applied": done, "waiting": waiting, "failed": failed}
