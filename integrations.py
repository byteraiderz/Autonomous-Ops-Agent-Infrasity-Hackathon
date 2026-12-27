"""Opt-in HTTPS delivery with credential-free outcomes."""

from urllib.parse import urlsplit

import requests

import db
import email_reader
from executor import REFUND_REPLY, REJECTION_REPLY

SKIPPED = ("SKIPPED_UNCONFIGURED", "Integration credentials are incomplete.", None)

def _post(url, payload, headers=None, validation_hint="Check the connector's configuration and permissions."):
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=(4, 8), allow_redirects=False)
    except (requests.RequestException, ValueError):
        return "FAILED", "Could not reach the configured integration.", None
    code = response.status_code
    if 200 <= code < 300:
        return "SENT", f"HTTP {code}", code
    return "FAILED", f"HTTP {code}. {validation_hint}", code


def slack(settings, message):
    if not settings.slack_url:
        return SKIPPED
    try:
        url = urlsplit(settings.slack_url)
        if (url.scheme != "https" or url.hostname not in ("hooks.slack.com", "hooks.slack-gov.com")
                or url.port not in (None, 443) or url.username or url.password or url.query or url.fragment
                or not url.path.startswith("/services/")):
            return "FAILED", "Use a Slack Incoming Webhook HTTPS URL.", None
    except ValueError:
        return "FAILED", "Use a Slack Incoming Webhook HTTPS URL.", None
    return _post(settings.slack_url, {"text": message, "blocks": [
        {"type": "header", "text": {"type": "plain_text", "text": "Operations Command Center"}},
        {"type": "section", "text": {"type": "plain_text", "text": message}},
    ]})


def notion(settings, message):
    if not (settings.notion_token and settings.notion_database):
        return SKIPPED
    return _post("https://api.notion.com/v1/pages", {
        "parent": {"database_id": settings.notion_database},
        "properties": {settings.notion_title_property: {"title": [{"text": {"content": message}}]}},
    }, {"Authorization": f"Bearer {settings.notion_token}", "Notion-Version": "2022-06-28"},
       "Share a single-source database with the integration and match NOTION_TITLE_PROPERTY to its title column.")


def resend(settings, ticket, outcome):
    return _deliver_reply(settings, ticket, outcome, smtp=False)


def _deliver_reply(settings, ticket, outcome, smtp):
    if not smtp and not (settings.resend_key and settings.resend_from):
        return SKIPPED
    fields = ticket["details"]["extracted"]
    address = fields["customer_email"]
    if not address or address.lower().endswith(".test"):
        return "FAILED", "A deliverable customer email address is required.", None
    approved = ticket["approved"] or {}
    if outcome == "REJECTED":
        message = REJECTION_REPLY
    elif ticket["route"] == "ASK_INFO":
        message = approved.get("reply") or "Please provide the missing details so we can review your request."
    else:
        message = approved.get("reply") or REFUND_REPLY
    if smtp:
        sent = email_reader.send_smtp_reply(settings, address, message)
        return ("SENT" if sent else "FAILED", "SMTP reply sent." if sent else "SMTP delivery failed.", None)
    return _post("https://api.resend.com/emails", {
        "from": settings.resend_from, "to": [address], "subject": "Update on your support request", "text": message,
    }, {"Authorization": f"Bearer {settings.resend_key}", "Idempotency-Key": f"ticket/{ticket['id']}/{outcome}"},
       "Check the sending key, verified sender domain, and recipient address.")


def _record(settings, ticket_id, name, send):
    if db.reserve_integration(settings.db_path, ticket_id, name):
        db.finish_integration(settings.db_path, ticket_id, name, *send())


def escalation(settings, ticket_id):
    _record(settings, ticket_id, "Slack escalation",
            lambda: slack(settings, f"High-value request escalated for human review · {ticket_id}"))


def export(settings, ticket_id, outcome):
    with db.connect(settings.db_path) as con:
        ticket = db.ticket_detail(con, ticket_id)
        executions = db.rows(con, "SELECT mode, response FROM executions WHERE ticket_id = ?", (ticket_id,))
    message = f"Ticket {ticket_id} · {ticket['route']} · {outcome}"
    _record(settings, ticket_id, "Slack", lambda: slack(settings, message))
    _record(settings, ticket_id, "Notion", lambda: notion(settings, message))
    if outcome == "REJECTED" or (outcome in ("SIMULATED", "EXECUTED") and ticket["route"] in ("REFUND", "ASK_INFO")):
        _record(settings, ticket_id, "Resend", lambda: resend(settings, ticket, outcome))
        if (settings.smtp_fallback and settings.email_enabled and settings.gmail_address and settings.gmail_password
                and not (settings.resend_key and settings.resend_from)):
            _record(settings, ticket_id, "Gmail SMTP", lambda: _deliver_reply(settings, ticket, outcome, smtp=True))
    if executions:
        execution = executions[0]
        provider = {"PAYPAL_SANDBOX": "PayPal", "SWYTCHCODE_SANDBOX": "SwytchCode",
                    "WEBHOOK_SANDBOX": "Webhook"}.get(execution["mode"])
        if provider and ticket["approved"]["target"]:
            code = (execution["response"] or {}).get("http_status")
            _record(settings, ticket_id, provider, lambda: (
                "SENT" if outcome == "EXECUTED" else "FAILED", f"Sandbox execution {outcome.lower()}.", code,
            ))


def ping(settings, name):
    send = {"Slack": slack, "Notion": notion}[name]
    result = send(settings, "Test ping from Operations Command Center.")
    db.record_ping(settings.db_path, name, *result)
    return result

