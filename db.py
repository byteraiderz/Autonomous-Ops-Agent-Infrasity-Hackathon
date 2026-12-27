"""SQLite schema, transactional writes and read models."""

import json
import sqlite3
from contextlib import contextmanager

from dates import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY, status TEXT NOT NULL, input TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), route TEXT NOT NULL,
    details TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approval_requests (
    ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), status TEXT NOT NULL,
    staged TEXT NOT NULL, approved TEXT, reviewer TEXT, note TEXT, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS executions (
    ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), idempotency_key TEXT UNIQUE NOT NULL,
    mode TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, response TEXT,
    created_at TEXT NOT NULL, completed_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor TEXT NOT NULL, action TEXT NOT NULL, before_state TEXT, after_state TEXT,
    reason TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'Audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'Audit is append-only'); END;
CREATE TABLE IF NOT EXISTS integration_events (
    id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id),
    integration TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(ticket_id, integration)
);
CREATE TABLE IF NOT EXISTS integration_pings (
    id INTEGER PRIMARY KEY, integration TEXT NOT NULL, status TEXT NOT NULL,
    detail TEXT NOT NULL, http_status INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_tickets (
    ticket_id TEXT PRIMARY KEY, archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS demo_batches (id INTEGER PRIMARY KEY CHECK (id = 1));
CREATE INDEX IF NOT EXISTS decisions_route ON decisions(route);
CREATE INDEX IF NOT EXISTS audit_ticket ON audit_log(ticket_id);
"""

JSON_COLUMNS = {"input", "details", "staged", "approved", "payload", "response"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def as_dict(row):
    if row is None:
        return None
    return {key: json.loads(row[key]) if key in JSON_COLUMNS and row[key] is not None
            else row[key] for key in row.keys()}


@contextmanager
def connect(path, write=False):
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        with connection:
            yield connection
    finally:
        connection.close()


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
        with connect(path, write=True) as migration:
            if "http_status" not in {row["name"] for row in migration.execute("PRAGMA table_info(integration_events)")}:
                migration.execute("ALTER TABLE integration_events ADD COLUMN http_status INTEGER")


def rows(con, query, params=()):
    return [as_dict(row) for row in con.execute(query, params)]


def audit(con, ticket_id, actor, action, before, after, reason, details=None):
    con.execute(
        """INSERT INTO audit_log
           (ticket_id, actor, action, before_state, after_state, reason, details, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (ticket_id, actor, action, before, after, reason, encode(details or {}), now_iso()),
    )


def transition(con, ticket_id, actor, action, status, reason, details=None):
    before = con.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0]
    con.execute("UPDATE tickets SET status = ? WHERE id = ?", (status, ticket_id))
    audit(con, ticket_id, actor, action, before, status, reason, details)


def receive(path, ticket_id, ticket, demo=False):
    with connect(path, write=True) as con:
        con.execute("INSERT INTO tickets VALUES (?, 'RECEIVED', ?, ?)", (ticket_id, encode(ticket), now_iso()))
        if demo:
            con.execute("INSERT INTO demo_tickets (ticket_id) VALUES (?)", (ticket_id,))
        audit(con, ticket_id, "intake", "RECEIVED", None, "RECEIVED", "Ticket submitted")


def duplicate_refund(con, order_id, ticket_id):
    return con.execute(
        """SELECT 1 FROM decisions d
           JOIN approval_requests a ON a.ticket_id = d.ticket_id
           LEFT JOIN executions e ON e.ticket_id = d.ticket_id
           WHERE d.ticket_id != ? AND d.route = 'REFUND'
             AND json_extract(d.details, '$.extracted.order_id') = ?
             AND (a.status IN ('PENDING', 'APPROVED') OR e.status IN ('SIMULATED', 'EXECUTED', 'EXECUTING'))
           LIMIT 1""", (ticket_id, order_id),
    ).fetchone() is not None


def record_analysis(con, ticket_id, decision, staged):
    con.execute("INSERT INTO decisions VALUES (?, ?, ?, ?)",
                (ticket_id, decision["route"], encode(decision), now_iso()))
    transition(con, ticket_id, "agent", "ANALYZED", "ANALYZED", decision["route"], decision)
    if any(check["code"] == "DUPLICATE_REFUND" and not check["passed"] for check in decision["checks"]):
        audit(con, ticket_id, "policy", "DUPLICATE_BLOCKED", "ANALYZED", "ANALYZED",
              "An existing refund reserves this order.")
    con.execute("INSERT INTO approval_requests (ticket_id, status, staged) VALUES (?, 'PENDING', ?)",
                (ticket_id, encode(staged)))
    transition(con, ticket_id, "agent", "STAGED", "PENDING_APPROVAL", "Awaiting reviewer", staged)


def ticket_detail(con, ticket_id):
    return as_dict(con.execute(
        """SELECT t.*, d.route, d.details, a.staged, a.status AS approval_status, a.approved, a.reviewer,
                  a.note, a.reviewed_at
           FROM tickets t JOIN decisions d ON d.ticket_id = t.id
           JOIN approval_requests a ON a.ticket_id = t.id WHERE t.id = ?""", (ticket_id,),
    ).fetchone())


def queue(path):
    with connect(path) as con:
        ids = con.execute("SELECT id FROM tickets WHERE status = 'PENDING_APPROVAL' AND id NOT IN (SELECT ticket_id FROM demo_tickets WHERE archived = 1) ORDER BY created_at").fetchall()
        return [ticket_detail(con, row[0]) for row in ids]


def record_review(con, ticket_id, status, reviewer, note, approved=None):
    con.execute(
        """UPDATE approval_requests SET status = ?, reviewer = ?, note = ?, approved = ?, reviewed_at = ?
           WHERE ticket_id = ?""",
        (status, reviewer, note, encode(approved) if approved else None, now_iso(), ticket_id),
    )


def reserve_integration(path, ticket_id, integration):
    with connect(path, write=True) as con:
        result = con.execute(
            """INSERT INTO integration_events (ticket_id, integration, status, detail, created_at)
               VALUES (?, ?, 'FAILED', 'Delivery outcome unconfirmed', ?)
               ON CONFLICT(ticket_id, integration) DO NOTHING""", (ticket_id, integration, now_iso()),
        )
        return result.rowcount == 1


def finish_integration(path, ticket_id, integration, status, detail, http_status=None):
    with connect(path, write=True) as con:
        con.execute(
            "UPDATE integration_events SET status = ?, detail = ?, http_status = ? WHERE ticket_id = ? AND integration = ?",
            (status, detail, http_status, ticket_id, integration),
        )

def record_ping(path, integration, status, detail, http_status):
    with connect(path, write=True) as con:
        con.execute("INSERT INTO integration_pings (integration,status,detail,http_status,created_at) VALUES (?,?,?,?,?)",
                    (integration, status, detail, http_status, now_iso()))


def demo_state(con, ticket_id):
    return con.execute("SELECT archived FROM demo_tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()


def ticket_input(con, ticket_id):
    return json.loads(con.execute("SELECT input FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0])


def execution_status(con, ticket_id):
    row = con.execute("SELECT status FROM executions WHERE ticket_id = ?", (ticket_id,)).fetchone()
    return row[0] if row else None
