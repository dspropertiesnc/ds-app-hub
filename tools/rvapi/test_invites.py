"""Application invitation checks. No network: Rentvine is mocked at client._once.

Run: python -m unittest tools.rvapi.test_invites
"""
import os, json, tempfile, unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["RVAPI_DB"] = os.path.join(TMP, "rvapi-invites.json")
os.environ["RENTVINE_MCP_TOKEN"] = "tok-test"
os.environ.setdefault("APP_PASSWORD", "pw")

from tools.rvapi import client, mcp, invites
from tools.renewals import rentvine as base


def inv(iid, email, unit="101", expires="2099-01-01 00:00:00", rent="625.00"):
    # shape of GET /screening/invitations as captured Dec 18, 2026
    return {"invitation": {"invitationID": str(iid), "email": email, "unitID": unit, "rentAmount": rent,
                           "depositAmount": rent, "dateTimeCreated": "2026-12-18 18:12:02",
                           "dateTimeExpires": expires, "invitedByManagerUserID": "761304", "firstName": "Taylor",
                           "lastName": "Woody", "startedApplicationID": "68"}, "token": "1"}


class FakeRV:
    def __init__(self, existing=None):
        self.calls = []
        self.rows = list(existing or [])
        self.next = 30

    def __call__(self, method, path, params=None, body=None, content_type="application/json"):
        self.calls.append((method, path, params, body))
        if path == "/screening/invitations" and method == "GET":
            return 200, list(self.rows)
        if path == "/screening/invitations" and method == "POST":
            for p in body["invitees"]:
                self.rows.insert(0, inv(self.next, p["email"], body["unitID"], rent=body["rentAmount"]))
                self.next += 1
            return 200, {"success": True}
        return 404, "not found"

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


ARGS = {"idempotency_key": "invite-101-redpencil", "unit_id": 101, "rent_amount": "$625",
        "invitees": [{"first_name": "Taylor", "last_name": "Woody", "email": "Redpencil2225@gmail.com"}]}


def setUpModule():
    base.ACCOUNT, base.KEY, base.SECRET = "dsp", "k", "s"
    client._last_call[0] = 0


class TestInvites(unittest.TestCase):
    def setUp(self):
        client._save({})

    def test_body_matches_rentvine_screen(self):
        b = invites.build_invite_body(ARGS)
        self.assertEqual(b, {"prospectID": None, "unitID": "101", "address": None, "address2": None, "city": None,
                             "postalCode": None, "stateID": None, "countryID": "US", "rentAmount": "625.00",
                             "depositAmount": "625.00", "applicationTemplateID": None,
                             "invitees": [{"firstName": "Taylor", "lastName": "Woody",
                                           "email": "Redpencil2225@gmail.com"}]})

    def test_deposit_override_and_validation(self):
        self.assertEqual(invites.build_invite_body(dict(ARGS, deposit_amount=900))["depositAmount"], "900.00")
        for bad in ({"invitees": []}, {"rent_amount": 0}, {"unit_id": "Room 5"},
                    {"invitees": [{"first_name": "T", "last_name": "W", "email": "nope"}]},
                    {"invitees": [{"first_name": "T", "last_name": "W", "email": "a@b.com"},
                                  {"first_name": "U", "last_name": "W", "email": "A@b.com"}]}):
            with self.assertRaises(ValueError):
                invites.build_invite_body(dict(ARGS, **bad))

    def test_send_then_retry_is_one_invite(self):
        fake = FakeRV()
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_send_application_invite", ARGS)
            again = mcp.call("rentvine_send_application_invite", ARGS)
        self.assertTrue(out["sent"])
        self.assertEqual(out["invitations"][0]["rent_amount"], "625.00")
        self.assertTrue(again["duplicate_call"])
        self.assertEqual(len(fake.posts()), 1)

    def test_open_invite_blocks_unless_resend(self):
        fake = FakeRV([inv(25, "redpencil2225@gmail.com")])
        with mock.patch.object(client, "_once", fake):
            with self.assertRaises(ValueError) as e:
                mcp.call("rentvine_send_application_invite", dict(ARGS, idempotency_key="k2"))
            self.assertIn("#25", str(e.exception))
            self.assertEqual(fake.posts(), [])
            out = mcp.call("rentvine_send_application_invite", dict(ARGS, idempotency_key="k3", allow_resend=True))
        self.assertTrue(out["sent"])
        self.assertEqual(len(fake.posts()), 1)

    def test_expired_or_other_unit_does_not_block(self):
        fake = FakeRV([inv(20, "redpencil2225@gmail.com", expires="2020-01-01 00:00:00"),
                       inv(21, "redpencil2225@gmail.com", unit="100")])
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_send_application_invite", dict(ARGS, idempotency_key="k4"))
        self.assertTrue(out["sent"])

    def test_dry_run_sends_nothing(self):
        fake = FakeRV()
        with mock.patch.object(client, "_once", fake):
            out = mcp.call("rentvine_send_application_invite", dict(ARGS, idempotency_key="k5", dry_run=True))
        self.assertTrue(out["dry_run"])
        self.assertEqual(fake.posts(), [])

    def test_list_and_tools_listed(self):
        with mock.patch.object(client, "_once", FakeRV([inv(25, "redpencil2225@gmail.com")])):
            out = mcp.call("rentvine_list_application_invites", {})
        self.assertEqual(out["invitations"][0]["invitation_id"], "25")
        names = {t["name"] for t in mcp.TOOLS}
        self.assertTrue({"rentvine_send_application_invite", "rentvine_list_application_invites"} <= names)
        json.dumps(mcp.TOOLS)


if __name__ == "__main__":
    unittest.main()
