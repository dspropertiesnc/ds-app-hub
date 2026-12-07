"""MCP server for rent comps (RentCast + Rentometer), so Claude can pull comps in any chat without API keys in it.

Transport: MCP Streamable HTTP, stateless JSON responses, at /rent-comps/mcp/<RENTCOMPS_MCP_TOKEN>.
The token in the path (or an Authorization: Bearer <token> header) is the credential, so treat the full URL
like a password. Add it in Claude as a custom connector. The RentCast and Rentometer keys stay on Render.
"""
import os, json, hmac
from . import sources

PROTOCOL = "2025-06-18"


def token():
    return os.getenv("RENTCOMPS_MCP_TOKEN", "").strip()


ADDR = {"type": "string", "description": "Full address: Street, City, State, Zip (e.g. '1207 16th St, Greensboro, NC 27405')."}
FRESH = {"type": "boolean", "description": "Skip the 12-hour cache and spend a new call. Default false."}

TOOLS = [
    {"name": "compare_rent_sources",
     "description": "Best first call for 'what should X rent for'. Runs the RentCast rent estimate (with comps) and "
                    "the Rentometer rent summary for one address and puts them side by side, with the gap between "
                    "them and RentCast actives that have sat 60+ days. Missing beds/baths/type are filled from "
                    "RentCast's public-record lookup. Costs 1 RentCast request + 1 Rentometer QuickView credit "
                    "(+1 Rentometer Premium credit if include_rentometer_comps). Repeat lookups within 12 hours are free.",
     "inputSchema": {"type": "object", "required": ["address"], "properties": {
         "address": ADDR,
         "bedrooms": {"type": "integer", "description": "0 = studio."},
         "bathrooms": {"type": "number"},
         "square_footage": {"type": "integer"},
         "property_type": {"type": "string", "enum": ["Single Family", "Condo", "Townhouse", "Manufactured",
                                                       "Multi-Family", "Apartment"]},
         "include_rentometer_comps": {"type": "boolean", "description": "Also list Rentometer's individual comps "
                                      "(uses a scarce Premium credit). Default false."},
         "fresh": FRESH}}},
    {"name": "rentcast_rent_estimate",
     "description": "RentCast long-term rent estimate, range, subject property facts (beds, baths, sqft, year built, "
                    "last sale) and 5-25 comparable listings with rent, status, days on market, distance and "
                    "similarity score. Costs 1 RentCast request.",
     "inputSchema": {"type": "object", "required": ["address"], "properties": {
         "address": ADDR,
         "bedrooms": {"type": "integer"}, "bathrooms": {"type": "number"},
         "square_footage": {"type": "integer"},
         "property_type": {"type": "string", "enum": ["Single Family", "Condo", "Townhouse", "Manufactured",
                                                       "Multi-Family", "Apartment"]},
         "max_radius": {"type": "number", "description": "Max comp distance in miles."},
         "days_old": {"type": "integer", "description": "Only comps seen on the market within this many days."},
         "comp_count": {"type": "integer", "description": "5-25, default 15."},
         "fresh": FRESH}}},
    {"name": "rentcast_value_estimate",
     "description": "RentCast AVM property value estimate (current market value / ARV) with a low-high range, "
                    "value per sq ft, subject facts (beds, baths, sqft, year built, last sale) and 5-25 comparable "
                    "SALE listings with price, $/sqft, status, listing type, days on market, distance and "
                    "similarity score. For Multi-Family/Apartment it values the whole building. An automated "
                    "model, not an appraisal: use it for internal deal analysis (flips, cash offers, acquisitions). "
                    "In client-facing pricing, present a suggested range from comps and condition, never an "
                    "estimate of value. Costs 1 RentCast request; repeat lookups within 12 hours are free.",
     "inputSchema": {"type": "object", "required": ["address"], "properties": {
         "address": ADDR,
         "bedrooms": {"type": "integer"}, "bathrooms": {"type": "number"},
         "square_footage": {"type": "integer"},
         "property_type": {"type": "string", "enum": ["Single Family", "Condo", "Townhouse", "Manufactured",
                                                       "Multi-Family", "Apartment"]},
         "max_radius": {"type": "number", "description": "Max comp distance in miles."},
         "days_old": {"type": "integer", "description": "Only sale comps seen on the market within this many days."},
         "comp_count": {"type": "integer", "description": "5-25, default 15."},
         "fresh": FRESH}}},
    {"name": "rentcast_market_stats",
     "description": "RentCast rental market stats for a ZIP code: average/median rent, rent by bedroom count, "
                    "days on market, listing counts and monthly history. Costs 1 RentCast request.",
     "inputSchema": {"type": "object", "required": ["zip_code"], "properties": {
         "zip_code": {"type": "string"},
         "history_months": {"type": "integer", "description": "1-60, default 12."},
         "fresh": FRESH}}},
    {"name": "rentometer_summary",
     "description": "Rentometer rent statistics for an address: mean, median, 25th/75th percentile, sample size "
                    "and search radius, plus a token for rentometer_comps. Costs 1 QuickView credit.",
     "inputSchema": {"type": "object", "required": ["address", "bedrooms"], "properties": {
         "address": ADDR,
         "bedrooms": {"type": "integer", "description": "0-6; 0 = studio."},
         "baths": {"type": "string", "enum": ["1", "1.5+"], "description": "Omit for any."},
         "building_type": {"type": "string", "enum": ["house", "apartment"], "description": "Omit for both."},
         "look_back_days": {"type": "integer", "description": "90-1460, default 365."},
         "radius_miles": {"type": "number", "description": "Fixed radius 0.1-10; omit for Smart Radius."},
         "min_sqft": {"type": "integer"}, "max_sqft": {"type": "integer"},
         "fresh": FRESH}}},
    {"name": "rentometer_comps",
     "description": "Up to 25 individual Rentometer comps (address, rent, beds, baths, sqft, distance, last seen, "
                    "outlier flag). Pass the token from rentometer_summary (preferred), or an address + bedrooms. "
                    "Costs 1 PREMIUM credit, which is limited: only call when individual comps are needed.",
     "inputSchema": {"type": "object", "properties": {
         "token": {"type": "string"},
         "address": ADDR, "bedrooms": {"type": "integer"},
         "baths": {"type": "string", "enum": ["1", "1.5+"]},
         "building_type": {"type": "string", "enum": ["house", "apartment"]},
         "fresh": FRESH}}},
    {"name": "rent_comps_status",
     "description": "Which data sources are configured and Rentometer's remaining usage/limits. Free.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def authorized(path_token, header):
    tok = token()
    if not tok:
        return False
    supplied = path_token or ""
    if not supplied and header and header.lower().startswith("bearer "):
        supplied = header[7:].strip()
    return hmac.compare_digest(supplied.encode(), tok.encode())


def _text(obj):
    s = obj if isinstance(obj, str) else json.dumps(obj, indent=1, default=str)
    return s if len(s) <= 60000 else s[:60000] + "\n... (trimmed)"


def _int(v):
    return None if v in (None, "") else int(v)


def call(name, args):
    a = args or {}
    fresh = bool(a.get("fresh"))
    if name == "compare_rent_sources":
        return sources.compare(a.get("address"), _int(a.get("bedrooms")), a.get("bathrooms"),
                               _int(a.get("square_footage")), a.get("property_type"),
                               bool(a.get("include_rentometer_comps")), fresh)
    if name == "rentcast_rent_estimate":
        return sources.rentcast_estimate(a.get("address"), _int(a.get("bedrooms")), a.get("bathrooms"),
                                         _int(a.get("square_footage")), a.get("property_type"),
                                         a.get("max_radius"), _int(a.get("days_old")),
                                         _int(a.get("comp_count")) or 15, fresh)
    if name == "rentcast_value_estimate":
        return sources.rentcast_value(a.get("address"), _int(a.get("bedrooms")), a.get("bathrooms"),
                                      _int(a.get("square_footage")), a.get("property_type"),
                                      a.get("max_radius"), _int(a.get("days_old")),
                                      _int(a.get("comp_count")) or 15, fresh)
    if name == "rentcast_market_stats":
        return sources.rentcast_market(a.get("zip_code"), _int(a.get("history_months")) or 12, fresh)
    if name == "rentometer_summary":
        return sources.rentometer_summary(a.get("address"), _int(a.get("bedrooms")), a.get("baths"),
                                          a.get("building_type"), _int(a.get("look_back_days")),
                                          a.get("radius_miles"), _int(a.get("min_sqft")),
                                          _int(a.get("max_sqft")), fresh)
    if name == "rentometer_comps":
        if not a.get("token") and not a.get("address"):
            raise ValueError("Pass the token from rentometer_summary, or an address and bedrooms.")
        return sources.rentometer_comps(a.get("token"), a.get("address"), _int(a.get("bedrooms")),
                                        a.get("baths"), a.get("building_type"), fresh=fresh)
    if name == "rent_comps_status":
        return sources.status()
    raise ValueError("Unknown tool: %s" % name)


def handle(msg):
    """One JSON-RPC message -> response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:
        return None
    try:
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            result = {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "ds-rent-comps", "title": "D&S Rent Comps", "version": "1.1.0"},
                      "instructions": "Doss & Spaulding rent comps from RentCast and Rentometer. Start with "
                                      "compare_rent_sources. Both sources are advertised asking rents, not signed "
                                      "leases; Rentometer Premium credits (rentometer_comps) are scarce. For what a "
                                      "property is worth (ARV, cash offers, acquisitions) use rentcast_value_estimate: "
                                      "an internal AVM, never presented to clients as an estimate of value."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = msg.get("params") or {}
            try:
                data = call(p.get("name"), p.get("arguments"))
                result = {"content": [{"type": "text", "text": _text(data)}], "isError": False}
            except Exception as e:
                result = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
