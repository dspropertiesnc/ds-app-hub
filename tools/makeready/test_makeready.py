"""python -m tools.makeready.test_makeready"""
import io, json, os, tempfile
os.environ["MAKEREADY_DIR"] = tempfile.mkdtemp()
from PIL import Image
from app import app
from tools.makeready import checklist as CL, sow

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
r = c.post("/makeready/api/complete", json={"job": job, "by": "Katie"})
assert r.status_code == 200, r.get_json()
done_at = r.get_json()["completedAt"]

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
b = next(r for r in rows if r["task"].startswith("Install new 2"))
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
