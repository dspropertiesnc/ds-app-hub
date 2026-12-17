"""Time options: staff send a household a few arrival windows, the tenant picks one, and the hub books it.

John, Dec 17 2026:
  - Staff pick 2 to 6 windows (a day plus a start and end time, e.g. Tue 9 AM to 12 PM) and send them to one home
    or to several at once (a route day). Every home in that send shares the same windows.
  - Each window holds 2 households. Once 2 have picked it, it disappears for the rest.
  - The tenant's pick books automatically: Google Calendar invite for the inspector, a confirmation text, and the
    appointment shows as an arrival window ("between 9 AM and 12 PM").
  - No pick after 1 day: 1 reminder text (sent between 9 AM and 7 PM). No pick after 2 days: flagged for the team
    on the Today tab and in #maintenance. The tenant can still pick after that, while windows are left.
  - "None of these work" on the tenant's page flags the team right away with their note.

Each household gets a private link (/inspections/pick/<token>); the token is the key, no hub sign-in.
Statuses: open (waiting for a pick), booking (a pick is being booked this second), booked, none_work, no_response,
expired (every window has passed), cancelled, replaced (a newer send to the same lease).
"""
import os, secrets, datetime
from . import store, contact, appts

CAP = int(os.getenv("OFFER_WINDOW_CAP", "2"))
REMIND_AFTER_H = 24
FLAG_AFTER_H = 48
QUIET_START, QUIET_END = 9, 19          # reminder texts only between 9 AM and 7 PM
MIN_LEAD_MIN = 60                       # a window must start at least an hour from now to be offered or picked
OPEN = ("open", "no_response", "none_work")       # still pickable by the tenant
ATTENTION = ("no_response", "none_work")


def link(o):
    return "%s/inspections/pick/%s" % (appts.PUBLIC_URL, o["token"])


def _dt(s):
    return appts._dt(s)


def fmt_window(w):
    s, e = _dt(w["start"]), _dt(w["end"])
    return "%s, %s to %s" % (appts.fmt_day(s), appts.short_time(s), appts.short_time(e))


def _history(o, what, by=""):
    h = list(o.get("history") or [])
    h.append({"at": store._now(), "what": what, "by": by or ""})
    return h[-40:]


def parse_windows(rows):
    """[{date, start, end}] from the form -> [{id, start, end}] sorted, validated."""
    out = []
    for r in rows or []:
        date, st, en = (r.get("date") or "").strip(), (r.get("start") or "").strip(), (r.get("end") or "").strip()
        if not (date or st or en):
            continue
        try:
            s = datetime.datetime.fromisoformat("%sT%s" % (date, st[:5]))
            e = datetime.datetime.fromisoformat("%sT%s" % (date, en[:5]))
        except ValueError:
            raise ValueError("Each window needs a day, a start time and an end time.")
        if e <= s:
            raise ValueError("A window's end has to be after its start (%s)." % appts.fmt_day(s))
        if s < appts.now() + datetime.timedelta(minutes=MIN_LEAD_MIN):
            raise ValueError("%s %s has already passed or is less than an hour away." % (
                appts.fmt_day(s), appts.short_time(s)))
        out.append({"start": s.isoformat(), "end": e.isoformat()})
    out.sort(key=lambda w: w["start"])
    if len(out) < 1:
        raise ValueError("Add at least 1 time window.")
    if len(out) > 6:
        raise ValueError("Send 6 windows at most; tenants pick faster from a short list.")
    seen = set()
    for i, w in enumerate(out):
        if (w["start"], w["end"]) in seen:
            raise ValueError("The same window is listed twice.")
        seen.add((w["start"], w["end"]))
        w["id"] = "w%d" % (i + 1)
    return out


def _text_tenants(o, template_key, pets=False):
    from . import msgtemplates
    phones = [t.get("phone") for t in o["tenants"] if t.get("phone")]
    if not phones:
        return False, "No tenant phone numbers on the lease; no text sent."
    ctx = {"first_names": msgtemplates.first_names(o["tenants"]), "address": o["address"], "link": link(o),
           "options": "; ".join(fmt_window(w) for w in o["windows"] if _dt(w["start"]) > appts.now())}
    try:
        contact.send_text(phones, msgtemplates.render(msgtemplates.get(template_key), ctx, pets=pets),
                          ref="offer:%s" % o["id"])
        return True, "Texted %d number%s" % (len(phones), "" if len(phones) == 1 else "s")
    except Exception as e:
        store.log("appointments", "Text to %s failed: %s" % (o["address"], e), ok=False, ref="offer:%s" % o["id"])
        return False, "Text failed: %s" % e


def _pets(lease_id):
    try:
        f = appts.lease_facts(lease_id)
        return bool(f.get("pets") or f.get("pet_notes"))
    except Exception:
        return False


def _slack(text):
    try:
        from . import slack
        if slack.configured():
            slack._api("chat.postMessage", {"channel": slack.CHANNEL, "text": text, "unfurl_links": False})
    except Exception as e:
        store.log("appointments", "Slack note failed: %s" % e, ok=False)


# ---------- staff ----------
def send(lease_ids, windows, staff_id, kind="Routine maintenance walkthrough", cap=None, notes="", notify=True,
         author=""):
    """Send the same windows to one or more households. Returns {batch, sent:[...], skipped:[...]}."""
    wins = parse_windows(windows)
    if not appts._staff(staff_id):
        raise ValueError("Pick who is doing the inspections.")
    lease_ids = [str(x) for x in dict.fromkeys(lease_ids or []) if str(x).strip()]
    if not lease_ids:
        raise ValueError("Pick at least 1 home.")
    cap = max(1, min(int(cap or CAP), 10))
    kind = kind if kind in appts.KINDS else "Routine maintenance walkthrough"
    batch = secrets.token_hex(6)
    booked = appts.upcoming_by_lease()
    sent, skipped = [], []
    for lid in lease_ids:
        facts = appts.lease_facts(lid)
        if not facts.get("address"):
            skipped.append({"lease_id": lid, "why": "not on the inspection schedule"})
            continue
        if lid in booked:
            a = booked[lid]
            skipped.append({"lease_id": lid, "address": facts["address"], "why": "already booked for %s" % (
                appts.fmt_day(_dt(a["start"])))})
            continue
        for old in store.offers(statuses=list(OPEN), lease_id=lid):
            store.update_offer(old["id"], status="replaced",
                               history=_history(old, "Replaced by new time options", author))
        tenants = [{"name": t.get("name") or "", "phone": t.get("phone") or "", "email": t.get("email") or ""}
                   for t in facts["tenants"]]
        oid = store.add_offer({"batch": batch, "lease_id": lid, "unit_id": facts.get("unit_id"),
                               "address": facts["address"], "kind": kind, "staff_id": staff_id, "tenants": tenants,
                               "windows": wins, "cap": cap, "token": secrets.token_urlsafe(12),
                               "notes": (notes or "").strip()[:600], "created_by": author,
                               "history": [{"at": store._now(), "what": "Sent %d time option%s" % (
                                   len(wins), "" if len(wins) == 1 else "s"), "by": author or ""}]})
        o = store.offer(oid)
        if notify:
            ok, txt = _text_tenants(o, "offer_text", pets=bool(facts.get("pets") or facts.get("pet_notes")))
        else:
            ok, txt = True, "No text (staff chose not to)"
        store.update_offer(oid, sent_at=store._now() if ok else "", history=_history(o, txt, "hub"))
        sent.append({"id": oid, "lease_id": lid, "address": facts["address"], "text": txt, "link": link(o)})
    if sent:
        store.log("appointments", "Sent %d time option%s to %d home%s (%s)%s" % (
            len(wins), "" if len(wins) == 1 else "s", len(sent), "" if len(sent) == 1 else "s",
            ", ".join(x["address"] for x in sent[:6]) + ("..." if len(sent) > 6 else ""),
            (" by " + author) if author else ""), ref="batch:" + batch)
    return {"batch": batch, "windows": wins, "sent": sent, "skipped": skipped}


def cancel(offer_id, author=""):
    o = store.offer(offer_id)
    if not o or o["status"] not in OPEN:
        raise ValueError("Those time options aren't open anymore.")
    store.update_offer(o["id"], status="cancelled", history=_history(o, "Cancelled", author))
    store.log("appointments", "Withdrew the time options for %s" % o["address"], ref="offer:%s" % o["id"])
    return store.offer(o["id"])


def resend(offer_id, author=""):
    o = store.offer(offer_id)
    if not o or o["status"] not in OPEN:
        raise ValueError("Those time options aren't open anymore.")
    if not available(o):
        raise ValueError("Every window is full or has passed. Send new time options instead.")
    ok, txt = _text_tenants(o, "offer_text", pets=_pets(o["lease_id"]))
    store.update_offer(o["id"], sent_at=store._now() if ok else o.get("sent_at") or "", reminder_at="",
                       flagged_at="" if ok else o.get("flagged_at") or "",
                       status="open" if ok and o["status"] == "no_response" else o["status"],
                       history=_history(o, "Resent: " + txt, author))
    return store.offer(o["id"])


# ---------- tenant ----------
def windows_for(o):
    """Each window with its state for this household: open, full, past (or 'yours' once booked)."""
    out = []
    now = appts.now() + datetime.timedelta(minutes=MIN_LEAD_MIN)
    for w in o["windows"]:
        taken = store.window_taken(o["batch"], w["id"])
        if o.get("chosen") == w["id"] and o["status"] in ("booking", "booked"):
            state = "yours"
        elif _dt(w["start"]) < now:
            state = "past"
        elif taken >= int(o.get("cap") or CAP):
            state = "full"
        else:
            state = "open"
        out.append(dict(w, state=state, label=fmt_window(w), day=appts.fmt_day(_dt(w["start"])),
                        times="%s to %s" % (appts.short_time(_dt(w["start"])), appts.short_time(_dt(w["end"])))))
    return out


def available(o):
    return [w for w in windows_for(o) if w["state"] == "open"]


def choose(token, window_id):
    o = store.offer(token=token)
    if not o or o["status"] not in OPEN:
        raise ValueError("These time options aren't open anymore. Please call or text us at 336-810-1822.")
    w = next((x for x in windows_for(o) if x["id"] == window_id), None)
    if not w:
        raise ValueError("Pick one of the times listed.")
    if w["state"] == "past":
        raise ValueError("That time has passed. Please pick another.")
    if w["state"] == "full" or not store.claim_window(o["id"], w["id"], o.get("cap") or CAP):
        raise ValueError("Sorry, that window just filled up. Please pick another.")
    s, e = _dt(w["start"]), _dt(w["end"])
    try:
        a = appts.book(o["lease_id"], s.date().isoformat(), s.strftime("%H:%M"), o["staff_id"], kind=o["kind"],
                       end_time=e.strftime("%H:%M"), notes=o.get("notes") or "", notify=True, force=True,
                       author="tenant", address=o["address"], window=True, offer_id=o["id"])
    except Exception as ex:
        store.update_offer(o["id"], status=o["status"], chosen="",
                           history=_history(o, "Booking failed: %s" % ex, "hub"))
        store.log("appointments", "Tenant at %s picked %s but booking failed: %s" % (o["address"], w["label"], ex),
                  ok=False, ref="offer:%s" % o["id"])
        raise ValueError("Something went wrong saving your pick. Please call or text us at 336-810-1822.")
    store.update_offer(o["id"], status="booked", appt_id=a["id"],
                       history=_history(o, "Tenant picked %s" % w["label"], "tenant"))
    return store.offer(o["id"]), a


def none_work(token, message=""):
    o = store.offer(token=token)
    if not o or o["status"] not in OPEN:
        raise ValueError("These time options aren't open anymore. Please call or text us at 336-810-1822.")
    msg = (message or "").strip()[:600]
    store.update_offer(o["id"], status="none_work", tenant_message=msg, flagged_at=store._now(),
                       history=_history(o, "Tenant said none of the times work" + (": " + msg if msg else ""),
                                        "tenant"))
    _slack(":calendar: *%s*: none of the offered inspection times work for the tenant.%s\n<%s/inspections/|Open Inspections>"
           % (o["address"], ("\n> " + msg.replace("\n", "\n> ")) if msg else "", appts.PUBLIC_URL))
    store.log("appointments", "Tenant at %s said none of the times work%s" % (o["address"], (": " + msg[:150]) if msg
                                                                                else ""), ref="offer:%s" % o["id"])
    return store.offer(o["id"])


# ---------- every 5 minutes from the scheduler ----------
def tick():
    t = appts.now()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    reminded = flagged = expired = 0
    for o in store.offers(statuses=["open", "no_response"], limit=500):
        if not available(o):
            store.update_offer(o["id"], status="expired",
                               history=_history(o, "Every window filled up or passed", "hub"))
            expired += 1
            continue
        if o["status"] != "open" or not o.get("sent_at"):
            continue
        age_h = (now_utc - datetime.datetime.fromisoformat(o["sent_at"])).total_seconds() / 3600
        if age_h >= FLAG_AFTER_H and not o.get("flagged_at"):
            store.update_offer(o["id"], status="no_response", flagged_at=store._now(),
                               history=_history(o, "No pick after 2 days: flagged for the team", "hub"))
            _slack(":calendar: *%s*: the tenant hasn't picked an inspection time in 2 days.\n<%s/inspections/|Open Inspections>"
                   % (o["address"], appts.PUBLIC_URL))
            store.log("appointments", "No pick from %s after 2 days" % o["address"], ref="offer:%s" % o["id"])
            flagged += 1
        elif age_h >= REMIND_AFTER_H and not o.get("reminder_at") and QUIET_START <= t.hour < QUIET_END:
            ok, txt = _text_tenants(o, "offer_reminder_text")
            store.update_offer(o["id"], reminder_at=store._now() if ok else "failed",
                               history=_history(o, "Reminder: " + txt, "hub"))
            reminded += 1 if ok else 0
    if reminded:
        store.log("appointments", "Sent %d time-option reminder%s" % (reminded, "" if reminded == 1 else "s"))
    return {"reminded": reminded, "flagged": flagged, "expired": expired}


# ---------- for the pages ----------
def summary(o):
    ws = windows_for(o)
    return {"id": o["id"], "lease_id": o["lease_id"], "address": o["address"], "status": o["status"],
            "staff_id": o["staff_id"], "sent_at": o.get("sent_at"), "reminder_at": o.get("reminder_at"),
            "flagged_at": o.get("flagged_at"), "tenant_message": o.get("tenant_message") or "",
            "tenants": o["tenants"], "windows": ws, "open_windows": sum(1 for w in ws if w["state"] == "open"),
            "chosen": next((w["label"] for w in ws if w["id"] == o.get("chosen")), ""), "appt_id": o.get("appt_id"),
            "batch": o["batch"], "link": link(o), "created": o["created"], "history": o.get("history") or []}


def active():
    """Open, flagged and recently booked offers for the Today and Schedule views."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=14)).replace(
        microsecond=0).isoformat()
    return [summary(o) for o in store.offers(statuses=["open", "no_response", "none_work", "booked", "expired"],
                                             since=since)]


def by_lease():
    out = {}
    for o in active():
        if o["status"] in OPEN and o["lease_id"] not in out:
            out[o["lease_id"]] = {"id": o["id"], "status": o["status"], "sent_at": o["sent_at"],
                                  "open_windows": o["open_windows"]}
    return out
