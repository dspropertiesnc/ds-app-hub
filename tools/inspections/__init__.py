"""Inspections (/inspections/): RentCheck report automation.

  1. Flag alerts: every finished RentCheck inspection with Poor/Fair items, comments or maintenance flags
     posts once to Slack #maintenance with @channel.
  2. Report sharing: RentCheck's synced PDFs get shared in Rentvine by the D&S rule (see rules.py), with
     Rentvine's notification emails off.
  3. MCP endpoint (/inspections/mcp/<token>) so Claude can read inspections and run the same actions.
  (Next: new-property data -> Rentvine unit custom fields and appliances, with a review screen.)

Everything runs from the dashboard first. The hourly run and live sharing are switches on the dashboard,
off/preview until each piece is confirmed on the live accounts.
"""
from flask import Blueprint, request, jsonify, render_template, Response
from . import store, pipeline, rentcheck, rv, slack, mcp, schedule, contact, movein, assistant, newprop

bp = Blueprint("inspections", __name__, url_prefix="/inspections", template_folder="templates")

META = {"name": "Inspections",
        "desc": "RentCheck reports: flag alerts to #maintenance, owner/tenant sharing in Rentvine, and the "
                "activity log.",
        "url": "/inspections/", "group": "Maintenance & Turns", "icon": "\U0001F50E", "ready": True}

SCHEDULE_META = {"name": "Inspection Schedule",
                 "desc": "Every occupied unit's last and next walkthrough, overdue first. Tenants, pets and "
                         "occupants per lease, with text and email buttons.",
                 "url": "/inspections/schedule", "group": "Maintenance & Turns", "icon": "\U0001F4C5",
                 "ready": True}

store.init()
pipeline.start_scheduler()


def _err(e, code=400):
    return jsonify({"error": str(e)}), code


@bp.route("/")
def page():
    return render_template("inspections.html")


@bp.route("/api/status")
def api_status():
    st = pipeline.status()
    st["events"] = store.events(limit=int(request.args.get("limit", 80)))
    st["alerts"] = store.recent_alerts(30)
    st["shares"] = store.recent_shares(60)
    return jsonify(st)


@bp.route("/api/settings", methods=["POST"])
def api_settings():
    d = request.get_json(silent=True) or {}
    allowed = {"autorun": ("0", "1"), "alerts": ("0", "1"), "sharing_mode": ("off", "preview", "live"),
               "movein_mode": ("off", "preview", "live"), "newprop_mode": ("off", "review", "auto")}
    changed = []
    for k, ok in allowed.items():
        if k in d:
            v = str(d[k])
            if v not in ok:
                return _err("%s must be one of %s" % (k, ", ".join(ok)))
            if k == "sharing_mode" and v == "live" and not rv.share_path():
                return _err("Confirm the Rentvine sharing endpoint on a test file before going live.")
            store.set(k, v)
            changed.append("%s=%s" % (k, v))
    if changed:
        store.log("settings", "Changed " + ", ".join(changed))
    return jsonify(store.all_settings())


@bp.route("/api/job")
def api_job():
    return jsonify(pipeline.job_status())


@bp.route("/api/run", methods=["POST"])
def api_run():
    full = bool((request.get_json(silent=True) or {}).get("full_sharing"))
    ok = pipeline.start_job("run", lambda progress: pipeline.run_once("dashboard", full_sharing=full))
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/sharing/preview", methods=["POST"])
def api_sharing_preview():
    addr = (request.get_json(silent=True) or {}).get("address") or None

    def job(progress):
        plan = pipeline.plan_sharing(address=addr, progress=progress)
        res = {"reports": plan["reports"], "files": plan["files"], "changes": plan["changes"],
               "plan": pipeline._compact(plan)}
        store.log("sharing", "Checked %d reports%s: %d sharing change%s needed" % (
            plan["reports"], (" at " + addr) if addr else "", plan["changes"], "" if plan["changes"] == 1 else "s"))
        return res
    ok = pipeline.start_job("sharing preview", job)
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/sharing/apply", methods=["POST"])
def api_sharing_apply():
    addr = (request.get_json(silent=True) or {}).get("address") or None
    if store.get("sharing_mode") != "live":
        return _err("Switch sharing to live first.")
    ok = pipeline.start_job("sharing fix", lambda progress: pipeline.run_sharing(
        full=not addr, address=addr, progress=progress))
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/alerts/preview", methods=["POST"])
def api_alerts_preview():
    days = int((request.get_json(silent=True) or {}).get("days") or 7)

    def job(progress):
        progress("Reading RentCheck")
        # A preview looks back `days` regardless of the go-live date, and posts nothing.
        return pipeline.run_alerts(days=days, dry=True, since_override="2000-01-01")
    ok = pipeline.start_job("alert preview", job)
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/slack/test", methods=["POST"])
def api_slack_test():
    try:
        ts = slack.test_message()
        store.log("slack", "Sent a test message to #maintenance")
        return jsonify({"ok": True, "ts": ts})
    except Exception as e:
        store.log("slack", "Slack test failed: %s" % e, ok=False)
        return _err(e)


@bp.route("/api/share-path/test", methods=["POST"])
def api_share_path_test():
    """Find the Rentvine endpoint that changes an attachment's sharing, on one test file, and save it.

    Body: {file_id, attachment_id, owner: bool, tenant: bool, path?: "POST /files/attachments/{id}"}
    Tries the given path (or each candidate) until a re-read shows the requested sharing.
    """
    d = request.get_json(silent=True) or {}
    try:
        fid, aid = int(d["file_id"]), int(d["attachment_id"])
    except (KeyError, TypeError, ValueError):
        return _err("file_id and attachment_id are required")
    owner, tenant = bool(d.get("owner")), bool(d.get("tenant"))
    tried = []
    for spec in ([d["path"]] if d.get("path") else list(rv.CANDIDATE_PATHS)):
        try:
            rv.set_sharing(aid, owner, tenant, path=spec)
            if rv.verify(aid, fid, owner, tenant):
                store.set("share_path", spec)
                store.log("sharing", "Confirmed the Rentvine sharing endpoint (%s) on file %s" % (spec, fid))
                return jsonify({"ok": True, "path": spec, "tried": tried})
            tried.append({"path": spec, "result": "accepted but sharing didn't change"})
        except Exception as e:
            tried.append({"path": spec, "result": str(e)[:200]})
    return jsonify({"ok": False, "tried": tried}), 400


@bp.route("/api/rentcheck/probe")
def api_rentcheck_probe():
    params = {k: v for k, v in request.args.items() if k not in ("path", "raw")}
    try:
        return jsonify(rentcheck.probe(request.args.get("path", ""), params, raw=request.args.get("raw") == "1"))
    except Exception as e:
        return _err(e)


@bp.route("/api/rentvine/probe")
def api_rentvine_probe():
    params = {k: v for k, v in request.args.items() if k != "path"}
    try:
        return jsonify(rv.probe(request.args.get("path", ""), params))
    except Exception as e:
        return _err(e)


# ---------- move-in inspections ----------
@bp.route("/api/movein")
def api_movein():
    st = movein.status()
    st["connected"] = rentcheck.configured()
    st["overrides"] = store.movein_overrides(limit=40)
    return jsonify(st)


@bp.route("/api/movein/preview", methods=["POST"])
def api_movein_preview():
    try:
        return jsonify({"ok": True, "rows": movein.plan()})
    except Exception as e:
        return _err(e)


@bp.route("/api/movein/create", methods=["POST"])
def api_movein_create():
    """Create the missing move-in inspections now (staff clicked 'Create now')."""
    try:
        r = movein.run(live=True)
        return jsonify({"ok": True, "created": r.get("created", 0), "failed": r.get("failed", []),
                        "rows": r.get("planned", [])})
    except Exception as e:
        store.log("movein", "Creating move-in inspections failed: %s" % e, ok=False)
        return _err(e)


@bp.route("/api/movein/override", methods=["POST"])
def api_movein_override():
    d = request.get_json(silent=True) or {}
    try:
        if d.get("cancel"):
            store.update_movein_override(d["cancel"], "cancelled", detail="Cancelled on the dashboard")
            store.log("movein", "Cancelled move-in exception %s" % d["cancel"])
            return jsonify({"ok": True})
        return jsonify({"ok": True, "override": movein.add_override(d.get("address"), d.get("due_date"),
                                                                     d.get("invite_date"), d.get("note") or "",
                                                                     d.get("author") or "")})
    except Exception as e:
        return _err(e)


# ---------- new-property data (filters, water shutoff, appliances -> Rentvine) ----------
@bp.route("/api/newprop")
def api_newprop():
    rows = store.newprops(limit=30)
    return jsonify({"mode": newprop.mode(), "reviews": rows,
                    "applied": sum(1 for r in rows if r["status"] in ("applied", "partial")),
                    "model": newprop.MODEL})


@bp.route("/api/newprop/scan", methods=["POST"])
def api_newprop_scan():
    ok = pipeline.start_job("new property", lambda progress: newprop.run())
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/newprop/reread", methods=["POST"])
def api_newprop_reread():
    d = request.get_json(silent=True) or {}
    rev = store.newprop_for(d.get("inspection_id"))
    if not rev:
        return _err("Unknown inspection")

    def job(progress):
        rows = [r for r in rentcheck.list_inspections(search=rev["address"].split(",")[0], page_size=25,
                                                      max_pages=1) if r.get("id") == rev["inspection_id"]]
        if not rows:
            raise RuntimeError("Couldn't find that inspection in RentCheck.")
        out = newprop.process(rows[0], force=True)
        return {"status": out["status"], "address": out["address"]}
    ok = pipeline.start_job("new property", job)
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/newprop/apply", methods=["POST"])
def api_newprop_apply():
    d = request.get_json(silent=True) or {}
    rev = store.newprop_for(d.get("inspection_id"))
    if not rev or not rev.get("proposal"):
        return _err("Nothing to apply for that inspection")
    try:
        return jsonify(newprop.apply(rev, only={"fields": d.get("fields") or [],
                                                 "appliances": d.get("appliances") or []},
                                     author=d.get("author") or "dashboard"))
    except Exception as e:
        store.log("newprop", "Applying %s failed: %s" % (rev["address"], e), ok=False, ref=rev["inspection_id"])
        return _err(e)


@bp.route("/api/newprop/dismiss", methods=["POST"])
def api_newprop_dismiss():
    d = request.get_json(silent=True) or {}
    rev = store.newprop_for(d.get("inspection_id"))
    if not rev:
        return _err("Unknown inspection")
    store.update_newprop(rev["inspection_id"], status="dismissed")
    store.log("newprop", "Dismissed the Rentvine data for %s" % rev["address"], ref=rev["inspection_id"])
    return jsonify({"ok": True})


# ---------- Ask Claude ----------
@bp.route("/api/chat", methods=["POST"])
def api_chat():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(assistant.chat(d.get("messages") or [], d.get("author") or ""))
    except Exception as e:
        return _err(e)


# ---------- inspection schedule ----------
@bp.route("/schedule")
def schedule_page():
    return render_template("schedule.html")


@bp.route("/api/schedule")
def api_schedule():
    data = schedule.load() or {"rows": [], "built": None, "counts": {}}
    notes = store.notes_by_lease()
    skips = store.schedule_skips()
    rows = [r for r in data.get("rows", []) if not schedule.is_skipped(r["address"], skips)]
    for r in rows:
        r["notes"] = notes.get(r["lease_id"], [])
    data["rows"] = rows
    data["counts"] = {k: sum(1 for r in rows if r["status"] == k) for k in ("overdue", "soon", "ok", "done")}
    data["skipped"] = skips
    data["can_text"] = contact.quo_configured()
    data["can_email"] = contact.email_configured()
    data["note_kinds"] = store.NOTE_KINDS
    data["job"] = pipeline.job_status()
    return jsonify(data)


@bp.route("/api/schedule/refresh", methods=["POST"])
def api_schedule_refresh():
    ok = pipeline.start_job("schedule", lambda progress: schedule.build(progress=progress))
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/schedule/skip", methods=["POST"])
def api_schedule_skip():
    d = request.get_json(silent=True) or {}
    addr = (d.get("address") or "").strip()
    if not addr:
        return _err("address is required")
    if d.get("undo"):
        store.unskip_unit(addr)
    else:
        store.skip_unit(addr, d.get("reason") or "", d.get("author") or "")
    return jsonify({"ok": True, "skipped": store.schedule_skips()})


@bp.route("/api/notes", methods=["POST"])
def api_notes():
    d = request.get_json(silent=True) or {}
    if not d.get("lease_id") or not (d.get("text") or "").strip():
        return _err("lease_id and text are required")
    store.add_note(d["lease_id"], d.get("address") or "", d.get("kind") or "note", d["text"], d.get("author") or "")
    return jsonify({"ok": True, "notes": store.notes_by_lease().get(str(d["lease_id"]), [])})


@bp.route("/api/contact/text", methods=["POST"])
def api_contact_text():
    d = request.get_json(silent=True) or {}
    try:
        to = contact.send_text(d.get("phones") or [], d.get("body") or "", ref=d.get("lease_id") or "")
        return jsonify({"ok": True, "to": to})
    except Exception as e:
        store.log("contact", "Text failed: %s" % e, ok=False, ref=d.get("lease_id") or "")
        return _err(e)


@bp.route("/api/contact/email", methods=["POST"])
def api_contact_email():
    d = request.get_json(silent=True) or {}
    try:
        to = contact.send_email(d.get("emails") or [], d.get("subject") or "", d.get("body") or "",
                                ref=d.get("lease_id") or "")
        return jsonify({"ok": True, "to": to})
    except Exception as e:
        store.log("contact", "Email failed: %s" % e, ok=False, ref=d.get("lease_id") or "")
        return _err(e)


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
