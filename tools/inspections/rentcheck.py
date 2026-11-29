"""RentCheck REST API client (https://prod-public-api.getrentcheck.com).

Auth: the App ID and App Secret from RentCheck > Settings > Integrations > RentCheck REST API, sent as
the x-app-id / x-app-secret headers (RENTCHECK_APP_ID, RENTCHECK_APP_SECRET). RentCheck's spec also lists
a bearer token; if the account needs one, set RENTCHECK_TOKEN and it's sent as Authorization: Bearer.

Endpoints used:
  GET /v3/inspections                       list, with filters[...] bracket params
  GET /v1/inspections/{id}                  one inspection
  GET /v2/inspections/{id}/features         every item: rating (Good/Fair/Poor), notes, questions,
                                            responses, maintenance_flags, media (cursor paged)
Response envelopes vary by endpoint, so parsing is tolerant; /inspections/api/rentcheck/probe shows the
field names on the live account.
"""
import os, json, time
import urllib.request, urllib.parse, urllib.error

BASE = os.getenv("RENTCHECK_BASE", "https://prod-public-api.getrentcheck.com").rstrip("/")
APP_ID = os.getenv("RENTCHECK_APP_ID", "").strip()
APP_SECRET = os.getenv("RENTCHECK_APP_SECRET", "").strip()
TOKEN = os.getenv("RENTCHECK_TOKEN", "").strip()
APP_URL = os.getenv("RENTCHECK_APP_URL", "https://app.getrentcheck.com").rstrip("/")


def configured():
    return bool(APP_ID and APP_SECRET)


def _headers():
    h = {"x-app-id": APP_ID, "x-app-secret": APP_SECRET, "Accept": "application/json"}
    if TOKEN:
        h["Authorization"] = "Bearer " + TOKEN
    return h


def get(path, params=None, retries=2):
    if not configured():
        raise RuntimeError("RentCheck isn't connected (set RENTCHECK_APP_ID and RENTCHECK_APP_SECRET).")
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=_headers())
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode()[:300]
            except Exception:
                pass
            if e.code == 429 and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            if e.code in (401, 403):
                raise RuntimeError("RentCheck rejected the credentials (%s): %s" % (e.code, body))
            raise RuntimeError("RentCheck error %s on %s: %s" % (e.code, path, body))
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(3)
                continue
            raise RuntimeError("Couldn't reach RentCheck: %s" % e.reason)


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
    """Every feature (item) of an inspection, following the cursor."""
    out, cursor = [], ""
    for _ in range(40):
        payload = get("/v2/inspections/%s/features" % urllib.parse.quote(str(inspection_id)), {"cursor": cursor})
        rows = _list(payload, "features")
        out.extend(rows)
        d = _data(payload)
        nxt = None
        if isinstance(payload, dict):
            nxt = payload.get("next_cursor") or payload.get("cursor")
        if not nxt and isinstance(d, dict):
            nxt = d.get("next_cursor") or d.get("cursor")
        if not rows or not nxt or nxt == cursor:
            break
        cursor = nxt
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
    city = _pick(insp, "property.city", "unit.city", "city")
    tmpl = _pick(insp, "inspection_template.name", "inspection_template.display_name", "template.name",
                 "inspection_type", "label")
    return {
        "id": str(_pick(insp, "id", "inspection_id") or ""),
        "address": addr if isinstance(addr, str) else json.dumps(addr)[:80],
        "city": city if isinstance(city, str) else "",
        "template": tmpl if isinstance(tmpl, str) else "",
        "status": str(_pick(insp, "inspection_status", "status") or ""),
        "completed": str(_pick(insp, "completed_date", "completed_at") or "")[:10],
        "approved": str(_pick(insp, "approved_date", "approved_at") or "")[:10],
        "url": "%s/inspections/%s" % (APP_URL, _pick(insp, "id", "inspection_id") or ""),
    }


def probe(path, params=None):
    if not path.startswith("/v") or ".." in path:
        raise ValueError("path must look like /v1/... /v2/... or /v3/...")
    from .rv import _shape
    return _shape(get(path, params or None))
