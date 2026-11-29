import os
from flask import Flask, render_template, request, session, redirect, url_for, jsonify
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
app.secret_key = os.environ.get("SECRET_KEY", os.urandom(24).hex())
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024
APP_PASSWORD = os.environ.get("APP_PASSWORD")  # unset = open (local/dev)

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
    if p.startswith("/static") or p.startswith("/login"):
        return
    if p.startswith("/inspections/mcp"):   # Claude connector: checks its own token (tools/inspections/mcp.py)
        return
    if p.startswith("/inspections/visit/"):   # tenants' appointment link: the unguessable token is the key
        return
    if request.method == "POST" or "/generate" in p or "/download" in p:
        return jsonify({"error": "Session expired. Please sign in again."}), 401
    return redirect(url_for("login", next=p))

@app.route("/")
def home():
    return render_template("home.html", groups=TOOL_GROUPS, has_login=bool(APP_PASSWORD))

@app.route("/login", methods=["GET", "POST"])
def login():
    if not APP_PASSWORD:
        return redirect(url_for("home"))
    error = ""
    if request.method == "POST":
        if request.form.get("password") == APP_PASSWORD:
            session["auth"] = True
            return redirect(request.args.get("next") or url_for("home"))
        error = "Incorrect password."
    return render_template("login.html", error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login") if APP_PASSWORD else url_for("home"))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
