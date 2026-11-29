"""Reaching tenants from the inspection schedule: texts from the Quo "Maintenance & Inspections" line and
emails from info@. Every send is a staff click on the dashboard (never automatic), and is logged.

Quo: QUO_API_KEY (Quo > Settings > API), sent to the Quo public API (api.openphone.com, Quo's API host).
Line: QUO_MAINTENANCE_LINE, default PNm4wCbAJS = Maintenance & Inspections, (336) 810-1822.
When a lease has more than one tenant, they get one group text and one email thread.
Email: the hub's SMTP settings (tools/mailer.py), From INSPECTIONS_EMAIL_FROM (default info@).
"""
import os, re, json
import urllib.request, urllib.error
from .. import mailer
from . import store

QUO_KEY = os.getenv("QUO_API_KEY", "").strip()
QUO_LINE = os.getenv("QUO_MAINTENANCE_LINE", "PNm4wCbAJS").strip()
QUO_BASE = os.getenv("QUO_API_BASE", "https://api.openphone.com/v1").rstrip("/")
EMAIL_FROM = os.getenv("INSPECTIONS_EMAIL_FROM", "Doss & Spaulding Properties <info@dspropertiesnc.com>")


def quo_configured():
    return bool(QUO_KEY)


def email_configured():
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASS"))


def e164(phone):
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


def _quo_post(payload):
    req = urllib.request.Request(QUO_BASE + "/messages", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": QUO_KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode()[:300]
        except Exception:
            msg = ""
        raise RuntimeError("Quo answered %s: %s" % (e.code, msg))
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Quo: %s" % e.reason)


def send_text(phones, body, ref=""):
    """One group text to every number (a single text when there's one tenant)."""
    if not quo_configured():
        raise RuntimeError("Texting isn't connected yet (add QUO_API_KEY in Render).")
    to = [p for p in dict.fromkeys(e164(x) for x in phones) if p]
    if not to:
        raise RuntimeError("No valid phone numbers on this lease.")
    if not body.strip():
        raise RuntimeError("The message is empty.")
    _quo_post({"from": QUO_LINE, "to": to, "content": body.strip()})
    store.log("contact", "Texted %s from the Maintenance & Inspections line" % ", ".join(to), ref=ref,
              detail={"to": to, "body": body.strip()})
    return to


def send_email(emails, subject, body, ref=""):
    if not email_configured():
        raise RuntimeError("Email isn't set up on the hub (SMTP settings).")
    to = [e.strip() for e in dict.fromkeys(emails) if e and "@" in e]
    if not to:
        raise RuntimeError("No email addresses on this lease.")
    sender = mailer.send(to, subject.strip() or "Doss & Spaulding", body.strip(), from_addr=EMAIL_FROM)
    store.log("contact", "Emailed %s from %s: %s" % (", ".join(to), sender, subject.strip()), ref=ref,
              detail={"to": to, "subject": subject, "body": body.strip()})
    return to
