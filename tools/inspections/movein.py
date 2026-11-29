"""Move-in inspections: a RentCheck automation sends the tenant's move-in inspection on the lease start date,
due 5 days later. Exceptions (e.g. 1401 Pebble Dr: lease starts 12/01 but they move in 01/01, so the
inspection is due 01/05) are stored here and pushed onto the inspection once RentCheck creates it.

RentCheck API (Automations): POST /v1/automations creates an automation in the deactivated state; a PUT with
{"active": true} turns it on. Trigger "lease-start"; creation_date {unit: days, value: 0, condition: after,
due_date_after_days: 5}; assigned to the incoming ("future") residents; every unit; full detail.
Walkthroughs (RentCheck's built-in Post Move-In / Pre-Renewal automations) were set on 11/29 to 90 days after
lease start and 90 days before lease end, Fast-Track on; every other inspection type stays full detail.
Due dates can only be changed while the inspection is Scheduled or In Progress (PUT /v1/inspections/{id}).
"""
import os, re, json, datetime
from . import rentcheck, store

DUE_DAYS = int(os.getenv("MOVEIN_DUE_DAYS", "5"))
AUTOMATION_NAME = "D&S Move-in (sent on lease start, due in %d days)" % DUE_DAYS
OPEN_STATUSES = ("Scheduled", "Not Started", "Started")


def _is_movein(name):
    t = re.sub(r"[^a-z]", "", (name or "").lower())
    return "movein" in t


# ---------- the automation ----------
def automations():
    rows = rentcheck._list(rentcheck.get("/v1/automations"), "automations")
    return [r for r in rows if isinstance(r, dict)]


def movein_automation():
    """The automation that sends move-in inspections, if one exists."""
    for a in automations():
        tmpl = (a.get("inspection_template") or {}).get("name") or ""
        if _is_movein(tmpl) and a.get("trigger_type") in ("lease-start", "tenant-move-in"):
            return a
    return None


def movein_template():
    """The D&S move-in template (id, name), found from recent move-in inspections."""
    seen = {}
    for row in rentcheck.list_inspections(statuses=None, page_size=100, max_pages=5):
        t = row.get("inspection_template") or {}
        if t.get("id") and _is_movein(t.get("name")):
            seen[t["id"]] = t.get("name")
    if not seen:
        return None
    best = sorted(seen.items(), key=lambda kv: (not kv[1].lower().startswith("d&s"), kv[1]))[0]
    return {"id": best[0], "name": best[1]}


def status():
    out = {"automation": None, "template": None, "error": None}
    try:
        a = movein_automation()
        if a:
            cd = a.get("creation_date") or {}
            out["automation"] = {"id": a.get("id"), "name": a.get("name"), "active": str(a.get("active")) == "True"
                                 or a.get("active") is True, "trigger": a.get("trigger_type"),
                                 "template": (a.get("inspection_template") or {}).get("name"),
                                 "when": "%s %s %s" % (cd.get("value"), cd.get("unit"), cd.get("condition")),
                                 "due_days": cd.get("due_date_after_days")}
    except Exception as e:
        out["error"] = str(e)
    return out


def create_automation():
    """Create and switch on the move-in automation. Refuses if one already exists."""
    if movein_automation():
        raise RuntimeError("A move-in automation already exists in RentCheck.")
    tmpl = movein_template()
    if not tmpl:
        raise RuntimeError("Couldn't find the move-in template in RentCheck.")
    body = {"name": AUTOMATION_NAME, "selection_type": {"type": "all_units"},
            "inspection_template_id": tmpl["id"],
            "creation_date": {"unit": "days", "value": 0, "condition": "after", "due_date_after_days": DUE_DAYS},
            "trigger_type": "lease-start",
            # "future" = the incoming residents of the new lease. "current" would be the outgoing tenant on a
            # turnover, or nobody on a vacant unit. Move-ins are full detail (no fast-track).
            "assignment_type": {"type": "residents", "resident_type": "future"},
            "fast_track": False,
            "recurrence": {"frequency": "does_not_repeat"}}
    created = rentcheck._data(rentcheck.request("POST", "/v1/automations", body)) or {}
    aid = created.get("id")
    if not aid:
        raise RuntimeError("RentCheck didn't return the new automation.")
    rentcheck.request("PUT", "/v1/automations/%s" % aid, {"active": True})
    store.log("movein", "Created and turned on the RentCheck automation '%s' (template %s): move-in inspection "
              "sent on the lease start date, due %d days later" % (AUTOMATION_NAME, tmpl["name"], DUE_DAYS),
              ref=aid)
    return {"id": aid, "template": tmpl}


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
