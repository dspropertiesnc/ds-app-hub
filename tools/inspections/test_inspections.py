"""Checks for the inspection rules, using the real file patterns seen in Rentvine (Nov 2026).

Run: python -m unittest tools.inspections.test_inspections
"""
import datetime, io, os, json, tempfile, unittest
from unittest import mock

os.environ.setdefault("INSPECTIONS_DB", os.path.join(tempfile.mkdtemp(), "insp.db"))

from tools.inspections import rules, slack, mcp, pipeline, store

# Importing the package (tools/inspections/__init__) sets up the store before this file can choose its path,
# so point it at a fresh database here: every run starts empty.
store.DB_PATH = os.path.join(tempfile.mkdtemp(), "insp.db")
store.init()


def att(aid, otype, owner=False, tenant=False, fid=1):
    return {"attachment_id": str(aid), "file_id": str(fid), "object_type_id": otype, "object_id": "1",
            "owner": owner, "tenant": tenant}


class TitleTests(unittest.TestCase):
    def test_parse(self):
        p = rules.parse_title("1 Patrick Henry Way - D&S New Vacant Property Inspection inspection-completed-11_24_2026.pdf")
        self.assertEqual(p["address"], "1 Patrick Henry Way")
        self.assertEqual(p["template"], "D&S New Vacant Property Inspection")
        self.assertEqual(p["status"], "completed")
        self.assertEqual(p["date"], "2026-11-24")
        self.assertTrue(p["final"])
        self.assertFalse(p["tenant_conducted"])

    def test_no_extension_and_turn(self):
        p = rules.parse_title("1904 Hardie St - D&S Biannual Walkthrough inspection-completed-3_23_2026")
        self.assertEqual(p["template"], "D&S Biannual Walkthrough")
        t = rules.parse_title("11 Windale Ct - D&S - Turn inspection-completed-9_3_2026.pdf")
        self.assertEqual(t["address"], "11 Windale Ct")
        self.assertEqual(t["template"], "D&S - Turn")
        u = rules.parse_title("102 Wafco Ln, D - D&S New Vacant Property Inspection inspection-completed-9_14_2026.pdf")
        self.assertEqual(u["address"], "102 Wafco Ln, D")

    def test_draft_and_move_in(self):
        p = rules.parse_title("106 Knollwood Dr - D&S Move-in inspection-submitted-for-review-10_4_2026.pdf")
        self.assertEqual(p["status"], "submitted-for-review")
        self.assertFalse(p["final"])
        self.assertTrue(p["tenant_conducted"])
        self.assertTrue(rules.is_tenant_conducted("D&S Move Out"))

    def test_not_a_report(self):
        self.assertIsNone(rules.parse_title("Lease Agreement - Ivan -1904 Hardie St - 11.16.25-11.30.26.pdf"))
        self.assertIsNone(rules.parse_title("Property Insurance - 1904 Hardies St - 05.19.2027.pdf"))


class SharingRuleTests(unittest.TestCase):
    walk = rules.parse_title("1904 Hardie St - D&S Biannual Walkthrough inspection-completed-10_1_2026.pdf")
    movein = rules.parse_title("1010 Idlewood Dr - D&S Move-in inspection-approved-9_26_2026.pdf")
    vacant = rules.parse_title("1 Patrick Henry Way - D&S New Vacant Property Inspection inspection-completed-11_24_2026.pdf")
    draft = rules.parse_title("106 Knollwood Dr - D&S Move-in inspection-submitted-for-review-10_4_2026.pdf")

    def test_agent_report_moves_to_unit(self):
        # Oct 2026 Hardie: unit copy not shared, lease copy shared with owner -> flip it.
        changes, notes = rules.plan_report(self.walk, [att(3701, 7), att(3703, 4, owner=True)])
        got = {c["attachment_id"]: (c["owner"], c["tenant"]) for c in changes}
        self.assertEqual(got, {"3701": (True, False), "3703": (False, False)})
        self.assertEqual(notes, [])

    def test_agent_report_already_right(self):
        # Mar 2026 Hardie after the test was undone: unit copy shared with owner, lease copy not.
        changes, _ = rules.plan_report(self.walk, [att(908, 7, owner=True), att(909, 4)])
        self.assertEqual(changes, [])

    def test_move_in_shares_lease_with_owner_and_tenant(self):
        changes, _ = rules.plan_report(self.movein, [att(3612, 7), att(3613, 4)])
        got = {c["attachment_id"]: (c["owner"], c["tenant"]) for c in changes}
        self.assertEqual(got, {"3613": (True, True)})

    def test_move_in_unshares_unit_copy(self):
        changes, _ = rules.plan_report(self.movein, [att(1, 7, owner=True, tenant=True), att(2, 4, owner=True, tenant=True)])
        got = {c["attachment_id"]: (c["owner"], c["tenant"]) for c in changes}
        self.assertEqual(got, {"1": (False, False)})

    def test_vacant_unit_only(self):
        # 1 Patrick Henry: one unit copy, already shared with owner.
        changes, _ = rules.plan_report(self.vacant, [att(4572, 7, owner=True)])
        self.assertEqual(changes, [])

    def test_move_in_without_lease_copy(self):
        changes, notes = rules.plan_report(self.movein, [att(5, 7)])
        self.assertEqual([(c["owner"], c["tenant"]) for c in changes], [(True, False)])
        self.assertTrue(notes)

    def test_draft_left_alone_until_final_exists(self):
        a = [att(3918, 7, owner=True), att(3919, 4)]
        self.assertEqual(rules.plan_report(self.draft, a, has_final_version=False), ([], []))
        changes, _ = rules.plan_report(self.draft, a, has_final_version=True)
        self.assertEqual([(c["attachment_id"], c["owner"]) for c in changes], [("3918", False)])


class FlagTests(unittest.TestCase):
    def test_flagged_items(self):
        feats = [
            {"name": "Refrigerator", "section": {"name": "Kitchen"}, "rating": "Poor", "notes": "door seal torn",
             "maintenance_flags": [{"note": "Replace seal", "skill": "Appliance", "responsibility": "OWNER"}]},
            {"name": "Sink", "section": {"name": "Kitchen"}, "rating": "Fair", "notes": ""},
            {"name": "Walls", "section": {"name_with_ordinal": "Bedroom 2"}, "rating": "Good", "notes": "nail holes"},
            {"name": "Floors", "section": {"name": "Living Room"}, "rating": "Good", "notes": ""},
            {"name": "Pool", "section": {"name": "Exterior"}, "rating": "Poor", "not_applicable": True},
        ]
        items = rules.flagged_items(feats)
        self.assertEqual([(i["room"], i["item"], i["color"]) for i in items],
                         [("Bedroom 2", "Walls", "comment"), ("Kitchen", "Refrigerator", "red"),
                          ("Kitchen", "Sink", "orange")])
        text = slack.format_alert({"address": "106 Knollwood Dr", "template": "D&S Move-in", "approved": "2026-10-05",
                                   "url": "https://app.getrentcheck.com/inspections/abc"}, items)
        self.assertTrue(text.startswith("<!channel> *Inspection flags: 106 Knollwood Dr*"))
        self.assertIn("Replace seal", text)
        self.assertIn("Owner", text)
        self.assertIn("<https://app.getrentcheck.com/inspections/abc|Open the report in RentCheck>", text)


class McpTests(unittest.TestCase):
    def test_protocol(self):
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18", "capabilities": {}}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertIsNone(mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        names = [t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("inspection_flags", names)
        bad = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "fix_sharing", "arguments": {"address": "x"}}})
        self.assertTrue(bad["result"]["isError"])

    def test_auth(self):
        with mock.patch.object(mcp, "TOKEN", "s3cret"):
            self.assertTrue(mcp.authorized("s3cret", ""))
            self.assertTrue(mcp.authorized(None, "Bearer s3cret"))
            self.assertFalse(mcp.authorized("nope", ""))
        with mock.patch.object(mcp, "TOKEN", ""):
            self.assertFalse(mcp.authorized("", ""))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        store.init()

    def test_plan_groups_copies_and_preview_writes_nothing(self):
        files = [
            {"file_id": "3864", "title": "1904 Hardie St - D&S Biannual Walkthrough inspection-completed-10_1_2026.pdf",
             "created": "2026-10-02 00:03:28"},
            {"file_id": "3866", "title": "1904 Hardie St - D&S Biannual Walkthrough inspection-completed-10_1_2026.pdf",
             "created": "2026-10-02 00:03:29"},
        ]
        for f in files:
            f["parsed"] = rules.parse_title(f["title"])
        atts = {"3864": [att(3701, 7, fid=3864)], "3866": [att(3703, 4, owner=True, fid=3866)]}
        store.set("sharing_mode", "preview")
        with mock.patch.object(pipeline.rv, "configured", return_value=True), \
             mock.patch.object(pipeline.rv, "inspection_files", return_value=files), \
             mock.patch.object(pipeline.rv, "attachments", side_effect=lambda fid: atts[fid]), \
             mock.patch.object(pipeline.rv, "set_sharing") as setter:
            out = pipeline.run_sharing(full=True)
        self.assertEqual(out["changes"], 2)
        setter.assert_not_called()

    def test_live_applies_and_verifies(self):
        files = [{"file_id": "3768", "title": "1010 Idlewood Dr - D&S Move-in inspection-approved-9_26_2026.pdf"},
                 {"file_id": "3769", "title": "1010 Idlewood Dr - D&S Move-in inspection-approved-9_26_2026.pdf"}]
        for f in files:
            f["parsed"] = rules.parse_title(f["title"])
        atts = {"3768": [att(3612, 7, fid=3768)], "3769": [att(3613, 4, fid=3769)]}
        store.set("sharing_mode", "live")
        store.set("share_path", "POST /files/attachments/{id}")
        try:
            with mock.patch.object(pipeline.rv, "configured", return_value=True), \
                 mock.patch.object(pipeline.rv, "inspection_files", return_value=files), \
                 mock.patch.object(pipeline.rv, "attachments", side_effect=lambda fid: atts[fid]), \
                 mock.patch.object(pipeline.rv, "set_sharing") as setter, \
                 mock.patch.object(pipeline.rv, "verify", return_value=True):
                out = pipeline.run_sharing(full=True)
            setter.assert_called_once_with("3613", True, True)
            self.assertEqual(out["done"], 1)
        finally:
            store.set("sharing_mode", "preview")
            store.set("share_path", "")


class RentvineWriteTests(unittest.TestCase):
    def test_share_retries_429(self):
        from tools.inspections import rv
        answers = [(429, ""), (429, ""), (200, {"ok": 1})]
        with mock.patch.object(rv, "_send", side_effect=lambda *a, **k: answers.pop(0)) as snd, \
             mock.patch.object(rv.time, "sleep"):
            self.assertEqual(rv.set_sharing(909, True, False, path="POST /files/attachments/{id}"), {"ok": 1})
        self.assertEqual(snd.call_count, 3)


class RentCheckAuthTests(unittest.TestCase):
    def test_login_then_bearer_and_relogin_on_401(self):
        import base64, time as _t, urllib.error
        from tools.inspections import rentcheck as rc
        def jwt(exp):
            body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
            return "h." + body + ".s"
        calls = []
        state = {"fail_once": True}

        def fake_raw(method, path, body=None, params=None, bearer=None, timeout=45):
            calls.append((method, path, bearer))
            if path == "/v1/oAuth2/emailPasswordAuth":
                return {"data": {"access_token": jwt(int(_t.time()) + 3600), "refresh_token": "r1"}}
            if path == "/v3/inspections" and state["fail_once"]:
                state["fail_once"] = False
                raise urllib.error.HTTPError("u", 401, "x", {}, None)
            return {"data": [{"id": "abc"}]}
        with mock.patch.multiple(rc, APP_ID="a", APP_SECRET="b", EMAIL="e@x.com", PASSWORD="p", TOKEN=""), \
             mock.patch.object(rc, "_raw", side_effect=fake_raw):
            rc._tok.update(access="", refresh="", exp=0)
            self.assertTrue(rc.configured())
            rows = rc.list_inspections(max_pages=1)
        self.assertEqual(rows, [{"id": "abc"}])
        logins = [c for c in calls if c[1] == "/v1/oAuth2/emailPasswordAuth"]
        self.assertEqual(len(logins), 2)          # first sign-in, then again after the 401
        self.assertTrue(all(c[2] for c in calls if c[1] == "/v3/inspections"))

    def test_missing(self):
        from tools.inspections import rentcheck as rc
        with mock.patch.multiple(rc, APP_ID="a", APP_SECRET="b", EMAIL="", PASSWORD="", TOKEN=""):
            self.assertFalse(rc.configured())
            self.assertEqual(rc.missing(), "RENTCHECK_EMAIL, RENTCHECK_PASSWORD")


class ScheduleTests(unittest.TestCase):
    from datetime import date as D

    def nd(self, start, end, mtm, insp, today, annual=False):
        from tools.inspections import schedule as sc
        D = self.D.fromisoformat
        return sc.next_due(D(start) if start else None, D(end) if end else None, mtm, [D(x) for x in insp],
                           today=D(today), annual=annual)

    def test_twelve_month_first_walkthrough(self):
        r = self.nd("2026-12-01", "2027-11-30", False, [], "2026-11-29")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2027-03-01", "ok"))
        self.assertIn("90 days after", r["reason"])

    def test_twelve_month_overdue_then_second(self):
        r = self.nd("2026-06-01", "2027-05-31", False, [], "2026-11-29")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2026-08-30", "overdue"))
        r = self.nd("2026-06-01", "2027-05-31", False, ["2026-09-10"], "2026-11-29")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2027-03-02", "ok"))
        r = self.nd("2026-06-01", "2027-05-31", False, ["2026-09-10"], "2027-02-10")
        self.assertEqual(r["status"], "soon")

    def test_walkthrough_in_first_month_counts(self):
        # 3211 Winchester: lease 7/1, walkthrough 7/22 (69 days before the 9/29 checkpoint) now covers it
        r = self.nd("2026-07-01", "2027-06-30", False, ["2026-07-22"], "2026-12-17")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2027-04-01", "ok"))
        # 4202 Henderson: walkthrough 7/7, before the 8/1 lease started, belongs to the old term
        r = self.nd("2026-08-01", "2027-07-31", False, ["2026-07-07"], "2026-12-17")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2026-10-30", "overdue"))

    def test_missed_first_rolls_to_second(self):
        r = self.nd("2026-01-01", "2026-12-31", False, [], "2026-11-29")
        self.assertEqual(r["due"].isoformat(), "2026-10-02")
        self.assertEqual(r["status"], "overdue")

    def test_both_done(self):
        r = self.nd("2026-01-01", "2026-12-31", False, ["2026-04-05", "2026-10-01"], "2026-11-29")
        self.assertEqual(r["status"], "done")
        self.assertIsNone(r["due"])

    def test_month_to_month_and_long_lease(self):
        r = self.nd("2024-03-01", "", True, ["2026-04-01"], "2026-11-29")
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2026-10-01", "overdue"))
        r = self.nd("2026-01-01", "2027-12-31", False, ["2026-08-15"], "2026-11-29")
        self.assertEqual(r["due"].isoformat(), "2027-02-15")
        self.assertIn("6 months", r["reason"])

    def test_never_inspected_old_lease(self):
        r = self.nd("2020-03-01", "", True, [], "2026-11-29")
        self.assertEqual((r["due"].isoformat(), r["status"], r.get("never")), ("2026-11-29", "overdue", True))

    def test_annual_commercial(self):
        r = self.nd("2025-07-01", "2030-06-30", False, ["2026-01-15"], "2026-11-29", annual=True)
        self.assertEqual((r["due"].isoformat(), r["status"]), ("2027-01-15", "ok"))

    def test_address_normalizing(self):
        from tools.inspections import schedule as sc
        self.assertEqual(sc.norm_address("1010 Idlewood Drive"), sc.norm_address("1010 Idlewood Dr"))
        self.assertEqual(sc.norm_address("102 Wafco Ln, D"), "102 wafco ln d")
        self.assertEqual(sc.norm_address("1560 NC Highway 68 N"), "1560 nc hwy 68 n")

    def test_build_rows(self):
        from tools.inspections import schedule as sc
        files = [{"file_id": "1", "title": "1401 Pebble Drive - D&S Biannual Walkthrough inspection-completed-3_1_2027.pdf"},
                 {"file_id": "2", "title": "1904 Hardie St - D&S Biannual Walkthrough inspection-completed-10_1_2026.pdf"},
                 {"file_id": "3", "title": "1904 Hardie St - D&S Move-in inspection-approved-11_20_2025.pdf"}]
        for f in files:
            f["parsed"] = rules.parse_title(f["title"])
        leases = {"/leases": [
            {"lease": {"leaseID": "94", "primaryLeaseStatusID": "2", "startDate": "2025-11-16", "endDate": "2026-11-30",
                       "isMonthToMonth": "0", "unitID": "54"},
             "unit": {"unitID": "54", "address": "1904 Hardie St", "city": "Greensboro"}, "property": {"propertyID": "63"}},
            {"lease": {"leaseID": "221", "primaryLeaseStatusID": "1", "startDate": "2026-12-01", "endDate": "2027-11-30",
                       "isMonthToMonth": "0"},
             "unit": {"unitID": "169", "address": "1401 Pebble Drive", "city": "Greensboro"}, "property": {}},
            {"lease": {"leaseID": "5", "primaryLeaseStatusID": "3"}, "unit": {}, "property": {}},
            {"lease": {"leaseID": "77", "primaryLeaseStatusID": "2", "startDate": "2026-08-14", "endDate": "2027-08-13"},
             "unit": {"unitID": "90", "address": "1715 W Market St", "name": "Room 3"}, "property": {}}]}
        detail = {"tenants": [{"contact": {"name": "Shay S", "email": "s@x.com", "phone": "3365550101"},
                               "leaseTenant": {"isPrimary": "1", "isActive": "1", "isCosigner": "0"}},
                              {"contact": {"name": "Nofar S", "email": "n@x.com", "phone": ""},
                               "leaseTenant": {"isPrimary": "0", "isActive": "1", "isCosigner": "0"}}],
                  "pets": [{"type": "Dog", "name": "Lilly", "weight": "50"}],
                  "occupants": [{"name": "Child S"}]}

        def fake_get(path, params=None):
            return leases["/leases"] if path == "/leases" else detail
        with mock.patch.object(sc.rv, "inspection_files", return_value=files), \
             mock.patch.object(sc.rv, "_get", side_effect=fake_get), \
             mock.patch.object(sc, "_save"):
            out = sc.build()
        self.assertEqual(out["units"], 2)
        with mock.patch.object(sc, "_save") as sv, \
             mock.patch.object(sc.rv, "inspection_files", return_value=files), \
             mock.patch.object(sc.rv, "_get", side_effect=fake_get):
            sc.build()
            rows = {r["lease_id"]: r for r in sv.call_args[0][0]["rows"]}
        hardie = rows["94"]
        self.assertEqual(hardie["last"]["date"], "2026-10-01")          # move-in report doesn't count
        self.assertEqual(hardie["occupant_count"], 3)
        self.assertEqual(hardie["pets"][0]["type"], "Dog")
        self.assertEqual(rows["221"]["lease_status"], "pending")


class JobResumeTests(unittest.TestCase):
    def test_resumes_schedule_refresh_after_restart(self):
        store.set("job_running", json.dumps({"kind": "schedule",
                                             "started": datetime.datetime.utcnow().isoformat() + "Z"}))
        with mock.patch.object(pipeline, "start_job", return_value=True) as sj:
            self.assertTrue(pipeline.resume_interrupted_job())
        self.assertEqual(sj.call_args[0][0], "schedule")
        self.assertEqual(store.get("job_running"), "")

    def test_ignores_old_or_other_jobs(self):
        store.set("job_running", json.dumps({"kind": "sharing apply",
                                             "started": datetime.datetime.utcnow().isoformat() + "Z"}))
        with mock.patch.object(pipeline, "start_job") as sj:
            self.assertFalse(pipeline.resume_interrupted_job())
        store.set("job_running", json.dumps({"kind": "schedule", "started": "2020-01-01T00:00:00Z"}))
        with mock.patch.object(pipeline, "start_job") as sj2:
            self.assertFalse(pipeline.resume_interrupted_job())
        sj.assert_not_called(); sj2.assert_not_called()


class MoveInTests(unittest.TestCase):
    def setUp(self):
        store.init()

    def test_override_applies_to_open_movein(self):
        from tools.inspections import movein
        rows = [{"id": "abc", "inspection_status": "Scheduled", "inspection_template": {"name": "D&S Move-in"},
                 "property": {"address": "1401 Pebble Drive", "address_2": None, "city": "Greensboro"},
                 "effective_due_date": "2026-12-06T15:00:00.000Z"},
                {"id": "zzz", "inspection_status": "Scheduled", "inspection_template": {"name": "D&S Biannual Walkthrough"},
                 "property": {"address": "1401 Pebble Drive"}}]
        with mock.patch.object(movein.rentcheck, "configured", return_value=True), \
             mock.patch.object(movein.rentcheck, "list_inspections", return_value=rows), \
             mock.patch.object(movein.rentcheck, "request") as req:
            o = movein.add_override("1401 Pebble Drive", "2027-01-05", "2027-01-01", "Moving in 1/1", "John")
        req.assert_called_once_with("PUT", "/v1/inspections/abc",
                                    {"due_date": "2027-01-05 23:59:00", "invite_date": "2027-01-01T13:00:00.000Z"})
        self.assertEqual(o["status"], "applied")

    def test_override_waits_until_inspection_exists(self):
        from tools.inspections import movein
        with mock.patch.object(movein.rentcheck, "configured", return_value=True), \
             mock.patch.object(movein.rentcheck, "list_inspections", return_value=[]), \
             mock.patch.object(movein.rentcheck, "request") as req:
            o = movein.add_override("9 Future Ln", "2099-01-05")
        req.assert_not_called()
        self.assertEqual(o["status"], "pending")

    @staticmethod
    def _lease(lid, uid, addr, start, move_in, name="", status="1"):
        return {"lease": {"leaseID": lid, "unitID": uid, "startDate": start, "moveInDate": move_in,
                          "primaryLeaseStatusID": status},
                "unit": {"unitID": uid, "address": addr, "name": name}, "property": {"address": addr}}

    def _plan(self, leases, today, existing=None):
        from tools.inspections import movein

        def fake_get(path, params=None, retries=2):
            uid = {"77 New Tenant Way": "125", "12 Override Ct": "126"}.get(params.get("search"), "999")
            return {"data": [{"id": "RC-" + uid, "address": params.get("search"), "sync_data": {"id": "unit-" + uid}}]}
        tenants = [{"name": "Pat Doe", "email": "pat@x.com", "cosigner": False},
                   {"name": "Co Signer", "email": "co@x.com", "cosigner": True}]
        with mock.patch.object(movein.rentcheck, "get", side_effect=fake_get), \
             mock.patch.object(movein.rentcheck, "list_inspections", return_value=existing or []), \
             mock.patch("tools.inspections.schedule._lease_detail", return_value=(tenants, [], [])):
            return movein.plan(today=today, leases=leases)

    def test_plan_keeps_new_move_ins_only(self):
        today = datetime.date(2026, 11, 29)
        leases = [self._lease("222", "125", "77 New Tenant Way", "2026-12-01", "2026-12-01"),
                  self._lease("94", "54", "1904 Hardie St", "2026-12-01", "2025-11-16", status="2"),   # renewal
                  self._lease("300", "60", "1715 W Market St", "2026-12-01", "2026-12-01", name="Room 2"),
                  self._lease("301", "61", "5 Later Dr", "2026-12-20", "2026-12-20")]
        rows = self._plan(leases, today)
        self.assertEqual([r["address"] for r in rows], ["77 New Tenant Way"])
        r = rows[0]
        self.assertEqual((r["action"], r["invite"], r["due"], r["rc_property_id"]),
                         ("create", "2026-12-01", "2026-12-06", "RC-125"))
        self.assertEqual([t["name"] for t in r["tenants"]], ["Pat Doe"])          # cosigners don't get it

    def test_plan_skips_when_rentcheck_has_one(self):
        today = datetime.date(2026, 11, 29)
        existing = [{"id": "X1", "inspection_status": "Scheduled", "inspection_template": {"name": "D&S Move-in"},
                     "property": {"id": "RC-125"}, "effective_due_date": "2026-12-06T15:00:00.000Z"}]
        rows = self._plan([self._lease("222", "125", "77 New Tenant Way", "2026-12-01", "2026-12-01")], today, existing)
        self.assertEqual(rows[0]["action"], "exists")

    def test_plan_uses_exception_dates(self):
        from tools.inspections import movein
        today = datetime.date(2026, 11, 29)
        with mock.patch.object(movein.rentcheck, "configured", return_value=True), \
             mock.patch.object(movein.rentcheck, "list_inspections", return_value=[]):
            movein.add_override("12 Override Ct", "2027-01-05", "2027-01-01", "Moving in 1/1")
        rows = self._plan([self._lease("223", "126", "12 Override Ct", "2026-12-01", "2026-12-01")], today)
        self.assertEqual((rows[0]["invite"], rows[0]["due"]), ("2027-01-01", "2027-01-05"))
        self.assertTrue(rows[0]["override_id"])

    def test_create_falls_back_to_tenant_emails(self):
        from tools.inspections import movein
        posts = []

        def fake_request(method, path, body=None, params=None, retries=2):
            posts.append(body)
            if len(posts) == 1:
                raise RuntimeError('RentCheck error 400 on /v2/inspections: {"error":"No residents assigned to perform this inspection"}')
            return {"data": {"success": [{"inspection": {"id": "NEW1"}}], "errors": [], "warnings": []}}
        row = {"lease_id": "990", "unit_id": "125", "rc_property_id": "RC-125", "address": "88 Fallback Rd",
               "start": "2099-12-01", "invite": "2099-12-01", "due": "2099-12-06", "override_id": None,
               "tenants": [{"name": "Pat", "email": "Pat@X.com"}]}
        with mock.patch.object(movein.rentcheck, "request", side_effect=fake_request):
            out = movein.create(row, {"id": "T1", "name": "D&S Move-in"})
        self.assertEqual(out["inspection_id"], "NEW1")
        self.assertEqual(posts[0]["recipients"], {"type": "residents", "resident_type": "future"})
        self.assertEqual(posts[1]["recipients"], {"type": "emails", "emails": ["pat@x.com"]})
        for b in posts:
            self.assertEqual((b["inspection_template_id"], b["property_ids"], b["fast_track"]), ("T1", ["RC-125"], False))
            self.assertEqual((b["invite_date"], b["due_date"]), ("2099-12-01 09:00:00", "2099-12-06 23:59:00"))
        self.assertEqual(store.movein_created_for("990")["status"], "created")

    def test_create_unknown_failure_does_not_retry(self):
        from tools.inspections import movein
        row = {"lease_id": "991", "unit_id": "1", "rc_property_id": "RC-1", "address": "1 Timeout Ln",
               "start": "2099-12-01", "invite": "2099-12-01", "due": "2099-12-06", "tenants": [{"email": "a@x.com"}]}
        with mock.patch.object(movein.rentcheck, "request", side_effect=RuntimeError("read timed out")) as req:
            with self.assertRaises(RuntimeError):
                movein.create(row, {"id": "T1", "name": "D&S Move-in"})
        self.assertEqual(req.call_count, 1)

    def test_preview_creates_nothing(self):
        from tools.inspections import movein
        store.set("movein_mode", "preview")
        rows = [{"lease_id": "992", "address": "3 Preview St", "action": "create", "invite": "2099-12-01",
                 "due": "2099-12-06", "start": "2099-12-01"}]
        with mock.patch.object(movein.rentcheck, "configured", return_value=True), \
             mock.patch.object(movein, "plan", return_value=rows), \
             mock.patch.object(movein, "create") as cr:
            out = movein.run()
        cr.assert_not_called()
        self.assertEqual((out["live"], out["created"]), (False, 0))


class NewPropertyTests(unittest.TestCase):
    def setUp(self):
        store.init()

    EXTRACTED = {"filters": [{"size": "12x12x1", "location": "Room over garage"},
                             {"size": "20x20", "location": "Above stairs"}],
                 "water_shutoff": "Closet floor in the bedroom next to the garage",
                 "appliances": [{"type": "Refrigerator", "brand": "GE", "model": "GWE19JSLPFSS", "serial": "",
                                 "fuel": "unknown", "evidence": "data plate photo", "confidence": "high"},
                                {"type": "Central Air Conditioning", "brand": "Carrier", "model": "48C15320",
                                 "serial": "1234X", "fuel": "unknown", "confidence": "high"},
                                {"type": "Water Heater", "brand": "AO Smith", "model": "GCR-50", "serial": "",
                                 "fuel": "gas", "confidence": "medium"}],
                 "notes": ""}
    CURRENT = {"Filter 1 Size": ("11", "5", "12x12x1"), "Filter 1 Location": ("12", "5", "room over garage"),
               "Filter 2 Size": ("13", "5", ""), "Filter 2 Location": ("14", "5", "Upstairs hall"),
               "Water Shutoff Location": ("17", "5", "")}

    def test_propose(self):
        from tools.inspections import newprop
        cur_apps = [{"id": "222", "type_id": 16, "brand": "", "model": "48C15320", "serial": "", "description": ""}]
        p = newprop.propose(self.EXTRACTED, self.CURRENT, cur_apps)
        acts = {f["field"]: f["action"] for f in p["fields"]}
        # filter 2 in the report (20x20 above the stairs) isn't the one in Rentvine's slot 2 (upstairs hall),
        # so it goes into the empty slot 3 instead of overwriting slot 2
        self.assertEqual(acts, {"Filter 1 Size": "same", "Filter 1 Location": "same", "Filter 3 Size": "set",
                                "Filter 3 Location": "set", "Water Shutoff Location": "set"})
        apps = {a["type"]: a for a in p["appliances"]}
        self.assertEqual(apps["Refrigerator"]["action"], "create")
        self.assertEqual(apps["Central Air Conditioning"]["action"], "update")
        self.assertEqual(apps["Central Air Conditioning"]["fill"], {"brand": "Carrier", "serial": "1234X"})
        self.assertEqual(apps["Water Heater"]["description"], "Gas")

    def test_filters_match_whatever_order_staff_used(self):
        from tools.inspections import newprop
        # 1 Patrick Henry Way: the report lists 20x20 above stairs, (unreachable) master ceiling, 14x24 upstairs
        # hallway; staff put the known sizes first and added the 1" thickness.
        extracted = {"filters": [{"size": "20x20", "location": "Above stairs"},
                                 {"size": "", "location": "Ceiling in master bedroom"},
                                 {"size": "14x24", "location": "Upstairs hallway across from bathroom"}],
                     "water_shutoff": "Red lever behind water heater in garage", "appliances": []}
        current = {"Filter 1 Size": ("1", "5", "20x20x1"), "Filter 1 Location": ("2", "5", "Stairwell"),
                   "Filter 2 Size": ("3", "5", "14x24x1"), "Filter 2 Location": ("4", "5", "Upstairs hallway"),
                   "Filter 3 Size": ("5", "5", ""), "Filter 3 Location": ("6", "5", "primary bedroom ceiling"),
                   "Water Shutoff Location": ("7", "5", "Behind water heater in the garage (red lever)")}
        p = newprop.propose(extracted, current, [])
        self.assertEqual({f["field"]: f["action"] for f in p["fields"]},
                         {"Filter 1 Size": "same", "Filter 1 Location": "same", "Filter 2 Size": "same",
                          "Filter 2 Location": "same", "Filter 3 Location": "same", "Water Shutoff Location": "same"})

    def test_filters_fill_empty_slots_known_sizes_first(self):
        from tools.inspections import newprop
        extracted = {"filters": [{"size": "", "location": "Attic"}, {"size": "16x25", "location": "Hall ceiling"}],
                     "water_shutoff": "", "appliances": []}
        blank = {n: (str(i), "5", "") for i, n in enumerate(newprop.FIELDS)}
        p = newprop.propose(extracted, blank, [])
        got = {f["field"]: f["proposed"] for f in p["fields"]}
        self.assertEqual(got, {"Filter 1 Size": "16x25", "Filter 1 Location": "Hall ceiling",
                               "Filter 2 Location": "Attic"})
        self.assertFalse(newprop.similar_text("Upstairs hallway", "Downstairs hallway"))

    def test_apply_writes_selected_items(self):
        from tools.inspections import newprop
        cur_apps = [{"id": "222", "type_id": 16, "brand": "", "model": "48C15320", "serial": "", "description": ""}]
        prop = newprop.propose(self.EXTRACTED, self.CURRENT, cur_apps)
        store.save_newprop({"inspection_id": "NP1", "address": "1401 Pebble Drive", "unit_id": "169",
                            "property_id": "153", "status": "pending", "proposal": prop})
        rev = store.newprop_for("NP1")
        calls = []
        with mock.patch.object(newprop, "unit_fields", return_value=self.CURRENT), mock.patch.object(newprop, "unit_appliances", return_value=[]), \
             mock.patch.object(newprop.rv, "_send", side_effect=lambda m, p, b: calls.append((m, p, b)) or (200, {})):
            out = newprop.apply(rev, only={"fields": [{"field": "Water Shutoff Location", "proposed": "Bedroom closet"}],
                                           "appliances": [{"index": 0, "model": "GWE19JSLPFSS"}, {"index": 1}]})
        self.assertEqual(calls[0], ("POST", "/custom-fields/values/6/169", {"17": "Bedroom closet",
                                                                              "customFieldCategoryID": "5"}))
        self.assertEqual(calls[1][1], "/properties/153/units/169/appliances")
        self.assertEqual(calls[1][2]["applianceTypeID"], "10")
        self.assertEqual(calls[2], ("POST", "/properties/153/units/169/appliances/222",
                                    {"brand": "Carrier", "serialNumber": "1234X"}))
        self.assertEqual(out["status"], "applied")
        self.assertEqual(store.newprop_for("NP1")["status"], "applied")

    def test_trim_pdf_keeps_relevant_pages(self):
        from tools.inspections import newprop
        from reportlab.pdfgen import canvas
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        for text in ["Bedroom walls", "Living room floor", "General - Air Filter #1 size 20x20", "Photos",
                     "Kitchen - Dishwasher Model Number", "Garage door", "Yard"]:
            c.drawString(72, 720, text); c.showPage()
        c.save()
        out, kept, total = newprop.trim_pdf(buf.getvalue())
        self.assertEqual((kept, total), (4, 7))       # filter page + next, dishwasher page + next

    def test_review_mode_builds_without_writing(self):
        from tools.inspections import newprop
        store.set("newprop_mode", "review")
        store.set("newprop_since", "2026-11-01")
        row = {"id": "NP2", "inspection_template": {"name": "D&S New Vacant Property Inspection"},
               "property": {"id": "RC9", "address": "9 New Home Ct"}, "completed_date": "2026-11-20T10:00:00Z",
               "inspection_status": "Completed"}
        with mock.patch.object(newprop.rentcheck, "configured", return_value=True), \
             mock.patch.object(newprop.rv, "configured", return_value=True), \
             mock.patch.object(newprop.rentcheck, "list_inspections", return_value=[row]), \
             mock.patch.object(newprop.rentcheck, "get", return_value={"data": {"sync_data": {"id": "unit-77"}}}), \
             mock.patch.object(newprop, "unit_for", return_value=("50", "77", "9 New Home Ct")), \
             mock.patch.object(newprop, "find_pdf", return_value=None), \
             mock.patch.object(newprop, "answers", return_value=[]), \
             mock.patch.object(newprop, "extract", return_value=self.EXTRACTED), \
             mock.patch.object(newprop, "unit_fields", return_value=self.CURRENT), \
             mock.patch.object(newprop, "unit_appliances", return_value=[]), \
             mock.patch.object(newprop.rv, "_send") as send:
            out = newprop.run()
        send.assert_not_called()
        self.assertEqual(out["built"], 1, out)
        rev = store.newprop_for("NP2")
        self.assertEqual(rev["status"], "pending")
        self.assertEqual(rev["proposal"]["source"], "answers")


    def test_makeready_data_goes_to_rentvine_auto(self):
        from tools.inspections import newprop
        store.set("newprop_mode", "auto")
        summary = {"filters": [{"size": "16x25x1", "location": "Hall ceiling"}, {"size": "20x20x1", "location": "Bedroom 1"},
                               {"size": "14x20x1", "location": "Upstairs hall"}, {"size": "12x12x1", "location": "Bonus room"}],
                   "water_shutoff": "Crawlspace, left of the door",
                   "appliances": [{"id": "range", "name": "Range", "type": "Stove", "none": False, "brand": "GE",
                                   "model": "JB645", "serial": "", "fuel": "Gas"},
                                  {"id": "microwave", "name": "Microwave", "type": "Microwave", "none": True},
                                  {"id": "hvac_in", "name": "Air handler", "type": "Furnace", "none": False,
                                   "brand": "Goodman", "model": "AVPTC", "serial": "", "fuel": "Heat pump"}]}
        blank = {n: (str(i), "5", "") for i, n in enumerate(newprop.FIELDS)}
        sends = []
        with mock.patch.object(newprop.rv, "configured", return_value=True), \
             mock.patch.object(newprop, "unit_for", return_value=("50", "77", "1904 Hardie St")) as uf, \
             mock.patch.object(newprop, "unit_fields", return_value=blank), \
             mock.patch.object(newprop, "unit_appliances", return_value=[]), \
             mock.patch.object(newprop.rv, "_send", side_effect=lambda m, p, b: sends.append((p, b)) or (200, {})):
            rev = newprop.from_makeready("j1", "1904 Hardie St, Greensboro", "2026-12-18T17:00:00+00:00", summary, "Brooks")
        uf.assert_called_once_with({"address": "1904 Hardie St"})
        self.assertEqual(rev["status"], "applied", rev)
        fields = sends[0][1]
        self.assertEqual(fields[blank["Filter 4 Size"][0]], "12x12x1")          # 4th filter slot (Dec 2026)
        self.assertEqual(fields[blank["Water Shutoff Location"][0]], "Crawlspace, left of the door")
        apps = [b for p, b in sends[1:]]
        self.assertEqual(len(apps), 2)                                            # microwave was "none in unit"
        self.assertEqual(apps[0]["applianceTypeID"], "11")
        self.assertEqual(apps[0]["description"], "Gas")
        self.assertEqual(apps[1]["applianceTypeID"], "7")                         # heat pump air handler = HVAC
        self.assertEqual(apps[1]["description"], "Heat pump")
        with mock.patch.object(newprop.rv, "configured", return_value=True), \
             mock.patch.object(newprop, "unit_for", return_value=(None, None, None)):
            self.assertEqual(newprop.from_makeready("j2", "9 Nowhere Ln", "", summary)["status"], "failed")


class AppointmentTests(unittest.TestCase):
    FACTS_NO_PETS = {"tenants": [{"name": "Pat Doe", "phone": "336-555-0101", "email": "pat@x.com"},
                                 {"name": "Sam Roe", "phone": "336-555-0102", "email": ""}],
                     "pets": [], "pet_notes": [], "address": "1904 Hardie St", "unit_id": "54"}

    def setUp(self):
        store.init()
        store.save_staff([{"id": "brooks", "name": "Brooks", "role": "Inspector", "email": "brooks@x.com",
                           "phone": ""}])
        from tools.inspections import appts
        self.appts = appts
        self.now = datetime.datetime(2026, 12, 1, 9, 0)
        self.p = [mock.patch.object(appts, "now", return_value=self.now),
                  mock.patch.object(appts, "lease_facts", return_value=dict(self.FACTS_NO_PETS)),
                  mock.patch.object(appts.gcal, "configured", return_value=True),
                  mock.patch.object(appts.gcal, "create_event", return_value=("ev1", "https://cal/ev1")),
                  mock.patch.object(appts.gcal, "update_event", return_value=("ev1", "https://cal/ev1")),
                  mock.patch.object(appts.gcal, "cancel_event"),
                  mock.patch.object(appts.contact, "send_text")]
        self.m = [x.start() for x in self.p]
        self.text = self.m[-1]

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_book_invites_and_texts(self):
        a = self.appts.book("94", "2026-12-03", "10:00", "brooks", author="Katie")
        self.assertEqual((a["start"], a["end"], a["status"], a["gcal_event_id"]),
                         ("2026-12-03T10:00:00", "2026-12-03T10:30:00", "scheduled", "ev1"))
        attendees = self.m[3].call_args[0][1]
        self.assertEqual(attendees, ["brooks@x.com", "pat@x.com"])
        phones, body = self.text.call_args[0][0], self.text.call_args[0][1]
        self.assertEqual(phones, ["336-555-0101", "336-555-0102"])
        self.assertIn("Hi Pat and Sam", body)
        self.assertIn("Thu, Dec 3 at 10:00 AM with Brooks", body)
        self.assertIn("/inspections/visit/" + a["token"], body)
        self.assertNotIn("\u2014", body)

    def test_key_entry_rules(self):
        with mock.patch.object(self.appts, "lease_facts", return_value=dict(self.FACTS_NO_PETS, pets=[{"type": "Dog"}])):
            with self.assertRaisesRegex(ValueError, "dog"):
                self.appts.book("95", "2026-12-04", "09:00", "brooks", key_entry=True, end_time="12:00")
        with self.assertRaisesRegex(ValueError, "24 hours"):
            self.appts.book("94", "2026-12-01", "15:00", "brooks", key_entry=True, end_time="17:00")
        a = self.appts.book("94", "2026-12-04", "09:00", "brooks", key_entry=True, end_time="12:00")
        self.assertEqual(a["end"], "2026-12-04T12:00:00")
        self.assertIn("between 9 AM and 12 PM", self.text.call_args[0][1])
        self.assertIn("key", self.text.call_args[0][1])

    def test_conflicts_and_reschedule_and_cancel(self):
        a = self.appts.book("94", "2026-12-05", "10:00", "brooks")
        with self.assertRaisesRegex(ValueError, "Book anyway"):
            self.appts.book("96", "2026-12-05", "10:15", "brooks")
        b = self.appts.reschedule(a["id"], "2026-12-06", "13:30")
        self.assertEqual((b["start"], b["end"]), ("2026-12-06T13:30:00", "2026-12-06T14:00:00"))
        self.m[4].assert_called_once()
        self.assertIn("has moved to Sun, Dec 6 at 1:30 PM", self.text.call_args[0][1])
        c = self.appts.cancel(a["id"], "Tenant traveling")
        self.assertEqual(c["status"], "cancelled")
        self.m[5].assert_called_once_with("ev1")
        with self.assertRaises(ValueError):
            self.appts.cancel(a["id"])

    def test_tenant_request_and_reminder(self):
        a = self.appts.book("94", "2026-12-02", "10:00", "brooks")
        store.update_appointment(a["id"], created="2026-11-30T15:00:00+00:00",
                                 history=[{"at": "2026-11-30T15:00:00+00:00", "what": "Booked", "by": ""}])
        self.text.reset_mock()
        with mock.patch.object(self.appts, "now", return_value=datetime.datetime(2026, 12, 1, 8, 0)):
            self.assertEqual(self.appts.send_reminders()["sent"], 0)        # before 10 AM
        with mock.patch.object(self.appts, "now", return_value=datetime.datetime(2026, 12, 1, 10, 5)):
            self.assertEqual(self.appts.send_reminders()["sent"], 1)
            self.assertEqual(self.appts.send_reminders()["sent"], 0)        # only once
        self.assertIn("tomorrow, Wed, Dec 2 at 10:00 AM", self.text.call_args[0][1])
        from tools.inspections import slack as sl
        with mock.patch.object(sl, "configured", return_value=True), mock.patch.object(sl, "_api") as post:
            r = self.appts.tenant_request(a["token"], "reschedule", "Any weekday after 3")
        self.assertIn("asked to reschedule", post.call_args[0][1]["text"])
        self.assertEqual(r["status"], "reschedule_requested")
        self.assertEqual(r["tenant_request"]["message"], "Any weekday after 3")

    def test_calendar_event_body(self):
        from tools.inspections import gcal
        appt = {"id": 7, "address": "1904 Hardie St", "kind": "Routine maintenance walkthrough", "start": "2026-12-03T10:00:00",
                "end": "2026-12-03T10:30:00", "key_entry": False}
        b = gcal._event_body(appt, ["Brooks@x.com", "brooks@x.com", "pat@x.com", ""], "desc")
        self.assertEqual(b["summary"], "Inspection: 1904 Hardie St (Routine maintenance walkthrough)")
        self.assertEqual(b["start"], {"dateTime": "2026-12-03T10:00:00", "timeZone": "America/New_York"})
        self.assertEqual([a["email"] for a in b["attendees"]], ["brooks@x.com", "pat@x.com"])

    def test_visit_page_is_public(self):
        a = self.appts.book("94", "2026-12-07", "11:00", "brooks")
        import app as hub
        with mock.patch.object(hub, "APP_PASSWORD", "secret"):
            c = hub.app.test_client()
            self.assertEqual(c.get("/inspections/appointments").status_code, 302)       # staff page needs sign-in
            page = c.get("/inspections/visit/" + a["token"])
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"I need a different time", page.data)
            self.assertEqual(c.get("/inspections/visit/nope").status_code, 404)
            r = c.post("/inspections/visit/" + a["token"], json={"what": "cancel", "message": "Out of town"})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(store.appointment(a["id"])["status"], "cancel_requested")


class TemplateAndContactTests(unittest.TestCase):
    def setUp(self):
        store.init()
        store.set("msg_templates", "{}")

    def test_render_pets_blocks_and_placeholders(self):
        from tools.inspections import msgtemplates as mt
        t = "Hi {first_names} at {address}. [pets]Secure pets.[/pets][no pets]We can bring a key.[/no pets]"
        self.assertEqual(mt.render(t, {"first_names": "Pat", "address": "1 A St"}, pets=True), "Hi Pat at 1 A St. Secure pets.")
        self.assertEqual(mt.render(t, {"first_names": "Pat", "address": "1 A St"}, pets=False),
                         "Hi Pat at 1 A St. We can bring a key.")
        self.assertEqual(mt.first_names([{"name": "Pat Doe"}, {"name": "Co Signer", "cosigner": True}, {"name": "Sam Roe"}]),
                         "Pat and Sam")

    def test_email_html_and_signature(self):
        from tools.inspections import msgtemplates as mt
        body = mt.render(mt.get("walkthrough_email_body"), {"first_names": "Pat", "address": "1 A St"}, pets=False)
        self.assertIn("routine maintenance walkthrough at 1 A St", body)
        self.assertNotIn("biannual", body.lower())
        self.assertIn("we can bring a key", body)
        text, html = mt.email_parts(body)
        self.assertTrue(text.rstrip().endswith("dspropertiesnc.com"))
        self.assertIn("<b>What to Expect During the Walkthrough:</b>", html)
        self.assertIn("<li", html)
        mt.save({"walkthrough_text": "Custom {address}"})
        self.assertEqual(mt.get("walkthrough_text"), "Custom {address}")
        mt.save({"walkthrough_text": ""})
        self.assertEqual(mt.get("walkthrough_text"), mt.DEFAULTS["walkthrough_text"])

    def test_send_goes_to_tenants_not_cosigners(self):
        from tools.inspections import contact, schedule as sc
        data = {"rows": [{"lease_id": "77", "address": "9 Test Ln", "pets": [], "tenants": [
            {"name": "Pat Doe", "phone": "336-555-0101", "email": "pat@x.com", "cosigner": False},
            {"name": "Mom Cosign", "phone": "336-555-0199", "email": "mom@x.com", "cosigner": True}]}]}
        import app as hub
        with mock.patch.object(sc, "load", return_value=data), \
             mock.patch.object(contact, "send_text", return_value=["+13365550101"]) as st, \
             mock.patch.object(contact.mailer, "send", return_value="info@") as ms, \
             mock.patch.object(contact, "email_configured", return_value=True):
            r = hub.app.test_client().post("/inspections/api/contact/send", json={
                "lease_id": "77", "channels": ["text", "email"], "text": "Hi", "subject": "S", "email": "Body",
                "phones": ["336-555-0199"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(st.call_args[0][0], ["336-555-0101"])
        self.assertEqual(ms.call_args[0][0], ["pat@x.com"])
        self.assertIn("<div", ms.call_args[1]["html"])

    def test_create_walkthrough_in_rentcheck(self):
        from tools.inspections import rcwalk, schedule as sc, movein
        store.save_staff([{"id": "brooks", "name": "Brooks", "email": "brooks@x.com"}])
        data = {"rows": [{"lease_id": "94", "address": "1904 Hardie St", "unit_id": "54", "due": "2026-01-01"}]}
        posts = []

        def fake_request(method, path, body=None, params=None, retries=2):
            posts.append(body)
            return {"data": {"success": [{"inspection": {"id": "W1"}}], "errors": []}}
        with mock.patch.object(sc, "load", return_value=data), \
             mock.patch.object(rcwalk, "open_inspections", return_value={}), \
             mock.patch.object(rcwalk, "walkthrough_template", return_value={"id": "T9", "name": "D&S Biannual Walkthrough"}), \
             mock.patch.object(movein, "rc_property", return_value={"id": "RC54"}), \
             mock.patch.object(rcwalk.rentcheck, "request", side_effect=fake_request):
            out = rcwalk.create_walkthrough("94", "brooks")
        b = posts[0]
        self.assertEqual(out["inspection_id"], "W1")
        self.assertEqual((b["inspection_template_id"], b["property_ids"], b["fast_track"]), ("T9", ["RC54"], True))
        self.assertEqual(b["recipients"], {"type": "teammates", "teammate_emails": {"RC54": ["brooks@x.com"]}})


class StuckReminderTests(unittest.TestCase):
    ROWS = [{"id": "S1", "inspection_status": "Started", "progress_pct": 36, "effective_due_date": "2026-07-03T15:00:00Z",
             "inspection_template": {"name": "D&S Biannual Walkthrough"}, "property": {"address": "2731 Shady Lawn Dr"},
             "assigned_recipients": {"type": "teammates", "emails": ["tblanier@gmail.com"]}},
            {"id": "S2", "inspection_status": "Started", "progress_pct": 0, "effective_due_date": "2026-10-01T15:00:00Z",
             "inspection_template": {"name": "D&S Move-out"}, "property": {"address": "2886 Price Rd"},
             "assigned_recipients": {"type": "residents", "emails": ["tenant@x.com"]}},
            {"id": "S3", "inspection_status": "Started", "progress_pct": 10, "effective_due_date": "2026-10-12T15:00:00Z",
             "inspection_template": {"name": "D&S New Occupied Property Inspection"},
             "property": {"address": "8 Sold Ave"}, "assigned_recipients": {"type": "teammates", "emails": ["tblanier@gmail.com"]}}]

    def setUp(self):
        store.init()
        store.set("stuck_ignore", "{}")
        store.set("stuck_last_sent", "")
        store.set("stuck_channels", "both")
        store.set("schedule_skip", json.dumps([{"address": "8 Sold Ave", "reason": "being sold"}]))
        store.save_staff([{"id": "brooks", "name": "Brooks Lanier", "email": "brooks@dspropertiesnc.com",
                           "phone": "(336) 963-9143", "rentcheck_email": "tblanier@gmail.com"}])

    def tearDown(self):
        store.set("schedule_skip", "[]")

    def test_find_matches_rentcheck_login_and_skips_residents_and_sold(self):
        from tools.inspections import stuck
        with mock.patch.object(stuck.rentcheck, "list_inspections", return_value=self.ROWS):
            items = stuck.find()
        self.assertEqual([i["id"] for i in items], ["S1", "S3"])
        self.assertEqual(items[0]["inspector_id"], "brooks")
        self.assertTrue(items[1]["ignored"])                     # taken off the schedule

    def test_daily_send_once_on_weekdays(self):
        from tools.inspections import stuck
        mon_9 = datetime.datetime(2026, 11, 30, 9, 0, tzinfo=stuck.TZ)
        sun_9 = datetime.datetime(2026, 11, 29, 9, 0, tzinfo=stuck.TZ)
        mon_7 = datetime.datetime(2026, 11, 30, 7, 0, tzinfo=stuck.TZ)
        with mock.patch.object(stuck.rentcheck, "configured", return_value=True), \
             mock.patch.object(stuck.rentcheck, "list_inspections", return_value=self.ROWS), \
             mock.patch.object(stuck.contact, "send_email") as em, mock.patch.object(stuck.contact, "send_text") as tx:
            self.assertIsNone(stuck.maybe_send(sun_9))
            self.assertIsNone(stuck.maybe_send(mon_7))
            out = stuck.maybe_send(mon_9)
            self.assertIsNone(stuck.maybe_send(mon_9.replace(hour=10)))     # once a day
        self.assertEqual(out["sent"][0]["count"], 1)
        self.assertEqual(em.call_args[0][0], ["brooks@dspropertiesnc.com"])
        self.assertEqual(tx.call_args[0][0], ["(336) 963-9143"])
        self.assertIn("2731 Shady Lawn Dr (36%)", tx.call_args[0][1])
        self.assertNotIn("8 Sold Ave", em.call_args[0][2])

    def test_stop_reminding(self):
        from tools.inspections import stuck
        stuck.set_ignore("S1", True, "John", "2731 Shady Lawn Dr")
        with mock.patch.object(stuck.rentcheck, "list_inspections", return_value=self.ROWS), \
             mock.patch.object(stuck.contact, "send_email") as em, mock.patch.object(stuck.contact, "send_text"):
            out = stuck.send(force=True)
        self.assertEqual(out["sent"], [])
        em.assert_not_called()


class ChatTests(unittest.TestCase):
    def test_tool_loop_requires_confirm(self):
        from tools.inspections import assistant
        from types import SimpleNamespace as NS

        class Block(NS):
            def model_dump(self, exclude_none=False):
                return {k: v for k, v in vars(self).items()}
        replies = [
            NS(stop_reason="tool_use", content=[Block(type="tool_use", id="t1", name="set_move_in_due_date",
                                                      input={"address": "1401 Pebble Drive", "due_date": "2027-01-05"})]),
            NS(stop_reason="end_turn", content=[Block(type="text", text="Should I set 1401 Pebble Drive due 1/5/27?")]),
        ]
        fake = mock.MagicMock()
        fake.messages.create.side_effect = lambda **kw: replies.pop(0)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), \
             mock.patch("anthropic.Anthropic", return_value=fake):
            out = assistant.chat([{"role": "user", "content": "Pebble moves in 1/1, give them until 1/5"}])
        self.assertIn("1401 Pebble", out["reply"])
        self.assertEqual(out["actions"], [{"tool": "set_move_in_due_date", "ok": False,
                                           "error": "Ask the user to confirm first, then call again with confirm=true."}])

    def test_mcp_lists_movein_tools(self):
        names = [t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("set_move_in_due_date", names)
        self.assertIn("create_move_in_inspections", names)


class AppTests(unittest.TestCase):
    def test_routes(self):
        import app as hub
        c = hub.app.test_client()
        self.assertEqual(c.get("/inspections/").status_code, 200)
        self.assertEqual(c.get("/inspections/api/status").status_code, 200)
        self.assertEqual(c.post("/inspections/mcp/wrong", json={}).status_code, 401)
        self.assertIn(b"Inspections", c.get("/").data)
        home = c.get("/").data
        self.assertNotIn(b"Inspection Schedule", home)          # one Inspections app now, not three tiles
        self.assertNotIn(b"Inspection Appointments", home)
        for path in ("/inspections/calendar", "/inspections/settings", "/inspections/automation",
                     "/inspections/templates", "/inspections/unit-data"):
            page = c.get(path)
            self.assertEqual(page.status_code, 200, path)
            self.assertIn(b"Schedule visits", page.data, path)    # shared header and scheduling sheet
        today = c.get("/inspections/")
        self.assertIn(b'class="on" data-tab="today"', today.data)
        moved = c.get("/inspections/appointments?appt=5")
        self.assertEqual(moved.status_code, 302)
        self.assertTrue(moved.headers["Location"].endswith("/inspections/calendar?appt=5"))
        for api in ("today", "today/count", "homes", "offers"):
            self.assertEqual(c.get("/inspections/api/" + api).status_code, 200, api)
        self.assertIn("count", c.get("/inspections/api/today/count").get_json())
        self.assertEqual(c.get("/inspections/schedule").status_code, 200)
        self.assertIn(b"Ask Claude", c.get("/inspections/schedule").data)
        self.assertIn(b"Move-in inspections", c.get("/inspections/automation").data)
        self.assertEqual(c.get("/inspections/api/schedule").status_code, 200)
        r = c.post("/inspections/api/notes", json={"lease_id": "94", "address": "1904 Hardie St",
                                                   "kind": "unauthorized_pet", "text": "Cat in back bedroom"})
        self.assertEqual(r.get_json()["notes"][0]["label"], "Unauthorized pet")
        self.assertEqual(c.post("/inspections/api/contact/text", json={"phones": ["3365550101"], "body": "hi"}).status_code, 400)
        r = c.post("/inspections/api/schedule/skip", json={"address": "1813 Willora St", "reason": "Being sold"})
        self.assertEqual(r.get_json()["skipped"][0]["reason"], "Being sold")
        from tools.inspections import schedule as sc
        self.assertTrue(sc.is_skipped("1813 Willora St, A"))
        self.assertTrue(sc.is_skipped("1813 Willora Street"))
        self.assertFalse(sc.is_skipped("1815 Willora St"))
        self.assertFalse(sc.is_skipped("18130 Willora St"))
        c.post("/inspections/api/schedule/skip", json={"address": "1813 Willora St", "undo": True})
        self.assertFalse(sc.is_skipped("1813 Willora St"))


if __name__ == "__main__":
    unittest.main()


# ---------- backfill: fill-only merge ----------
def _bf_fields(**vals):
    from tools.inspections import newprop
    return {n: (str(i), "5", vals.get(n.replace(" ", "_").lower(), "")) for i, n in enumerate(newprop.FIELDS)}


def _insp(template, date):
    return {"id": template + date, "template": template, "completed": date, "address": "1 Main St", "unit": ""}


def test_backfill_never_overwrites_fields():
    from tools.inspections import backfill
    fields = _bf_fields(filter_1_size="16x25x1", water_shutoff_location="Crawlspace")
    ex = {"filters": [{"size": "20x25x1", "location": "Hallway ceiling", "confidence": "high"}],
          "water_shutoff": "Under kitchen sink", "appliances": []}
    p = backfill.merge(fields, [], [(_insp("D&S Biannual Walkthrough", "2026-10-01"), ex)])
    got = {f["field"]: f["value"] for f in p["fields"]}
    assert "Filter 1 Size" not in got and "Water Shutoff Location" not in got
    assert any(c.get("field") == "Water Shutoff Location" for c in p["conflicts"])


def test_backfill_newer_report_wins_and_older_fills_gaps():
    from tools.inspections import backfill
    fields = _bf_fields()
    new = {"filters": [{"size": "20x20x1", "location": "", "confidence": "high"}], "water_shutoff": "", "appliances": []}
    old = {"filters": [{"size": "16x20x1", "location": "Hall", "confidence": "high"},
                       {"size": "20x20x1", "location": "Primary bedroom closet", "confidence": "high"}],
           "water_shutoff": "Crawlspace by the front door", "appliances": []}
    p = backfill.merge(fields, [], [(_insp("D&S Move-in", "2026-09-01"), new),
                                    (_insp("D&S New Vacant Property Inspection", "2025-05-01"), old)])
    got = {f["field"]: f["value"] for f in p["fields"]}
    assert got["Filter 1 Size"] == "20x20x1"
    assert got["Filter 1 Location"] == "Primary bedroom closet"      # paired by size with the newer filter
    assert got["Water Shutoff Location"] == "Crawlspace by the front door"


def test_backfill_old_report_does_not_add_back_replaced_appliance():
    from tools.inspections import backfill
    newer = {"filters": [], "appliances": [{"type": "Refrigerator", "brand": "Samsung", "model": "RF28", "serial": "",
                                            "fuel": "unknown", "confidence": "high"}]}
    older = {"filters": [], "appliances": [{"type": "Refrigerator", "brand": "LG", "model": "LFX1", "serial": "S1",
                                            "fuel": "unknown", "confidence": "high"},
                                           {"type": "Dishwasher", "brand": "Bosch", "model": "SHX", "serial": "D9",
                                            "fuel": "unknown", "confidence": "high"}]}
    p = backfill.merge(_bf_fields(), [], [(_insp("D&S Biannual Walkthrough", "2026-10-01"), newer),
                                          (_insp("D&S Move-in", "2025-03-01"), older)])
    adds = [a for a in p["appliances"] if a["action"] == "create"]
    fridge = [a for a in adds if a["type"] == "Refrigerator"]
    assert len(fridge) == 1 and fridge[0]["brand"] == "Samsung" and fridge[0]["serial"] == ""   # no LG serial
    assert any(a["type"] == "Dishwasher" for a in adds)        # newer report didn't cover dishwashers


def test_backfill_fills_only_blank_appliance_details():
    from tools.inspections import backfill
    cur = [{"id": "7", "type_id": 13, "brand": "Rheem", "model": "", "serial": "", "description": "Gas"}]
    ex = {"filters": [], "appliances": [{"type": "Water Heater", "brand": "Rheem", "model": "XG40", "serial": "Q1",
                                         "fuel": "electric", "confidence": "high"}]}
    p = backfill.merge(_bf_fields(), cur, [(_insp("D&S Move-in", "2026-01-01"), ex)])
    up = p["appliances"][0]
    assert up["action"] == "update" and up["fill"] == {"model": "XG40", "serial": "Q1"}    # "Gas" kept


def test_backfill_skips_appliance_with_different_model():
    from tools.inspections import backfill
    cur = [{"id": "7", "type_id": 10, "brand": "Whirlpool", "model": "WRT1", "serial": "", "description": ""}]
    ex = {"filters": [], "appliances": [{"type": "Refrigerator", "brand": "Whirlpool", "model": "WRS9", "serial": "Z",
                                         "fuel": "unknown", "confidence": "high"}]}
    p = backfill.merge(_bf_fields(), cur, [(_insp("D&S Move-in", "2026-01-01"), ex)])
    assert p["appliances"] == [] and p["conflicts"]


def test_backfill_no_phantom_filter_slot():
    from tools.inspections import backfill
    fields = _bf_fields(filter_1_size="16x25x1", filter_1_location="Hallway", filter_2_size="14x20x1",
                        filter_2_location="Bedroom")
    ex = {"filters": [{"size": "20x20x1", "location": "", "confidence": "high"}], "appliances": []}
    p = backfill.merge(fields, [], [(_insp("D&S Move-in", "2026-11-07"), ex)])
    assert not any(f["field"].startswith("Filter 3") for f in p["fields"])


def test_backfill_extra_filter_added_when_report_agrees():
    from tools.inspections import backfill
    fields = _bf_fields(filter_1_size="16x25x1", filter_1_location="Hallway")
    ex = {"filters": [{"size": "16x25x1", "location": "Hall ceiling", "confidence": "high"},
                      {"size": "14x20x1", "location": "Primary bedroom", "confidence": "high"}], "appliances": []}
    p = backfill.merge(fields, [], [(_insp("D&S Biannual Walkthrough", "2026-10-01"), ex)])
    got = {f["field"]: f["value"] for f in p["fields"]}
    assert got == {"Filter 2 Size": "14x20x1", "Filter 2 Location": "Primary bedroom"}


def test_backfill_ignores_placeholder_values():
    from tools.inspections import backfill
    ex = {"filters": [], "water_shutoff": "<UNKNOWN>", "appliances": [
        {"type": "Dishwasher", "brand": "Bosch", "model": "N/A", "serial": "Not visible", "fuel": "unknown",
         "confidence": "high"}]}
    p = backfill.merge(_bf_fields(), [], [(_insp("D&S Biannual Walkthrough", "2026-03-23"), ex)])
    assert p["fields"] == []
    assert p["appliances"][0]["model"] == "" and p["appliances"][0]["serial"] == ""
    ex2 = dict(ex, water_shutoff="Not applicable")
    assert backfill.merge(_bf_fields(), [], [(_insp("D&S Move-in", "2026-03-23"), ex2)])["fields"] == []


def test_backfill_retry_does_not_add_twice():
    from unittest import mock
    from tools.inspections import backfill
    prop = {"fields": [], "appliances": [
        {"action": "create", "type_id": 11, "type": "Stove", "brand": "Whirlpool", "model": "", "serial": "",
         "description": "Electric", "source": "x"},
        {"action": "create", "type_id": 5, "type": "Dishwasher", "brand": "Bosch", "model": "", "serial": "",
         "description": "", "source": "x"}], "conflicts": []}
    first = {"fields": {}, "created": [{"id": "9", "type": "Stove", "body": {
        "applianceTypeID": "11", "brand": "Whirlpool", "modelNumber": "", "serialNumber": "", "description": "Electric"}}],
        "filled": [], "written": ["Added Stove: Whirlpool / Electric"], "errors": ["Dishwasher: Rentvine said 429"]}
    backfill._save("41", property_id="31", address="1 Test St", status="apply_queued", proposal=prop, applied=first)
    calls = []
    with mock.patch.object(backfill.newprop, "unit_fields", return_value={}), \
         mock.patch.object(backfill.newprop, "unit_appliances", return_value=[]), \
         mock.patch.object(backfill.rv, "_send", side_effect=lambda m, p, b: calls.append(b) or (200, {"applianceID": "10"})):
        res = backfill.apply_unit("41")
    assert [c.get("applianceTypeID") for c in calls] == ["5"]
    rec = backfill.row("41")["applied"]
    assert [c["id"] for c in rec["created"]] == ["9", "10"] and backfill.row("41")["status"] == "applied"
