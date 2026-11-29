"""RentCheck REST API client (https://prod-public-api.getrentcheck.com).

Auth (per RentCheck's "Using AI coding assistants with the RentCheck API" help article):
  - x-app-id / x-app-secret headers on every call: the App ID and Secret from RentCheck > Settings >
    Integrations > RentCheck REST API (RENTCHECK_APP_ID, RENTCHECK_APP_SECRET).
  - plus a bearer token for a RentCheck user: POST /v1/oAuth2/emailPasswordAuth {email, password} returns
    {data: {access_token, refresh_token}}; refresh with POST /v1/oAuth2/refreshToken {refresh_token}.
    The login is RENTCHECK_EMAIL / RENTCHECK_PASSWORD. Tokens live in memory only and refresh on expiry or 401.
  - RENTCHECK_TOKEN (a fixed bearer token) is still honored if set.

Endpoints used:
  GET /v3/inspections                       list, with filters[...] bracket params
  GET /v1/inspections/{id}                  one inspection
  GET /v2/inspections/{id}/features         every item: rating (Good/Fair/Poor), notes, questions,
                                            responses, maintenance_flags, media (cursor paged)
Response envelopes vary by endpoint, so parsing is tolerant; /inspections/api/rentcheck/probe shows the
field names on the live account.
"""
import os, json, time, base64, threading
import urllib.request, urllib.parse, urllib.error

BASE = os.getenv("RENTCHECK_BASE", "https://prod-public-api.getrentcheck.com").rstrip("/")
APP_ID = os.getenv("RENTCHECK_APP_ID", "").strip()
APP_SECRET = os.getenv("RENTCHECK_APP_SECRET", "").strip()
TOKEN = os.getenv("RENTCHECK_TOKEN", "").strip()
EMAIL = os.getenv("RENTCHECK_EMAIL", "").strip()
PASSWORD = os.getenv("RENTCHECK_PASSWORD", "")
APP_URL = os.getenv("RENTCHECK_APP_URL", "https://app.getrentcheck.com").rstrip("/")

_tok = {"access": "", "refresh": "", "exp": 0}
_tok_lock = threading.Lock()


def configured():
    return bool(APP_ID and APP_SECRET and (TOKEN or (EMAIL and PASSWORD)))


def missing():
    """What's still needed to connect, in plain words ('' when connected)."""
    need = [n for n, v in (("RENTCHECK_APP_ID", APP_ID), ("RENTCHECK_APP_SECRET", APP_SECRET)) if not v]
    if not TOKEN and not (EMAIL and PASSWORD):
        need += ["RENTCHECK_EMAIL", "RENTCHECK_PASSWORD"]
    return ", ".join(need)


def _jwt_exp(token):
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return int(json.loads(base64.urlsafe_b64decode(part)).get("exp") or 0)
    except Exception:
        return 0


def _raw(method, path, body=None, params=None, bearer=None, timeout=45):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    h = {"x-app-id": APP_ID, "x-app-secret": APP_SECRET, "Accept": "application/json"}
    if bearer:
        h["Authorization"] = "Bearer " + bearer
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "null")


def _store_tokens(payload):
    d = _data(payload) or {}
    access = d.get("access_token") or d.get("accessToken") or ""
    if not access:
        raise RuntimeError("RentCheck sign-in didn't return a token.")
    _tok.update(access=access, refresh=d.get("refresh_token") or d.get("refreshToken") or _tok["refresh"],
                exp=_jwt_exp(access) or int(time.time()) + 1800)


def _login():
    try:
        _store_tokens(_raw("POST", "/v1/oAuth2/emailPasswordAuth", {"email": EMAIL, "password": PASSWORD}))
    except urllib.error.HTTPError as e:
        raise RuntimeError("RentCheck sign-in failed (%s). Check RENTCHECK_EMAIL / RENTCHECK_PASSWORD." % e.code)


def _bearer(force=False):
    if TOKEN:
        return TOKEN
    with _tok_lock:
        if not force and _tok["access"] and _tok["exp"] - time.time() > 120:
            return _tok["access"]
        if _tok["refresh"] and not force:
            try:
                _store_tokens(_raw("POST", "/v1/oAuth2/refreshToken", {"refresh_token": _tok["refresh"]}))
                return _tok["access"]
            except Exception:
                pass
        _login()
        return _tok["access"]


def request(method, path, body=None, params=None, retries=2):
    if not configured():
        raise RuntimeError("RentCheck isn't connected yet (missing %s)." % missing())
    relogged = False
    for attempt in range(retries + 1):
        try:
            return _raw(method, path, body, params, bearer=_bearer())
        except urllib.error.HTTPError as e:
            msg = ""
            try:
                msg = e.read().decode()[:300]
            except Exception:
                pass
            if e.code == 401 and not relogged and not TOKEN:
                relogged = True
                _bearer(force=True)
                continue
            if e.code == 429 and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            if e.code in (401, 403):
                raise RuntimeError("RentCheck refused access (%s): %s" % (e.code, msg))
            raise RuntimeError("RentCheck error %s on %s: %s" % (e.code, path, msg))
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(3)
                continue
            raise RuntimeError("Couldn't reach RentCheck: %s" % e.reason)
    raise RuntimeError("RentCheck didn't answer after retries.")


def get(path, params=None, retries=2):
    return request("GET", path, params=params, retries=retries)


def _data(payload):
    """Unwrap {status, data} / {data: {...}} envelopes."""
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


def _list(payload, *keys):
    d = _data(payload)
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        for k in keys + ("results", "items", "inspections", "features", "data"):
            if isinstance(d.get(k), list):
                return d[k]
    return []


# ---------- inspections ----------
def list_inspections(statuses=("Completed", "Approved"), completed_from=None, completed_to=None,
                     template=None, search=None, has_flags=None, page_size=50, max_pages=20):
    """Newest-completed first."""
    params = {"page_size": page_size, "sort_by": "completed_date", "sort_type": "desc"}
    if statuses:
        params["filters[inspection_status][value]"] = "|".join(statuses)
        params["filters[inspection_status][condition]"] = "any_of"
    if completed_from or completed_to:
        params["filters[completed_date][start_date]"] = completed_from or "2000-01-01"
        params["filters[completed_date][end_date]"] = completed_to or "2100-01-01"
    if template:
        params["filters[inspection_template][value]"] = template
        params["filters[inspection_template][condition]"] = "any_of"
    if search:
        params["filters[search]"] = search
    if has_flags is not None:
        params["filters[has_flags]"] = "true" if has_flags else "false"
    out = []
    for page in range(max_pages):
        params["page_number"] = page
        rows = _list(get("/v3/inspections", params), "inspections")
        out.extend(rows)
        if len(rows) < page_size:
            break
    return out


def get_inspection(inspection_id):
    return _data(get("/v1/inspections/%s" % urllib.parse.quote(str(inspection_id))))


def features(inspection_id):
    """Every feature (item) of an inspection. Pages are ~5 MB; the next page's cursor is the last feature's id,
    and the response's total_results says when we have them all."""
    out, cursor = [], ""
    for _ in range(40):
        payload = get("/v2/inspections/%s/features" % urllib.parse.quote(str(inspection_id)), {"cursor": cursor})
        rows = _list(payload, "features")
        out.extend(rows)
        try:
            total = int((payload or {}).get("total_results") or 0)
        except (TypeError, ValueError, AttributeError):
            total = 0
        last_id = rows[-1].get("id") if rows and isinstance(rows[-1], dict) else None
        if not rows or not last_id or last_id == cursor or (total and len(out) >= total) or not total:
            break
        cursor = last_id
    return out


# ---------- field helpers (tolerant of v1/v3 shapes) ----------
def _pick(obj, *keys):
    for k in keys:
        cur = obj
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, "", [], {}):
            return cur
    return None


def summary(insp):
    """The handful of fields the automation needs from an inspection record."""
    if not isinstance(insp, dict):
        return {}
    addr = _pick(insp, "property.address", "property.full_address", "unit.address", "address",
                 "property_address", "label")
    unit_line = _pick(insp, "property.address_2", "unit.address_2")
    city = _pick(insp, "property.city", "unit.city", "city")
    tmpl = _pick(insp, "inspection_template.name", "inspection_template.display_name", "template.name",
                 "inspection_type", "label")
    return {
        "id": str(_pick(insp, "id", "inspection_id") or ""),
        "address": addr if isinstance(addr, str) else json.dumps(addr)[:80],
        "unit": unit_line if isinstance(unit_line, str) else "",
        "city": city if isinstance(city, str) else "",
        "template": tmpl if isinstance(tmpl, str) else "",
        "status": str(_pick(insp, "inspection_status", "status") or ""),
        "completed": str(_pick(insp, "completed_date", "completed_at") or "")[:10],
        "approved": str(_pick(insp, "approved_date", "approved_at") or "")[:10],
        "url": "%s/inspections/%s" % (APP_URL, _pick(insp, "id", "inspection_id") or ""),
    }


def probe(path, params=None, raw=False):
    if not path.startswith("/v") or ".." in path:
        raise ValueError("path must look like /v1/... /v2/... or /v3/...")
    data = get(path, params or None)
    if raw:
        return data
    from .rv import _shape
    return _shape(data)
