"""MCP server "D&S Rentvine": bill creation and file uploads for Claude's scheduled tasks, with the API key on Render.

Transport: MCP Streamable HTTP, stateless JSON responses, at /rentvine/mcp/<RENTVINE_MCP_TOKEN>.
The token in the path (or an Authorization: Bearer <token> header) is the credential, so treat the full URL
like a password. Add it in Claude as a custom connector.
"""
import os, json, hmac, base64, binascii
from . import client

PROTOCOL = "2025-06-18"


def token():
    return os.getenv("RENTVINE_MCP_TOKEN", "").strip()


def public_base():
    return (os.getenv("HUB_PUBLIC_URL") or "https://tools.dspropertiesnc.com").rstrip("/")


ID = {"type": ["integer", "string"]}
MONEY = {"type": ["number", "string"], "description": "Dollars, e.g. 125.50"}
DATE = {"type": "string", "description": "YYYY-MM-DD"}
OBJ_TYPE = {"type": ["integer", "string"],
            "description": "Rentvine object type: 5 or 'bill', 4 'lease', 6 'property', 7 'unit', 16 'work_order', "
                           "17 'inspection', 3 'contact', 24 'appliance'."}

TOOLS = [
    {"name": "rentvine_create_bill",
     "description": "Create a Rentvine bill (accounts payable) with all its fields and line items, then approve it "
                    "(approve defaults to true; pass false to leave it unapproved). Idempotent: pass the source's id "
                    "(Gmail message id, Rentvine invoice id, receipt log id + file name) as idempotency_key; a repeat "
                    "call with the same key returns the first bill and never makes a second one. Never pays the "
                    "bill. Look up ids first with the Rentvine connector: payee contact (find_vendors / "
                    "find_owners), ledger_id = the property's ledger (get_property / list_ledgers), "
                    "charge_account_id (list_charge_accounts), work order and lease ids. Returns the bill id, its "
                    "Rentvine link and the bill with charges, contact, work order and property.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "payee_contact_id", "bill_date", "date_due",
                                                    "charges"],
                     "properties": {
                         "idempotency_key": {"type": "string"},
                         "payee_contact_id": ID,
                         "bill_date": DATE, "date_due": DATE,
                         "reference": {"type": "string", "description": "Invoice number."},
                         "description": {"type": "string", "description": "Bill memo / description shown on the bill."},
                         "payment_memo": {"type": "string", "description": "Memo printed on the payment (check/ACH)."},
                         "work_order_id": ID,
                         "service_account_number": {"type": "string", "description": "Utility account number."},
                         "utility_period_start_date": DATE, "utility_period_end_date": DATE,
                         "markup_percent": {"type": ["number", "string"]},
                         "discount_percent": {"type": ["number", "string"]},
                         "charges": {"type": "array", "minItems": 1, "items": {
                             "type": "object", "required": ["ledger_id", "charge_account_id", "amount"],
                             "properties": {"ledger_id": ID, "charge_account_id": ID, "amount": MONEY,
                                            "description": {"type": "string"}, "markup_amount": MONEY,
                                            "discount_amount": MONEY, "sales_tax_amount": MONEY, "lease_id": ID}}},
                         "lease_charges": {"type": "array", "description": "Tenant-responsible amounts posted to a "
                                           "lease ledger. Only when the SOP says the tenant pays.", "items": {
                             "type": "object", "required": ["lease_id", "charge_account_id", "amount"],
                             "properties": {"lease_id": ID, "charge_account_id": ID, "amount": MONEY,
                                            "description": {"type": "string"}}}},
                         "approve": {"type": "boolean"}}}},
    {"name": "rentvine_approve_bill",
     "description": "Approve an existing unapproved Rentvine bill (does not pay it).",
     "inputSchema": {"type": "object", "required": ["bill_id"], "properties": {"bill_id": ID}}},
    {"name": "rentvine_get_bill",
     "description": "Read a bill with its charges, payee contact, work order, property and markup bill.",
     "inputSchema": {"type": "object", "required": ["bill_id"], "properties": {"bill_id": ID}}},
    {"name": "rentvine_start_upload",
     "description": "Get a one-time upload link (30 minutes) that attaches a file of any size up to 25 MB to a "
                    "Rentvine record (bill, lease, property, unit, work order ...). Upload from the shell with "
                    "curl -sS -F \"file=@/path/file.pdf\" '<upload_url>'; the reply is JSON with the Rentvine "
                    "file id. The file's bytes never pass through the chat. The same file is never attached twice "
                    "to the same record. To share it to the owner/tenant portal, use the Rentvine connector's "
                    "list_attachments + share_files afterwards.",
     "inputSchema": {"type": "object", "required": ["object_type", "object_id", "filename"],
                     "properties": {"object_type": OBJ_TYPE, "object_id": ID,
                                    "filename": {"type": "string", "description": "Name shown in Rentvine, with its "
                                                 "extension, e.g. 'Duke Energy - 1401 Pebble Dr 12-2026.pdf'."}}}},
    {"name": "rentvine_upload_base64",
     "description": "Attach a small file (up to about 3 MB) sent as base64. For anything bigger, use "
                    "rentvine_start_upload.",
     "inputSchema": {"type": "object", "required": ["object_type", "object_id", "filename", "base64_content"],
                     "properties": {"object_type": OBJ_TYPE, "object_id": ID, "filename": {"type": "string"},
                                    "base64_content": {"type": "string"}}}},
    {"name": "rentvine_connector_status",
     "description": "Whether the hub's Rentvine key is set and can read bills.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def authorized(path_token, header):
    tok = token()
    if not tok:
        return False
    supplied = path_token or ""
    if not supplied and header and header.lower().startswith("bearer "):
        supplied = header[7:].strip()
    return hmac.compare_digest(supplied.encode(), tok.encode())


def _text(obj):
    s = obj if isinstance(obj, str) else json.dumps(obj, indent=1, default=str)
    return s if len(s) <= 60000 else s[:60000] + "\n... (trimmed)"


def call(name, args):
    a = args or {}
    if name == "rentvine_create_bill":
        return client.create_bill(a)
    if name == "rentvine_approve_bill":
        return {"bill_id": int(a["bill_id"]), "approved": True, "bill": client.approve_bill(a["bill_id"])}
    if name == "rentvine_get_bill":
        return {"url": client.bill_url(a["bill_id"]), "bill": client.get_bill(a["bill_id"])}
    if name == "rentvine_start_upload":
        return client.start_upload(a.get("object_type"), a.get("object_id"), a.get("filename"), public_base())
    if name == "rentvine_upload_base64":
        raw = str(a.get("base64_content") or "")
        if "," in raw[:100] and raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            data = base64.b64decode(raw, validate=False)
        except (binascii.Error, ValueError):
            raise ValueError("base64_content isn't valid base64")
        return client.upload_file(a.get("object_type"), a.get("object_id"), a.get("filename"), data)
    if name == "rentvine_connector_status":
        return client.status()
    raise ValueError("Unknown tool: %s" % name)


def handle(msg):
    """One JSON-RPC message -> response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:
        return None
    try:
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            result = {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "ds-rentvine", "title": "D&S Rentvine", "version": "1.0.0"},
                      "instructions": "Doss & Spaulding's Rentvine writes through the company API key: create and "
                                      "approve bills (never pays them) and attach files of any size to bills, "
                                      "leases, properties, units and work orders. Use it alongside the Rentvine "
                                      "connector, which finds the ids and shares files to portals. Always pass "
                                      "idempotency_key when creating a bill."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = msg.get("params") or {}
            try:
                data = call(p.get("name"), p.get("arguments"))
                result = {"content": [{"type": "text", "text": _text(data)}], "isError": False}
            except Exception as e:
                result = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
