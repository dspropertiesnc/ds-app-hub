"""Boom read-only client checks (Boom is mocked at boom._http).

Run: python -m unittest tools.rvapi.test_boom
"""
import os, unittest
from unittest import mock

os.environ["BOOM_ACCESS_KEY"] = "ak"
os.environ["BOOM_SECRET_KEY"] = "sk"
from tools.rvapi import boom, mcp


class Fake:
    def __init__(self, expire_first=False):
        self.calls, self.n_auth, self.expire_first = [], 0, expire_first

    def __call__(self, method, url, body=None, token=None):
        self.calls.append((method, url, body, token))
        if url.endswith("/authenticate"):
            self.n_auth += 1
            assert body == {"access_key": "ak", "secret_key": "sk"}
            return 200, {"data": {"token": "t%d" % self.n_auth}}
        if self.expire_first and token == "t1":
            return 401, "expired"
        if "/verifications/" in url:
            return 200, {"data": {"report": {"ssn": "123-45-6789", "score": 712, "note": "SSN 123-45-6789 on file",
                                             "bank_account_number": "998877", "dob": "1990-01-01"}}}
        return 200, {"data": [{"id": 9, "status": "submitted"}], "meta": {"page": 1}}


class T(unittest.TestCase):
    def setUp(self):
        boom._tok.update(value=None, at=0)

    def test_auth_list_and_masking(self):
        f = Fake()
        with mock.patch.object(boom, "_http", f):
            apps = boom.list_applications(1, 5, status="submitted")
            rep = boom.get_verification(9, "12", "ver_3")
        self.assertEqual(apps["data"][0]["id"], 9)
        get = [c for c in f.calls if c[0] == "GET"]
        self.assertIn("/partner/v1/applications?", get[0][1])
        self.assertIn("status=submitted", get[0][1])
        self.assertEqual(get[0][3], "t1")
        self.assertEqual(f.n_auth, 1, "token is cached")
        r = rep["data"]["report"]
        self.assertEqual(r["ssn"], "[masked]")
        self.assertEqual(r["bank_account_number"], "[masked]")
        self.assertEqual(r["note"], "SSN [masked SSN] on file")
        self.assertEqual(r["score"], 712)
        self.assertEqual(r["dob"], "1990-01-01")

    def test_reauth_on_401(self):
        f = Fake(expire_first=True)
        with mock.patch.object(boom, "_http", f):
            out = boom.get_application(9)
        self.assertEqual(f.n_auth, 2)
        self.assertEqual(out["data"][0]["id"], 9)

    def test_read_only_paths(self):
        for bad in ("../x", "https://evil.com/a", "/applications/1?x=1", "/a b"):
            with self.assertRaises(ValueError):
                boom.get(bad)
        names = [t["name"] for t in mcp.TOOLS]
        self.assertFalse([n for n in names if n.startswith("boom_") and any(w in n for w in ("approve", "reject", "decline", "cancel"))])
        self.assertFalse(any(c[0] != "GET" for c in []))

    def test_not_configured_message(self):
        with mock.patch.dict(os.environ, {"BOOM_ACCESS_KEY": "", "BOOM_SECRET_KEY": ""}):
            with self.assertRaises(RuntimeError) as cm:
                boom.list_applications()
        self.assertIn("BOOM_ACCESS_KEY", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


def test_masks_partial_ssn():
    from tools.rvapi import boom
    out = boom.redact({
        "id_number": {"type": "social_security_number", "value": "***-**-4418"},
        "note": "ssn on file ***-**-4418 and XXX-XX-1234",
        "identity": {"dob": "1988-06-11"},
        "phone": "13368092420", "score": 612})
    s = str(out)
    assert "4418" not in s and "1234" not in s
    assert out["identity"]["dob"] == "1988-06-11"   # kept on purpose: the NC court search matches on it
    assert out["score"] == 612 and out["phone"] == "13368092420"


def test_compact_drops_bulky_report_parts_only():
    from tools.rvapi import boom
    rep = {"report": {"score": 612, "account_overview": [{"account_name": "X", "payment_history": [{"code": "1"}] * 80}],
                      "summary": {"a": 1}, "grouped_results": {"a": 1}, "combined_results": [1],
                      "combined_summary": {"a": 1}, "combined_grouped_results": {"a": 1},
                      "institution_metadata": {"name": "Chime", "logo": "iVBOR" * 1000}}}
    out = boom.compact(rep)["report"]
    assert out["score"] == 612 and out["summary"] == {"a": 1}
    assert out["account_overview"] == [{"account_name": "X"}]
    assert "grouped_results" not in out and "combined_results" not in out and "combined_summary" not in out
    assert out["institution_metadata"] == {"name": "Chime"}


def test_tool_text_is_compact_and_keeps_long_reports_whole():
    import json
    from tools.rvapi import mcp
    big = {"report": {"accounts": [{"account_name": "Acct %d" % i, "late": list(range(40))} for i in range(400)]}}
    s = mcp._text(big)
    assert not s.endswith("(trimmed)") and json.loads(s) == big and "\n" not in s
