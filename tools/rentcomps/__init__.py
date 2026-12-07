"""Rent Comps (/rent-comps/): RentCast + Rentometer side by side for one address.

  1. Page (/rent-comps/) for the team: address in, both estimates and the comps out.
  2. MCP endpoint (/rent-comps/mcp/<RENTCOMPS_MCP_TOKEN>) so Claude can pull the same data in any chat.

The RentCast and Rentometer API keys live only in Render env vars (see sources.py).
"""
import os, tempfile, uuid
from flask import Blueprint, request, jsonify, render_template, Response, send_file
from . import sources, mcp, report

bp = Blueprint("rentcomps", __name__, url_prefix="/rent-comps", template_folder="templates")

META = {"name": "Rent Comps",
        "desc": "RentCast and Rentometer side by side for any address: rent estimates, comps, days on market "
                "and ZIP market stats.",
        "url": "/rent-comps/", "group": "Leasing & Contracts", "icon": "\U0001F4CA", "ready": True}


def _num(v, cast=int):
    if v in (None, ""):
        return None
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


@bp.route("/")
def index():
    return render_template("rentcomps.html", rentcast=bool(sources.rentcast_key()),
                           rentometer=bool(sources.rentometer_key()))


@bp.route("/api/compare", methods=["POST"])
def api_compare():
    d = request.get_json(silent=True) or {}
    if not (d.get("address") or "").strip():
        return jsonify(error="Enter the full address: street, city, state and ZIP."), 400
    out = sources.compare(d["address"].strip(), _num(d.get("bedrooms")), _num(d.get("bathrooms"), float),
                          _num(d.get("square_footage")), d.get("property_type") or None,
                          bool(d.get("include_rentometer_comps")), bool(d.get("fresh")))
    return jsonify(out)


@bp.route("/api/value", methods=["POST"])
def api_value():
    d = request.get_json(silent=True) or {}
    if not (d.get("address") or "").strip():
        return jsonify(error="Enter the full address: street, city, state and ZIP."), 400
    try:
        return jsonify(sources.rentcast_value(d["address"].strip(), _num(d.get("bedrooms")),
                                              _num(d.get("bathrooms"), float), _num(d.get("square_footage")),
                                              d.get("property_type") or None, fresh=bool(d.get("fresh"))))
    except sources.SourceError as e:
        return jsonify(error=str(e)), 400


@bp.route("/api/report", methods=["POST"])
def api_report():
    """PDF of the results already on the page (sent back by the browser), so it spends no API calls."""
    d = request.get_json(silent=True) or {}
    path = os.path.join(tempfile.gettempdir(), "rentcomps_%s.pdf" % uuid.uuid4().hex[:12])
    try:
        report.build_pdf(d, path)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    kind = "Rental Market Analysis" if d.get("owner_facing") else "Rent Comps"
    name = "%s - %s.pdf" % (kind, report.safe_name(d.get("address")))
    resp = send_file(path, as_attachment=True, download_name=name, mimetype="application/pdf")
    resp.call_on_close(lambda: os.path.exists(path) and os.remove(path))
    return resp


@bp.route("/api/market", methods=["POST"])
def api_market():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(sources.rentcast_market(d.get("zip_code"), _num(d.get("history_months")) or 12,
                                               bool(d.get("fresh"))))
    except sources.SourceError as e:
        return jsonify(error=str(e)), 400


@bp.route("/api/status")
def api_status():
    return jsonify(sources.status())


# ---------- MCP (exempt from the hub's password gate; authenticated by its own token) ----------
@bp.route("/mcp", methods=["GET", "POST", "DELETE"])
@bp.route("/mcp/<token>", methods=["GET", "POST", "DELETE"])
def mcp_endpoint(token=None):
    if not mcp.authorized(token, request.headers.get("Authorization", "")):
        return jsonify({"error": "unauthorized"}), 401
    if request.method != "POST":
        return Response(status=405, headers={"Allow": "POST"})
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), 400
    if isinstance(body, list):
        out = [r for r in (mcp.handle(m) for m in body if isinstance(m, dict)) if r is not None]
        return (jsonify(out), 200) if out else Response(status=202)
    res = mcp.handle(body)
    if res is None:
        return Response(status=202)
    return jsonify(res)
