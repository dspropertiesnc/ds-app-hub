"""Maintenance project checks. No network: Rentvine is mocked at client._once.

Run: python -m unittest tools.rvapi.test_projects
"""
import os, json, tempfile, unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["RVAPI_DB"] = os.path.join(TMP, "rvapi-projects.json")
os.environ["RENTVINE_MCP_TOKEN"] = "tok-test"
os.environ.setdefault("APP_PASSWORD", "pw")

from tools.rvapi import client, mcp, projects
from tools.renewals import rentvine as base


def proj(pid, name, prop="160"):
    # shape of GET /maintenance/work-orders/projects, Dec 18, 2026
    return {"workOrderProject": {"workOrderProjectID": str(pid), "workOrderProjectNumber": str(100000 + pid),
                                 "workOrderProjectStatusID": "2", "assignedToUserID": None, "propertyID": prop,
                                 "unitID": None, "name": name, "description": None, "costLimitAmount": None,
                                 "scheduledStartDate": None, "actualStartDate": None, "scheduledEndDate": None,
                                 "actualEndDate": None, "dateTimeCreated": "2026-12-18 19:00:00",
                                 "workOrderTypeID": "4"}, "token": "1"}


class FakeRV:
    def __init__(self, existing=None, wo_needs_full=False):
        self.calls = []
        self.rows = list(existing or [])
        self.next = 20
        self.wo = {"workOrderID": "600", "propertyID": "162", "workOrderProjectID": None, "priorityID": "1",
                   "workOrderStatusID": "1", "description": "<p>x</p>", "isInternal": "0", "isVacant": "1"}
        self.wo_needs_full = wo_needs_full

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body))
        if path == projects.BASE and method == "GET":
            return 200, list(self.rows)
        if path == projects.BASE and method == "POST":
            row = proj(self.next, body["name"], body["propertyID"])
            row["workOrderProject"].update(body)
            self.rows.append(row)
            self.next += 1
            return 200, row
        if path.startswith(projects.BASE + "/") and method == "GET":
            pid = path.rsplit("/", 1)[1]
            for r in self.rows:
                if r["workOrderProject"]["workOrderProjectID"] == pid:
                    return 200, r
            return 404, "not found"
        if path == "/maintenance/work-orders/600" and method == "GET":
            return 200, {"workOrder": dict(self.wo)}
        if path == "/maintenance/work-orders/600" and method == "POST":
            if self.wo_needs_full and "propertyID" not in body:
                return 422, '{"error":"propertyID is required"}'
            self.wo["workOrderProjectID"] = body["workOrderProjectID"]
            return 200, {"workOrder": dict(self.wo)}
        return 404, "not found"

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


ARGS = {"idempotency_key": "project-162-prep", "name": "5401 Guida Dr Property Prep", "property_id": 162}


def setUpModule():
    base.ACCOUNT, base.KEY, base.SECRET = "dsp", "k", "s"
    client._last_call[0] = 0


class TestProjects(unittest.TestCase):
    def setUp(self):
        client._save({})

    def test_body(self):
        b = projects.build_body(dict(ARGS, cost_limit_amount="$1,500", scheduled_start_date="2026-12-21"))
        self.assertEqual(b, {"name": "5401 Guida Dr Property Prep", "propertyID": "162",
                             "workOrderProjectStatusID": "2", "costLimitAmount": "1500.00",
                             "scheduledStartDate": "2026-12-21"})
        for bad in ({"name": ""}, {"property_id": None}, {"property_id": "Guida"},
                    {"scheduled_start_date": "12/21/26"}):
            with self.assertRaises(ValueError):
                projects.build_body(dict(ARGS, **bad))

    def test_create_then_retry_is_one_project(self):
        fake = FakeRV([proj(9, "2000 N Holden Rd Turn")])
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_create_project", ARGS)
            again = mcp.call("rentvine_create_project", ARGS)
        self.assertTrue(out["created"])
        self.assertEqual(out["project_id"], "20")
        self.assertNotIn("not_saved_as_sent", out)
        self.assertTrue(again["duplicate_call"])
        self.assertEqual(len(fake.posts()), 1)

    def test_same_name_same_property_blocked(self):
        fake = FakeRV([proj(9, "5401 guida dr property prep", "162")])
        with mock.patch.object(client, "_once", fake):
            with self.assertRaises(ValueError):
                mcp.call("rentvine_create_project", dict(ARGS, idempotency_key="k2"))
            self.assertEqual(fake.posts(), [])
            out = mcp.call("rentvine_create_project", dict(ARGS, idempotency_key="k3", allow_duplicate=True))
        self.assertTrue(out["created"])

    def test_dry_run_posts_nothing(self):
        fake = FakeRV()
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_create_project", dict(ARGS, idempotency_key="k4", dry_run=True))
        self.assertTrue(out["dry_run"])
        self.assertEqual(fake.posts(), [])

    def test_set_work_order_project(self):
        fake = FakeRV([proj(21, "5401 Guida Dr Property Prep", "162")])
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_set_work_order_project", {"work_order_id": 600, "project_id": 21})
        self.assertEqual(out["project_id"], 21)
        self.assertEqual(fake.posts()[-1][3], {"workOrderProjectID": "21"})

    def test_set_work_order_project_falls_back_to_full_body(self):
        fake = FakeRV([proj(21, "5401 Guida Dr Property Prep", "162")], wo_needs_full=True)
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_set_work_order_project", {"work_order_id": 600, "project_id": 21})
        self.assertEqual(out["project_id"], 21)
        self.assertEqual(fake.posts()[-1][3]["propertyID"], "162")

    def test_wrong_property_refused(self):
        fake = FakeRV([proj(9, "2000 N Holden Rd Turn", "160")])
        with mock.patch.object(client, "_once", fake):
            with self.assertRaises(ValueError):
                mcp.call("rentvine_set_work_order_project", {"work_order_id": 600, "project_id": 9})
        self.assertEqual(fake.posts(), [])

    def test_list_and_tools_listed(self):
        with mock.patch.object(client, "_once", FakeRV([proj(9, "2000 N Holden Rd Turn"),
                                                        proj(10, "Other", "162")])):
            out = mcp.call("rentvine_list_projects", {"property_id": 162})
        self.assertEqual([p["project_id"] for p in out["projects"]], ["10"])
        self.assertTrue(projects.NAMES <= {t["name"] for t in mcp.TOOLS})
        json.dumps(mcp.TOOLS)


if __name__ == "__main__":
    unittest.main()
