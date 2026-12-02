import os, re, uuid, shutil, tempfile, json, smtplib, ssl, time, gc
from email.message import EmailMessage
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass
from flask import Blueprint, request, jsonify, send_file, render_template, abort
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps
from .. import mailer
from . import structuring
from . import builder as B

bp = Blueprint("punchlist", __name__, url_prefix="/punchlist", template_folder="templates")

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.normpath(os.path.join(HERE, "..", "..", "static", "logo.png"))
def _jobs_dir():
    """Photos live on the persistent disk when there is one, so a restart or redeploy mid-turn
    doesn't wipe them. Falls back to the temp dir locally."""
    if os.environ.get("PUNCHLIST_TMP"):
        return os.environ["PUNCHLIST_TMP"]
    if os.path.isdir("/var/data") and os.access("/var/data", os.W_OK):
        return "/var/data/punchlist_jobs"
    return os.path.join(tempfile.gettempdir(), "punchlist_jobs")

JOBS = _jobs_dir()
os.makedirs(JOBS, exist_ok=True)
KEEP_DAYS = 14   # old jobs are deleted so the shared 1 GB disk doesn't fill


def _cleanup_old_jobs():
    cutoff = time.time() - KEEP_DAYS * 86400
    try:
        for name in os.listdir(JOBS):
            p = os.path.join(JOBS, name)
            if os.path.isdir(p) and os.path.getmtime(p) < cutoff:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass

META = {"name": "Unit Turn Punchlist", "desc": "Turn a rough checklist + photos into a formatted punchlist (Word).",
        "url": "/punchlist/", "group": "Maintenance & Turns", "icon": "\U0001F9F0", "ready": True}

HEX = "0123456789abcdef"
def _safe_id(s):
    s = (s or "").lower()
    return s if s and all(c in HEX for c in s) and len(s) <= 40 else None

def _kind_dir(job, kind):
    kind = "checklist" if kind == "checklist" else "property"
    d = os.path.join(JOBS, job, kind); os.makedirs(d, exist_ok=True); return d

def _resize_save(fileobj, dst, box=1400, q=82):
    with Image.open(fileobj) as src:
        if src.format == "JPEG":
            src.draft("RGB", (box * 2, box * 2))   # decode a big JPEG at reduced size: far less memory
        im = ImageOps.exif_transpose(src)
        im.thumbnail((box, box))
        if im.mode in ("RGBA", "P", "LA", "I;16"): im = im.convert("RGB")
        im.save(dst, "JPEG", quality=q)
        im.close()
    gc.collect()

@bp.route("/")
def index():
    return render_template("punchlist.html")

@bp.route("/upload", methods=["POST"])
def upload():
    job = _safe_id(request.form.get("job"))
    kind = request.form.get("kind", "property")
    if not job: return jsonify({"error": "bad job"}), 400
    f = request.files.get("photo")
    if not f or not f.filename: return jsonify({"error": "no file"}), 400
    pid = uuid.uuid4().hex[:12]
    if pid.startswith("0"):              # ~1 in 16 uploads: prune jobs older than KEEP_DAYS
        _cleanup_old_jobs()
    dst = os.path.join(_kind_dir(job, kind), pid + ".jpg")
    try: _resize_save(f.stream, dst)
    except Exception as e: return jsonify({"error": "bad image: %s" % e}), 400
    return jsonify({"id": pid})

@bp.route("/photo/<job>/<kind>/<pid>")
def photo(job, kind, pid):
    job = _safe_id(job); pid = _safe_id(pid)
    if not job or not pid: abort(404)
    path = os.path.join(_kind_dir(job, kind), pid + ".jpg")
    if not os.path.exists(path): abort(404)
    return send_file(path, mimetype="image/jpeg")

@bp.route("/generate", methods=["POST"])
def generate():
    job = _safe_id(request.form.get("job"))
    if not job: return jsonify({"error": "bad job"}), 400
    address = (request.form.get("address") or "Property").strip()[:75]
    access = (request.form.get("access") or "").strip()[:100]
    checklist = (request.form.get("checklist") or "").strip()
    try:
        manifest = json.loads(request.form.get("manifest") or "{}")
    except Exception:
        manifest = {}
    prop = manifest.get("property", [])          # [{id, tag}]
    cl = manifest.get("checklist", [])           # [id]
    if not checklist and not cl:
        return jsonify({"error": "Type a checklist or add a photo of one."}), 400
    pdir = _kind_dir(job, "property"); cdir = _kind_dir(job, "checklist")
    interior, exterior, missing = [], [], 0
    for it in prop:
        pid = _safe_id(it.get("id")); tag = it.get("tag")
        if not pid: continue
        fn = pid + ".jpg"
        if not os.path.exists(os.path.join(pdir, fn)):
            missing += 1; continue
        (exterior if tag == "exterior" else interior).append(fn)
    checklist_images = []
    for cid in cl:
        cid = _safe_id(cid)
        if not cid: continue
        p = os.path.join(cdir, cid + ".jpg")
        if os.path.exists(p): checklist_images.append(p)
    spec, mode = structuring.make_spec(address, checklist, interior, exterior, checklist_images=checklist_images)
    if access: spec["access"] = access
    safe = secure_filename(address) or "punchlist"
    jd = os.path.join(JOBS, job)
    docx_path = os.path.join(jd, f"{safe} Punchlist.docx")
    B.build(spec, docx_path, photo_dir=pdir, logo_path=LOGO)
    try:
        with open(os.path.join(jd, "meta.json"), "w") as mfh:
            json.dump({"address": address}, mfh)
    except Exception:
        pass
    return jsonify({"job": job, "mode": mode, "docx": True, "pdf": False,
                    "photos_used": len(interior) + len(exterior), "photos_missing": missing,
                    "sections": [{"name": s["name"],
                                  "subs": [{"name": ss["name"], "count": len(ss.get("items", []))} for ss in s.get("subsections", [])],
                                  "photos": len(s.get("photos", []))} for s in spec["sections"]]})

def _valid_email(e):
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (e or "").strip()))

EMAIL_TARGETS = {
    "info": ["info@dspropertiesnc.com"],
    "admin": ["admin@dspropertiesnc.com"],
    "john": ["john@dspropertiesnc.com"],
    "alina": ["alina@dspropertiesnc.com"],
}

def _send_email(recipients, subject, body, attach_path):
    mailer.send(recipients, subject, body, attach_path,
                from_addr=os.getenv("PUNCHLIST_FROM") or os.getenv("SMTP_FROM"))

@bp.route("/email", methods=["POST"])
def email():
    job = _safe_id(request.form.get("job"))
    target = request.form.get("target")
    if target == "custom":
        to = (request.form.get("to") or "").strip()
        if not _valid_email(to):
            return jsonify({"error": "Enter a valid email address."}), 400
        recipients = [to]
    else:
        recipients = EMAIL_TARGETS.get(target)
    if not job or not recipients:
        return jsonify({"error": "Bad request."}), 400
    jd = os.path.join(JOBS, job)
    if not os.path.isdir(jd):
        return jsonify({"error": "Punchlist not found. Generate it again."}), 404
    docx = next((os.path.join(jd, fn) for fn in os.listdir(jd) if fn.endswith(".docx")), None)
    if not docx:
        return jsonify({"error": "Punchlist file not found."}), 404
    address = (request.form.get("address") or "").strip()[:75]
    if not address:
        try:
            address = json.load(open(os.path.join(jd, "meta.json"))).get("address") or ""
        except Exception:
            address = ""
    if not address:
        address = "the property"
    try:
        _send_email(recipients, f"Unit Turn Punchlist \u2014 {address}",
                    f"Attached is the unit turn punchlist for {address}.\n\nGenerated via the Doss & Spaulding tools hub.",
                    docx)
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"ok": True, "sent_to": recipients})

@bp.route("/download/<job>/<fmt>")
def download(job, fmt):
    job = _safe_id(job)
    if not job: return "Not found", 404
    jd = os.path.join(JOBS, job)
    if not os.path.isdir(jd): return "Not found", 404
    for fn in os.listdir(jd):
        if fmt == "docx" and fn.endswith(".docx"):
            return send_file(os.path.join(jd, fn), as_attachment=True)
    return "Not found", 404
