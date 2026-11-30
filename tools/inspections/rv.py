"""Rentvine calls for the inspection automation: find the RentCheck report PDFs, read who each copy is
shared with, and change that sharing.

Reads use the documented API (GET /files, GET /files/{id}?includes=fileAttachments), with the same key
as the other tools (tools/renewals/rentvine.py).

Changing an attachment's portal sharing isn't in Rentvine's public API reference yet, so the write goes
to the endpoint Rentvine's own app uses. That endpoint is set in the dashboard (or RENTVINE_SHARE_PATH,
e.g. "POST /files/attachments/{id}") once confirmed on a test file; until then, sharing runs in preview
and writes nothing.
"""
import os, json, base64, time
import urllib.request, urllib.parse, urllib.error
from ..renewals import rentvine as base
from . import store, rules

configured = base.configured


_last_call = [0.0]


def _send(method, path, body):
    """One write, paced with the reads and retried with backoff when Rentvine answers 429 (too many requests)."""
    for attempt in range(6):
        wait = 0.3 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        status, resp = _send_once(method, path, body)
        if status != 429 or attempt == 5:
            return status, resp
        time.sleep(min(60, 3 * (2 ** attempt)))


def _send_once(method, path, body):
    if not configured():
        raise RuntimeError("Rentvine isn't connected.")
    url = "https://%s.rentvine.com/api/manager%s" % (base.ACCOUNT, path)
    auth = base64.b64encode(("%s:%s" % (base.KEY, base.SECRET)).encode()).decode()
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method=method,
                                 headers={"Authorization": "Basic " + auth, "Accept": "application/json",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode()[:300]
        except Exception:
            msg = ""
        return e.code, msg
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Rentvine: %s" % e.reason)


def _get(path, params=None):
    """base._get with pacing (about 4 calls a second) and backoff when Rentvine answers 429."""
    for attempt in range(6):
        wait = 0.25 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        try:
            return base._get(path, params)
        except RuntimeError as e:
            if "429" in str(e) and attempt < 5:
                time.sleep(min(60, 3 * (2 ** attempt)))
                continue
            raise


def _items(payload):
    return base._records(payload)


def _unwrap(item, key):
    return item.get(key) if isinstance(item, dict) and isinstance(item.get(key), dict) else item


# ---------- reads ----------
def inspection_files(limit=5000, since=None):
    """Every RentCheck report PDF in Rentvine, newest first: [{file_id, title, created, parsed}].

    `since` (UTC 'YYYY-MM-DD HH:MM:SS') stops at files created before it, for the hourly run.
    """
    out = []
    page = 1
    while len(out) < limit and page <= 20:
        data = _get("/files", {"search": " inspection-", "page": page, "pageSize": 500})
        items = _items(data)
        if not items:
            break
        stop = False
        for it in items:
            f = _unwrap(it, "file") or {}
            created = str(f.get("dateTimeCreated") or "")
            if since and created and created < since:
                stop = True
                break
            parsed = rules.parse_title(f.get("title"))
            if parsed:
                out.append({"file_id": str(f.get("fileID")), "title": f.get("title"), "created": created,
                            "parsed": parsed})
        if stop or len(items) < 500:
            break
        page += 1
    return out


def attachments(file_id):
    """Every record a file is attached to, with its current sharing."""
    d = _get("/files/%s" % int(file_id), {"includes": "fileAttachments"})
    lst = []
    if isinstance(d, dict):
        lst = d.get("fileAttachments") or (d.get("file") or {}).get("fileAttachments") or []
    out = []
    for a in lst if isinstance(lst, list) else []:
        a = _unwrap(a, "fileAttachment") or {}
        if not a.get("fileAttachmentID"):
            continue
        out.append({"attachment_id": str(a["fileAttachmentID"]), "file_id": str(file_id),
                    "object_type_id": int(a.get("objectTypeID") or 0), "object_id": str(a.get("objectID") or ""),
                    "owner": str(a.get("isSharedWithOwner")) == "1",
                    "tenant": str(a.get("isSharedWithTenant")) == "1"})
    return out


def probe(path, params=None):
    """Field names and a short sample of a read-only Rentvine GET, for setup checks."""
    if not path.startswith("/") or ".." in path:
        raise ValueError("path must start with /")
    d = _get(path, params or None)
    return _shape(d)


def _shape(v, depth=0):
    if depth > 3:
        return type(v).__name__
    if isinstance(v, dict):
        return {k: _shape(x, depth + 1) for k, x in list(v.items())[:60]}
    if isinstance(v, list):
        return [_shape(v[0], depth + 1)] if v else []
    s = "" if v is None else str(v)
    return s[:40]


# ---------- writes ----------
CANDIDATE_PATHS = ("POST /files/attachments/{id}", "PUT /files/attachments/{id}",
                   "POST /file-attachments/{id}", "POST /attachments/{id}")


def share_path():
    return (os.getenv("RENTVINE_SHARE_PATH") or store.get("share_path") or "").strip()


def set_sharing(attachment_id, owner, tenant, path=None):
    """Set owner/tenant portal sharing on one attachment. Never sends Rentvine's notification email.
    Paced like the reads, and retried with backoff when Rentvine answers 429."""
    spec = path or share_path()
    if not spec:
        raise RuntimeError("The Rentvine sharing endpoint isn't confirmed yet, so sharing is preview-only.")
    method, tmpl = spec.split(" ", 1)
    body = {"isSharedWithOwner": "1" if owner else "0", "isSharedWithTenant": "1" if tenant else "0"}
    for attempt in range(6):
        wait = 0.25 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        code, resp = _send(method.upper(), tmpl.replace("{id}", str(int(attachment_id))), body)
        if code == 429 and attempt < 5:
            time.sleep(min(60, 3 * (2 ** attempt)))
            continue
        if code >= 300:
            raise RuntimeError("Rentvine answered %s: %s" % (code, str(resp)[:200]))
        return resp


def verify(attachment_id, file_id, owner, tenant):
    """Re-read the attachment and confirm the change stuck."""
    for a in attachments(file_id):
        if a["attachment_id"] == str(attachment_id):
            return a["owner"] == bool(owner) and a["tenant"] == bool(tenant)
    return False
