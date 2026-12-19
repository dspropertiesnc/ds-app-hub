"""Lease tools checks. No network: Rentvine is mocked at client._once.

Run: python -m unittest tools.rvapi.test_leases
"""
import os, json, tempfile, unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["RVAPI_DB"] = os.path.join(TMP, "rvapi-leases.json")
os.environ["RENTVINE_MCP_TOKEN"] = "tok-test"
os.environ.setdefault("APP_PASSWORD", "pw")

from tools.rvapi import client, mcp, leases
from tools.renewals import rentvine as base


class FakeRV:
    def __init__(self):
        self.calls = []
        self.vehicles = [{"vehicle": {"leaseVehicleID": "11", "leaseID": "226", "make": "Kia", "plateNumber": "ABC1234"}}]

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body))
        if path == "/leases/226/vehicles" and method == "GET":
            return 200, self.vehicles
        if path == "/leases/226/vehicles" and method == "POST":
            return 200, {"vehicle": dict(body, leaseVehicleID="12", leaseID="226")}
        if path == "/leases/226/emergency-contacts" and method == "GET":
            return 200, [{"emergencyContact": {"leaseEmergencyContactID": "5", "name": "Ashkelon Bass",
                                               "phone": "+13365889558"}}]
        if path == "/leases/226/emergency-contacts" and method == "POST":
            return 200, {"emergencyContact": dict(body, leaseEmergencyContactID="6")}
        if path == "/leases/226/tenants" and method == "GET":
            return 200, [{"leaseTenant": {"leaseTenantID": "301", "contactID": "770", "isPrimary": "1"}}]
        if path == "/tenants/770" and method == "GET":
            return 200, {"tenant": {"contactID": "770", "ssn": "123-45-6789",
                                    "emails": [{"email": "beronicadavender@gmail.com"}]}}
        if path == "/tenants/770" and method == "POST":
            return 200, {"tenant": dict(body, contactID="770", ssn="123-45-6789")}
        if path.startswith("/contacts/") and path.endswith("/portals/invitations"):
            return 200, {"success": True}
        if path == "/accounting/leases/226/charges":
            return 200, {"transaction": {"transactionID": "9001"}}
        if path == "/accounting/leases/226/payments":
            return 200, {"transaction": {"transactionID": "9002"}}
        if path == "/accounting/deposits/transactions/undeposited":
            return 200, [{"transaction": {"transactionID": "9002", "amount": "1800.00", "datePosted": "2026-12-15"}},
                         {"transaction": {"transactionID": "9004", "amount": "500.00", "datePosted": "2026-12-15"}}]
        if path == "/accounting/deposits" and method == "POST":
            return 200, {"deposit": {"depositID": "116", "amount": body["amount"]}}
        if path == "/leases" and method == "POST":
            return 200, {"lease": {"leaseID": "400"}}
        if path == "/leases/226" and method == "GET":
            return 200, {"lease": {"leaseID": "226", "startDate": "2022-08-01"}}
        if path == "/leases/226" and method == "POST":
            return 200, {"lease": dict(body, leaseID="226")}
        if path == "/leases/226/recurring-charges" and method == "POST":
            return 200, {"recurringCharge": dict(body, leaseRecurringChargeID="77")}
        return 404, "not mocked: %s %s" % (method, path)


class Base(unittest.TestCase):
    def setUp(self):
        if os.path.exists(os.environ["RVAPI_DB"]):
            os.remove(os.environ["RVAPI_DB"])
        self.rv = FakeRV()
        self.p = [mock.patch.object(client, "_once", self.rv), mock.patch.object(base, "ACCOUNT", "acct"),
                  mock.patch.object(base, "KEY", "k"), mock.patch.object(base, "SECRET", "s"),
                  mock.patch.object(client.time, "sleep", lambda s: None)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def tool(self, name, args):
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        res = r["result"]
        text = res["content"][0]["text"]
        return res["isError"], (json.loads(text) if not res["isError"] else text)

    def posts(self, path):
        return [c for c in self.rv.calls if c[0] == "POST" and c[1] == path]


class Household(Base):
    def test_add_vehicle_normalizes_plate(self):
        err, out = self.tool("rentvine_lease_household", {"lease_id": 226, "kind": "vehicles", "action": "add",
                             "fields": {"yearBuilt": 2017, "make": "Jeep", "model": "Compass", "color": "Red",
                                        "plateNumber": "tjz-7557", "plateState": "nc"}})
        self.assertFalse(err, out)
        self.assertTrue(out["added"])
        self.assertEqual(out["record_id"], "12")
        body = self.posts("/leases/226/vehicles")[0][3]
        self.assertEqual(body["plateNumber"], "TJZ7557")
        self.assertEqual(body["plateState"], "NC")
        self.assertEqual(body["yearBuilt"], "2017")

    def test_add_vehicle_already_there(self):
        err, out = self.tool("rentvine_lease_household", {"lease_id": 226, "kind": "vehicle", "action": "add",
                             "fields": {"make": "Kia", "plateNumber": "ABC-1234"}})
        self.assertFalse(err, out)
        self.assertFalse(out["added"])
        self.assertEqual(self.posts("/leases/226/vehicles"), [])

    def test_unknown_field_refused(self):
        err, out = self.tool("rentvine_lease_household", {"lease_id": 226, "kind": "vehicles", "action": "add",
                             "fields": {"vin": "x"}})
        self.assertTrue(err)
        self.assertIn("doesn't take", out)

    def test_emergency_contact_added_alongside(self):
        err, out = self.tool("rentvine_lease_household", {"lease_id": 226, "kind": "emergency_contacts", "action": "add",
                             "fields": {"name": "Kiyah Davender", "relationship": "Daughter", "phone": "+13366463066"}})
        self.assertFalse(err, out)
        self.assertTrue(out["added"])

    def test_remove_needs_confirm(self):
        err, out = self.tool("rentvine_lease_household", {"lease_id": 226, "kind": "vehicles", "action": "remove",
                                                          "record_id": 11})
        self.assertTrue(err)
        self.assertFalse([c for c in self.rv.calls if c[0] == "DELETE"])


class Tenants(Base):
    def test_birth_date(self):
        err, out = self.tool("rentvine_update_tenant_profile", {"contact_id": 770, "birth_date": "1971-03-06"})
        self.assertFalse(err, out)
        self.assertEqual(self.posts("/tenants/770")[0][3], {"birthDate": "1971-03-06"})
        self.assertNotIn("123-45-6789", json.dumps(out))

    def test_never_writes_ssn(self):
        err, out = self.tool("rentvine_update_tenant_profile", {"contact_id": 770, "ssn": "123-45-6789"})
        self.assertTrue(err)
        err, out = self.tool("rentvine_update_tenant_profile", {"contact_id": 770, "id_number": "123-45-6789"})
        self.assertTrue(err)
        self.assertEqual(self.posts("/tenants/770"), [])

    def test_invite_needs_confirmation_and_matching_email(self):
        err, out = self.tool("rentvine_send_portal_invite", {"contact_id": 770, "email": "beronicadavender@gmail.com",
                                                             "email_confirmed": False})
        self.assertTrue(err)
        err, out = self.tool("rentvine_send_portal_invite", {"contact_id": 770, "email": "typo@gmail.com",
                                                             "email_confirmed": True})
        self.assertTrue(err)
        self.assertIn("isn't on contact", out)
        err, out = self.tool("rentvine_send_portal_invite", {"contact_id": 770, "email": "BeronicaDavender@gmail.com",
                                                             "email_confirmed": True})
        self.assertFalse(err, out)
        self.assertEqual(len(self.posts("/contacts/770/portals/invitations")), 1)


class Money(Base):
    def test_charge_quiet_and_idempotent(self):
        args = {"idempotency_key": "ck1-226", "lease_id": 226, "charge_account_id": 2, "amount": "1,800",
                "date_posted": "2026-12-15", "description": "Security Deposit"}
        err, out = self.tool("rentvine_create_lease_charge", args)
        self.assertFalse(err, out)
        self.assertEqual(out["transaction_id"], "9001")
        body = self.posts("/accounting/leases/226/charges")[0][3]
        self.assertIs(body["sendNotification"], False)
        self.assertEqual(body["amount"], "1800.00")
        err, again = self.tool("rentvine_create_lease_charge", args)
        self.assertTrue(again["duplicate_call"])
        self.assertEqual(len(self.posts("/accounting/leases/226/charges")), 1)

    def test_payment_defaults(self):
        err, out = self.tool("rentvine_record_lease_payment", {
            "idempotency_key": "ck1-226-r", "lease_id": 226, "amount": 1800, "date_posted": "2026-12-15",
            "bank_account_id": 64, "reference": "44240",
            "apply_to": [{"charge_transaction_id": 9001, "amount": 1800}]})
        self.assertFalse(err, out)
        body = self.posts("/accounting/leases/226/payments")[0][3]
        self.assertEqual(body["leaseTenantID"], "301")
        self.assertIs(body["emailReceipt"], False)
        self.assertEqual(body["receipts"], [{"chargeTransactionID": "9001", "amount": "1800.00"}])
        self.assertNotIn("hasPrepayment", body)

    def test_payment_needs_bank(self):
        err, out = self.tool("rentvine_record_lease_payment", {"idempotency_key": "x", "lease_id": 226, "amount": 5,
                                                               "date_posted": "2026-12-15", "apply_automatically": True})
        self.assertTrue(err)
        self.assertIn("bank_account_id", out)

    def test_deposit_checks_receipts(self):
        err, out = self.tool("rentvine_create_bank_deposit", {"idempotency_key": "dep1", "bank_account_id": 64,
                             "date_deposited": "2026-12-15", "transaction_ids": [9002, 9003]})
        self.assertTrue(err)
        self.assertIn("9003", out)
        err, out = self.tool("rentvine_create_bank_deposit", {"idempotency_key": "dep1", "bank_account_id": 64,
                             "date_deposited": "2026-12-15", "transaction_ids": [9002, 9004], "amount": 2000})
        self.assertTrue(err)
        self.assertIn("doesn't match", out)
        err, out = self.tool("rentvine_create_bank_deposit", {"idempotency_key": "dep1", "bank_account_id": 64,
                             "date_deposited": "2026-12-15", "transaction_ids": [9002, 9004], "deposit_number": "2026-9"})
        self.assertFalse(err, out)
        self.assertEqual(out["deposit_id"], "116")
        self.assertEqual(self.posts("/accounting/deposits")[0][3]["amount"], "2300.00")


class LeaseSetup(Base):
    def test_create_lease_dry_run_and_defaults(self):
        args = {"idempotency_key": "lease-2616", "unit_id": 185, "tenant_contact_ids": [770],
                "move_in_date": "2022-08-01", "start_date": "2022-08-01", "late_fee_setting_id": 3,
                "recurring_charges": [{"charge_account_id": 1, "amount": 950, "description": "Rent",
                                       "start_date": "2022-08-01"}],
                "vehicles": [{"make": "Jeep", "plateNumber": "TJZ 7557"}], "dry_run": True}
        err, out = self.tool("rentvine_create_lease", args)
        self.assertFalse(err, out)
        b = out["body"]
        self.assertFalse(b["sendPortalInvitations"])
        self.assertFalse(b["processVehiclesFromApplication"])
        self.assertEqual(b["recurringCharges"][0]["startDate"], "2022-08-01")
        self.assertEqual(b["vehicles"][0]["plateNumber"], "TJZ7557")
        self.assertEqual(self.posts("/leases"), [])
        args.pop("dry_run")
        err, out = self.tool("rentvine_create_lease", args)
        self.assertEqual(out["lease_id"], "400")

    def test_update_lease_keeps_start_date(self):
        err, out = self.tool("rentvine_update_lease", {"lease_id": 226, "end_date": "2027-07-31"})
        self.assertFalse(err, out)
        self.assertEqual(self.posts("/leases/226")[0][3], {"endDate": "2027-07-31", "startDate": "2022-08-01"})

    def test_recurring_dates_are_mdy(self):
        err, out = self.tool("rentvine_recurring_charges", {"lease_id": 226, "action": "create", "idempotency_key": "rc1",
                             "charge_account_id": 1, "amount": 950, "description": "Rent", "start_date": "2027-01-01"})
        self.assertFalse(err, out)
        self.assertEqual(self.posts("/leases/226/recurring-charges")[0][3]["startDate"], "01/01/2027")


class Reads(Base):
    def test_api_get_masks(self):
        err, out = self.tool("rentvine_api_get", {"path": "/api/manager/tenants/770"})
        self.assertFalse(err, out)
        self.assertEqual(out["tenant"]["ssn"], "[masked]")

    def test_api_get_refuses_odd_paths(self):
        err, out = self.tool("rentvine_api_get", {"path": "/tenants/../x"})
        self.assertTrue(err)

    def test_tools_listed(self):
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {t["name"] for t in r["result"]["tools"]}
        self.assertIn("rentvine_lease_household", names)
        self.assertIn("rentvine_create_bank_deposit", names)
        self.assertEqual(len(names), len(r["result"]["tools"]))


if __name__ == "__main__":
    unittest.main()


class ChargeRV(FakeRV):
    def __init__(self):
        super().__init__()
        self.charges = {
            "8897": {"transactionID": "8897", "transactionTypeID": "1", "leaseID": "169", "amount": "125.00",
                     "amountPaid": "0.00", "datePosted": "2026-12-31", "chargeAccountID": "136",
                     "description": "Drywall repair and adhesive residue", "isVoided": "0"},
            "8898": {"transactionID": "8898", "transactionTypeID": "1", "leaseID": "169", "amount": "144.64",
                     "amountPaid": "0.00", "datePosted": "2026-12-31", "chargeAccountID": "136",
                     "description": "Dresser", "isVoided": "0"},
            "8901": {"transactionID": "8901", "transactionTypeID": "1", "leaseID": "169", "amount": "825.00",
                     "amountPaid": "825.00", "datePosted": "2026-12-01", "chargeAccountID": "13",
                     "description": "Rent", "isVoided": "0"},
        }

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        if path.startswith("/accounting/leases/charges/"):
            self.calls.append((method, path, params, body))
            tid = path.rsplit("/", 1)[1]
            c = self.charges.get(tid)
            if c is None:
                return 404, "not found"
            if method == "GET":
                return 200, {"transaction": dict(c)}
            if method == "POST":
                c.update({"amount": body["amount"], "description": body["description"],
                          "datePosted": body["datePosted"], "chargeAccountID": body["chargeAccountID"]})
                return 200, {"transaction": dict(c)}
            if method == "DELETE":
                c["isVoided"] = "1"
                return 200, {"success": True}
        return super().__call__(method, path, params, body, content_type)


class Charges(Base):
    def setUp(self):
        super().setUp()
        self.rv = ChargeRV()
        p = mock.patch.object(client, "_once", self.rv)
        p.start()
        self.p.append(p)

    def deletes(self):
        return [c for c in self.rv.calls if c[0] == "DELETE"]

    def test_void_needs_confirm(self):
        err, out = self.tool("rentvine_void_lease_charge", {"transaction_id": 8898})
        self.assertTrue(err)
        self.assertEqual(self.deletes(), [])

    def test_void(self):
        err, out = self.tool("rentvine_void_lease_charge", {"transaction_id": 8898, "lease_id": 169, "confirm": True})
        self.assertFalse(err, out)
        self.assertTrue(out["voided"])
        self.assertTrue(out["charge"]["voided"])
        err, again = self.tool("rentvine_void_lease_charge", {"transaction_id": 8898, "confirm": True})
        self.assertTrue(err)
        self.assertEqual(len(self.deletes()), 1)

    def test_void_refuses_paid_and_wrong_lease(self):
        err, out = self.tool("rentvine_void_lease_charge", {"transaction_id": 8901, "confirm": True})
        self.assertTrue(err)
        err, out = self.tool("rentvine_void_lease_charge", {"transaction_id": 8898, "lease_id": 226, "confirm": True})
        self.assertTrue(err)
        self.assertEqual(self.deletes(), [])

    def test_update_keeps_other_fields(self):
        err, out = self.tool("rentvine_update_lease_charge", {"transaction_id": 8897,
                                                              "description": "Drywall repair, 3 spots"})
        self.assertFalse(err, out)
        self.assertEqual(out["updated"], ["description"])
        body = [c for c in self.rv.calls if c[0] == "POST"][0][3]
        self.assertEqual(body, {"datePosted": "2026-12-31", "amount": "125.00", "chargeAccountID": "136",
                                "description": "Drywall repair, 3 spots"})
        self.assertEqual(out["after"]["description"], "Drywall repair, 3 spots")

    def test_update_refuses_below_paid_or_nothing(self):
        err, out = self.tool("rentvine_update_lease_charge", {"transaction_id": 8901, "amount": 500})
        self.assertTrue(err)
        err, out = self.tool("rentvine_update_lease_charge", {"transaction_id": 8897})
        self.assertTrue(err)
        self.assertEqual([c for c in self.rv.calls if c[0] == "POST"], [])
