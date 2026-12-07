"""Rent Comps checks. No network: RentCast and Rentometer responses are mocked.

Run: python -m unittest tools.rentcomps.test_rentcomps
"""
import os, unittest
from unittest import mock

from tools.rentcomps import sources, mcp

RC = {"rent": 1400, "rentRangeLow": 1310, "rentRangeHigh": 1490,
      "subjectProperty": {"formattedAddress": "1207 16th St, Greensboro, NC 27405", "propertyType": "Single Family",
                          "bedrooms": 3, "bathrooms": 1, "squareFootage": 1015, "yearBuilt": 1920,
                          "lastSaleDate": "2016-11-18T00:00:00.000Z", "lastSalePrice": 74500},
      "comparables": [
          {"formattedAddress": "2217 Maple St, Greensboro, NC 27405", "bedrooms": 3, "bathrooms": 1,
           "squareFootage": 1200, "price": 1495, "status": "Active", "listedDate": "2026-09-04T00:00:00.000Z",
           "daysOnMarket": 94, "distance": 0.4378, "correlation": 0.9411},
          {"formattedAddress": "1500 20th St, Greensboro, NC 27405", "bedrooms": 3, "bathrooms": 1,
           "squareFootage": 1116, "price": 1500, "status": "Inactive", "removedDate": "2026-09-15T00:00:00.000Z",
           "daysOnMarket": 8, "distance": 0.4499, "correlation": 0.9219},
          {"formattedAddress": "1606 E Cone Blvd, Greensboro, NC 27405", "bedrooms": 3, "bathrooms": 1.5,
           "squareFootage": 1118, "price": 1350, "status": "Active", "daysOnMarket": 20, "distance": 0.6641}]}

RM = {"address": "1207 16th St, Greensboro, NC 27405", "bedrooms": 3, "baths": "1", "building_type": "house",
      "mean": 1390, "median": 1350, "min": 950, "max": 1900, "percentile_25": 1250, "percentile_75": 1500,
      "std_dev": 180, "samples": 31, "radius_miles": 1.0, "quickview_url": "https://www.rentometer.com/x",
      "credits_remaining": 4990, "token": "tok123"}


VAL = {"price": 152000, "priceRangeLow": 131000, "priceRangeHigh": 173000,
       "subjectProperty": RC["subjectProperty"],
       "comparables": [
           {"formattedAddress": "1500 20th St, Greensboro, NC 27405", "bedrooms": 3, "bathrooms": 1,
            "squareFootage": 1100, "price": 165000, "status": "Inactive", "listingType": "Standard",
            "daysOnMarket": 21, "distance": 0.4499, "correlation": 0.93},
           {"formattedAddress": "1902 Ryan St, Greensboro, NC 27405", "bedrooms": 3, "bathrooms": 1,
            "squareFootage": 900, "price": 120000, "status": "Active", "listingType": "Foreclosure",
            "daysOnMarket": 120, "distance": 1.2, "correlation": 0.91}]}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b, self.text = status, body, str(body)
    def json(self):
        return self._b


def fake_get(url, params=None, headers=None, timeout=None):
    if "rentcast" in url:
        assert headers["X-Api-Key"] == "rc-key"
        return Resp(200, VAL if url.endswith("/avm/value") else RC)
    assert headers["Authorization"] == "Bearer rm-key"
    if url.endswith("/summary"):
        return Resp(200, RM)
    if url.endswith("/nearby_comps"):
        assert params["token"] == "tok123"
        return Resp(200, {"search_address": RM["address"], "count": 31, "credits_remaining": 49,
                          "nearby_properties": [{"address": "1 A St", "price": 1300, "bedrooms": "3", "outlier": False},
                                                {"address": "2 B St", "price": 3000, "bedrooms": "3", "outlier": True}]})
    if url.endswith("/rate_limit"):
        return Resp(200, {"tier": "pro"})
    return Resp(404, {})


ENV = {"RENTCAST_API_KEY": "rc-key", "RENTOMETER_API_KEY": "rm-key", "RENTCOMPS_MCP_TOKEN": "s3cret"}


@mock.patch.dict(os.environ, ENV)
@mock.patch.object(sources.requests, "get", side_effect=fake_get)
class SourceTests(unittest.TestCase):
    def setUp(self):
        sources._cache.clear()

    def test_compare_fills_beds_from_rentcast(self, get):
        out = sources.compare("1207 16th St, Greensboro, NC 27405")
        self.assertEqual(out["sources"]["rentcast"]["rent"], 1400)
        self.assertEqual(out["sources"]["rentometer"]["median"], 1350)
        self.assertEqual(out["used"]["bedrooms"], 3)
        rm_call = [c for c in get.call_args_list if c.args[0].endswith("/summary")][0]
        self.assertEqual(rm_call.kwargs["params"]["baths"], "1")
        self.assertEqual(rm_call.kwargs["params"]["building_type"], "house")
        self.assertEqual(out["summary"]["gap"], 50)
        self.assertEqual(out["errors"], {})

    def test_stale_actives_and_dates(self, get):
        rc = sources.rentcast_estimate("1207 16th St, Greensboro, NC 27405")
        st = rc["comp_stats"]
        self.assertEqual(st["median"], 1495)
        self.assertEqual([s["address"] for s in st["stale_actives"]], ["2217 Maple St, Greensboro, NC 27405"])
        self.assertEqual(rc["subject"]["lastSaleDate"], "2016-11-18")
        self.assertEqual(rc["comparables"][0]["distance"], 0.44)

    def test_cache_saves_calls(self, get):
        sources.rentcast_estimate("1207 16th St, Greensboro, NC 27405")
        again = sources.rentcast_estimate("1207 16th St, Greensboro, NC 27405")
        self.assertTrue(again["cached"])
        self.assertEqual(get.call_count, 1)
        sources.rentcast_estimate("1207 16th St, Greensboro, NC 27405", fresh=True)
        self.assertEqual(get.call_count, 2)

    def test_value_estimate(self, get):
        v = sources.rentcast_value("1207 16th St, Greensboro, NC 27405")
        self.assertTrue(get.call_args.args[0].endswith("/avm/value"))
        self.assertEqual((v["value"], v["value_low"], v["value_high"]), (152000, 131000, 173000))
        self.assertEqual(v["value_per_sqft"], 150)                      # 152000 / 1015
        self.assertEqual(v["comparables"][0]["pricePerSqft"], 150)      # 165000 / 1100
        self.assertEqual(v["comparables"][1]["listingType"], "Foreclosure")
        self.assertEqual(v["comp_stats"]["median_price_per_sqft"], 141)
        self.assertEqual([s["address"] for s in v["comp_stats"]["stale_actives"]],
                         ["1902 Ryan St, Greensboro, NC 27405"])        # 120 days >= 90
        self.assertTrue(sources.rentcast_value("1207 16th St, Greensboro, NC 27405")["cached"])
        self.assertEqual(get.call_count, 1)
        self.assertFalse(sources.rentcast_estimate("1207 16th St, Greensboro, NC 27405")["cached"])  # separate cache key

    def test_comps_skip_outliers_in_stats(self, get):
        out = sources.compare("1207 16th St, Greensboro, NC 27405", include_rentometer_comps=True)
        self.assertEqual(out["sources"]["rentometer_comps"]["comp_stats"]["median"], 1300)

    def test_one_source_failing_keeps_the_other(self, get):
        def broken(url, **kw):
            return Resp(402, {"errors": ["Insufficient credits"]}) if "rentometer" in url else fake_get(url, **kw)
        get.side_effect = broken
        out = sources.compare("1207 16th St, Greensboro, NC 27405")
        self.assertIn("rentcast", out["sources"])
        self.assertIn("out of credits", out["errors"]["rentometer"])


class MappingTests(unittest.TestCase):
    def test_baths_and_type(self):
        self.assertEqual(sources.rentometer_baths(1), "1")
        self.assertEqual(sources.rentometer_baths(2.5), "1.5+")
        self.assertIsNone(sources.rentometer_baths(None))
        self.assertEqual(sources.rentometer_type("Single Family"), "house")
        self.assertEqual(sources.rentometer_type("Condo"), "apartment")
        self.assertIsNone(sources.rentometer_type("Multi-Family"))

    @mock.patch.dict(os.environ, {"RENTCAST_API_KEY": "", "RENTOMETER_API_KEY": ""})
    def test_missing_keys_explain_themselves(self):
        with self.assertRaises(sources.SourceError) as e:
            sources.rentcast_estimate("1 Main St, Greensboro, NC")
        self.assertIn("RENTCAST_API_KEY", str(e.exception))


@mock.patch.dict(os.environ, ENV)
class McpTests(unittest.TestCase):
    def test_protocol(self):
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["serverInfo"]["name"], "ds-rent-comps")
        self.assertIsNone(mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        names = [t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("compare_rent_sources", names)
        self.assertIn("rentometer_comps", names)
        self.assertIn("rentcast_value_estimate", names)
        bad = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
        self.assertTrue(bad["result"]["isError"])

    @mock.patch.object(sources.requests, "get", side_effect=fake_get)
    def test_tool_call(self, get):
        sources._cache.clear()
        r = mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "compare_rent_sources", "arguments": {"address": "1207 16th St, Greensboro, NC 27405"}}})
        self.assertFalse(r["result"]["isError"])
        self.assertIn("1400", r["result"]["content"][0]["text"])
        v = mcp.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "rentcast_value_estimate", "arguments": {"address": "1207 16th St, Greensboro, NC 27405"}}})
        self.assertFalse(v["result"]["isError"])
        self.assertIn("152000", v["result"]["content"][0]["text"])

    def test_auth(self):
        self.assertTrue(mcp.authorized("s3cret", ""))
        self.assertTrue(mcp.authorized(None, "Bearer s3cret"))
        self.assertFalse(mcp.authorized("nope", ""))
        with mock.patch.dict(os.environ, {"RENTCOMPS_MCP_TOKEN": ""}):
            self.assertFalse(mcp.authorized("", ""))


@mock.patch.dict(os.environ, dict(ENV, APP_PASSWORD=""))
class AppTests(unittest.TestCase):
    def test_routes(self):
        import app as hub
        c = hub.app.test_client()
        self.assertIn(b"Rent Comps", c.get("/").data)
        self.assertEqual(c.get("/rent-comps/").status_code, 200)
        self.assertEqual(c.post("/rent-comps/mcp/wrong", json={}).status_code, 401)
        self.assertEqual(c.post("/rent-comps/api/compare", json={}).status_code, 400)
        self.assertEqual(c.post("/rent-comps/api/value", json={}).status_code, 400)
        self.assertIn(b'id="val"', c.get("/rent-comps/").data)
        self.assertIn(b'id="dl"', c.get("/rent-comps/").data)
        r = c.post("/rent-comps/mcp/s3cret", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(r.status_code, 200)

    @mock.patch.object(sources.requests, "get", side_effect=fake_get)
    def test_report_pdf(self, get):
        import app as hub
        sources._cache.clear()
        c = hub.app.test_client()
        addr = "1207 16th St, Greensboro, NC 27405"
        cmp_ = c.post("/rent-comps/api/compare", json={"address": addr}).get_json()
        val = c.post("/rent-comps/api/value", json={"address": addr}).get_json()
        calls = get.call_count
        r = c.post("/rent-comps/api/report", json={"address": addr, "compare": cmp_, "value": val})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertIn("Rent Comps - 1207 16th St.pdf", r.headers["Content-Disposition"])
        self.assertEqual(get.call_count, calls)                       # report spends no API calls
        r.close()
        from pypdf import PdfReader
        import io
        def text(resp):
            return " ".join(p.extract_text() for p in PdfReader(io.BytesIO(resp.data)).pages)
        r = c.post("/rent-comps/api/report", json={"address": addr, "compare": cmp_, "value": val})
        pages = [p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages]
        t = " ".join(pages); r.close()
        self.assertIn("RentCast", t)
        vpage = [i for i, p in enumerate(pages) if "Value estimate" in p][0]
        self.assertNotIn("Rentometer comps", pages[vpage])            # value estimate gets its own page
        self.assertNotIn("RentCast comps", pages[vpage])
        self.assertIn("152,000", t)
        r = c.post("/rent-comps/api/report", json={"address": addr, "compare": cmp_, "value": val,
                                                   "owner_facing": True, "prepared_for": "Ann Hardee"})
        self.assertIn("Rental Market Analysis", r.headers["Content-Disposition"])
        t = text(r); r.close()
        for banned in ("RentCast", "Rentometer", "152,000", "Value estimate", "last sold"):
            self.assertNotIn(banned, t)
        self.assertIn("Ann Hardee", t)
        self.assertEqual(c.post("/rent-comps/api/report", json={}).status_code, 400)
        self.assertEqual(c.post("/rent-comps/api/report", json={"value": val, "owner_facing": True}).status_code, 400)

    def test_connector_skips_team_password(self):
        import app as hub
        with mock.patch.object(hub, "APP_PASSWORD", "team"):
            c = hub.app.test_client()
            self.assertEqual(c.get("/rent-comps/").status_code, 302)          # page needs the login
            r = c.post("/rent-comps/mcp/s3cret", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.assertEqual(r.status_code, 200)                              # connector uses its own token


if __name__ == "__main__":
    unittest.main()
