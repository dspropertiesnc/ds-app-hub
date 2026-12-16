"""Server-side copy of assets/calc.js compute(), for Claude's scheduled tasks (D&S Rentvine connector).

calc.js stays the source of truth: change the weights or rules there first, then mirror them here.
test_calc_parity.py runs both on the same cases with node and fails if they ever disagree.
"""
import math
import re

RULES = {
    "incomeMultiple": 3, "guarantorMultiple": 4, "guarantorCreditMin": 700, "scoringVersion": "2026-11-17",
    "assetMonths": 12, "assetPct": {"cash": 1.0, "sale": 1.0, "brokerage": 0.7, "retirement": 0.6},
    "historyMonthsMin": 24, "creditCapBelow": 650, "collectionsBalanceLine": 1500,
    "depositMonths": {"approve": 1, "upper": 1.5, "lower": 2}, "depositCap": 2,
}
INF = float("inf")
FACTORS = [
    {"key": "credit", "label": "Credit score (average of adults)", "weight": 35, "tiers": [
        {"min": 750, "pts": 10, "text": "750+"}, {"min": 700, "pts": 8, "text": "700 to 749"},
        {"min": 650, "pts": 6, "text": "650 to 699"}, {"min": 600, "pts": 4, "text": "600 to 649"},
        {"min": 550, "pts": 2, "text": "550 to 599"}, {"min": -1, "pts": 0, "text": "Under 550"}]},
    {"key": "history", "label": "Rental/ownership history (5 yrs)", "weight": 25, "tiers": [
        {"min": 60, "pts": 10, "text": "Full 5 years"}, {"min": 36, "pts": 7, "text": "36 to 59 months"},
        {"min": 24, "pts": 5, "text": "24 to 35 months"}, {"min": 12, "pts": 2, "text": "12 to 23 months"},
        {"min": -1, "pts": 0, "text": "Under 12 months"}, {"min": -INF, "pts": 0, "text": "Negative reference"}]},
    {"key": "collections", "label": "Collections", "weight": 5, "tiers": [
        {"min": 3, "pts": 10, "text": "None"}, {"min": 2, "pts": 6, "text": "Under $1,500"},
        {"min": 1, "pts": 3, "text": "$1,500 or more"}, {"min": 0, "pts": 2, "text": "Utility, under $1,500"},
        {"min": -1, "pts": 0, "text": "Utility, $1,500+"}]},
    {"key": "evictions", "label": "Eviction filings (last 7 yrs)", "weight": 25, "tiers": [
        {"min": 2, "pts": 10, "text": "None"}, {"min": 1, "pts": 4, "text": "1 filing, 3+ yrs ago"},
        {"min": -1, "pts": 0, "text": "Recent (3 yrs) or 2+"}]},
    {"key": "bankruptcy", "label": "Bankruptcy (last 5 yrs)", "weight": 5, "tiers": [
        {"min": 1, "pts": 10, "text": "None"}, {"min": -1, "pts": 0, "text": "Filed or discharged"}]},
    {"key": "dti", "label": "Debt-to-income (Boom)", "weight": 5, "tiers": [
        {"below": 43, "pts": 10, "text": "Under 43%"}, {"upTo": 50, "pts": 5, "text": "43% to 50%"},
        {"min": -INF, "pts": 0, "text": "Over 50%"}]},
]
NO_CREDIT_PTS = 4
EDGES = {"lower": 4.0, "upper": 5.5, "approve": 7.0}
BAND_ORDER = ["approve", "upper", "lower", "decline"]
BAND_LABEL = {"approve": "Approve band", "upper": "Upper Conditional", "lower": "Lower Conditional",
              "decline": "Decline band"}
RECOMMEND = {"approve": "Approved", "upper": "Approved with conditions", "lower": "Approved with conditions",
             "decline": "Declined"}
BAND_RANGE = {"approve": "above 7.0", "upper": "5.5 to 7.0", "lower": "4.1 to 5.4", "decline": "4.0 or below"}


def num(v):
    """parseFloat after stripping $ , and spaces; 0 when not a number (like calc.js)."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else 0.0
    s = re.sub(r"[$,\s]", "", "" if v is None else str(v))
    m = re.match(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", s)
    return float(m.group(0)) if m else 0.0


def blank(v):
    return ("" if v is None else str(v)).strip() == ""


def worse(a, b):
    return a if BAND_ORDER.index(a) >= BAND_ORDER.index(b) else b


def band_from_score(score):
    if score > EDGES["approve"]:
        return "approve"
    if score >= EDGES["upper"]:
        return "upper"
    if score > EDGES["lower"]:
        return "lower"
    return "decline"


def tier_for(factor, value):
    for t in factor["tiers"]:
        if "below" in t:
            ok = value < t["below"]
        elif "upTo" in t:
            ok = value <= t["upTo"]
        else:
            ok = value >= t["min"]
        if ok:
            return t
    return factor["tiers"][-1]


def round1(n):
    return math.floor(n * 10 + 1e-9 + 0.5) / 10    # Math.round(n * 10 + 1e-9) / 10


def money(n):
    return "${:,.0f}".format(math.floor(n + 0.5))


def _months_text(m):
    return "1 month's rent" if m == 1 else "%g months' rent" % m


def compute(inp):
    inp = inp or {}
    r = {"reasons": [], "caps": [], "knockouts": [], "pm": [], "warnings": [], "missing": []}
    rent = num(inp.get("rent"))
    voucher = num(inp.get("voucher")) if inp.get("hasVoucher") else 0.0
    if voucher > rent:
        voucher = rent
    tenant_portion = rent - voucher

    incomes_raw = inp.get("incomes") or []
    incomes = [num(v) for v in incomes_raw]
    earned = sum(incomes)
    a = inp.get("assets") or {}
    pct = RULES["assetPct"]
    eligible = (num(a.get("cash")) * pct["cash"] + num(a.get("sale")) * pct["sale"] +
                num(a.get("brokerage")) * pct["brokerage"] + num(a.get("retirement")) * pct["retirement"])
    asset_income = eligible / RULES["assetMonths"]
    total_income = earned + asset_income
    required = RULES["incomeMultiple"] * tenant_portion
    voucher_full = rent > 0 and tenant_portion <= 0
    ratio = total_income / tenant_portion if tenant_portion > 0 else (INF if voucher_full else 0.0)
    meets = voucher_full or (tenant_portion > 0 and total_income >= required - 0.005)
    meets_wo_assets = voucher_full or (tenant_portion > 0 and earned >= required - 0.005)
    shortfall = max(0.0, required - total_income)
    r["income"] = {"rent": rent, "voucher": voucher, "tenantPortion": tenant_portion, "voucherFull": voucher_full,
                   "incomes": incomes, "earned": earned, "eligibleAssets": eligible, "assetIncome": asset_income,
                   "total": total_income, "required": required, "ratio": ratio, "meets": meets,
                   "shortfall": shortfall, "eligibleAssetsToCover": shortfall * RULES["assetMonths"],
                   "assetQualified": bool(meets and not meets_wo_assets and asset_income > 0)}
    if rent <= 0:
        r["missing"].append("monthly rent")
    any_income = any(not blank(v) for v in incomes_raw) or eligible > 0 or voucher_full
    if not any_income:
        r["missing"].append("income")

    g = {"required": (not meets) and rent > 0, "type": inp.get("guaranteeType") or "none"}
    g["guarantorRequiredIncome"] = RULES["guarantorMultiple"] * rent
    if g["required"] and g["type"] == "guarantor":
        gi = num(inp.get("guarantorIncome"))
        g["guarantorIncome"] = gi
        g["guarantorIncomeOk"] = gi >= g["guarantorRequiredIncome"] - 0.005
        g["guarantorNcOk"] = bool(inp.get("guarantorNC"))
        g["guarantorCredit"] = None if blank(inp.get("guarantorCredit")) else num(inp.get("guarantorCredit"))
        g["guarantorCreditOk"] = g["guarantorCredit"] is not None and g["guarantorCredit"] >= RULES["guarantorCreditMin"]
        g["guarantorNoEvictionsOk"] = bool(inp.get("guarantorNoEvictions"))
        g["ok"] = all([g["guarantorIncomeOk"], g["guarantorNcOk"], g["guarantorCreditOk"], g["guarantorNoEvictionsOk"]])
        if blank(inp.get("guarantorIncome")):
            r["missing"].append("guarantor income")
        if g["guarantorCredit"] is None:
            r["missing"].append("guarantor credit score")
        g["problems"] = []
        if not blank(inp.get("guarantorIncome")) and not g["guarantorIncomeOk"]:
            g["problems"].append("income under 4x rent")
        if g["guarantorCredit"] is not None and not g["guarantorCreditOk"]:
            g["problems"].append("credit score under 700")
        if not g["guarantorNcOk"]:
            g["problems"].append("not an NC resident")
        if not g["guarantorNoEvictionsOk"]:
            g["problems"].append("eviction history not cleared")
    elif g["required"] and g["type"] == "theguarantors":
        g["ok"] = True
    else:
        g["ok"] = not g["required"]
    r["guarantee"] = g

    filings = max(0, math.floor(num(inp.get("filings"))))
    current_res = bool(inp.get("currentResidenceFiling"))
    if current_res and filings == 0:
        filings = 1
    recent = filings > 0 and (bool(inp.get("recentFiling")) or current_res)
    raw_credits = inp.get("credits")
    if raw_credits is None:
        raw_credits = [] if blank(inp.get("credit")) else [inp.get("credit")]
    adults = max(len(incomes_raw), len(raw_credits), 1)
    scored, unscored = [], []
    for ci in range(adults):
        v = raw_credits[ci] if ci < len(raw_credits) else None
        if blank(v):
            unscored.append(ci + 1)
        else:
            scored.append(num(v))
    no_credit = bool(inp.get("noCredit")) and not scored
    credit = sum(scored) / len(scored) if scored else 0.0
    credit = math.floor(credit + 0.5)
    credit_known = no_credit or bool(scored)
    if not credit_known:
        r["missing"].append("credit score")
    if any(c < 300 or c > 850 for c in scored):
        r["warnings"].append("Credit scores should be between 300 and 850.")
    r["credit"] = {"scores": scored, "average": credit if scored else None,
                   "unscored": unscored if scored else [], "noScore": no_credit}
    hist_known = not blank(inp.get("historyMonths"))
    hist = num(inp.get("historyMonths"))
    if not hist_known:
        r["missing"].append("months of rental/mortgage history")
    neg_ref = bool(inp.get("negativeReference"))
    coll = inp.get("collections") or ("utility" if inp.get("utilityCollection") else "none")

    coll_bal_known = not blank(inp.get("collectionsBalance"))
    coll_bal = num(inp.get("collectionsBalance"))
    if coll != "none" and not coll_bal_known:
        r["missing"].append("total collections balance")
    coll_big = coll_bal >= RULES["collectionsBalanceLine"]
    coll_val = 3 if coll == "none" else ((1 if coll_big else 2) if coll == "general" else (-1 if coll_big else 0))
    bk = bool(inp.get("bankruptcy"))
    dti_known = not blank(inp.get("dti"))
    dti = num(inp.get("dti"))
    if not dti_known:
        r["missing"].append("debt-to-income")
    ev_val = 2 if filings == 0 else (1 if (filings == 1 and not recent) else 0)
    values = {"credit": credit, "history": -INF if neg_ref else hist, "collections": coll_val,
              "bankruptcy": -1 if bk else 1, "dti": dti, "evictions": ev_val}
    if no_credit:
        credit_txt = "No credit score"
    elif not credit_known:
        credit_txt = "Not entered"
    elif len(scored) == 1 and adults == 1:
        credit_txt = str(credit)
    else:
        credit_txt = "Avg %d (%d of %d adults)" % (credit, len(scored), adults)
    detail = {
        "credit": credit_txt,
        "history": ("%d months" % math.floor(hist + 0.5) if hist_known else "Not entered") + (", negative ref" if neg_ref else ""),
        "collections": "None" if coll == "none" else ("Utility" if coll == "utility" else "General") +
                       (", %s total" % money(coll_bal) if coll_bal_known else ", balance not entered"),
        "bankruptcy": "Yes" if bk else "None",
        "dti": ("%g%%" % (math.floor(dti * 10 + 0.5) / 10)) if dti_known else "Not entered",
        "evictions": "None" if filings == 0 else "%d filing%s%s" % (
            filings, "" if filings == 1 else "s", ", current home" if current_res else (", within 3 yrs" if recent else "")),
    }
    total = 0.0
    r["factors"] = []
    for f in FACTORS:
        t = tier_for(f, values[f["key"]])
        pts, tier_text = t["pts"], t["text"]
        if f["key"] == "credit" and no_credit:
            pts, tier_text = NO_CREDIT_PTS, "No score (thin file)"
        weighted = pts * f["weight"] / 100.0
        total += weighted
        r["factors"].append({"key": f["key"], "label": f["label"], "weight": f["weight"], "result": detail[f["key"]],
                             "tier": tier_text, "points": pts, "weighted": weighted})
    r["complete"] = not r["missing"]
    score = round1(total)
    r["score"] = score
    if not blank(inp.get("boomScore")):
        r["boomScore"] = num(inp.get("boomScore"))
    start = band_from_score(score)
    band = start

    if rent > 0 and not meets:
        r["caps"].append("Income under 3x rent: Upper Conditional at best"); band = worse(band, "upper")
    if not no_credit and credit_known and credit < RULES["creditCapBelow"]:
        r["caps"].append("Average credit score under 650: Upper Conditional at best"); band = worse(band, "upper")
    if no_credit:
        r["caps"].append("No credit score: Upper Conditional at best"); band = worse(band, "upper")
    if filings == 1:
        r["caps"].append("1 qualifying eviction filing in the last 7 years: Lower Conditional at best"); band = worse(band, "lower")
    if coll == "utility":
        r["caps"].append("Unpaid utility collection: Upper Conditional at best"); band = worse(band, "upper")
    if neg_ref:
        r["caps"].append("Negative reference from a current or past landlord: Lower Conditional at best"); band = worse(band, "lower")
    if hist_known and hist < RULES["historyMonthsMin"]:
        r["caps"].append("Under 24 months of verifiable rental/mortgage history: Upper Conditional at best"); band = worse(band, "upper")

    dv = bool(inp.get("dvFiling"))
    if inp.get("evictionJudgment"):
        r["knockouts"].append("Eviction judgment within 7 years")
    if filings >= 2:
        r["knockouts"].append("%d qualifying eviction filings within 7 years" % filings)
    if current_res and not dv:
        r["knockouts"].append("Eviction filing at the applicant's current residence")
    if current_res and dv:
        r["pm"].append("Filing at the current residence the applicant says was DV-related (knockout held for PM review)")
    recent_only = recent and not current_res
    if recent_only and not dv:
        r["knockouts"].append("Eviction filing within the last 3 years")
    if recent_only and dv:
        r["pm"].append("Filing within the last 3 years the applicant says was DV-related (knockout held for PM review)")
    if inp.get("landlordBalance"):
        r["knockouts"].append("Unpaid balance owed to a previous landlord")
    if inp.get("sexOffender"):
        r["knockouts"].append("Lifetime sex offender registration")
    if inp.get("identityFraud"):
        r["knockouts"].append("Identity fraud (confirmed by the PM)")
    if r["knockouts"]:
        band = "decline"

    if inp.get("felony"):
        r["pm"].append("Felony conviction within 7 years to review")
    if dv:
        r["pm"].append("Filing the applicant says was related to domestic violence")
    if inp.get("international"):
        r["pm"].append("International applicant")
    if inp.get("suspectedFraud") and not inp.get("identityFraud"):
        r["pm"].append("Suspected identity fraud (PM to confirm)")
    if no_credit:
        r["pm"].append("No credit score (thin file)")
    if r["income"]["assetQualified"]:
        r["pm"].append("Meets 3x only by counting liquid assets")
    if neg_ref:
        r["pm"].append("Negative landlord reference: record who gave it and what they said in the notes")
    if inp.get("otherPm"):
        r["pm"].append("Not clearly covered by the rules")

    pre = inp.get("prechecks") or {}
    r["prechecks"] = [
        {"label": "Income verified from actual documents", "ok": bool(pre.get("incomeVerified"))},
        {"label": "Every adult applied and paid the $70 fee", "ok": bool(pre.get("allAdults"))},
        {"label": "NC court search done for every adult", "ok": bool(pre.get("ncSearch"))},
        {"label": "Identity verification passed", "ok": bool(pre.get("identity"))},
    ]
    if not pre.get("incomeVerified"):
        r["warnings"].append("Income isn't marked verified from actual documents.")
    if not pre.get("allAdults"):
        r["warnings"].append("Not every adult is marked as applied.")
    if not pre.get("ncSearch"):
        r["warnings"].append("NC court search isn't marked done for every adult.")
    if not pre.get("identity"):
        r["warnings"].append("Identity verification isn't marked passed.")

    r["startBand"], r["band"] = start, band
    r["bandLabel"], r["startBandLabel"] = BAND_LABEL[band], BAND_LABEL[start]
    if r["knockouts"] or band == "decline":
        flag = "Does not meet criteria"
    elif r["pm"]:
        flag = "Needs PM judgment"
    elif band == "approve":
        flag = "Meets criteria"
    else:
        flag = "Conditional, upper" if band == "upper" else "Conditional, lower"
    r["flag"] = flag
    r["recommendation"] = None if (r["pm"] and not r["knockouts"]) else RECOMMEND[band]

    if band != "decline":
        months = min(RULES["depositMonths"][band], RULES["depositCap"])
        r["deposit"] = {"months": months, "total": months * rent, "additional": (months - 1) * rent}
    else:
        r["deposit"] = None
    cond = []
    if r["deposit"] and r["deposit"]["months"] > 1:
        cond.append("Total security deposit of %g months' rent (%s)" % (r["deposit"]["months"], money(r["deposit"]["total"])))
    if g["required"] and band != "decline":
        cond.append("Lease guarantee: qualified guarantor (NC resident, 700+ credit, income at least 4x rent, no evictions in 7 years) or TheGuarantors")
    r["conditions"] = cond

    base = "tenant portion" if voucher > 0 else "rent"
    why = ["Weighted score %.1f of 10 falls in the %s (%s)." % (score, BAND_LABEL[start], BAND_RANGE[start])]
    if r["knockouts"]:
        why.append("Does not meet criteria: " + "; ".join(r["knockouts"]) + ". A knockout applies regardless of score.")
    elif band != start:
        why.append("Final band lowered to %s by %s listed under Rules applied." % (
            BAND_LABEL[band], "the cap" if len(r["caps"]) == 1 else "the %d caps" % len(r["caps"])))
    if r["credit"]["unscored"]:
        un = r["credit"]["unscored"]
        why.append("Credit average uses %d of %d adults; Adult %s %s no credit score." % (
            len(scored), adults, ", Adult ".join(str(x) for x in un), "has" if len(un) == 1 else "have"))
    if voucher_full:
        why.append("The housing voucher covers the full rent, so the 3x income test does not apply.")
    elif rent > 0 and not meets:
        why.append("Qualifying income is %.2fx the %s, %s/mo short of 3x, so a lease guarantee is required." % (
            ratio or 0, base, money(shortfall)))
    elif r["income"]["assetQualified"]:
        why.append("Meets 3x only after counting %s in eligible liquid assets (÷ 12 = %s/mo)." % (
            money(eligible), money(asset_income)))
    elif rent > 0:
        why.append("Qualifying income is %.2fx the %s, meeting the 3x requirement." % (ratio or 0, base))
    if r["deposit"] and band != "decline":
        why.append("Security deposit: %s (%s) per the %s." % (_months_text(r["deposit"]["months"]),
                                                               money(r["deposit"]["total"]), BAND_LABEL[band]))
    if g["required"] and g["type"] == "guarantor" and g.get("problems"):
        why.append("The guarantor does not qualify (%s). The applicant needs a qualified guarantor or TheGuarantors."
                   % ", ".join(g["problems"]))
        r["warnings"].append("Guarantor does not qualify: %s." % ", ".join(g["problems"]))
    if r["pm"]:
        why.append("%d item%s needed PM review (listed under Rules applied)." % (len(r["pm"]), "" if len(r["pm"]) == 1 else "s"))
    r["why"] = why
    r["scoringVersion"] = RULES["scoringVersion"]
    if r["income"]["ratio"] == INF:
        r["income"]["ratio"] = None    # JSON has no Infinity; the record shows "voucher covers the full rent"
    return r
