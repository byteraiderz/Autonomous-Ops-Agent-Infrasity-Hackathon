"""Runtime settings. Dotenv loading is explicitly enabled by the operator."""

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import dotenv_values

MODES = ("SIMULATED", "WEBHOOK_SANDBOX", "SWYTCHCODE_SANDBOX", "PAYPAL_SANDBOX")
ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    db_path: Path = ROOT / "data" / "ops_agent.db"
    model: str = "gpt-4o-mini"
    openai_key: str = field(default="", repr=False)
    mode: str = "SIMULATED"
    email_enabled: bool = False
    threshold: Decimal = Decimal("500.00")
    currency: str = "USD"
    return_days: int = 30
    webhook_origin: str = ""
    webhook_token: str = field(default="", repr=False)
    swytch_origin: str = ""
    swytch_token: str = field(default="", repr=False)
    slack_url: str = field(default="", repr=False)
    notion_token: str = field(default="", repr=False)
    notion_database: str = ""
    gmail_address: str = ""
    gmail_password: str = field(default="", repr=False)

    auto_seed: bool = False
    smtp_fallback: bool = False
    operator_code: str = field(default="", repr=False)
    resend_key: str = field(default="", repr=False)
    resend_from: str = field(default="", repr=False)
    paypal_id: str = field(default="", repr=False)
    paypal_secret: str = field(default="", repr=False)
    paypal_capture_id: str = field(default="", repr=False)
    notion_title_property: str = "Name"

    @property
    def model_label(self):
        return self.model if self.openai_key else "RULE_FALLBACK"


def get_settings(secrets=None) -> Settings:
    values = {}
    if os.getenv("OPS_AGENT_LOAD_DOTENV", "").strip().lower() == "true":
        values.update(dotenv_values(ROOT / ".env", interpolate=False))
    values.update(os.environ)

    def read(name, default=""):
        value = values.get(name)
        if secrets is not None:
            try:
                nested = secrets.get("secrets", {})
                value = nested.get(name, secrets.get(name, value))
            except (FileNotFoundError, KeyError):
                pass
        return str(value if value is not None else "").strip() or default

    mode = read("EXECUTION_MODE", "SIMULATED").upper()
    currency = read("DEFAULT_CURRENCY", "USD").upper()
    if mode not in MODES:
        raise ValueError("EXECUTION_MODE must select a supported mode.")
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise ValueError("DEFAULT_CURRENCY must be a three-letter currency code.")
    try:
        threshold = Decimal(read("AUTO_ESCALATE_AMOUNT", "500.00"))
        days = int(read("RETURN_WINDOW_DAYS", "30"))
        if not threshold.is_finite() or threshold <= 0 or days < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("Set a positive AUTO_ESCALATE_AMOUNT and nonnegative RETURN_WINDOW_DAYS.") from None
    return Settings(
        db_path=Path(read("OPS_AGENT_DB_PATH", str(Settings.db_path))).resolve(),
        model=read("OPENAI_MODEL", "gpt-4o-mini"),
        openai_key=read("OPENAI_API_KEY"), mode=mode, currency=currency,
        email_enabled=read("EMAIL_ADAPTER_ENABLED", "false").lower() == "true",
        threshold=threshold, return_days=days,
        webhook_origin=read("WEBHOOK_SANDBOX_ORIGIN"), webhook_token=read("WEBHOOK_SANDBOX_TOKEN"),
        swytch_origin=read("SWYTCHCODE_SANDBOX_ORIGIN"), swytch_token=read("SWYTCHCODE_TOKEN"),
        slack_url=read("SLACK_WEBHOOK_URL"), notion_token=read("NOTION_TOKEN"),
        notion_database=read("NOTION_DATABASE_ID"), gmail_address=read("GMAIL_ADDRESS"),
        gmail_password=read("GMAIL_APP_PASSWORD"),
        smtp_fallback=read("GMAIL_SMTP_FALLBACK").lower() == "true",
        auto_seed=read("AUTO_SEED_DEMO", "true").lower() == "true",
        operator_code=read("OPERATOR_ACCESS_CODE"),
        resend_key=read("RESEND_API_KEY"), resend_from=read("RESEND_FROM_EMAIL"),
        paypal_id=read("PAYPAL_CLIENT_ID"), paypal_secret=read("PAYPAL_CLIENT_SECRET"),
        paypal_capture_id=read("PAYPAL_CAPTURE_ID"), notion_title_property=read("NOTION_TITLE_PROPERTY", "Name"),
    )


CONNECTORS = (
    ("OpenAI", "Analysis", ("OPENAI_API_KEY", "OPENAI_MODEL")),
    ("Slack", "HTTPS", ("SLACK_WEBHOOK_URL",)),
    ("Notion", "HTTPS", ("NOTION_TOKEN", "NOTION_DATABASE_ID", "NOTION_TITLE_PROPERTY")),
    ("Resend", "HTTPS", ("RESEND_API_KEY", "RESEND_FROM_EMAIL")),
    ("PayPal", "PAYPAL_SANDBOX", ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_CAPTURE_ID")),
    ("SwytchCode", "SWYTCHCODE_SANDBOX", ("SWYTCHCODE_SANDBOX_ORIGIN", "SWYTCHCODE_TOKEN")),
    ("Webhook", "WEBHOOK_SANDBOX", ("WEBHOOK_SANDBOX_ORIGIN", "WEBHOOK_SANDBOX_TOKEN")),
    ("Gmail", "IMAP / SMTP", ("EMAIL_ADAPTER_ENABLED", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GMAIL_SMTP_FALLBACK")),
)


def get_integration_status(settings):
    configured = (
        settings.openai_key, settings.slack_url, settings.notion_token and settings.notion_database,
        settings.resend_key and settings.resend_from, settings.paypal_id and settings.paypal_secret,
        settings.swytch_origin and settings.swytch_token, settings.webhook_origin and settings.webhook_token,
        settings.email_enabled and settings.gmail_address and settings.gmail_password,
    )
    return [{"name": name, "mode": mode, "configured": bool(value),
             "detail": "Configured" if value else "Setup required", "keys": keys}
            for (name, mode, keys), value in zip(CONNECTORS, configured)]


