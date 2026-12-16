"""Rentvine writes for the scheduled Claude tasks (bills@, signed@, input@): create and approve bills, upload files.

Uses the documented Rentvine manager API (docs.rentvine.com, version 2026.11.20) with the hub's existing key
(RENTVINE_ACCOUNT / RENTVINE_API_KEY / RENTVINE_API_SECRET, shared with tools/renewals/rentvine.py):
  POST /accounting/bills                    Create Bill (needs the role's Modify Bill permission)
  POST /accounting/bills/{billID}/approve   Approve Bill
  GET  /accounting/bills/{billID}           Get Bill
  POST /files?objectTypeID=&objectID=       Upload (multipart field "file"; needs Upload Files permission)
  POST /accounting/bills/credits            Add Credit (Money Out > Credits; "credit an owner"). Not in the published
                                            docs: it's the call Rentvine's own Add Credit screen makes (captured
                                            Dec 14, 2026, credit 8826). Body {payeeContactID, datePosted, description,
                                            credits: [{ledgerID, chargeAccountID, amount, description, reference}],
                                            attachments: []}; the reply is only {"success": true}, so the new
                                            credit's id is found by listing credits afterwards.
  GET  /accounting/bills/credits[/{id}]     List / get credits (newest first; no server-side search)

Safety nets, because a scheduled task can time out and retry:
  * create_bill takes an idempotency key (the Gmail message id, invoice id ...). A repeat call with the same key
    never makes a second bill: it returns the first one, and only finishes the approve step if that failed.
  * upload_file remembers (object, sha256 of the bytes) and won't attach the same file to the same record twice.
"""
import os, re, json, base64, time, hashlib, secrets, threading, uuid
import urllib.request, urllib.parse, urllib.error

from ..renewals import rentvine as base

OBJECT_TYPES = {"lease": 4, "bill": 5, "property": 6, "unit": 7, "work_order": 16, "inspection": 17,
                "contact": 3, "appliance": 24, "application": 20}
MAX_UPLOAD = 25 * 1024 * 1024
SLOT_MINUTES = 30

_lock = threading.Lock()
_last_call = [0.0]


def configured():
    return base.configured()


# ---------------- small JSON store on the Render disk ----------------
def _db_path():
    if os.getenv("RVAPI_DB"):
        return os.getenv("RVAPI_DB")
    if os.path.isdir("/var/data"):
        return "/var/data/rvapi.json"
    return os.path.join(os.getenv("TMPDIR", "/tmp"), "rvapi.json")


def _load():
    try:
        with open(_db_path()) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("bills", {})
    d.setdefault("uploads", {})
    d.setdefault("slots", {})
    d.setdefault("credits", {})
    return d


def _save(d):
    path = _db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, path)


def _prune(d):
    now = time.time()
    d["slots"] = {k: v for k, v in d["slots"].items() if v.get("expires", 0) > now - 3600}
    if len(d["bills"]) > 3000:
        keep = sorted(d["bills"].items(), key=lambda kv: kv[1].get("at", 0))[-2000:]
        d["bills"] = dict(keep)
    if len(d.get("credits", {})) > 3000:
        keep = sorted(d["credits"].items(), key=lambda kv: kv[1].get("at", 0))[-2000:]
        d["credits"] = dict(keep)
    if len(d["uploads"]) > 6000:
        keep = sorted(d["uploads"].items(), key=lambda kv: kv[1].get("at", 0))[-4000:]
        d["uploads"] = dict(keep)


# ---------------- HTTP ----------------
def _url(path, params=None):
    url = "https://%s.rentvine.com/api/manager%s" % (base.ACCOUNT, path)
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return url


def _auth():
    return "Basic " + base64.b64encode(("%s:%s" % (base.KEY, base.SECRET)).encode()).decode()


class RentvineError(RuntimeError):
    def __init__(self, status, message):
        super().__init__("Rentvine %s: %s" % (status, message))
        self.status = status


def _once(method, path, params=None, body=None, content_type="application/json"):
    data = None
    if body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
    req = urllib.request.Request(_url(path, params), data=data, method=method,
                                 headers={"Authorization": _auth(), "Accept": "application/json",
                                          **({"Content-Type": content_type} if data is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read().decode() or "null"
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode()[:600]
        except Exception:
            msg = ""
        return e.code, msg
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Rentvine: %s" % e.reason)


def request(method, path, params=None, body=None, content_type="application/json"):
    """One call, paced (about 3 a second) and retried with backoff on 429. Raises RentvineError on 4xx/5xx."""
    if not configured():
        raise RuntimeError("Rentvine isn't connected on the hub (RENTVINE_ACCOUNT, RENTVINE_API_KEY, "
                           "RENTVINE_API_SECRET).")
    for attempt in range(6):
        wait = 0.3 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        status, resp = _once(method, path, params, body, content_type)
        if status == 429 and attempt < 5:
            time.sleep(min(60, 3 * (2 ** attempt)))
            continue
        if status >= 400:
            if status in (401,):
                raise RentvineError(status, "the hub's API key was rejected (check the key and secret on Render)")
            if status == 403:
                raise RentvineError(status, "permission denied for the hub's API key role (%s). In Rentvine: "
                                            "Settings > Users, Roles and API > Roles." % (str(resp)[:200]))
            raise RentvineError(status, str(resp)[:600])
        return resp
    raise RentvineError(429, "Rentvine kept answering 429 (too many requests)")


# ---------------- bills ----------------
BILL_FIELDS = {  # tool argument -> Rentvine field
    "payee_contact_id": "payeeContactID", "bill_date": "billDate", "date_due": "dateDue",
    "reference": "reference", "description": "description", "payment_memo": "paymentMemo",
    "work_order_id": "workOrderID", "service_account_number": "serviceAccountNumber",
    "utility_period_start_date": "utilityPeriodStartDate", "utility_period_end_date": "utilityPeriodEndDate",
    "markup_percent": "markupPercent", "discount_percent": "discountPercent", "bill_batch_id": "billBatchID",
}
CHARGE_FIELDS = {
    "ledger_id": "ledgerID", "charge_account_id": "chargeAccountID", "amount": "amount",
    "description": "description", "markup_amount": "markupAmount", "discount_amount": "discountAmount",
    "sales_tax_amount": "salesTaxAmount", "lease_id": "leaseID",
}
LEASE_CHARGE_FIELDS = {"lease_id": "leaseID", "charge_account_id": "chargeAccountID", "amount": "amount",
                       "description": "description"}
BILL_INCLUDES = "contact,charges,workOrder,property,markupBill"


def _money(v):
    try:
        return "%.2f" % round(float(str(v).replace("$", "").replace(",", "")), 2)
    except (TypeError, ValueError):
        raise ValueError("Not a dollar amount: %r" % (v,))


def _date(v, name):
    s = str(v or "").strip()
    try:
        time.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise ValueError("%s must be YYYY-MM-DD (got %r)" % (name, v))
    return s


def build_bill_body(a):
    """Tool arguments -> Rentvine Create Bill body, with the checks Rentvine would otherwise fail on."""
    for req in ("payee_contact_id", "bill_date", "date_due"):
        if a.get(req) in (None, ""):
            raise ValueError("%s is required" % req)
    body = {}
    for k, rv in BILL_FIELDS.items():
        v = a.get(k)
        if v in (None, ""):
            continue
        if k in ("bill_date", "date_due", "utility_period_start_date", "utility_period_end_date"):
            v = _date(v, k)
        body[rv] = v
    charges = a.get("charges") or []
    if not charges:
        raise ValueError("charges needs at least 1 line (ledger_id, charge_account_id, amount)")
    out = []
    for i, c in enumerate(charges, 1):
        for req in ("ledger_id", "charge_account_id", "amount"):
            if c.get(req) in (None, ""):
                raise ValueError("charge line %d: %s is required" % (i, req))
        line = {}
        for k, rv in CHARGE_FIELDS.items():
            v = c.get(k)
            if v in (None, ""):
                continue
            line[rv] = _money(v) if k in ("amount", "markup_amount", "discount_amount", "sales_tax_amount") else v
        out.append(line)
    body["charges"] = out
    lc = []
    for i, c in enumerate(a.get("lease_charges") or [], 1):
        for req in ("lease_id", "charge_account_id", "amount"):
            if c.get(req) in (None, ""):
                raise ValueError("lease charge %d: %s is required" % (i, req))
        lc.append({rv: (_money(c[k]) if k == "amount" else c[k]) for k, rv in LEASE_CHARGE_FIELDS.items()
                   if c.get(k) not in (None, "")})
    if lc:
        body["leaseCharges"] = lc
    return body


def _bill_id(resp):
    if isinstance(resp, dict):
        for key in ("billID", "id"):
            if resp.get(key):
                return int(resp[key])
        for wrap in ("bill", "data"):
            if isinstance(resp.get(wrap), dict):
                got = _bill_id(resp[wrap])
                if got:
                    return got
    return None


def bill_url(bill_id):
    return "https://%s.rentvine.com/accounting/payables/bills/%s" % (base.ACCOUNT or "<account>", bill_id)


def get_bill(bill_id):
    return request("GET", "/accounting/bills/%d" % int(bill_id), {"includes": BILL_INCLUDES})


def approve_bill(bill_id):
    return request("POST", "/accounting/bills/%d/approve" % int(bill_id), {"includes": BILL_INCLUDES})


def create_bill(a):
    """Create one bill (and approve it unless approve is false). Idempotent on a['idempotency_key']."""
    key = str(a.get("idempotency_key") or "").strip()
    if not key:
        raise ValueError("idempotency_key is required (e.g. the Gmail message id or Rentvine invoice id), so a "
                         "retried call can never make a second bill")
    approve = a.get("approve", True) not in (False, "false", "False", 0)
    body = build_bill_body(a)
    with _lock:
        d = _load()
        prior = d["bills"].get(key)
    if prior and prior.get("bill_id"):
        bill_id = prior["bill_id"]
        note = "already created for this idempotency_key; no second bill was made"
        if approve and not prior.get("approved"):
            approve_bill(bill_id)
            with _lock:
                d = _load()
                d["bills"][key]["approved"] = True
                _save(d)
            note += "; approved it now"
        return {"bill_id": bill_id, "url": bill_url(bill_id), "approved": approve or prior.get("approved", False),
                "duplicate_call": True, "note": note, "bill": get_bill(bill_id)}

    resp = request("POST", "/accounting/bills", {"includes": BILL_INCLUDES}, body)
    bill_id = _bill_id(resp)
    if not bill_id:
        raise RuntimeError("Rentvine accepted the bill but returned no billID; check Rentvine before retrying. "
                           "Response: %s" % str(resp)[:400])
    with _lock:
        d = _load()
        _prune(d)
        d["bills"][key] = {"bill_id": bill_id, "approved": False, "at": time.time(),
                           "reference": body.get("reference"), "payee": body.get("payeeContactID")}
        _save(d)
    result = {"bill_id": bill_id, "url": bill_url(bill_id), "approved": False, "duplicate_call": False}
    if approve:
        try:
            resp = approve_bill(bill_id)
            result["approved"] = True
            with _lock:
                d = _load()
                d["bills"][key]["approved"] = True
                _save(d)
        except Exception as e:  # the bill exists; a retry with the same key only approves it
            result["approve_error"] = str(e)
    result["bill"] = resp
    return result


# ---------------- owner credits (Money Out > Credits) ----------------
CREDIT_INCLUDES = "contact,allocations,property,unit,portfolio,ledger"


def credit_url(credit_id):
    return "https://%s.rentvine.com/accounting/payables/credits/%s" % (base.ACCOUNT or "<account>", credit_id)


def _rows(resp):
    rows = resp.get("data") if isinstance(resp, dict) else resp
    return rows if isinstance(rows, list) else []


def _txn(row):
    return (row.get("transaction") if isinstance(row, dict) and isinstance(row.get("transaction"), dict) else row) or {}


def list_credits(page_size=100, page=1):
    """Credits newest first, flattened to the fields a task needs."""
    resp = request("GET", "/accounting/bills/credits", {"pageSize": int(page_size), "page": int(page)})
    out = []
    for row in _rows(resp):
        t = _txn(row)
        prop = row.get("property") if isinstance(row.get("property"), dict) else {}
        out.append({"credit_id": int(t.get("transactionID") or 0), "payee_contact_id": t.get("contactID"),
                    "portfolio_ledger_id": t.get("primaryLedgerID"), "property_id": t.get("propertyID"),
                    "unit_id": t.get("unitID"), "charge_account_id": t.get("chargeAccountID"),
                    "amount": t.get("amount"), "amount_allocated": t.get("amountAllocated"),
                    "date_posted": t.get("datePosted"), "reference": t.get("reference"),
                    "description": t.get("description"), "voided": str(t.get("isVoided") or "0") not in ("0", "", "False"),
                    "property": prop.get("address") or prop.get("name"),
                    "url": credit_url(t.get("transactionID"))})
    return out


def get_credit(credit_id):
    return request("GET", "/accounting/bills/credits/%d" % int(credit_id), {"includes": CREDIT_INCLUDES})


def build_credit_body(a):
    for req in ("payee_contact_id", "date_posted"):
        if a.get(req) in (None, ""):
            raise ValueError("%s is required" % req)
    lines = a.get("credits") or []
    if not lines:
        raise ValueError("credits needs at least 1 line (ledger_id, charge_account_id, amount)")
    out = []
    for i, c in enumerate(lines, 1):
        for req in ("ledger_id", "charge_account_id", "amount"):
            if c.get(req) in (None, ""):
                raise ValueError("credit line %d: %s is required" % (i, req))
        amt = _money(c["amount"])
        if float(amt) <= 0:
            raise ValueError("credit line %d: amount must be positive (a credit is entered as a positive amount)" % i)
        line = {"ledgerID": str(c["ledger_id"]), "chargeAccountID": str(c["charge_account_id"]), "amount": amt,
                "description": (c.get("description") or None), "reference": (c.get("reference") or None)}
        out.append(line)
    return {"payeeContactID": str(a["payee_contact_id"]), "datePosted": _date(a["date_posted"], "date_posted"),
            "description": a.get("description") or None, "credits": out, "attachments": []}


def _same(existing, payee, line, date_posted):
    # Not the ledger: Rentvine stores a credit on the portfolio's ledger (primaryLedgerID) even when it's posted to a
    # unit or property ledger, so the ledger sent and the ledger read back differ (credit 8826: sent 261, reads 10).
    return (not existing["voided"] and str(existing["payee_contact_id"]) == str(payee)
            and str(existing["date_posted"] or "")[:10] == date_posted
            and str(existing["charge_account_id"]) == str(line["chargeAccountID"])
            and _money(existing["amount"] or 0) == line["amount"]
            and (existing["reference"] or "") == (line["reference"] or ""))


def create_credit(a):
    """Add an owner credit (Money Out > Credits). Idempotent on a['idempotency_key'], and also refuses to add a
    line that already exists in Rentvine (same payee, date, account, amount and reference, not voided)."""
    key = str(a.get("idempotency_key") or "").strip()
    if not key:
        raise ValueError("idempotency_key is required (e.g. the Rentvine invoice id or receipt log id), so a "
                         "retried call can never make a second credit")
    body = build_credit_body(a)
    with _lock:
        prior = _load()["credits"].get(key)
    if prior and prior.get("credit_ids"):
        return {"credit_ids": prior["credit_ids"], "urls": [credit_url(i) for i in prior["credit_ids"]],
                "duplicate_call": True, "note": "already created for this idempotency_key; nothing new was added"}
    before = list_credits(100)
    dupes = [e for line in body["credits"] for e in before if _same(e, body["payeeContactID"], line, body["datePosted"])]
    if dupes:
        return {"credit_ids": [e["credit_id"] for e in dupes], "urls": [e["url"] for e in dupes],
                "duplicate_call": True, "existing": dupes,
                "note": "a matching credit is already in Rentvine (same payee, date, account, amount and "
                        "reference); nothing new was added"}
    resp = request("POST", "/accounting/bills/credits", None, body)
    if isinstance(resp, dict) and resp.get("success") is False:
        raise RentvineError(400, str(resp)[:400])
    seen = {e["credit_id"] for e in before}
    after = list_credits(100)
    new = [e for e in after if e["credit_id"] not in seen
           and any(_same(e, body["payeeContactID"], line, body["datePosted"]) for line in body["credits"])]
    ids = [e["credit_id"] for e in new]
    with _lock:
        d = _load()
        _prune(d)
        d["credits"][key] = {"credit_ids": ids, "at": time.time(), "payee": body["payeeContactID"],
                             "amounts": [c["amount"] for c in body["credits"]]}
        _save(d)
    out = {"credit_ids": ids, "urls": [credit_url(i) for i in ids], "duplicate_call": False, "credits": new}
    if len(ids) != len(body["credits"]):
        out["warning"] = ("Rentvine answered success but %d of %d credit lines could be matched in the credit list; "
                          "check Money Out > Credits before retrying (a retry with the same key won't add more)."
                          % (len(ids), len(body["credits"])))
    return out


# ---------------- files ----------------
def _object_type(v):
    if isinstance(v, str) and not v.strip().isdigit():
        t = OBJECT_TYPES.get(v.strip().lower().replace(" ", "_"))
        if not t:
            raise ValueError("Unknown object type %r (use an id or one of %s)" % (v, ", ".join(OBJECT_TYPES)))
        return t
    return int(v)


def _multipart(filename, data, content_type):
    boundary = "----dsrv" + uuid.uuid4().hex
    safe = filename.replace('"', "'").replace("\r", " ").replace("\n", " ")
    head = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
            % (boundary, safe, content_type or "application/octet-stream")).encode()
    tail = ("\r\n--%s--\r\n" % boundary).encode()
    return head + data + tail, "multipart/form-data; boundary=" + boundary


def _guess_type(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
            "heic": "image/heic", "gif": "image/gif", "webp": "image/webp", "csv": "text/csv",
            "txt": "text/plain", "doc": "application/msword",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(ext,
                                                                                        "application/octet-stream")


def upload_file(object_type, object_id, filename, data, content_type=None, force=False):
    """Attach bytes to a Rentvine record. Won't attach the same bytes to the same record twice unless force."""
    if not data:
        raise ValueError("The file is empty")
    if len(data) > MAX_UPLOAD:
        raise ValueError("File is %.1f MB; the limit is %d MB" % (len(data) / 1048576, MAX_UPLOAD // 1048576))
    filename = (filename or "file").strip()[:180]
    ot, oid = _object_type(object_type), int(object_id)
    sha = hashlib.sha256(data).hexdigest()
    ukey = "%d:%d:%s" % (ot, oid, sha)
    with _lock:
        prior = _load()["uploads"].get(ukey)
    if prior and not force:
        return {"already_attached": True, "object_type_id": ot, "object_id": oid, "filename": prior.get("filename"),
                "file_id": prior.get("file_id"), "note": "These exact bytes were already attached to this record "
                                                         "through the hub; nothing was uploaded."}
    body, ctype = _multipart(filename, data, content_type or _guess_type(filename))
    resp = request("POST", "/files", {"objectTypeID": ot, "objectID": oid, "includes": "attachment"}, body, ctype)
    file_id = None
    if isinstance(resp, dict):
        f = resp.get("file") if isinstance(resp.get("file"), dict) else resp
        file_id = f.get("fileID") or f.get("id")
    with _lock:
        d = _load()
        _prune(d)
        d["uploads"][ukey] = {"file_id": file_id, "filename": filename, "at": time.time()}
        _save(d)
    return {"already_attached": False, "object_type_id": ot, "object_id": oid, "filename": filename,
            "bytes": len(data), "sha256": sha, "file_id": file_id, "rentvine": resp}


# ---------------- one-time upload links (big files go straight from the task's shell, not through the chat) ---
def start_upload(object_type, object_id, filename, public_base):
    ot, oid = _object_type(object_type), int(object_id)
    slot = secrets.token_urlsafe(24)
    with _lock:
        d = _load()
        _prune(d)
        d["slots"][slot] = {"object_type_id": ot, "object_id": oid, "filename": (filename or "").strip()[:180],
                            "expires": time.time() + SLOT_MINUTES * 60, "used": False}
        _save(d)
    url = "%s/rentvine/upload/%s" % (public_base.rstrip("/"), slot)
    return {"upload_url": url, "expires_in_minutes": SLOT_MINUTES, "object_type_id": ot, "object_id": oid,
            "how": "From the shell: curl -sS -F \"file=@/path/to/file.pdf\" '%s'  (one use; the response is JSON "
                   "with the Rentvine file id)." % url}


def take_slot(slot, kind="upload"):
    """Mark a slot used and return it, or None if unknown, used, expired or of another kind."""
    with _lock:
        d = _load()
        s = d["slots"].get(slot)
        if not s or s.get("used") or s.get("expires", 0) < time.time() or (s.get("kind") or "upload") != kind:
            return None
        s["used"] = True
        _save(d)
        return dict(s)


# ---------------- one-time download links (a PDF the hub made, e.g. a screening record) ----------------
def _files_dir():
    return os.path.join(os.path.dirname(_db_path()) or ".", "rvapi_files")


def store_download(data, filename, public_base):
    slot = secrets.token_urlsafe(24)
    os.makedirs(_files_dir(), exist_ok=True)
    with open(os.path.join(_files_dir(), slot), "wb") as f:
        f.write(data)
    with _lock:
        d = _load()
        _prune(d)
        d["slots"][slot] = {"kind": "download", "filename": (filename or "file.pdf").strip()[:180],
                            "expires": time.time() + SLOT_MINUTES * 60, "used": False}
        _save(d)
    _sweep_files()
    return "%s/rentvine/download/%s" % (public_base.rstrip("/"), slot)


def _sweep_files():
    """Delete stored download files whose link is gone (used, expired and pruned)."""
    try:
        with _lock:
            live = {k for k, v in _load()["slots"].items() if v.get("kind") == "download" and not v.get("used")
                    and v.get("expires", 0) > time.time()}
        for name in os.listdir(_files_dir()):
            if name not in live:
                os.remove(os.path.join(_files_dir(), name))
    except OSError:
        pass


def take_download(slot):
    """Return (bytes, filename) once, then the link is spent; None if unknown, used or expired."""
    if not re.match(r"^[A-Za-z0-9_\-]{10,64}$", slot or ""):
        return None
    s = take_slot(slot, "download")
    if not s:
        return None
    path = os.path.join(_files_dir(), slot)
    try:
        with open(path, "rb") as f:
            data = f.read()
        os.remove(path)
    except OSError:
        return None
    return data, s.get("filename") or "file.pdf"


def status():
    out = {"configured": configured(), "account": base.ACCOUNT or None, "store": _db_path()}
    if configured():
        try:
            request("GET", "/accounting/bills", {"pageSize": 1})
            out["bills_read"] = "ok"
        except Exception as e:
            out["bills_read"] = str(e)
    return out
