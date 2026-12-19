"""python -m tools.makeready.test_makeready"""
import io, json, os, tempfile
os.environ["MAKEREADY_DIR"] = tempfile.mkdtemp()
import tools.makeready as _mr   # `python -m` imports the package before this line runs, so point it at the fresh folder
_mr.STORE = os.environ["MAKEREADY_DIR"]
from PIL import Image
from app import app
from tools.makeready import checklist as CL, sow
_mr.FILE_ASYNC = False          # file the report inline so the test can check it

# --- checklist: per-location items come from the setup answers ---
secs = CL.build({"bedrooms": 2, "bathrooms": 1, "levels": 2, "garage": True, "garage_doors": 2, "garage_cars": 2})
assert any("(2 total)" in i["fix"] for s in secs for i in s["items"])
assert not any("anti-tip" in i["label"].lower() or "peephole" in i["label"].lower() for s in secs for i in s["items"])
keys = [i["key"] for s in secs for i in s["items"]]
assert len(keys) == len(set(keys)), "item keys must be unique"
labels = [i["label"] for s in secs for i in s["items"]]
assert sum("Smoke detector on Level" in l for l in labels) == 2
assert sum("CO detector on Level" in l for l in labels) == 2
assert any("CO detector in the garage" in l for l in labels)
assert sum(l.startswith("1 working remote per car space") for l in labels) == 1
assert sum(l.startswith("Overhead door #") and "auto-reverses" in l for l in labels) == 2
assert sum("Smoke detector in this bedroom" in l for l in labels) == 2
assert not any("years old" in l for l in labels), "no detector age questions (John, Dec 18)"
assert all("fresh batteries" in l for l in labels if "detector" in l.lower())
bath = next(s for s in secs if s["id"].startswith("bath"))
assert not any("Ceiling fan" in i["label"] for i in bath["items"]) and any("Exhaust fan" in i["label"] for i in bath["items"])
assert any("no leak behind the handle" in i["label"] for i in bath["items"])
kit = next(s for s in secs if s["id"] == "kitchen")
assert any(i["label"].startswith("Cabinet paint") and i["trade"] == CL.PAINT for i in kit["items"])
dsecs = CL.build({"disposal": True})
assert not any(s["id"] == "disposal" for s in dsecs)
sink = next(s for s in dsecs if s["id"] == "kitchen_plumb")
assert sum(i["label"].startswith("Disposal") for i in sink["items"]) == 2 and [d["id"] for d in sink["data"]] == ["disposal"]
assert not any(i["label"].startswith("Disposal") for s in CL.build({"disposal": False}) for i in s["items"])
hv = next(s for s in secs if s["id"] == "hvac")
assert not hv["overview"] and [d["kind"] for d in hv["data"]] == ["filters", "appliance", "appliance"]
# unit data completeness
fspec = hv["data"][0]
assert CL.data_missing(fspec, {}) == ["HVAC filter size and location"]
assert CL.data_missing(fspec, {"filters": [{"size": "16x25x1", "location": ""}]}) == ["Filter 1: location"]
assert CL.data_missing(fspec, {"filters": [{"size": "16x25x1", "location": "hall"}, {"size": "", "location": ""}]}) == []
wh = next(d for s in secs for d in s["data"] if d["id"] == "water_heater")
assert len(CL.data_missing(wh, {})) == 2
assert CL.data_missing(wh, {"appl": {"water_heater": {"model": "XG40", "fuel": "Gas"}}}) == []
assert CL.data_missing(wh, {"appl": {"water_heater": {"noplate": True}}}) == ["Water heater: gas or electric"]
assert CL.data_missing(wh, {"appl": {"water_heater": {"none": True}}}) == []
assert all(i["fix"] and i["trade"] in CL.TRADES for s in secs for i in s["items"])
assert not any(s["id"] == "garage" for s in CL.build({"garage": False}))
# paint rule follows the setup answer (it's the fix text of the paint item)
paint = lambda pof: next(i["fix"] for s in CL.build({"paint_on_file": pof}) for i in s["items"] if s["id"] == "living" and i["label"].startswith("Walls & ceiling paint"))
assert paint(False).startswith("Repaint affected walls corner to corner") and paint(True).startswith("Touch up with the exact paint")
# contractor sees only real every-turn work; D&S's own tasks stay internal
con = [t for t, _, c in CL.standard_lines({}) if c]
assert any(t.startswith("Deep clean") for t in con) and not any("Rekey" in t or "keypad" in t for t in con)
assert not any("Flea" in t or "120" in t for t, _, _ in CL.standard_lines({}))

c = app.test_client()
job = "ab" * 16
prof = {"bedrooms": 1, "bathrooms": 1, "levels": 1, "garage": False, "crawlspace": False, "patio": False,
        "back_door": False, "carpet": False, "laundry": False, "dishwasher": False, "fridge": False}
secs = c.post("/makeready/sections", json={"profile": prof}).get_json()["sections"]


def photo():
    b = io.BytesIO(); Image.new("RGB", (1200, 900), (90, 120, 150)).save(b, "JPEG"); b.seek(0)
    r = c.post("/makeready/upload", data={"job": job, "taken": "1765000000000", "photo": (b, "a.jpg")})
    assert r.status_code == 200, r.data
    return r.get_json()["id"]


state = {"v": 2, "job": job, "address": "123 Test St", "inspector": "Katie", "profile": prof, "sections": secs,
         "marks": {}, "overview": {}, "custom": {}, "addenda": [], "started": True}
assert c.post("/makeready/api/save", json={"state": state}).status_code == 200

# incomplete -> can't complete, and the server says what's missing
r = c.post("/makeready/api/complete", json={"job": job})
assert r.status_code == 400 and r.get_json()["missing"]

# mark everything OK, flag 2 items, add rooms photos
for s in secs:
    for it in s["items"]:
        state["marks"][it["key"]] = {"s": "ok"}
    if s["overview"]:
        state["overview"][s["id"]] = [photo()]
blind = next(i for s in secs for i in s["items"] if i["label"].startswith("Every window has a working blind"))
seat = next(i for s in secs for i in s["items"] if i["label"].startswith("Toilet seat"))
state["unit"] = {"filters": [{"size": "16x25x1", "location": "Hall ceiling return"}, {"size": "20x20x1", "location": "Bedroom 1 wall"}],
                 "water_shutoff": {"v": "Crawlspace, left of the access door", "p": [photo()]},
                 "appl": {d["id"]: {"brand": "GE", "model": "M-%s" % d["id"], "serial": "S1", "fuel": (d.get("fuel") or [""])[0], "p": []}
                          for s in secs for d in s["data"] if d["kind"] == "appliance"}}
state["unit"]["appl"]["microwave"] = {"none": True}
state["marks"][blind["key"]] = {"s": "flag", "n": "", "q": 3, "pr": 2, "p": []}
state["marks"][seat["key"]] = {"s": "flag", "n": "cracked", "q": 1, "tc": True, "p": []}
c.post("/makeready/api/save", json={"state": state})
miss = c.post("/makeready/api/complete", json={"job": job}).get_json()["missing"]
assert sorted(m["what"] for m in miss) == sorted(["Needs a note or photo: " + blind["label"],
                                                  "Tenant charge needs a photo: " + seat["label"]]), miss
state["marks"][blind["key"]]["n"] = "bent slats"          # a note alone is enough for a normal flag
state["marks"][seat["key"]]["p"] = [photo()]              # tenant charge needs the photo
state["custom"] = {secs[0]["id"]: [{"id": "x1", "task": "Replace cracked threshold", "trade": CL.HANDY, "q": 1, "p": []}]}
c.post("/makeready/api/save", json={"state": state})
from unittest import mock as _mock
from tools.inspections import newprop as _np
_sent = {}
with _mock.patch.object(_mr.mailer, "send", side_effect=lambda to, subj, body, path=None, **k: _sent.update(to=to, subj=subj, body=body, path=path, mime=k.get("mime"))), \
        _mock.patch.object(_np, "from_makeready", return_value={"status": "applied", "applied": {"written": ["Filter 1 Size: 16x25x1"], "errors": []}}) as _fm:
    r = c.post("/makeready/api/complete", json={"job": job, "by": "Katie"})
assert r.status_code == 200, r.get_json()
done_at = r.get_json()["completedAt"]
# filed on Complete: PDF to signed@ (Drive), unit data to Rentvine
assert _sent["to"] == ["signed@dspropertiesnc.com"] and _sent["subj"] == "Make-Ready Inspection Report: 123 Test St"
assert os.path.basename(_sent["path"]).startswith("Make-Ready Inspection - ") and _sent["path"].endswith(" - 123 Test St.pdf")
assert _sent["mime"] == ("application", "pdf") and open(_sent["path"], "rb").read(4) == b"%PDF"
assert "Work Orders, Inspections > Unit Turn " in _sent["body"] and "Filter 2: 20x20x1, Bedroom 1 wall" in _sent["body"]
assert "Over-the-range microwave: none in unit" in _sent["body"]
summ = _fm.call_args[0][3]
assert summ["water_shutoff"] == "Crawlspace, left of the access door" and len(summ["filters"]) == 2
assert any(a["id"] == "range" and a["fuel"] == "Gas" and a["model"] == "M-range" for a in summ["appliances"])
filed = c.get("/makeready/api/load/" + job).get_json()["state"]["filed"]
assert filed["report"] and not filed["errors"] and filed["rentvine"]["written"], filed
assert c.get("/makeready/report/" + job).data[:4] == b"%PDF"
# a later save can't wipe the filing record; unit data locks with the walk
c.post("/makeready/api/save", json={"state": dict(state, unit={"filters": []})})
st2 = c.get("/makeready/api/load/" + job).get_json()["state"]
assert st2["filed"] and len(st2["unit"]["filters"]) == 2
# label reading endpoint
with _mock.patch.object(_mr, "read_plate", return_value={"brand": "Rheem", "model": "XG40T06EC36U1", "serial": "Q0816", "fuel": "gas", "readable": True}):
    pid = state["unit"]["water_shutoff"]["p"][0]
    j = c.post("/makeready/api/plate", json={"job": job, "photos": [pid], "name": "Water heater"}).get_json()
assert j["model"] == "XG40T06EC36U1"
assert c.post("/makeready/api/plate", json={"job": job, "photos": []}).status_code == 400

# locked after completion: a late edit to the walk is ignored, but added items go through with a server stamp
state["marks"][seat["key"]]["n"] = "changed after the fact"
state["addenda"] = [{"id": "ad1", "task": "Replace garbage disposal", "room": "Kitchen", "zone": "Interior",
                     "trade": CL.PLUMB, "q": 1, "pr": 2, "p": []}]
r = c.post("/makeready/api/save", json={"state": state}).get_json()
assert r["completedAt"] == done_at and r["addenda"][0]["addedAt"]
st = c.get("/makeready/api/load/" + job).get_json()["state"]
assert st["marks"][seat["key"]]["n"] == "cracked"
# a second device saving without ad1 doesn't erase it
state2 = dict(state, addenda=[{"id": "ad2", "task": "Paint front door", "room": "Front Door", "zone": "Interior",
                               "trade": CL.PAINT}])
c.post("/makeready/api/save", json={"state": state2})
st = c.get("/makeready/api/load/" + job).get_json()["state"]
assert {a["id"] for a in st["addenda"]} == {"ad1", "ad2"}

# lines + follow-up check-off
ls = c.get("/makeready/api/lines/" + job).get_json()
ids = [l["id"] for l in ls["lines"]]
assert blind["key"] in ids and "a:ad1" in ids and "c:x1" in ids and any(i.startswith("std:") for i in ids)
r = c.post("/makeready/api/check", json={"job": job, "line": blind["key"], "done": True, "by": "Katie"}).get_json()
assert "Katie" in r["doneLabel"]
assert c.get("/makeready/api/lines/" + job).get_json()["done"] == 1
# a later full save from a stale phone doesn't wipe the check-off
c.post("/makeready/api/save", json={"state": state})
assert c.get("/makeready/api/lines/" + job).get_json()["done"] == 1

# Scope of Work
for by in ("room", "trade"):
    r = c.post("/makeready/generate", json={"job": job, "by": by})
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    assert j["tc"] == 1 and j["added"] == 2 and j["lines"] == 5 and j["standard"] == 2, j
    d = c.get("/makeready/" + j["url"])
    assert d.status_code == 200 and len(d.data) > 5000

st = c.get("/makeready/api/load/" + job).get_json()["state"]
pdir = os.path.join(os.environ["MAKEREADY_DIR"], job, "photos")
doc, n = sow.build_doc(st, pdir, {}, by="room")
names = [s["name"] for s in doc["sections"]]
assert names[0] == "Every Turn" and names[-1] == "Added After Original Scope", names
rows = [r for s in doc["sections"] for g in s["groups"] for r in g["rows"]]
b = next(r for r in rows if r["task"].startswith("Install new 1"))
assert b["qty"] == 3 and b["priority"] == 2 and "Katie" in b["done"]
assert next(r for r in rows if r["task"].startswith("Replace toilet seat"))["tc"]
assert not any("Rekey" in r["task"] for r in rows)
# by trade: the same fix in several rooms combines into one line with the rooms listed
st2 = dict(st, custom={})
covers = [i for s in st["sections"] for i in s["items"] if i["label"].startswith("Every outlet & switch")]
for i, it in enumerate(covers[:2]):
    st2["marks"] = dict(st2["marks"]); st2["marks"][it["key"]] = {"s": "flag", "n": "", "q": i + 1}
doc, n = sow.build_doc(st2, pdir, {}, by="trade")
elec = next(s for s in doc["sections"] if s["name"] == CL.ELEC)
cov = next(r for g in elec["groups"] for r in g["rows"] if r["task"].startswith("Replace missing/cracked cover plates"))
assert cov["qty"] == 3 and " x1" in cov["where"] and " x2" in cov["where"], cov
assert c.get("/makeready/api/list").get_json()["inspections"][0]["completed"]

# Task wording from the inspector's note (John, Dec 18 2026): Claude narrows the generic line once, it's stored,
# an unchanged note is never re-sent, and a person's rewording always wins.
from tools.makeready import tasks as TK
with _mock.patch.object(TK, "write", return_value={seat["key"]: "Replace the cracked toilet seat."}) as _w:
    ls = c.get("/makeready/api/lines/" + job).get_json()["lines"]
    assert _w.call_count == 1 and {i["id"] for i in _w.call_args[0][0]} == {seat["key"], blind["key"]}
    assert next(l for l in ls if l["id"] == seat["key"])["task"] == "Replace the cracked toilet seat."
    assert next(l for l in ls if l["id"] == blind["key"])["task"].startswith("Install new 1")   # skipped -> standard
    c.get("/makeready/api/lines/" + job); c.post("/makeready/generate", json={"job": job, "by": "room"})
    assert _w.call_count == 3 and {i["id"] for i in _w.call_args[0][0]} == {blind["key"]}  # stored; the skipped one asked again
c.post("/makeready/api/save", json={"state": state})                 # a phone save can't wipe the wording
st = c.get("/makeready/api/load/" + job).get_json()["state"]
assert st["tasks"][seat["key"]]["task"] == "Replace the cracked toilet seat."
assert c.post("/makeready/api/task", json={"job": job, "line": "c:x1", "task": "Replace the cracked oak threshold at the front door", "by": "Katie"}).get_json()["ok"]
assert c.post("/makeready/api/task", json={"job": job, "line": "std:x", "task": "no"}).status_code == 400
ls = c.get("/makeready/api/lines/" + job).get_json()["lines"]
x1 = next(l for l in ls if l["id"] == "c:x1")
assert x1["task"].startswith("Replace the cracked oak threshold") and x1["edited"] and x1["editable"]
st = c.get("/makeready/api/load/" + job).get_json()["state"]
rows = [r for s in sow.build_doc(st, pdir, {}, by="room")[0]["sections"] for g in s["groups"] for r in g["rows"]]
assert any(r["task"] == "Replace the cracked toilet seat." for r in rows)
assert c.post("/makeready/api/task", json={"job": job, "line": "c:x1", "task": ""}).get_json()["ok"]   # back to automatic
assert next(l for l in c.get("/makeready/api/lines/" + job).get_json()["lines"] if l["id"] == "c:x1")["task"] == "Replace cracked threshold"
# no API key: the standard line, nothing breaks
assert TK.refresh({"sections": st["sections"], "marks": {seat["key"]: {"s": "flag", "n": "loose"}}}) == {}

# Kitchen sub-sections print under one Kitchen heading (by room, by trade, report)
secsK = CL.build({"bedrooms": 1, "dishwasher": True, "fridge": True})
mk = {i["key"]: {"s": "ok"} for s_ in secsK for i in s_["items"]}
picks = [next(s_ for s_ in secsK if s_["id"] == sid)["items"][0] for sid in ("kitchen", "range", "fridge", "kitchen_plumb")]
for it in picks:
    mk[it["key"]] = {"s": "flag", "n": ""}
docK, _ = sow.build_doc({"sections": secsK, "marks": mk, "profile": {}}, pdir, {}, by="room")
interior = next(s_ for s_ in docK["sections"] if s_["name"] == "Interior")
assert [g["name"] for g in interior["groups"]] == ["Kitchen"] and len(interior["groups"][0]["rows"]) == 4, interior["groups"]
docT, _ = sow.build_doc({"sections": secsK, "marks": mk, "profile": {}}, pdir, {}, by="trade")
assert not any("Kitchen:" in (r.get("where") or "") for s_ in docT["sections"] for g in s_["groups"] for r in g["rows"])

# Bedrooms and bathrooms can be named ("front corner"): the name prints with the number everywhere,
# and answers survive because item keys don't change.
secsN = CL.build({"bedrooms": 3, "bathrooms": 2, "room_names": {"bed3": " (front corner) ", "bath1": "hall"}})
byid = {s_["id"]: s_ for s_ in secsN}
assert byid["bed3"]["name"] == "Bedroom 3 (front corner)" and byid["bed3"]["base"] == "Bedroom 3"
assert byid["bath1"]["name"] == "Bathroom 1 (hall)" and byid["bed1"]["name"] == "Bedroom 1" and byid["bed1"]["nick"] == ""
assert [i["key"] for i in byid["bed3"]["items"]] == [i["key"] for i in {s_["id"]: s_ for s_ in CL.build({"bedrooms": 3})}["bed3"]["items"]]
mN = {i["key"]: {"s": "ok"} for s_ in secsN for i in s_["items"]}
mN[byid["bed3"]["items"][0]["key"]] = {"s": "flag", "n": "hole in the wall"}
docN, _ = sow.build_doc({"sections": secsN, "marks": mN, "profile": {}}, pdir, {}, by="room")
assert any(g["name"] == "Bedroom 3 (front corner)" for s_ in docN["sections"] for g in s_["groups"])

# An inspection started on an older checklist gets today's checks and unit-data blocks when reopened:
# answers carry over, flagged items that left the checklist stay, unflagged ones go; gone areas stay only if used.
cur = CL.build({"bedrooms": 1, "bathrooms": 1})
oldsecs = [dict(s_, data=[], items=[dict(i) for i in s_["items"]]) for s_ in cur if s_["id"] != "exterior"]
for s_ in oldsecs:
    s_.pop("v", None)
kp = next(s_ for s_ in oldsecs if s_["id"] == "kitchen_plumb")
kp["items"].append({"key": "kitchen_plumb:old-flagged", "label": "Old flagged item", "hint": "", "fix": "Old fix.", "trade": CL.PLUMB})
kp["items"].append({"key": "kitchen_plumb:old-ok", "label": "Old ok item", "hint": "", "fix": "x", "trade": CL.PLUMB})
oldsecs.append({"id": "disposal", "zone": "Interior", "name": "Kitchen: Disposal", "overview": False, "items": [
    {"key": "disposal:jammed", "label": "Disposal runs", "hint": "", "fix": "Repair disposal.", "trade": CL.PLUMB}]})
oldsecs.append({"id": "gone", "zone": "Interior", "name": "Gone area", "overview": False, "items": [
    {"key": "gone:x", "label": "x", "hint": "", "fix": "x", "trade": CL.HANDY}]})
mk = {"kitchen_plumb:old-flagged": {"s": "flag", "n": "leak"}, "kitchen_plumb:old-ok": {"s": "ok"}, "disposal:jammed": {"s": "flag", "n": "stuck"}}
up = c.post("/makeready/sections", json={"profile": {"bedrooms": 1, "bathrooms": 1}, "sections": oldsecs, "marks": mk, "custom": {}}).get_json()["sections"]
ub = {s_["id"]: s_ for s_ in up}
assert all(s_["v"] == CL.VERSION for s_ in up) and "exterior" in ub and any(d["kind"] == "appliance" for d in ub["range"]["data"])
kk = [i["key"] for i in ub["kitchen_plumb"]["items"]]
assert "kitchen_plumb:old-flagged" in kk and "kitchen_plumb:old-ok" not in kk
assert [i["key"] for i in ub["disposal"]["items"]] == ["disposal:jammed"] and "gone" not in ub
assert "const CL_VERSION=%d;" % CL.VERSION in c.get("/makeready/").get_data(as_text=True)

# whole-unit repaint covers every room's paint/patch items
secs3 = CL.build({"bedrooms": 2})
whole = next(i for i in secs3[0]["items"] if i["label"].startswith("Whole interior needs paint"))
room_paint = [i for s_ in secs3 for i in s_["items"] if i.get("coveredBy") == whole["key"]]
assert len(room_paint) >= 8, len(room_paint)
marks = {i["key"]: {"s": "ok"} for s_ in secs3 for i in s_["items"]}
for i in room_paint:
    marks.pop(i["key"])                       # rooms left unanswered...
marks[whole["key"]] = {"s": "flag", "n": "Walls worn throughout"}
st3 = {"sections": secs3, "marks": marks, "overview": {s_["id"]: ["x"] for s_ in secs3}, "profile": {}}
assert not [m for m in sow.missing(st3) if "Not checked" in m["what"]]   # ...are covered, not missing
marks[room_paint[0]["key"]] = {"s": "flag", "n": "scuffs"}               # a room flag under the whole-unit call
_, walk, _ = sow.lines(st3)
assert [l["task"][:18] for l in walk] == ["Repaint entire int"], [l["task"] for l in walk]

# carpet cleaning only when there's carpet that stays
con = lambda prof, marks=None: [t for t, _, c in CL.standard_lines(prof, contractor=True, marks=marks)]
assert any("carpet" in t for t in con({"carpet": True}))
assert not any("carpet" in t for t in con({"carpet": False}))
na = {"carpet:" + CL._slug("Carpet can be cleaned (not replaced)"): {"s": "na"},
      "carpet:" + CL._slug("Seams down, no exposed tack strip at thresholds"): {"s": "na"}}
assert not any("carpet" in t for t in con({"carpet": True}, na))
wf = {"whole:" + CL._slug("Flooring needs replacing throughout (type and rooms in the note)"): {"s": "flag"}}
assert not any("carpet" in t for t in con({"carpet": True}, wf))
assert not any("HVAC" in t for t in con({"central_hvac": False}))

# archive hides it from the list (and a stale save can't un-archive it); restore brings it back
c.post("/makeready/api/archive", json={"job": job, "archived": True})
assert job not in [x["job"] for x in c.get("/makeready/api/list").get_json()["inspections"]]
c.post("/makeready/api/save", json={"state": state})
assert job not in [x["job"] for x in c.get("/makeready/api/list").get_json()["inspections"]]
c.post("/makeready/api/archive", json={"job": job, "archived": False})
assert job in [x["job"] for x in c.get("/makeready/api/list").get_json()["inspections"]]

# reopen clears the stamp
c.post("/makeready/api/reopen", json={"job": job, "by": "John"})
assert not c.get("/makeready/api/load/" + job).get_json()["state"]["completedAt"]
print("ALL MAKEREADY TESTS PASS")

# Rooms added during the walk: more bedrooms (up to 8) and named areas keep stable ids,
# so answers already given survive a rebuild.
big = CL.build({"bedrooms": 8, "bathrooms": 6})
assert [s["id"] for s in big if s["id"].startswith("bed")] == ["bed%d" % k for k in range(1, 9)]
assert len([s for s in big if s["id"].startswith("bath")]) == 6
xa = CL.build({"extra_areas": [{"id": "Sun1!", "name": "  Sunroom  "}, {"id": "sun1", "name": "dup"}, {"id": "", "name": "x"},
                               {"id": "off2", "name": "Office"}]})
ids = [s["id"] for s in xa]
assert "xa_sun1" in ids and "xa_off2" in ids and ids.count("xa_sun1") == 1, ids
assert ids.index("xa_sun1") < ids.index("kitchen"), ids
sun = [s for s in xa if s["id"] == "xa_sun1"][0]
assert sun["name"] == "Sunroom" and sun["overview"] and sun["items"][0]["key"].startswith("xa_sun1:")
before = {it["key"] for s in CL.build({"bedrooms": 5}) for it in s["items"]}
after = {it["key"] for s in CL.build({"bedrooms": 6}) for it in s["items"]}
assert before <= after and any(k.startswith("bed6:") for k in after - before)
print("added-areas checks OK")

# Supplies used (billed to the owner): logged any time, merged across phones, editable after completion.
from unittest import mock
from tools import makeready as MR
sj = "cd" * 16
base = {"job": sj, "started": True, "address": "2608 Fore St", "inspector": "Brooks", "sections": [], "marks": {}}
r = c.post("/makeready/api/save", json={"state": dict(base, supplies=[
    {"id": "s1", "item": "smoke", "qty": 2, "detail": "10-year, Bed 1 + Bed 2", "by": "Brooks"},
    {"id": "s2", "item": "filter", "qty": "1", "detail": "16x25x1"},
    {"id": "s3", "item": "other", "name": "Toilet flapper", "qty": 1},
    {"id": "bad id!", "item": "smoke", "qty": 1},                     # dropped: bad id
    {"id": "s4", "item": "nope", "name": "", "qty": 5000}])}).get_json()   # unknown item -> Other, qty capped
sup = {x["id"]: x for x in r["supplies"]}
assert set(sup) == {"s1", "s2", "s3", "s4"}, sup
assert sup["s1"]["name"] == "Smoke detector" and sup["s1"]["qty"] == 2 and sup["s1"]["at"]
assert sup["s3"]["name"] == "Toilet flapper" and sup["s4"]["item"] == "other" and sup["s4"]["qty"] == 999
first_at = sup["s1"]["at"]
# a second phone that only knows about its own new line doesn't erase the others
r = c.post("/makeready/api/save", json={"state": dict(base, supplies=[{"id": "s5", "item": "keys", "qty": 3, "by": "Katie"}])}).get_json()
assert {x["id"] for x in r["supplies"]} == {"s1", "s2", "s3", "s4", "s5"}
# edits win, the first logged time stays, a removal sticks
r = c.post("/makeready/api/save", json={"state": dict(base, supplies=[{"id": "s1", "item": "smoke", "qty": 3, "detail": "3 total"},
                                                                       {"id": "s4", "item": "other", "name": "x", "deleted": True}])}).get_json()
s1 = [x for x in r["supplies"] if x["id"] == "s1"][0]
assert s1["qty"] == 3 and s1["at"] == first_at and s1["by"] == "Brooks"
r = c.post("/makeready/api/save", json={"state": dict(base, supplies=[{"id": "s4", "item": "other", "name": "x"}])}).get_json()
assert [x for x in r["supplies"] if x["id"] == "s4"][0]["deleted"]
row = [x for x in c.get("/makeready/api/list").get_json()["inspections"] if x["job"] == sj][0]
assert row["supplies"] == 3 + 1 + 1 + 3, row        # s4 removed
# still editable after the inspection is complete (the walk itself locks, supplies don't)
st = c.get("/makeready/api/load/" + sj).get_json()["state"]
st["completedAt"] = "2026-12-15T12:00:00Z"
MR._write_json(os.path.join(MR.STORE, sj, "state.json"), st)
r = c.post("/makeready/api/save", json={"state": dict(base, address="changed", supplies=[{"id": "s6", "item": "bulbs", "qty": 6, "detail": "LED A19"}])}).get_json()
st = c.get("/makeready/api/load/" + sj).get_json()["state"]
assert st["address"] == "2608 Fore St" and any(x["id"] == "s6" for x in st["supplies"])
# email to the office: html table, only live lines, history stamped
sent = {}
with mock.patch.object(MR.mailer, "send", side_effect=lambda to, subj, body, *a, **k: sent.update(to=to, subj=subj, body=body, html=k.get("html"))):
    r = c.post("/makeready/supplies/email", json={"job": sj, "target": "info", "by": "Brooks"})
assert r.status_code == 200, r.get_json()
assert sent["to"] == ["info@dspropertiesnc.com"] and sent["subj"] == "Supplies used: 2608 Fore St (bill to owner)"
assert "3 x Smoke detector: 3 total" in sent["body"] and "6 x Light bulbs: LED A19" in sent["body"]
assert "Toilet flapper" in sent["html"] and "16x25x1" in sent["html"] and "nope" not in sent["body"]
assert "14 items in total" in sent["body"], sent["body"]
st = c.get("/makeready/api/load/" + sj).get_json()["state"]
assert st["suppliesEmailedAt"] and st["history"][-1]["event"] == "supplies emailed"
# a later save from a phone can't wipe the emailed stamp
c.post("/makeready/api/save", json={"state": dict(base)})
assert c.get("/makeready/api/load/" + sj).get_json()["state"]["suppliesEmailedAt"]
assert c.post("/makeready/supplies/email", json={"job": sj, "target": "nobody"}).status_code == 400
print("supplies checks OK")

# A model that refuses a forced tool_choice gets the same tool with tool_choice auto (Dec 18 2026: label reading,
# task wording and the RentCheck data extraction all broke on "type tool and any are not supported for this model").
from tools import claude_model as _cm
class _Msgs:
    def __init__(self): self.calls = []
    def create(self, **kw):
        self.calls.append(kw)
        if (kw.get("tool_choice") or {}).get("type") == "tool":
            raise Exception("400 tool_choice: type \"tool\" and \"any\" are not supported for this model.")
        return "ok"
class _Cl:
    def __init__(self): self.messages = _Msgs()
_c = _Cl()
assert _cm.create(_c, "m", max_tokens=5, tools=[{"name": "record_label"}], tool_choice={"type": "tool", "name": "record_label"},
                  messages=[]) == "ok"
assert _c.messages.calls[-1]["tool_choice"] == {"type": "auto"} and "record_label" in _c.messages.calls[-1]["system"]
print("forced-tool fallback OK")

# "Couldn't find it" on the shutoff, an appliance or the filters, and "Not sure" for gas or electric (Dec 18 2026):
# the inspection can complete; the report and the office email say so; nothing goes to Rentvine for them.
from tools.makeready import report as _rep
_secs = CL.build({"bedrooms": 1})
_specs = {d["id"]: d for s_ in _secs for d in s_["data"]}
_u = {"filters_nf": True, "water_shutoff": {"v": "", "nf": True},
      "appl": {"water_heater": {"nf": True}, "hvac_in": {"model": "X1", "fuel": "Not sure"}}}
assert CL.data_missing(_specs["filters"], _u) == [] and CL.data_missing(_specs["water_shutoff"], _u) == []
assert CL.data_missing(_specs["water_heater"], _u) == [] and CL.data_missing(_specs["hvac_in"], _u) == []
_us = _rep.unit_summary({"sections": _secs, "unit": _u})
assert _us["filters_notfound"] and _us["water_shutoff_notfound"] and _us["filters"] == []
_wh = next(a for a in _us["appliances"] if a["id"] == "water_heater"); _hi = next(a for a in _us["appliances"] if a["id"] == "hvac_in")
assert _wh["notfound"] and _hi["fuel"] == "" and _hi["fuel_unsure"]
_body = _mr._filing_email({"address": "1 A St", "completedAt": "2026-12-19T03:00:00+00:00"}, _us, "x.pdf")
assert "Water shutoff: couldn't find it" in _body and "Water heater: couldn't find it" in _body and "fuel not sure" in _body
print("not-found checks OK")

# An address typed without the street type still finds its Rentvine unit, but only when exactly one matches.
from tools.inspections import newprop as _NP
_rows = [{"unit": {"unitID": 9, "address": "5401 Guida Drive", "address2": ""}, "property": {"propertyID": 162}},
         {"unit": {"unitID": 10, "address": "1010 Idlewood Drive", "address2": "Unit B"}, "property": {"propertyID": 5}},
         {"unit": {"unitID": 11, "address": "1010 Idlewood Drive", "address2": "Unit A"}, "property": {"propertyID": 5}}]
with _mock.patch.object(_NP.rv, "_get", return_value=_rows), _mock.patch.object(_NP.rv, "_items", side_effect=lambda x: x):
    assert _NP.unit_for({"address": "5401 Guida"})[1] == "9" and _NP.unit_for({"address": "1010 Idlewood B"})[1] == "10"
    assert _NP.unit_for({"address": "1010 Idlewood"}) == (None, None, None) and _NP.unit_for({"address": "5104 Guida"}) == (None, None, None)
print("address match OK")

# Finish screen address check against Rentvine
with _mock.patch.object(_NP.rv, "configured", return_value=True), \
        _mock.patch.object(_NP, "unit_for", side_effect=lambda q: ("162", "9", "5401 Guida Drive") if "5401" in q["address"] else (None, None, None)):
    assert c.get("/makeready/api/rvmatch?address=5401 Guida, Greensboro").get_json() == {"matched": True, "address": "5401 Guida Drive"}
    assert c.get("/makeready/api/rvmatch?address=5104 Guida").get_json()["matched"] is False
assert c.get("/makeready/api/rvmatch?address=").get_json() == {"matched": False}
print("rvmatch OK")

# write(): numbered ids in batches of 15, mapped back to item keys
class _Blk:
    type = "tool_use"
    def __init__(self, n): self.input = {"tasks": [{"id": str(k + 1), "task": "Fix item %d." % k} for k in range(n)]}
class _Msg:
    def __init__(self, n): self.content = [_Blk(n)]; self.stop_reason = "tool_use"
_items = [{"id": "k%d" % k, "room": "R", "label": "L", "standard": "S", "note": "N", "src": "x"} for k in range(20)]
with _mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), _mock.patch("anthropic.Anthropic"), \
        _mock.patch.object(_cm, "create", side_effect=[_Msg(15), _Msg(5)]) as _cr:
    _out = TK.write(_items)
assert _cr.call_count == 2 and _out["k0"] == "Fix item 0." and _out["k19"] == "Fix item 4." and len(_out) == 20
print("task batches OK")
