"""Deterministic routing checks for actions extracted from ticket data."""

from decimal import Decimal

from dates import days_since_purchase
from db import duplicate_refund


def evaluate(extracted, settings, con, ticket_id):
    intent = extracted["issue_category"]
    checks = []

    def check(code, passed, detail):
        checks.append({"code": code, "passed": bool(passed), "detail": detail})
        return passed

    if intent not in ("REFUND", "REPLACEMENT"):
        check("CLEAR_INTENT", intent != "UNKNOWN", "A clear customer request is needed for automation.")
        return {"route": intent, "checks": checks, "extracted": extracted}

    missing = [name for name in ("order_id", "serial_number") if not extracted[name]]
    required = check("REQUIRED_IDS", not missing, ", ".join(missing) if missing else "Order and serial present.")
    status = extracted["amount_status"]
    valid_amount = check("AMOUNT_VALID", status == "VALID" or (intent == "REPLACEMENT" and status == "MISSING"),
                         f"Requested amount status: {status}. Replacement may omit an amount.")
    currency_ok = check("POLICY_CURRENCY", status != "VALID" or extracted["currency"] == settings.currency,
                        f"The automatic threshold is denominated in {settings.currency}.")
    threshold = check("AMOUNT_THRESHOLD", status != "VALID" or
                      Decimal(extracted["amount"]) <= settings.threshold,
                      f"At or under {settings.threshold} {settings.currency} when an amount applies.")
    age = days_since_purchase(extracted["purchase_date"]) if extracted["purchase_date"] else None
    date_present = check("PURCHASE_DATE", age is not None, "A valid purchase date is required.")
    within_window = check("RETURN_WINDOW", age is None or 0 <= age <= settings.return_days,
                          f"Purchase age: {age if age is not None else 'unavailable'} days. Window: {settings.return_days} days.")
    duplicate = intent == "REFUND" and extracted["order_id"] and duplicate_refund(con, extracted["order_id"], ticket_id)
    check("DUPLICATE_REFUND", not duplicate, "An existing refund reserves this order." if duplicate
          else "No conflicting refund reservation found.")
    confidence = check("CONFIDENCE", extracted["confidence"] != "LOW", "Low-confidence requests require manual review.")
    if duplicate or not (currency_ok and threshold and within_window and confidence):
        route = "ESCALATE"
    elif not (required and valid_amount and date_present):
        route = "ASK_INFO"
    else:
        route = intent
    return {"route": route, "checks": checks, "extracted": extracted}
