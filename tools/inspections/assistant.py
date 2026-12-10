"""'Ask Claude' chat on the Inspections pages.

Uses the hub's Anthropic key (ANTHROPIC_API_KEY) with the same tools the Claude connector (mcp.py) exposes,
plus the move-in tools. Anything that changes something (sharing, a run, a move-in date) needs the user to
say yes first: the tools take confirm=true and the instructions tell Claude to ask before using it.
"""
import os, json, datetime
from . import mcp, movein, store
from .. import claude_model

MODEL = claude_model.configured("INSPECTIONS_CHAT_MODEL")  # None = newest Sonnet
MAX_ROUNDS = 8

EXTRA_TOOLS = [
    {"name": "set_move_in_due_date",
     "description": "Record a move-in inspection exception for one property, e.g. the lease starts 12/01 but the "
                    "tenants move in 01/01, so the move-in inspection should be due 01/05. The hub pushes the new "
                    "due date (and optional send date) onto the RentCheck move-in inspection as soon as it exists. "
                    "Requires confirm=true after the user agrees.",
     "inputSchema": {"type": "object", "required": ["address", "due_date", "confirm"], "properties": {
         "address": {"type": "string", "description": "Street address as it appears in Rentvine/RentCheck."},
         "due_date": {"type": "string", "description": "YYYY-MM-DD"},
         "invite_date": {"type": "string", "description": "Optional YYYY-MM-DD: when RentCheck should send it."},
         "note": {"type": "string"},
         "confirm": {"type": "boolean"}}}},
    {"name": "move_in_exceptions",
     "description": "List move-in inspection exceptions and whether each has been applied in RentCheck.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "cancel_move_in_exception",
     "description": "Cancel a pending move-in exception by its id. Requires confirm=true.",
     "inputSchema": {"type": "object", "required": ["id", "confirm"], "properties": {
         "id": {"type": "integer"}, "confirm": {"type": "boolean"}}}},
    {"name": "list_appointments",
     "description": "Inspection appointments booked with tenants (date, time, inspector, tenants, key entry, "
                    "status, tenant requests). Optional from/to dates YYYY-MM-DD; default: yesterday to 60 days out.",
     "inputSchema": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"},
                                                      "address": {"type": "string"}}}},
    {"name": "book_inspection",
     "description": "Book an inspection time agreed with the tenant: Google Calendar invite to the inspector and "
                    "tenants, and a text to the tenants. lease_id comes from inspection_schedule. staff_id from "
                    "list_appointments' staff list (e.g. 'brooks'). key_entry only for leases with no pets, with a "
                    "window end time. Requires confirm=true after the user agrees.",
     "inputSchema": {"type": "object", "required": ["lease_id", "date", "time", "staff_id", "confirm"],
                     "properties": {"lease_id": {"type": "string"}, "date": {"type": "string"},
                                    "time": {"type": "string", "description": "HH:MM, 24-hour, Greensboro time"},
                                    "staff_id": {"type": "string"},
                                    "kind": {"type": "string", "enum": ["Routine maintenance walkthrough", "Move-out",
                                                                       "New property", "Other"]},
                                    "minutes": {"type": "integer"}, "key_entry": {"type": "boolean"},
                                    "end_time": {"type": "string"}, "notes": {"type": "string"},
                                    "notify": {"type": "boolean", "description": "Text the tenants (default true)"},
                                    "confirm": {"type": "boolean"}}}},
    {"name": "reschedule_inspection",
     "description": "Move a booked inspection (updates the calendar invite and texts the tenants). "
                    "Requires confirm=true.",
     "inputSchema": {"type": "object", "required": ["appointment_id", "date", "time", "confirm"],
                     "properties": {"appointment_id": {"type": "integer"}, "date": {"type": "string"},
                                    "time": {"type": "string"}, "staff_id": {"type": "string"},
                                    "minutes": {"type": "integer"}, "end_time": {"type": "string"},
                                    "notify": {"type": "boolean"}, "confirm": {"type": "boolean"}}}},
    {"name": "cancel_inspection",
     "description": "Cancel a booked inspection (cancels the calendar event, texts the tenants unless "
                    "notify=false). Requires confirm=true.",
     "inputSchema": {"type": "object", "required": ["appointment_id", "confirm"],
                     "properties": {"appointment_id": {"type": "integer"}, "reason": {"type": "string"},
                                    "notify": {"type": "boolean"}, "confirm": {"type": "boolean"}}}},
    {"name": "unsubmitted_inspections",
     "description": "RentCheck inspections an inspector started but never submitted, who they're assigned to, "
                    "progress, and whether the daily reminder is on for each.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "new_property_reviews",
     "description": "New-property inspections (D&S New Vacant / New Occupied) and the filter, water shutoff and "
                    "appliance data read from them for Rentvine: what's waiting for review and what was entered.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "move_in_status",
     "description": "How move-in inspections are handled (the hub creates them in RentCheck: off/preview/live), "
                    "the template, and the move-in inspections the hub has created.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "upcoming_move_ins",
     "description": "New move-ins starting in the next few days (or the last few): the send and due dates each "
                    "move-in inspection gets, any exception, and whether it still needs creating in RentCheck.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "create_move_in_inspections",
     "description": "Create the missing move-in inspections in RentCheck now (the ones upcoming_move_ins marks "
                    "'create'). Requires confirm=true after the user agrees.",
     "inputSchema": {"type": "object", "required": ["confirm"], "properties": {"confirm": {"type": "boolean"}}}},
]


def _call(name, args, author):
    args = args or {}
    if name == "set_move_in_due_date":
        if not args.get("confirm"):
            raise ValueError("Ask the user to confirm first, then call again with confirm=true.")
        return movein.add_override(args["address"], args["due_date"], args.get("invite_date"),
                                   args.get("note") or "", author or "Claude chat")
    if name == "move_in_exceptions":
        return store.movein_overrides(limit=30)
    if name == "cancel_move_in_exception":
        if not args.get("confirm"):
            raise ValueError("Ask the user to confirm first, then call again with confirm=true.")
        store.update_movein_override(args["id"], "cancelled", detail="Cancelled from the chat")
        store.log("movein", "Cancelled move-in exception %s" % args["id"])
        return {"ok": True}
    if name == "list_appointments":
        import datetime as _d
        from . import appts as _a
        frm = args.get("from") or (_a.now().date() - _d.timedelta(days=1)).isoformat()
        to = args.get("to") or (_a.now().date() + _d.timedelta(days=60)).isoformat()
        rows = store.appointments(start_from=frm + "T00:00:00", start_to=to + "T23:59:59")
        if args.get("address"):
            rows = [r for r in rows if args["address"].lower() in r["address"].lower()]
        return {"staff": store.staff(), "appointments": [
            {k: r.get(k) for k in ("id", "address", "kind", "start", "end", "staff_id", "tenants", "key_entry",
                                   "status", "tenant_request", "notes", "calendar_error")} for r in rows]}
    if name in ("book_inspection", "reschedule_inspection", "cancel_inspection"):
        if not args.get("confirm"):
            raise ValueError("Ask the user to confirm first, then call again with confirm=true.")
        from . import appts as _a
        who = author or "Claude chat"
        if name == "book_inspection":
            r = _a.book(args["lease_id"], args["date"], args["time"], args["staff_id"],
                        args.get("kind") or "Routine maintenance walkthrough", args.get("minutes"), args.get("end_time"),
                        bool(args.get("key_entry")), args.get("notes") or "", args.get("notify", True), False, who)
        elif name == "reschedule_inspection":
            r = _a.reschedule(args["appointment_id"], args["date"], args["time"], args.get("staff_id"),
                              args.get("minutes"), args.get("end_time"), None, args.get("notify", True), False, who)
        else:
            r = _a.cancel(args["appointment_id"], args.get("reason") or "", args.get("notify", True), who)
        return {k: r.get(k) for k in ("id", "address", "start", "end", "status", "result")}
    if name == "unsubmitted_inspections":
        from . import stuck
        items = stuck.find()
        return {"settings": stuck.settings(), "items": [i for i in items if not i["ignored"]],
                "taken_off_list": [i["address"] for i in items if i["ignored"]]}
    if name == "new_property_reviews":
        from . import newprop
        return {"mode": newprop.mode(), "reviews": [
            {k: r.get(k) for k in ("address", "template", "completed", "status", "detail", "proposal", "applied")}
            for r in store.newprops(limit=15)]}
    if name == "move_in_status":
        return movein.status()
    if name == "upcoming_move_ins":
        return movein.plan()
    if name == "create_move_in_inspections":
        if not args.get("confirm"):
            raise ValueError("Ask the user to confirm first, then call again with confirm=true.")
        r = movein.run(live=True)
        return {k: v for k, v in r.items() if k != "planned"} | {"rows": [
            {x: p.get(x) for x in ("address", "invite", "due", "action", "reason")} for p in r.get("planned", [])]}
    if name in ("fix_sharing",) and not args.get("confirm"):
        raise ValueError("Ask the user to confirm first, then call again with confirm=true.")
    if name == "run_now":
        store.log("run", "Run started from the chat")
    return mcp.call(name, args)


def _tools():
    out = []
    for t in mcp.TOOLS + EXTRA_TOOLS:
        out.append({"name": t["name"], "description": t["description"], "input_schema": t["inputSchema"]})
    return out


def _system():
    today = datetime.date.today()
    return (
        "You are the inspections assistant inside the Doss & Spaulding Properties tools hub (Greensboro, NC). "
        "Today is %s (%s). You help the team with RentCheck inspections: the inspection schedule (who's overdue, "
        "tenants, pets, occupants), flagged items, report sharing in Rentvine, and move-in inspection exceptions.\n"
        "Rules:\n"
        "- Use the tools to look things up; don't guess addresses, dates or names.\n"
        "- Before any change (set_move_in_due_date, cancel_move_in_exception, create_move_in_inspections, "
        "book_inspection, reschedule_inspection, cancel_inspection, "
        "fix_sharing, run_now), say exactly "
        "what you'll do in one or two lines and wait for the user to say yes; then call the tool with confirm=true.\n"
        "- Turn relative dates into YYYY-MM-DD using today's date; if a year is ambiguous, pick the next upcoming one.\n"
        "- Move-ins: the hub creates each new tenant's move-in inspection in RentCheck (full detail), sent on the "
        "lease start date and due 5 days after the move-in date. Renewals don't get one. An exception sets a "
        "different due date (and optionally a later send date); it's used when the inspection is created, or "
        "pushed onto it if it already exists.\n"
        "- Be brief and specific. No em dashes. Plain text, short paragraphs; a short list only when it helps."
        % (today.isoformat(), today.strftime("%A"))
    )


def chat(history, author=""):
    """history: [{"role": "user"|"assistant", "content": "text"}, ...] -> {"reply": str, "actions": [...]}"""
    from anthropic import Anthropic
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("The hub has no ANTHROPIC_API_KEY.")
    client = Anthropic(api_key=key)
    msgs = [{"role": m["role"], "content": str(m["content"])[:8000]} for m in history[-20:]
            if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()]
    if not msgs or msgs[-1]["role"] != "user":
        raise ValueError("Send a message first.")
    actions = []
    for _ in range(MAX_ROUNDS):
        resp = claude_model.create(client, MODEL, max_tokens=1500, system=_system(), tools=_tools(), messages=msgs)
        msgs.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]})
        uses = [b for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            return {"reply": text or "(no reply)", "actions": actions}
        results = []
        for u in uses:
            try:
                out = _call(u.name, u.input, author)
                results.append({"type": "tool_result", "tool_use_id": u.id,
                                "content": mcp._text(out)[:20000]})
                actions.append({"tool": u.name, "ok": True})
            except Exception as e:
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": "Error: %s" % e,
                                "is_error": True})
                actions.append({"tool": u.name, "ok": False, "error": str(e)[:200]})
        msgs.append({"role": "user", "content": results})
    return {"reply": "I couldn't finish that in one go; try asking more narrowly.", "actions": actions}
