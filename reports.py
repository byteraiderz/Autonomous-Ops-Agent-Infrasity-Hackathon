"""Read-only reporting, reconciliation, exports and printable action vouchers."""

import csv
import io
from collections import defaultdict
from decimal import Decimal
from html import escape

import db
from dates import display_timestamp, in_date_range, today
from executor import refund_amount

FINAL_STATUSES = ("SIMULATED", "EXECUTED", "REJECTED", "FAILED", "EXECUTING")


def report_data(path):
    with db.connect(path) as con:
        con.execute("BEGIN")
        tickets = db.rows(con, """
            SELECT t.id, t.status, t.created_at, d.route, d.details, a.staged, a.approved,
                   a.status AS approval_status, a.reviewer, a.note, a.reviewed_at
            FROM tickets t LEFT JOIN decisions d ON t.id = d.ticket_id
            LEFT JOIN approval_requests a ON t.id = a.ticket_id
            WHERE t.id NOT IN (SELECT ticket_id FROM demo_tickets WHERE archived = 1) ORDER BY t.created_at DESC
        """)
        active = "WHERE ticket_id NOT IN (SELECT ticket_id FROM demo_tickets WHERE archived = 1)"
        executions = db.rows(con, f"SELECT * FROM executions {active} ORDER BY created_at DESC")
        audit = db.rows(con, f"SELECT * FROM audit_log {active} ORDER BY id")
        events = db.rows(con, f"SELECT * FROM integration_events {active} ORDER BY id DESC")
        events += db.rows(con, "SELECT *, 'Test ping' AS ticket_id FROM integration_pings ORDER BY id DESC")
    return tickets, executions, audit, events


def currency_label(currency):
    return {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥",
            "CAD": "$", "AUD": "$"}.get(currency, "")


def _totals(tickets, status, field, currency):
    amounts = defaultdict(Decimal)
    for ticket in tickets:
        action = ticket[field]
        if ticket["approval_status"] == status and action and ticket["route"] == "REFUND":
            value, currency = refund_amount(action["payload"])
            if value is not None:
                amounts[currency] += Decimal(value)
    return [(code, value) for code, value in sorted(amounts.items())] or [(currency, Decimal(0))]


def analytics(tickets, currency):
    decisions = defaultdict(int, {route: 0 for route in ("REFUND", "REPLACEMENT", "ASK_INFO", "ESCALATE")})
    failures = defaultdict(int)
    for ticket in tickets:
        if ticket["route"]:
            decisions[ticket["route"]] += 1
        for check in (ticket["details"] or {}).get("checks", []):
            if not check["passed"]:
                failures[check["code"].replace("_", " ").title()] += 1
    values = [{"stage": label, "currency": code, "amount": float(value)}
              for label, status, field in (("Staged", "PENDING", "staged"), ("Approved", "APPROVED", "approved"))
              for code, value in _totals(tickets, status, field, currency)]
    return ([{"decision": key, "count": count} for key, count in decisions.items()], values,
            [{"reason": reason, "count": count} for reason, count in failures.items()])


def kpis(tickets, executions, events, currency="USD"):
    def value(status, field):
        return " / ".join(f"{code} {currency_label(code)}{amount:,.2f}"
                          for code, amount in _totals(tickets, status, field, currency))
    day = today()
    complete = in_date_range([e for e in executions if e["completed_at"]], day, day, "completed_at")
    rejected = in_date_range(
        [t for t in tickets if t["approval_status"] == "REJECTED"], day, day, "reviewed_at")
    return {
        "Pending approvals": sum(t["status"] == "PENDING_APPROVAL" for t in tickets),
        "Processed today (IST)": len(complete) + len(rejected),
        "Value staged": value("PENDING", "staged"),
        "Value approved": value("APPROVED", "approved"),
        "Policy escalations": sum(t["route"] == "ESCALATE" for t in tickets),
        "Failed integrations": sum(e["status"] == "FAILED" for e in events),
    }


def reconcile(tickets, executions, audit):
    execution_by_ticket = {execution["ticket_id"]: execution for execution in executions}
    audit_by_ticket = defaultdict(list)
    for row in audit:
        audit_by_ticket[row["ticket_id"]].append(row)
    issues = []
    for ticket in tickets:
        ticket_id = ticket["id"]
        rows = audit_by_ticket[ticket_id]

        def flag(code, detail):
            issues.append({"ticket_id": ticket_id, "finding": code, "detail": detail})

        for row in rows:
            if row["action"] == "DUPLICATE_BLOCKED":
                flag("DUPLICATE_BLOCKED", row["reason"])
        execution = execution_by_ticket.get(ticket_id)
        if ticket["approval_status"] != "APPROVED":
            if execution:
                flag("EXECUTION_WITHOUT_APPROVAL", "Execution has no matching approved request.")
            continue
        approved = ticket["approved"]
        if not approved or approved["route"] != ticket["route"]:
            flag("DECISION_MISMATCH", "The approval does not match the decision.")
            continue
        if not any(r["action"] in ("APPROVE", "EDIT_AND_APPROVE") and r["details"] == approved for r in rows):
            flag("APPROVAL_AUDIT_MISMATCH", "The approval has no matching audit record.")
        if not execution:
            flag("MISSING_EXECUTION", "Approval has no execution row.")
            continue
        if approved["route"] == "REFUND" and refund_amount(approved["payload"]) != refund_amount(execution["payload"]):
            flag("AMOUNT_MISMATCH", "Approved amount or currency differs from the recorded execution.")
        elif approved["payload"] != execution["payload"]:
            flag("PAYLOAD_MISMATCH", "Approved payload differs from the recorded execution.")
        if (approved["mode"], approved["idempotency_key"]) != (execution["mode"], execution["idempotency_key"]):
            flag("IDENTITY_MISMATCH", "Execution mode or idempotency key differs from approval.")
        if execution["status"] not in ("SIMULATED", "EXECUTED"):
            flag("EXECUTION_INCOMPLETE", f"Execution has status {execution['status']}.")
        if execution["status"] != "EXECUTING" and not any(
            r["action"] == execution["status"] and r["details"].get("payload") == execution["payload"]
            and r["details"].get("idempotency_key") == execution["idempotency_key"]
            and r["details"].get("mode") == execution["mode"]
            and r["details"].get("response") == execution["response"] for r in rows
        ):
            flag("EXECUTION_AUDIT_MISMATCH", "The recorded execution has no matching audit event.")
    return issues


def history(tickets, executions, start, end, statuses):
    by_ticket = {execution["ticket_id"]: execution for execution in executions}
    rows = []
    for ticket in tickets:
        if ticket["status"] not in statuses:
            continue
        execution = by_ticket.get(ticket["id"])
        action = ticket["approved"] or ticket["staged"]
        event_time = (execution and (execution["completed_at"] or execution["created_at"])) or (
            ticket["reviewed_at"] or ticket["created_at"])
        rows.append({
            "ticket_id": ticket["id"], "status": ticket["status"], "route": ticket["route"],
            "mode": action["mode"], "lock": "RESERVED" if execution else "UNCLAIMED",
            "idempotency_key": action["idempotency_key"], "created_at": event_time,
        })
    return in_date_range(rows, start, end)


def csv_export(rows, fields=None):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields or list(rows[0] if rows else {}))
    writer.writeheader()
    for row in rows:
        safe = {}
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                value = db.encode(value)
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
                value = "'" + value
            safe[key] = value
        writer.writerow(safe)
    return output.getvalue()


def voucher(ticket, execution):
    action = ticket["approved"] or ticket["staged"]
    amount, currency = refund_amount(action["payload"])
    fields = {
        "Ticket ID": ticket["id"], "Status": ticket["status"], "Decision": ticket["route"],
        "Order": ticket["details"]["extracted"]["order_id"], "Execution mode": action["mode"],
        "Reviewer": ticket["reviewer"] or "—",
        "Reviewed": display_timestamp(ticket["reviewed_at"]) if ticket["reviewed_at"] else "—",
        "Refund amount on record": f"{amount} {currency}" if amount else "—",
        "Idempotency key": action["idempotency_key"], "Reason": action["reason"],
        "Reviewer note": ticket["note"] or "—", "Customer reply draft": action["reply"] or "—",
        "Recorded outcome": db.encode(execution["response"]) if execution and execution["response"] else "—",
    }
    body = "".join(f"<dt>{escape(label)}</dt><dd>{escape(str(value))}</dd>" for label, value in fields.items())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Operations action voucher</title>
<style>
body {{font: 16px system-ui; color: #17243a; max-width: 740px; margin: 2rem auto; padding: 1rem;}}
dl {{display:grid; grid-template-columns: 12rem 1fr; gap: .6rem 1rem; border-top: 2px solid #17243a; padding-top: 1rem;}}
dt {{font-weight: 600;}} dd {{margin: 0; overflow-wrap: anywhere; white-space: pre-wrap;}}
@media print {{body {{margin:0;}}}}
</style></head><body><h1>Operations action voucher</h1><dl>{body}</dl></body></html>"""
