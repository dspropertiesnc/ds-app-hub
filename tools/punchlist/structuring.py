"""Turns a raw checklist (typed text and/or photos of a checklist) into the
structured punchlist spec: grouped by Interior/Exterior -> room/trade
subsections, cleaned wording, clarifying notes, and 'completed' flags.
Uses the Anthropic API when ANTHROPIC_API_KEY is set; otherwise a simple parser
handles typed text (images require the API)."""
import os, json, datetime, base64, io
from .. import claude_model
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass


SYSTEM = """You organize property unit-turn punchlists for a property manager.
You receive a rough checklist as typed text and/or as photos of a written or
on-screen checklist. Read everything and return STRICT JSON only, matching:

{
  "sections": [
    {"name": "Interior", "subsections": [
        {"name": "<room or trade group>", "items": [
            {"task": "<clean, clear instruction>", "note": "<optional clarification, else omit>", "done": <true only if the text says it was already completed>, "priority": <2 if the line was marked **, 1 if marked *, else omit>}
        ]}
    ]},
    {"name": "Exterior", "subsections": [ ... ]}
  ]
}

RULES:
- Transcribe items from the photos of the checklist exactly, then clean them up.
- Split every item into Interior or Exterior based on where the work is.
- Within each section, group items into logical room/trade subsections, e.g. Interior:
  "Walls & Paint", "Doors", "Windows & Blinds", "Electrical & Fixtures", "Bathrooms",
  "Kitchen", "Flooring", "Cleanout & General"; Exterior: "Landscaping",
  "Debris & Item Removal", "Structure & Exterior". Only include subsections that have items.
- Rewrite shorthand into clear, complete task sentences a handyman can act on.
- PRESERVE all specific locations, counts, and measurements exactly. Never invent specifics.
- If something is cut off, ambiguous, or unreadable, keep it and add a "note" flagging it.
- Set "done": true ONLY when it clearly says it was already handled/completed.
- Asterisks mark priority repairs: one (*) = strongly suggested, two (**) = required. Keep
  every starred line as its own item, set "priority" to the number of asterisks (1 or 2), and remove the
  asterisks from the task text.
- Never drop, merge, or summarize away an item from the input, starred or not.
- Do not add tasks that are not in the input. Do not include a materials list.
- Output ONLY the JSON object, no prose, no code fences."""

def _img_block(path):
    from PIL import Image, ImageOps
    im=Image.open(path); im=ImageOps.exif_transpose(im); im.thumbnail((1500,1500))
    if im.mode in ("RGBA","P"): im=im.convert("RGB")
    buf=io.BytesIO(); im.save(buf,"JPEG",quality=80)
    data=base64.b64encode(buf.getvalue()).decode()
    return {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":data}}

import re

STOP = {"the","and","for","with","from","that","this","all","any","are","has","have","into","onto","out",
        "off","replace","repair","fix","install","new","clean","check","need","needs","please","unit"}

def _words(t):
    return {w for w in re.findall(r"[a-z0-9]+", (t or "").lower()) if len(w) >= 3 and w not in STOP}

def star_level(line):
    """0 = no star, 1 = *, 2 = ** (anywhere on the line)."""
    return 2 if "**" in (line or "") else (1 if "*" in (line or "") else 0)

def starred_lines(raw):
    """Lines the user marked with * or **. Returns (cleaned text, level) for each."""
    out = []
    for line in (raw or "").splitlines():
        lvl = star_level(line)
        if lvl:
            t = line.replace("*", " ").strip(" -\t•").strip()
            t = re.sub(r"\s{2,}", " ", t)
            if t:
                out.append((t, lvl))
    return out

def ensure_priority(data, raw):
    """Safety net: every starred line must appear as a priority item. Mark the best match; if the model
    dropped the line, add it back (flagged) so nothing the user emphasized goes missing."""
    stars = starred_lines(raw)
    if not stars:
        return data
    items = [(sec, sub, it) for sec in data.get("sections", []) for sub in sec.get("subsections", [])
             for it in sub.get("items", [])]
    claimed = set()
    for line, lvl in stars:
        lw = _words(line)
        best, score = None, 0.0
        for idx, (_, _, it) in enumerate(items):
            if idx in claimed:
                continue
            iw = _words(it.get("task", "") + " " + (it.get("note") or ""))
            sc = len(lw & iw) / max(1, len(lw)) if lw else (1.0 if line.lower() in it.get("task", "").lower() else 0)
            if sc > score:
                best, score = idx, sc
        if best is not None and score >= 0.34:
            claimed.add(best); items[best][2]["priority"] = lvl
            continue
        # no wording match: use a model-flagged priority item nobody has claimed yet, in order
        spare = [i for i, (_, _, it) in enumerate(items) if it.get("priority") and i not in claimed]
        if spare:
            claimed.add(spare[0]); items[spare[0]][2]["priority"] = lvl; continue
        _add_back(data, line, lvl)
    return data

EXT_KW = ("yard","lawn","weed","vine","mulch","pine","exterior","outside","crawlspace",
          "gutter","siding","brick","bush","shrub","tree","landscap","backyard","patio",
          "downspout","foundation","soffit","fascia","driveway","roof","porch","deck","fence","shed")

def _add_back(data, line, lvl=1):
    name = "Exterior" if any(k in line.lower() for k in EXT_KW) else "Interior"
    secs = data.setdefault("sections", [])
    sec = next((s for s in secs if s.get("name") == name), None)
    if sec is None:
        sec = {"name": name, "subsections": []}
        secs.insert(0 if name == "Interior" else len(secs), sec)
    sub = next((s for s in sec["subsections"] if s.get("name") == "Starred Items"), None)
    if sub is None:
        sub = {"name": "Starred Items", "items": []}
        sec["subsections"].insert(0, sub)
    task = line[0].upper() + line[1:]
    if task[-1] not in ".!?":
        task += "."
    sub["items"].append({"task": task, "priority": lvl})

def _fallback(raw):
    interior, exterior = [], []
    ext_kw = ("yard","lawn","weed","vine","mulch","pine","exterior","outside","crawlspace",
              "gutter","siding","brick","bush","shrub","tree","landscap","backyard","patio",
              "downspout","foundation","soffit","fascia","driveway")
    for line in (raw or "").splitlines():
        pri = star_level(line)
        t=re.sub(r"\s{2,}", " ", line.replace("*"," ")).strip(" -\t•")
        if not t: continue
        done = any(k in t.lower() for k in ("completed","done already","already done"))
        it={"task":t[0].upper()+t[1:]}
        if done: it["done"]=True
        if pri: it["priority"]=pri
        (exterior if any(k in t.lower() for k in ext_kw) else interior).append(it)
    secs=[]
    if interior: secs.append({"name":"Interior","subsections":[{"name":"General","items":interior}]})
    if exterior: secs.append({"name":"Exterior","subsections":[{"name":"General","items":exterior}]})
    if not secs: secs.append({"name":"Interior","subsections":[{"name":"General","items":[]}]})
    return {"sections":secs}

def structure_checklist(raw_text, image_paths=None):
    key=os.environ.get("ANTHROPIC_API_KEY")
    image_paths=image_paths or []
    if not key:
        return _fallback(raw_text), "fallback"
    try:
        import anthropic
        client=anthropic.Anthropic(api_key=key)
        content=[]
        for p in image_paths:
            try: content.append(_img_block(p))
            except Exception as e: print("img block failed",p,e)
        user_text=raw_text.strip() if raw_text else ""
        if image_paths and not user_text:
            user_text="Transcribe and organize the checklist shown in the image(s) above."
        elif image_paths:
            user_text="Typed notes:\n"+user_text+"\n\nAlso include everything from the checklist photo(s) above."
        content.append({"type":"text","text":user_text or "(no input)"})
        msg=claude_model.create(client,
            claude_model.configured("PUNCHLIST_MODEL"),
            max_tokens=4000, system=SYSTEM,
            messages=[{"role":"user","content":content}],
        )
        txt="".join(b.text for b in msg.content if getattr(b,"type","")=="text").strip()
        if txt.startswith("```"): txt=txt.strip("`").split("\n",1)[1].rsplit("```",1)[0]
        return ensure_priority(json.loads(txt), raw_text), "claude"
    except Exception as e:
        print("structuring error, using fallback:",e)
        return _fallback(raw_text), "fallback"

def make_spec(address, raw_text, interior_photos, exterior_photos, checklist_images=None):
    data,mode=structure_checklist(raw_text, checklist_images)
    by={s["name"]:s for s in data["sections"]}
    if interior_photos and "Interior" not in by:
        s={"name":"Interior","subsections":[]}; data["sections"].append(s); by["Interior"]=s
    if exterior_photos and "Exterior" not in by:
        s={"name":"Exterior","subsections":[]}; data["sections"].append(s); by["Exterior"]=s
    if "Interior" in by: by["Interior"]["photos"]=interior_photos
    if "Exterior" in by: by["Exterior"]["photos"]=exterior_photos
    today=datetime.date.today().strftime("%m-%d-%Y")
    spec={"title":f"{address} — Unit Turn Punchlist",
          "subtitle":f"Doss & Spaulding Properties  |  {today}",
          "sections":data["sections"]}
    return spec,mode
