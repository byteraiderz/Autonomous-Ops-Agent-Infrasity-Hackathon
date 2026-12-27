"""Stage actions, claim an idempotency lock and dispatch approved sandbox requests."""

import re
from hashlib import sha256
from urllib.parse import urlsplit

import requests

import db
from dates import now_iso
from intake import clean, money
from policy import evaluate

PAYPAL_ORIGIN = "https://api-m.sandbox.paypal.com"

REJECTION_REPLY = "We reviewed your request and could not approve it. Please contact support if you have questions."
REFUND_REPLY = "Your refund request was approved for processing."

ACTIONS = ("APPROVE", "EDIT_AND_APPROVE", "REJECT")


def capture_refund(amount, currency, reason):
    return {"amount": {"value": amount, "currency_code": currency}, "note_to_payer": reason[:255]}


def stage(ticket_id, decision, settings, reason=None, reply=""):
    fields = decision["extracted"]
    route = decision["route"]
    reason = clean(reason, 350) or fields["summary"] or "Customer support review"
    if route == "ASK_INFO" and not reply:
        failed = [c["detail"] for c in decision["checks"] if not c["passed"]]
        reply = "Please provide the missing details for your request.\n" + "\n".join(failed)
    if route == "REFUND" and not reply:
        reply = REFUND_REPLY
    target = ""
    payload = {"action": route}
    order_id = fields["order_id"]
    capture_id = fields["capture_id"] or (settings.paypal_capture_id if settings.mode == "PAYPAL_SANDBOX" else "")
    if route == "REFUND":
        body = capture_refund(fields["amount"], fields["currency"], reason)
        if settings.mode == "PAYPAL_SANDBOX":
            target = sandbox_target(PAYPAL_ORIGIN, f"/v2/payments/captures/{capture_id}/refund")
            payload = body
        elif settings.mode == "SWYTCHCODE_SANDBOX":
            target = sandbox_target(settings.swytch_origin, f"/v2/payments/captures/{capture_id}/refund")
            payload = body
        else:
            payload = {"action": "REFUND", "order_id": order_id, "capture_id": capture_id, "refund": body}
    elif route == "REPLACEMENT":
        payload = {"action": "REPLACEMENT", "order_id": order_id, "serial_number": fields["serial_number"]}
    if route in ("REFUND", "REPLACEMENT") and settings.mode == "WEBHOOK_SANDBOX":
        target = sandbox_target(settings.webhook_origin, "/v1/ops/actions")
    key_input = f"refund:{order_id}" if route == "REFUND" else f"action:{ticket_id}"
    return {
        "route": route, "mode": settings.mode, "target": target, "payload": payload,
        "idempotency_key": sha256(key_input.encode()).hexdigest()[:38],
        "reason": reason, "reply": reply, "capture_id": capture_id,
    }


def refund_amount(payload):
    amount = payload.get("refund", payload).get("amount", {})
    return amount.get("value"), amount.get("currency_code")


def trusted_origin(value):
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.port not in (None, 443) or parts.path not in ("", "/")
            or parts.query or parts.fragment or not re.fullmatch(r"[a-z0-9.-]+", parts.hostname)
            or (parts.hostname == "paypal.com" or parts.hostname.endswith(".paypal.com"))
            and parts.hostname != "api-m.sandbox.paypal.com"):
        raise ValueError("Configure an HTTPS sandbox origin without path, query or credentials.")
    return parts.hostname


def sandbox_target(origin, path):
    try:
        trusted_origin(origin)
    except ValueError:
        return ""
    return origin.rstrip("/") + path


def sandbox_token(action, settings):
    mode = action["mode"]
    if mode != settings.mode:
        raise ValueError("Execution mode changed since staging. Restore it or reject this request.")
    if mode == "SIMULATED" or action["route"] not in ("REFUND", "REPLACEMENT"):
        return None
    if mode == "PAYPAL_SANDBOX":
        capture_id = action["capture_id"]
        if action["route"] != "REFUND" or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", capture_id):
            raise ValueError("PayPal sandbox requires a valid capture ID for a refund.")
        if not settings.paypal_id or not settings.paypal_secret:
            raise ValueError("Configure the PayPal sandbox client ID and secret.")
        if action["target"] != f"{PAYPAL_ORIGIN}/v2/payments/captures/{capture_id}/refund":
            raise ValueError("The staged PayPal sandbox destination is invalid.")
        return None
    if mode == "WEBHOOK_SANDBOX":
        origin, token = settings.webhook_origin, settings.webhook_token
        path = "/v1/ops/actions"
    else:
        origin, token = settings.swytch_origin, settings.swytch_token
        capture_id = action["capture_id"]
        if action["route"] != "REFUND" or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", capture_id):
            raise ValueError("This sandbox route only accepts capture refunds with a sandbox capture ID.")
        path = f"/v2/payments/captures/{capture_id}/refund"
    if not origin or not token:
        raise ValueError("Configure the selected sandbox origin and its matching token.")
    host = trusted_origin(origin)
    other_origin = settings.swytch_origin if mode == "WEBHOOK_SANDBOX" else settings.webhook_origin
    try:
        other_host = trusted_origin(other_origin)
    except ValueError:
        other_host = None
    if host == other_host:
        raise ValueError("Configure a separate host for each sandbox mode.")
    if mode == "WEBHOOK_SANDBOX" and host.endswith(".paypal.com"):
        raise ValueError("Webhook mode requires a dedicated sandbox webhook host.")
    if action["target"] != origin.rstrip("/") + path:
        raise ValueError("Sandbox origin changed since staging. Restore it or reject this request.")
    return token


def review_candidate(con, record, review, settings):
    action = review["action"]
    if action not in ACTIONS or not review["reviewer"]:
        raise ValueError("Select a reviewer action and provide a reviewer name.")
    if action == "REJECT":
        if not review["note"]:
            raise ValueError("A reviewer note is required to reject a ticket.")
        return None

    staged = record["staged"]
    if staged["mode"] != settings.mode:
        raise ValueError("Execution mode changed since staging. Restore it or reject this request.")
    route = staged["route"]
    extracted = dict(record["details"]["extracted"])
    if route == "REFUND" and action == "EDIT_AND_APPROVE" and "amount" in review:
        extracted["amount"], extracted["currency"], extracted["amount_status"] = money(
            review["amount"], extracted["currency"], settings.currency,
        )
    if route in ("REFUND", "REPLACEMENT"):
        checks = evaluate(extracted, settings, con, record["id"])
        if checks["route"] != route:
            raise ValueError("Policy blocked this approval. " + " ".join(
                c["detail"] for c in checks["checks"] if not c["passed"]
            ))
    if action == "APPROVE":
        expected = stage(record["id"], record["details"], settings, staged["reason"], staged["reply"])
        if expected["payload"] != staged["payload"] or expected["idempotency_key"] != staged["idempotency_key"]:
            raise ValueError("The staged execution no longer matches the validated decision.")
        candidate = staged
    else:
        candidate = stage(record["id"], record["details"] | {"extracted": extracted}, settings,
                          review.get("reason", staged["reason"]), review.get("reply", staged["reply"]))
        if candidate["target"] != staged["target"]:
            raise ValueError("Sandbox origin changed since staging. Restore it or reject this request.")
    sandbox_token(candidate, settings)
    return candidate


def claim(settings, ticket_id, review):
    with db.connect(settings.db_path, write=True) as con:
        record = db.ticket_detail(con, ticket_id)
        if record["status"] != "PENDING_APPROVAL":
            db.audit(con, ticket_id, review["reviewer"], "DUPLICATE_BLOCKED", record["status"],
                     record["status"], "This review has already been handled.")
            return None, record["status"]
        try:
            approved = review_candidate(con, record, review, settings)
        except ValueError as error:
            db.record_review(con, ticket_id, "BLOCKED", review["reviewer"], str(error))
            db.transition(con, ticket_id, "policy", "REVIEW_BLOCKED", "FAILED", str(error))
            return None, "FAILED"
        if approved is None:
            db.record_review(con, ticket_id, "REJECTED", review["reviewer"], review["note"])
            db.transition(con, ticket_id, review["reviewer"], "REJECTED", "REJECTED", review["note"],
                          {"reply": REJECTION_REPLY})
            return None, "REJECTED"
        if approved["mode"] in ("PAYPAL_SANDBOX", "SWYTCHCODE_SANDBOX") and approved["route"] == "REFUND":
            prior_capture = con.execute(
                """SELECT 1 FROM approval_requests WHERE status = 'APPROVED'
                   AND json_extract(approved, '$.mode') IN ('PAYPAL_SANDBOX', 'SWYTCHCODE_SANDBOX')
                   AND json_extract(approved, '$.capture_id') = ? LIMIT 1""", (approved["capture_id"],),
            ).fetchone()
            if prior_capture:
                db.record_review(con, ticket_id, "BLOCKED", review["reviewer"], "Capture already reserved")
                db.transition(con, ticket_id, review["reviewer"], "DUPLICATE_BLOCKED", "FAILED",
                              "A refund already reserved this sandbox capture.")
                return None, "FAILED"
        reservation = con.execute(
            """INSERT INTO executions (ticket_id, idempotency_key, mode, status, payload, created_at)
               VALUES (?, ?, ?, 'EXECUTING', ?, ?) ON CONFLICT DO NOTHING""",
            (ticket_id, approved["idempotency_key"], approved["mode"], db.encode(approved["payload"]), now_iso()),
        )
        if not reservation.rowcount:
            db.record_review(con, ticket_id, "BLOCKED", review["reviewer"], "Duplicate idempotency key")
            db.transition(con, ticket_id, review["reviewer"], "DUPLICATE_BLOCKED", "FAILED",
                          "Execution key is already reserved.", {"idempotency_key": approved["idempotency_key"]})
            return None, "FAILED"
        db.record_review(con, ticket_id, "APPROVED", review["reviewer"], review["note"], approved)
        db.transition(con, ticket_id, review["reviewer"], review["action"], "EXECUTING",
                      review["note"] or approved["reason"], approved)
        return approved, "EXECUTING"


def _dispatch(action, settings):
    token = sandbox_token(action, settings)
    if action["mode"] == "PAYPAL_SANDBOX" and action["route"] == "REFUND":
        try:
            response = requests.post(f"{PAYPAL_ORIGIN}/v1/oauth2/token",
                                     auth=(settings.paypal_id, settings.paypal_secret),
                                     data={"grant_type": "client_credentials"},
                                     timeout=(4, 12), allow_redirects=False)
            if not 200 <= response.status_code < 300:
                return "FAILED", {"http_status": response.status_code, "step": "PayPal OAuth"}
            token = response.json().get("access_token")
            if not isinstance(token, str) or not token:
                return "FAILED", {"http_status": response.status_code, "step": "PayPal OAuth token missing"}
        except (requests.RequestException, ValueError, AttributeError):
            return "FAILED", {"error": "PayPal sandbox authentication failed."}
    if token is None:
        return "SIMULATED", {"status": "simulated", "action": action["route"],
                             "idempotency_key": action["idempotency_key"]}
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": action["idempotency_key"]}
    if action["route"] == "REFUND":
        headers["PayPal-Request-Id"] = action["idempotency_key"]
    try:
        response = requests.post(action["target"], json=action["payload"], headers=headers,
                                 timeout=(4, 12), allow_redirects=False)
    except requests.RequestException:
        return "FAILED", {"error": "Sandbox delivery failed or timed out. Verify provider state before retrying."}
    if not 200 <= response.status_code < 300:
        return "FAILED", {"http_status": response.status_code}
    return "EXECUTED", {"http_status": response.status_code}


def execute(settings, ticket_id, review):
    action, status = claim(settings, ticket_id, review)
    if action is None:
        return status
    try:
        status, response = _dispatch(action, settings)
    except ValueError:
        status, response = "FAILED", {"error": "Sandbox configuration no longer matches the approved request."}
    with db.connect(settings.db_path, write=True) as con:
        con.execute("UPDATE executions SET status = ?, response = ?, completed_at = ? WHERE ticket_id = ?",
                    (status, db.encode(response), now_iso(), ticket_id))
        db.transition(con, ticket_id, "executor", status, status, "Execution outcome recorded",
                      {"response": response, "payload": action["payload"], "mode": action["mode"],
                       "idempotency_key": action["idempotency_key"]})
    return status
