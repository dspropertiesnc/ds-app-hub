"""Inspection appointments: book the time agreed with the tenant, put it on Google Calendar with the inspector
and tenants invited, text the tenants, remind them the day before, and reschedule or cancel.

Times are Greensboro local time (America/New_York), stored as "YYYY-MM-DDTHH:MM:SS" without an offset.

Key entry: for tenants who are hard to schedule, staff can pick a day and a window and tell the tenants we'll
use a key if they aren't home. Only allowed when the lease lists no pets and no inspector note reports an
unauthorized pet unless staff tick that the pets will be put away, and only with at least
KEY_NOTICE_HOURS (24) of notice.

Tenants get a private link (/inspections/visit/<token>) in every text, where they can ask for a different time
or ask to cancel. Those are requests: staff see them on the Appointments page and in #maintenance, and make
the change themselves.

Texts go from the Quo Maintenance & Inspections line (contact.send_text), one group text per household.
"""
import os, re, json, secrets, datetime
from zoneinfo import ZoneInfo
from . import store, contact, gcal

TZ = ZoneInfo("America/New_York")
PUBLIC_URL = os.getenv("HUB_PUBLIC_URL", "https://ds-tools.onrender.com").rstrip("/")
REMINDER_HOUR = int(os.getenv("APPT_REMINDER_HOUR", "10"))         # day-before reminders go out from 10 AM
KEY_NOTICE_HOURS = int(os.getenv("KEY_ENTRY_NOTICE_HOURS", "24"))
KINDS = ["Routine maintenance walkthrough", "Move-out", "New property", "Other"]
DEFAULT_MINUTES = {"Routine maintenance walkthrough": 30, "Move-out": 60, "New property": 90, "Other": 45}
OPEN = ("scheduled", "reschedule_requested", "cancel_requested")
COMPANY = "Doss & Spaulding Properties"


def now():
    return datetime.datetime.now(TZ).replace(tzinfo=None, microsecond=0)


def _dt(s):
    return datetime.datetime.fromisoformat(str(s)[:19])


def fmt_day(d):
    return d.strftime("%a, %b ") + str(d.day)


def fmt_time(d):
    return d.strftime("%I:%M %p").lstrip("0")


def short_time(d):
    """9 AM, 12:30 PM"""
    return (d.strftime("%I %p") if d.minute == 0 else d.strftime("%I:%M %p")).lstrip("0")


def when_text(start, end, window):
    """'at 10:00 AM' or 'between 9 AM and 12 PM'."""
    return ("between %s and %s" % (short_time(start), short_time(end))) if window else ("at " + fmt_time(start))


def link(appt):
    return "%s/inspections/visit/%s" % (PUBLIC_URL, appt["token"])


def _staff(staff_id):
    for s in store.staff():
        if s["id"] == staff_id:
            return s
    return None


# ---------- lease facts ----------
def lease_facts(lease_id):
    """Tenants, pets and unauthorized-pet notes for a lease, from the saved inspection schedule (and Rentvine
    when the lease isn't in it)."""
    from . import schedule
    row = next((r for r in (schedule.load() or {}).get("rows", []) if str(r.get("lease_id")) == str(lease_id)), None)
    if row:
        tenants, pets = row.get("tenants") or [], row.get("pets") or []
        address, unit_id = row.get("address"), row.get("unit_id")
    else:
        tenants, pets, _ = schedule._lease_detail(lease_id)
        address, unit_id = None, None
    tenants = [t for t in tenants if not t.get("cosigner")]
    flagged = [n for n in store.notes_by_lease().get(str(lease_id), []) if n.get("kind") == "unauthorized_pet"]
    return {"tenants": tenants, "pets": pets, "pet_notes": flagged, "address": address, "unit_id": unit_id}


def key_entry_blockers(facts):
    out = []
    if facts["pets"]:
        out.append("the lease lists %s" % ", ".join((p.get("type") or "a pet").lower() for p in facts["pets"]))
    if facts["pet_notes"]:
        out.append("an inspector note reports an unauthorized pet")
    return out


# ---------- messages ----------
def message(kind, appt, staff=None, pets=False):
    """Text for booked / moved / reminder / cancelled, from the editable templates (msgtemplates.py)."""
    from . import msgtemplates
    start, end = _dt(appt["start"]), _dt(appt["end"])
    key = {"booked": "appt_booked", "moved": "appt_moved", "reminder": "appt_reminder",
           "cancelled": "appt_cancelled"}[kind]
    if appt["key_entry"] and kind != "cancelled":
        key += "_key"
    elif appt.get("window") and kind != "cancelled":
        key += "_window"
    ctx = {"first_names": msgtemplates.first_names(appt["tenants"]), "address": appt["address"],
           "date": fmt_day(start), "time": fmt_time(start), "window_start": short_time(start),
           "window_end": short_time(end), "inspector": (staff or {}).get("name") or "our inspector",
           "minutes": int((end - start).total_seconds() // 60), "link": link(appt)}
    return msgtemplates.render(msgtemplates.get(key + "_text"), ctx, pets=pets)


def _description(appt, staff, facts):
    lines = ["Booked in the D&S tools hub.", "",
             "Tenants: " + ("; ".join("%s %s" % (t.get("name") or "", t.get("phone") or "") for t in appt["tenants"])
                            or "none listed")]
    if facts and facts.get("pets"):
        lines.append("Pets on the lease: " + ", ".join("%s%s" % (p.get("type") or "Animal",
                                                               (" (" + p["name"] + ")") if p.get("name") else "")
                                                     for p in facts["pets"]))
    if appt["key_entry"]:
        lines.append("KEY ENTRY: tenants were told we'll use a key if they're not home.")
    if appt.get("notes"):
        lines += ["", appt["notes"]]
    lines += ["", "Tenant link: " + link(appt), "Inspections app: %s/inspections/calendar" % PUBLIC_URL]
    return "\n".join(lines)


def _attendees(appt, staff):
    out = [(staff or {}).get("email") or ""]
    out += [t.get("email") or "" for t in appt["tenants"]]
    return [e for e in out if e and "@" in e]


def _history(appt, what, author):
    h = list(appt.get("history") or [])
    h.append({"at": store._now(), "what": what, "by": author or ""})
    return h[-40:]


def _text(appt, kind, staff, pets, ref):
    phones = [t.get("phone") for t in appt["tenants"] if t.get("phone")]
    if not phones:
        return "No tenant phone numbers on the lease; no text sent."
    try:
        contact.send_text(phones, message(kind, appt, staff, pets), ref=ref)
        return "Texted %d number%s" % (len(phones), "" if len(phones) == 1 else "s")
    except Exception as e:
        store.log("appointments", "Text to %s failed: %s" % (appt["address"], e), ok=False, ref=ref)
        return "Text failed: %s" % e


def _calendar(appt, staff, facts, action):
    """Create / update / cancel the Google Calendar event. Returns a short note; never raises."""
    if not gcal.configured():
        store.update_appointment(appt["id"], calendar_error=gcal.problem())
        return "Calendar not connected"
    try:
        if action == "cancel":
            if appt.get("gcal_event_id"):
                gcal.cancel_event(appt["gcal_event_id"])
            return "Calendar event cancelled"
        desc = _description(appt, staff, facts)
        if action == "update" and appt.get("gcal_event_id"):
            eid, url = gcal.update_event(appt["gcal_event_id"], appt, _attendees(appt, staff), desc)
        else:
            eid, url = gcal.create_event(appt, _attendees(appt, staff), desc)
        store.update_appointment(appt["id"], gcal_event_id=eid, gcal_link=url, calendar_error="")
        return "Calendar invite sent to %d" % len(_attendees(appt, staff))
    except Exception as e:
        store.update_appointment(appt["id"], calendar_error=str(e)[:300])
        store.log("appointments", "Calendar for %s failed: %s" % (appt["address"], e), ok=False, ref=str(appt["id"]))
        return "Calendar failed: %s" % e


# ---------- validation ----------
def _parse_times(date, time, minutes=None, end_time=None):
    try:
        start = datetime.datetime.fromisoformat("%sT%s" % (date, (time or "")[:5]))
    except ValueError:
        raise ValueError("Pick a date and a start time.")
    if end_time:
        try:
            end = datetime.datetime.fromisoformat("%sT%s" % (date, end_time[:5]))
        except ValueError:
            raise ValueError("The end of the window isn't a valid time.")
    else:
        end = start + datetime.timedelta(minutes=int(minutes or 30))
    if end <= start:
        raise ValueError("The end has to be after the start.")
    return start, end


def _conflicts(staff_id, start, end, ignore_id=None):
    day = start.date().isoformat()
    out = []
    for a in store.appointments(start_from=day + "T00:00:00", start_to=(start.date() + datetime.timedelta(days=1))
                                .isoformat() + "T00:00:00", statuses=list(OPEN)):
        if a["staff_id"] != staff_id or a["id"] == ignore_id:
            continue
        if _dt(a["start"]) < end and _dt(a["end"]) > start:
            out.append(a)
    return out


def _check(staff_id, start, end, key_entry, facts, force=False, ignore_id=None, pets_ok=False):
    if start < now():
        raise ValueError("That time has already passed.")
    staff = _staff(staff_id)
    if not staff:
        raise ValueError("Pick who is doing the inspection.")
    if key_entry:
        blockers = key_entry_blockers(facts)
        if blockers and not pets_ok:
            raise ValueError("Heads up on key entry: %s. Tick the pets box to book it anyway once the tenant "
                             "knows to put the animals away." % "; ".join(blockers))
        if (start - now()).total_seconds() < KEY_NOTICE_HOURS * 3600:
            raise ValueError("Key entry needs at least %d hours' notice." % KEY_NOTICE_HOURS)
    clash = _conflicts(staff_id, start, end, ignore_id)
    if clash and not force:
        raise ValueError("%s already has %s at %s. Book anyway to double up." % (
            staff["name"], clash[0]["address"], fmt_time(_dt(clash[0]["start"]))))
    return staff


# ---------- actions ----------
def book(lease_id, date, time, staff_id, kind="Routine maintenance walkthrough", minutes=None, end_time=None,
         key_entry=False, notes="", notify=True, force=False, author="", address=None, window=False,
         offer_id=None, pets_ok=False):
    """window=True: an arrival window the tenant picked from time options (start-end), not a set time."""
    facts = lease_facts(lease_id)
    address = facts["address"] or address
    if not address:
        raise ValueError("Couldn't find that lease on the inspection schedule.")
    kind = kind if kind in KINDS else "Other"
    window = bool(window) and not key_entry
    start, end = _parse_times(date, time, minutes or DEFAULT_MINUTES.get(kind),
                              end_time if (key_entry or window) else None)
    staff = _check(staff_id, start, end, key_entry, facts, force, pets_ok=pets_ok)
    tenants = [{"name": t.get("name") or "", "phone": t.get("phone") or "", "email": t.get("email") or ""}
               for t in facts["tenants"]]
    appt_id = store.add_appointment({
        "lease_id": lease_id, "unit_id": facts["unit_id"], "address": address, "kind": kind,
        "start": start.isoformat(), "end": end.isoformat(), "staff_id": staff_id, "tenants": tenants,
        "key_entry": key_entry, "notes": (notes or "").strip()[:1000], "token": secrets.token_urlsafe(12),
        "created_by": author, "window": window, "offer_id": offer_id,
        "history": [{"at": store._now(), "what": "Booked %s %s" % (
            fmt_day(start), when_text(start, end, window or key_entry)), "by": author or ""}]})
    appt = store.appointment(appt_id)
    if not offer_id:
        _close_offers(lease_id, appt_id, author)
    cal = _calendar(appt, staff, facts, "create")
    pets = bool(facts["pets"] or facts.get("pet_notes"))
    txt = _text(appt, "booked", staff, pets, str(appt_id)) if notify else "No text (staff chose not to)"
    rc = _rentcheck_sync(appt_id)
    store.log("appointments", "%s at %s: %s %s with %s. %s. %s. %s." % (
        "Key entry" if key_entry else ("Tenant picked" if window else "Booked"), address, fmt_day(start),
        when_text(start, end, window or key_entry), staff["name"], cal, txt, rc), ref=str(appt_id))
    return dict(store.appointment(appt_id), result={"calendar": cal, "text": txt, "rentcheck": rc})


def _close_offers(lease_id, appt_id, author=""):
    """Booked another way: stop any time options still out for this home (no more reminders or flags)."""
    for o in store.offers(statuses=["open", "no_response", "none_work"], lease_id=lease_id):
        hist = (o.get("history") or []) + [{"at": store._now(), "what": "Closed: booked directly", "by": author}]
        store.update_offer(o["id"], status="replaced", appt_id=appt_id, history=hist)


# ---------- key entry for several homes ----------
OFFICE = tuple(float(x) for x in os.getenv("OFFICE_LATLNG", "36.0905,-79.8380").split(","))


def _miles(a, b):
    import math
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3959 * 2 * math.asin(math.sqrt(h))


def route_order(lease_ids):
    """Nearest-next order starting from the office; homes without a map spot go last, in the order given."""
    from . import schedule
    rows = {r["lease_id"]: r for r in (schedule.load() or {}).get("rows", [])}
    placed = [l for l in lease_ids if rows.get(l, {}).get("lat")]
    rest = [l for l in lease_ids if l not in placed]
    out, here = [], OFFICE
    while placed:
        nxt = min(placed, key=lambda l: _miles(here, (rows[l]["lat"], rows[l]["lng"])))
        out.append(nxt); placed.remove(nxt); here = (rows[nxt]["lat"], rows[nxt]["lng"])
    return out + rest


def plan_key_entry(lease_ids, date, start_time="09:00", window_hours=3, per_window=4, order="route"):
    """Which window each home gets. Homes fill windows in order, per_window at a time."""
    lease_ids = [str(l) for l in dict.fromkeys(lease_ids or []) if l]
    if not lease_ids:
        raise ValueError("Pick at least 1 home.")
    per_window = max(1, int(per_window or 4))
    hours = float(window_hours or 3)
    if not 1 <= hours <= 8:
        raise ValueError("Windows can be 1 to 8 hours long.")
    try:
        first = datetime.datetime.fromisoformat("%sT%s" % (date, (start_time or "09:00")[:5]))
    except (TypeError, ValueError):
        raise ValueError("Pick a day and a start time.")
    if order == "route":
        lease_ids = route_order(lease_ids)
    booked = upcoming_by_lease()
    plan = []
    for i, lid in enumerate(lease_ids):
        f = lease_facts(lid)
        n = i // per_window
        s = first + datetime.timedelta(hours=hours * n)
        e = s + datetime.timedelta(hours=hours)
        item = {"lease_id": lid, "address": f.get("address") or lid, "window": n + 1,
                "start": s.isoformat(), "end": e.isoformat(), "when": "%s to %s" % (short_time(s), short_time(e)),
                "tenants": [t.get("name") for t in f.get("tenants") or []],
                "pets": key_entry_blockers(f) if f.get("address") else [], "problem": ""}
        if not f.get("address"):
            item["problem"] = "not on the inspection schedule"
        elif lid in booked:
            item["problem"] = "already booked %s" % fmt_day(_dt(booked[lid]["start"]))
        elif not any(t.get("phone") for t in f.get("tenants") or []):
            item["warn"] = "no phone number, so no text"
        if (s - now()).total_seconds() < KEY_NOTICE_HOURS * 3600:
            item["problem"] = item["problem"] or "under %d hours' notice" % KEY_NOTICE_HOURS
        if e.hour > 20 or (e.date() > s.date()):
            item["problem"] = item["problem"] or "window runs past 8 PM"
        plan.append(item)
    return plan


def book_key_entry(lease_ids, date, staff_id, start_time="09:00", window_hours=3, per_window=4, order="route",
                   kind="Routine maintenance walkthrough", notes="", notify=True, pets_ok=False, author=""):
    """Key-entry visits for several homes on one day: each household is texted its window."""
    plan = plan_key_entry(lease_ids, date, start_time, window_hours, per_window, order)
    out = {"booked": [], "skipped": []}
    for p in plan:
        if p["problem"]:
            out["skipped"].append(dict(p, why=p["problem"]))
            continue
        if p["pets"] and not pets_ok:
            out["skipped"].append(dict(p, why="pets: " + "; ".join(p["pets"])))
            continue
        s, e = _dt(p["start"]), _dt(p["end"])
        try:
            a = book(p["lease_id"], s.date().isoformat(), s.strftime("%H:%M"), staff_id, kind=kind,
                     end_time=e.strftime("%H:%M"), key_entry=True, notes=notes, notify=notify,
                     force=True, author=author, pets_ok=pets_ok)   # homes share a window on purpose
            out["booked"].append(dict(p, id=a["id"], text=a["result"]["text"], calendar=a["result"]["calendar"]))
        except ValueError as ex:
            out["skipped"].append(dict(p, why=str(ex)))
    if out["booked"]:
        store.log("appointments", "Key entry for %d home%s on %s (%s)" % (
            len(out["booked"]), "" if len(out["booked"]) == 1 else "s", fmt_day(_dt(plan[0]["start"])),
            author or "staff"))
    return out


RC_ASYNC = True      # tests run the RentCheck step inline
import threading as _threading
_RC_LOCK = _threading.Lock()   # one RentCheck update at a time (a key-entry batch books several homes at once)


def _rentcheck_sync(appt_id):
    """Make RentCheck match the booking: move the open walkthrough's due date to the visit day, or, for a
    routine walkthrough with nothing open in RentCheck, create it assigned to the visiting inspector.
    RentCheck calls are slow, so this runs in the background; problems land on the appointment and in Slack."""
    from . import rentcheck
    if not rentcheck.configured():
        return "RentCheck not connected"
    if RC_ASYNC:
        import threading
        threading.Thread(target=_rentcheck_work, args=(appt_id,), daemon=True).start()
        return "RentCheck updating"
    return _rentcheck_work(appt_id)


def _rentcheck_work(appt_id):
    with _RC_LOCK:
        return _rentcheck_work_locked(appt_id)


def _rentcheck_work_locked(appt_id):
    from . import rcwalk
    a = store.appointment(appt_id)
    if not a:
        return "Appointment not found"
    start = _dt(a["start"])
    try:
        res = rcwalk.move_due_to(a["address"], start.isoformat())
        if res.startswith("No open inspection") and a["kind"] == "Routine maintenance walkthrough":
            made = rcwalk.create_walkthrough(a["lease_id"], a["staff_id"], due_date=start.date().isoformat(),
                                             author="booking", exact_due=True)
            res = "Created the walkthrough in RentCheck for %s, due %s" % (made["assigned"], made["due"])
        elif res.startswith("RentCheck due date not changed"):
            raise RuntimeError(res.split(": ", 1)[-1])
        store.update_appointment(appt_id, rentcheck_error="", history=_history(a, res, "RentCheck"))
        return res
    except Exception as e:
        msg = str(e) or e.__class__.__name__
        store.update_appointment(appt_id, rentcheck_error=msg,
                                 history=_history(a, "RentCheck not updated: %s" % msg, "RentCheck"))
        store.log("appointments", "RentCheck not updated for %s: %s" % (a["address"], msg), ok=False, ref=str(appt_id))
        try:
            from . import slack
            if slack.configured():
                slack._api("chat.postMessage", {"channel": slack.CHANNEL, "unfurl_links": False, "text":
                    ":warning: Booked %s for %s, but RentCheck wasn't updated: %s. Create the walkthrough from "
                    "the Schedule tab." % (a["address"], fmt_day(start), msg)})
        except Exception:
            pass
        return "RentCheck not updated: %s" % msg


def _rentcheck_due(address, start):
    from . import rentcheck, rcwalk
    if not rentcheck.configured():
        return "RentCheck not connected"
    return rcwalk.move_due_to(address, start.isoformat())


def reschedule(appt_id, date, time, staff_id=None, minutes=None, end_time=None, key_entry=None, notify=True,
               force=False, author=""):
    appt = store.appointment(appt_id)
    if not appt or appt["status"] not in OPEN:
        raise ValueError("That appointment isn't open.")
    key_entry = appt["key_entry"] if key_entry is None else bool(key_entry)
    window = bool(appt.get("window")) and not key_entry
    staff_id = staff_id or appt["staff_id"]
    old_len = int((_dt(appt["end"]) - _dt(appt["start"])).total_seconds() // 60)
    start, end = _parse_times(date, time, minutes or old_len, end_time if (key_entry or window) else None)
    facts = lease_facts(appt["lease_id"]) if appt["lease_id"] else {"pets": [], "pet_notes": [], "tenants": []}
    staff = _check(staff_id, start, end, key_entry, facts, force, ignore_id=appt["id"],
                   pets_ok=bool(appt["key_entry"]))   # pets were already accepted when it was booked
    store.update_appointment(appt["id"], start=start.isoformat(), end=end.isoformat(), staff_id=staff_id,
                             key_entry=key_entry, status="scheduled", reminder_sent="", reminder_tries=0,
                             tenant_request=None,
                             history=_history(appt, "Moved to %s %s" % (fmt_day(start), fmt_time(start)), author))
    appt = store.appointment(appt["id"])
    cal = _calendar(appt, staff, facts, "update")
    pets = bool(facts.get("pets") or facts.get("pet_notes"))
    txt = _text(appt, "moved", staff, pets, str(appt["id"])) if notify else "No text"
    rc = _rentcheck_sync(appt["id"])
    store.log("appointments", "Moved %s to %s %s with %s. %s. %s. %s." % (
        appt["address"], fmt_day(start), fmt_time(start), staff["name"], cal, txt, rc), ref=str(appt["id"]))
    return dict(appt, result={"calendar": cal, "text": txt, "rentcheck": rc})


def cancel(appt_id, reason="", notify=True, author=""):
    appt = store.appointment(appt_id)
    if not appt or appt["status"] not in OPEN:
        raise ValueError("That appointment isn't open.")
    store.update_appointment(appt["id"], status="cancelled",
                             history=_history(appt, "Cancelled" + (": " + reason if reason else ""), author))
    appt = store.appointment(appt["id"])
    cal = _calendar(appt, _staff(appt["staff_id"]), None, "cancel")
    txt = _text(appt, "cancelled", None, False, str(appt["id"])) if notify else "No text"
    store.log("appointments", "Cancelled %s (%s %s)%s. %s. %s." % (
        appt["address"], fmt_day(_dt(appt["start"])), fmt_time(_dt(appt["start"])),
        (": " + reason) if reason else "", cal, txt), ref=str(appt["id"]))
    return dict(appt, result={"calendar": cal, "text": txt})


def set_status(appt_id, status, author=""):
    if status not in ("completed", "no_show", "scheduled"):
        raise ValueError("Unknown status")
    appt = store.appointment(appt_id)
    if not appt:
        raise ValueError("Unknown appointment")
    store.update_appointment(appt["id"], status=status, tenant_request=None if status == "scheduled" else
                             appt.get("tenant_request"),
                             history=_history(appt, {"completed": "Marked done", "no_show": "Marked no-show",
                                                     "scheduled": "Kept the time"}[status], author))
    store.log("appointments", "%s: %s" % (appt["address"], status.replace("_", " ")), ref=str(appt["id"]))
    return store.appointment(appt["id"])


# ---------- tenant requests (from the link in the texts) ----------
def tenant_request(token, what, message_text=""):
    appt = store.appointment(token=token)
    if not appt or appt["status"] not in OPEN:
        raise ValueError("This appointment can't be changed online. Please call or text us.")
    if what not in ("reschedule", "cancel"):
        raise ValueError("Unknown request")
    msg = (message_text or "").strip()[:600]
    store.update_appointment(appt["id"], status="%s_requested" % what,
                             tenant_request={"what": what, "message": msg, "at": store._now()},
                             history=_history(appt, "Tenant asked to %s%s" % (
                                 "reschedule" if what == "reschedule" else "cancel", (": " + msg) if msg else ""),
                                              "tenant"))
    text = "%s *%s* asked to %s the inspection on %s at %s.%s\n<%s/inspections/|Open Inspections>" % (
        ":calendar:", appt["address"], "reschedule" if what == "reschedule" else "cancel",
        fmt_day(_dt(appt["start"])), fmt_time(_dt(appt["start"])),
        ("\n> " + msg.replace("\n", "\n> ")) if msg else "", PUBLIC_URL)
    try:
        from . import slack
        if slack.configured():
            slack._api("chat.postMessage", {"channel": slack.CHANNEL, "text": text, "unfurl_links": False})
    except Exception as e:
        store.log("appointments", "Slack note failed: %s" % e, ok=False, ref=str(appt["id"]))
    store.log("appointments", "Tenant at %s asked to %s%s" % (appt["address"], what, (": " + msg[:150]) if msg else ""),
              ref=str(appt["id"]))
    return store.appointment(appt["id"])


# ---------- day-before reminders (every 5 minutes from the scheduler) ----------
def send_reminders():
    t = now()
    if t.hour < REMINDER_HOUR:
        return {"sent": 0}
    tomorrow = (t.date() + datetime.timedelta(days=1)).isoformat()
    sent = 0
    for a in store.appointments(start_from=tomorrow + "T00:00:00", start_to=tomorrow + "T23:59:59",
                                statuses=["scheduled"]):
        if a.get("reminder_sent") or int(a.get("reminder_tries") or 0) >= 3:
            continue
        moved = [h for h in a.get("history") or [] if h.get("what", "").startswith(("Booked", "Moved"))]
        last = moved[-1]["at"] if moved else a["created"]
        last_local = _dt(last[:19]).replace(tzinfo=datetime.timezone.utc).astimezone(TZ).replace(tzinfo=None)
        if last_local.date() == t.date():
            store.update_appointment(a["id"], reminder_sent=store._now())   # they just got the time today
            continue
        phones = [x.get("phone") for x in a["tenants"] if x.get("phone")]
        if not phones:
            store.update_appointment(a["id"], reminder_sent="no phone")
            continue
        facts_pets = False
        try:
            f = lease_facts(a["lease_id"]) if a["lease_id"] else {}
            facts_pets = bool(f.get("pets") or f.get("pet_notes"))
        except Exception:
            pass
        try:
            contact.send_text(phones, message("reminder", a, _staff(a["staff_id"]), facts_pets), ref=str(a["id"]))
            store.update_appointment(a["id"], reminder_sent=store._now(),
                                     history=_history(a, "Reminder text sent", "hub"))
            sent += 1
        except Exception as e:
            store.update_appointment(a["id"], reminder_tries=int(a.get("reminder_tries") or 0) + 1)
            store.log("appointments", "Reminder to %s failed: %s" % (a["address"], e), ok=False, ref=str(a["id"]))
    if sent:
        store.log("appointments", "Sent %d day-before reminder text%s" % (sent, "" if sent == 1 else "s"))
    return {"sent": sent}


def upcoming_by_lease():
    """{lease_id: next open appointment} for the schedule page badges."""
    out = {}
    for a in store.appointments(start_from=now().date().isoformat() + "T00:00:00", statuses=list(OPEN)):
        if a["lease_id"] and a["lease_id"] not in out:
            out[a["lease_id"]] = {"id": a["id"], "start": a["start"], "end": a["end"], "status": a["status"],
                                  "key_entry": a["key_entry"], "window": a.get("window", False),
                                  "staff_id": a["staff_id"]}
    return out
