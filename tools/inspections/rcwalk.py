"""Which schedule rows already have an inspection waiting in RentCheck, and creating the walkthrough when not.

The Inspection Schedule is worked out from Rentvine leases and finished reports. RentCheck's own automations
(Post Move-In: 90 days after lease start; Pre-Renewal: 90 days before lease end) create walkthroughs on their
dates, but nothing creates them for month-to-month or long leases, or for units that were already overdue.
So every row shows the open RentCheck inspection for that unit (or "Not in RentCheck"), and staff can create
it with one click. Booking a visit moves the open walkthrough's due date to the visit day, or, for a routine
walkthrough with nothing open, creates it assigned to the visiting inspector (appts._rentcheck_sync).

Open = Scheduled, Not Started, Started, Revision Requested. Submitted (Awaiting/In Review) shows as submitted.
"""
import time, datetime, json
from . import rentcheck, store

OPEN = ("Scheduled", "Not Started", "Started", "Revision Requested")
SUBMITTED = ("Awaiting Review", "In Review")
WALK_TEMPLATE = "D&S Biannual Walkthrough"
_cache = {"at": 0, "by_unit": None}


def _key(address, unit=""):
    from .schedule import norm_address
    return norm_address("%s %s" % (address or "", unit or ""))


def open_inspections(force=False):
    """{normalized address: [ {id, template, status, due, url} ]}, cached for 5 minutes."""
    if not rentcheck.configured():
        return {}
    if not force and _cache["by_unit"] is not None and time.time() - _cache["at"] < 300:
        return _cache["by_unit"]
    out = {}
    rows = rentcheck.list_inspections(statuses=OPEN + SUBMITTED, page_size=100, max_pages=5)
    for r in rows:
        s = rentcheck.summary(r)
        item = {"id": s["id"], "template": s.get("template") or "", "status": s.get("status") or "",
                "due": str(r.get("effective_due_date") or "")[:10], "url": s.get("url"),
                "property_id": (r.get("property") or {}).get("id")}
        for k in {_key(s.get("address"), s.get("unit")), _key(s.get("address"))}:
            out.setdefault(k, []).append(item)
    _cache.update(at=time.time(), by_unit=out)
    return out


def for_row(row, index=None):
    index = open_inspections() if index is None else index
    hits = index.get(_key(row.get("address"))) or []
    seen, out = set(), []
    for h in hits:
        if h["id"] not in seen:
            seen.add(h["id"])
            out.append(h)
    return out


def walkthrough_template():
    cached = store.get("rc_walk_template")
    if cached:
        try:
            return json.loads(cached)
        except ValueError:
            pass
    for t in rentcheck._list(rentcheck.get("/v1/inspection-templates"), "templates"):
        if isinstance(t, dict) and (t.get("name") or "").strip().lower() == WALK_TEMPLATE.lower():
            found = {"id": t["id"], "name": t["name"]}
            store.set("rc_walk_template", json.dumps(found))
            return found
    raise RuntimeError("Couldn't find the '%s' template in RentCheck." % WALK_TEMPLATE)


def create_walkthrough(lease_id, staff_id, due_date=None, author="", exact_due=False):
    """Create the routine walkthrough in RentCheck for a schedule row, assigned to the inspector."""
    from . import schedule, movein
    row = next((r for r in (schedule.load() or {}).get("rows", []) if str(r.get("lease_id")) == str(lease_id)), None)
    if not row:
        raise ValueError("That lease isn't on the inspection schedule.")
    have = [h for h in for_row(row, open_inspections(force=True)) if h["status"] in OPEN]
    if have:
        raise ValueError("RentCheck already has %s (%s, due %s)." % (have[0]["template"], have[0]["status"],
                                                                     have[0]["due"] or "no date"))
    staff = next((s for s in store.staff() if s["id"] == staff_id), None)
    rc_email = (staff or {}).get("rentcheck_email") or (staff or {}).get("email")
    if not rc_email:
        raise ValueError("%s has no RentCheck login email (Inspections > Settings)." % ((staff or {}).get("name") or "The inspector"))
    rc = movein.rc_property(row.get("unit_id"), row["address"])
    if not rc:
        raise ValueError("Couldn't find this unit in RentCheck.")
    today = datetime.date.today()
    due = None
    try:
        due = datetime.date.fromisoformat(str(due_date or row.get("due") or "")[:10])
    except ValueError:
        due = None
    if exact_due and due and due >= today:
        pass                                  # booked visit: due the day of the visit
    elif not due or due < today + datetime.timedelta(days=2):
        due = today + datetime.timedelta(days=7)
    tmpl = walkthrough_template()
    body = {"inspection_template_id": tmpl["id"], "property_ids": [rc["id"]], "due_date": "%s 23:59:00" % due,
            "user_timezone": "America/New_York", "fast_track": True,
            "recipients": {"type": "teammates", "teammate_emails": {rc["id"]: [rc_email]}}}
    res = rentcheck._data(rentcheck.request("POST", "/v2/inspections", body)) or {}
    ok = res.get("success") or []
    if not ok:
        errs = "; ".join(str(e.get("reason") or e) for e in res.get("errors") or []) or "RentCheck created nothing"
        raise RuntimeError(errs)
    iid = (ok[0].get("inspection") or {}).get("id")
    _cache.update(at=0, by_unit=None)
    store.log("schedule", "Created the routine walkthrough in RentCheck for %s, assigned to %s, due %s%s" % (
        row["address"], staff["name"], due.isoformat(), (" (" + author + ")") if author else ""), ref=iid)
    return {"inspection_id": iid, "due": due.isoformat(), "assigned": staff["name"]}


def move_due_to(address, date_iso):
    """When an appointment is booked or moved, set the open RentCheck walkthrough's due date to that day."""
    try:
        hits = [h for h in for_row({"address": address}, open_inspections(force=True))
                if h["status"] in ("Scheduled", "Not Started", "Started")
                and "move" not in (h["template"] or "").lower()]
        if not hits:
            return "No open inspection in RentCheck to update"
        rentcheck.request("PUT", "/v1/inspections/%s" % hits[0]["id"], {"due_date": "%s 23:59:00" % date_iso[:10]})
        _cache.update(at=0, by_unit=None)
        return "RentCheck due date set to %s" % date_iso[:10]
    except Exception as e:
        return "RentCheck due date not changed: %s" % e
