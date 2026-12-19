"""Task wording for flagged checklist items (John, Dec 18 2026).

Every checklist item carries a generic repair line (`fix`) that covers all the ways it can fail, e.g. the vent hood's
"Repair vent hood/microwave; replace grease filter." When the inspector's note says what is actually wrong
("Add 2 range hood light bulbs that are currently missing"), Claude rewrites the line to that repair only
("Install 2 missing range hood light bulbs."). Items with no note keep the generic line.

Stored in state["tasks"][line_id]:
  {"task", "src"}                    written by Claude; "src" fingerprints the label/fix/note it was written from,
                                     so a changed note gets a fresh line and an unchanged one is never re-sent.
  {"task", "edited": True, by, at}   typed by a person on the Follow-up screen; always wins, never overwritten.
Without an API key, or if Claude fails, the generic line is used: nothing waits on this.
"""
import hashlib, logging, os

log = logging.getLogger(__name__)

TOOL = {
    "name": "record_tasks",
    "description": "Record one contractor task line per flagged item.",
    "input_schema": {"type": "object", "properties": {"tasks": {"type": "array", "items": {
        "type": "object", "properties": {"id": {"type": "string"}, "task": {"type": "string"}},
        "required": ["id", "task"]}}}, "required": ["tasks"]},
}

PROMPT = """You write the task lines on a make-ready Scope of Work for a residential rental. A contractor prices and does exactly what each line says.

For each flagged item you get: what was checked (label), the standard repair line (standard), and the inspector's note (note). Write the one task line for that item:
- Say the specific repair the note describes, and only that. Drop parts of the standard line the note doesn't support (if the note says the hood light bulbs are missing, don't mention the grease filter).
- Keep counts, locations and details from the note (which window, which side, how many).
- If the note describes the problem but not the fix, write the normal fix for that problem.
- If the note adds nothing about what's wrong (e.g. "see photo", "bad"), return the standard line unchanged.
- One short imperative sentence ending with a period, under 140 characters. Plain trade wording. No em dashes. Use digits for numbers. Don't mention the inspector, the tenant or the note.

Items:
"""


SIG_V = "2"     # bump to rewrite every stored line (v2, Dec 18 2026: v1 lost most lines to a cut-off reply)


def sig(label, fix, note):
    return hashlib.sha1(("%s\n%s\n%s\n%s" % (SIG_V, label, fix, note)).encode()).hexdigest()[:16]


def wanted(state):
    """Flagged checklist items with a note whose wording isn't written yet (or is out of date)."""
    from . import sow
    marks = state.get("marks") or {}
    have = state.get("tasks") or {}
    out = []
    fixes = sow.current_fixes(state)
    for sec in state.get("sections") or []:
        for it in sec.get("items", []):
            it = sow.with_current_fix(it, fixes)
            m = marks.get(it["key"]) or {}
            note = (m.get("n") or "").strip()
            if m.get("s") != "flag" or not note or sow.covered(it, marks):
                continue
            fix = it.get("fix") or it["label"]
            cur = have.get(it["key"]) or {}
            if cur.get("edited") or cur.get("src") == sig(it["label"], fix, note):
                continue
            out.append({"id": it["key"], "label": it["label"], "standard": fix, "note": note,
                        "room": sec.get("name") or "", "src": sig(it["label"], fix, note)})
    return out


BATCH = 15


def write(items):
    """-> {id: task}. Raises on failure; callers fall back to the standard line. Sent in small batches with short
    numbered ids: a 50-item inspection in one call ran past the reply limit and lost every line."""
    import anthropic
    from .. import claude_model
    if not items:
        return {}
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("no ANTHROPIC_API_KEY")
    client = anthropic.Anthropic()
    out = {}
    for start in range(0, len(items), BATCH):
        chunk = items[start:start + BATCH]
        text = PROMPT + "\n".join('- id: %d | room: %s | label: %s | standard: %s | note: %s'
                                  % (n + 1, i["room"], i["label"], i["standard"], i["note"]) for n, i in enumerate(chunk))
        msg = claude_model.create(client, claude_model.configured("MAKEREADY_TASK_MODEL"), max_tokens=4000,
                                  tools=[TOOL], tool_choice={"type": "tool", "name": "record_tasks"},
                                  messages=[{"role": "user", "content": text}])
        got = 0
        for b in msg.content:
            if getattr(b, "type", "") == "tool_use":
                for t in (b.input or {}).get("tasks") or []:
                    task = " ".join(str(t.get("task") or "").replace("\u2014", ", ").split())
                    try:
                        n = int(str(t.get("id")).strip()) - 1
                    except ValueError:
                        continue
                    if 0 <= n < len(chunk) and task:
                        out[chunk[n]["id"]] = task[:240]
                        got += 1
        print("[makeready] task wording: %d of %d lines written (stop: %s)" % (got, len(chunk), getattr(msg, "stop_reason", "")))
    if not out:
        raise RuntimeError("no task lines returned")
    return out


def refresh(state):
    """Fill state["tasks"] for items that need wording. Returns {id: entry} to merge (may be empty)."""
    items = wanted(state)
    if not items:
        return {}
    try:
        got = write(items)
    except Exception as e:  # the standard lines are used instead
        log.warning("make-ready task wording failed: %s", e)
        print("[makeready] task wording failed: %s" % e)
        return {}
    # Only lines Claude actually wrote are stored; a skipped one is asked again next time the scope or report opens.
    return {i["id"]: {"task": got[i["id"]], "src": i["src"]} for i in items if i["id"] in got}


def for_line(state, it, note):
    """The task text to print for a flagged checklist item, or None for the standard line."""
    cur = (state.get("tasks") or {}).get(it["key"]) or {}
    if cur.get("edited"):
        return cur.get("task") or None
    if note and cur.get("src") == sig(it["label"], it.get("fix") or it["label"], note):
        return cur.get("task") or None
    return None
