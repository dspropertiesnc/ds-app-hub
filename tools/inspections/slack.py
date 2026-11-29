"""Posts flagged inspection items to #maintenance.

Uses the "D&S Tools Hub" Slack app's bot token (SLACK_BOT_TOKEN, scopes chat:write + chat:write.public)
and the channel ID in SLACK_MAINTENANCE_CHANNEL (default: #maintenance, C0BJRTVQSH5). Every alert opens
with @channel so the whole team gets pinged (@everyone only works in #general).
"""
import os, json
import urllib.request, urllib.error

TOKEN = os.getenv("SLACK_BOT_TOKEN", "").strip()
CHANNEL = os.getenv("SLACK_MAINTENANCE_CHANNEL", "C0BJRTVQSH5").strip()

DOT = {"red": "\U0001F534", "orange": "\U0001F7E0", "flag": "\U0001F527", "comment": "\U0001F4AC"}


def configured():
    return bool(TOKEN and CHANNEL)


def _api(method, payload):
    req = urllib.request.Request("https://slack.com/api/" + method, data=json.dumps(payload).encode(),
                                 headers={"Authorization": "Bearer " + TOKEN,
                                          "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode())
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Slack: %s" % getattr(e, "reason", e))
    if not d.get("ok"):
        raise RuntimeError("Slack refused the message: %s" % d.get("error"))
    return d


def _esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_alert(insp, items):
    """Slack text (mrkdwn) for one inspection's flagged items, grouped by room."""
    when = insp.get("approved") or insp.get("completed") or ""
    head = "<!channel> *Inspection flags: %s*\n%s%s · %d item%s" % (
        _esc(insp.get("address")), _esc(insp.get("template")), (" · " + when) if when else "",
        len(items), "" if len(items) == 1 else "s")
    lines, room = [head], None
    for it in items:
        if it["room"] != room:
            room = it["room"]
            lines.append("\n*%s*" % _esc(room))
        rating = " (%s)" % it["rating"] if it["rating"] else ""
        line = "%s %s%s" % (DOT.get(it["color"], "•"), _esc(it["item"]), rating)
        if it["notes"]:
            line += ": _%s_" % _esc(it["notes"][:300])
        for f in it["flags"]:
            bits = [b for b in (f["note"], f["skill"], (f["responsibility"] or "").title()) if b]
            if bits:
                line += "\n      \U0001F527 %s" % _esc(" · ".join(bits)[:300])
        lines.append(line)
    if insp.get("url"):
        lines.append("\n<%s|Open the report in RentCheck>" % insp["url"])
    return "\n".join(lines)


def post_alert(insp, items):
    text = format_alert(insp, items)
    # Slack caps a message at 40k chars; very long reports get trimmed with a pointer to the report.
    if len(text) > 38000:
        text = text[:37500] + "\n… more items in the report."
    d = _api("chat.postMessage", {"channel": CHANNEL, "text": text, "unfurl_links": False, "mrkdwn": True})
    return d.get("ts", "")


def test_message():
    return _api("chat.postMessage", {"channel": CHANNEL, "text": "D&S Tools Hub is connected to #maintenance. "
                                     "Inspection flag alerts will post here."}).get("ts", "")
