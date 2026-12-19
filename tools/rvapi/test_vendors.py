"""Vendor creation checks. No network: Rentvine is mocked at client._once.

Run: python -m unittest tools.rvapi.test_vendors
"""
import os, json, tempfile, unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["RVAPI_DB"] = os.path.join(TMP, "rvapi-vendors.json")
os.environ["RENTVINE_MCP_TOKEN"] = "tok-test"
os.environ.setdefault("APP_PASSWORD", "pw")

from tools.rvapi import client, mcp, vendors
from tools.renewals import rentvine as base


def contact(cid, name, email=None, phone=None, active="1", **extra):
    # shape of GET /vendors/618 and /vendors/search, Dec 18, 2026
    c = {"contactID": str(cid), "contactTypeID": "3", "name": name, "email": email, "phone": phone,
         "address": None, "city": None, "stateID": None, "postalCode": None, "payeeName": name,
         "taxPayerName": None, "taxFormTypeID": None, "payoutTypeID": "2", "isActive": active,
         "liabilityInsuranceExpiresDate": None, "workersCompInsuranceExpiresDate": None, "hasTaxIdentifier": "0"}
    c.update(extra)
    return c


class FakeRV:
    def __init__(self, existing=None, takes_trades=False):
        self.calls = []
        self.rows = list(existing or [])
        self.trades = {}
        self.next = 700
        self.takes_trades = takes_trades

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body))
        if path == "/vendors/search" and method == "GET":
            q = str((params or {}).get("search") or "").lower()
            act = (params or {}).get("isActive")
            return 200, [{"contact": c, "search": {"rank": "1"}} for c in self.rows
                         if (q in c["name"].lower() or q == str(c["email"] or "").lower()
                             or q in str(c["phone"] or "")) and (act is None or c["isActive"] == act)]
        if path == "/vendors" and method == "POST":
            first = lambda k, f: (body.get(k) or [{}])[0].get(f)
            addr = (body.get("addresses") or [{}])[0]
            c = contact(self.next, body["name"], first("emails", "email"), first("phones", "phone"),
                        address=addr.get("address"), city=addr.get("city"), stateID=addr.get("stateID"),
                        postalCode=addr.get("postalCode"))
            for k in ("payeeName", "taxPayerName", "taxFormTypeID", "payoutTypeID"):
                if k in body:
                    c[k] = body[k]
            self.rows.append(c)
            self.next += 1
            return 200, {"contact": c}
        if path == "/contacts/vendor-trades" and method == "POST":
            if not self.takes_trades:
                return 422, '{"error":"nope"}'
            self.trades.setdefault(body["contactID"], []).append(body["vendorTradeID"])
            return 200, {"contactVendorTrade": body}
        if path.startswith("/vendors/") and method == "GET":
            cid = path.rsplit("/", 1)[1]
            for c in self.rows:
                if c["contactID"] == cid:
                    vt = [{"contactVendorTrade": {}, "vendorTrade": {"vendorTradeID": t, "name": "Trade %s" % t}}
                          for t in self.trades.get(cid, [])]
                    return 200, {"contact": c, "vendorTrades": vt}
            return 404, "not found"
        return 404, "not found"

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


ARGS = {"idempotency_key": "vendor-liberty-nc-concrete", "name": "Liberty NC Concrete LLC - Jack Holt",
        "payee_name": "Liberty NC Concrete LLC", "email": "owner@example.com", "phone": "(336) 555-0100",
        "address": {"address": "1 Main St", "city": "Liberty", "state": "nc", "postal_code": "27298"},
        "tax_payer_name": "Jack Holt", "tax_form_type_id": 1, "vendor_trade_ids": [24]}


def setUpModule():
    base.ACCOUNT, base.KEY, base.SECRET = "dsp", "k", "s"
    client._last_call[0] = 0


class TestVendors(unittest.TestCase):
    def setUp(self):
        client._save({})

    def test_body(self):
        b = vendors.build_body(ARGS)
        self.assertEqual(b["phones"], [{"phone": "+13365550100"}])
        self.assertEqual(b["addresses"][0]["stateID"], "NC")
        self.assertEqual(b["payoutTypeID"], "2")
        self.assertEqual(b["taxFormTypeID"], "1")
        for bad in ({"name": ""}, {"phone": "555-0100"}, {"email": "nope"}, {"payout_type_id": 3},
                    {"tax_identifier": "12-3456789"}, {"liability_insurance_expires_date": "11/14/27"}):
            with self.assertRaises(ValueError):
                vendors.build_body(dict(ARGS, **bad))

    def test_create_then_retry_is_one_vendor(self):
        fake = FakeRV([contact(149, "Eller Sewer & Drain Cleaning - Daniel Eller", "e@x.com", "+13366972295")],
                      takes_trades=True)
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_create_vendor", ARGS)
            again = mcp.call("rentvine_create_vendor", ARGS)
        self.assertTrue(out["created"])
        self.assertEqual(out["contact_id"], 700)
        self.assertNotIn("not_saved_as_sent", out)
        self.assertNotIn("trades_not_saved", out)
        self.assertIn("tax id (from the W-9)", out["still_missing"])
        self.assertEqual(out["trades"][0]["vendor_trade_id"], 24)
        self.assertTrue(again["duplicate_call"])
        self.assertEqual([p[1] for p in fake.posts()], ["/vendors", "/contacts/vendor-trades"])

    def test_trades_ignored_is_reported(self):
        fake = FakeRV(takes_trades=False)
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_create_vendor", ARGS)
        self.assertEqual(out["trades_not_saved"], ["24"])
        self.assertIn("trades_error", out)

    def test_add_trades_skips_existing(self):
        fake = FakeRV([contact(791, "Liberty")], takes_trades=True)
        fake.trades["791"] = ["24"]
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_add_vendor_trades", {"contact_id": 791, "vendor_trade_ids": [24, 3]})
        self.assertEqual([t["vendor_trade_id"] for t in out["trades"]], [24, 3])
        self.assertEqual([p[3] for p in fake.posts()], [{"contactID": "791", "vendorTradeID": "3"}])

    def test_existing_vendor_blocked_even_inactive(self):
        fake = FakeRV([contact(150, "Liberty NC Concrete LLC", active="0")])
        with mock.patch.object(client, "_once", fake):
            with self.assertRaises(ValueError) as e:
                mcp.call("rentvine_create_vendor", dict(ARGS, idempotency_key="k2"))
            self.assertIn("INACTIVE", str(e.exception))
            self.assertEqual(fake.posts(), [])
            out = mcp.call("rentvine_create_vendor", dict(ARGS, idempotency_key="k3", allow_duplicate=True))
        self.assertTrue(out["created"])

    def test_same_email_blocked(self):
        fake = FakeRV([contact(151, "Someone Else", "owner@example.com")])
        with mock.patch.object(client, "_once", fake):
            with self.assertRaises(ValueError):
                mcp.call("rentvine_create_vendor", dict(ARGS, idempotency_key="k4"))
        self.assertEqual(fake.posts(), [])

    def test_dry_run_posts_nothing(self):
        fake = FakeRV()
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_create_vendor", dict(ARGS, idempotency_key="k5", dry_run=True))
        self.assertTrue(out["dry_run"])
        self.assertEqual(fake.posts(), [])

    def test_get_vendor_and_tools_listed(self):
        fake = FakeRV([contact(149, "Eller Sewer", hasTaxIdentifier="1", payoutTypeID="3",
                               liabilityInsuranceExpiresDate="2027-11-14",
                               workersCompInsuranceExpiresDate="2027-12-09")])
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_get_vendor", {"contact_id": 149})
        self.assertEqual(out["still_missing"], ["trade"])
        self.assertTrue(vendors.NAMES <= {t["name"] for t in mcp.TOOLS})
        json.dumps(mcp.TOOLS)


if __name__ == "__main__":
    unittest.main()
