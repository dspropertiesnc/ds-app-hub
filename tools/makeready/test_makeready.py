"""python -m tools.makeready.test_makeready"""
import io, json, os, tempfile
os.environ["MAKEREADY_DIR"] = tempfile.mkdtemp()
from PIL import Image
from app import app
from tools.makeready import checklist as CL, sow

# --- checklist: per-location items come from the setup answers ---
secs = CL.build({"bedrooms": 2, "bathrooms": 1, "levels": 2, "garage": True, "garage_doors": 2})
keys = [i["key"] for s in secs for i in s["items"]]
assert len(keys) == len(set(keys)), "item keys must be unique"
labels = [i["label"] for s in secs for i in s["items"]]
assert sum("Smoke detector on Level" in l for l in labels) == 2
assert sum("CO detector on Level" in l for l in labels) == 2
assert any("CO detector in the garage" in l for l in labels)
assert sum(l.startswith("2 working remotes for door") for l in labels) == 2
assert sum("Smoke detector in this bedroom" in l for l in labels) == 2
assert all(i["fix"] and i["trade"] in CL.TRADES for s in secs for i in s["items"])
assert not any(s["id"] == "garage" for s in CL.build({"garage": False}))
# paint rule follows the setup answer
assert any("corner to corner" in t and "No exact paint" in t for t, _ in CL.standard_lines({"paint_on_file": False}))
assert any(t.startswith("Touch up walls") for t, _ in CL.standard_lines({"paint_on_file": True}))
assert any("Flea" in t for t, _ in CL.standard_lines({"pets_prior": True}))
assert not any("Flea" in t for t, _ in CL.standard_lines({"pets_prior": False}))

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
state["marks"][blind["key"]] = {"s": "flag", "n": "bent slats", "q": 3, "pr": 2, "p": []}
state["marks"][seat["key"]] = {"s": "flag", "n": "cracked", "q": 1, "tc": True, "p": [photo()]}
c.post("/makeready/api/save", json={"state": state})
miss = c.post("/makeready/api/complete", json={"job": job}).get_json()["missing"]
assert [m["what"] for m in miss] == ["Needs a photo: " + blind["label"]], miss
state["marks"][blind["key"]]["p"] = [photo()]
state["custom"] = {secs[0]["id"]: [{"id": "x1", "task": "Replace cracked threshold", "trade": CL.HANDY, "q": 1, "p": [photo()]}]}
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
    assert j["tc"] == 1 and j["added"] == 2 and j["lines"] == 5, j
    d = c.get("/makeready/" + j["url"])
    assert d.status_code == 200 and len(d.data) > 5000

st = c.get("/makeready/api/load/" + job).get_json()["state"]
spec, n = sow.build_spec(st, os.path.join(os.environ["MAKEREADY_DIR"], job, "photos"), {}, by="room")
names = [s["name"] for s in spec["sections"]]
assert names[0].startswith("D&S Turn Standard") and names[-1].startswith("Added After Original Scope"), names
items = [i for s in spec["sections"] for ss in s["subsections"] for i in ss["items"]]
b = next(i for i in items if i["task"].startswith("Install new 2"))
assert "(Qty 3)" in b["task"] and b["priority"] == 2 and "Katie" in b["done"]
assert next(i for i in items if i["task"].startswith("Replace toilet seat"))["tc"]
assert c.get("/makeready/api/list").get_json()["inspections"][0]["completed"]

# reopen clears the stamp
c.post("/makeready/api/reopen", json={"job": job, "by": "John"})
assert not c.get("/makeready/api/load/" + job).get_json()["state"]["completedAt"]
print("ALL MAKEREADY TESTS PASS")
