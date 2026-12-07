"""RentCast and Rentometer clients for the Rent Comps tool and its Claude connector.

Keys live in Render env vars, never in a chat:
  RENTCAST_API_KEY    RentCast > API dashboard (app.rentcast.io/app/api). Sent as X-Api-Key.
  RENTOMETER_API_KEY  Rentometer > API settings (rentometer.com/rentometer-api/settings). Sent as a Bearer token.

What each call costs:
  RentCast rent estimate ............ 1 RentCast API request (counts against the plan's monthly quota)
  RentCast market stats ............. 1 RentCast API request
  RentCast value estimate (AVM) ..... 1 RentCast API request
  Rentometer summary ................ 1 QuickView credit
  Rentometer nearby comps ........... 1 Premium credit (the scarce one)
  Rentometer rate_limit / credits ... free

Every paid answer is cached in memory for CACHE_HOURS (default 12), keyed on the exact request, so asking about
the same address twice in a day spends nothing. Pass fresh=True to skip the cache.

Both services return ASKING rents from listings, not signed-lease rents. The RentCast value estimate is built
from sale listings and is for internal deal analysis, not client-facing pricing.
"""
import os, time, json, statistics, threading
import requests

RENTCAST_BASE = "https://api.rentcast.io/v1"
RENTOMETER_BASE = "https://www.rentometer.com/api/v1"
TIMEOUT = 30
CACHE_HOURS = float(os.getenv("RENTCOMPS_CACHE_HOURS", "12") or 12)

_cache = {}
_lock = threading.Lock()


class SourceError(Exception):
    """A readable error from one of the data sources (bad key, no credits, address not found, ...)."""


def rentcast_key():
    return os.getenv("RENTCAST_API_KEY", "").strip()


def rentometer_key():
    return os.getenv("RENTOMETER_API_KEY", "").strip()


# ---------------------------------------------------------------- cache
def _cached(key, fresh, fn):
    now = time.time()
    if not fresh:
        with _lock:
            hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_HOURS * 3600:
            out = dict(hit[1])
            out["cached"] = True
            out["fetched_at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(hit[0]))
            return out
    data = fn()
    with _lock:
        _cache[key] = (now, data)
        if len(_cache) > 500:   # keep memory small: drop the oldest half
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:250]:
                _cache.pop(k, None)
    out = dict(data)
    out["cached"] = False
    return out


def _clean(params):
    return {k: v for k, v in params.items() if v not in (None, "", [])}


# ---------------------------------------------------------------- RentCast
RENTCAST_ERRORS = {
    401: "RentCast rejected the API key. Check RENTCAST_API_KEY on Render.",
    403: "RentCast refused the request (often an inactive API subscription). Check app.rentcast.io/app/api.",
    404: "RentCast couldn't find that address or has no data for it.",
    429: "RentCast's request limit was hit. Try again later or raise the plan.",
}


def _rentcast_get(path, params):
    key = rentcast_key()
    if not key:
        raise SourceError("RentCast isn't set up: add RENTCAST_API_KEY in Render > ds-tools > Environment.")
    try:
        r = requests.get(RENTCAST_BASE + path, params=_clean(params), timeout=TIMEOUT,
                         headers={"X-Api-Key": key, "Accept": "application/json"})
    except requests.RequestException as e:
        raise SourceError("Couldn't reach RentCast: %s" % e)
    if r.status_code != 200:
        msg = RENTCAST_ERRORS.get(r.status_code, "RentCast error %s." % r.status_code)
        try:
            detail = r.json().get("message")
        except ValueError:
            detail = r.text[:200]
        raise SourceError(("%s %s" % (msg, detail or "")).strip())
    return r.json()


def _rc_prop(p, comp=False):
    keep = ["formattedAddress", "propertyType", "bedrooms", "bathrooms", "squareFootage", "yearBuilt"]
    if comp:
        keep += ["price", "status", "listedDate", "removedDate", "daysOnMarket", "distance", "correlation"]
    else:
        keep += ["lotSize", "lastSaleDate", "lastSalePrice", "county", "latitude", "longitude"]
    out = {k: p.get(k) for k in keep if p.get(k) is not None}
    for k in ("listedDate", "removedDate", "lastSaleDate"):
        if out.get(k):
            out[k] = out[k][:10]
    if comp:
        if out.get("distance") is not None:
            out["distance"] = round(out["distance"], 2)
        if out.get("correlation") is not None:
            out["correlation"] = round(out["correlation"], 3)
    return out


def rentcast_estimate(address, bedrooms=None, bathrooms=None, square_footage=None, property_type=None,
                      max_radius=None, days_old=None, comp_count=15, fresh=False):
    """RentCast long-term rent estimate + comps. Missing beds/baths/sqft are looked up from public records."""
    if not address:
        raise SourceError("An address is required (Street, City, State, Zip).")
    params = {"address": address, "bedrooms": bedrooms, "bathrooms": bathrooms,
              "squareFootage": square_footage, "propertyType": property_type, "maxRadius": max_radius,
              "daysOld": days_old, "compCount": max(5, min(int(comp_count or 15), 25))}

    def fetch():
        d = _rentcast_get("/avm/rent/long-term", params)
        comps = [_rc_prop(c, comp=True) for c in d.get("comparables") or []]
        return {"source": "RentCast", "rent": d.get("rent"), "rent_low": d.get("rentRangeLow"),
                "rent_high": d.get("rentRangeHigh"),
                "subject": _rc_prop(d.get("subjectProperty") or {}),
                "comp_stats": comp_stats(comps, price="price", dom="daysOnMarket", status="status"),
                "comparables": comps}
    return _cached(("rc_est", json.dumps(_clean(params), sort_keys=True)), fresh, fetch)


def _per_sqft(price, sqft):
    try:
        return round(float(price) / float(sqft)) if price and sqft else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def rentcast_value(address, bedrooms=None, bathrooms=None, square_footage=None, property_type=None,
                   max_radius=None, days_old=None, comp_count=15, fresh=False):
    """RentCast AVM value estimate + comparable SALE listings (1 RentCast request).

    RentCast describes the number as current market value or after-repair value (ARV). For Multi-Family and
    Apartment it values the whole building (the rent estimate prices one unit). For internal deal analysis only:
    client-facing pricing shows a suggested range from comps and condition, never an estimate of value.
    """
    if not address:
        raise SourceError("An address is required (Street, City, State, Zip).")
    params = {"address": address, "bedrooms": bedrooms, "bathrooms": bathrooms,
              "squareFootage": square_footage, "propertyType": property_type, "maxRadius": max_radius,
              "daysOld": days_old, "compCount": max(5, min(int(comp_count or 15), 25))}

    def fetch():
        d = _rentcast_get("/avm/value", params)
        comps = []
        for c in d.get("comparables") or []:
            row = _rc_prop(c, comp=True)
            if c.get("listingType"):
                row["listingType"] = c["listingType"]
            row["pricePerSqft"] = _per_sqft(row.get("price"), row.get("squareFootage"))
            comps.append(row)
        subj = _rc_prop(d.get("subjectProperty") or {})
        ppsf = [c["pricePerSqft"] for c in comps if c.get("pricePerSqft")]
        stats = comp_stats(comps, price="price", dom="daysOnMarket", status="status", stale_days=90)
        if ppsf:
            stats["median_price_per_sqft"] = int(statistics.median(ppsf))
        return {"source": "RentCast", "value": d.get("price"), "value_low": d.get("priceRangeLow"),
                "value_high": d.get("priceRangeHigh"),
                "value_per_sqft": _per_sqft(d.get("price"), subj.get("squareFootage")),
                "subject": subj, "comp_stats": stats, "comparables": comps,
                "note": "RentCast AVM (automated model from sale listings, not an appraisal). Internal use: "
                        "client-facing pricing gives a suggested range from comps and condition, not a value. "
                        "Multi-Family/Apartment values are for the whole building."}
    return _cached(("rc_val", json.dumps(_clean(params), sort_keys=True)), fresh, fetch)


def rentcast_market(zip_code, history_months=12, fresh=False):
    """RentCast rental market stats for a ZIP: average/median rent, by bedroom count, days on market, history."""
    if not zip_code:
        raise SourceError("A 5-digit ZIP code is required.")
    params = {"zipCode": str(zip_code).strip()[:5], "dataType": "Rental",
              "historyRange": max(1, min(int(history_months or 12), 60))}

    def fetch():
        d = _rentcast_get("/markets", params)
        rd = d.get("rentalData") or {}
        hist = rd.get("history") or {}
        months = sorted(hist)[-int(params["historyRange"]):]
        return {"source": "RentCast", "zip": d.get("zipCode"),
                "updated": (rd.get("lastUpdatedDate") or "")[:10],
                "average_rent": rd.get("averageRent"), "median_rent": rd.get("medianRent"),
                "min_rent": rd.get("minRent"), "max_rent": rd.get("maxRent"),
                "average_rent_per_sqft": rd.get("averageRentPerSquareFoot"),
                "average_days_on_market": rd.get("averageDaysOnMarket"),
                "total_listings": rd.get("totalListings"), "new_listings": rd.get("newListings"),
                "by_bedrooms": [{k: b.get(k) for k in ("bedrooms", "averageRent", "medianRent", "minRent",
                                                        "maxRent", "averageDaysOnMarket", "totalListings")}
                                for b in rd.get("dataByBedrooms") or []],
                "history": [{"month": m, "average_rent": (hist[m] or {}).get("averageRent"),
                             "median_rent": (hist[m] or {}).get("medianRent"),
                             "listings": (hist[m] or {}).get("totalListings")} for m in months]}
    return _cached(("rc_mkt", json.dumps(params, sort_keys=True)), fresh, fetch)


# ---------------------------------------------------------------- Rentometer
RENTOMETER_ERRORS = {
    401: "Rentometer rejected the API key (or the Pro subscription isn't active). Check RENTOMETER_API_KEY.",
    402: "Rentometer is out of credits for this kind of call. Buy more at rentometer.com/rentometer-api/settings.",
    404: "Rentometer couldn't find (geocode) that address. Use the full street, city, state and ZIP.",
    422: "Rentometer couldn't analyze this search (usually too few comps, or a filter it doesn't allow).",
    429: "Rentometer's rate limit was hit. Try again in a minute.",
}


def _rentometer_get(path, params):
    key = rentometer_key()
    if not key:
        raise SourceError("Rentometer isn't set up: add RENTOMETER_API_KEY in Render > ds-tools > Environment.")
    params = dict(_clean(params), tool="ds-tools-hub")
    try:
        r = requests.get(RENTOMETER_BASE + path, params=params, timeout=TIMEOUT,
                         headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
    except requests.RequestException as e:
        raise SourceError("Couldn't reach Rentometer: %s" % e)
    if r.status_code != 200:
        msg = RENTOMETER_ERRORS.get(r.status_code, "Rentometer error %s." % r.status_code)
        try:
            body = r.json()
            detail = "; ".join(body.get("errors") or []) if isinstance(body.get("errors"), list) else \
                (body.get("error") or body.get("message") or "")
        except ValueError:
            detail = r.text[:200]
        raise SourceError(("%s %s" % (msg, detail or "")).strip())
    return r.json()


def rentometer_baths(bathrooms):
    """Rentometer only filters 1 bath vs 1.5+ baths."""
    if bathrooms in (None, ""):
        return None
    try:
        return "1" if float(bathrooms) <= 1 else "1.5+"
    except (TypeError, ValueError):
        return None


def rentometer_type(property_type):
    """RentCast-style property type -> Rentometer's house/apartment filter (None = both)."""
    t = (property_type or "").lower()
    if t in ("single family", "manufactured", "house"):
        return "house"
    if t in ("condo", "apartment"):
        return "apartment"
    return None


def _rm_search(address, bedrooms, baths, building_type, look_back_days, radius_miles, min_sqft, max_sqft):
    if not address:
        raise SourceError("An address is required (Street, City, State, Zip).")
    if bedrooms in (None, ""):
        raise SourceError("Rentometer needs a bedroom count (0 for a studio).")
    return {"address": address, "bedrooms": max(0, min(int(bedrooms), 6)), "baths": baths,
            "building_type": building_type,
            "look_back_days": max(90, min(int(look_back_days), 1460)) if look_back_days else None,
            "radius_miles": radius_miles, "min_sqft": min_sqft, "max_sqft": max_sqft}


def rentometer_summary(address, bedrooms, baths=None, building_type=None, look_back_days=None,
                       radius_miles=None, min_sqft=None, max_sqft=None, fresh=False):
    """Rentometer rent statistics (1 QuickView credit). Returns a token that rentometer_comps can reuse."""
    params = _rm_search(address, bedrooms, baths, building_type, look_back_days, radius_miles, min_sqft, max_sqft)

    def fetch():
        d = _rentometer_get("/summary", params)
        keep = ["address", "bedrooms", "baths", "building_type", "look_back_days", "mean", "median", "min",
                "max", "percentile_25", "percentile_75", "std_dev", "samples", "radius_miles", "quickview_url",
                "credits_remaining", "token"]
        return dict({k: d.get(k) for k in keep}, source="Rentometer")
    return _cached(("rm_sum", json.dumps(_clean(params), sort_keys=True)), fresh, fetch)


def rentometer_comps(token=None, address=None, bedrooms=None, baths=None, building_type=None,
                     look_back_days=None, radius_miles=None, min_sqft=None, max_sqft=None, fresh=False):
    """Up to 25 Rentometer comps (1 PREMIUM credit). Prefer the token from rentometer_summary."""
    params = {"token": token} if token else \
        _rm_search(address, bedrooms, baths, building_type, look_back_days, radius_miles, min_sqft, max_sqft)

    def fetch():
        d = _rentometer_get("/nearby_comps", params)
        comps = []
        for c in d.get("nearby_properties") or []:
            comps.append({k: c.get(k) for k in ("address", "price", "bedrooms", "baths", "sqft", "dollar_sqft",
                                               "property_type", "distance", "last_seen", "outlier")})
        return {"source": "Rentometer", "search_address": d.get("search_address"),
                "sample_size": d.get("count"), "credits_remaining": d.get("credits_remaining"),
                "comp_stats": comp_stats([c for c in comps if not c.get("outlier")], price="price"),
                "comparables": comps}
    return _cached(("rm_comps", json.dumps(_clean(params), sort_keys=True)), fresh, fetch)


def rentometer_credits():
    """Rentometer usage and limits (free call)."""
    d = _rentometer_get("/rate_limit", {})
    d.pop("tool", None)
    return d


# ---------------------------------------------------------------- helpers
def comp_stats(comps, price="price", dom=None, status=None, stale_days=60):
    """Median/range of comp rents, plus active listings that have sat a long time (an asking-price ceiling)."""
    prices = [c[price] for c in comps if isinstance(c.get(price), (int, float)) and c[price] > 0]
    out = {"count": len(prices)}
    if prices:
        out.update(median=int(statistics.median(prices)), low=int(min(prices)), high=int(max(prices)))
    if dom and status:
        stale = [c for c in comps if (c.get(status) or "").lower() == "active" and (c.get(dom) or 0) >= stale_days]
        out["active"] = sum(1 for c in comps if (c.get(status) or "").lower() == "active")
        out["stale_actives"] = [{"address": c.get("formattedAddress"), "price": c.get(price),
                                 "days_on_market": c.get(dom)} for c in stale]
    return out


def compare(address, bedrooms=None, bathrooms=None, square_footage=None, property_type=None,
            include_rentometer_comps=False, fresh=False):
    """Run both sources for one property and put them side by side.

    RentCast runs first; if beds/baths/type weren't given, its public-record lookup fills them in for Rentometer.
    Each source fails on its own: one being down or out of credits still returns the other.
    """
    out = {"address": address, "sources": {}, "errors": {}}
    rc = None
    try:
        rc = rentcast_estimate(address, bedrooms, bathrooms, square_footage, property_type, fresh=fresh)
        out["sources"]["rentcast"] = rc
    except SourceError as e:
        out["errors"]["rentcast"] = str(e)
    subj = (rc or {}).get("subject") or {}
    beds = bedrooms if bedrooms not in (None, "") else subj.get("bedrooms")
    baths = bathrooms if bathrooms not in (None, "") else subj.get("bathrooms")
    ptype = property_type or subj.get("propertyType")
    out["used"] = {"bedrooms": beds, "bathrooms": baths, "property_type": ptype,
                   "square_footage": square_footage or subj.get("squareFootage")}
    try:
        rm = rentometer_summary(address, beds, rentometer_baths(baths), rentometer_type(ptype), fresh=fresh)
        out["sources"]["rentometer"] = rm
        if include_rentometer_comps and rm.get("token"):
            try:
                out["sources"]["rentometer_comps"] = rentometer_comps(token=rm["token"], fresh=fresh)
            except SourceError as e:
                out["errors"]["rentometer_comps"] = str(e)
    except SourceError as e:
        out["errors"]["rentometer"] = str(e)

    points = []
    if rc and rc.get("rent"):
        points.append(("RentCast estimate", rc["rent"]))
    rm = out["sources"].get("rentometer")
    if rm and rm.get("median"):
        points.append(("Rentometer median", rm["median"]))
    out["summary"] = {"points": [{"label": l, "rent": v} for l, v in points]}
    if len(points) == 2:
        a, b = points[0][1], points[1][1]
        out["summary"]["gap"] = abs(a - b)
        out["summary"]["gap_pct"] = round(abs(a - b) / ((a + b) / 2) * 100, 1)
    out["note"] = "Both sources use advertised asking rents, not signed leases. Condition and long days on market " \
                  "matter more than any one number."
    return out


def status():
    """Which keys are set (never the keys themselves) and Rentometer's remaining limits."""
    st = {"rentcast_configured": bool(rentcast_key()), "rentometer_configured": bool(rentometer_key()),
          "cache_hours": CACHE_HOURS, "cached_answers": len(_cache)}
    if st["rentometer_configured"]:
        try:
            st["rentometer_limits"] = rentometer_credits()
        except SourceError as e:
            st["rentometer_error"] = str(e)
    return st
