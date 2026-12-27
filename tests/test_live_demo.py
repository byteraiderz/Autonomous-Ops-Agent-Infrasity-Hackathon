from dataclasses import replace
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import demo
import integrations
import reports
from agent import review_ticket, submit
from config import Settings, get_integration_status, get_settings
from intake import demo_tickets


def test_seed_and_reset_preserve_real_tickets(tmp_path, monkeypatch):
    settings = Settings(db_path=tmp_path / "demo.db", auto_seed=True, slack_url="configured",
                        openai_key="configured", resend_key="configured", resend_from="configured")
    monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("Demo sent an external request"))
    demo.seed_if_empty(settings)
    original, executions, _, _ = reports.report_data(settings.db_path)
    assert len(original) == 5
    assert sum(t["status"] == "PENDING_APPROVAL" for t in original) == 3
    assert {row["status"] for row in executions} == {"SIMULATED"}
    demo.seed_if_empty(settings)
    assert len(reports.report_data(settings.db_path)[0]) == 5
    local = replace(settings, openai_key="", slack_url="")
    real = submit(local, {"text": "A technical question"})
    demo.seed_if_empty(settings, reset=True)
    tickets, executions, audit, _ = reports.report_data(settings.db_path)
    assert len(tickets) == 6 and len(executions) == 2
    assert real in {t["id"] for t in tickets}
    assert not {t["id"] for t in tickets} & {t["id"] for t in original}
    assert not reports.reconcile(tickets, executions, audit)


def test_secrets_precedence(monkeypatch):
    monkeypatch.setenv("DEFAULT_CURRENCY", "USD")
    monkeypatch.setenv("AUTO_SEED_DEMO", "false")
    monkeypatch.setenv("OPS_AGENT_LOAD_DOTENV", "false")
    settings = get_settings({"DEFAULT_CURRENCY": "EUR", "secrets": {
        "DEFAULT_CURRENCY": "INR", "RESEND_API_KEY": "synthetic", "RESEND_FROM_EMAIL": "a@example.test",
    }})
    assert settings.currency == "INR" and not settings.auto_seed
    assert next(i for i in get_integration_status(settings) if i["name"] == "Resend")["configured"]
    assert "synthetic" not in repr(get_integration_status(settings))


@pytest.mark.parametrize("code", [200, 422])
def test_https_connector_results(monkeypatch, code):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return type("Response", (), {"status_code": code})()

    monkeypatch.setattr("requests.post", post)
    ticket = {"id": "T1", "route": "ASK_INFO", "approved": {"reply": "Please send the serial."},
              "details": {"extracted": {"customer_email": "receiver@example.org"}}}
    empty = Settings()
    for result in (integrations.slack(empty, "hello"), integrations.notion(empty, "hello"),
                   integrations.resend(empty, ticket, "SIMULATED")):
        assert result[0] == "SKIPPED_UNCONFIGURED"
    assert not calls
    settings = Settings(slack_url="https://hooks.slack.com/services/T/B/synthetic", notion_token="synthetic",
                        notion_database="database", notion_title_property="Ticket",
                        resend_key="synthetic", resend_from="support@example.org")
    results = (integrations.slack(settings, "hello"), integrations.notion(settings, "hello"),
               integrations.resend(settings, ticket, "SIMULATED"))
    assert all(result[0] == ("SENT" if code == 200 else "FAILED") and result[2] == code for result in results)
    assert "blocks" in calls[0][1]["json"]
    assert "Ticket" in calls[1][1]["json"]["properties"]
    assert calls[2][1]["json"]["text"] == "Please send the serial."
    assert calls[2][1]["headers"]["Idempotency-Key"] == "ticket/T1/SIMULATED"
    assert all(not kwargs["allow_redirects"] for _, kwargs in calls)


def test_paypal_refund_capture_and_idempotency(tmp_path, monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return type("Response", (), {"status_code": 200, "json": lambda self: {"access_token": "synthetic"}})()

    monkeypatch.setattr("requests.post", post)
    settings = Settings(db_path=tmp_path / "paypal.db", mode="PAYPAL_SANDBOX",
                        paypal_id="id", paypal_secret="secret", paypal_capture_id="CAPTURE456")
    ticket = submit(settings, demo_tickets("Valid refund", settings)[0])
    assert not calls
    assert review_ticket(settings, ticket, "APPROVE", "Morgan") == "EXECUTED"
    with pytest.raises(ValueError, match="already been handled"):
        review_ticket(settings, ticket, "APPROVE", "Morgan")
    same_capture = submit(settings, demo_tickets("Valid refund", settings)[0])
    assert review_ticket(settings, same_capture, "APPROVE", "Morgan") == "FAILED"
    assert len(calls) == 2
    assert calls[0][0].endswith("/v1/oauth2/token")
    assert calls[1][0].endswith("/v2/payments/captures/CAPTURE456/refund")
    assert set(calls[1][1]["json"]) == {"amount", "note_to_payer"}
    executions = reports.report_data(settings.db_path)[1]
    assert calls[1][1]["headers"]["PayPal-Request-Id"] == executions[0]["idempotency_key"]


def test_public_portal_view_hides_operator_controls(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_AGENT_DB_PATH", str(tmp_path / "portal.db"))
    monkeypatch.setenv("OPS_AGENT_LOAD_DOTENV", "false")
    monkeypatch.setenv("OPERATOR_ACCESS_CODE", "synthetic-code")
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"))
    app.query_params["view"] = "portal"
    app.run(timeout=20)
    assert not app.exception
    assert any(title.value == "Customer Portal" for title in app.title)
    assert {button.label for button in app.button} == {"Submit ticket"}
    assert not any(item.label == "Sandbox capture ID" for item in app.text_input)

