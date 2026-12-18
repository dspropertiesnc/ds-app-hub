"""Rentvine application invitations (Screening > Prospects > Send Invite), through the hub's API key.

Not in the published docs: these are the calls Rentvine's own Invite Applicant screen makes (captured Dec 18, 2026,
invitation 25):
  POST /screening/invitations   body {prospectID, unitID, address, address2, city, postalCode, stateID, countryID,
                                      rentAmount, depositAmount, applicationTemplateID,
                                      invitees: [{firstName, lastName, email}]}
                                applicationTemplateID null = the property's default template. Rentvine emails each
                                invitee an application link (expires in 7 days) and adds them as prospects.
  GET  /screening/invitations   open invitations: [{invitation: {invitationID, email, unitID, rentAmount,
                                depositAmount, firstName, lastName, dateTimeCreated, dateTimeExpires,
                                startedApplicationID ...}}]

Rent and deposit are per invitation, so a room can be offered at a different price (e.g. unfurnished) without
changing the unit rent or the public listing.
"""
import re, time, datetime
from . import client
from .leases import _prior, _remember, _repeat, _id, _money, _flag

EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,}$")


def invitations_url():
    return "https://%s.rentvine.com/screening/invitations" % (client.base.ACCOUNT or "<account>")


def _rows(resp):
    rows = resp if isinstance(resp, list) else (resp or {}).get("data") or []
    out = []
    for r in rows:
        inv = r.get("invitation", r) if isinstance(r, dict) else None
        if isinstance(inv, dict):
            out.append(inv)
    return out


def _brief(inv):
    return {"invitation_id": inv.get("invitationID"), "first_name": inv.get("firstName"),
            "last_name": inv.get("lastName"), "email": inv.get("email"), "unit_id": inv.get("unitID"),
            "rent_amount": inv.get("rentAmount"), "deposit_amount": inv.get("depositAmount"),
            "created": inv.get("dateTimeCreated"), "expires": inv.get("dateTimeExpires"),
            "started_application_id": inv.get("startedApplicationID"),
            "invited_by_user_id": inv.get("invitedByManagerUserID")}


def _open(inv, now=None):
    exp = str(inv.get("dateTimeExpires") or "")
    try:
        when = datetime.datetime.strptime(exp[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True   # no readable expiry: treat as open, so we err on the side of not double-inviting
    return when > (now or datetime.datetime.utcnow())


def list_invitations(page_size=50, page=1):
    resp = client.request("GET", "/screening/invitations", {"pageSize": int(page_size or 50), "page": int(page or 1)})
    return {"url": invitations_url(), "invitations": [_brief(i) for i in _rows(resp)]}


def build_invite_body(a):
    unit_id = _id(a.get("unit_id"), "unit_id")
    rent = _money(a.get("rent_amount"), "rent_amount")
    dep_raw = a.get("deposit_amount")
    deposit = rent if dep_raw in (None, "") else _money(dep_raw, "deposit_amount", allow_zero=True)
    invitees = []
    for i, p in enumerate(a.get("invitees") or [], 1):
        first = str(p.get("first_name") or "").strip()
        last = str(p.get("last_name") or "").strip()
        email = str(p.get("email") or "").strip()
        if not first or not last:
            raise ValueError("invitee %d: first_name and last_name are required" % i)
        if not EMAIL.match(email):
            raise ValueError("invitee %d: %r isn't a valid email" % (i, email))
        invitees.append({"firstName": first, "lastName": last, "email": email})
    if not invitees:
        raise ValueError("invitees needs at least 1 person (first_name, last_name, email)")
    emails = [p["email"].lower() for p in invitees]
    if len(set(emails)) != len(emails):
        raise ValueError("the same email is listed twice; each applicant needs their own email")
    tmpl = a.get("application_template_id")
    prospect = a.get("prospect_id")
    return {"prospectID": None if prospect in (None, "") else str(_id(prospect, "prospect_id")),
            "unitID": str(unit_id), "address": None, "address2": None, "city": None, "postalCode": None,
            "stateID": None, "countryID": "US", "rentAmount": rent, "depositAmount": deposit,
            "applicationTemplateID": None if tmpl in (None, "") else str(_id(tmpl, "application_template_id")),
            "invitees": invitees}


def send_invite(a):
    """Email a Rentvine application invitation. Idempotent on idempotency_key; refuses to re-invite an email that
    already has an open invitation for the same unit unless allow_resend is true."""
    key, prior = _prior("application_invite", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    body = build_invite_body(a)
    open_now = [i for i in _rows(client.request("GET", "/screening/invitations", {"pageSize": 100, "page": 1}))
                if _open(i)]
    clash = [_brief(i) for i in open_now
             if str(i.get("unitID")) == body["unitID"]
             and str(i.get("email") or "").lower() in {p["email"].lower() for p in body["invitees"]}]
    if clash and not _flag(a.get("allow_resend")):
        raise ValueError("Already invited to this unit and the invitation is still open: %s. Nothing was sent. "
                         "Pass allow_resend=true only if the user asked to send it again."
                         % ", ".join("%s (#%s, $%s, expires %s)" % (c["email"], c["invitation_id"],
                                                                     c["rent_amount"], c["expires"]) for c in clash))
    if _flag(a.get("dry_run")):
        return {"dry_run": True, "would_post": body, "already_open": clash}
    before = {str(i.get("invitationID")) for i in open_now}
    resp = client.request("POST", "/screening/invitations", None, body)
    after = _rows(client.request("GET", "/screening/invitations", {"pageSize": 100, "page": 1}))
    sent = [_brief(i) for i in after if str(i.get("invitationID")) not in before
            and str(i.get("unitID")) == body["unitID"]
            and str(i.get("email") or "").lower() in {p["email"].lower() for p in body["invitees"]}]
    result = {"sent": True, "unit_id": int(body["unitID"]), "rent_amount": body["rentAmount"],
              "deposit_amount": body["depositAmount"], "invitees": body["invitees"], "invitations": sent,
              "url": invitations_url(), "rentvine_reply": resp,
              "note": "Rentvine emails each invitee the application link (it expires in 7 days)."}
    _remember("application_invite", key, result)
    return result
