"""Inspection schedule: every current lease, its last inspection, and when the next one is due.

Cadence (John, Nov 29 2026):
  - Lease of 18 months or less (the 12-month leases): a walkthrough 90 days after the lease starts and
    90 days before it ends. Any walkthrough from the lease start on counts toward the 90-day one (John,
    Dec 17 2026: e.g. a late renewal walkthrough done in the new lease's first month).
  - Month-to-month, or a lease longer than 18 months: every 6 months from the last inspection.
  - 1560 NC Hwy 68 (commercial): once a year.
  - Room-for-rent units (unit name contains "Room") aren't inspected and don't appear.
  - Staff can take a unit off the schedule with a reason (e.g. 1813/1815 Willora St, being sold); it's hidden
    until put back. Taking off "1813 Willora St" also hides its units ("1813 Willora St, A"). Other once-a-year properties: INSPECTIONS_ANNUAL (comma-
    separated address fragments).

"Last inspection" counts agent-conducted RentCheck inspections only (walkthroughs, new occupied, etc.), read
from RentCheck itself (full history) plus the report PDFs synced into Rentvine. Tenant move-in/move-out
reports don't count. A whole-house report (no unit in the address) counts for every unit/room at that address
unless the unit has its own reports.

Each row also carries what the team needs when scheduling: tenants and their contact info, pets on the
lease (type, name, weight), the number of people on the lease, and lease dates.
"""
import os, re, json, datetime, threading
from . import rv, rules, store

# Room-for-rent units aren't inspected (John, Nov 29 2026): any unit whose name says "Room".
SKIP_UNITS = re.compile(os.getenv("INSPECTIONS_SKIP_UNITS", r"\broom\b"), re.I)

WINDOW = 60          # an inspection within 60 days before a checkpoint satisfies it
SOON = 30            # "due soon" when the next checkpoint is within 30 days
ANNUAL = [a.strip().lower() for a in os.getenv("INSPECTIONS_ANNUAL", "1560 NC Highway 68,1560 NC Hwy 68").split(",")
          if a.strip()]

_SUFFIX = {"drive": "dr", "street": "st", "road": "rd", "lane": "ln", "avenue": "ave", "court": "ct",
           "circle": "cir", "place": "pl", "boulevard": "blvd", "parkway": "pkwy", "terrace": "ter",
           "trail": "trl", "highway": "hwy", "north": "n", "south": "s", "east": "e", "west": "w",
           "apartment": "", "apt": "", "unit": "", "suite": "", "ste": ""}


def norm_address(s):
    """'1010 Idlewood Drive, Unit B' -> '1010 idlewood dr b' (so titles and Rentvine addresses line up)."""
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower().replace("#", " "))
    words = [_SUFFIX.get(w, w) for w in s.split()]
    return " ".join(w for w in words if w)


def _d(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30,
                      31, 30, 31][m - 1])
    return datetime.date(y, m, day)


def _months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month) + (b.day - a.day) / 30.0


# ---------- the cadence rule ----------
def next_due(lease_start, lease_end, month_to_month, inspections, today=None, annual=False):
    """-> {"due": date|None, "reason": str, "status": overdue|soon|ok|done, "checkpoints": [...]}.

    inspections: sorted list of dates of completed agent inspections at this unit.
    """
    today = today or datetime.date.today()
    last = max(inspections) if inspections else None
    if annual or month_to_month or not lease_end or not lease_start or \
            _months_between(lease_start, lease_end) > 18:
        months = 12 if annual else 6
        base = last or lease_start
        if not base:
            return {"due": None, "reason": "No lease start date", "status": "ok", "checkpoints": []}
        if not last and lease_start + datetime.timedelta(days=90) < today - datetime.timedelta(days=60):
            return {"due": today, "reason": "No inspection on record", "status": "overdue",
                    "checkpoints": [], "never": True}
        if last:
            due, reason = _add_months(base, months), "%d months after the last inspection" % months
        else:
            due = lease_start + datetime.timedelta(days=90)
            reason = "90 days after the lease started (no inspection on record)"
        return {"due": due, "reason": reason, "status": _status(due, today), "checkpoints": [due.isoformat()]}

    first = lease_start + datetime.timedelta(days=90)
    second = lease_end - datetime.timedelta(days=90)
    cps = [(first, "90 days after the lease starts")]
    if (second - first).days >= WINDOW:
        cps.append((second, "90 days before the lease ends"))
    for i, (c, why) in enumerate(cps):
        nxt = cps[i + 1][0] if i + 1 < len(cps) else None
        lo = c - datetime.timedelta(days=WINDOW)
        if i == 0:
            lo = min(lo, lease_start)     # anything since the lease started covers the 90-day walkthrough
        hi = (nxt - datetime.timedelta(days=WINDOW)) if nxt else datetime.date.max
        covered = any(lo <= d < hi for d in inspections)
        if covered:
            continue
        if nxt and today >= nxt - datetime.timedelta(days=WINDOW):
            continue      # missed, and the next checkpoint is already in play
        return {"due": c, "reason": why, "status": _status(c, today),
                "checkpoints": [x.isoformat() for x, _ in cps]}
    return {"due": None, "reason": "Both walkthroughs for this lease term are done", "status": "done",
            "checkpoints": [x.isoformat() for x, _ in cps]}


def _status(due, today):
    if due < today:
        return "overdue"
    if (due - today).days <= SOON:
        return "soon"
    return "ok"


# ---------- data ----------
def _current_leases():
    out, page = [], 1
    while page <= 10:
        data = rv._get("/leases", {"page": page, "pageSize": 500, "includes": "property"})
        items = rv._items(data)
        for it in items:
            if not isinstance(it, dict):
                continue
            lease = it.get("lease") or {}
            status = str(lease.get("primaryLeaseStatusID") or lease.get("leaseStatusID") or "")
            if status not in ("1", "2"):          # pending or active
                continue
            mo = _d(lease.get("moveOutDate"))
            if mo and mo < datetime.date.today():
                continue
            out.append({"lease": lease, "unit": it.get("unit") or {}, "property": it.get("property") or {}})
        if len(items) < 500:
            break
        page += 1
    return out


def _lease_detail(lease_id):
    d = rv._get("/leases/%s" % int(lease_id), {"includes": "tenants,pets,occupants"}) or {}
    tenants = []
    for t in d.get("tenants") or []:
        c, lt = (t.get("contact") or {}), (t.get("leaseTenant") or {})
        if str(lt.get("isActive", "1")) == "0" or lt.get("moveOutDate"):
            continue
        tenants.append({"name": c.get("name") or "", "email": c.get("email") or "", "phone": c.get("phone") or "",
                        "primary": str(lt.get("isPrimary")) == "1", "cosigner": str(lt.get("isCosigner")) == "1"})
    pets = [{"type": p.get("type") or "Animal", "name": p.get("name") or "", "weight": p.get("weight") or "",
             "service": str(p.get("isServiceAnimal")) == "1", "esa": str(p.get("isEmotionalSupportAnimal")) == "1"}
            for p in d.get("pets") or [] if isinstance(p, dict)]
    occupants = [{"name": o.get("name") or ""} for o in d.get("occupants") or [] if isinstance(o, dict)]
    return tenants, pets, occupants


def _unit_label(unit, prop):
    addr = (unit.get("address") or prop.get("address") or "").strip()
    a2 = (unit.get("address2") or "").strip()
    name = (unit.get("name") or "").strip()
    extra = a2 or name
    return ("%s, %s" % (addr, extra)) if extra and extra.lower() not in addr.lower() else addr


def build(progress=None):
    """Read Rentvine and compute the whole schedule. ~1 call per current lease, so it runs in the background."""
    today = datetime.date.today()
    if progress:
        progress("Reading inspection reports")
    hist = {}
    for f in rv.inspection_files():
        p = f["parsed"]
        if not p["final"] or p["tenant_conducted"] or not p["date"]:
            continue
        hist.setdefault(norm_address(p["address"]), set()).add((p["date"], p["template"]))
    try:
        from . import rentcheck
        if rentcheck.configured():
            if progress:
                progress("Reading RentCheck history")
            for row in rentcheck.list_inspections(page_size=100, max_pages=30):
                sm = rentcheck.summary(row)
                date = (sm.get("approved") or sm.get("completed") or "")[:10]
                if not date or rules.is_tenant_conducted(sm.get("template")) or not sm.get("address"):
                    continue
                key = norm_address("%s %s" % (sm["address"], sm.get("unit") or ""))
                hist.setdefault(key, set()).add((date, sm.get("template") or "Inspection"))
    except Exception as e:
        store.log("schedule", "RentCheck history unavailable, using Rentvine reports only: %s" % e, ok=False)
    if progress:
        progress("Reading leases")
    leases = _current_leases()
    rows = []
    for i, L in enumerate(leases):
        if progress and i % 5 == 0:
            progress("Reading lease %d of %d" % (i + 1, len(leases)))
        lease, unit, prop = L["lease"], L["unit"], L["property"]
        label = _unit_label(unit, prop)
        if SKIP_UNITS.search(" ".join([unit.get("name") or "", unit.get("address2") or "", label])):
            continue
        key = norm_address(label)
        street = norm_address(unit.get("address") or prop.get("address") or "")
        own = set(hist.get(key, set()))
        if not own and key != street:
            own = set(hist.get(street, set()))      # whole-house reports cover rooms/units without their own
        insp = sorted(_dedupe(own))
        dates = [_d(x[0]) for x in insp if _d(x[0])]
        start, end = _d(lease.get("startDate")), _d(lease.get("endDate"))
        mtm = str(lease.get("isMonthToMonth")) == "1" or (end is not None and end < today)
        annual = any(a in label.lower() or norm_address(a) in key for a in ANNUAL)
        due = next_due(start, end, mtm, dates, today=today, annual=annual)
        try:
            tenants, pets, occupants = _lease_detail(lease.get("leaseID"))
        except Exception as e:
            tenants, pets, occupants = [], [], []
            store.log("schedule", "Couldn't read lease %s: %s" % (lease.get("leaseID"), e), ok=False)
        people = [t for t in tenants if not t["cosigner"]]
        rows.append({
            "lease_id": str(lease.get("leaseID")), "unit_id": str(unit.get("unitID") or lease.get("unitID") or ""),
            "property_id": str(prop.get("propertyID") or lease.get("propertyID") or ""),
            "address": label, "city": unit.get("city") or prop.get("city") or "",
            "state": unit.get("stateID") or prop.get("stateID") or "NC",
            "lat": _coord(unit.get("latitude") or prop.get("latitude")),
            "lng": _coord(unit.get("longitude") or prop.get("longitude")),
            "lease_status": "pending" if str(lease.get("primaryLeaseStatusID")) == "1" else "active",
            "start": start.isoformat() if start else "", "end": end.isoformat() if end else "",
            "move_in": lease.get("moveInDate") or "", "month_to_month": mtm, "annual": annual,
            "last": {"date": insp[-1][0], "template": insp[-1][1]} if insp else None,
            "inspections": [{"date": d, "template": t} for d, t in insp[-6:]],
            "due": due["due"].isoformat() if due["due"] else "", "reason": due["reason"], "status": due["status"],
            "never": bool(due.get("never")),
            "tenants": tenants, "pets": pets, "occupants": occupants,
            "occupant_count": len(people) + len(occupants),
        })
    order = {"overdue": 0, "soon": 1, "ok": 2, "done": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["due"] or "9999", r["address"]))
    result = {"built": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z", "rows": rows,
              "counts": {k: sum(1 for r in rows if r["status"] == k) for k in order}}
    _save(result)
    store.log("schedule", "Rebuilt the inspection schedule: %d overdue, %d due within %d days, %d units" % (
        result["counts"]["overdue"], result["counts"]["soon"], SOON, len(rows)))
    return {"units": len(rows), "counts": result["counts"]}


def _coord(v):
    try:
        f = float(v)
        return f if f else None
    except (TypeError, ValueError):
        return None


def _dedupe(items):
    """Same inspection from RentCheck and from the Rentvine PDF: keep one per date."""
    by_date = {}
    for d, t in items:
        if d not in by_date or len(t) > len(by_date[d]):
            by_date[d] = t
    return list(by_date.items())


# ---------- cache ----------
_PATH = os.path.join(os.path.dirname(store.DB_PATH) or ".", "inspection_schedule.json")
_lock = threading.Lock()


def _save(result):
    with _lock:
        tmp = _PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(result, fh)
        os.replace(tmp, _PATH)


def load():
    try:
        with open(_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def is_skipped(address, skips=None):
    a = norm_address(address)
    for x in (skips if skips is not None else store.schedule_skips()):
        k = norm_address(x["address"])
        if a == k or a.startswith(k + " "):
            return x
    return None
