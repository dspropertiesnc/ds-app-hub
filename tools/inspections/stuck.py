"""Inspections an inspector started in RentCheck but never submitted (the phone died, no signal at the house,
or it was opened and forgotten). Each weekday morning the inspector gets one email and one text listing them,
until they're submitted (or someone on the team marks one "stop reminding").

Who: RentCheck lists the assignee's RentCheck login email on each inspection (assigned_recipients). That's
matched to the inspector list on the Appointments page (their email, or "RentCheck login" when it's different,
e.g. Brooks signs in to RentCheck as tblanier@gmail.com). Inspections assigned to residents (move-ins and
move-outs) aren't included.

Settings: stuck_channels (both | email | text | off), stuck_hour (8), stuck_days (weekdays | daily),
stuck_ignore (inspection ids someone chose to stop reminding about).
"""
import json, datetime
from zoneinfo import ZoneInfo
from . import rentcheck, store, contact

TZ = ZoneInfo("America/New_York")
STATUSES = ("Started", "Revision Requested")


def settings():
    return {"channels": store.get("stuck_channels") or "both", "hour": int(store.get("stuck_hour") or 8),
            "days": store.get("stuck_days") or "weekdays"}


def ignored():
    try:
        d = json.loads(store.get("stuck_ignore") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def set_ignore(inspection_id, on, author="", address=""):
    d = ignored()
    if on:
        d[str(inspection_id)] = {"by": author, "at": store._now(), "address": address}
    else:
        d.pop(str(inspection_id), None)
    store.set("stuck_ignore", json.dumps(d))
    store.log("reminders", "%s reminders for %s%s" % ("Stopped" if on else "Restarted", address or inspection_id,
                                                      (" (" + author + ")") if author else ""), ref=inspection_id)


def _staff_by_email():
    out = {}
    for s in store.staff():
        for e in (s.get("email"), s.get("rentcheck_email")):
            if e and "@" in e:
                out[e.strip().lower()] = s
    return out


def find():
    """[{inspection, inspector}] for started-not-submitted inspections assigned to a teammate."""
    from . import schedule
    staff = _staff_by_email()
    skip = ignored()
    sold = store.schedule_skips()        # units taken off the schedule (e.g. being sold) aren't chased
    out = []
    for r in rentcheck.list_inspections(statuses=STATUSES, page_size=100, max_pages=3):
        rec = r.get("assigned_recipients") or {}
        if rec.get("type") not in ("teammates", "emails"):
            continue
        s = rentcheck.summary(r)
        emails = [e.strip().lower() for e in rec.get("emails") or [] if e]
        who = next((staff[e] for e in emails if e in staff), None)
        due = str(r.get("effective_due_date") or "")[:10]
        out.append({"id": s["id"], "address": "%s%s" % (s.get("address") or "", (", " + s["unit"]) if s.get("unit")
                                                          else ""),
                    "template": (s.get("template") or "").replace("D&S ", ""), "status": s.get("status"),
                    "progress": int(r.get("progress_pct") or 0), "due": due, "url": s.get("url"),
                    "assigned": emails, "inspector_id": (who or {}).get("id"),
                    "inspector": (who or {}).get("name") or (", ".join(emails) or "Unassigned"),
                    "ignored": s["id"] in skip or schedule.is_skipped(s.get("address") or "", sold)})
    out.sort(key=lambda x: (x["inspector"], x["due"] or "9999"))
    return out


def _messages(name, items):
    first = (name or "").split()[0] if name else "there"
    lines = ["- %s: %s, %d%% done%s" % (i["address"], i["template"], i["progress"],
                                         (", was due " + i["due"]) if i["due"] else "") for i in items]
    email = ("Hi %s,\n\nThese RentCheck inspections were started but haven't been submitted yet. Please open each "
             "one in the RentCheck app, finish anything missing and submit it today. If one can't be finished, "
             "let the office know so we can reschedule it.\n\n%s\n\nLinks:\n%s\n\nThanks,\nDoss & Spaulding "
             "Properties" % (first, "\n".join(lines), "\n".join("%s: %s" % (i["address"], i["url"]) for i in items)))
    short = ", ".join("%s (%d%%)" % (i["address"], i["progress"]) for i in items[:4])
    if len(items) > 4:
        short += " and %d more" % (len(items) - 4)
    text = ("Hi %s, reminder from D&S: %d RentCheck inspection%s started but not submitted: %s. Please finish and "
            "submit %s in the RentCheck app today. Details are in your email." % (
                first, len(items), " is" if len(items) == 1 else "s are", short, "it" if len(items) == 1 else "them"))
    return "Reminder: %d RentCheck inspection%s to submit" % (len(items), "" if len(items) == 1 else "s"), email, text


def send(force=False, only_inspector=None):
    """Send each inspector their list. Returns what was sent."""
    cfg = settings()
    if cfg["channels"] == "off" and not force:
        return {"skipped": "reminders are off"}
    groups = {}
    for i in find():
        if i["ignored"] or not i["inspector_id"]:
            continue
        if only_inspector and i["inspector_id"] != only_inspector:
            continue
        groups.setdefault(i["inspector_id"], []).append(i)
    staff = {s["id"]: s for s in store.staff()}
    sent = []
    channels = cfg["channels"] if cfg["channels"] != "off" else "both"
    for sid, items in groups.items():
        s = staff.get(sid) or {}
        subject, email, text = _messages(s.get("name"), items)
        res = {"inspector": s.get("name"), "count": len(items)}
        if channels in ("both", "email") and s.get("email"):
            try:
                contact.send_email([s["email"]], subject, email, ref="stuck", signature=False)
                res["email"] = s["email"]
            except Exception as e:
                res["email_error"] = str(e)
        if channels in ("both", "text") and s.get("phone"):
            try:
                contact.send_text([s["phone"]], text, ref="stuck")
                res["text"] = s["phone"]
            except Exception as e:
                res["text_error"] = str(e)
        ok = ("email_error" not in res) and ("text_error" not in res)
        store.log("reminders", "Reminded %s about %d unsubmitted inspection%s (%s)" % (
            s.get("name"), len(items), "" if len(items) == 1 else "s", ", ".join(i["address"] for i in items)[:300]),
            ok=ok, detail=res)
        sent.append(res)
    return {"sent": sent}


def maybe_send(now=None):
    """Called every 5 minutes by the scheduler: once a day at stuck_hour, Eastern time."""
    cfg = settings()
    if cfg["channels"] == "off" or not rentcheck.configured():
        return None
    now = now or datetime.datetime.now(TZ)
    if now.hour < cfg["hour"] or (cfg["days"] == "weekdays" and now.weekday() >= 5):
        return None
    today = now.date().isoformat()
    if store.get("stuck_last_sent") == today:
        return None
    store.set("stuck_last_sent", today)
    return send()
