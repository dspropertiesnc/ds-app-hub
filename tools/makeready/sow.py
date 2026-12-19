"""Scope of Work from a saved make-ready inspection.

Every task line comes from the checklist's `fix` text, narrowed to what the
inspector's note says is wrong (tasks.py: written once by Claude and stored,
so the document doesn't change between downloads), or the inspector's own
words for an item they added. The office can reword any line on the
Follow-up screen; that wording always wins.

Only real work reaches the contractor: flagged items, items the inspector
added, and the few every-turn lines marked contractor=True in checklist.py.
D&S's own every-turn tasks (rekey, keypad codes...) show in Follow-up only.

Markers on each line:
  *              strongly recommended
  **             required (red)
  TENANT CHARGE  tenant damage; priced separately for deposit deductions
"""
import datetime, os
from . import checklist as CL
from . import tasks as TK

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
#   every item answered; every flag has a note or a photo; tenant-charge flags
#   need a photo (deposit evidence); every room has a wide photo.
# --------------------------------------------------------------------------
def covered(it, marks):
    """Room item covered by a flagged whole-unit call (e.g. whole interior repaint)."""
    c = it.get("coveredBy")
    return bool(c and (marks.get(c) or {}).get("s") == "flag")


def missing(state):
    out = []
    marks = state.get("marks") or {}
    overview = state.get("overview") or {}
    custom = state.get("custom") or {}
    for si, sec in enumerate(state.get("sections") or []):
        if sec.get("overview") and not (overview.get(sec["id"]) or []):
            out.append({"sec": si, "room": sec["name"], "what": "Room photo (wide shot of the whole area)"})
        for it in sec.get("items", []):
            if covered(it, marks):
                continue
            m = marks.get(it["key"]) or {}
            s = m.get("s")
            has_note, has_photo = bool((m.get("n") or "").strip()), bool(m.get("p") or [])
            if s not in ("ok", "flag", "na"):
                out.append({"sec": si, "room": sec["name"], "what": "Not checked: " + it["label"]})
            elif s == "flag":
                if m.get("tc") and not has_photo:
                    out.append({"sec": si, "room": sec["name"], "what": "Tenant charge needs a photo: " + it["label"]})
                elif not (has_note or has_photo):
                    out.append({"sec": si, "room": sec["name"], "what": "Needs a note or photo: " + it["label"]})
        for d in sec.get("data") or []:
            for what in CL.data_missing(d, state.get("unit")):
                out.append({"sec": si, "room": sec["name"], "what": what})
        for c in custom.get(sec["id"], []) or []:
            if not (c.get("task") or "").strip():
                out.append({"sec": si, "room": sec["name"], "what": "Added item has no description"})
            elif c.get("tc") and not (c.get("p") or []):
                out.append({"sec": si, "room": sec["name"], "what": "Tenant charge needs a photo: " + c["task"][:60]})
    return out


# --------------------------------------------------------------------------
# Lines
# --------------------------------------------------------------------------
def room_name(name):
    """Kitchen sub-sections ("Kitchen: Range & Vent Hood") print under one Kitchen heading (John, Dec 18 2026)."""
    return name.split(": ", 1)[0] if ": " in (name or "") else name


def current_fixes(state):
    """Repair lines from TODAY's checklist by item key, so an inspection walked on an older list still prints the
    current D&S wording (e.g. 1" mini blinds, Dec 18 2026). Items no longer on the list keep their saved line."""
    try:
        return {i["key"]: i.get("fix") for s_ in CL.build(state.get("profile") or {}) for i in s_["items"]}
    except Exception:
        return {}


def with_current_fix(it, fixes):
    f = fixes.get(it.get("key"))
    return dict(it, fix=f) if f and f != it.get("fix") else it


def _edited(state, lid):
    cur = (state.get("tasks") or {}).get(lid) or {}
    return cur.get("task") if cur.get("edited") and cur.get("task") else None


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
    """-> (standard [{id, task, trade, contractor}], walk_lines [..], addenda_lines [..])"""
    marks = state.get("marks") or {}
    custom = state.get("custom") or {}
    walk = []
    fixes = current_fixes(state)
    for sec in state.get("sections") or []:
        for it in sec.get("items", []):
            it = with_current_fix(it, fixes)
            m = marks.get(it["key"]) or {}
            if m.get("s") == "flag" and not covered(it, marks):
                task = TK.for_line(state, it, (m.get("n") or "").strip()) or it.get("fix") or it["label"]
                walk.append(_line(task, m, it.get("trade"), sec["zone"], room_name(sec["name"]), m.get("p"),
                                  lid=it["key"]))
        for c in custom.get(sec["id"], []) or []:
            if (c.get("task") or "").strip():
                lid = "c:%s" % c.get("id")
                walk.append(_line(_edited(state, lid) or c["task"], c, c.get("trade"), sec["zone"], room_name(sec["name"]),
                                  c.get("p"), lid=lid))
    adds = []
    for a in state.get("addenda") or []:
        if (a.get("task") or "").strip() and not a.get("deleted"):
            zone = "Exterior" if a.get("zone") == "Exterior" else "Interior"
            lid = "a:%s" % a.get("id")
            adds.append(_line(_edited(state, lid) or a["task"], a, a.get("trade"), zone, room_name(a.get("room") or "General"),
                              a.get("p"), added={"at": a.get("addedAt"), "by": a.get("by") or ""}, lid=lid))
    std = [{"id": "std:" + CL._slug(t[:60]), "task": t, "trade": tr, "contractor": con}
           for t, tr, con in CL.standard_lines(state.get("profile"), marks=marks)]
    return std, walk, adds


def _done_label(d):
    if not d:
        return ""
    return "Done %s%s" % (fmt_date(d.get("at")), (" by " + d["by"]) if d.get("by") else "")


def _row(l, done, where=None):
    task = l["task"].rstrip(".") + "."
    return {"task": task, "note": l.get("note") or "", "qty": l.get("qty", 1), "priority": l.get("priority", 0),
            "tc": l.get("tc", False), "done": _done_label(done.get(l["id"])), "where": where}


def _caption(photo_meta, pid, label):
    meta = photo_meta.get(pid) or {}
    ts = fmt_ts(meta.get("taken") or meta.get("uploaded"))
    return label, ("Taken " + ts) if ts else ""


def _photos_for(ls, photo_dir, photo_meta):
    out = []
    for l in ls:
        for pid in l["photos"][:6]:
            path = os.path.join(photo_dir, pid + ".jpg")
            if os.path.exists(path):
                out.append((path,) + _caption(photo_meta, pid, "%s: %s" % (l["room"], _short(l["task"].rstrip("."), 70))))
    return out


def _short(t, n):
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:(") + "…"


def _group(ls, key):
    order, groups = [], {}
    for l in ls:
        k = l[key]
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(l)
    return [(k, groups[k]) for k in order]


def _combine(ls, done):
    """By-trade view: the same task in several rooms becomes one line with a per-room breakdown,
    e.g. 'Replace cover plates (Qty 5)  Bedroom 1 x2, Bathroom x1, Den x2'."""
    out, idx = [], {}
    for l in ls:
        k = (l["task"], l["priority"], l["tc"])
        if k not in idx:
            idx[k] = len(out)
            out.append([])
        out[idx[k]].append(l)
    rows = []
    for ls_ in out:
        first = ls_[0]
        where = ", ".join("%s%s" % (l["room"], (" x%d" % l["qty"]) if len(ls_) > 1 else "") for l in ls_)
        notes = "; ".join(("%s: %s" % (l["room"], l["note"])) if len(ls_) > 1 else l["note"] for l in ls_ if l["note"])
        ds = [done.get(l["id"]) for l in ls_]
        rows.append({"task": first["task"].rstrip(".") + ".", "note": notes, "qty": sum(l["qty"] for l in ls_),
                     "priority": first["priority"], "tc": first["tc"],
                     "done": _done_label(ds[0]) if all(ds) else "", "where": where})
    return rows


# --------------------------------------------------------------------------
# Document model for sow_doc.build()
# --------------------------------------------------------------------------
def build_doc(state, photo_dir, photo_meta, by="room"):
    std, walk, adds = lines(state)
    con_std = [s_ for s_ in std if s_["contractor"]]
    done = state.get("done") or {}
    sections = []
    if by == "trade":
        trades = [t for t in CL.TRADES if any(s_["trade"] == t for s_ in con_std) or any(l["trade"] == t for l in walk + adds)]
        for t in trades:
            groups = []
            st = [_row(s_, done) for s_ in con_std if s_["trade"] == t]
            if st:
                groups.append({"name": "Every turn", "rows": st})
            tw = [l for l in walk if l["trade"] == t]
            if tw:
                groups.append({"name": "Repairs", "rows": _combine(tw, done), "where": True})
            ta = [l for l in adds if l["trade"] == t]
            if ta:
                groups.append({"name": "Added after original scope (separate bid)", "rows": _combine(ta, done), "where": True})
            sections.append({"name": t, "groups": groups, "photos": _photos_for(tw + ta, photo_dir, photo_meta)})
    else:
        if con_std:
            sections.append({"name": "Every Turn", "groups": [{"name": "Whole unit", "rows": [_row(s_, done) for s_ in con_std]}]})
        for zone in ("Interior", "Exterior"):
            zl = [l for l in walk if l["zone"] == zone]
            if not zl:
                continue
            sections.append({"name": zone,
                             "groups": [{"name": room, "rows": [_row(l, done) for l in ls]} for room, ls in _group(zl, "room")],
                             "photos": _photos_for(zl, photo_dir, photo_meta)})
        if adds:
            keyed = [dict(l, _k="Added %s%s" % (fmt_date(l["added"]["at"]), (" by %s" % l["added"]["by"]) if l["added"]["by"] else ""))
                     for l in adds]
            groups = [{"name": name, "rows": [_row(l, done, where=l["room"]) for l in ls], "where": True}
                      for name, ls in _group(keyed, "_k")]
            sections.append({"name": "Added After Original Scope", "note": "Separate bid", "groups": groups,
                             "photos": _photos_for(adds, photo_dir, photo_meta)})

    meta = [("Inspected by", state.get("inspector") or ""),
            ("Inspection completed", fmt_ts(state.get("completedAt"))),
            ("Scope generated", fmt_ts(now_iso()))]
    doc = {"kind": "Scope of Work" + (" by Trade" if by == "trade" else ""),
           "address": state.get("address") or "Property", "meta": meta, "access": state.get("access") or "",
           "notes": (state.get("extra") or "").strip(), "sections": sections,
           "has_tc": any(l["tc"] for l in walk + adds), "has_added": bool(adds)}
    n = {"lines": len(walk) + len(adds), "standard": len(con_std), "tc": sum(1 for l in walk + adds if l["tc"]),
         "added": len(adds), "done": sum(1 for l in con_std + walk + adds if l["id"] in done),
         "all": len(con_std) + len(walk) + len(adds)}
    return doc, n


def checklist_lines(state):
    """Flat list for the follow-up / check-off screen (includes D&S's own every-turn tasks)."""
    std, walk, adds = lines(state)
    done = state.get("done") or {}
    out = []
    for s_ in std:
        out.append({"id": s_["id"], "group": "Every turn" + ("" if s_["contractor"] else " (D&S tasks)"), "task": s_["task"],
                    "trade": s_["trade"], "priority": 0, "tc": False, "qty": 1, "note": "", "done": done.get(s_["id"])})
    for l in walk:
        out.append({"id": l["id"], "group": "%s: %s" % (l["zone"], l["room"]), "task": l["task"], "trade": l["trade"],
                    "priority": l["priority"], "tc": l["tc"], "qty": l["qty"], "note": l["note"],
                    "photos": l["photos"], "done": done.get(l["id"]), "editable": True,
                    "edited": bool(_edited(state, l["id"]))})
    for l in adds:
        out.append({"id": l["id"], "group": "Added %s: %s" % (fmt_date(l["added"]["at"]), l["room"]), "task": l["task"],
                    "trade": l["trade"], "priority": l["priority"], "tc": l["tc"], "qty": l["qty"], "note": l["note"],
                    "photos": l["photos"], "done": done.get(l["id"]), "added": True, "editable": True,
                    "edited": bool(_edited(state, l["id"]))})
    for o in out:
        if o["done"]:
            o["doneLabel"] = "%s%s" % (fmt_ts(o["done"].get("at")), (" by " + o["done"]["by"]) if o["done"].get("by") else "")
    return out
