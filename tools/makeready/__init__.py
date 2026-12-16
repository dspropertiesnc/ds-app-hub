"""Make-Ready Inspection: guided walkthrough that produces a Scope of Work.

Every inspection is saved on the server (persistent disk), so anyone in the
office can reopen it, add items as the turn goes on, and regenerate the scope.

Flow: setup (what the property has) -> walk every item (OK / Needs attention /
N/A; flags need a note, quantity and photo; every room needs a wide photo) ->
mark complete (timestamped; locks the original walk) -> Scope of Work by room
or by trade. Items found later go in "Added after original scope" so the
contractor bids them separately. Supplies the inspector installs or uses (detectors,
bulbs, filters, keys...) are logged with counts any time, even after completion, and
emailed to the office so the owner gets billed; they never print on the Scope of Work.
"""
import os, re, uuid, json, tempfile, threading, datetime, gc
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass
from flask import Blueprint, request, jsonify, send_file, render_template, abort
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps
from .. import mailer
from . import checklist as CL
from . import sow
from . import sow_doc

bp = Blueprint("makeready", __name__, url_prefix="/makeready", template_folder="templates")

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.normpath(os.path.join(HERE, "..", "..", "static", "logo.png"))


def _store_dir():
    if os.environ.get("MAKEREADY_DIR"):
        return os.environ["MAKEREADY_DIR"]
    if os.path.isdir("/var/data") and os.access("/var/data", os.W_OK):
        return "/var/data/makeready"
    return os.path.join(tempfile.gettempdir(), "makeready")


STORE = _store_dir()
os.makedirs(STORE, exist_ok=True)
_lock = threading.Lock()

META = {"name": "Make-Ready Inspection",
        "desc": "Walk the unit item by item to the D&S Turn Standard and get a Scope of Work for bidding.",
        "url": "/makeready/", "group": "Maintenance & Turns", "icon": "\U0001F4CB", "ready": True}

HEX = "0123456789abcdef"


def _safe_id(s):
    s = (s or "").lower()
    return s if s and all(c in HEX for c in s) and len(s) <= 40 else None


def _jdir(job):
    d = os.path.join(STORE, job)
    os.makedirs(os.path.join(d, "photos"), exist_ok=True)
    return d


def _pdir(job):
    return os.path.join(_jdir(job), "photos")


def _read_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return default


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def _load(job):
    return _read_json(os.path.join(STORE, job, "state.json"), None)


def _photo_meta(job):
    return _read_json(os.path.join(STORE, job, "photos.json"), {})


# --------------------------------------------------------------------------
# Pages / checklist
# --------------------------------------------------------------------------
@bp.route("/")
def index():
    return render_template("makeready.html", profile=CL.PROFILE, trades=CL.TRADES, supplies=CL.SUPPLIES)


@bp.route("/sections", methods=["POST"])
def sections():
    data = request.get_json(silent=True) or {}
    prof = data.get("profile") or {}
    secs = CL.build(prof)
    return jsonify({"sections": secs, "total": CL.total_items(secs),
                    "standard": [t for t, _, con in CL.standard_lines(prof) if con]})


# --------------------------------------------------------------------------
# Saved inspections
# --------------------------------------------------------------------------
@bp.route("/api/list")
def api_list():
    out = []
    for job in os.listdir(STORE):
        if not _safe_id(job):
            continue
        st = _load(job)
        if not st or not st.get("started") or st.get("archived"):
            continue
        marks = st.get("marks") or {}
        total = sum(len(s.get("items", [])) for s in st.get("sections") or [])
        done = sum(1 for s in st.get("sections") or [] for i in s.get("items", [])
                   if (marks.get(i["key"]) or {}).get("s") in ("ok", "flag", "na") or sow.covered(i, marks))
        flags = sum(1 for m in marks.values() if (m or {}).get("s") == "flag")
        out.append({"job": job, "address": st.get("address") or "(no address)", "inspector": st.get("inspector") or "",
                    "createdAt": st.get("createdAt"), "updatedAt": st.get("updatedAt"),
                    "completedAt": st.get("completedAt"), "done": done, "total": total, "flags": flags,
                    "added": len(st.get("addenda") or []), "supplies": sum(x["qty"] for x in supplies_live(st)),
                    "created": sow.fmt_date(st.get("createdAt")), "completed": sow.fmt_ts(st.get("completedAt"))})
    out.sort(key=lambda r: r.get("updatedAt") or "", reverse=True)
    return jsonify({"inspections": out[:200]})


@bp.route("/api/load/<job>")
def api_load(job):
    job = _safe_id(job)
    st = _load(job) if job else None
    if not st:
        return jsonify({"error": "Inspection not found."}), 404
    return jsonify({"state": st, "photoMeta": _photo_meta(job)})


LOCKED_KEYS = ("profile", "sections", "marks", "overview", "custom", "address", "inspector")


@bp.route("/api/save", methods=["POST"])
def api_save():
    data = request.get_json(silent=True) or {}
    inc = data.get("state") or {}
    job = _safe_id(inc.get("job"))
    if not job:
        return jsonify({"error": "bad job"}), 400
    with _lock:
        cur = _load(job) or {}
        st = dict(inc)
        now = sow.now_iso()
        st["createdAt"] = cur.get("createdAt") or now
        st["updatedAt"] = now
        # Completion is stamped by the server only (complete / reopen endpoints).
        st["completedAt"] = cur.get("completedAt")
        st["completedBy"] = cur.get("completedBy")
        st["history"] = cur.get("history") or []
        st["done"] = cur.get("done") or {}           # check-offs change only through /api/check
        st["archived"] = cur.get("archived") or False  # only /api/archive changes this
        st["suppliesEmailedAt"] = cur.get("suppliesEmailedAt")  # only /supplies/email changes this
        if cur.get("completedAt"):
            for k in LOCKED_KEYS:          # the original walk is locked once complete
                if k in cur:
                    st[k] = cur[k]
        # Added items: union by id so two people adding at once don't erase each other.
        # The server stamps when each was added and keeps the first stamp. Removal = deleted flag.
        prev = {a.get("id"): a for a in cur.get("addenda") or [] if isinstance(a, dict)}
        incoming = {a.get("id"): a for a in st.get("addenda") or [] if isinstance(a, dict) and a.get("id")}
        adds = []
        for aid in list(prev) + [k for k in incoming if k not in prev]:
            a = dict(incoming.get(aid) or prev[aid])
            if (prev.get(aid) or {}).get("deleted"):
                a["deleted"] = True
            a["addedAt"] = (prev.get(aid) or {}).get("addedAt") or now
            adds.append(a)
        st["addenda"] = adds
        st["supplies"] = _merge_supplies(cur.get("supplies"), st.get("supplies"), now)
        st.pop("photoMeta", None)
        _jdir(job)
        _write_json(os.path.join(STORE, job, "state.json"), st)
    return jsonify({"ok": True, "createdAt": st["createdAt"], "completedAt": st.get("completedAt"),
                    "addenda": adds, "supplies": st["supplies"]})


def _merge_supplies(prev_list, incoming_list, now):
    """Supplies used (billed to the owner). Union by id like added items, so two phones logging at once don't
    erase each other; the latest edit of a line wins, the server keeps the first logged time, and a
    removed line stays removed. Not locked by completion: supplies get logged during the turn too."""
    prev = {}
    for x in prev_list or []:
        if isinstance(x, dict) and x.get("id"):
            prev[x["id"]] = x
    incoming = {}
    for x in incoming_list or []:
        c = CL.clean_supply(x)
        if c:
            incoming[c["id"]] = c
    out = []
    for sid in list(prev) + [k for k in incoming if k not in prev]:
        x = dict(incoming.get(sid) or prev[sid])
        old = prev.get(sid) or {}
        if old.get("deleted"):
            x["deleted"] = True
        x["at"] = old.get("at") or now
        if old.get("by") and not x.get("by"):
            x["by"] = old["by"]
        out.append(x)
    return out[:300]


def supplies_live(st):
    return [x for x in st.get("supplies") or [] if isinstance(x, dict) and not x.get("deleted")]


@bp.route("/api/archive", methods=["POST"])
def api_archive():
    """Hide an inspection from the saved list. Nothing is deleted (archived=false restores it)."""
    data = request.get_json(silent=True) or {}
    job = _safe_id(data.get("job"))
    with _lock:
        st = _load(job) if job else None
        if not st:
            return jsonify({"error": "not found"}), 404
        st["archived"] = bool(data.get("archived", True))
        st.setdefault("history", []).append({"at": sow.now_iso(), "event": "archived" if st["archived"] else "restored",
                                             "by": (data.get("by") or "")[:60]})
        _write_json(os.path.join(STORE, job, "state.json"), st)
    return jsonify({"ok": True, "archived": st["archived"]})


@bp.route("/api/lines/<job>")
def api_lines(job):
    job = _safe_id(job)
    st = _load(job) if job else None
    if not st:
        return jsonify({"error": "not found"}), 404
    ls = sow.checklist_lines(st)
    return jsonify({"lines": ls, "done": sum(1 for l in ls if l["done"]), "total": len(ls)})


@bp.route("/api/check", methods=["POST"])
def api_check():
    """Follow-up check-off: one line at a time, so two people can work the list at once."""
    data = request.get_json(silent=True) or {}
    job = _safe_id(data.get("job"))
    lid = str(data.get("line") or "")[:120]
    if not job or not lid:
        return jsonify({"error": "bad request"}), 400
    with _lock:
        st = _load(job)
        if not st:
            return jsonify({"error": "not found"}), 404
        done = st.setdefault("done", {})
        if data.get("done"):
            done[lid] = {"at": sow.now_iso(), "by": (data.get("by") or "")[:60]}
        else:
            done.pop(lid, None)
        _write_json(os.path.join(STORE, job, "state.json"), st)
    d = done.get(lid)
    return jsonify({"ok": True, "done": d, "doneLabel": ("%s%s" % (sow.fmt_ts(d["at"]), (" by " + d["by"]) if d["by"] else "")) if d else ""})


@bp.route("/api/complete", methods=["POST"])
def api_complete():
    data = request.get_json(silent=True) or {}
    job = _safe_id(data.get("job"))
    with _lock:
        st = _load(job) if job else None
        if not st:
            return jsonify({"error": "Save the inspection first."}), 404
        miss = sow.missing(st)
        if miss:
            return jsonify({"error": "Not finished yet.", "missing": miss}), 400
        if not st.get("completedAt"):
            st["completedAt"] = sow.now_iso()
            st["completedBy"] = (data.get("by") or st.get("inspector") or "")[:60]
            st.setdefault("history", []).append({"at": st["completedAt"], "event": "completed", "by": st["completedBy"]})
            _write_json(os.path.join(STORE, job, "state.json"), st)
    return jsonify({"ok": True, "completedAt": st["completedAt"], "completed": sow.fmt_ts(st["completedAt"])})


@bp.route("/api/reopen", methods=["POST"])
def api_reopen():
    data = request.get_json(silent=True) or {}
    job = _safe_id(data.get("job"))
    with _lock:
        st = _load(job) if job else None
        if not st:
            return jsonify({"error": "not found"}), 404
        if st.get("completedAt"):
            st.setdefault("history", []).append({"at": sow.now_iso(), "event": "reopened",
                                                 "by": (data.get("by") or "")[:60],
                                                 "was_completed": st["completedAt"]})
            st["completedAt"] = None
            st["completedBy"] = None
            _write_json(os.path.join(STORE, job, "state.json"), st)
    return jsonify({"ok": True})


# --------------------------------------------------------------------------
# Photos (timestamped)
# --------------------------------------------------------------------------
def _exif_taken(img):
    try:
        ex = img.getexif()
        raw = ex.get_ifd(0x8769).get(36867) or ex.get(306)
        if raw:
            d = datetime.datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
            if sow.TZ:
                d = d.replace(tzinfo=sow.TZ)
            return d.astimezone(datetime.timezone.utc).isoformat(timespec="seconds")
    except Exception:
        pass
    return None


def _resize_save(fileobj, dst, box=1400, q=80):
    with Image.open(fileobj) as src:
        taken = _exif_taken(src)
        if src.format == "JPEG":
            src.draft("RGB", (box * 2, box * 2))
        im = ImageOps.exif_transpose(src)
        im.thumbnail((box, box))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.save(dst, "JPEG", quality=q)
        im.close()
    gc.collect()
    return taken


def _client_taken(ms):
    """file.lastModified from the phone (capture time for camera shots)."""
    try:
        t = datetime.datetime.fromtimestamp(int(ms) / 1000, datetime.timezone.utc)
    except Exception:
        return None
    now = datetime.datetime.now(datetime.timezone.utc)
    if now - datetime.timedelta(days=730) < t < now + datetime.timedelta(minutes=10):
        return t.isoformat(timespec="seconds")
    return None


@bp.route("/upload", methods=["POST"])
def upload():
    job = _safe_id(request.form.get("job"))
    if not job:
        return jsonify({"error": "bad job"}), 400
    f = request.files.get("photo")
    if not f or not f.filename:
        return jsonify({"error": "no file"}), 400
    pid = uuid.uuid4().hex[:12]
    dst = os.path.join(_pdir(job), pid + ".jpg")
    try:
        exif_taken = _resize_save(f.stream, dst)
    except Exception as e:
        return jsonify({"error": "bad image: %s" % e}), 400
    uploaded = sow.now_iso()
    taken = exif_taken or _client_taken(request.form.get("taken")) or uploaded
    with _lock:
        meta = _photo_meta(job)
        meta[pid] = {"taken": taken, "uploaded": uploaded}
        _write_json(os.path.join(STORE, job, "photos.json"), meta)
    return jsonify({"id": pid, "taken": taken, "label": sow.fmt_ts(taken)})


@bp.route("/photo/<job>/<pid>")
def photo(job, pid):
    job = _safe_id(job); pid = _safe_id(pid)
    if not job or not pid:
        abort(404)
    path = os.path.join(STORE, job, "photos", pid + ".jpg")
    if not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype="image/jpeg", max_age=86400)


# --------------------------------------------------------------------------
# Scope of Work
# --------------------------------------------------------------------------
def _doc_name(st, by):
    safe = secure_filename(st.get("address") or "") or "property"
    return "%s Scope of Work%s.docx" % (safe, " by Trade" if by == "trade" else "")


@bp.route("/generate", methods=["POST"])
def generate():
    data = request.get_json(silent=True) or request.form
    job = _safe_id(data.get("job"))
    by = "trade" if data.get("by") == "trade" else "room"
    st = _load(job) if job else None
    if not st:
        return jsonify({"error": "Inspection not found. Save it first."}), 404
    if not st.get("completedAt"):
        return jsonify({"error": "Mark the inspection complete first."}), 400
    doc, n = sow.build_doc(st, _pdir(job), _photo_meta(job), by=by)
    out = os.path.join(_jdir(job), _doc_name(st, by))
    sow_doc.build(doc, out, logo_path=LOGO)
    return jsonify({"job": job, "by": by, "url": "download/%s/%s" % (job, by), **n})


@bp.route("/download/<job>/<by>")
def download(job, by):
    job = _safe_id(job)
    st = _load(job) if job else None
    if not st:
        return "Not found", 404
    by = "trade" if by == "trade" else "room"
    path = os.path.join(STORE, job, _doc_name(st, by))
    if not os.path.exists(path):
        return "Generate the Scope of Work first.", 404
    return send_file(path, as_attachment=True)


def _valid_email(e):
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (e or "").strip()))


EMAIL_TARGETS = {
    "info": ["info@dspropertiesnc.com"],
    "admin": ["admin@dspropertiesnc.com"],
    "john": ["john@dspropertiesnc.com"],
    "alina": ["alina@dspropertiesnc.com"],
}


@bp.route("/email", methods=["POST"])
def email():
    job = _safe_id(request.form.get("job"))
    by = "trade" if request.form.get("by") == "trade" else "room"
    target = request.form.get("target")
    if target == "custom":
        to = (request.form.get("to") or "").strip()
        if not _valid_email(to):
            return jsonify({"error": "Enter a valid email address."}), 400
        recipients = [to]
    else:
        recipients = EMAIL_TARGETS.get(target)
    st = _load(job) if job else None
    if not st or not recipients:
        return jsonify({"error": "Bad request."}), 400
    path = os.path.join(STORE, job, _doc_name(st, by))
    if not os.path.exists(path):
        return jsonify({"error": "Generate the Scope of Work first."}), 404
    address = st.get("address") or "the property"
    body = ("Attached is the Scope of Work for %s, built from a make-ready inspection%s.\n\n"
            "Generated via the Doss & Spaulding tools hub." % (
                address, (" by %s" % st["inspector"]) if st.get("inspector") else ""))
    try:
        mailer.send(recipients, "Scope of Work: %s" % address, body, path,
                    from_addr=os.getenv("PUNCHLIST_FROM") or os.getenv("SMTP_FROM"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"ok": True, "sent_to": recipients})


# --------------------------------------------------------------------------
# Supplies used: email the list to the office so the owner gets billed
# --------------------------------------------------------------------------
def _h(t):
    return (str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def supplies_email(st):
    """(subject, text, html) for the supplies-used list of one inspection."""
    live = supplies_live(st)
    address = st.get("address") or "the property"
    started = sow.fmt_date(st.get("createdAt"))
    who = st.get("inspector") or ""
    total = sum(x["qty"] for x in live)
    subject = "Supplies used: %s (bill to owner)" % address
    head = "Supplies used at %s during the make-ready%s%s. Please bill the owner for these." % (
        address, (" inspection started " + started) if started else "", (" by " + who) if who else "")
    rows = []
    for x in live:
        rows.append((x["qty"], x["name"], x.get("detail") or "",
                     ("%s%s" % (sow.fmt_ts(x.get("at")), (" by " + x["by"]) if x.get("by") else ""))))
    text = head + "\n\n" + "\n".join("%d x %s%s  (logged %s)" % (q, n, (": " + d) if d else "", w) for q, n, d, w in rows)
    text += "\n\n%d item%s in total.\n\nSent from the Make-Ready Inspection on the D&S tools hub." % (total, "" if total == 1 else "s")
    cell = 'style="padding:6px 10px;border-bottom:1px solid #e6e0d6;text-align:left;vertical-align:top"'
    html = ['<p>%s</p><table style="border-collapse:collapse;font-family:Arial,sans-serif;font-size:14px">' % _h(head),
            '<tr><th %s>Qty</th><th %s>Item</th><th %s>Details</th><th %s>Logged</th></tr>' % (cell, cell, cell, cell)]
    for q, n, d, w in rows:
        html.append("<tr><td %s>%d</td><td %s>%s</td><td %s>%s</td><td %s>%s</td></tr>" % (
            cell, q, cell, _h(n), cell, _h(d), cell, _h(w)))
    html.append('</table><p>%d item%s in total.</p><p style="color:#666;font-size:12px">Sent from the Make-Ready '
                'Inspection on the D&amp;S tools hub.</p>' % (total, "" if total == 1 else "s"))
    return subject, text, "".join(html)


@bp.route("/supplies/email", methods=["POST"])
def supplies_email_route():
    data = request.get_json(silent=True) or {}
    job = _safe_id(data.get("job"))
    recipients = EMAIL_TARGETS.get(data.get("target"))
    st = _load(job) if job else None
    if not st or not recipients:
        return jsonify({"error": "Bad request."}), 400
    if not supplies_live(st):
        return jsonify({"error": "No supplies logged yet."}), 400
    subject, text, html = supplies_email(st)
    try:
        mailer.send(recipients, subject, text, html=html,
                    from_addr=os.getenv("PUNCHLIST_FROM") or os.getenv("SMTP_FROM"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    with _lock:
        st = _load(job)
        st.setdefault("history", []).append({"at": sow.now_iso(), "event": "supplies emailed",
                                             "to": recipients, "by": (data.get("by") or "")[:60]})
        st["suppliesEmailedAt"] = sow.now_iso()
        _write_json(os.path.join(STORE, job, "state.json"), st)
    return jsonify({"ok": True, "sent_to": recipients, "emailed": sow.fmt_ts(st["suppliesEmailedAt"])})
