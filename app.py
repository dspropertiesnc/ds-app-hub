import os, hmac, hashlib, time, datetime
from flask import Flask, render_template, request, session, redirect, url_for, jsonify, send_from_directory
from tools import memlog
from tools.inspections import pipeline as _inspections_pipeline
from tools.punchlist import bp as punchlist_bp, META as PUNCHLIST_META
from tools.makeready import bp as makeready_bp, META as MAKEREADY_META
from tools.listings import bp as listings_bp, META as LISTINGS_META
from tools.contracts import bp as contracts_bp, META as CONTRACTS_META
from tools.eviction import bp as eviction_bp, META as EVICTION_META
from tools.listing_input import bp as listing_input_bp, META as LISTING_INPUT_META
from tools.renewals import bp as renewals_bp, META as RENEWALS_META
from tools.owner_packet import bp as owner_packet_bp, META as OWNER_PACKET_META
from tools.screening_calc import bp as screening_calc_bp, META as SCREENING_CALC_META
from tools.invoices import bp as invoices_bp, META as INVOICES_META
from tools.inspections import bp as inspections_bp, META as INSPECTIONS_META, SCHEDULE_META, APPOINTMENTS_META
from tools.rentcomps import bp as rentcomps_bp, META as RENTCOMPS_META
from tools.rvapi import bp as rvapi_bp

app = Flask(__name__)
APP_PASSWORD = os.environ.get("APP_PASSWORD")  # unset = open (local/dev)

# The session key must be the same in every worker and survive restarts, or everyone gets signed out each time
# gunicorn swaps workers. Use SECRET_KEY when it's set; otherwise derive one from the team password (changing
# the password then signs everyone out, which is what you want). Random only for local/dev with no password.
_secret = os.environ.get("SECRET_KEY")
if not _secret and APP_PASSWORD:
    _secret = hashlib.sha256(("ds-tools-session:" + APP_PASSWORD).encode()).hexdigest()
app.secret_key = _secret or os.urandom(24).hex()
app.config.update(
    MAX_CONTENT_LENGTH=40 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=30),   # stay signed in on a phone for 30 days
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),     # HTTPS-only cookie on Render
)

# Background threads (memory log, inspections scheduler) start on the first request in each
# worker, never at import. On Render the gunicorn master also imports this file; a thread there
# is never recycled, so the hourly inspections work piled up in it (~11 MB/hour) and every new
# worker forked from it started bigger, until a worker swap went over 512 MB (Dec 3, 6, 13).

app.register_blueprint(punchlist_bp)
app.register_blueprint(makeready_bp)
app.register_blueprint(listings_bp)
app.register_blueprint(contracts_bp)
app.register_blueprint(eviction_bp)
app.register_blueprint(listing_input_bp)
app.register_blueprint(renewals_bp)
app.register_blueprint(owner_packet_bp)
app.register_blueprint(screening_calc_bp)
app.register_blueprint(invoices_bp)
app.register_blueprint(inspections_bp)
app.register_blueprint(rentcomps_bp)
app.register_blueprint(rvapi_bp)

# ---- Tool registry, grouped by workflow. Add a card here for each new tool. ----
TOOL_GROUPS = [
    {"group": "Maintenance & Turns", "items": [INSPECTIONS_META, MAKEREADY_META, PUNCHLIST_META]},
    {"group": "Marketing", "items": [LISTING_INPUT_META, LISTINGS_META]},
    {"group": "Leasing & Contracts", "items": [SCREENING_CALC_META, RENTCOMPS_META, RENEWALS_META, CONTRACTS_META, EVICTION_META]},
    {"group": "Accounting", "items": [INVOICES_META]},
    {"group": "New Business", "items": [OWNER_PACKET_META]},
]

@app.before_request
def start_background():
    # Cheap after the first call in a process: both functions return at once once started there.
    memlog.start()           # one "[mem]" line in the Render logs every MEMLOG_MINUTES (default 15)
    _inspections_pipeline.start_scheduler()

@app.before_request
def gate():
    if not APP_PASSWORD:
        return
    if session.get("auth"):
        return
    p = request.path
    if p.startswith("/static") or p.startswith("/login") or p in PUBLIC_PATHS:
        return
    if p.startswith("/inspections/mcp"):   # Claude connector: checks its own token (tools/inspections/mcp.py)
        return
    if p.startswith("/rent-comps/mcp"):    # Claude connector: checks its own token (tools/rentcomps/mcp.py)
        return
    if p.startswith("/rentvine/mcp") or p.startswith("/rentvine/upload/") or p.startswith("/rentvine/download/"):
        return                             # D&S Rentvine connector + its one-time upload links (tools/rvapi)
    if p.startswith("/inspections/visit/") or p.startswith("/inspections/pick/"):   # tenants' appointment link: the unguessable token is the key
        return
    if request.method == "POST" or "/generate" in p or "/download" in p:
        return jsonify({"error": "Session expired. Please sign in again."}), 401
    return redirect(url_for("login", next=p))

@app.route("/healthz")
def healthz():
    # Render's health check (every few seconds). Tiny, no template, and open even when the hub has a password.
    return "ok", 200, {"Content-Type": "text/plain", "Cache-Control": "no-store"}

# ---- App icon (home screen + browser tab): the D&S badge in static/icons, linked from templates/_icons.html ----
ICONS = os.path.join(app.static_folder, "icons")
MANIFEST = {
    "name": "Doss & Spaulding Tools",
    "short_name": "D&S Tools",
    "start_url": "/",
    "scope": "/",
    "display": "browser",          # opens like a normal browser tab, so downloads, printing and sign-in work as before
    "background_color": "#ffffff",
    "theme_color": "#ffffff",
    "icons": [
        {"src": "/static/icons/icon-192.png?v=2", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-512.png?v=2", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-maskable-512.png?v=2", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}

@app.route("/manifest.webmanifest")
def manifest():
    resp = jsonify(MANIFEST)
    resp.mimetype = "application/manifest+json"
    return resp

@app.route("/favicon.ico")
def favicon():
    return send_from_directory(ICONS, "favicon.ico", max_age=86400)

@app.route("/apple-touch-icon.png")
@app.route("/apple-touch-icon-precomposed.png")
def apple_touch_icon():
    # Phones ask for these at the site root when a page doesn't link an icon.
    return send_from_directory(ICONS, "apple-touch-icon.png", max_age=86400)

# Open without the team password: Render's health check and the icon files a phone fetches before sign-in.
PUBLIC_PATHS = {"/healthz", "/manifest.webmanifest", "/favicon.ico", "/apple-touch-icon.png",
                "/apple-touch-icon-precomposed.png"}

@app.route("/")
def home():
    return render_template("home.html", groups=TOOL_GROUPS, has_login=bool(APP_PASSWORD))

def _safe_next(target):
    # Only send people back to a page on this site (blocks //evil.com and https://evil.com).
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("home")

@app.route("/login", methods=["GET", "POST"])
def login():
    if not APP_PASSWORD:
        return redirect(url_for("home"))
    error = ""
    if request.method == "POST":
        if hmac.compare_digest((request.form.get("password") or "").encode(), APP_PASSWORD.encode()):
            session.permanent = True
            session["auth"] = True
            return redirect(_safe_next(request.args.get("next")))
        time.sleep(1)   # slows down password guessing
        error = "Incorrect password."
    return render_template("login.html", error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login") if APP_PASSWORD else url_for("home"))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
