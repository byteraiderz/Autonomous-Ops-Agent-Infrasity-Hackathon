# Autonomous Operations Agent v2

The Operations Command Center turns a customer complaint into a policy-checked action for a human reviewer. The default Streamlit demo uses local SQLite and can run without service credentials.

## Module map

| Area | Location | Purpose |
| --- | --- | --- |
| Live dashboard | `app.py`, `ui_components.py`, `.streamlit/config.toml` | Streamlit entrypoint, view components, and theme |
| Intake and policy | `intake.py`, `policy.py`, `demo.py`, `email_reader.py` | Normalize and classify requests, apply policy, seed synthetic cases, and support optional Gmail intake |
| Workflow and storage | `agent.py`, `db.py` | LangGraph approval pause and resume, SQLite workflow state and audit ledger |
| Execution and integrations | `executor.py`, `integrations.py` | Idempotent execution, payment sandbox routes, and optional notifications |
| Configuration and reporting | `config.py`, `dates.py`, `reports.py` | Settings, date handling, metrics, reconciliation, exports, and vouchers |
| Tests and dependencies | `tests/`, `requirements.txt` | Offline workflow and dashboard regression tests and Python dependencies |
| Separate showcase | [`demo-ui/`](demo-ui/README.md) | Reserved for the standalone showcase source and its preview instructions |
| Migration notes | [`docs/v1-to-v2-notes.md`](docs/v1-to-v2-notes.md) | Summary of v1 behavior and the v2 changes |

## Run the Live Backend App

Run these commands from the project root with Python 3.14. The project was tested with 3.14.7.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the URL printed by Streamlit. The root app runs the real v2 workflow, including human approval, persistent SQLite records, and reconciliation. Payment execution defaults to `SIMULATED`. External integrations and payment sandbox requests depend on configuration. Seeded demo tickets always use local simulation.

## Preview the Showcase UI

The showcase source is pending. The folder README records its status and will contain the verified launch command and data-source details once the files are available.

```powershell
Get-Content -LiteralPath demo-ui/README.md
```

Use the root app for end-to-end workflow review.

## What happens when a ticket is submitted

1. Enter a complaint and any known customer email, order or invoice ID, product model, serial number, purchase date, requested amount, currency and optional sandbox capture ID. Demo buttons supply synthetic inputs. Gmail intake supplies a message and sender.
2. Intake trims and limits text and writes a `RECEIVED` ticket and audit event. Extraction looks for explicit intent and labeled fields. When configured, `OPENAI_MODEL` provides structured classification and extraction. Form values take priority, then labeled text, then model values that can be found in the complaint.
3. Order and serial IDs are uppercased. Invalid IDs, malformed dates and absent, non-numeric, zero, negative or conflicting amounts are flagged. Amounts use period decimals, optional comma thousands separators and up to two fractional digits. Symbol inputs support $, €, £ and ₹. Policy uses `DEFAULT_CURRENCY` for its threshold and escalates financial requests in other currencies.
4. Policy checks IDs, amount, currency, threshold, purchase date, return window, duplicate refunds and confidence. Refunds need a positive amount. Replacements may omit an amount. Duplicates and high-value, out-of-window or low-confidence financial requests route to `ESCALATE`. Missing required information or invalid amounts route to `ASK_INFO` when no escalation check takes priority. Ambiguous complaints route to `UNKNOWN`.
5. SQLite records the decision, checks, staged JSON and deterministic idempotency key, with status `PENDING_APPROVAL`. Refund reservations track the normalized order. Nonfinancial dispositions can be reviewed as local actions.
6. The review node calls `interrupt()` and `SqliteSaver` persists the pause under the ticket ID. Execution, customer replies and Slack/Notion exports wait until after review. Customer replies are retained as drafts.

## What happens when a reviewer acts (Approve / Edit & Approve / Reject)

1. **Approve** uses the staged action. **Edit & Approve** accepts an edited refund amount, action reason and reply draft. The service re-runs amount and policy checks. An invalid edit leaves the ticket pending. **Reject** requires a reviewer note.
2. The service loads the ticket checkpoint and passes the reviewer choice to `Command(resume=...)`. The side-effect-free review node returns the choice to the next node.
3. The execution node rechecks ticket status and policy inside a write transaction. Rejection records `REJECTED`. Approval claims the unique execution key and writes the approved payload and `EXECUTING` state. A duplicate claim is audited.
4. Simulation saves the exact payload and simulated response. A configured sandbox POST records `EXECUTED` for an accepted HTTP response or `FAILED` for delivery errors. The lock remains reserved after failures or interruption to prevent duplicate financial actions.
5. Slack and Notion record `SENT`, `SKIPPED_UNCONFIGURED` or `FAILED` after execution. Reconciliation compares the approval, execution and audit rows, including blocked duplicates. History offers a printable HTML voucher, and audit and reconciliation reports offer CSV and JSON.

## Architecture

```mermaid
flowchart TD
    UI["Streamlit form or demo"] --> IN["intake.py"]
    G["Optional Gmail intake"] --> IN
    IN --> A["agent.py: analyze_and_stage"]
    A --> P["policy.py: evaluate"]
    P --> DB[("SQLite ledger and checkpoints")]
    A --> H["Review node: interrupt()"]
    H -. saves checkpoint .-> DB
    UI -->|Reviewer action and Command resume| H
    H --> E["execute_approved: revalidate and claim key"]
    E -->|Reject| DB
    E -->|Approved| X["Simulated or sandbox execution"]
    X --> DB
    X --> I["Optional Slack and Notion exporters"]
    I --> DB
    DB --> R["reports.py: history, reconciliation and exports"]
    R --> UI
```

## Configuration

Settings use Streamlit Secrets first, then the process environment and opt-in dotenv. See `.env.example` for settings. The default database is `data/ops_agent.db`. Set `OPS_AGENT_DB_PATH` to isolate sandbox and demo records. The database and exports can contain customer information.

## Execution modes

| Mode | Configuration | Behavior |
| --- | --- | --- |
| `SIMULATED` | Default | Save simulation payload and response locally |
| `WEBHOOK_SANDBOX` | `WEBHOOK_SANDBOX_ORIGIN` and `WEBHOOK_SANDBOX_TOKEN` | POST capture-refund or replacement JSON to `/v1/ops/actions` on a configured sandbox relay |
| `PAYPAL_SANDBOX` | `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET` plus a sandbox capture ID | Authenticate to the fixed PayPal sandbox origin and POST capture-refund JSON |
| `SWYTCHCODE_SANDBOX` | `SWYTCHCODE_SANDBOX_ORIGIN` and `SWYTCHCODE_TOKEN` plus a sandbox capture ID | POST PayPal-compatible capture-refund JSON to `/v2/payments/captures/{id}/refund` on the configured sandbox origin or relay |

The sandbox modes need separate HTTPS origins and Bearer tokens. The staged request identifies the destination. Both modes send `Idempotency-Key`. Refunds also send `PayPal-Request-Id`. The dispatcher uses fixed route-specific paths and does not allow redirects. Only capture refunds are accepted as financial actions. The v1 `SWYTCHCODE_WEBHOOK_URL` is retired.

Point sandbox mode at a service that implements the documented route and schema. HTTP 2xx records endpoint acceptance. Check sandbox provider state for settlement or uncertain delivery. Sandbox requests are covered by mocked tests.

## Optional services

- Configure `OPENAI_API_KEY` and `OPENAI_MODEL` to enable model extraction. The approval details show the extraction source per ticket.
- Configure `SLACK_WEBHOOK_URL` or `NOTION_TOKEN` with `NOTION_DATABASE_ID` to send ticket ID and outcome after execution, including after simulation.
- Set `EMAIL_ADAPTER_ENABLED=true` with `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` to enable Gmail controls. IMAP reads the newest unread plain-text email over TLS on port 993 without marking it read. The SMTP diagnostic checks port 587, STARTTLS and authentication.


## Deploy Live Demo (Streamlit Community Cloud)

1. Commit the project files in a GitHub checkout and push the branch. The extracted Desktop copy has no Git metadata. Use a checkout with your GitHub remote configured, or initialize the folder and add your repository as the remote.
2. In Streamlit Community Cloud choose **Create app**, select the repository and branch, and use **app.py** as the entrypoint. In **Advanced settings** choose Python **3.14**, then paste the TOML below into **Secrets**. Replace the operator-code placeholder with a strong, unique value before sharing the app.
3. Deploy and open the dashboard. Share only the URL ending in **?view=portal** with judges. That view submits requests without exposing the queue, review actions, vouchers, or integration settings. Use the root URL and operator code for the presenter.
4. Use **Integrations** to check configuration and explicitly send Slack or Notion test pings. Configure Notion with a shared, single-source database and match its title property. Resend needs a permitted sender. Gmail sending is a separate fallback when Resend is unconfigured and both Gmail flags are enabled.

### Secrets template

```toml
[secrets]
OPERATOR_ACCESS_CODE = "<set-a-strong-unique-code>"
AUTO_SEED_DEMO = true
EXECUTION_MODE = "SIMULATED"
DEFAULT_CURRENCY = "USD"
AUTO_ESCALATE_AMOUNT = "500.00"
RETURN_WINDOW_DAYS = 30
OPENAI_MODEL = "gpt-4o-mini"
OPENAI_API_KEY = ""
SLACK_WEBHOOK_URL = ""
NOTION_TOKEN = ""
NOTION_DATABASE_ID = ""
NOTION_TITLE_PROPERTY = "Name"
RESEND_API_KEY = ""
RESEND_FROM_EMAIL = ""
PAYPAL_CLIENT_ID = ""
PAYPAL_CLIENT_SECRET = ""
PAYPAL_CAPTURE_ID = ""
SWYTCHCODE_SANDBOX_ORIGIN = ""
SWYTCHCODE_TOKEN = ""
WEBHOOK_SANDBOX_ORIGIN = ""
WEBHOOK_SANDBOX_TOKEN = ""
EMAIL_ADAPTER_ENABLED = false
GMAIL_SMTP_FALLBACK = false
GMAIL_ADDRESS = ""
GMAIL_APP_PASSWORD = ""
```

Streamlit Secrets take precedence over environment settings and the opt-in dotenv file. Root-level Streamlit keys also work. The default SQLite file is created on first use. Treat Community Cloud's local filesystem as demo storage and use a durable volume for a persistent operational ledger.

**Demo reset:** Open **Command Center → Settings / Demo**. Reset archives only generated tickets and makes five fresh tickets. Existing user tickets and append-only audit records remain in SQLite. Synthetic tickets use local simulation and disable outbound connectors.

**Sandbox:** Use **PAYPAL_SANDBOX** with sandbox credentials and a captured payment ID. The capture ID may be supplied by the operator or set as a test reference in **PAYPAL_CAPTURE_ID**. Public intake does not accept it. PayPal uses the fixed sandbox OAuth and capture-refund endpoints. SwytchCode and webhook sandbox modes retain their own destinations and credentials. Approved customer email and Slack/Notion exports can go out over HTTPS in any execution mode when configured. Use synthetic recipients and destinations for a pitch.
