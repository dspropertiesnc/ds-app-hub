"""Lease-side Rentvine writes for the D&S Rentvine connector: the things Claude kept needing a signed-in browser for.

  Household records   /leases/{leaseID}/pets | vehicles | occupants | emergency-contacts  (list, add, update, remove)
  Tenants             POST /tenants/{contactID} (birth date, ID document, name),
                      POST /leases/{leaseID}/tenants, DELETE /leases/{leaseID}/tenants/{leaseTenantID}
  Portal invites      POST /contacts/{contactID}/portals/invitations {email}
  Money in            POST /accounting/leases/{leaseID}/charges, POST /accounting/leases/{leaseID}/payments,
                      GET|POST|DELETE /accounting/leases/charges/{transactionID} (read, edit, void a charge),
                      GET /accounting/deposits/transactions/undeposited, POST /accounting/deposits, GET deposit
  Lease setup         POST /leases (create, with tenants, recurring charges, move-in charges, household),
                      POST /leases/{leaseID} (update), POST /leases/{leaseID}/status,
                      /leases/{leaseID}/recurring-charges (list, create, update, delete)
  Other               POST /files/{fileID} (rename), POST /custom-fields/values/{objectTypeID}/{objectID},
                      rentvine_api_get: any read, with SSNs, ID numbers and bank account numbers masked

Pets, tenants, charges, payments, deposits, leases, recurring charges, files and custom fields are in the published
docs (docs.rentvine.com). Vehicles, occupants, emergency contacts and portal invitations are not: they are the calls
Rentvine's own lease screen makes, with field names from the documented Create Lease body (vehicles: make, model,
yearBuilt, color, plateNumber, plateState; emergency contacts: name, relationship, email, phone, phone2, fullAddress;
occupants: name, dateOfBirth).

Safety nets:
  * Every create that moves money or makes a record takes an idempotency_key; a repeat call with the same key returns
    the first result and makes nothing new.
  * Removes, deletes and voids need confirm=true. A charge with a receipt applied is never voided or cut below
    what's been paid on it.
  * Charges are posted with tenant notification off, payments with the emailed receipt off, unless asked.
  * Portal invites need email_confirmed=true (D&S invites only confirmed emails) and refuse an email that isn't on
    the contact.
  * Social Security numbers are never written by these tools, and reads mask them.
"""
import re, time, datetime

from . import client
from .client import request, RentvineError

# ---------------- helpers ----------------
HOUSEHOLD = {  # kind -> (path segment, response key for one record, id field, allowed fields)
    "pets": ("pets", "pet", "leasePetID",
             ["type", "name", "age", "weight", "color", "gender", "hasShots", "isTrained", "isNeutered",
              "isDeclawed", "isEmotionalSupportAnimal", "isServiceAnimal"]),
    "vehicles": ("vehicles", "vehicle", "leaseVehicleID",
                 ["make", "model", "yearBuilt", "color", "plateNumber", "plateState"]),
    "occupants": ("occupants", "occupant", "leaseOccupantID", ["name", "dateOfBirth"]),
    "emergency_contacts": ("emergency-contacts", "emergencyContact", "leaseEmergencyContactID",
                           ["name", "relationship", "email", "phone", "phone2", "fullAddress"]),
}
KIND_ALIASES = {"pet": "pets", "animal": "pets", "animals": "pets", "vehicle": "vehicles", "car": "vehicles",
                "cars": "vehicles", "occupant": "occupants", "emergency_contact": "emergency_contacts",
                "emergency-contacts": "emergency_contacts", "emergencycontacts": "emergency_contacts",
                "emergency contacts": "emergency_contacts"}

SENSITIVE_KEY = re.compile(r"(ssn|social_?security|^tax_?id$|taxpayer|itin|identification_?number|account_?number|"
                           r"routing|card_?number|password|secret|api_?key)", re.I)
SSN_RE = re.compile(r"(?<![\w*])(?:\d{3}|[*Xx]{3})-(?:\d{2}|[*Xx]{2})-\d{4}\b")
SSN_ANY = re.compile(r"\b\d{3}-?\d{2}-?\d{4}\b")


def redact(obj):
    """Mask SSNs, ID document numbers and bank/card numbers in anything read back from Rentvine."""
    if isinstance(obj, dict):
        return {k: ("[masked]" if SENSITIVE_KEY.search(str(k)) and v not in (None, "", [], {}) else redact(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return SSN_RE.sub("[masked SSN]", obj)
    return obj


def _id(v, name):
    s = str(v if v is not None else "").strip()
    if not s.isdigit():
        raise ValueError("%s must be a Rentvine id (digits), got %r" % (name, v))
    return s


def _date(v, name, required=True):
    if v in (None, ""):
        if required:
            raise ValueError("%s is required (YYYY-MM-DD)" % name)
        return None
    s = str(v).strip()[:10]
    try:
        datetime.date.fromisoformat(s)
    except ValueError:
        raise ValueError("%s must be YYYY-MM-DD, got %r" % (name, v))
    return s


def _mdy(v, name, required=True):
    """Recurring-charge dates are MM/DD/YYYY in Rentvine; accept YYYY-MM-DD too."""
    if v in (None, ""):
        if required:
            raise ValueError("%s is required (YYYY-MM-DD)" % name)
        return None
    s = str(v).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        y, m, d = _date(s, name).split("-")
        return "%s/%s/%s" % (m, d, y)
    try:
        datetime.datetime.strptime(s, "%m/%d/%Y")
    except ValueError:
        raise ValueError("%s must be YYYY-MM-DD or MM/DD/YYYY, got %r" % (name, v))
    return s


def _money(v, name, allow_zero=False):
    try:
        amt = float(client._money(v))
    except Exception:
        raise ValueError("%s must be a dollar amount, got %r" % (name, v))
    if amt < 0 or (amt == 0 and not allow_zero):
        raise ValueError("%s must be more than 0, got %r" % (name, v))
    return "%.2f" % amt


def _flag(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if v in (None, ""):
        return None
    return 1 if str(v).strip().lower() in ("1", "true", "yes", "y") else 0


def _find(obj, key):
    """First value of `key` anywhere in a nested response."""
    if isinstance(obj, dict):
        if obj.get(key) not in (None, ""):
            return obj[key]
        for v in obj.values():
            r = _find(v, key)
            if r not in (None, ""):
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r not in (None, ""):
                return r
    return None


def _rows(resp, key=None):
    """List endpoints answer a list of {key: {...}} wrappers, or {data: [...]}. Return plain records."""
    if isinstance(resp, dict):
        for k in ("data", "results", "items", key and key + "s"):
            if k and isinstance(resp.get(k), list):
                resp = resp[k]
                break
    if not isinstance(resp, list):
        return []
    out = []
    for r in resp:
        if isinstance(r, dict) and key and isinstance(r.get(key), dict):
            out.append(r[key])
        elif isinstance(r, dict) and len(r) == 1 and isinstance(list(r.values())[0], dict):
            out.append(list(r.values())[0])
        else:
            out.append(r)
    return out


def _url(path):
    return "https://%s.rentvine.com%s" % (client.base.ACCOUNT, path)


def lease_url(lease_id):
    return _url("/leases/%s" % lease_id)


# ---------------- idempotency ----------------
def _prior(kind, key):
    key = str(key or "").strip()
    if not key:
        raise ValueError("idempotency_key is required (e.g. '<check number>-<lease id>' or the source document "
                         "id), so a retried call can never make a second %s" % kind)
    with client._lock:
        return key, client._load().setdefault("writes", {}).get(kind + ":" + key)


def _remember(kind, key, result):
    with client._lock:
        d = client._load()
        w = d.setdefault("writes", {})
        w[kind + ":" + key] = {"at": time.time(), "result": result}
        if len(w) > 6000:
            d["writes"] = dict(sorted(w.items(), key=lambda kv: kv[1].get("at", 0))[-4000:])
        client._save(d)


def _repeat(prior):
    out = dict(prior["result"])
    out["duplicate_call"] = True
    out["note"] = "already done for this idempotency_key; nothing new was made"
    return out


# ---------------- household: pets, vehicles, occupants, emergency contacts ----------------
def _kind(v):
    k = str(v or "").strip().lower()
    k = KIND_ALIASES.get(k, k)
    if k not in HOUSEHOLD:
        raise ValueError("kind must be one of: pets, vehicles, occupants, emergency_contacts")
    return k


def _household_fields(kind, fields, creating):
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields must be an object, e.g. %s" % {
            "pets": '{"type": "Cat", "name": "Astra"}',
            "vehicles": '{"yearBuilt": "2017", "make": "Jeep", "model": "Compass", "color": "Red", '
                        '"plateNumber": "TJZ7557", "plateState": "NC"}',
            "occupants": '{"name": "Jane Doe", "dateOfBirth": "2012-05-01"}',
            "emergency_contacts": '{"name": "Kiyah Davender", "relationship": "Daughter", '
                                  '"phone": "+13366463066"}'}[kind])
    allowed = HOUSEHOLD[kind][3]
    body = {}
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError("%s doesn't take %r. Fields: %s" % (kind, k, ", ".join(allowed)))
        if k.startswith(("has", "is")):
            v = _flag(v)
        elif k == "dateOfBirth":
            v = _date(v, "dateOfBirth", required=False)
        elif k == "plateNumber" and v:
            v = str(v).replace("-", "").replace(" ", "").upper()
        elif k == "plateState" and v:
            v = str(v).strip().upper()
        elif k == "yearBuilt" and v not in (None, ""):
            v = str(v).strip()
            if not re.match(r"^(19|20)\d\d$", v):
                raise ValueError("yearBuilt must be a 4-digit year, got %r" % v)
        elif isinstance(v, str):
            v = v.strip()
        body[k] = v
    if creating:
        need = {"pets": "type", "vehicles": None, "occupants": "name", "emergency_contacts": "name"}[kind]
        if need and not body.get(need):
            raise ValueError("%s needs %s" % (kind, need))
        if kind == "vehicles" and not (body.get("make") or body.get("model") or body.get("plateNumber")):
            raise ValueError("a vehicle needs at least make, model or plateNumber")
    return body


def _record_id(kind, rec):
    idf = HOUSEHOLD[kind][2]
    if isinstance(rec, dict):
        if rec.get(idf):
            return rec[idf]
        for k, v in rec.items():  # fall back to the record's own id if Rentvine names it differently
            if k.endswith("ID") and k not in ("leaseID", "contactID", "fileID", "leaseTenantID") and v:
                return v
    return None


def household_list(lease_id, kind):
    kind = _kind(kind)
    seg, one, _, _ = HOUSEHOLD[kind]
    rows = _rows(request("GET", "/leases/%s/%s" % (_id(lease_id, "lease_id"), seg)), one)
    return [dict(r, _id=_record_id(kind, r)) for r in redact(rows)]


def household(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    kind = _kind(a.get("kind"))
    action = str(a.get("action") or "list").strip().lower()
    seg, one, idf, _ = HOUSEHOLD[kind]
    base_path = "/leases/%s/%s" % (lease_id, seg)
    if action == "list":
        return {"lease_id": int(lease_id), "kind": kind, "records": household_list(lease_id, kind),
                "url": lease_url(lease_id)}
    if action == "add":
        body = _household_fields(kind, a.get("fields"), True)
        existing = household_list(lease_id, kind)
        def same(r):
            keys = {"pets": ("type", "name"), "vehicles": ("plateNumber",) if body.get("plateNumber") else
                    ("make", "model", "yearBuilt"), "occupants": ("name",), "emergency_contacts": ("name", "phone")}[kind]
            norm = lambda x: re.sub(r"\W", "", str(x or "")).lower()
            return all(norm(r.get(k)) == norm(body.get(k)) for k in keys)
        dup = [r for r in existing if same(r)]
        if dup and not a.get("allow_duplicate"):
            return {"lease_id": int(lease_id), "kind": kind, "added": False, "existing": dup,
                    "note": "a matching record is already on this lease; nothing added (pass allow_duplicate=true "
                            "to add anyway, or action=update to change it)"}
        resp = request("POST", base_path, None, body)
        rec = resp.get(one) if isinstance(resp, dict) and isinstance(resp.get(one), dict) else resp
        return {"lease_id": int(lease_id), "kind": kind, "added": True, "record_id": _record_id(kind, rec) or _find(resp, idf),
                "record": redact(rec), "url": lease_url(lease_id)}
    rid = _id(a.get("record_id"), "record_id")
    if action == "update":
        body = _household_fields(kind, a.get("fields"), False)
        resp = request("POST", "%s/%s" % (base_path, rid), None, body)
        return {"lease_id": int(lease_id), "kind": kind, "updated": True, "record_id": int(rid),
                "record": redact(resp.get(one) if isinstance(resp, dict) and one in resp else resp)}
    if action == "remove":
        if a.get("confirm") is not True:
            raise ValueError("remove needs confirm=true (it deletes the record from the lease)")
        request("DELETE", "%s/%s" % (base_path, rid))
        return {"lease_id": int(lease_id), "kind": kind, "removed": True, "record_id": int(rid)}
    raise ValueError("action must be list, add, update or remove")


# ---------------- tenants ----------------
def update_tenant(a):
    cid = _id(a.get("contact_id"), "contact_id")
    body = {}
    if a.get("name"):
        body["name"] = str(a["name"]).strip()
    if "birth_date" in a:
        body["birthDate"] = _date(a["birth_date"], "birth_date", required=False)
    id_map = {"id_type": "identificationTypeID", "id_number": "identificationNumber",
              "id_issuing_location": "identificationIssuingLocation", "id_country": "identificationCountryID",
              "id_expiration_date": "identificationExpirationDate"}
    types = {"drivers_license": 1, "driver's license": 1, "passport": 2, "state_id": 3, "military_id": 4}
    for k, rv in id_map.items():
        if k in a:
            v = a[k]
            if k == "id_type" and isinstance(v, str) and not v.isdigit():
                v = types.get(v.strip().lower().replace(" ", "_"))
                if v is None:
                    raise ValueError("id_type: drivers_license, passport, state_id, military_id or a Rentvine type id")
            if k == "id_expiration_date":
                v = _date(v, k, required=False)
            if k == "id_number" and v and SSN_ANY.fullmatch(str(v).strip()) and str(a.get("id_type")) not in ("2", "passport"):
                raise ValueError("id_number looks like a Social Security number. SSNs are entered by staff only.")
            body[rv] = v
    for k in a:
        if re.search(r"ssn|social|tax", k, re.I):
            raise ValueError("Social Security numbers are entered by staff only; this tool won't write one.")
    if not body:
        raise ValueError("nothing to change: pass name, birth_date or id_* fields")
    resp = request("POST", "/tenants/%s" % cid, None, body)
    return {"contact_id": int(cid), "updated": sorted(body), "tenant": redact(resp),
            "url": _url("/contacts/tenants/%s" % cid)}


def lease_tenants(lease_id):
    rows = _rows(request("GET", "/leases/%s/tenants" % _id(lease_id, "lease_id")), "leaseTenant")
    return redact(rows)


def add_lease_tenant(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    key, prior = _prior("lease_tenant", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    body = {"moveInDate": _date(a.get("move_in_date"), "move_in_date")}
    if a.get("contact_id") not in (None, ""):
        body["contactID"] = _id(a["contact_id"], "contact_id")
        current = [str(_find(t, "contactID")) for t in lease_tenants(lease_id)]
        if body["contactID"] in current:
            return {"lease_id": int(lease_id), "added": False, "note": "that contact is already a tenant on this lease"}
    else:
        if not a.get("name"):
            raise ValueError("pass contact_id for an existing tenant contact, or name (+ emails, phones) for a new one")
        body["name"] = str(a["name"]).strip()
        if a.get("emails"):
            body["email"] = [{"email": str(e).strip()} for e in a["emails"]]
        if a.get("phones"):
            body["phone"] = [{"phone": _e164(p), "phoneTypeID": 1} for p in a["phones"]]
    resp = request("POST", "/leases/%s/tenants" % lease_id, None, body)
    out = {"lease_id": int(lease_id), "added": True, "lease_tenant_id": _find(resp, "leaseTenantID"),
           "contact_id": _find(resp, "contactID"), "url": lease_url(lease_id)}
    _remember("lease_tenant", key, out)
    return out


def remove_lease_tenant(a):
    if a.get("confirm") is not True:
        raise ValueError("needs confirm=true (removes the tenant from the lease)")
    lease_id = _id(a.get("lease_id"), "lease_id")
    ltid = _id(a.get("lease_tenant_id"), "lease_tenant_id")
    request("DELETE", "/leases/%s/tenants/%s" % (lease_id, ltid))
    return {"lease_id": int(lease_id), "lease_tenant_id": int(ltid), "removed": True}


def _e164(p):
    digits = re.sub(r"\D", "", str(p or ""))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) != 11 or not digits.startswith("1"):
        raise ValueError("phone must be a 10-digit US number, got %r" % p)
    return "+" + digits


# ---------------- portal invitations ----------------
def _contact_emails(contact_id):
    for path in ("/tenants/%s" % contact_id, "/owners/%s" % contact_id):
        try:
            resp = request("GET", path)
        except RentvineError as e:
            if e.status in (404, 400):
                continue
            raise
        found = set()
        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k.lower() == "email" and isinstance(v, str) and "@" in v:
                        found.add(v.strip().lower())
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(resp)
        return found
    return set()


def portal_invite(a):
    cid = _id(a.get("contact_id"), "contact_id")
    email = str(a.get("email") or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise ValueError("email must be an email address")
    if a.get("email_confirmed") is not True:
        raise ValueError("D&S sends portal invites only to confirmed emails. Pass email_confirmed=true once the "
                         "email is confirmed (it didn't bounce and the resident or owner confirmed it).")
    on_file = _contact_emails(cid)
    if email.lower() not in on_file and not a.get("allow_email_not_on_contact"):
        raise ValueError("%s isn't on contact %s (on file: %s). Fix the contact's email first." %
                         (email, cid, ", ".join(sorted(on_file)) or "none"))
    resp = request("POST", "/contacts/%s/portals/invitations" % cid, None, {"email": email})
    return {"contact_id": int(cid), "email": email, "invited": True, "response": redact(resp)}


# ---------------- money in: charges, receipts, bank deposits ----------------
def create_lease_charge(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    key, prior = _prior("lease_charge", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    desc = str(a.get("description") or "").strip()
    if not desc:
        raise ValueError("description is required (it shows on the tenant ledger)")
    body = {"datePosted": _date(a.get("date_posted"), "date_posted"),
            "amount": _money(a.get("amount"), "amount"),
            "chargeAccountID": _id(a.get("charge_account_id"), "charge_account_id"),
            "description": desc,
            "sendNotification": bool(a.get("notify_tenant", False))}
    resp = request("POST", "/accounting/leases/%s/charges" % lease_id, None, body)
    tid = _find(resp, "transactionID")
    out = {"lease_id": int(lease_id), "transaction_id": tid, "amount": body["amount"], "date_posted": body["datePosted"],
           "charge_account_id": body["chargeAccountID"], "description": desc, "tenant_notified": body["sendNotification"],
           "url": lease_url(lease_id)}
    _remember("lease_charge", key, out)
    return out


def _charge(tid):
    resp = request("GET", "/accounting/leases/charges/%s" % tid)
    t = _find(resp, "transaction") or resp
    if not isinstance(t, dict) or not t.get("transactionID"):
        raise ValueError("transaction %s isn't a lease charge" % tid)
    if str(t.get("transactionTypeID")) not in ("1", "None"):
        raise ValueError("transaction %s is not a lease charge (type %s)" % (tid, t.get("transactionTypeID")))
    return t


def _charge_view(t):
    return {"transaction_id": t.get("transactionID"), "lease_id": t.get("leaseID"), "amount": t.get("amount"),
            "amount_paid": t.get("amountPaid"), "date_posted": t.get("datePosted"),
            "charge_account_id": t.get("chargeAccountID"), "description": t.get("description"),
            "voided": str(t.get("isVoided") or "0") not in ("0", "", "False", "None")}


def _charge_checks(t, a):
    if a.get("lease_id") not in (None, "") and str(t.get("leaseID")) != str(_id(a.get("lease_id"), "lease_id")):
        raise ValueError("charge %s is on lease %s, not lease %s" % (t.get("transactionID"), t.get("leaseID"),
                                                                    a.get("lease_id")))
    if _charge_view(t)["voided"]:
        raise ValueError("charge %s is already voided" % t.get("transactionID"))


def update_lease_charge(a):
    """Edit a lease charge's amount, description, date or account (Rentvine's 'edit lease charge')."""
    tid = _id(a.get("transaction_id"), "transaction_id")
    t = _charge(tid)
    _charge_checks(t, a)
    body = {"datePosted": t.get("datePosted"), "amount": t.get("amount"),
            "chargeAccountID": t.get("chargeAccountID"), "description": t.get("description")}
    changed = []
    if a.get("amount") not in (None, ""):
        body["amount"] = _money(a.get("amount"), "amount")
        changed.append("amount")
    if a.get("description") not in (None, ""):
        body["description"] = str(a.get("description")).strip()
        changed.append("description")
    if a.get("date_posted") not in (None, ""):
        body["datePosted"] = _date(a.get("date_posted"), "date_posted")
        changed.append("date_posted")
    if a.get("charge_account_id") not in (None, ""):
        body["chargeAccountID"] = _id(a.get("charge_account_id"), "charge_account_id")
        changed.append("charge_account_id")
    if not changed:
        raise ValueError("nothing to change: pass amount, description, date_posted or charge_account_id")
    paid = float(t.get("amountPaid") or 0)
    if float(body["amount"]) < paid:
        raise ValueError("charge %s already has %.2f paid on it; reallocate the receipt in Rentvine before cutting "
                         "it to %s" % (tid, paid, body["amount"]))
    request("POST", "/accounting/leases/charges/%s" % tid, None, body)
    after = _charge(tid)
    return {"updated": changed, "before": _charge_view(t), "after": _charge_view(after),
            "url": lease_url(t.get("leaseID"))}


def void_lease_charge(a):
    """Void a lease charge (kept in history as voided). Refuses a charge with any receipt applied."""
    tid = _id(a.get("transaction_id"), "transaction_id")
    if a.get("confirm") is not True:
        raise ValueError("void needs confirm=true")
    t = _charge(tid)
    _charge_checks(t, a)
    if float(t.get("amountPaid") or 0) > 0:
        raise ValueError("charge %s has %s paid on it; Rentvine won't void it until that receipt is reallocated"
                         % (tid, t.get("amountPaid")))
    request("DELETE", "/accounting/leases/charges/%s" % tid)
    after = _charge(tid)
    view = _charge_view(after)
    if not view["voided"]:
        raise RentvineError("Rentvine accepted the void but charge %s still shows as active" % tid)
    return {"voided": True, "charge": view, "url": lease_url(t.get("leaseID"))}


def record_lease_payment(a):
    """A receipt on a lease. Applies to the charges named in `apply_to`, or oldest-first if apply_automatically."""
    lease_id = _id(a.get("lease_id"), "lease_id")
    key, prior = _prior("lease_payment", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    amount = _money(a.get("amount"), "amount")
    if a.get("bank_account_id") in (None, ""):
        raise ValueError("bank_account_id is required: the account the money went into (security deposits go to "
                         "the deposit/escrow account, e.g. 1002 Client Deposits). Use the Rentvine connector's "
                         "list_bank_accounts.")
    lt = a.get("lease_tenant_id")
    if lt in (None, ""):
        tenants = lease_tenants(lease_id)
        prim = [t for t in tenants if str(t.get("isPrimary")) in ("1", "True", "true")] or tenants
        lt = _find(prim[:1], "leaseTenantID")
        if not lt:
            raise ValueError("couldn't find a tenant on lease %s; pass lease_tenant_id" % lease_id)
    body = {"leaseID": lease_id, "bankAccountID": _id(a["bank_account_id"], "bank_account_id"),
            "emailReceipt": bool(a.get("email_receipt", False)), "prepaymentAccountID": None,
            "amount": amount, "datePosted": _date(a.get("date_posted"), "date_posted"),
            "prepaymentAmount": None, "reference": (str(a.get("reference")).strip() if a.get("reference") else None),
            "leaseTenantID": _id(lt, "lease_tenant_id"), "description": a.get("description") or None,
            "applyAutomatically": bool(a.get("apply_automatically", False))}
    applies = a.get("apply_to") or []
    if not body["applyAutomatically"]:
        if not applies:
            raise ValueError("pass apply_to [{charge_transaction_id, amount}] (or apply_automatically=true)")
        body["receipts"] = [{"chargeTransactionID": _id(r.get("charge_transaction_id"), "charge_transaction_id"),
                             "amount": _money(r.get("amount"), "apply_to amount")} for r in applies]
        total = sum(float(r["amount"]) for r in body["receipts"])
        if round(total, 2) > float(amount):
            raise ValueError("apply_to adds up to %.2f, more than the payment %s" % (total, amount))
        extra = round(float(amount) - total, 2)
        if extra > 0:
            body["hasPrepayment"] = True
            body["prepaymentAmount"] = "%.2f" % extra
            body["prepaymentAccountID"] = "-1"
    resp = request("POST", "/accounting/leases/%s/payments" % lease_id, None, body)
    out = {"lease_id": int(lease_id), "transaction_id": _find(resp, "transactionID"), "amount": amount,
           "date_posted": body["datePosted"], "bank_account_id": body["bankAccountID"], "reference": body["reference"],
           "receipt_emailed": body["emailReceipt"], "applied_to": body.get("receipts"),
           "prepayment": body.get("prepaymentAmount"), "url": lease_url(lease_id)}
    _remember("lease_payment", key, out)
    return out


def list_undeposited(bank_account_id):
    resp = request("GET", "/accounting/deposits/transactions/undeposited",
                   {"bankAccountID": _id(bank_account_id, "bank_account_id")})
    rows = _rows(resp, "transaction")
    out = []
    for r in rows:
        out.append({"transaction_id": _find(r, "transactionID"), "date": _find(r, "datePosted"),
                    "amount": _find(r, "amount"), "reference": _find(r, "reference"),
                    "description": _find(r, "description"), "lease_id": _find(r, "leaseID"),
                    "payer": _find(r, "name"), "bulk_payment_id": _find(r, "bulkPaymentID")})
    return {"bank_account_id": int(bank_account_id), "count": len(out),
            "total": "%.2f" % sum(float(x["amount"] or 0) for x in out), "transactions": out}


def create_deposit(a):
    """One bank deposit made of receipts already recorded (e.g. 13 security deposit receipts from one check)."""
    key, prior = _prior("deposit", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    bank = _id(a.get("bank_account_id"), "bank_account_id")
    ids = [_id(t, "transaction_ids") for t in (a.get("transaction_ids") or [])]
    if not ids:
        raise ValueError("transaction_ids is required: the receipts in this deposit (see rentvine_list_undeposited)")
    und = {str(t["transaction_id"]): t for t in list_undeposited(bank)["transactions"]}
    missing = [i for i in ids if i not in und]
    if missing:
        raise ValueError("not undeposited in bank account %s: %s (already deposited, wrong account, or not a "
                         "receipt)" % (bank, ", ".join(missing)))
    total = round(sum(float(und[i]["amount"] or 0) for i in ids), 2)
    amount = _money(a.get("amount") if a.get("amount") not in (None, "") else total, "amount")
    if abs(float(amount) - total) > 0.004:
        raise ValueError("amount %s doesn't match the receipts' total %.2f" % (amount, total))
    body = {"bankAccountID": bank, "dateDeposited": _date(a.get("date_deposited"), "date_deposited"),
            "amount": amount, "depositNumber": a.get("deposit_number") or None,
            "description": a.get("description") or None,
            "transactions": [{"transactionID": i, "_index": n} for n, i in enumerate(ids)],
            "attachments": [int(_id(f, "attachment_file_ids")) for f in (a.get("attachment_file_ids") or [])]}
    resp = request("POST", "/accounting/deposits", None, body)
    dep = _find(resp, "depositID")
    out = {"deposit_id": dep, "amount": amount, "date_deposited": body["dateDeposited"], "bank_account_id": bank,
           "transaction_ids": ids, "url": _url("/accounting/banking/deposits/%s" % dep) if dep else None}
    _remember("deposit", key, out)
    return out


def get_deposit(deposit_id):
    return redact(request("GET", "/accounting/deposits/%s" % _id(deposit_id, "deposit_id")))


# ---------------- lease setup ----------------
def _recurring_body(r, creating=True):
    body = {}
    if creating or "charge_account_id" in r:
        body["accountID"] = _id(r.get("charge_account_id"), "charge_account_id")
    if creating or "amount" in r:
        body["amount"] = _money(r.get("amount"), "amount")
    if creating or "description" in r:
        body["description"] = str(r.get("description") or "Rent").strip()
    if creating or "day_due" in r:
        day = int(r.get("day_due") or 1)
        if not 1 <= day <= 31:
            raise ValueError("day_due must be 1-31")
        body["dayDue"] = day
    if creating or "frequency_months" in r:
        body["frequency"] = int(r.get("frequency_months") or 1)
    if creating or "start_date" in r:
        body["startDate"] = _mdy(r.get("start_date"), "start_date")
    if "end_date" in r:
        body["endDate"] = _mdy(r.get("end_date"), "end_date", required=False)
    return body


def recurring_charges(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    action = str(a.get("action") or "list").lower()
    path = "/leases/%s/recurring-charges" % lease_id
    if action == "list":
        return {"lease_id": int(lease_id), "recurring_charges": _rows(request("GET", path), "recurringCharge")}
    if action == "create":
        key, prior = _prior("recurring_charge", a.get("idempotency_key"))
        if prior:
            return _repeat(prior)
        resp = request("POST", path, None, _recurring_body(a, True))
        out = {"lease_id": int(lease_id), "created": True,
               "recurring_charge_id": _find(resp, "leaseRecurringChargeID"), "recurring_charge": _find(resp, "recurringCharge")}
        _remember("recurring_charge", key, out)
        return out
    rid = _id(a.get("recurring_charge_id"), "recurring_charge_id")
    if action == "update":
        body = _recurring_body(a, False)
        if not body:
            raise ValueError("nothing to change")
        resp = request("POST", "%s/%s" % (path, rid), None, body)
        return {"lease_id": int(lease_id), "updated": sorted(body), "recurring_charge": _find(resp, "recurringCharge") or resp}
    if action == "delete":
        if a.get("confirm") is not True:
            raise ValueError("delete needs confirm=true. To stop a charge going forward, prefer action=update "
                             "with end_date.")
        request("DELETE", "%s/%s" % (path, rid))
        return {"lease_id": int(lease_id), "recurring_charge_id": int(rid), "deleted": True}
    raise ValueError("action must be list, create, update or delete")


def create_lease(a):
    """Create a lease with its tenants, recurring and move-in charges and household. Portal invites are off unless
    asked; household records come from the call, not an application, unless application_id is given."""
    key, prior = _prior("lease", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    tenants = [_id(t, "tenant_contact_ids") for t in (a.get("tenant_contact_ids") or [])]
    if not tenants:
        raise ValueError("tenant_contact_ids is required (create the tenant contacts first)")
    unit = _id(a.get("unit_id"), "unit_id")
    lease = {"unitID": unit, "moveInDate": _date(a.get("move_in_date"), "move_in_date"),
             "startDate": _date(a.get("start_date"), "start_date"),
             "endDate": _date(a.get("end_date"), "end_date", required=False),
             "lateFeeSettingID": _id(a.get("late_fee_setting_id"), "late_fee_setting_id"),
             "leaseReturnChargeAmount": _money(a.get("returned_payment_fee", 0), "returned_payment_fee", True),
             "isTenantPastDueNoticeEnabled": 1 if a.get("past_due_notices", True) else 0}
    for k, rv in (("assigned_to_user_id", "assignedToUserID"), ("application_id", "applicationID"), ("code", "code"),
                  ("renters_insurance_company", "rentersInsuranceCompany"),
                  ("renters_insurance_policy_number", "rentersInsurancePolicyNumber")):
        if a.get(k) not in (None, ""):
            lease[rv] = a[k]
    if a.get("renters_insurance_expiration_date"):
        lease["rentersInsuranceExpirationDate"] = _date(a["renters_insurance_expiration_date"], "renters_insurance_expiration_date")
    from_app = bool(a.get("application_id"))
    body = {"lease": lease, "tenants": [{"contactID": t} for t in tenants],
            "cosignerTenants": [{"contactID": _id(t, "cosigner_contact_ids")} for t in (a.get("cosigner_contact_ids") or [])],
            "recurringCharges": [], "charges": [],
            "sendPortalInvitations": bool(a.get("send_portal_invitations", False)),
            "deactivateListing": bool(a.get("deactivate_listing", False)),
            "processPetsFromApplication": from_app and not a.get("pets"),
            "processVehiclesFromApplication": from_app and not a.get("vehicles"),
            "processEmergencyContactsFromApplication": from_app and not a.get("emergency_contacts")}
    for r in a.get("recurring_charges") or []:
        rc = _recurring_body(r, True)
        rc["startDate"] = _date(r.get("start_date"), "start_date")  # Create Lease takes ISO dates
        if r.get("end_date"):
            rc["endDate"] = _date(r["end_date"], "end_date")
        rc["isMoveInCharge"] = 1 if r.get("prorate_move_in") else 0
        if r.get("prorate_move_in"):
            rc["recurringChargeTempID"] = "rc%d" % len(body["recurringCharges"])
        body["recurringCharges"].append(rc)
    for c in a.get("move_in_charges") or []:
        body["charges"].append({"chargeAccountID": _id(c.get("charge_account_id"), "charge_account_id"),
                                "amount": _money(c.get("amount"), "amount"), "description": c.get("description") or None,
                                "datePosted": _date(c.get("date_posted"), "date_posted", required=False),
                                "isMoveInCharge": 1, "isProrated": 0})
    for kind in ("pets", "vehicles", "emergency_contacts"):
        if a.get(kind):
            rk = {"pets": "pets", "vehicles": "vehicles", "emergency_contacts": "emergencyContacts"}[kind]
            body[rk] = [_household_fields(kind, f, True) for f in a[kind]]
    if a.get("occupants"):
        body["occupants"] = [_household_fields("occupants", f, True) for f in a["occupants"]]
    if a.get("dry_run"):
        return {"dry_run": True, "body": body}
    resp = request("POST", "/leases", None, body)
    lid = _find(resp, "leaseID")
    out = {"lease_id": lid, "url": lease_url(lid) if lid else None, "unit_id": int(unit), "tenants": tenants,
           "recurring_charges": len(body["recurringCharges"]), "move_in_charges": len(body["charges"]),
           "portal_invites_sent": body["sendPortalInvitations"]}
    _remember("lease", key, out)
    return out


LEASE_UPDATE = {"start_date": "startDate", "end_date": "endDate", "move_in_date": "moveInDate",
                "move_out_date": "moveOutDate", "notice_date": "noticeDate", "expected_move_out_date": "expectedMoveOutDate",
                "deposit_refund_due_date": "depositRefundDueDate", "increase_eligibility_date": "increaseEligibilityDate",
                "late_fee_setting_id": "lateFeeSettingID", "returned_payment_fee": "leaseReturnChargeAmount",
                "assigned_to_user_id": "assignedToUserID", "code": "code", "past_due_notices": "isTenantPastDueNoticeEnabled",
                "send_statements": "sendStatements"}


def update_lease(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    body = {}
    for k, rv in LEASE_UPDATE.items():
        if k not in a:
            continue
        v = a[k]
        if k.endswith("_date"):
            v = _date(v, k, required=(k == "start_date"))
        elif k == "returned_payment_fee":
            v = _money(v, k, True)
        elif k in ("past_due_notices", "send_statements"):
            v = _flag(v)
        body[rv] = v
    if not body:
        raise ValueError("nothing to change. Fields: %s" % ", ".join(LEASE_UPDATE))
    if "startDate" not in body:  # Rentvine requires startDate on every update; keep the current one
        cur = request("GET", "/leases/%s" % lease_id)
        body["startDate"] = str(_find(cur, "startDate") or "")[:10]
    resp = request("POST", "/leases/%s" % lease_id, None, body)
    return {"lease_id": int(lease_id), "updated": sorted(body), "url": lease_url(lease_id),
            "lease": {k: _find(resp, k) for k in ("startDate", "endDate", "moveInDate", "moveOutDate", "noticeDate",
                                                  "expectedMoveOutDate", "leaseStatusID", "lateFeeSettingID")}}


def update_lease_status(a):
    lease_id = _id(a.get("lease_id"), "lease_id")
    body = {"leaseStatusID": _id(a.get("lease_status_id"), "lease_status_id")}
    for k in ("notice_date", "expected_move_out_date", "move_out_date", "deposit_refund_due_date", "closed_date"):
        if k in a:
            body[re.sub(r"_(\w)", lambda m: m.group(1).upper(), k)] = _date(a[k], k, required=False)
    if a.get("closed_description"):
        body["closedDescription"] = a["closed_description"]
    resp = request("POST", "/leases/%s/status" % lease_id, None, body)
    return {"lease_id": int(lease_id), "lease_status_id": _find(resp, "leaseStatusID"), "url": lease_url(lease_id)}


def lease_statuses():
    return _rows(request("GET", "/leases/statuses"), "leaseStatus")


# ---------------- files, custom fields, reads ----------------
def rename_file(a):
    fid = _id(a.get("file_id"), "file_id")
    title = str(a.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    resp = request("POST", "/files/%s" % fid, None, {"title": title})
    return {"file_id": int(fid), "title": title, "file": redact(resp)}


def save_custom_fields(a):
    otype = client._object_type(a.get("object_type"))
    oid = _id(a.get("object_id"), "object_id")
    values = a.get("values")
    if not isinstance(values, dict) or not values:
        raise ValueError("values must be {customFieldID: value} for one category")
    body = {"customFieldCategoryID": _id(a.get("custom_field_category_id"), "custom_field_category_id")}
    for k, v in values.items():
        body[_id(k, "custom field id")] = v
    resp = request("POST", "/custom-fields/values/%s/%s" % (otype, oid), None, body)
    return {"object_type": otype, "object_id": int(oid), "saved": sorted(values), "response": redact(resp)}


READ_BLOCK = re.compile(r"(/download|/print|/preview|images/)", re.I)


def api_get(path, params=None):
    path = "/" + str(path or "").strip().lstrip("/")
    if path.startswith("/api/manager"):
        path = path[len("/api/manager"):] or "/"
    if ".." in path or not re.match(r"^/[\w\-/{}.]*$", path):
        raise ValueError("path must be a Rentvine manager API path like /leases/226/vehicles")
    if READ_BLOCK.search(path):
        raise ValueError("binary downloads aren't returned here; use the Rentvine connector's download_file")
    return redact(request("GET", path, params or None))
