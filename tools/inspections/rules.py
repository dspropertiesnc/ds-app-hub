"""The rules: which copy of a RentCheck report gets shared with whom, and what counts as a flag.

RentCheck's Rentvine sync files every report as a PDF on the unit, and (when the unit has a lease) a
second copy on the lease. File titles look like:

    1 Patrick Henry Way - D&S New Vacant Property Inspection inspection-completed-11_24_2026.pdf
    106 Knollwood Dr - D&S Move-in inspection-submitted-for-review-10_4_2026.pdf
    11 Windale Ct - D&S - Turn inspection-completed-9_3_2026.pdf

Sharing rule (John, Nov 29 2026):
  - Tenant-conducted reports (move-in, move-out): share the LEASE copy with the owner AND the tenant.
  - Agent-conducted reports (biannual walkthrough, new vacant, new occupied, turn, anything else):
    share the UNIT copy with the owner only.
  - The other copy stays unshared, so a report never shows up twice in a portal.
  - Only final reports (completed / approved) are shared. Drafts (submitted for review, revision
    requested) are never shared, and get unshared once the final version exists.
  - Rentvine's "notify" email is always off.
"""
import re
import datetime

TITLE_RE = re.compile(
    r"^(?P<address>.+?) - (?P<template>.+?) inspection-(?P<status>[a-z-]+?)-"
    r"(?P<date>\d{1,2}_\d{1,2}_\d{4})(?:\.pdf)?\s*$", re.I)

FINAL_STATUSES = {"completed", "approved"}

# Rentvine object type IDs for file attachments
UNIT, LEASE, PROPERTY = 7, 4, 6


def parse_title(title):
    """'<address> - <template> inspection-<status>-<M_D_YYYY>[.pdf]' -> dict, or None if it isn't one."""
    m = TITLE_RE.match((title or "").strip())
    if not m:
        return None
    mo, dd, yy = (int(x) for x in m.group("date").split("_"))
    try:
        date = datetime.date(yy, mo, dd).isoformat()
    except ValueError:
        date = ""
    status = m.group("status").lower()
    template = m.group("template").strip()
    return {"address": m.group("address").strip(), "template": template, "status": status, "date": date,
            "final": status in FINAL_STATUSES, "tenant_conducted": is_tenant_conducted(template)}


def is_tenant_conducted(template):
    t = re.sub(r"[^a-z]", "", (template or "").lower())
    return "movein" in t or "moveout" in t


def report_key(parsed):
    """Identifies one report across its unit and lease copies."""
    return "%s|%s|%s|%s" % (parsed["address"].lower(), parsed["template"].lower(), parsed["status"], parsed["date"])


def report_family(parsed):
    """Identifies an inspection across its draft and final versions."""
    return "%s|%s" % (parsed["address"].lower(), parsed["template"].lower())


def plan_report(parsed, attachments, has_final_version=False):
    """Decide the sharing for every attachment of one report (all its copies).

    attachments: [{"attachment_id", "file_id", "object_type_id", "object_id", "owner": bool, "tenant": bool}]
    Returns (changes, notes). changes: [{"attachment_id", ..., "owner": new, "tenant": new,
    "owner_was", "tenant_was"}] only where something changes. notes: plain-English warnings.
    """
    notes = []
    want = {}  # attachment_id -> (owner, tenant)

    if not parsed["final"]:
        if has_final_version:
            for a in attachments:
                want[a["attachment_id"]] = (False, False)
        else:
            # A draft with no final version yet: leave it exactly as it is.
            return [], []
    else:
        by_type = {}
        for a in attachments:
            by_type.setdefault(int(a["object_type_id"]), []).append(a)
        if parsed["tenant_conducted"]:
            order, share = (LEASE, UNIT, PROPERTY), (True, True)
        else:
            order, share = (UNIT, PROPERTY, LEASE), (True, False)
        target_type = next((t for t in order if by_type.get(t)), None)
        if target_type is None:
            return [], ["No unit, lease or property copy found."]
        if parsed["tenant_conducted"] and target_type != LEASE:
            notes.append("Move-in/out report has no lease copy, so it was shared from the %s with the owner only."
                         % ("unit" if target_type == UNIT else "property"))
            share = (True, False)
        if not parsed["tenant_conducted"] and target_type == LEASE:
            notes.append("Agent report has no unit copy, so it was shared from the lease (owner only).")
        target = sorted(by_type[target_type], key=lambda a: int(a["attachment_id"]))[0]
        for a in attachments:
            want[a["attachment_id"]] = share if a is target else (False, False)

    changes = []
    for a in attachments:
        owner, tenant = want[a["attachment_id"]]
        if bool(a["owner"]) != owner or bool(a["tenant"]) != tenant:
            changes.append(dict(a, owner=owner, tenant=tenant, owner_was=bool(a["owner"]),
                                tenant_was=bool(a["tenant"])))
    return changes, notes


# ---------- flags ----------
RATING_RANK = {"poor": "red", "fair": "orange"}


def flagged_items(features):
    """Items worth a look: Poor (red), Fair (orange), any comment, or any maintenance flag."""
    out = []
    for f in features or []:
        if not isinstance(f, dict) or f.get("not_applicable"):
            continue
        rating = str(f.get("rating") or "").strip()
        notes = str(f.get("notes") or "").strip()
        mflags = [m for m in (f.get("maintenance_flags") or []) if isinstance(m, dict)]
        color = RATING_RANK.get(rating.lower())
        if not (color or notes or mflags):
            continue
        section = f.get("section") or {}
        out.append({
            "room": (section.get("name_with_ordinal") or section.get("name") or "Other") if isinstance(section, dict)
            else str(section or "Other"),
            "item": str(f.get("name") or "Item"),
            "rating": rating,
            "color": color or ("comment" if notes else "flag"),
            "notes": notes,
            "flags": [{"note": str(m.get("note") or "").strip(), "skill": str(m.get("skill") or "").strip(),
                       "responsibility": str(m.get("responsibility") or "").strip(),
                       "cost": m.get("cost")} for m in mflags],
        })
    order = {"red": 0, "orange": 1, "flag": 2, "comment": 3}
    out.sort(key=lambda x: (x["room"].lower(), order.get(x["color"], 9)))
    return out
