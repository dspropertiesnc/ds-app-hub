"""Create Rentvine vendors (Maintenance > Vendors) through the hub's API key.

Documented at docs.rentvine.com (Vendors > Create Vendor), checked Dec 18, 2026:
  POST /vendors   name (required), payeeName, code, websiteUrl, vendorTypeID, defaultBillChargeAccountID,
                  liability/workers comp insurance name, policy number and expiry, isInsuranceRequiredForPayment,
                  holdPayments, payoutTypeID (1 Other, 2 Check [default], 3 eCheck, 4 NACHA: 3 and 4 need bank
                  details, so this tool only does 1 or 2), taxPayerName, taxFormTypeID, attachments [file ids],
                  emails [{email}], phones [{phone}], addresses [{countryID, address, address2, city, stateID,
                  postalCode}]. Vendors have no first/last name or isCompany.
  GET  /vendors/{id}?includes=vendorTrades  reads it back (trades as contactVendorTrade + vendorTrade).

Deliberately left out: the tax identifier (SSN/EIN) and bank details. Those don't pass through a chat; the team
enters them in Rentvine from the W-9 and direct deposit form.

Trades: not in the published docs. The vendor page's "Add Maintenance Category" posts
  POST /contacts/vendor-trades {contactID, vendorTradeID}   (seen Dec 18, 2026; read back as contactVendorTrade)
so trades are added one by one after the vendor is made, and checked on read-back.
"""
import re
from . import client
from .client import request
from .leases import _prior, _remember, _repeat, _id, _date, _find, _flag

BASE = "/vendors"
PAYOUT_TYPES = {"1": "Other", "2": "Check"}


def vendor_url(cid):
    return "https://%s.rentvine.com/maintenance/vendors/%s" % (client.base.ACCOUNT or "<account>", cid)


def _phone(v):
    digits = re.sub(r"\D", "", str(v or ""))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) != 11 or not digits.startswith("1"):
        raise ValueError("phone must be a 10-digit US number, got %r" % v)
    return "+" + digits


def _email(v):
    s = str(v or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", s):
        raise ValueError("email doesn't look like an email address: %r" % v)
    return s


TEXT = {  # tool argument -> Rentvine field (plain strings)
    "name": "name", "payee_name": "payeeName", "code": "code", "website_url": "websiteUrl",
    "tax_payer_name": "taxPayerName",
    "liability_insurance_name": "liabilityInsuranceName",
    "liability_insurance_policy_number": "liabilityInsurancePolicyNumber",
    "workers_comp_insurance_name": "workersCompInsuranceName",
    "workers_comp_insurance_policy_number": "workersCompInsurancePolicyNumber",
}
DATES = {"liability_insurance_expires_date": "liabilityInsuranceExpiresDate",
         "workers_comp_insurance_expires_date": "workersCompInsuranceExpiresDate"}
IDS = {"vendor_type_id": "vendorTypeID", "default_bill_charge_account_id": "defaultBillChargeAccountID",
       "tax_form_type_id": "taxFormTypeID"}
FLAGS = {"is_insurance_required_for_payment": "isInsuranceRequiredForPayment", "hold_payments": "holdPayments"}
BLOCKED = ("tax_identifier", "taxIdentifier", "ssn", "ein", "ach_account_number", "ach_routing_number",
           "achAccountNumber", "achRoutingNumber")


def build_body(a):
    bad = [k for k in BLOCKED if a.get(k) not in (None, "")]
    if bad:
        raise ValueError("Tax ids and bank details aren't sent through this tool (%s). Nothing was made. Leave them "
                         "out; the team enters them in Rentvine from the W-9 / direct deposit form." % ", ".join(bad))
    name = str(a.get("name") or "").strip()
    if not name:
        raise ValueError("name is required (D&S style: 'Company Name - Contact Person', e.g. "
                         "'Eller Sewer & Drain Cleaning - Daniel Eller')")
    body = {}
    for k, rv in TEXT.items():
        if a.get(k) not in (None, ""):
            body[rv] = str(a[k]).strip()
    for k, rv in DATES.items():
        if a.get(k) not in (None, ""):
            body[rv] = _date(a[k], k)
    for k, rv in IDS.items():
        if a.get(k) not in (None, ""):
            body[rv] = _id(a[k], k)
    for k, rv in FLAGS.items():
        f = _flag(a.get(k))
        if f is not None:
            body[rv] = f
    payout = str(a.get("payout_type_id") or "2").strip()
    if payout not in PAYOUT_TYPES:
        raise ValueError("payout_type_id must be 1 (Other) or 2 (Check). eCheck/NACHA need bank details, which the "
                         "team sets up in Rentvine from the vendor's direct deposit form.")
    body["payoutTypeID"] = payout
    body.setdefault("payeeName", body["name"])
    emails = a.get("emails") or ([a["email"]] if a.get("email") else [])
    if emails:
        body["emails"] = [{"email": _email(e)} for e in emails]
    phones = a.get("phones") or ([a["phone"]] if a.get("phone") else [])
    if phones:
        body["phones"] = [{"phone": _phone(p)} for p in phones]
    if a.get("address"):
        addr = a["address"] if isinstance(a["address"], dict) else {}
        street = str(addr.get("address") or "").strip()
        if not street:
            raise ValueError("address needs at least {address, city, state, postal_code}")
        body["addresses"] = [{"countryID": str(addr.get("country") or "US").upper()[:2], "address": street,
                              "address2": str(addr.get("address2") or "").strip() or None,
                              "city": str(addr.get("city") or "").strip(),
                              "stateID": str(addr.get("state") or "").strip().upper()[:2],
                              "postalCode": str(addr.get("postal_code") or "").strip()}]
    files = [_id(f, "attachment_file_ids") for f in (a.get("attachment_file_ids") or [])]
    if files:
        body["attachments"] = files
    return body


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def find_matches(name, emails=(), phones=(), names=()):
    """Existing vendors (active or not) with the same name (or company part / payee name), email or phone."""
    seen, out = set(), []
    names = [n for n in dict.fromkeys([name, name.split(" - ")[0]] + list(names)) if _norm(n)]
    terms = names + [e for e in emails] + [re.sub(r"\D", "", p)[-10:] for p in phones]
    for term in [t for t in terms if t]:
        for active in ("1", "0"):
            try:
                rows = request("GET", BASE + "/search", {"search": term, "isActive": active})
            except client.RentvineError:
                continue
            for r in rows if isinstance(rows, list) else []:
                c = r.get("contact", r) if isinstance(r, dict) else {}
                cid = str(c.get("contactID") or "")
                if not cid or cid in seen:
                    continue
                cn = _norm(c.get("name"))
                hit = bool(cn) and any(_norm(n) in cn or cn in _norm(n) for n in names)
                hit = hit or any(str(c.get("email") or "").lower() == e.lower() for e in emails)
                hit = hit or any(re.sub(r"\D", "", str(c.get("phone") or ""))[-10:] == re.sub(r"\D", "", p)[-10:]
                                 for p in phones)
                if hit:
                    seen.add(cid)
                    out.append({"contact_id": int(cid), "name": c.get("name"), "email": c.get("email"),
                                "phone": c.get("phone"), "active": str(c.get("isActive")) == "1",
                                "url": vendor_url(cid)})
    return out


def get_vendor(cid):
    resp = request("GET", "%s/%s" % (BASE, _id(cid, "contact_id")), {"includes": "vendorTrades"})
    c = (resp or {}).get("contact") or _find(resp, "contact") or {}
    trades = []
    for t in (resp or {}).get("vendorTrades") or []:
        vt = t.get("vendorTrade", t) if isinstance(t, dict) else {}
        if vt.get("vendorTradeID"):
            trades.append({"vendor_trade_id": int(vt["vendorTradeID"]), "name": vt.get("name")})
    return c, trades


def _brief(c, trades):
    return {"contact_id": int(c.get("contactID") or 0), "name": c.get("name"), "payee_name": c.get("payeeName"),
            "email": c.get("email"), "phone": c.get("phone"),
            "address": ", ".join(x for x in (c.get("address"), c.get("city"), c.get("stateID"), c.get("postalCode"))
                                 if x),
            "payout_type": PAYOUT_TYPES.get(str(c.get("payoutTypeID")), c.get("payoutTypeID")),
            "tax_form_type_id": c.get("taxFormTypeID"), "has_tax_id": str(c.get("hasTaxIdentifier")) == "1",
            "liability_insurance": {"name": c.get("liabilityInsuranceName"),
                                    "policy": c.get("liabilityInsurancePolicyNumber"),
                                    "expires": c.get("liabilityInsuranceExpiresDate")},
            "workers_comp_insurance": {"name": c.get("workersCompInsuranceName"),
                                       "policy": c.get("workersCompInsurancePolicyNumber"),
                                       "expires": c.get("workersCompInsuranceExpiresDate")},
            "trades": trades, "active": str(c.get("isActive")) == "1", "url": vendor_url(c.get("contactID"))}


def missing_items(c, trades):
    out = []
    if str(c.get("hasTaxIdentifier")) != "1":
        out.append("tax id (from the W-9)")
    if not c.get("liabilityInsuranceExpiresDate"):
        out.append("liability insurance (COI)")
    if not c.get("workersCompInsuranceExpiresDate"):
        out.append("workers comp insurance (COI)")
    if str(c.get("payoutTypeID")) not in ("3", "4"):
        out.append("direct deposit (payout is not ACH)")
    if not trades:
        out.append("trade")
    return out


def add_trades(cid, trade_ids):
    """Add maintenance categories (trades) to a vendor; skips ones it already has. Returns (trades now, unsaved)."""
    cid = _id(cid, "contact_id")
    want = [_id(t, "vendor_trade_ids") for t in trade_ids or []]
    _, have = get_vendor(cid)
    have_ids = {str(t["vendor_trade_id"]) for t in have}
    for t in want:
        if t not in have_ids:
            request("POST", "/contacts/vendor-trades", None, {"contactID": cid, "vendorTradeID": t})
    _, now = get_vendor(cid)
    got = {str(t["vendor_trade_id"]) for t in now}
    return now, [t for t in want if t not in got]


def create_vendor(a):
    """Create a vendor. Idempotent on idempotency_key; refuses when a vendor with the same name, email or phone
    exists (active or inactive) unless allow_duplicate."""
    key, prior = _prior("vendor", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    body = build_body(a)
    trade_ids = [_id(t, "vendor_trade_ids") for t in (a.get("vendor_trade_ids") or [])]
    same = find_matches(body["name"], [e["email"] for e in body.get("emails", [])],
                        [p["phone"] for p in body.get("phones", [])], [body.get("payeeName") or ""])
    if same and not a.get("allow_duplicate"):
        raise ValueError("A vendor that looks like this one already exists: %s. Nothing was made. Update that one "
                         "(Rentvine connector update_vendor), reactivate it, or pass allow_duplicate=true if it's "
                         "really a different vendor."
                         % "; ".join("%s #%s%s (%s)" % (s["name"], s["contact_id"], "" if s["active"] else
                                                          " INACTIVE", s["url"]) for s in same))
    if a.get("dry_run"):
        return {"dry_run": True, "would_post": body, "trades_to_add": trade_ids, "matches": same}
    resp = request("POST", BASE, None, body)
    cid = _find(resp, "contactID")
    if not cid:
        new = find_matches(body["name"])
        cid = new[0]["contact_id"] if new else None
    if not cid:
        raise RuntimeError("Rentvine answered but no new vendor shows up. Reply: %s" % str(resp)[:400])
    c, trades = get_vendor(cid)
    out = {"created": True, **_brief(c, trades)}
    wrong = {}
    for k in ("name", "payeeName", "taxPayerName", "taxFormTypeID", "liabilityInsuranceExpiresDate",
              "workersCompInsuranceExpiresDate", "payoutTypeID"):
        if k in body and str(c.get(k) or "") != str(body[k]):
            wrong[k] = {"sent": body[k], "saved": c.get(k)}
    if wrong:
        out["not_saved_as_sent"] = wrong
    if trade_ids:
        try:
            trades, unsaved = add_trades(cid, trade_ids)
            out["trades"] = trades
        except client.RentvineError as e:
            unsaved = trade_ids
            out["trades_error"] = str(e)[:300]
        if unsaved:
            out["trades_not_saved"] = unsaved
            out["trades_note"] = ("Add it on the vendor page (Maintenance Categories > Add Maintenance Category): "
                                  + out["url"])
    out["still_missing"] = missing_items(c, trades)
    _remember("vendor", key, out)
    return out


TOOLS = [
    {"name": "rentvine_create_vendor",
     "description": "Create a Rentvine vendor (Maintenance > Vendors) with name, payee name, email, phone, mailing "
                    "address, tax payer name and 1099 form type, insurance (liability and workers comp name, "
                    "policy number, expiry), payout type (1 Other or 2 Check; ACH is set up in Rentvine from the "
                    "direct deposit form) and existing file ids to attach. D&S name style: 'Company Name - Contact "
                    "Person'. Never takes a tax id (SSN/EIN) or bank numbers: the team types those into Rentvine "
                    "from the W-9 and direct deposit form. Refuses when a vendor with the same name, email or phone "
                    "already exists, active or inactive, unless allow_duplicate. Idempotent on idempotency_key. "
                    "dry_run shows the request and any matches. Trades (vendor_trade_ids from the Rentvine "
                    "connector's list_vendor_trades) are added after the vendor is made and checked. Returns the vendor id, link, what was saved and still_missing (tax id, COI, direct "
                    "deposit, trade). To attach the W-9 afterwards: rentvine_start_upload with object_type "
                    "'contact' and the new id.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "name"],
                     "properties": {
                         "idempotency_key": {"type": "string", "description": "e.g. 'vendor-<company name>'"},
                         "name": {"type": "string"},
                         "payee_name": {"type": "string", "description": "Name checks are made out to. Defaults "
                                        "to name; use the legal business name from the W-9."},
                         "email": {"type": "string"}, "emails": {"type": "array", "items": {"type": "string"}},
                         "phone": {"type": "string"}, "phones": {"type": "array", "items": {"type": "string"}},
                         "address": {"type": "object", "properties": {
                             "address": {"type": "string"}, "address2": {"type": "string"},
                             "city": {"type": "string"}, "state": {"type": "string"},
                             "postal_code": {"type": "string"}, "country": {"type": "string"}}},
                         "website_url": {"type": "string"}, "code": {"type": "string"},
                         "vendor_type_id": {"type": ["integer", "string"]},
                         "default_bill_charge_account_id": {"type": ["integer", "string"]},
                         "tax_payer_name": {"type": "string", "description": "W-9 line 1 name."},
                         "tax_form_type_id": {"type": ["integer", "string"], "description": "1 = 1099-NEC (what "
                                              "D&S vendors use)."},
                         "liability_insurance_name": {"type": "string"},
                         "liability_insurance_policy_number": {"type": "string"},
                         "liability_insurance_expires_date": {"type": "string", "description": "YYYY-MM-DD"},
                         "workers_comp_insurance_name": {"type": "string"},
                         "workers_comp_insurance_policy_number": {"type": "string"},
                         "workers_comp_insurance_expires_date": {"type": "string", "description": "YYYY-MM-DD"},
                         "is_insurance_required_for_payment": {"type": "boolean"},
                         "hold_payments": {"type": "boolean"},
                         "payout_type_id": {"type": ["integer", "string"], "description": "1 Other or 2 Check "
                                            "(default)."},
                         "vendor_trade_ids": {"type": "array", "items": {"type": ["integer", "string"]}},
                         "attachment_file_ids": {"type": "array", "items": {"type": ["integer", "string"]},
                                                 "description": "Ids of files already in Rentvine."},
                         "allow_duplicate": {"type": "boolean"}, "dry_run": {"type": "boolean"}}}},
    {"name": "rentvine_add_vendor_trades",
     "description": "Add maintenance categories (trades) to an existing vendor, e.g. 24 Parking Lots/Driveways, 26 "
                    "Plumbing (ids from the Rentvine connector's list_vendor_trades). Skips trades it already has and "
                    "reads the vendor back. Never removes a trade.",
     "inputSchema": {"type": "object", "required": ["contact_id", "vendor_trade_ids"],
                     "properties": {"contact_id": {"type": ["integer", "string"]},
                                    "vendor_trade_ids": {"type": "array", "minItems": 1,
                                                         "items": {"type": ["integer", "string"]}}}}},
    {"name": "rentvine_get_vendor",
     "description": "One vendor with its trades, insurance, payout type, whether a tax id is on file (never the id "
                    "itself), and still_missing: what the profile lacks (tax id, COI, direct deposit, trade).",
     "inputSchema": {"type": "object", "required": ["contact_id"],
                     "properties": {"contact_id": {"type": ["integer", "string"]}}}},
]
NAMES = {t["name"] for t in TOOLS}


def call(name, a):
    if name == "rentvine_create_vendor":
        return create_vendor(a)
    if name == "rentvine_add_vendor_trades":
        trades, unsaved = add_trades(a.get("contact_id"), a.get("vendor_trade_ids"))
        out = {"contact_id": int(_id(a.get("contact_id"), "contact_id")), "trades": trades,
               "url": vendor_url(a.get("contact_id"))}
        if unsaved:
            out["trades_not_saved"] = unsaved
        return out
    if name == "rentvine_get_vendor":
        c, trades = get_vendor(a.get("contact_id"))
        if not c.get("contactID"):
            raise ValueError("No vendor with contact id %s" % a.get("contact_id"))
        return {**_brief(c, trades), "still_missing": missing_items(c, trades)}
    raise ValueError("Unknown tool: %s" % name)
