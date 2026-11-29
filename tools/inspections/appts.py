"""Inspection appointments: book the time agreed with the tenant, put it on Google Calendar with the inspector
and tenants invited, text the tenants, remind them the day before, and reschedule or cancel.

Times are Greensboro local time (America/New_York), stored as "YYYY-MM-DDTHH:MM:SS" without an offset.

Key entry: for tenants who are hard to schedule, staff can pick a day and a window and tell the tenants we'll
use a key if they aren't home. Only allowed when the lease lists no pets and no inspector note reports an
unauthorized pet, and only with at least KEY_NOTICE_HOURS (24) of notice.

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
KINDS = ["Biannual walkthrough", "Move-out", "New property", "Other"]
DEFAULT_MINUTES = {"Biannual walkthrough": 30, "Move-out": 60, "New property": 90, "Other": 45}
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
def _names(tenants):
    first = [((t.get("name") or "").split() or [""])[0] for t in tenants]
    first = [f for f in first if f]
    if not first:
        return "there"
    return first[0] if len(first) == 1 else ", ".join(first[:-1]) + " and " + first[-1]


def message(kind, appt, staff=None, pets=False):
    start, end = _dt(appt["start"]), _dt(appt["end"])
    who = _names(appt["tenants"])
    day, at = fmt_day(start), fmt_time(start)
    window = "between %s and %s" % (fmt_time(start), fmt_time(end))
    inspector = (staff or {}).get("name") or "our inspector"
    url = link(appt)
    if kind == "booked" and appt["key_entry"]:
        return ("Hi %s, this is %s. We'll be at %s on %s %s for your routine home inspection. If you're not home, "
                "we'll let ourselves in with a key and lock up when we're done. Questions or need a different day? "
                "%s" % (who, COMPANY, appt["address"], day, window, url))
    if kind == "booked":
        return ("Hi %s, this is %s. Your home inspection at %s is scheduled for %s at %s with %s. It should take "
                "about %d minutes.%s Need a different time? %s" % (
                    who, COMPANY, appt["address"], day, at, inspector, int((end - start).total_seconds() // 60),
                    " Please have your pets secured during the visit." if pets else "", url))
    if kind == "moved" and appt["key_entry"]:
        return ("Hi %s, update from %s: we'll now be at %s on %s %s for your home inspection. If you're not home, "
                "we'll use a key and lock up when we're done. Questions? %s" % (who, COMPANY, appt["address"], day,
                                                                                window, url))
    if kind == "moved":
        return ("Hi %s, update from %s: your home inspection at %s has moved to %s at %s with %s. Need a "
                "different time? %s" % (who, COMPANY, appt["address"], day, at, inspector, url))
    if kind == "reminder" and appt["key_entry"]:
        return ("Reminder from %s: we'll be at %s tomorrow, %s, %s for your home inspection. If you're not home, "
                "we'll use a key and lock up when we're done. %s" % (COMPANY, appt["address"], day, window, url))
    if kind == "reminder":
        return ("Reminder from %s: your home inspection at %s is tomorrow, %s at %s.%s Need a different time? %s" % (
            COMPANY, appt["address"], day, at, " Please have your pets secured." if pets else "", url))
    if kind == "cancelled":
        return ("Hi %s, %s here. Your home inspection at %s on %s at %s has been cancelled. We'll reach out to set "
                "a new time." % (who, COMPANY, appt["address"], day, at))
    raise ValueError(kind)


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
    lines += ["", "Tenant link: " + link(appt), "Schedule: %s/inspections/appointments" % PUBLIC_URL]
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


def _check(staff_id, start, end, key_entry, facts, force=False, ignore_id=None):
    if start < now():
        raise ValueError("That time has already passed.")
    staff = _staff(staff_id)
    if not staff:
        raise ValueError("Pick who is doing the inspection.")
    if key_entry:
        blockers = key_entry_blockers(facts)
        if blockers:
            raise ValueError("Key entry isn't allowed here: %s." % "; ".join(blockers))
        if (start - now()).total_seconds() < KEY_NOTICE_HOURS * 3600:
            raise ValueError("Key entry needs at least %d hours' notice." % KEY_NOTICE_HOURS)
    clash = _conflicts(staff_id, start, end, ignore_id)
    if clash and not force:
        raise ValueError("%s already has %s at %s. Book anyway to double up." % (
            staff["name"], clash[0]["address"], fmt_time(_dt(clash[0]["start"]))))
    return staff


# ---------- actions ----------
def book(lease_id, date, time, staff_id, kind="Biannual walkthrough", minutes=None, end_time=None,
         key_entry=False, notes="", notify=True, force=False, author="", address=None):
    facts = lease_facts(lease_id)
    address = facts["address"] or address
    if not address:
        raise ValueError("Couldn't find that lease on the inspection schedule.")
    kind = kind if kind in KINDS else "Other"
    start, end = _parse_times(date, time, minutes or DEFAULT_MINUTES.get(kind), end_time if key_entry else None)
    staff = _check(staff_id, start, end, key_entry, facts, force)
    tenants = [{"name": t.get("name") or "", "phone": t.get("phone") or "", "email": t.get("email") or ""}
               for t in facts["tenants"]]
    appt_id = store.add_appointment({
        "lease_id": lease_id, "unit_id": facts["unit_id"], "address": address, "kind": kind,
        "start": start.isoformat(), "end": end.isoformat(), "staff_id": staff_id, "tenants": tenants,
        "key_entry": key_entry, "notes": (notes or "").strip()[:1000], "token": secrets.token_urlsafe(12),
        "created_by": author, "history": [{"at": store._now(), "what": "Booked %s %s" % (
            fmt_day(start), fmt_time(start)), "by": author or ""}]})
    appt = store.appointment(appt_id)
    cal = _calendar(appt, staff, facts, "create")
    txt = _text(appt, "booked", staff, bool(facts["pets"]), str(appt_id)) if notify else "No text (staff chose not to)"
    store.log("appointments", "%s at %s: %s %s with %s. %s. %s." % (
        "Key entry" if key_entry else "Booked", address, fmt_day(start), fmt_time(start), staff["name"], cal, txt),
        ref=str(appt_id))
    return dict(store.appointment(appt_id), result={"calendar": cal, "text": txt})


def reschedule(appt_id, date, time, staff_id=None, minutes=None, end_time=None, key_entry=None, notify=True,
               force=False, author=""):
    appt = store.appointment(appt_id)
    if not appt or appt["status"] not in OPEN:
        raise ValueError("That appointment isn't open.")
    key_entry = appt["key_entry"] if key_entry is None else bool(key_entry)
    staff_id = staff_id or appt["staff_id"]
    old_len = int((_dt(appt["end"]) - _dt(appt["start"])).total_seconds() // 60)
    start, end = _parse_times(date, time, minutes or old_len, end_time if key_entry else None)
    facts = lease_facts(appt["lease_id"]) if appt["lease_id"] else {"pets": [], "pet_notes": [], "tenants": []}
    staff = _check(staff_id, start, end, key_entry, facts, force, ignore_id=appt["id"])
    store.update_appointment(appt["id"], start=start.isoformat(), end=end.isoformat(), staff_id=staff_id,
                             key_entry=key_entry, status="scheduled", reminder_sent="", reminder_tries=0,
                             tenant_request=None,
                             history=_history(appt, "Moved to %s %s" % (fmt_day(start), fmt_time(start)), author))
    appt = store.appointment(appt["id"])
    cal = _calendar(appt, staff, facts, "update")
    txt = _text(appt, "moved", staff, bool(facts.get("pets")), str(appt["id"])) if notify else "No text"
    store.log("appointments", "Moved %s to %s %s with %s. %s. %s." % (
        appt["address"], fmt_day(start), fmt_time(start), staff["name"], cal, txt), ref=str(appt["id"]))
    return dict(appt, result={"calendar": cal, "text": txt})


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
    text = "%s *%s* asked to %s the inspection on %s at %s.%s\n<%s/inspections/appointments|Open appointments>" % (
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
            facts_pets = bool(lease_facts(a["lease_id"])["pets"]) if a["lease_id"] else False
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
                                  "key_entry": a["key_entry"], "staff_id": a["staff_id"]}
    return out
