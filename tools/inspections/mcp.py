"""MCP server for RentCheck inspections, so Claude can read and act on them in conversation.

Transport: MCP Streamable HTTP, stateless JSON responses, at /inspections/mcp/<INSPECTIONS_MCP_TOKEN>.
The token in the path (or an Authorization: Bearer <token> header) is the credential, so treat the full
URL like a password. Add it in Claude as a custom connector.

It's a second way into the same engine the dashboard and the hourly run use: anything done here shows up
in the dashboard's activity log.
"""
import os, json, hmac, datetime
from . import pipeline, rentcheck, rules, store, rv, schedule

TOKEN = os.getenv("INSPECTIONS_MCP_TOKEN", "").strip()
PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "recent_inspections",
     "description": "List RentCheck inspections finished recently (completed or approved), newest first. "
                    "Filter by address text or template name (e.g. 'Move-in', 'Biannual Walkthrough').",
     "inputSchema": {"type": "object", "properties": {
         "days": {"type": "integer", "description": "How far back to look (default 14, max 365)."},
         "address": {"type": "string", "description": "Part of the property address."},
         "template": {"type": "string", "description": "Part of the inspection template name."}}}},
    {"name": "inspection_flags",
     "description": "The flagged items on one inspection: Poor (red) and Fair (orange) ratings, any item with a "
                    "comment, and maintenance flags, grouped by room. Pass an inspection_id, or an address to "
                    "use that property's most recent inspection.",
     "inputSchema": {"type": "object", "properties": {
         "inspection_id": {"type": "string"},
         "address": {"type": "string"}}}},
    {"name": "inspection_answers",
     "description": "Every item on one inspection with its rating, notes, template questions and answers "
                    "(e.g. filter sizes, water shutoff location, serial numbers on new-property inspections).",
     "inputSchema": {"type": "object", "required": ["inspection_id"], "properties": {
         "inspection_id": {"type": "string"}}}},
    {"name": "sharing_check",
     "description": "Check Rentvine portal sharing of RentCheck report PDFs against the D&S rule (move-in/out: "
                    "lease copy to owner + tenant; agent inspections: unit copy to owner only; drafts never). "
                    "Reads only; returns what would change. Optionally limit to one address.",
     "inputSchema": {"type": "object", "properties": {"address": {"type": "string"}}}},
    {"name": "fix_sharing",
     "description": "Apply the sharing rule in Rentvine for one address (or every report when all=true). Never "
                    "sends Rentvine notification emails. Only works when the dashboard's sharing mode is 'live'. "
                    "Requires confirm=true.",
     "inputSchema": {"type": "object", "required": ["confirm"], "properties": {
         "address": {"type": "string"}, "all": {"type": "boolean"}, "confirm": {"type": "boolean"}}}},
    {"name": "inspection_schedule",
     "description": "Which units are overdue or due soon for a walkthrough, with the reason, last inspection, "
                    "tenants' contact info, pets on the lease and the number of occupants. Filter by status "
                    "(overdue, soon, ok, done) or address.",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["overdue", "soon", "ok", "done", "all"]},
         "address": {"type": "string"}}}},
    {"name": "run_now",
     "description": "Run the automation once now: post new flag alerts to #maintenance and apply sharing to "
                    "reports synced in the last 3 days.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "automation_status",
     "description": "Connection status, switches (autorun, sharing mode, alerts), last run, and the recent "
                    "activity log including any errors.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "rentcheck_get",
     "description": "Read-only GET against the RentCheck API for anything the other tools don't cover, e.g. "
                    "/v3/inspections?filters[search]=Hardie or /v1/inspections/{id}. Returns raw JSON (trimmed).",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "Starts with /v1/, /v2/ or /v3/; may include a query string."}}}},
]


def authorized(path_token, header):
    if not TOKEN:
        return False
    supplied = path_token or ""
    if not supplied and header and header.lower().startswith("bearer "):
        supplied = header[7:].strip()
    return hmac.compare_digest(supplied.encode(), TOKEN.encode())


def _text(obj):
    s = obj if isinstance(obj, str) else json.dumps(obj, indent=1, default=str)
    if len(s) > 60000:
        s = s[:60000] + "\n... (trimmed)"
    return s


def _latest_for(address):
    rows = rentcheck.list_inspections(statuses=None, search=address, page_size=20, max_pages=1)
    rows = [rentcheck.summary(r) for r in rows]
    rows = [r for r in rows if r.get("id")]
    rows.sort(key=lambda r: r.get("approved") or r.get("completed") or "", reverse=True)
    if not rows:
        raise ValueError("No RentCheck inspection found for '%s'." % address)
    return rows[0]


def call(name, args):
    args = args or {}
    if name == "recent_inspections":
        days = max(1, min(int(args.get("days") or 14), 365))
        start = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        rows = [rentcheck.summary(r) for r in rentcheck.list_inspections(
            completed_from=start, search=args.get("address") or None)]
        t = (args.get("template") or "").lower()
        if t:
            rows = [r for r in rows if t in (r.get("template") or "").lower()]
        return rows
    if name == "inspection_flags":
        iid = args.get("inspection_id")
        insp = None
        if not iid and args.get("address"):
            insp = _latest_for(args["address"])
            iid = insp["id"]
        if not iid:
            raise ValueError("Pass inspection_id or address.")
        insp = insp or rentcheck.summary(rentcheck.get_inspection(iid))
        items = rules.flagged_items(rentcheck.features(iid))
        return {"inspection": insp, "flagged_items": items, "count": len(items)}
    if name == "inspection_answers":
        feats = rentcheck.features(args["inspection_id"])
        out = []
        for f in feats:
            sec = f.get("section") or {}
            out.append({"room": sec.get("name_with_ordinal") or sec.get("name") if isinstance(sec, dict) else sec,
                        "item": f.get("name"), "rating": f.get("rating"), "notes": f.get("notes"),
                        "questions": [q.get("title") if isinstance(q, dict) else q for q in f.get("questions") or []],
                        "responses": f.get("responses"), "photos": len(f.get("media") or [])})
        return out
    if name == "sharing_check":
        plan = pipeline.plan_sharing(address=args.get("address") or None)
        return {"reports_checked": plan["reports"], "changes_needed": plan["changes"],
                "details": pipeline._compact(plan)}
    if name == "fix_sharing":
        if not args.get("confirm"):
            raise ValueError("Set confirm=true to make changes.")
        if not args.get("address") and not args.get("all"):
            raise ValueError("Pass an address, or all=true for every report.")
        res = pipeline.run_sharing(full=bool(args.get("all")), address=args.get("address") or None)
        store.log("sharing", "Claude (MCP) ran fix_sharing for %s" % (args.get("address") or "all reports"))
        return res
    if name == "inspection_schedule":
        data = schedule.load()
        if not data:
            raise ValueError("The schedule hasn't been built yet; open /inspections/schedule and refresh.")
        skips = store.schedule_skips()
        rows = [r for r in data["rows"] if not schedule.is_skipped(r["address"], skips)]
        st = args.get("status") or "all"
        if st != "all":
            rows = [r for r in rows if r["status"] == st]
        if args.get("address"):
            a = args["address"].lower()
            rows = [r for r in rows if a in r["address"].lower()]
        notes = store.notes_by_lease()
        for r in rows:
            r["notes"] = notes.get(r["lease_id"], [])[:5]
        return {"built": data["built"], "counts": data["counts"], "rows": rows}
    if name == "run_now":
        return pipeline.run_once("claude")
    if name == "automation_status":
        st = pipeline.status()
        st["recent_activity"] = store.events(limit=int(args.get("limit") or 25))
        return st
    if name == "rentcheck_get":
        path = args.get("path") or ""
        if not path.startswith(("/v1/", "/v2/", "/v3/")) or ".." in path:
            raise ValueError("path must start with /v1/, /v2/ or /v3/")
        return rentcheck.get(path)
    raise ValueError("Unknown tool: %s" % name)


def handle(msg):
    """One JSON-RPC message -> response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:      # notification (e.g. notifications/initialized)
        return None
    try:
        if method == "initialize":
            client_ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            result = {"protocolVersion": client_ver, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "ds-inspections", "title": "D&S Inspections", "version": "1.0.0"},
                      "instructions": "Doss & Spaulding's RentCheck inspection automation: flagged items, "
                                      "inspection answers, and Rentvine report sharing."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            from . import assistant
            result = {"tools": TOOLS + assistant.EXTRA_TOOLS}
        elif method == "tools/call":
            p = msg.get("params") or {}
            try:
                from . import assistant
                if p.get("name") in {t["name"] for t in assistant.EXTRA_TOOLS}:
                    data = assistant._call(p.get("name"), p.get("arguments"), "Claude connector")
                else:
                    data = call(p.get("name"), p.get("arguments"))
                result = {"content": [{"type": "text", "text": _text(data)}], "isError": False}
            except Exception as e:
                result = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
