"""python -m tools.punchlist.test_priority"""
from tools.punchlist import structuring as S

RAW = """Kitchen
replace cabinet hinge left of sink
*fix leak under kitchen sink
Bathroom
recaulk tub
replace toilet seat **
Outside
* trim bushes off siding
pressure wash porch"""

# 1) model kept + flagged one star, kept another without the flag, dropped the third entirely
model = {"sections": [
    {"name": "Interior", "subsections": [
        {"name": "Kitchen", "items": [{"task": "Replace the cabinet hinge to the left of the sink."},
                                      {"task": "Repair the leak under the kitchen sink.", "priority": True}]},
        {"name": "Bathrooms", "items": [{"task": "Recaulk the tub."}, {"task": "Replace the toilet seat."}]}]},
    {"name": "Exterior", "subsections": [
        {"name": "Structure & Exterior", "items": [{"task": "Pressure wash the porch."}]}]}]}
out = S.ensure_priority(model, RAW)
items = [(sec["name"], sub["name"], it) for sec in out["sections"] for sub in sec["subsections"] for it in sub["items"]]
pri = [(s, sub, it["task"]) for s, sub, it in items if it.get("priority")]
assert len(pri) == 3, pri
assert ("Interior", "Bathrooms", "Replace the toilet seat.") in pri
assert ("Exterior", "Starred Items", "Trim bushes off siding.") in pri          # dropped line added back
assert not any(it.get("priority") for s, sub, it in items if "hinge" in it["task"])
assert len(items) == 6

lv = {it["task"]: it["priority"] for s, sub, it in items if it.get("priority")}
assert lv == {"Repair the leak under the kitchen sink.": 1, "Replace the toilet seat.": 2, "Trim bushes off siding.": 1}, lv

# 2) no stars: untouched
assert S.ensure_priority({"sections": []}, "recaulk tub") == {"sections": []}

# 3) fallback parser (no API key) keeps and flags stars, strips the asterisk
fb = S._fallback(RAW)
fbi = [it for sec in fb["sections"] for sub in sec["subsections"] for it in sub["items"]]
assert sorted(it.get("priority", 0) for it in fbi) == [0, 0, 0, 1, 1, 2, 0, 0][:len(fbi)] or sorted(it.get("priority",0) for it in fbi).count(2) == 1
assert sum(1 for it in fbi if it.get("priority")) == 3
assert all("*" not in it["task"] for it in fbi)
print("PRIORITY TESTS PASS")
