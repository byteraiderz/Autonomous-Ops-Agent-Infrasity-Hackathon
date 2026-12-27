# v1 to v2 notes

## v1 → v2 improvements

| Area | v1 | v2 |
| --- | --- | --- |
| Intake | Newest unread Gmail message | Form, eight seeded scenarios and optional Gmail |
| Analysis | Hardcoded model and free-form response parsing | Configured model, structured extraction and offline fallback |
| Policy | Model checks and full-order amount placeholder | Deterministic ID, amount, currency, duplicate, threshold and date checks |
| Approval | Refund webhook preceded Slack review | Persistent human review before execution |
| Execution | Configured webhook placeholder | Local simulation, authenticated sandbox routes and durable idempotency |
| Recordkeeping | Result text and a small Notion page | SQLite audit ledger, explicit delivery outcomes, reconciliation and export |

Run and review v2 from the [project root](../README.md). The v1 implementation is documented here as project history.
