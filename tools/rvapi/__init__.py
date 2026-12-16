"""D&S Rentvine connector (/rentvine/): Rentvine writes for Claude's scheduled tasks, no browser needed.

  1. MCP endpoint /rentvine/mcp/<RENTVINE_MCP_TOKEN>: create + approve bills, attach files (see mcp.py).
  2. One-time upload links /rentvine/upload/<slot> from rentvine_start_upload, so a task can curl a big PDF
     straight to Rentvine through the hub without the file passing through the chat.
  3. One-time download links /rentvine/download/<slot> for PDFs the hub makes (screening_record).

Both are outside the team password (each checks its own secret). The Rentvine key stays on Render.
"""
from flask import Blueprint, request, jsonify, Response
from . import client, mcp

bp = Blueprint("rvapi", __name__, url_prefix="/rentvine")


@bp.route("/mcp", methods=["GET", "POST", "DELETE"])
@bp.route("/mcp/<path:token>", methods=["GET", "POST", "DELETE"])  # Render-generated tokens can contain "/"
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


@bp.route("/upload/<slot>", methods=["POST"])
def upload(slot):
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "Send the file as multipart form field 'file' (curl -F \"file=@path\")."}), 400
    s = client.take_slot(slot)
    if not s:
        return jsonify({"error": "This upload link is unknown, already used or expired. Ask for a new one."}), 410
    data = f.read()
    try:
        res = client.upload_file(s["object_type_id"], s["object_id"], s["filename"] or f.filename, data,
                                 f.mimetype if f.mimetype and f.mimetype != "application/octet-stream" else None)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@bp.route("/download/<slot>", methods=["GET"])
def download(slot):
    got = client.take_download(slot)
    if not got:
        return jsonify({"error": "This download link is unknown, already used or expired."}), 410
    data, filename = got
    safe = filename.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(data, mimetype="application/pdf" if safe.lower().endswith(".pdf") else "application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % safe, "Cache-Control": "no-store"})
