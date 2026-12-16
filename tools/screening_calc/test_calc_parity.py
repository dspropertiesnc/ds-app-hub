"""calc.py must give the same result as assets/calc.js. Needs node; skipped where node isn't installed.

python3 -m pytest -q tools/screening_calc/test_calc_parity.py
"""
import json, os, random, shutil, subprocess, unittest

from tools.screening_calc import calc

HERE = os.path.dirname(os.path.abspath(__file__))
JS = os.path.join(HERE, "assets", "calc.js")

PRE = {"incomeVerified": 1, "allAdults": 1, "ncSearch": 1, "identity": 1}
BASE = {"prechecks": PRE, "historyMonths": 60, "credit": 760, "collections": "none", "dti": 30}


def fixed_cases():
    c = [
        {"rent": 2000, "incomes": [6000]}, {"rent": 2000, "incomes": [5900]}, {"rent": 2000, "incomes": [1000]},
        {"rent": 2000, "incomes": [6000], "credit": 700}, {"rent": 2000, "incomes": [6000], "credit": 640},
        {"rent": 2000, "incomes": [6000], "credit": "", "noCredit": True},
        {"rent": 2000, "incomes": [3000], "assets": {"cash": 36000}},
        {"rent": 2000, "incomes": [0], "assets": {"retirement": 100000}},
        {"rent": 2000, "hasVoucher": True, "voucher": 1500, "incomes": [1500]},
        {"rent": 2000, "hasVoucher": True, "voucher": 2000, "incomes": [""]},
        {"rent": 2000, "incomes": [6000], "filings": 1},
        {"rent": 2000, "incomes": [6000], "filings": 1, "recentFiling": True},
        {"rent": 2000, "incomes": [6000], "filings": 1, "recentFiling": True, "dvFiling": True},
        {"rent": 2000, "incomes": [6000], "currentResidenceFiling": True},
        {"rent": 2000, "incomes": [6000], "currentResidenceFiling": True, "dvFiling": True},
        {"rent": 2000, "incomes": [6000], "filings": 2},
        {"rent": 2000, "incomes": [6000], "collections": "utility", "collectionsBalance": 400},
        {"rent": 2000, "incomes": [6000], "collections": "general", "collectionsBalance": 2200},
        {"rent": 2000, "incomes": [6000], "collections": "general"},
        {"rent": 2000, "incomes": [6000], "bankruptcy": True},
        {"rent": 2000, "incomes": [6000], "negativeReference": True},
        {"rent": 2000, "incomes": [3000, 3000], "credits": ["700", ""]},
        {"rent": 2000, "incomes": [4000], "guaranteeType": "guarantor", "guarantorIncome": 7000,
         "guarantorCredit": 650, "guarantorNC": True},
        {"rent": 2000, "incomes": [4000], "guaranteeType": "theguarantors"},
        {"rent": "$1,150", "incomes": ["961.34"], "credits": ["612"], "historyMonths": "0", "dti": "81.75",
         "boomScore": 7.5, "prechecks": {"allAdults": 1, "identity": 1}},
        {"rent": 0, "incomes": []}, {}, {"rent": 1500, "incomes": ["abc"], "dti": "", "historyMonths": ""},
    ]
    return [dict(BASE, **x) for x in c]


def random_cases(n=300, seed=7):
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        adults = rnd.randint(1, 3)
        x = {"rent": rnd.choice([0, 950, 1150, 1375.5, 2000]),
             "incomes": [rnd.choice(["", 0, 1200, 2500.25, 3447.17, 6000]) for _ in range(adults)],
             "credits": [rnd.choice(["", 540, 612, 649, 650, 700, 760]) for _ in range(adults)],
             "historyMonths": rnd.choice(["", 0, 12, 23, 24, 36, 60]),
             "dti": rnd.choice(["", 30, 42.9, 43, 50, 50.1, 81.75]),
             "collections": rnd.choice(["none", "general", "utility"]),
             "collectionsBalance": rnd.choice(["", 0, 1499, 1500, 4000]),
             "filings": rnd.choice([0, 0, 1, 2]), "recentFiling": rnd.random() < 0.3,
             "currentResidenceFiling": rnd.random() < 0.1, "dvFiling": rnd.random() < 0.1,
             "bankruptcy": rnd.random() < 0.2, "negativeReference": rnd.random() < 0.15,
             "noCredit": rnd.random() < 0.1, "hasVoucher": rnd.random() < 0.3,
             "voucher": rnd.choice([0, 500, 1150, 3000]),
             "assets": {"cash": rnd.choice([0, 12000, 40000]), "retirement": rnd.choice([0, 60000])},
             "guaranteeType": rnd.choice(["none", "guarantor", "theguarantors"]),
             "guarantorIncome": rnd.choice(["", 4000, 8000]), "guarantorCredit": rnd.choice(["", 650, 720]),
             "guarantorNC": rnd.random() < 0.7, "guarantorNoEvictions": rnd.random() < 0.7,
             "evictionJudgment": rnd.random() < 0.05, "landlordBalance": rnd.random() < 0.05,
             "felony": rnd.random() < 0.05, "international": rnd.random() < 0.05,
             "boomScore": rnd.choice(["", 6.2, 7.5]),
             "prechecks": {k: rnd.random() < 0.7 for k in PRE}}
        out.append(x)
    return out


def _norm(o):
    if isinstance(o, float):
        return round(o, 6)
    if isinstance(o, dict):
        return {k: _norm(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_norm(v) for v in o]
    return o


@unittest.skipUnless(shutil.which("node"), "node not installed")
class Parity(unittest.TestCase):
    def test_python_matches_js(self):
        cases = fixed_cases() + random_cases()
        script = ("const C=require(%s);const cases=JSON.parse(require('fs').readFileSync(0,'utf8'));"
                  "process.stdout.write(JSON.stringify(cases.map(c=>C.compute(c))));" % json.dumps(JS))
        out = subprocess.run(["node", "-e", script], input=json.dumps(cases), capture_output=True,
                             text=True, check=True).stdout
        js = json.loads(out)
        for i, (case, want) in enumerate(zip(cases, js)):
            got = json.loads(json.dumps(calc.compute(case)))
            self.assertEqual(_norm(got), _norm(want), "case %d differs: %s" % (i, json.dumps(case)))


class Basics(unittest.TestCase):
    def test_harris_first_pass(self):
        r = calc.compute(fixed_cases()[24])
        self.assertEqual(r["score"], 4.9)
        self.assertEqual(r["band"], "lower")
        self.assertEqual(r["deposit"]["total"], 2300)


if __name__ == "__main__":
    unittest.main()
