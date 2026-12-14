"""Boom (BoomScreen) partner API, read-only, for the application@ scheduled task.

Docs: docs.boompay.app (Quickstart). Keys come from the Boom Partner Platform (Settings > API) and live only on
Render: BOOM_ACCESS_KEY + BOOM_SECRET_KEY. They're exchanged for an API token at POST /partner/v1/authenticate,
which is cached and refreshed on a 401.

This module only reads. It has no approve / reject / cancel calls on purpose: D&S makes every decision in Boom.
Responses are passed through with identifiers that shouldn't travel (SSN, account and routing numbers) masked.
"""
import os, re, json, time, threading
import urllib.request, urllib.parse, urllib.error

DEFAULT_BASE = "https://api.production.boompay.app/partner/v1"   # sandbox: api.sandbox.boompay.app
_lock = threading.Lock()
_tok = {"value": None, "at": 0.0}
TOKEN_SECONDS = 50 * 60


def _env(*names):
    for n in names:
        v = os.getenv(n, "").strip()
        if v:
            return v
    return ""


def access_key():
    return _env("BOOM_ACCESS_KEY", "BOOM_API_KEY", "BOOM_ACCESS")


def secret_key():
    return _env("BOOM_SECRET_KEY", "BOOM_API_SECRET", "BOOM_SECRET")


def base():
    return (_env("BOOM_API_BASE") or DEFAULT_BASE).rstrip("/")


def configured():
    return bool(access_key() and secret_key())


class BoomError(RuntimeError):
    def __init__(self, status, message):
        super().__init__("Boom %s: %s" % (status, message))
        self.status = status


def _http(method, url, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode() or "null"
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode()[:500]
        except Exception:
            msg = ""
        return e.code, msg
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Boom: %s" % e.reason)


def _find_token(obj):
    if isinstance(obj, dict):
        for k in ("token", "api_token", "access_token", "auth_token", "jwt"):
            if isinstance(obj.get(k), str) and obj[k]:
                return obj[k]
        for k in ("data", "result", "auth"):
            got = _find_token(obj.get(k))
            if got:
                return got
    return None


def _token(force=False):
    if not configured():
        raise RuntimeError("Boom isn't connected on the hub: set BOOM_ACCESS_KEY and BOOM_SECRET_KEY on Render "
                           "(Boom Partner Platform > Settings > API).")
    with _lock:
        if not force and _tok["value"] and time.time() - _tok["at"] < TOKEN_SECONDS:
            return _tok["value"]
        status, resp = _http("POST", base() + "/authenticate",
                             {"access_key": access_key(), "secret_key": secret_key()})
        if status >= 400:
            raise BoomError(status, "the access key / secret was rejected" if status in (401, 403) else str(resp)[:300])
        tok = _find_token(resp)
        if not tok:
            raise BoomError(status, "authenticated but no token in the reply (keys: %s)"
                            % (", ".join(resp.keys()) if isinstance(resp, dict) else type(resp).__name__))
        _tok["value"], _tok["at"] = tok, time.time()
        return tok


def get(path, params=None):
    """GET under /partner/v1. Read-only by construction."""
    path = "/" + str(path or "").lstrip("/")
    if ".." in path or "://" in path or not re.match(r"^/[A-Za-z0-9_/\-]*$", path):
        raise ValueError("Path must be a plain API path like /applications/123")
    url = base() + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}, doseq=True)
    for attempt in range(4):
        status, resp = _http("GET", url, token=_token(force=attempt == 1))
        if status == 401 and attempt == 0:
            continue                      # token expired: re-authenticate once
        if status == 429 and attempt < 3:
            time.sleep(3 * (attempt + 1))
            continue
        if status >= 400:
            raise BoomError(status, str(resp)[:400])
        return redact(compact(resp))
    raise BoomError(429, "Boom kept answering 429 (too many requests)")


# ---------------- masking ----------------
SENSITIVE_KEY = re.compile(r"(ssn|social_?security|tax_?id|tin$|itin|account_?number|routing|card_?number|"
                           r"bank_?account|password|secret|^dob$|birth|id_number|national_identification)", re.I)
# full SSNs, and partly masked ones like ***-**-1234 or XXX-XX-1234 (the last 4 is still an identifier)
SSN_RE = re.compile(r"(?<![\w*])(?:\d{3}|[*Xx]{3})-(?:\d{2}|[*Xx]{2})-\d{4}\b")

# Bulky parts of Boom reports that add nothing to a screening read: month-by-month payment grids,
# bank logos (base64 images) and the criminal report's 4 duplicate copies of the same results.
# Dropped before the 60k-character tool limit so the parts that matter are never cut off.
NOISE_KEYS = {"payment_history", "logo", "grouped_results", "combined_results", "combined_summary",
              "combined_grouped_results", "primary_color"}


def compact(obj):
    if isinstance(obj, dict):
        return {k: compact(v) for k, v in obj.items() if k not in NOISE_KEYS}
    if isinstance(obj, list):
        return [compact(v) for v in obj]
    return obj


def redact(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if SENSITIVE_KEY.search(str(k)) and v not in (None, "", [], {}):
                out[k] = "[masked]"
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return SSN_RE.sub("[masked SSN]", obj)
    return obj


# ---------------- convenience reads ----------------
def list_applications(page=1, per_page=20, **filters):
    params = {"page": page or 1, "per_page": min(int(per_page or 20), 100)}
    params.update({k: v for k, v in filters.items() if v not in (None, "")})
    return get("/applications", params)


def _id(v):
    s = str(v or "").strip()
    if not re.match(r"^[A-Za-z0-9_\-]{1,64}$", s):
        raise ValueError("Bad id: %r" % (v,))
    return s


def get_application(application_id):
    return get("/applications/%s" % _id(application_id))


def get_verification(application_id, applicant_id, verification_id):
    return get("/applications/%s/applicants/%s/verifications/%s"
               % (_id(application_id), _id(applicant_id), _id(verification_id)))


def status():
    out = {"configured": configured(), "base": base(),
           "access_key_set": bool(access_key()), "secret_key_set": bool(secret_key())}
    if configured():
        try:
            _token(force=True)
            out["auth"] = "ok"
            try:
                apps = list_applications(1, 1)
                out["applications_read"] = "ok"
                if isinstance(apps, dict):
                    out["response_keys"] = list(apps.keys())[:12]
            except Exception as e:
                out["applications_read"] = str(e)
        except Exception as e:
            out["auth"] = str(e)
    return out
