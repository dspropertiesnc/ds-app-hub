"""Scope of Work from a saved make-ready inspection.

Deterministic on purpose: every task line comes from the checklist's `fix`
text (or the inspector's own words for an item they added), so two people
walking the same unit get the same document. No AI rewriting.

Markers on each line:
  *              strongly recommended
  **             required (red)
  TENANT CHARGE  tenant damage; priced separately for deposit deductions
"""
import datetime, os
from . import checklist as CL

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    TZ = None


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def fmt_ts(iso, with_tz=True):
    """'2026-12-07T02:14:00+00:00' -> '12/06/2026 9:14 PM ET'"""
    if not iso:
        return ""
    try:
        d = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        if TZ:
            d = d.astimezone(TZ)
        s = d.strftime("%m/%d/%Y %I:%M %p").replace(" 0", " ")
        return s + (" ET" if with_tz and TZ else "")
    except Exception:
        return str(iso)


def fmt_date(iso):
    s = fmt_ts(iso, with_tz=False)
    return s.split(" ")[0] if s else ""


# --------------------------------------------------------------------------
# Completeness: what still blocks "Mark inspection complete"
# --------------------------------------------------------------------------
def missing(state):
    out = []
    marks = state.get("marks") or {}
    overview = state.get("overview") or {}
    custom = state.get("custom") or {}
    for si, sec in enumerate(state.get("sections") or []):
        if sec.get("overview") and not (overview.get(sec["id"]) or []):
            out.append({"sec": si, "room": sec["name"], "what": "Room photo (wide shot of the whole area)"})
        for it in sec.get("items", []):
            m = marks.get(it["key"]) or {}
            s = m.get("s")
            if s not in ("ok", "flag", "na"):
                out.append({"sec": si, "room": sec["name"], "what": "Not checked: " + it["label"]})
            elif s == "flag":
                if not (m.get("n") or "").strip():
                    out.append({"sec": si, "room": sec["name"], "what": "Needs a note: " + it["label"]})
                if not (m.get("p") or []):
                    out.append({"sec": si, "room": sec["name"], "what": "Needs a photo: " + it["label"]})
        for c in custom.get(sec["id"], []) or []:
            if not (c.get("task") or "").strip():
                out.append({"sec": si, "room": sec["name"], "what": "Added item has no description"})
            elif not (c.get("p") or []):
                out.append({"sec": si, "room": sec["name"], "what": "Needs a photo: " + c["task"][:60]})
    return out


# --------------------------------------------------------------------------
# Lines
# --------------------------------------------------------------------------
def _qty(v):
    try:
        return max(1, int(v))
    except (TypeError, ValueError):
        return 1


def _line(task, m, trade, zone, room, photos, added=None, lid=""):
    pr = m.get("pr") or 0
    return {"id": lid, "task": task.strip(), "qty": _qty(m.get("q")), "note": (m.get("n") or "").strip(),
            "priority": pr if pr in (1, 2) else 0, "tc": bool(m.get("tc")), "trade": trade or CL.HANDY,
            "zone": zone, "room": room, "photos": list(photos or []), "added": added}


def lines(state):
    """-> (standard [(task, trade)], walk_lines [..], addenda_lines [..])"""
    marks = state.get("marks") or {}
    custom = state.get("custom") or {}
    walk = []
    for sec in state.get("sections") or []:
        for it in sec.get("items", []):
            m = marks.get(it["key"]) or {}
            if m.get("s") == "flag":
                walk.append(_line(it.get("fix") or it["label"], m, it.get("trade"), sec["zone"], sec["name"], m.get("p"),
                                  lid=it["key"]))
        for c in custom.get(sec["id"], []) or []:
            if (c.get("task") or "").strip():
                walk.append(_line(c["task"], c, c.get("trade"), sec["zone"], sec["name"], c.get("p"),
                                  lid="c:%s" % c.get("id")))
    adds = []
    for a in state.get("addenda") or []:
        if (a.get("task") or "").strip() and not a.get("deleted"):
            zone = "Exterior" if a.get("zone") == "Exterior" else "Interior"
            adds.append(_line(a["task"], a, a.get("trade"), zone, a.get("room") or "General", a.get("p"),
                              added={"at": a.get("addedAt"), "by": a.get("by") or ""}, lid="a:%s" % a.get("id")))
    std = [{"id": "std:" + CL._slug(t[:60]), "task": t, "trade": tr} for t, tr in CL.standard_lines(state.get("profile"))]
    return std, walk, adds


# --------------------------------------------------------------------------
# Document spec for the shared builder
# --------------------------------------------------------------------------
def _done_label(d):
    if not d:
        return False
    return "%s%s" % (fmt_date(d.get("at")), (" by " + d["by"]) if d.get("by") else "")


def _item(l, done, with_room=False):
    task = l["task"].rstrip(".")
    if with_room:
        task = "%s: %s" % (l["room"], task)
    if l["qty"] > 1:
        task += " (Qty %d)" % l["qty"]
    return {"task": task + ".", "note": l["note"] or None, "priority": l["priority"], "tc": l["tc"],
            "done": _done_label(done.get(l["id"]))}


def _caption(photo_meta, pid, label):
    meta = photo_meta.get(pid) or {}
    ts = fmt_ts(meta.get("taken") or meta.get("uploaded"))
    return "%s%s" % (label, ("\nTaken " + ts) if ts else "")


def _photos_for(ls, photo_dir, photo_meta):
    out = []
    for l in ls:
        for pid in l["photos"][:6]:
            path = os.path.join(photo_dir, pid + ".jpg")
            if os.path.exists(path):
                out.append((path, _caption(photo_meta, pid, "%s: %s" % (l["room"], l["task"][:70]))))
    return out


def _group(ls, key):
    order, groups = [], {}
    for l in ls:
        k = l[key]
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(l)
    return [(k, groups[k]) for k in order]


def build_spec(state, photo_dir, photo_meta, by="room"):
    std, walk, adds = lines(state)
    done = state.get("done") or {}
    I = lambda l, **k: _item(l, done, **k)
    S = lambda s_: {"task": s_["task"], "note": None, "done": _done_label(done.get(s_["id"]))}
    sections = []
    if by == "trade":
        trades = [t for t in CL.TRADES if any(s_["trade"] == t for s_ in std) or any(l["trade"] == t for l in walk + adds)]
        for t in trades:
            subs = []
            st = [S(s_) for s_ in std if s_["trade"] == t]
            if st:
                subs.append({"name": "Every unit (D&S Turn Standard)", "items": st})
            tw = [l for l in walk if l["trade"] == t]
            for room, ls in _group(tw, "room"):
                subs.append({"name": room, "items": [I(l) for l in ls]})
            ta = [l for l in adds if l["trade"] == t]
            if ta:
                subs.append({"name": "Added after original scope (separate bid)",
                             "items": [I(l, with_room=True) for l in ta]})
            sections.append({"name": t, "subsections": subs, "photos": _photos_for(tw + ta, photo_dir, photo_meta)})
    else:
        sections.append({"name": "D&S Turn Standard (every unit)",
                         "subsections": [{"name": "Whole unit", "items": [S(s_) for s_ in std]}]})
        for zone in ("Interior", "Exterior"):
            zl = [l for l in walk if l["zone"] == zone]
            if not zl:
                continue
            sections.append({"name": zone,
                             "subsections": [{"name": room, "items": [I(l) for l in ls]} for room, ls in _group(zl, "room")],
                             "photos": _photos_for(zl, photo_dir, photo_meta)})
        if adds:
            subs = []
            for (at, who), ls in _group([dict(l, _k=(fmt_date(l["added"]["at"]), l["added"]["by"])) for l in adds], "_k"):
                name = "Added %s" % at + ((" by %s" % who) if who else "")
                subs.append({"name": name, "items": [I(l, with_room=True) for l in ls]})
            sections.append({"name": "Added After Original Scope (separate bid)", "subsections": subs,
                             "photos": _photos_for(adds, photo_dir, photo_meta)})

    addr = state.get("address") or "Property"
    sub = ["Doss & Spaulding Properties"]
    if state.get("inspector"):
        sub.append("Inspected by %s" % state["inspector"])
    if state.get("completedAt"):
        sub.append("Inspection completed %s" % fmt_ts(state["completedAt"]))
    sub.append("Generated %s" % fmt_ts(now_iso()))
    spec = {"title": "%s: Scope of Work" % addr, "subtitle": "  |  ".join(sub), "sections": sections,
            "instructions": "Price every line. Lines tagged TENANT CHARGE are tenant damage: price each one separately "
                            "so it can be deducted from the deposit. ** lines (red) are required; * lines are strongly "
                            "recommended. Anything under \"Added after original scope\" is a separate bid."}
    if state.get("access"):
        spec["access"] = state["access"]
    n = {"lines": len(walk) + len(adds), "standard": len(std), "tc": sum(1 for l in walk + adds if l["tc"]),
         "added": len(adds), "done": sum(1 for l in std + walk + adds if l["id"] in done),
         "all": len(std) + len(walk) + len(adds)}
    return spec, n


def checklist_lines(state):
    """Flat list for the follow-up / check-off screen."""
    std, walk, adds = lines(state)
    done = state.get("done") or {}
    out = []
    for s_ in std:
        out.append({"id": s_["id"], "group": "D&S Turn Standard", "task": s_["task"], "trade": s_["trade"],
                    "priority": 0, "tc": False, "qty": 1, "note": "", "done": done.get(s_["id"])})
    for l in walk:
        out.append({"id": l["id"], "group": "%s: %s" % (l["zone"], l["room"]), "task": l["task"], "trade": l["trade"],
                    "priority": l["priority"], "tc": l["tc"], "qty": l["qty"], "note": l["note"],
                    "photos": l["photos"], "done": done.get(l["id"])})
    for l in adds:
        out.append({"id": l["id"], "group": "Added %s: %s" % (fmt_date(l["added"]["at"]), l["room"]), "task": l["task"],
                    "trade": l["trade"], "priority": l["priority"], "tc": l["tc"], "qty": l["qty"], "note": l["note"],
                    "photos": l["photos"], "done": done.get(l["id"]), "added": True})
    for o in out:
        if o["done"]:
            o["doneLabel"] = "%s%s" % (fmt_ts(o["done"].get("at")), (" by " + o["done"]["by"]) if o["done"].get("by") else "")
    return out
