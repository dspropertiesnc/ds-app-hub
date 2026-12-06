import os, hmac, hashlib, time, datetime
from flask import Flask, render_template, request, session, redirect, url_for, jsonify
from tools import memlog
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

memlog.start()   # one "[mem]" line in the Render logs every MEMLOG_MINUTES (default 15)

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

# ---- Tool registry, grouped by workflow. Add a card here for each new tool. ----
TOOL_GROUPS = [
    {"group": "Maintenance & Turns", "items": [SCHEDULE_META, APPOINTMENTS_META, INSPECTIONS_META, MAKEREADY_META, PUNCHLIST_META]},
    {"group": "Marketing", "items": [LISTING_INPUT_META, LISTINGS_META]},
    {"group": "Leasing & Contracts", "items": [SCREENING_CALC_META, RENEWALS_META, CONTRACTS_META, EVICTION_META]},
    {"group": "Accounting", "items": [INVOICES_META]},
    {"group": "New Business", "items": [OWNER_PACKET_META]},
]

@app.before_request
def gate():
    if not APP_PASSWORD:
        return
    if session.get("auth"):
        return
    p = request.path
    if p.startswith("/static") or p.startswith("/login") or p == "/healthz":
        return
    if p.startswith("/inspections/mcp"):   # Claude connector: checks its own token (tools/inspections/mcp.py)
        return
    if p.startswith("/inspections/visit/"):   # tenants' appointment link: the unguessable token is the key
        return
    if request.method == "POST" or "/generate" in p or "/download" in p:
        return jsonify({"error": "Session expired. Please sign in again."}), 401
    return redirect(url_for("login", next=p))

@app.route("/healthz")
def healthz():
    # Render's health check (every few seconds). Tiny, no template, and open even when the hub has a password.
    return "ok", 200, {"Content-Type": "text/plain", "Cache-Control": "no-store"}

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
