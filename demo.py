"""Seed and reset synthetic tickets without deleting operational or audit data."""

from dataclasses import replace

import db
from agent import review_ticket, submit
from intake import demo_tickets


def simulation(settings):
    return replace(settings, mode="SIMULATED", openai_key="", slack_url="", notion_token="", resend_key="", smtp_fallback=False)


def seed_scenario(settings, scenario):
    return [submit(simulation(settings), raw, demo=True) for raw in demo_tickets(scenario, settings)]


def seed_if_empty(settings, reset=False):
    if not settings.auto_seed and not reset:
        return
    db.initialize(settings.db_path)
    with db.connect(settings.db_path, write=True) as con:
        if reset:
            con.execute("UPDATE demo_tickets SET archived = 1")
            con.execute("DELETE FROM demo_batches")
        elif con.execute("SELECT 1 FROM tickets LIMIT 1").fetchone():
            return
        claim = con.execute("INSERT OR IGNORE INTO demo_batches (id) VALUES (1)")
        if not claim.rowcount:
            return
    scenarios = (
        ("Valid refund", False),
        ("Missing serial number", False), ("High-value refund", False),
        ("Valid refund", True), ("Damaged-item replacement", True),
    )
    for scenario, complete in scenarios:
        ticket_id, = seed_scenario(settings, scenario)
        if complete:
            review_ticket(settings, ticket_id, "APPROVE", "Demo reviewer")

