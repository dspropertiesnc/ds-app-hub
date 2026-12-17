"""Editable text and email templates for tenant messages (Inspection Schedule and Appointments).

Placeholders: {first_names} {address} {date} {time} {window_start} {window_end} {inspector} {minutes} {link}
{options} (time options only: the windows offered, e.g. "Tue, Dec 22, 9 AM to 12 PM; Wed, Dec 23, 1 PM to 4 PM")
Conditional blocks: [pets]...[/pets] shows only when the lease lists a pet (or an inspector noted one),
[no pets]...[/no pets] only when it doesn't. Key entry with pets needs staff to confirm the pets will be put away.

Emails: plain-text templates; the hub turns them into a formatted email (blank line = new paragraph,
"- " lines = bullets, a short line ending in ":" = bold heading) and adds the signature.
"""
import re, html, json
from . import store

PLACEHOLDERS = ["first_names", "address", "date", "time", "window_start", "window_end", "inspector", "minutes",
                "link", "options"]

DEFAULTS = {
    "walkthrough_email_subject": "Routine maintenance walkthrough at {address}",
    "walkthrough_email_body": """Hi {first_names},

It is time for your routine maintenance walkthrough at {address}. The purpose of this visit is to ensure the property remains in good condition, identify any potential maintenance issues, and address necessary repairs. Please reply with a few days and times over the next week that work for you.

Pet/Animal Owners:
If you have any pets, please make sure they are secured or put away in a safe area where they will not interfere with the inspection. This helps ensure the safety of your pets and our team, and allows us to complete the walkthrough efficiently.

What to Expect During the Walkthrough:
- We will inspect both the interior and exterior of the property, including all rooms, appliances, and systems.
- We will also take photos during the walkthrough to document the property's condition for our records. These photos are solely for internal use and will not be shared publicly.
- Please ensure that the property is clean and ready for the walkthrough.

Important Reminder:
As part of maintaining the property, it is your responsibility to change HVAC filters, at minimum, every 3 months to ensure optimal performance and air quality. Please verify that your HVAC filters have been replaced recently. If they are not changed prior to our visit, we will replace them during the walkthrough and bill the cost to your ledger.

Access to the Property:
[no pets]If your schedule does not allow you to be present during the walkthrough, please let us know in advance and we can bring a key to gain access to the property if necessary.[/no pets][pets]If your schedule does not allow you to be present during the walkthrough, please let us know in advance and we will find a time that works.[/pets]

If you have any questions or concerns regarding this walkthrough, feel free to reach out to us at info@dspropertiesnc.com or 336-810-1822. We appreciate your cooperation and understanding as we work together to keep your home in excellent condition.""",
    "walkthrough_text": "Hi {first_names}, this is Doss & Spaulding Properties. It's time for your routine maintenance "
                        "walkthrough at {address}. What days and times work for you over the next week? "
                        "[pets]Please plan to have your pets secured during the visit. [/pets]Please make sure your "
                        "HVAC filters have been changed in the last 3 months; if not, we'll replace them during the "
                        "visit and bill your ledger. [no pets]If you can't be home, we can bring a key. [/no pets]"
                        "Questions? 336-810-1822",
    "appt_booked_text": "Hi {first_names}, this is Doss & Spaulding Properties. Your routine maintenance walkthrough at "
                        "{address} is scheduled for {date} at {time} with {inspector}. It should take about {minutes} "
                        "minutes.[pets] Please have your pets secured during the visit.[/pets] Need a different time? "
                        "{link}",
    "appt_booked_key_text": "Hi {first_names}, this is Doss & Spaulding Properties. We'll be at {address} on {date} "
                            "between {window_start} and {window_end} for your routine maintenance walkthrough. If "
                            "you're not home, we'll let ourselves in with a key and lock up when we're done. "
                            "[pets]Please make sure your pets are put away or crated before we arrive. [/pets]"
                            "Questions or need a different day? {link}",
    "appt_moved_text": "Hi {first_names}, update from Doss & Spaulding Properties: your routine maintenance walkthrough "
                       "at {address} has moved to {date} at {time} with {inspector}. Need a different time? {link}",
    "appt_moved_key_text": "Hi {first_names}, update from Doss & Spaulding Properties: we'll now be at {address} on "
                           "{date} between {window_start} and {window_end} for your routine maintenance walkthrough. "
                           "If you're not home, we'll use a key and lock up when we're done. "
                           "[pets]Please have your pets put away or crated. [/pets]Questions? {link}",
    "appt_reminder_text": "Reminder from Doss & Spaulding Properties: your routine maintenance walkthrough at {address} "
                          "is tomorrow, {date} at {time}.[pets] Please have your pets secured.[/pets] Need a "
                          "different time? {link}",
    "appt_reminder_key_text": "Reminder from Doss & Spaulding Properties: we'll be at {address} tomorrow, {date}, "
                              "between {window_start} and {window_end} for your routine maintenance walkthrough. If "
                              "you're not home, we'll use a key and lock up when we're done.[pets] Please have your "
                              "pets put away or crated.[/pets] {link}",
    "offer_text": "Hi {first_names}, this is Doss & Spaulding Properties. It's time for your routine maintenance "
                  "walkthrough at {address}. Please pick the time window that works best for you here: {link} "
                  "Options: {options}. Windows fill up, so please pick soon. [pets]Please plan to have your pets "
                  "secured during the visit. [/pets]Please make sure your HVAC filters have been changed in the last "
                  "3 months; if not, we'll replace them during the visit and bill your ledger. Questions? 336-810-1822",
    "offer_reminder_text": "Reminder from Doss & Spaulding Properties: please pick a time for your routine maintenance "
                           "walkthrough at {address}: {link} If none of the times work, you can tell us on that page. "
                           "Questions? 336-810-1822",
    "appt_booked_window_text": "Thanks {first_names}! Your routine maintenance walkthrough at {address} is booked for "
                               "{date} between {window_start} and {window_end} with {inspector}.[pets] Please have your "
                               "pets secured during the visit.[/pets] Need a different time? {link}",
    "appt_moved_window_text": "Hi {first_names}, update from Doss & Spaulding Properties: your routine maintenance "
                              "walkthrough at {address} is now {date} between {window_start} and {window_end} with "
                              "{inspector}. Need a different time? {link}",
    "appt_reminder_window_text": "Reminder from Doss & Spaulding Properties: your routine maintenance walkthrough at "
                                 "{address} is tomorrow, {date}, between {window_start} and {window_end}.[pets] Please "
                                 "have your pets secured.[/pets] Need a different time? {link}",
    "appt_cancelled_text": "Hi {first_names}, Doss & Spaulding Properties here. Your routine maintenance walkthrough at "
                           "{address} on {date} at {time} has been cancelled. We'll reach out to set a new time.",
    "email_signature": """Best regards,

Doss & Spaulding Properties
336-810-1822 (Maintenance & Inspections)
info@dspropertiesnc.com
dspropertiesnc.com""",
}

LABELS = {
    "walkthrough_email_subject": "Walkthrough request: email subject",
    "walkthrough_email_body": "Walkthrough request: email",
    "walkthrough_text": "Walkthrough request: text",
    "appt_booked_text": "Appointment booked: text",
    "appt_booked_key_text": "Key entry booked: text",
    "appt_moved_text": "Appointment moved: text",
    "appt_moved_key_text": "Key entry moved: text",
    "appt_reminder_text": "Day-before reminder: text",
    "appt_reminder_key_text": "Day-before reminder, key entry: text",
    "offer_text": "Time options: text",
    "offer_reminder_text": "Time options reminder (1 day, no pick yet): text",
    "appt_booked_window_text": "Window booked (tenant picked it): text",
    "appt_moved_window_text": "Window moved: text",
    "appt_reminder_window_text": "Day-before reminder, window: text",
    "appt_cancelled_text": "Appointment cancelled: text",
    "email_signature": "Email signature (added to every email)",
}


def saved():
    try:
        d = json.loads(store.get("msg_templates") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def get(key):
    v = saved().get(key)
    return v if isinstance(v, str) and v.strip() else DEFAULTS[key]


def all_templates():
    return {k: get(k) for k in DEFAULTS}


def save(values, author=""):
    cur = saved()
    changed = []
    for k, v in (values or {}).items():
        if k not in DEFAULTS or not isinstance(v, str):
            continue
        v = v.replace("\r\n", "\n").strip()
        if not v or v == DEFAULTS[k].strip():
            if k in cur:
                cur.pop(k)
                changed.append(k)
        elif cur.get(k) != v:
            cur[k] = v
            changed.append(k)
    store.set("msg_templates", json.dumps(cur))
    if changed:
        store.log("templates", "Updated message templates: %s%s" % (
            ", ".join(LABELS.get(k, k) for k in changed), (" (" + author + ")") if author else ""))
    return all_templates()


_BLOCK = re.compile(r"\[(no pets|pets)\](.*?)\[/\1\]", re.S | re.I)


def render(text, ctx, pets=False):
    def block(m):
        want_pets = m.group(1).lower() == "pets"
        return m.group(2) if want_pets == bool(pets) else ""
    out = _BLOCK.sub(block, text)
    for k in PLACEHOLDERS:
        out = out.replace("{%s}" % k, str(ctx.get(k, "") or ""))
    out = re.sub(r"[ \t]{2,}", " ", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def first_names(tenants):
    first = [((t.get("name") or "").split() or [""])[0] for t in tenants if not t.get("cosigner")]
    first = [f for f in first if f]
    if not first:
        return "there"
    return first[0] if len(first) == 1 else ", ".join(first[:-1]) + " and " + first[-1]


def to_html(body, signature):
    """Plain-text template -> simple, readable HTML email."""
    def para(block):
        lines = [l.rstrip() for l in block.split("\n") if l.strip()]
        out, bullets = [], []

        def flush():
            if bullets:
                out.append("<ul style=\"margin:4px 0 12px 18px;padding:0\">" +
                           "".join("<li style=\"margin:0 0 4px\">%s</li>" % b for b in bullets) + "</ul>")
                bullets.clear()
        for l in lines:
            if l.lstrip().startswith(("- ", "• ")):
                bullets.append(html.escape(l.lstrip()[2:].strip()))
                continue
            flush()
            if l.endswith(":") and len(l) <= 60:
                out.append("<p style=\"margin:14px 0 4px\"><b>%s</b></p>" % html.escape(l))
            else:
                out.append("<p style=\"margin:0 0 12px\">%s</p>" % html.escape(l))
        flush()
        return "".join(out)
    body_html = "".join(para(b) for b in re.split(r"\n\s*\n", body.strip()))
    sig_lines = [html.escape(l) for l in signature.strip().split("\n")]
    sig = "<br>".join(sig_lines).replace("<br><br>", "<br><br>")
    return ("<div style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;color:#1a1a1a;"
            "max-width:640px\">%s<div style=\"margin-top:18px;padding-top:10px;border-top:1px solid #e6e0d6;"
            "color:#333\">%s</div></div>" % (body_html, sig))


def email_parts(body):
    """(plain text with signature, html with signature)."""
    sig = get("email_signature")
    return body.strip() + "\n\n" + sig.strip(), to_html(body, sig)
