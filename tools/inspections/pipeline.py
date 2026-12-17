"""The automation: flag alerts (RentCheck -> Slack) and report sharing (Rentvine portals).

run_once() is what the hourly background run, the dashboard's "Run now" and the MCP all call.
Long jobs (a full sharing backfill) run in a background thread; job_status() reports progress.
"""
import datetime, json, os, threading, time, traceback
from . import store, rules, rentcheck, rv, slack

_run_lock = threading.Lock()
_job = {"kind": None, "started": None, "progress": "", "done": True, "result": None, "error": None}
_job_lock = threading.Lock()


def _today():
    return datetime.date.today().isoformat()


def status():
    s = store.all_settings()
    return {
        "rentcheck": rentcheck.configured(),
        "rentcheck_missing": rentcheck.missing(),
        "rentvine": rv.configured(),
        "slack": slack.configured(),
        "persistent": store.persistent(),
        "settings": s,
        "share_path": rv.share_path(),
        "job": job_status(),
    }


# ---------- flag alerts ----------
def run_alerts(days=14, dry=False, since_override=None):
    """Post one #maintenance message per newly finished inspection that has flagged items."""
    if store.get("alerts") != "1" and not dry:
        return {"skipped": "alerts are switched off"}
    if not rentcheck.configured():
        return {"skipped": "RentCheck isn't connected"}
    if not slack.configured() and not dry:
        return {"skipped": "Slack isn't connected"}
    since = since_override or store.get("alerts_since")
    if not since:
        # First run: start from today so the team isn't flooded with every past report.
        since = _today()
        store.set("alerts_since", since)
    start = max(since, (datetime.date.today() - datetime.timedelta(days=days)).isoformat())
    rows = rentcheck.list_inspections(completed_from=start)
    posted, clean, errors, previews = 0, 0, [], []
    for row in rows:
        insp = rentcheck.summary(row)
        if not insp.get("id") or store.alerted(insp["id"]):
            continue
        try:
            items = rules.flagged_items(rentcheck.features(insp["id"]))
            if dry:
                previews.append({"inspection": insp, "items": items, "text": slack.format_alert(insp, items)})
                continue
            ts = slack.post_alert(insp, items) if items else ""
            store.mark_alerted(insp["id"], insp["address"], insp["template"], len(items), ts)
            if items:
                posted += 1
                store.log("alert", "Posted %d flagged item%s for %s (%s)" % (
                    len(items), "" if len(items) == 1 else "s", insp["address"], insp["template"]),
                    ref=insp["id"], detail={"items": items, "url": insp["url"]})
            else:
                clean += 1
        except Exception as e:
            errors.append("%s: %s" % (insp.get("address") or insp.get("id"), e))
            store.log("alert", "Couldn't process %s: %s" % (insp.get("address") or insp.get("id"), e), ok=False,
                      ref=insp.get("id"))
    out = {"checked": len(rows), "posted": posted, "no_flags": clean, "errors": errors}
    if dry:
        out["previews"] = previews
    return out


# ---------- report sharing ----------
def plan_sharing(since=None, address=None, progress=None):
    """What the sharing rule would change. Reads only."""
    files = rv.inspection_files(since=since)
    if address:
        a = address.lower().strip()
        files = [f for f in files if a in f["parsed"]["address"].lower()]
    families_with_final = {rules.report_family(f["parsed"]) for f in files if f["parsed"]["final"]}
    groups = {}
    for f in files:
        groups.setdefault(rules.report_key(f["parsed"]), []).append(f)
    plans = []
    for i, (key, copies) in enumerate(groups.items()):
        if progress:
            progress("Reading %d of %d reports" % (i + 1, len(groups)))
        parsed = copies[0]["parsed"]
        atts = []
        for c in copies:
            atts.extend(rv.attachments(c["file_id"]))
        changes, notes = rules.plan_report(parsed, atts,
                                           has_final_version=rules.report_family(parsed) in families_with_final)
        if changes or notes:
            plans.append({"title": copies[0]["title"], "parsed": parsed, "changes": changes, "notes": notes})
    return {"reports": len(groups), "files": len(files), "plans": plans,
            "changes": sum(len(p["changes"]) for p in plans)}


def apply_sharing(plan, progress=None):
    """Make the planned changes in Rentvine (live mode only), verifying each one."""
    if store.get("sharing_mode") != "live":
        return {"skipped": "sharing is in %s mode" % store.get("sharing_mode")}
    done, failed = 0, []
    total = sum(len(p["changes"]) for p in plan["plans"])
    n = 0
    for p in plan["plans"]:
        for ch in p["changes"]:
            n += 1
            if progress:
                progress("Updating %d of %d" % (n, total))
            try:
                rv.set_sharing(ch["attachment_id"], ch["owner"], ch["tenant"])
                if not rv.verify(ch["attachment_id"], ch["file_id"], ch["owner"], ch["tenant"]):
                    raise RuntimeError("Rentvine accepted the change but the file still shows the old sharing")
                store.record_share(ch, p["title"], True)
                done += 1
            except Exception as e:
                store.record_share(ch, p["title"], False, str(e))
                failed.append("%s: %s" % (p["title"], e))
                if len(failed) >= 5 and done == 0:
                    failed.append("Stopped after 5 failures in a row.")
                    return {"done": done, "failed": failed}
            time.sleep(0.05)
    return {"done": done, "failed": failed}


def run_sharing(full=False, address=None, progress=None):
    mode = store.get("sharing_mode")
    if mode == "off":
        return {"skipped": "sharing is switched off"}
    if not rv.configured():
        return {"skipped": "Rentvine isn't connected"}
    since = None
    if not full and not address:
        since = (datetime.datetime.utcnow() - datetime.timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
    plan = plan_sharing(since=since, address=address, progress=progress)
    out = {"mode": mode, "reports": plan["reports"], "changes": plan["changes"]}
    if mode == "preview" or not plan["changes"]:
        if plan["changes"]:
            store.log("sharing", "Preview: %d sharing change%s across %d report%s" % (
                plan["changes"], "" if plan["changes"] == 1 else "s", len(plan["plans"]),
                "" if len(plan["plans"]) == 1 else "s"), detail=_compact(plan))
        out["plan"] = _compact(plan)
        return out
    res = apply_sharing(plan, progress=progress)
    out.update(res)
    store.log("sharing", "Updated sharing on %d file cop%s%s" % (
        res.get("done", 0), "y" if res.get("done") == 1 else "ies",
        (", %d failed" % len(res["failed"])) if res.get("failed") else ""),
        ok=not res.get("failed"), detail={"plan": _compact(plan), "failed": res.get("failed")})
    return out


def _compact(plan):
    rows = []
    for p in plan["plans"]:
        rows.append({"title": p["title"], "notes": p["notes"], "changes": [
            {"attachment_id": c["attachment_id"], "file_id": c["file_id"],
             "on": {7: "unit", 4: "lease", 6: "property"}.get(c["object_type_id"], str(c["object_type_id"])),
             "owner": [c["owner_was"], c["owner"]], "tenant": [c["tenant_was"], c["tenant"]]}
            for c in p["changes"]]})
    return rows


# ---------- one full run ----------
def _compact_run(out):
    d = {}
    for k, v in out.items():
        if k == "sharing" and isinstance(v, dict) and "plan" in v:
            continue
        if k == "movein" and isinstance(v, dict) and "planned" in v:
            v = dict(v, planned=[{x: r.get(x) for x in ("address", "start", "invite", "due", "action", "reason")}
                                 for r in v["planned"]])
        d[k] = v
    return d



def run_once(trigger="manual", full_sharing=False):
    if not _run_lock.acquire(blocking=False):
        return {"skipped": "a run is already in progress"}
    started = time.time()
    try:
        out = {"trigger": trigger}
        from . import movein, newprop
        for name, fn in (("alerts", run_alerts), ("sharing", lambda: run_sharing(full=full_sharing)),
                         ("movein", movein.run), ("movein_exceptions", movein.apply_overrides),
                         ("newprop", newprop.run)):
            try:
                out[name] = fn()
            except Exception as e:
                out[name] = {"error": str(e)}
                store.log(name, "Run failed: %s" % e, ok=False, detail={"trace": traceback.format_exc()[-2000:]})
        store.set("last_run", datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z")
        out["seconds"] = round(time.time() - started, 1)
        a, s = out.get("alerts", {}), out.get("sharing", {})
        store.log("run", "Run (%s): %s alerts posted, %s sharing change%s (%s)" % (
            trigger, a.get("posted", 0), s.get("changes", 0), "" if s.get("changes") == 1 else "s",
            s.get("mode", s.get("skipped", ""))), ok=not (a.get("errors") or s.get("failed") or a.get("error")
                                                         or s.get("error")),
            detail=_compact_run(out))
        return out
    finally:
        _run_lock.release()


# ---------- background jobs ----------
def job_status():
    """The running or last job. Finished jobs are saved to disk, because the web worker restarts itself
    every ~60 requests (gunicorn --max-requests) and in-memory state goes with it."""
    with _job_lock:
        if _job["kind"]:
            return dict(_job)
    try:
        saved = json.loads(store.get("job_last") or "null")
    except ValueError:
        saved = None
    return saved or dict(_job)


def _save_job():
    try:
        blob = json.dumps(_job, default=str)
        if len(blob) > 2000000:
            blob = json.dumps(dict(_job, result={"note": "Result too large to keep; rerun to see it."}))
        store.set("job_last", blob)
    except Exception:
        pass


def start_job(kind, fn):
    with _job_lock:
        if not _job["done"]:
            return False
        _job.update(kind=kind, started=datetime.datetime.utcnow().isoformat() + "Z", progress="Starting",
                    done=False, result=None, error=None)

    def progress(msg):
        with _job_lock:
            _job["progress"] = msg

    store.set("job_running", json.dumps({"kind": kind, "started": _job["started"]}))

    def runner():
        try:
            res = fn(progress)
            with _job_lock:
                _job.update(result=res, done=True, progress="Done")
                _save_job()
        except Exception as e:
            with _job_lock:
                _job.update(error=str(e), done=True, progress="Failed")
                _save_job()
            store.log(kind, "%s failed: %s" % (kind, e), ok=False)
        finally:
            store.set("job_running", "")

    threading.Thread(target=runner, daemon=True).start()
    return True


def resume_interrupted_job(max_age_minutes=60):
    """The web worker restarts itself every ~60 requests (and on each deploy), which kills a background job
    mid-way. On the next start, pick a schedule refresh back up. Sharing jobs aren't resumed: a person started
    them and can see they stopped."""
    try:
        saved = json.loads(store.get("job_running") or "null")
    except ValueError:
        saved = None
    if not saved or saved.get("kind") != "schedule":
        return False
    with _job_lock:
        if not _job["done"]:
            return False
    try:
        started = datetime.datetime.fromisoformat(str(saved.get("started", "")).rstrip("Z"))
    except ValueError:
        started = None
    store.set("job_running", "")
    if not started or (datetime.datetime.utcnow() - started).total_seconds() > max_age_minutes * 60:
        return False
    from . import schedule
    store.log("schedule", "Restarted the schedule refresh (the web worker restarted while it was running)")
    return start_job("schedule", lambda progress: schedule.build(progress=progress))


# ---------- hourly scheduler ----------
def _refresh_schedule_if_stale(hours=12):
    """The inspection schedule only reads Rentvine, so it rebuilds twice a day on its own."""
    from . import schedule
    data = schedule.load()
    if data and data.get("built"):
        built = datetime.datetime.fromisoformat(data["built"].rstrip("Z"))
        if (datetime.datetime.utcnow() - built).total_seconds() < hours * 3600:
            return
    if rv.configured():
        start_job("schedule", lambda progress: schedule.build(progress=progress))

_sched_pid = None


def start_scheduler():
    """Checks every 5 minutes; runs hourly when 'autorun' is on in the dashboard.

    Started from the app's first request (app.py), never at import: on Render the gunicorn
    master process loads the app too, and a scheduler there runs forever without being
    recycled, so its memory only grows (that caused the Dec 2026 out-of-memory restarts).
    In a worker it's recycled with the worker. Once per process."""
    global _sched_pid
    if _sched_pid == os.getpid():
        return
    _sched_pid = os.getpid()

    def loop():
        time.sleep(20)
        try:
            resume_interrupted_job()
        except Exception:
            pass
        while True:
            try:
                from . import backfill
                backfill.resume()
            except Exception:
                pass
            try:
                _refresh_schedule_if_stale()
            except Exception as e:
                try:
                    store.log("schedule", "Scheduled rebuild failed: %s" % e, ok=False)
                except Exception:
                    pass
            try:
                from . import stuck
                stuck.maybe_send()
            except Exception as e:
                try:
                    store.log("reminders", "Unsubmitted-inspection reminder failed: %s" % e, ok=False)
                except Exception:
                    pass
            try:
                from . import offers
                offers.tick()
            except Exception as e:
                try:
                    store.log("appointments", "Time-options check failed: %s" % e, ok=False)
                except Exception:
                    pass
            try:
                from . import appts
                appts.send_reminders()
            except Exception as e:
                try:
                    store.log("appointments", "Reminder check failed: %s" % e, ok=False)
                except Exception:
                    pass
            try:
                if store.get("autorun") == "1":
                    last = store.get("last_run") or ""
                    due = True
                    if last:
                        t = datetime.datetime.fromisoformat(last.rstrip("Z"))
                        due = (datetime.datetime.utcnow() - t).total_seconds() >= 3300
                    if due:
                        run_once("hourly")
            except Exception as e:
                try:
                    store.log("run", "Scheduler error: %s" % e, ok=False)
                except Exception:
                    pass
            time.sleep(300)

    threading.Thread(target=loop, daemon=True, name="inspections-scheduler").start()
