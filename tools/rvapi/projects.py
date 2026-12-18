"""Rentvine maintenance projects (Maintenance > Projects) and putting work orders in them, through the hub's API key.

Not in the published docs. Found Dec 18, 2026:
  GET  /maintenance/work-orders/projects        [{workOrderProject: {workOrderProjectID, workOrderProjectNumber,
                                                 workOrderProjectStatusID, assignedToUserID, propertyID, unitID, name,
                                                 description, costLimitAmount, scheduledStartDate, actualStartDate,
                                                 scheduledEndDate, actualEndDate, dateTimeCreated, workOrderTypeID}}]
  GET  /maintenance/work-orders/projects/<id>   same, plus spend totals and work order counts
  POST /maintenance/work-orders/projects        create, same field names (Rentvine's usual create pattern)
  Work orders carry workOrderProjectID; POST /maintenance/work-orders/<id> sets it.

Every write is checked by reading the record back, so a body Rentvine ignores is reported, not assumed to have worked.
"""
from . import client
from .client import request, RentvineError
from .leases import _prior, _remember, _repeat, _id, _date, _money, _find

BASE = "/maintenance/work-orders/projects"
OPEN_STATUS_ID = "2"     # "Open" on every current D&S project
FIELDS = {  # tool argument -> Rentvine field
    "name": "name", "description": "description", "property_id": "propertyID", "unit_id": "unitID",
    "status_id": "workOrderProjectStatusID", "work_order_type_id": "workOrderTypeID",
    "assigned_to_user_id": "assignedToUserID", "cost_limit_amount": "costLimitAmount",
    "scheduled_start_date": "scheduledStartDate", "scheduled_end_date": "scheduledEndDate",
    "actual_start_date": "actualStartDate", "actual_end_date": "actualEndDate",
}
IDS = ("property_id", "unit_id", "status_id", "work_order_type_id", "assigned_to_user_id")


def project_url(pid):
    return "https://%s.rentvine.com/maintenance/projects/%s" % (client.base.ACCOUNT or "<account>", pid)


def work_order_url(wid):
    return "https://%s.rentvine.com/maintenance/work-orders/%s" % (client.base.ACCOUNT or "<account>", wid)


def _projects(resp):
    rows = resp if isinstance(resp, list) else (resp or {}).get("data") or []
    out = []
    for r in rows:
        p = r.get("workOrderProject", r) if isinstance(r, dict) else None
        if isinstance(p, dict) and p.get("workOrderProjectID"):
            out.append(p)
    return out


def _brief(p):
    return {"project_id": p.get("workOrderProjectID"), "number": p.get("workOrderProjectNumber"),
            "name": p.get("name"), "description": p.get("description"), "property_id": p.get("propertyID"),
            "unit_id": p.get("unitID"), "status_id": p.get("workOrderProjectStatusID"),
            "work_order_type_id": p.get("workOrderTypeID"), "assigned_to_user_id": p.get("assignedToUserID"),
            "cost_limit_amount": p.get("costLimitAmount"), "scheduled_start_date": p.get("scheduledStartDate"),
            "scheduled_end_date": p.get("scheduledEndDate"), "actual_start_date": p.get("actualStartDate"),
            "actual_end_date": p.get("actualEndDate"), "created": p.get("dateTimeCreated"),
            "url": project_url(p.get("workOrderProjectID"))}


def _all_projects():
    out, page = [], 1
    while page <= 20:
        rows = _projects(request("GET", BASE, {"pageSize": 100, "page": page}))
        out += rows
        if len(rows) < 100:
            break
        page += 1
    return out


def list_projects(a):
    rows = _all_projects()
    if a.get("property_id") not in (None, ""):
        prop = _id(a["property_id"], "property_id")
        rows = [p for p in rows if str(p.get("propertyID")) == prop]
    q = str(a.get("search") or "").strip().lower()
    if q:
        rows = [p for p in rows if q in str(p.get("name") or "").lower()
                or q in str(p.get("workOrderProjectNumber") or "")]
    return {"projects": [_brief(p) for p in rows]}


def get_project(pid):
    pid = _id(pid, "project_id")
    p = _find(request("GET", "%s/%s" % (BASE, pid)), "workOrderProject") or {}
    return {**_brief(p), "totals": {k: p.get(k) for k in (
        "costLimitTotal", "estimatedCostTotal", "ownerSpendTotal", "actualSpendTotal", "workOrdersOpenCount",
        "workOrdersStartDate", "workOrdersEndDate")}}


def build_body(a, create=True):
    body = {}
    for k, rv in FIELDS.items():
        if k not in a or a[k] in (None, ""):
            continue
        v = a[k]
        if k in IDS:
            v = _id(v, k)
        elif k.endswith("_date"):
            v = _date(v, k)
        elif k == "cost_limit_amount":
            v = _money(v, k)
        else:
            v = str(v).strip()
        body[rv] = v
    if create:
        if not body.get("name"):
            raise ValueError("name is required (D&S style: '<address> Turn' or '<address> Property Prep')")
        if not body.get("propertyID"):
            raise ValueError("property_id is required")
        body.setdefault("workOrderProjectStatusID", OPEN_STATUS_ID)
    return body


def create_project(a):
    """Create a project. Idempotent on idempotency_key; refuses a second project with the same name on the same
    property unless allow_duplicate."""
    key, prior = _prior("wo_project", a.get("idempotency_key"))
    if prior:
        return _repeat(prior)
    body = build_body(a)
    before = _all_projects()
    same = [_brief(p) for p in before if str(p.get("propertyID")) == body["propertyID"]
            and str(p.get("name") or "").strip().lower() == body["name"].lower()]
    if same and not a.get("allow_duplicate"):
        raise ValueError("A project with this name already exists on this property: %s. Nothing was made. Use "
                         "that project_id, or pass allow_duplicate=true if the user wants a second one."
                         % ", ".join("#%s (%s)" % (s["number"], s["url"]) for s in same))
    if a.get("dry_run"):
        return {"dry_run": True, "would_post": body}
    seen = {str(p.get("workOrderProjectID")) for p in before}
    resp = request("POST", BASE, None, body)
    made = _find(resp, "workOrderProject") or {}
    if not made.get("workOrderProjectID"):
        new = [p for p in _all_projects() if str(p.get("workOrderProjectID")) not in seen
               and str(p.get("propertyID")) == body["propertyID"]]
        made = new[0] if new else {}
    if not made.get("workOrderProjectID"):
        raise RuntimeError("Rentvine answered but no new project shows up. Reply: %s" % str(resp)[:400])
    out = {"created": True, **_brief(made)}
    wrong = {rv: made.get(rv) for rv, v in body.items() if str(made.get(rv) or "") != str(v)}
    if wrong:
        out["not_saved_as_sent"] = wrong
    _remember("wo_project", key, out)
    return out


def update_project(a):
    pid = _id(a.get("project_id"), "project_id")
    body = build_body(a, create=False)
    if not body:
        raise ValueError("nothing to change. Fields: %s" % ", ".join(FIELDS))
    cur = _find(request("GET", "%s/%s" % (BASE, pid)), "workOrderProject") or {}
    full = {rv: cur.get(rv) for rv in FIELDS.values() if cur.get(rv) is not None}
    full.update(body)
    request("POST", "%s/%s" % (BASE, pid), None, full)
    after = get_project(pid)
    return {"updated": sorted(body), **after}


def _wo(wid):
    return _find(request("GET", "/maintenance/work-orders/%s" % wid), "workOrder") or {}


def set_work_order_project(a):
    """Put a work order in a project (project_id) or take it out (project_id null + remove=true)."""
    wid = _id(a.get("work_order_id"), "work_order_id")
    raw = a.get("project_id")
    if raw in (None, ""):
        if not a.get("remove"):
            raise ValueError("project_id is required (or remove=true to take the work order out of its project)")
        pid = None
    else:
        pid = _id(raw, "project_id")
        proj = get_project(pid)
        wo = _wo(wid)
        if proj.get("property_id") and str(wo.get("propertyID")) != str(proj["property_id"]):
            raise ValueError("Work order %s is on property %s but project %s is on property %s. Nothing changed."
                             % (wid, wo.get("propertyID"), pid, proj["property_id"]))
    try:
        request("POST", "/maintenance/work-orders/%s" % wid, None, {"workOrderProjectID": pid})
    except RentvineError as e:
        if e.status not in (400, 422):
            raise
        # Rentvine wants the required fields on every work order update: send the current ones back with the change
        cur = _wo(wid)
        keep = ("propertyID", "unitID", "leaseID", "priorityID", "workOrderStatusID", "description",
                "vendorContactID", "isInternal", "isVacant", "vendorTradeID", "workOrderTypeID")
        body = {k: cur.get(k) for k in keep if cur.get(k) is not None}
        body["workOrderProjectID"] = pid
        request("POST", "/maintenance/work-orders/%s" % wid, None, body)
    now = _wo(wid).get("workOrderProjectID")
    if str(now or "") != str(pid or ""):
        raise RuntimeError("Rentvine accepted the change but work order %s still shows project %r." % (wid, now))
    return {"work_order_id": int(wid), "project_id": int(pid) if pid else None,
            "work_order_url": work_order_url(wid), "project_url": project_url(pid) if pid else None}


TOOLS = [
    {"name": "rentvine_create_project",
     "description": "Create a Rentvine maintenance project (Maintenance > Projects) on a property, to group a "
                    "turn or make-ready's work orders and track spend against a limit. D&S names: '<address> "
                    "Turn' for a tenant turn, '<address> Property Prep' for a new or long-vacant property. "
                    "status_id defaults to 2 (Open). Refuses a second project with the same name on the same "
                    "property unless allow_duplicate. Idempotent on idempotency_key. dry_run shows the request. "
                    "Then put work orders in it with rentvine_set_work_order_project.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "name", "property_id"],
                     "properties": {
                         "idempotency_key": {"type": "string", "description": "e.g. 'project-<property id>-<name>'"},
                         "name": {"type": "string"}, "description": {"type": "string"},
                         "property_id": {"type": ["integer", "string"]},
                         "unit_id": {"type": ["integer", "string"], "description": "Only for one unit of a "
                                     "multi-unit property."},
                         "status_id": {"type": ["integer", "string"]},
                         "work_order_type_id": {"type": ["integer", "string"]},
                         "assigned_to_user_id": {"type": ["integer", "string"], "description": "Managed By (staff "
                                                 "user, find_staff_users)."},
                         "cost_limit_amount": {"type": ["number", "string"], "description": "Project limit, "
                                               "dollars."},
                         "scheduled_start_date": {"type": "string"}, "scheduled_end_date": {"type": "string"},
                         "actual_start_date": {"type": "string"}, "actual_end_date": {"type": "string"},
                         "allow_duplicate": {"type": "boolean"}, "dry_run": {"type": "boolean"}}}},
    {"name": "rentvine_list_projects",
     "description": "Rentvine maintenance projects: id, number, name, property, unit, status, managed by, limit, "
                    "dates and link. Filter by property_id or search (name or number).",
     "inputSchema": {"type": "object", "properties": {"property_id": {"type": ["integer", "string"]},
                                                      "search": {"type": "string"}}}},
    {"name": "rentvine_get_project",
     "description": "One project with its spend totals, open work order count and work order date span.",
     "inputSchema": {"type": "object", "required": ["project_id"],
                     "properties": {"project_id": {"type": ["integer", "string"]}}}},
    {"name": "rentvine_update_project",
     "description": "Change a project's name, description, status, managed by, limit, type or dates. Sends only "
                    "the fields given (keeps the rest).",
     "inputSchema": {"type": "object", "required": ["project_id"],
                     "properties": {"project_id": {"type": ["integer", "string"]}, "name": {"type": "string"},
                                    "description": {"type": "string"}, "status_id": {"type": ["integer", "string"]},
                                    "work_order_type_id": {"type": ["integer", "string"]},
                                    "assigned_to_user_id": {"type": ["integer", "string"]},
                                    "cost_limit_amount": {"type": ["number", "string"]},
                                    "scheduled_start_date": {"type": "string"},
                                    "scheduled_end_date": {"type": "string"},
                                    "actual_start_date": {"type": "string"}, "actual_end_date": {"type": "string"}}}},
    {"name": "rentvine_set_work_order_project",
     "description": "Put a work order in a project (project_id), or take it out (remove=true, no project_id). The "
                    "work order and project must be on the same property. Sends nothing to the vendor; checks the "
                    "work order afterwards.",
     "inputSchema": {"type": "object", "required": ["work_order_id"],
                     "properties": {"work_order_id": {"type": ["integer", "string"]},
                                    "project_id": {"type": ["integer", "string"]}, "remove": {"type": "boolean"}}}},
]
NAMES = {t["name"] for t in TOOLS}


def call(name, a):
    if name == "rentvine_create_project":
        return create_project(a)
    if name == "rentvine_list_projects":
        return list_projects(a)
    if name == "rentvine_get_project":
        return get_project(a.get("project_id"))
    if name == "rentvine_update_project":
        return update_project(a)
    if name == "rentvine_set_work_order_project":
        return set_work_order_project(a)
    raise ValueError("Unknown tool: %s" % name)
