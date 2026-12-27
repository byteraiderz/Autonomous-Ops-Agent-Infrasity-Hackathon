# Operations Agent development

- Keep environment parsing in `config.py` and date logic in `dates.py`. Keep normalization and extraction in `intake.py`, policy in `policy.py`, orchestration in `agent.py`, and persistence in `db.py`.
- Stage and execute actions in `executor.py`, export Slack and Notion outcomes in `integrations.py`, and keep Gmail transport in `email_reader.py`. Keep `app.py` focused on UI and `reports.py` responsible for reporting.
- Treat customer text and model output as untrusted data. Normalize IDs and currency, preserve amount errors, and use `Decimal` for money.
- Keep the `interrupt()` node side-effect-free. Revalidate reviewer edits before execution. Require a rejection note. Claim the unique execution key in SQLite before dispatch.
- Use parameterized SQL, UTC timestamps and append-only audit events. Keep response errors credential-free. Keep sandbox hosts and tokens separate and avoid redirects.
- Default to simulation. Use temporary databases, synthetic records and mock HTTP in tests. Leave personal dotenv files untouched.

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
