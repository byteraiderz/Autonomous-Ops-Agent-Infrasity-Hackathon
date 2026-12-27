from dataclasses import replace
from pathlib import Path
import sqlite3

import pytest

import db
import executor
import reports
from agent import open_graph, review_ticket, submit, thread
from config import Settings, get_settings
from intake import demo_tickets


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "test.db")


def seed(settings, scenario="Valid refund"):
    return submit(settings, demo_tickets(scenario, settings)[0])


def no_network(*args, **kwargs):
    pytest.fail("Unexpected outbound request")


@pytest.mark.parametrize(("scenario", "route", "check"), (
    ("Missing serial number", "ASK_INFO", "REQUIRED_IDS"),
    ("Malformed amount", "ASK_INFO", "AMOUNT_VALID"),
    ("High-value refund", "ESCALATE", "AMOUNT_THRESHOLD"),
    ("Expired return window", "ESCALATE", "RETURN_WINDOW"),
    ("Damaged-item replacement", "REPLACEMENT", None),
    ("Ambiguous complaint", "UNKNOWN", "CLEAR_INTENT"),
))
def test_seed_policy(settings, scenario, route, check):
    ticket = seed(settings, scenario)
    with db.connect(settings.db_path) as con:
        record = db.ticket_detail(con, ticket)
    assert record["route"] == route
    if check:
        assert any(c["code"] == check and not c["passed"] for c in record["details"]["checks"])
        assert "refund" not in record["staged"]["payload"]


@pytest.mark.parametrize("amount", ["", "-1", "0", "1,23", "NaN", "USD 90 EUR", "89.005"])
def test_invalid_amount(settings, amount):
    raw = demo_tickets("Valid refund", settings)[0] | {"amount": amount}
    ticket = submit(settings, raw)
    with db.connect(settings.db_path) as con:
        record = db.ticket_detail(con, ticket)
    assert record["route"] == "ASK_INFO"
    assert record["details"]["extracted"]["amount"] is None
    assert record["staged"]["payload"] == {"action": "ASK_INFO"}


def test_pause_and_offline_approval(monkeypatch, tmp_path):
    for key in ("OPENAI_API_KEY", "SLACK_WEBHOOK_URL", "NOTION_TOKEN", "NOTION_DATABASE_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPS_AGENT_LOAD_DOTENV", "false")
    monkeypatch.setenv("OPS_AGENT_DB_PATH", str(tmp_path / "offline.db"))
    monkeypatch.setenv("EXECUTION_MODE", "SIMULATED")
    monkeypatch.setattr("requests.post", no_network)
    settings = get_settings()
    assert settings.model_label == "RULE_FALLBACK"
    ticket = seed(settings)
    with open_graph(settings) as fresh:
        interrupt, = fresh.get_state(thread(ticket)).interrupts
        assert interrupt.value["route"] == "REFUND"
    tickets, executions, audit, events = reports.report_data(settings.db_path)
    assert tickets[0]["status"] == "PENDING_APPROVAL"
    assert not executions and not events
    assert [row["action"] for row in audit] == ["RECEIVED", "ANALYZED", "STAGED"]

    assert review_ticket(settings, ticket, "APPROVE", "Morgan") == "SIMULATED"
    with open_graph(settings) as fresh:
        assert not fresh.get_state(thread(ticket)).interrupts
    tickets, executions, audit, events = reports.report_data(settings.db_path)
    assert executions[0]["payload"] == interrupt.value["payload"]
    assert not reports.reconcile(tickets, executions, audit)
    assert {(row["integration"], row["status"]) for row in events} == {
        ("Slack", "SKIPPED_UNCONFIGURED"), ("Notion", "SKIPPED_UNCONFIGURED"),
        ("Resend", "SKIPPED_UNCONFIGURED"),
    }


def test_edit_revalidated_and_persisted(settings):
    ticket = seed(settings)
    with pytest.raises(ValueError, match="Policy blocked"):
        review_ticket(settings, ticket, "EDIT_AND_APPROVE", "Morgan", amount="-3")
    with pytest.raises(ValueError, match="Policy blocked"):
        review_ticket(settings, ticket, "EDIT_AND_APPROVE", "Morgan", amount="900")
    assert review_ticket(settings, ticket, "EDIT_AND_APPROVE", "Morgan", amount="42.50",
                         reason="Partial damage", reply="Your request was reviewed.") == "SIMULATED"
    tickets, executions, audit, _ = reports.report_data(settings.db_path)
    assert executor.refund_amount(executions[0]["payload"]) == ("42.50", "USD")
    assert tickets[0]["approved"]["reply"] == "Your request was reviewed."
    assert tickets[0]["approved"]["reason"] == "Partial damage"
    assert not reports.reconcile(tickets, executions, audit)


def test_rejection_across_fresh_graph(settings):
    ticket = seed(settings)
    with pytest.raises(ValueError, match="note is required"):
        review_ticket(settings, ticket, "REJECT", "Morgan")
    assert review_ticket(settings, ticket, "REJECT", "Morgan", "Evidence inconsistent") == "REJECTED"
    tickets, executions, audit, events = reports.report_data(settings.db_path)
    assert tickets[0]["note"] == "Evidence inconsistent"
    assert audit[-1]["after_state"] == "REJECTED"
    assert not executions
    assert {row["status"] for row in events} == {"SKIPPED_UNCONFIGURED"}


def test_duplicate_policy_and_replay(settings):
    first, second = [submit(settings, raw) for raw in demo_tickets("Duplicate refund request", settings)]
    assert review_ticket(settings, first, "APPROVE", "Morgan") == "SIMULATED"
    with pytest.raises(ValueError, match="already been handled"):
        review_ticket(settings, first, "APPROVE", "Other")
    assert executor.execute(settings, first, {"reviewer": "Replay"}) == "SIMULATED"
    tickets, executions, audit, _ = reports.report_data(settings.db_path)
    assert len(executions) == 1
    assert next(row for row in tickets if row["id"] == second)["route"] == "ESCALATE"
    assert {issue["ticket_id"] for issue in reports.reconcile(tickets, executions, audit)} == {first, second}

    # Preserve the execution lock even if the first approval's policy data is no longer available.
    with db.connect(settings.db_path, write=True) as con:
        con.execute("UPDATE decisions SET route = 'UNKNOWN' WHERE ticket_id = ?", (first,))
        order = db.ticket_detail(con, first)["details"]["extracted"]["order_id"]
    raw = demo_tickets("Valid refund", settings)[0] | {"order_id": order}
    third = submit(settings, raw)
    assert review_ticket(settings, third, "APPROVE", "Morgan") == "FAILED"
    assert len(reports.report_data(settings.db_path)[1]) == 1


@pytest.mark.parametrize("damage", ["missing", "amount"])
def test_reconciliation_finds_db_mismatch(settings, damage):
    ticket = seed(settings)
    review_ticket(settings, ticket, "APPROVE", "Morgan")
    with db.connect(settings.db_path, write=True) as con:
        if damage == "missing":
            con.execute("DELETE FROM executions WHERE ticket_id = ?", (ticket,))
        else:
            con.execute("""UPDATE executions SET payload = json_set(payload, '$.refund.amount.value', '1.00')""")
    tickets, executions, audit, _ = reports.report_data(settings.db_path)
    expected = "MISSING_EXECUTION" if damage == "missing" else "AMOUNT_MISMATCH"
    assert expected in {row["finding"] for row in reports.reconcile(tickets, executions, audit)}
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with db.connect(settings.db_path, write=True) as con:
            con.execute("DELETE FROM audit_log")


@pytest.mark.parametrize(("mode", "target", "token"), (
    ("WEBHOOK_SANDBOX", "https://webhook.example.test/v1/ops/actions", "webhook-test"),
    ("SWYTCHCODE_SANDBOX", "https://swytch.example.test/v2/payments/captures/CAP123/refund", "swytch-test"),
))
def test_sandbox_uses_only_matching_origin_token_and_staged_body(settings, monkeypatch, mode, target, token):
    calls = []

    def post(url, **request):
        calls.append((url, request))
        return type("MockResponse", (), {"status_code": 201})()

    monkeypatch.setattr("requests.post", post)
    settings = replace(settings, mode=mode, webhook_origin="https://webhook.example.test",
                       webhook_token="webhook-test", swytch_origin="https://swytch.example.test",
                       swytch_token="swytch-test")
    ticket = submit(settings, demo_tickets("Valid refund", settings)[0] | {"capture_id": "CAP123"})
    assert not calls
    assert review_ticket(settings, ticket, "APPROVE", "Morgan") == "EXECUTED"
    (url, request), = calls
    assert url == target
    assert request["headers"]["Authorization"] == f"Bearer {token}"
    assert request["allow_redirects"] is False
    _, executions, _, _ = reports.report_data(settings.db_path)
    assert request["json"] == executions[0]["payload"]
    assert request["headers"]["PayPal-Request-Id"] == executions[0]["idempotency_key"]


def test_sandbox_origin_change_and_missing_token_block(settings, monkeypatch):
    monkeypatch.setattr("requests.post", no_network)
    settings = replace(settings, mode="WEBHOOK_SANDBOX", webhook_origin="https://webhook.example.test")
    ticket = seed(settings)
    with pytest.raises(ValueError, match="matching token"):
        review_ticket(settings, ticket, "APPROVE", "Morgan")
    changed = replace(settings, webhook_origin="https://other.example.test", webhook_token="test-only")
    with pytest.raises(ValueError, match="origin changed"):
        review_ticket(changed, ticket, "APPROVE", "Morgan")
    assert db.queue(settings.db_path)[0]["id"] == ticket


def test_streamlit_ui(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("OPS_AGENT_DB_PATH", str(tmp_path / "ui.db"))
    monkeypatch.setenv("AUTO_SEED_DEMO", "false")
    monkeypatch.setenv("OPS_AGENT_LOAD_DOTENV", "false")
    monkeypatch.setenv("EXECUTION_MODE", "SIMULATED")
    monkeypatch.setenv("EMAIL_ADAPTER_ENABLED", "false")
    for key in ("OPENAI_API_KEY", "SLACK_WEBHOOK_URL", "NOTION_TOKEN", "NOTION_DATABASE_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("requests.post", no_network)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=20)
    assert not app.exception
    next(button for button in app.button if button.label == "Valid refund").click().run(timeout=20)
    assert not app.exception
    assert len(db.queue(tmp_path / "ui.db")) == 1
    next(button for button in app.button if button.label == "Approval Queue").click().run(timeout=20)
    next(item for item in app.text_input if item.label == "Reviewer name").set_value("Workshop reviewer")
    next(button for button in app.button if button.label == "Approve").click().run(timeout=20)
    assert not app.exception
    next(button for button in app.button if button.label == "Reconciliation & Audit").click().run(timeout=20)
    assert any(item.value == "RECONCILED" for item in app.success)
    assert len(reports.report_data(tmp_path / "ui.db")[1]) == 1


def test_export_failure_does_not_change_execution(settings, monkeypatch):
    def fail(*args, **kwargs):
        raise executor.requests.Timeout()

    monkeypatch.setattr("requests.post", fail)
    settings = replace(settings, slack_url="https://hooks.slack.com/services/T/B/synthetic")
    ticket = seed(settings)
    assert review_ticket(settings, ticket, "APPROVE", "Morgan") == "SIMULATED"
    tickets, executions, audit, events = reports.report_data(settings.db_path)
    assert {row["integration"]: row["status"] for row in events} == {
        "Slack": "FAILED", "Notion": "SKIPPED_UNCONFIGURED", "Resend": "SKIPPED_UNCONFIGURED",
    }
    assert not reports.reconcile(tickets, executions, audit)


def test_sandbox_credentials_in_origin_are_never_staged(settings, monkeypatch):
    monkeypatch.setattr("requests.post", no_network)
    settings = replace(settings, mode="WEBHOOK_SANDBOX",
                       webhook_origin="https://invalid:synthetic@relay.example.test",
                       webhook_token="test-only")
    ticket = seed(settings)
    staged = db.queue(settings.db_path)[0]["staged"]
    assert staged["target"] == ""
    assert "synthetic" not in db.encode(staged)
    with pytest.raises(ValueError, match="HTTPS sandbox origin"):
        review_ticket(settings, ticket, "APPROVE", "Morgan")
