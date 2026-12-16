"""D&S Rentvine connector checks. No network: Rentvine is mocked at client._once.

Run: python -m unittest tools.rvapi.test_rvapi
"""
import os, io, json, base64, tempfile, unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["RVAPI_DB"] = os.path.join(TMP, "rvapi.json")
os.environ["RENTVINE_MCP_TOKEN"] = "tok-test"
os.environ["HUB_PUBLIC_URL"] = "https://tools.example.com"
os.environ.setdefault("APP_PASSWORD", "pw")

from tools.rvapi import client, mcp
from tools.renewals import rentvine as base


class FakeRV:
    """Records calls; answers like Rentvine."""
    def __init__(self, fail_approve=0):
        self.calls = []
        self.next_bill = 5001
        self.fail_approve = fail_approve

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body, content_type))
        if method == "POST" and path == "/accounting/bills":
            bid = self.next_bill
            self.next_bill += 1
            return 200, {"bill": {"billID": bid, "reference": body.get("reference")}}
        if method == "POST" and path.endswith("/approve"):
            if self.fail_approve:
                self.fail_approve -= 1
                return 500, "server error"
            return 200, {"bill": {"billID": int(path.split("/")[3]), "isApproved": True}}
        if method == "GET" and path.startswith("/accounting/bills/"):
            return 200, {"bill": {"billID": int(path.split("/")[3])}}
        if method == "POST" and path == "/files":
            return 200, {"file": {"fileID": 777, "name": "x"}}
        if method == "GET" and path == "/accounting/bills":
            return 200, []
        return 404, "not found"

    def posts(self, path):
        return [c for c in self.calls if c[0] == "POST" and c[1] == path]


BILL = {"idempotency_key": "gmail-abc", "payee_contact_id": 321, "bill_date": "2026-12-10", "date_due": "2026-12-24",
        "reference": "INV-88", "description": "1401 - plumbing repair #INV-88", "work_order_id": 9001,
        "charges": [{"ledger_id": 960, "charge_account_id": 37, "amount": "$1,250.5",
                     "description": "Plumbing repair"},
                    {"ledger_id": 960, "charge_account_id": 41, "amount": 25, "description": "Project Oversight Fee"}]}


def setUpModule():
    base.ACCOUNT, base.KEY, base.SECRET = "dsp", "k", "s"
    client._last_call[0] = 0


class TestBody(unittest.TestCase):
    def test_maps_every_field(self):
        b = client.build_bill_body(dict(BILL, payment_memo="memo", service_account_number="12345",
                                        utility_period_start_date="2026-11-01", utility_period_end_date="2026-11-30",
                                        markup_percent=10))
        self.assertEqual(b["payeeContactID"], 321)
        self.assertEqual(b["billDate"], "2026-12-10")
        self.assertEqual(b["dateDue"], "2026-12-24")
        self.assertEqual(b["reference"], "INV-88")
        self.assertEqual(b["description"], "1401 - plumbing repair #INV-88")
        self.assertEqual(b["paymentMemo"], "memo")
        self.assertEqual(b["workOrderID"], 9001)
        self.assertEqual(b["serviceAccountNumber"], "12345")
        self.assertEqual(b["utilityPeriodEndDate"], "2026-11-30")
        self.assertEqual(b["charges"][0], {"ledgerID": 960, "chargeAccountID": 37, "amount": "1250.50",
                                           "description": "Plumbing repair"})
        self.assertEqual(b["charges"][1]["amount"], "25.00")
        self.assertNotIn("idempotencyKey", b)

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            client.build_bill_body(dict(BILL, bill_date="12/10/2026"))
        with self.assertRaises(ValueError):
            client.build_bill_body(dict(BILL, charges=[]))
        with self.assertRaises(ValueError):
            client.build_bill_body(dict(BILL, charges=[{"ledger_id": 1, "amount": 5}]))
        with self.assertRaises(ValueError):
            client.build_bill_body(dict(BILL, payee_contact_id=None))


class TestCreate(unittest.TestCase):
    def setUp(self):
        if os.path.exists(os.environ["RVAPI_DB"]):
            os.remove(os.environ["RVAPI_DB"])

    def test_create_and_approve_once(self):
        rv = FakeRV()
        with mock.patch.object(client, "_once", rv):
            r1 = client.create_bill(dict(BILL))
            r2 = client.create_bill(dict(BILL))
        self.assertEqual(r1["bill_id"], 5001)
        self.assertTrue(r1["approved"])
        self.assertTrue(r1["url"].endswith("/accounting/payables/bills/5001"))
        self.assertEqual(r2["bill_id"], 5001)
        self.assertTrue(r2["duplicate_call"])
        self.assertEqual(len(rv.posts("/accounting/bills")), 1, "a retry must never make a second bill")
        self.assertEqual(len([c for c in rv.calls if c[1].endswith("/approve")]), 1)

    def test_requires_idempotency_key(self):
        with self.assertRaises(ValueError):
            client.create_bill(dict(BILL, idempotency_key=""))

    def test_approve_failure_then_retry_only_approves(self):
        rv = FakeRV(fail_approve=1)
        with mock.patch.object(client, "_once", rv):
            r1 = client.create_bill(dict(BILL))
            self.assertFalse(r1["approved"])
            self.assertIn("approve_error", r1)
            r2 = client.create_bill(dict(BILL))
        self.assertTrue(r2["approved"])
        self.assertEqual(len(rv.posts("/accounting/bills")), 1)

    def test_unapproved_when_asked(self):
        rv = FakeRV()
        with mock.patch.object(client, "_once", rv):
            r = client.create_bill(dict(BILL, idempotency_key="k2", approve=False))
        self.assertFalse(r["approved"])
        self.assertFalse([c for c in rv.calls if c[1].endswith("/approve")])

    def test_permission_error_is_readable(self):
        with mock.patch.object(client, "_once", lambda *a, **k: (403, '{"error":"Permission Denied"}')):
            with self.assertRaises(client.RentvineError) as cm:
                client.create_bill(dict(BILL, idempotency_key="k3"))
        self.assertIn("Roles", str(cm.exception))


class TestUpload(unittest.TestCase):
    def setUp(self):
        if os.path.exists(os.environ["RVAPI_DB"]):
            os.remove(os.environ["RVAPI_DB"])

    def test_multipart_and_no_double_attach(self):
        rv = FakeRV()
        pdf = b"%PDF-1.4 test bytes"
        with mock.patch.object(client, "_once", rv):
            r1 = client.upload_file("bill", 5001, "Invoice INV-88.pdf", pdf)
            r2 = client.upload_file(5, "5001", "Invoice INV-88.pdf", pdf)
        self.assertEqual(r1["file_id"], 777)
        self.assertTrue(r2["already_attached"])
        posts = rv.posts("/files")
        self.assertEqual(len(posts), 1)
        method, path, params, body, ctype = posts[0]
        self.assertEqual(params["objectTypeID"], 5)
        self.assertEqual(params["objectID"], 5001)
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="file"; filename="Invoice INV-88.pdf"', body)
        self.assertIn(b"Content-Type: application/pdf", body)
        self.assertIn(pdf, body)

    def test_limits(self):
        with self.assertRaises(ValueError):
            client.upload_file("bill", 1, "a.pdf", b"")
        with self.assertRaises(ValueError):
            client.upload_file("nope", 1, "a.pdf", b"x")


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as hub
        cls.c = hub.app.test_client()

    def setUp(self):
        if os.path.exists(os.environ["RVAPI_DB"]):
            os.remove(os.environ["RVAPI_DB"])

    def rpc(self, method, params=None, tok="tok-test"):
        return self.c.post("/rentvine/mcp/" + tok, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                                          "params": params or {}})

    def test_token_with_slashes_and_plus(self):
        with mock.patch.dict(os.environ, {"RENTVINE_MCP_TOKEN": "Au/xr7+Q/z=="}):
            ok = self.c.post("/rentvine/mcp/Au/xr7+Q/z==", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            bad = self.c.post("/rentvine/mcp/Au/xr7+Q/zz", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(bad.status_code, 401)

    def test_mcp_auth_and_tools(self):
        self.assertEqual(self.rpc("tools/list", tok="wrong").status_code, 401)
        r = self.rpc("tools/list")
        self.assertEqual(r.status_code, 200)
        names = [t["name"] for t in r.get_json()["result"]["tools"]]
        self.assertIn("rentvine_create_bill", names)
        self.assertIn("rentvine_start_upload", names)

    def test_create_bill_over_mcp(self):
        rv = FakeRV()
        with mock.patch.object(client, "_once", rv):
            r = self.rpc("tools/call", {"name": "rentvine_create_bill", "arguments": BILL}).get_json()
        self.assertFalse(r["result"]["isError"], r)
        self.assertIn('"bill_id":5001', r["result"]["content"][0]["text"])

    def test_upload_link_flow(self):
        r = self.rpc("tools/call", {"name": "rentvine_start_upload",
                                    "arguments": {"object_type": "lease", "object_id": 2963,
                                                  "filename": "Lease - 1401 Pebble.pdf"}}).get_json()
        info = json.loads(r["result"]["content"][0]["text"])
        self.assertTrue(info["upload_url"].startswith("https://tools.example.com/rentvine/upload/"))
        path = info["upload_url"].replace("https://tools.example.com", "")
        rv = FakeRV()
        with mock.patch.object(client, "_once", rv):
            up = self.c.post(path, data={"file": (io.BytesIO(b"%PDF big lease"), "local.pdf")},
                             content_type="multipart/form-data")
            self.assertEqual(up.status_code, 200, up.data)
            self.assertEqual(up.get_json()["filename"], "Lease - 1401 Pebble.pdf")
            again = self.c.post(path, data={"file": (io.BytesIO(b"x"), "x.pdf")}, content_type="multipart/form-data")
        self.assertEqual(again.status_code, 410, "upload links are single-use")
        self.assertEqual(rv.posts("/files")[0][2]["objectTypeID"], 4)

    def test_base64_upload(self):
        rv = FakeRV()
        with mock.patch.object(client, "_once", rv):
            r = self.rpc("tools/call", {"name": "rentvine_upload_base64", "arguments": {
                "object_type": 7, "object_id": 12, "filename": "floor plan.png",
                "base64_content": base64.b64encode(b"\x89PNG data").decode()}}).get_json()
        self.assertFalse(r["result"]["isError"], r)
        self.assertIn(b"Content-Type: image/png", rv.posts("/files")[0][3])




class TestScreeningRecord(unittest.TestCase):
    INP = {"property": "2608 Fore St, Greensboro, NC 27407", "applicantNames": "Lashanda T Harris", "rent": 1150,
           "incomes": ["961.34"], "credits": ["612"], "historyMonths": "0", "collections": "none",
           "collectionsBalance": "0", "dti": "81.75", "filings": 0, "boomScore": 7.5,
           "prechecks": {"allAdults": True, "identity": True}}

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        os.environ["RVAPI_DB"] = os.path.join(self.tmp, "rvapi.json")

    def test_dry_run_scores_like_the_page(self):
        from tools.rvapi import mcp
        out = mcp.call("screening_record", {"inputs": self.INP, "dry_run": True})
        self.assertEqual(out["score"], 4.9)
        self.assertEqual(out["band"], "Lower Conditional")
        self.assertTrue(out["guarantee_required"])
        self.assertNotIn("download_url", out)

    def test_incomplete_file_makes_no_record(self):
        from tools.rvapi import mcp
        inp = dict(self.INP, historyMonths="")
        with self.assertRaises(ValueError) as e:
            mcp.call("screening_record", {"inputs": inp})
        self.assertIn("months of rental/mortgage history", str(e.exception))

    def test_notes_with_birth_date_refused(self):
        from tools.rvapi import mcp
        with self.assertRaises(ValueError):
            mcp.call("screening_record", {"inputs": self.INP, "notes": "born 1988-06-11"})

    def test_record_pdf_attach_and_one_time_download(self):
        from tools.rvapi import mcp, client
        import app as hub
        calls = []
        with mock.patch.object(client, "upload_file", side_effect=lambda *a, **k: calls.append(a) or
                          {"already_attached": False, "object_id": 206, "filename": a[2], "file_id": 9}):
            out = mcp.call("screening_record", {"inputs": self.INP, "application_id": 206,
                                                "notes": "Job income not verified yet; move-in 2027-01-01."})
        self.assertEqual(out["filename"], "Screening Record pre-decision - 2608 Fore St - Harris.pdf")
        self.assertEqual(calls[0][0], "application")
        self.assertEqual(calls[0][1], 206)
        self.assertTrue(calls[0][3].startswith(b"%PDF"))
        path = "/rentvine/download/" + out["download_url"].rsplit("/", 1)[1]
        c = hub.app.test_client()
        r1 = c.get(path)
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.data.startswith(b"%PDF"))
        self.assertIn("pre-decision", r1.headers["Content-Disposition"])
        self.assertEqual(c.get(path).status_code, 410)          # one use
        # a download link can't be used as an upload link, and trying doesn't spend it
        out2 = mcp.call("screening_record", {"inputs": self.INP})
        slot2 = out2["download_url"].rsplit("/", 1)[1]
        r = c.post("/rentvine/upload/" + slot2, data={"file": (io.BytesIO(b"x"), "x.pdf")},
                   content_type="multipart/form-data")
        self.assertEqual(r.status_code, 410)
        self.assertEqual(c.get("/rentvine/download/" + slot2).status_code, 200)


class FakeCredits:
    """Answers like Rentvine's Money Out > Credits endpoints (captured Dec 14, 2026)."""
    def __init__(self):
        self.calls = []
        self.rows = [{"transaction": {"transactionID": "8017", "contactID": "1", "primaryLedgerID": "10",
                                      "propertyID": "160", "unitID": "177", "chargeAccountID": "121",
                                      "amount": "30.63", "amountAllocated": "30.63", "datePosted": "2026-11-29",
                                      "reference": "112-2332300-6114668", "description": "Faucet", "isVoided": "0"},
                      "property": {"address": "2000 North Holden Road"}}]
        self.next_id = 8826

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body))
        if method == "GET" and path == "/accounting/bills/credits":
            return 200, list(reversed(self.rows))
        if method == "POST" and path == "/accounting/bills/credits":
            for c in body["credits"]:
                self.rows.append({"transaction": {
                    "transactionID": str(self.next_id), "contactID": body["payeeContactID"], "primaryLedgerID": "10",
                    "propertyID": "160", "unitID": "177", "chargeAccountID": c["chargeAccountID"],
                    "amount": c["amount"], "amountAllocated": "0.00", "datePosted": body["datePosted"],
                    "reference": c["reference"], "description": c["description"], "isVoided": "0"},
                    "property": {"address": "2000 North Holden Road"}})
                self.next_id += 1
            return 200, {"success": True}
        if method == "GET" and path.startswith("/accounting/bills/credits/"):
            return 200, {"transaction": {"transactionID": path.rsplit("/", 1)[1]}}
        return 404, "not found"


CREDIT = {"idempotency_key": "rvinv:478", "payee_contact_id": 1, "date_posted": "2026-12-14",
          "credits": [{"ledger_id": 261, "charge_account_id": 115, "amount": "$189.81",
                       "description": "Return: LVT flooring", "reference": "300501327261824112"}]}


class TestCredits(unittest.TestCase):
    def setUp(self):
        with open(os.environ["RVAPI_DB"], "w") as f:
            f.write("{}")

    def test_body_matches_rentvine_add_credit_screen(self):
        b = client.build_credit_body(CREDIT)
        self.assertEqual(b, {"payeeContactID": "1", "datePosted": "2026-12-14", "description": None,
                             "credits": [{"ledgerID": "261", "chargeAccountID": "115", "amount": "189.81",
                                          "description": "Return: LVT flooring",
                                          "reference": "300501327261824112"}], "attachments": []})

    def test_rejects_negative_or_missing(self):
        with self.assertRaises(ValueError):
            client.build_credit_body(dict(CREDIT, credits=[dict(CREDIT["credits"][0], amount="-189.81")]))
        with self.assertRaises(ValueError):
            client.build_credit_body(dict(CREDIT, date_posted="12/14/2026"))
        with self.assertRaises(ValueError):
            client.create_credit(dict(CREDIT, idempotency_key=""))

    def test_create_finds_new_id_and_is_idempotent(self):
        fake = FakeCredits()
        with mock.patch.object(client, "_once", fake):
            r = client.create_credit(CREDIT)
            self.assertEqual(r["credit_ids"], [8826])
            self.assertFalse(r["duplicate_call"])
            self.assertIn("/accounting/payables/credits/8826", r["urls"][0])
            again = client.create_credit(CREDIT)
        self.assertTrue(again["duplicate_call"])
        self.assertEqual(again["credit_ids"], [8826])
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 1)

    def test_refuses_credit_already_in_rentvine_under_another_key(self):
        fake = FakeCredits()
        with mock.patch.object(client, "_once", fake):
            client.create_credit(CREDIT)
            r = client.create_credit(dict(CREDIT, idempotency_key="log:abc:Lowe's.pdf"))
        self.assertTrue(r["duplicate_call"])
        self.assertEqual(r["credit_ids"], [8826])
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 1)

    def test_different_reference_is_a_new_credit(self):
        fake = FakeCredits()
        with mock.patch.object(client, "_once", fake):
            client.create_credit(CREDIT)
            other = dict(CREDIT, idempotency_key="k2",
                         credits=[dict(CREDIT["credits"][0], reference="999")])
            r = client.create_credit(other)
        self.assertFalse(r["duplicate_call"])
        self.assertEqual(r["credit_ids"], [8827])

    def test_mcp_lists_credit_tools(self):
        names = [t["name"] for t in mcp.TOOLS]
        for n in ("rentvine_create_credit", "rentvine_list_credits", "rentvine_get_credit"):
            self.assertIn(n, names)
        fake = FakeCredits()
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_list_credits", {})
        self.assertEqual(out[0]["credit_id"], 8017)
        self.assertEqual(out[0]["portfolio_ledger_id"], "10")

if __name__ == "__main__":
    unittest.main()
