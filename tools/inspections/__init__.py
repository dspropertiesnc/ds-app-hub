"""Inspections (/inspections/): RentCheck report automation.

  1. Flag alerts: every finished RentCheck inspection with Poor/Fair items, comments or maintenance flags
     posts once to Slack #maintenance with @channel.
  2. Report sharing: RentCheck's synced PDFs get shared in Rentvine by the D&S rule (see rules.py), with
     Rentvine's notification emails off.
  3. MCP endpoint (/inspections/mcp/<token>) so Claude can read inspections and run the same actions.
  4. New-property data (newprop.py), move-in inspections (movein.py), the inspection schedule (schedule.py)
     and inspection appointments with Google Calendar, texts and reminders (appts.py, gcal.py).

Everything runs from the dashboard first. The hourly run and live sharing are switches on the dashboard,
off/preview until each piece is confirmed on the live accounts.
"""
import datetime, json
from flask import Blueprint, request, jsonify, render_template, Response, redirect
from . import store, pipeline, rentcheck, rv, slack, mcp, schedule, contact, movein, assistant, newprop, appts, gcal, msgtemplates, rcwalk, stuck, backfill, offers

bp = Blueprint("inspections", __name__, url_prefix="/inspections", template_folder="templates")

META = {"name": "Inspections",
        "desc": "Everything for inspections in one place: today's visits, the due schedule and route planner, "
                "booking or texting tenants a few time windows to pick from, the calendar, and the RentCheck "
                "automation.",
        "url": "/inspections/", "group": "Maintenance & Turns", "icon": "\U0001F50E", "ready": True}

# Old tiles: kept importable, no longer shown on the hub (the Inspections app has Schedule and Calendar tabs).
SCHEDULE_META = dict(META, name="Inspection Schedule", url="/inspections/schedule")
APPOINTMENTS_META = dict(META, name="Inspection Appointments", url="/inspections/calendar")

store.init()
# pipeline.start_scheduler() runs from app.py on the first request in each worker (not here at import).


def _err(e, code=400):
    return jsonify({"error": str(e)}), code


@bp.route("/")
def page():
    return render_template("today.html", tab="today")


@bp.route("/automation")
def automation_page():
    return render_template("inspections.html", tab="automation")


@bp.route("/settings")
def settings_page():
    return render_template("settings.html", tab="settings")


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


# ---------- backfill: missing unit data from past inspections ----------
@bp.route("/api/backfill")
def api_backfill():
    try:
        out = backfill.summary()
        status = request.args.get("status")
        rs = backfill.rows(status.split(",") if status else None)
        out["rows"] = [{k: r.get(k) for k in ("unit_id", "property_id", "address", "status", "missing", "inspections",
                                              "proposal", "applied", "detail", "updated")} for r in rs]
        return jsonify(out)
    except Exception as e:
        return _err(e)


@bp.route("/api/backfill/start", methods=["POST"])
def api_backfill_start():
    d = request.get_json(silent=True) or {}
    try:
        ok = backfill.start(d.get("step") or "check", by=d.get("author") or "dashboard", unit_ids=d.get("unit_ids"))
    except Exception as e:
        return _err(e)
    return jsonify({"started": ok}), (200 if ok else 409)


@bp.route("/api/backfill/then-write", methods=["POST"])
def api_backfill_then_write():
    d = request.get_json(silent=True) or {}
    return jsonify({"then": backfill.then_write(bool(d.get("on", True)))})


@bp.route("/api/backfill/stop", methods=["POST"])
def api_backfill_stop():
    return jsonify({"stopping": backfill.stop()})


@bp.route("/api/backfill/apply-unit", methods=["POST"])
def api_backfill_apply_unit():
    d = request.get_json(silent=True) or {}
    r = backfill.row(d.get("unit_id"))
    if not r or r.get("status") not in ("ready", "undone", "partial") or not r.get("proposal"):
        return _err("That unit has nothing ready to write")
    try:
        return jsonify(backfill.apply_unit(r["unit_id"], d.get("author") or "dashboard"))
    except Exception as e:
        return _err(e)


@bp.route("/api/backfill/repair", methods=["POST"])
def api_backfill_repair():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify([backfill.repair_unit(u, dry=d.get("dry", True)) for u in d.get("unit_ids") or []])
    except Exception as e:
        return _err(e)


@bp.route("/api/backfill/undo", methods=["POST"])
def api_backfill_undo():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(backfill.undo_unit(d.get("unit_id"), d.get("author") or "dashboard"))
    except Exception as e:
        return _err(e)


@bp.route("/api/backfill/skip", methods=["POST"])
def api_backfill_skip():
    d = request.get_json(silent=True) or {}
    r = backfill.row(d.get("unit_id"))
    if not r:
        return _err("Unknown unit")
    backfill._save(r["unit_id"], status="skipped" if d.get("on", True) else "ready")
    return jsonify({"ok": True})


@bp.route("/api/backfill/extra-fields", methods=["POST"])
def api_backfill_extra_fields():
    d = request.get_json(silent=True) or {}
    names = [str(x).strip() for x in d.get("fields") or [] if str(x).strip()]
    store.set("backfill_extra_fields", json.dumps(names))
    return jsonify({"extra_fields": backfill.extra_fields()})


# ---------- appointments ----------
def _who():
    return (request.get_json(silent=True) or {}).get("author") or "staff"


@bp.route("/calendar")
def calendar_page():
    return render_template("calendar.html", tab="calendar")


@bp.route("/appointments")
def appointments_page():   # old link: the Calendar tab took its place
    qs = request.query_string.decode()
    return redirect("/inspections/calendar" + ("?" + qs if qs else ""))


@bp.route("/unit-data")
def unitdata_page():
    return render_template("unitdata.html", tab="settings")


@bp.route("/api/appointments")
def api_appointments():
    frm = request.args.get("from") or (appts.now().date() - datetime.timedelta(days=1)).isoformat()
    to = request.args.get("to") or (appts.now().date() + datetime.timedelta(days=60)).isoformat()
    rows = store.appointments(start_from=frm + "T00:00:00", start_to=to + "T23:59:59")
    for r in rows:
        r["link"] = appts.link(r)
        r.pop("token", None)
    return jsonify({"appointments": rows, "staff": store.staff(), "kinds": appts.KINDS,
                    "default_minutes": appts.DEFAULT_MINUTES, "key_notice_hours": appts.KEY_NOTICE_HOURS,
                    "calendar": {"connected": gcal.configured(), "problem": gcal.problem(), "user": gcal.user(),
                                 "calendar_id": store.get("gcal_calendar_id")},
                    "can_text": contact.quo_configured(), "now": appts.now().isoformat()})


@bp.route("/api/appointments/lease/<lease_id>")
def api_appointment_lease(lease_id):
    try:
        f = appts.lease_facts(lease_id)
    except Exception as e:
        return _err(e)
    return jsonify({"address": f["address"], "tenants": f["tenants"], "pets": f["pets"],
                    "key_entry_blockers": appts.key_entry_blockers(f),
                    "open": [a for a in store.appointments(lease_id=lease_id, statuses=list(appts.OPEN))]})


@bp.route("/api/appointments/book", methods=["POST"])
def api_appointment_book():
    d = request.get_json(silent=True) or {}
    try:
        a = appts.book(d.get("lease_id"), d.get("date"), d.get("time"), d.get("staff_id"), d.get("kind") or
                       "Routine maintenance walkthrough", d.get("minutes"), d.get("end_time"), bool(d.get("key_entry")),
                       d.get("notes") or "", d.get("notify", True) is not False, bool(d.get("force")), _who(),
                       pets_ok=bool(d.get("pets_ok")))
        a.pop("token", None)
        return jsonify(a)
    except Exception as e:
        return _err(e)


@bp.route("/api/appointments/<int:appt_id>/rentcheck", methods=["POST"])
def api_appt_rentcheck(appt_id):
    """Try the RentCheck step again (create the walkthrough or move its due date) for one booking."""
    if not store.appointment(appt_id):
        return jsonify({"error": "Appointment not found"}), 404
    return jsonify({"result": appts._rentcheck_work(appt_id)})


@bp.route("/api/appointments/key-entry", methods=["POST"])
def api_key_entry():
    """Several homes, one day, key entry. preview=true returns the plan without booking or texting."""
    d = request.get_json(silent=True) or {}
    args = dict(lease_ids=d.get("lease_ids") or [], date=d.get("date"), start_time=d.get("start_time") or "09:00",
                window_hours=d.get("window_hours") or 3, per_window=d.get("per_window") or 4,
                order=d.get("order") or "route")
    try:
        if d.get("preview"):
            return jsonify({"plan": appts.plan_key_entry(**args), "notice_hours": appts.KEY_NOTICE_HOURS})
        return jsonify(appts.book_key_entry(staff_id=d.get("staff_id"), kind=d.get("kind") or
                                            "Routine maintenance walkthrough", notes=d.get("notes") or "",
                                            notify=d.get("notify", True) is not False,
                                            pets_ok=bool(d.get("pets_ok")), author=_who(), **args))
    except Exception as e:
        return _err(e)


@bp.route("/api/appointments/<int:appt_id>/reschedule", methods=["POST"])
def api_appointment_reschedule(appt_id):
    d = request.get_json(silent=True) or {}
    try:
        a = appts.reschedule(appt_id, d.get("date"), d.get("time"), d.get("staff_id"), d.get("minutes"),
                             d.get("end_time"), d.get("key_entry"), d.get("notify", True) is not False,
                             bool(d.get("force")), _who())
        a.pop("token", None)
        return jsonify(a)
    except Exception as e:
        return _err(e)


@bp.route("/api/appointments/<int:appt_id>/cancel", methods=["POST"])
def api_appointment_cancel(appt_id):
    d = request.get_json(silent=True) or {}
    try:
        a = appts.cancel(appt_id, d.get("reason") or "", d.get("notify", True) is not False, _who())
        a.pop("token", None)
        return jsonify(a)
    except Exception as e:
        return _err(e)


@bp.route("/api/appointments/<int:appt_id>/status", methods=["POST"])
def api_appointment_status(appt_id):
    d = request.get_json(silent=True) or {}
    try:
        a = appts.set_status(appt_id, d.get("status"), _who())
        a.pop("token", None)
        return jsonify(a)
    except Exception as e:
        return _err(e)


@bp.route("/api/staff", methods=["POST"])
def api_staff():
    d = request.get_json(silent=True) or {}
    rows = store.save_staff(d.get("staff") or [])
    store.log("appointments", "Updated the inspector list (%s)" % ", ".join(r["name"] for r in rows))
    return jsonify({"staff": rows})


@bp.route("/api/calendar/check", methods=["POST"])
def api_calendar_check():
    try:
        return jsonify(gcal.check())
    except Exception as e:
        return _err(e)


# public: the link in the tenant's texts (no hub sign-in; the token is the key)
@bp.route("/visit/<token>", methods=["GET", "POST"])
def visit(token):
    if request.method == "POST":
        d = request.get_json(silent=True) or request.form
        try:
            appts.tenant_request(token, d.get("what"), d.get("message") or "")
            return jsonify({"ok": True})
        except Exception as e:
            return _err(e)
    a = store.appointment(token=token)
    if not a:
        return render_template("visit.html", appt=None), 404
    start, end = appts._dt(a["start"]), appts._dt(a["end"])
    return render_template("visit.html", appt=a, day=appts.fmt_day(start), at=appts.fmt_time(start),
                           until=appts.short_time(end), since=appts.short_time(start), past=start < appts.now())


# public: the time-options link in the tenant's text (no hub sign-in; the token is the key)
@bp.route("/pick/<token>", methods=["GET", "POST"])
def pick(token):
    if request.method == "POST":
        d = request.get_json(silent=True) or request.form
        try:
            if d.get("none"):
                offers.none_work(token, d.get("message") or "")
                return jsonify({"ok": True})
            o, a = offers.choose(token, d.get("window") or "")
            s, e = appts._dt(a["start"]), appts._dt(a["end"])
            return jsonify({"ok": True, "day": appts.fmt_day(s), "from": appts.short_time(s),
                            "to": appts.short_time(e)})
        except Exception as e:
            return _err(e)
    o = store.offer(token=token)
    if not o:
        return render_template("pick.html", offer=None), 404
    ws = offers.windows_for(o)
    ctx = {"offer": o, "windows": ws, "open_windows": any(w["state"] == "open" for w in ws),
           "pets": offers._pets(o["lease_id"]) if o["status"] in offers.OPEN else False}
    if o["status"] == "booked" and o.get("appt_id"):
        a = store.appointment(o["appt_id"])
        if a:
            s, e = appts._dt(a["start"]), appts._dt(a["end"])
            ctx.update(appt=a, booked_day=appts.fmt_day(s), booked_from=appts.short_time(s),
                       booked_to=appts.short_time(e), visit_link=appts.link(a))
    return render_template("pick.html", **ctx)


# ---------- the app's light data: homes for the scheduler, Today, the red count ----------
@bp.route("/api/homes")
def api_homes():
    data = schedule.load() or {"rows": []}
    skips = store.schedule_skips()
    order = {"overdue": 0, "soon": 1, "ok": 2, "done": 3}
    rows = [r for r in data.get("rows", []) if not schedule.is_skipped(r["address"], skips)]
    rows.sort(key=lambda r: (order.get(r.get("status"), 9), str(r.get("due") or "")))
    return jsonify({"homes": [{"lease_id": r["lease_id"], "address": r["address"], "status": r.get("status"),
                               "due": r.get("due"), "tenants": [t.get("name") for t in r.get("tenants") or []
                                                                if not t.get("cosigner")],
                               "pets": bool(r.get("pets"))} for r in rows], "built": data.get("built")})


def _today_data():
    from . import offers as _o
    today = appts.now().date()
    data = schedule.load() or {"rows": []}
    skips = store.schedule_skips()
    rows = [r for r in data.get("rows", []) if not schedule.is_skipped(r["address"], skips)]
    booked = appts.upcoming_by_lease()
    offered = _o.by_lease()
    counts = {k: sum(1 for r in rows if r.get("status") == k) for k in ("overdue", "soon", "ok", "done")}
    unplanned = [r for r in rows if r.get("status") in ("overdue", "soon") and r["lease_id"] not in booked
                 and r["lease_id"] not in offered]
    ap = store.appointments(start_from=(today - datetime.timedelta(days=1)).isoformat() + "T00:00:00",
                            start_to=(today + datetime.timedelta(days=8)).isoformat() + "T00:00:00")
    for a in ap:
        a["link"] = appts.link(a)
        a.pop("token", None)
    requests_ = [a for a in ap if a["status"] in ("reschedule_requested", "cancel_requested")]
    all_offers = _o.active()
    attention = [o for o in all_offers if o["status"] in _o.ATTENTION]
    waiting = [o for o in all_offers if o["status"] == "open"]
    cal_errors = [a for a in ap if a["status"] == "scheduled" and a.get("calendar_error") and
                  appts._dt(a["start"]).date() >= today]
    past_open = [a for a in ap if a["status"] == "scheduled" and appts._dt(a["end"]) < appts.now()]
    rc_errors = [a for a in ap if a["status"] in appts.OPEN and a.get("rentcheck_error") and
                 appts._dt(a["end"]) >= appts.now()]
    return {"now": appts.now().isoformat(), "counts": counts, "built": data.get("built"),
            "unplanned": [{"lease_id": r["lease_id"], "address": r["address"], "status": r["status"], "due": r.get("due"),
                           "last": r.get("last_date") or r.get("last"), "tenants": [t.get("name") for t in r.get("tenants") or []
                                                                                    if not t.get("cosigner")]}
                          for r in unplanned],
            "appointments": ap, "requests": requests_, "attention": attention, "waiting": waiting,
            "calendar_errors": cal_errors, "past_open": past_open, "rc_errors": rc_errors, "staff": store.staff()}


@bp.route("/api/today")
def api_today():
    return jsonify(_today_data())


@bp.route("/api/today/count")
def api_today_count():
    try:
        d = _today_data()
        n = len(d["requests"]) + len(d["attention"]) + len(d["calendar_errors"]) + len(d["past_open"]) + \
            len(d["rc_errors"])
    except Exception:
        n = 0
    return jsonify({"count": n})


@bp.route("/api/offers/preview", methods=["POST"])
def api_offers_preview():
    d = request.get_json(silent=True) or {}
    try:
        wins = offers.parse_windows(d.get("windows") or [])
    except Exception as e:
        return _err(e)
    f = appts.lease_facts(d.get("lease_id"))
    o = {"id": 0, "token": "your-link", "address": f.get("address") or "", "tenants": f.get("tenants") or [],
         "windows": wins}
    ctx = {"first_names": msgtemplates.first_names(o["tenants"]), "address": o["address"], "link": offers.link(o),
           "options": "; ".join(offers.fmt_window(w) for w in wins)}
    return jsonify({"text": msgtemplates.render(msgtemplates.get("offer_text"), ctx,
                                                pets=bool(f.get("pets") or f.get("pet_notes")))})


# ---------- time options (staff) ----------
@bp.route("/api/offers")
def api_offers():
    return jsonify({"offers": offers.active(), "cap": offers.CAP})


@bp.route("/api/offers/send", methods=["POST"])
def api_offers_send():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(offers.send(d.get("lease_ids") or [], d.get("windows") or [], d.get("staff_id") or "",
                                   kind=d.get("kind") or "Routine maintenance walkthrough", cap=d.get("cap"),
                                   notes=d.get("notes") or "", notify=d.get("notify", True) is not False,
                                   author=d.get("author") or ""))
    except Exception as e:
        return _err(e)


@bp.route("/api/offers/<int:offer_id>/<action>", methods=["POST"])
def api_offer_action(offer_id, action):
    d = request.get_json(silent=True) or {}
    try:
        if action == "cancel":
            return jsonify(offers.summary(offers.cancel(offer_id, d.get("author") or "")))
        if action == "resend":
            return jsonify(offers.summary(offers.resend(offer_id, d.get("author") or "")))
        return _err("Unknown action")
    except Exception as e:
        return _err(e)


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
    return render_template("schedule.html", tab="schedule")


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
    data["email_from"] = contact.EMAIL_FROM
    data["note_kinds"] = store.NOTE_KINDS
    data["job"] = pipeline.job_status()
    try:
        data["appointments"] = appts.upcoming_by_lease()
    except Exception:
        data["appointments"] = {}
    try:
        data["offers"] = offers.by_lease()
    except Exception:
        data["offers"] = {}
    try:
        index = rcwalk.open_inspections()
        for r in rows:
            r["rentcheck"] = rcwalk.for_row(r, index)
        data["rentcheck_ok"] = True
    except Exception as e:
        data["rentcheck_ok"] = False
        data["rentcheck_error"] = str(e)[:200]
    data["staff"] = store.staff()
    return jsonify(data)


@bp.route("/api/schedule/rentcheck", methods=["POST"])
def api_schedule_rentcheck():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(rcwalk.create_walkthrough(d.get("lease_id"), d.get("staff_id"), d.get("due_date"),
                                                 d.get("author") or ""))
    except Exception as e:
        store.log("schedule", "Couldn't create the RentCheck walkthrough: %s" % e, ok=False, ref=d.get("lease_id") or "")
        return _err(e)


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


# ---------- started but not submitted (daily reminders to the inspector) ----------
@bp.route("/api/stuck")
def api_stuck():
    try:
        items = stuck.find()
    except Exception as e:
        return _err(e)
    return jsonify({"items": items, "settings": stuck.settings(), "last_sent": store.get("stuck_last_sent")})


@bp.route("/api/stuck/settings", methods=["POST"])
def api_stuck_settings():
    d = request.get_json(silent=True) or {}
    allowed = {"channels": ("both", "email", "text", "off"), "days": ("weekdays", "daily")}
    for k, ok in allowed.items():
        if k in d:
            if d[k] not in ok:
                return _err("%s must be one of %s" % (k, ", ".join(ok)))
            store.set("stuck_" + k, d[k])
    if "hour" in d:
        h = int(d["hour"])
        if not 5 <= h <= 18:
            return _err("hour must be between 5 and 18")
        store.set("stuck_hour", str(h))
    store.log("reminders", "Reminder settings: %s" % json.dumps(stuck.settings()))
    return jsonify(stuck.settings())


@bp.route("/api/stuck/ignore", methods=["POST"])
def api_stuck_ignore():
    d = request.get_json(silent=True) or {}
    stuck.set_ignore(d.get("id"), bool(d.get("on", True)), d.get("author") or "", d.get("address") or "")
    return jsonify({"ok": True})


@bp.route("/api/stuck/send", methods=["POST"])
def api_stuck_send():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(stuck.send(force=True, only_inspector=d.get("inspector_id")))
    except Exception as e:
        return _err(e)


# ---------- message templates ----------
@bp.route("/templates")
def templates_page():
    return render_template("templates.html", tab="settings")


@bp.route("/api/templates", methods=["GET", "POST"])
def api_templates():
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        msgtemplates.save(d.get("templates") or {}, d.get("author") or "")
    return jsonify({"templates": msgtemplates.all_templates(), "defaults": msgtemplates.DEFAULTS,
                    "labels": msgtemplates.LABELS, "placeholders": msgtemplates.PLACEHOLDERS,
                    "email_from": contact.EMAIL_FROM, "can_email": contact.email_configured()})


def _walkthrough_messages(lease_id):
    r = contact.lease_recipients(lease_id)
    ctx = {"first_names": msgtemplates.first_names(r["tenants"]), "address": r["address"]}
    return r, {"text": msgtemplates.render(msgtemplates.get("walkthrough_text"), ctx, r["pets"]),
               "subject": msgtemplates.render(msgtemplates.get("walkthrough_email_subject"), ctx, r["pets"]),
               "email": msgtemplates.render(msgtemplates.get("walkthrough_email_body"), ctx, r["pets"])}


@bp.route("/api/templates/preview", methods=["POST"])
def api_templates_preview():
    d = request.get_json(silent=True) or {}
    try:
        r, msgs = _walkthrough_messages(d.get("lease_id"))
        return jsonify(dict(msgs, phones=r["phones"], emails=r["emails"], pets=r["pets"],
                            tenants=[t.get("name") for t in r["tenants"]]))
    except Exception as e:
        return _err(e)


@bp.route("/api/templates/test", methods=["POST"])
def api_templates_test():
    d = request.get_json(silent=True) or {}
    to = (d.get("to") or "").strip()
    if "@" not in to:
        return _err("Enter the email address to send the test to.")
    ctx = {"first_names": "Pat and Sam", "address": "1904 Hardie St"}
    try:
        contact.send_email([to], "[Test] " + msgtemplates.render(msgtemplates.get("walkthrough_email_subject"), ctx),
                           msgtemplates.render(msgtemplates.get("walkthrough_email_body"), ctx, bool(d.get("pets"))),
                           ref="template test")
        return jsonify({"ok": True, "from": contact.EMAIL_FROM})
    except Exception as e:
        return _err(e)


@bp.route("/api/contact/send", methods=["POST"])
def api_contact_send():
    """Text and/or email the tenants on a lease. Recipients come from the lease on the server (no co-signers)."""
    d = request.get_json(silent=True) or {}
    lease_id = d.get("lease_id")
    if not lease_id:
        return _err("lease_id is required")
    r = contact.lease_recipients(lease_id)
    out = {}
    if "text" in (d.get("channels") or []):
        try:
            out["text"] = {"ok": True, "to": contact.send_text(r["phones"], d.get("text") or "", ref=lease_id)}
        except Exception as e:
            store.log("contact", "Text failed: %s" % e, ok=False, ref=lease_id)
            out["text"] = {"ok": False, "error": str(e)}
    if "email" in (d.get("channels") or []):
        try:
            out["email"] = {"ok": True, "to": contact.send_email(r["emails"], d.get("subject") or "",
                                                                d.get("email") or "", ref=lease_id)}
        except Exception as e:
            store.log("contact", "Email failed: %s" % e, ok=False, ref=lease_id)
            out["email"] = {"ok": False, "error": str(e)}
    return jsonify(out)


@bp.route("/api/contact/text", methods=["POST"])
def api_contact_text():
    d = request.get_json(silent=True) or {}
    try:
        phones = contact.lease_recipients(d["lease_id"])["phones"] if d.get("lease_id") else (d.get("phones") or [])
        to = contact.send_text(phones, d.get("body") or "", ref=d.get("lease_id") or "")
        return jsonify({"ok": True, "to": to})
    except Exception as e:
        store.log("contact", "Text failed: %s" % e, ok=False, ref=d.get("lease_id") or "")
        return _err(e)


@bp.route("/api/contact/email", methods=["POST"])
def api_contact_email():
    d = request.get_json(silent=True) or {}
    try:
        emails = contact.lease_recipients(d["lease_id"])["emails"] if d.get("lease_id") else (d.get("emails") or [])
        to = contact.send_email(emails, d.get("subject") or "", d.get("body") or "", ref=d.get("lease_id") or "")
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
