"""Google Calendar for inspection appointments.

A Google Cloud service account with domain-wide delegation acts as one Workspace user (GOOGLE_CALENDAR_USER,
default info@dspropertiesnc.com). Events go on a calendar that user owns: GOOGLE_CALENDAR_ID if set, otherwise a
"D&S Inspections" calendar the hub creates on first use (its id is saved in settings). Invitations go to the
inspector and the tenants with sendUpdates=all, so Google emails them the invite, the new time when it moves,
and the cancellation.

Setup (one time, Google Workspace admin):
  1. Google Cloud console: a project, the Google Calendar API turned on, a service account, a JSON key.
  2. Admin console > Security > Access and data control > API controls > Domain-wide delegation: add the service
     account's client ID with the scope https://www.googleapis.com/auth/calendar
  3. Render: GOOGLE_SERVICE_ACCOUNT_JSON = the key file's contents; optional GOOGLE_CALENDAR_USER.
Service accounts can't send invitations without domain-wide delegation, which is why step 2 is needed.
"""
import os, json, datetime
from . import store

SCOPES = ["https://www.googleapis.com/auth/calendar"]
API = "https://www.googleapis.com/calendar/v3"
TZ = "America/New_York"
CAL_NAME = "D&S Inspections"


def _info():
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def user():
    return os.getenv("GOOGLE_CALENDAR_USER", "info@dspropertiesnc.com").strip()


def configured():
    return bool(_info())


def problem():
    if not os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip():
        return "Google Calendar isn't connected (GOOGLE_SERVICE_ACCOUNT_JSON in Render)."
    if not _info():
        return "GOOGLE_SERVICE_ACCOUNT_JSON isn't valid JSON."
    return ""


_session = {"s": None}


def _sess():
    if _session["s"] is None:
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        creds = service_account.Credentials.from_service_account_info(_info(), scopes=SCOPES, subject=user())
        _session["s"] = AuthorizedSession(creds)
    return _session["s"]


def _call(method, path, body=None, params=None):
    if not configured():
        raise RuntimeError(problem())
    r = _sess().request(method, API + path, json=body, params=params, timeout=30)
    if r.status_code == 404 and method == "DELETE":
        return None
    if r.status_code >= 300:
        msg = r.text[:300]
        if r.status_code in (401, 403) and ("unauthorized_client" in msg or "delegation" in msg.lower()):
            msg = ("Google refused: the service account needs domain-wide delegation for %s in the Workspace "
                   "admin console. (%s)" % (SCOPES[0], msg[:150]))
        raise RuntimeError("Google Calendar answered %s: %s" % (r.status_code, msg))
    return r.json() if r.text else None


def calendar_id():
    """The inspections calendar. Created on first use when GOOGLE_CALENDAR_ID isn't set."""
    cid = os.getenv("GOOGLE_CALENDAR_ID", "").strip() or store.get("gcal_calendar_id")
    if cid:
        return cid
    for c in (_call("GET", "/users/me/calendarList") or {}).get("items", []):
        if c.get("summary") == CAL_NAME:
            store.set("gcal_calendar_id", c["id"])
            return c["id"]
    cal = _call("POST", "/calendars", {"summary": CAL_NAME, "timeZone": TZ,
                                       "description": "Inspection appointments booked in the D&S tools hub."})
    store.set("gcal_calendar_id", cal["id"])
    store.log("calendar", "Created the '%s' Google Calendar on %s" % (CAL_NAME, user()), ref=cal["id"])
    return cal["id"]


def _event_body(appt, attendees, description):
    start = datetime.datetime.fromisoformat(appt["start"])
    end = datetime.datetime.fromisoformat(appt["end"])
    key = appt.get("key_entry")
    title = "%s: %s" % ("Key entry inspection" if key else "Inspection", appt["address"])
    if appt.get("kind"):
        title += " (%s)" % appt["kind"]
    return {"summary": title, "location": appt.get("location") or appt["address"], "description": description,
            "start": {"dateTime": start.isoformat(), "timeZone": TZ},
            "end": {"dateTime": end.isoformat(), "timeZone": TZ},
            "attendees": [{"email": e} for e in dict.fromkeys(a.strip().lower() for a in attendees if a and "@" in a)],
            "guestsCanModify": False, "guestsCanInviteOthers": False,
            "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 60}]},
            "extendedProperties": {"private": {"ds_appt": str(appt["id"])}}}


def create_event(appt, attendees, description):
    ev = _call("POST", "/calendars/%s/events" % calendar_id(), _event_body(appt, attendees, description),
               params={"sendUpdates": "all"})
    return ev.get("id"), ev.get("htmlLink")


def update_event(event_id, appt, attendees, description):
    ev = _call("PUT", "/calendars/%s/events/%s" % (calendar_id(), event_id),
               _event_body(appt, attendees, description), params={"sendUpdates": "all"})
    return ev.get("id"), ev.get("htmlLink")


def cancel_event(event_id):
    _call("DELETE", "/calendars/%s/events/%s" % (calendar_id(), event_id), params={"sendUpdates": "all"})


def check():
    """For the setup check button: can we reach the calendar?"""
    cid = calendar_id()
    cal = _call("GET", "/calendars/%s" % cid)
    return {"calendar": cal.get("summary"), "id": cid, "user": user()}
