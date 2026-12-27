"""LangGraph orchestration and persistent review entry points."""

import sqlite3
from dataclasses import replace
from contextlib import closing, contextmanager
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import db
import executor
import integrations
from intake import FIELDS, analyze, clean
from policy import evaluate


class State(TypedDict, total=False):
    ticket_id: str
    approval: dict
    review: dict
    status: str


def build_graph(settings, saver):
    def analyze_and_stage(state):
        ticket_id = state["ticket_id"]
        with db.connect(settings.db_path) as con:
            existing = db.ticket_detail(con, ticket_id)
            if existing:
                return {"approval": existing["staged"]}
            raw = db.ticket_input(con, ticket_id)
        extracted = analyze(raw, settings)
        if raw.get("portal"):
            extracted["capture_id"] = ""
        with db.connect(settings.db_path, write=True) as con:
            existing = db.ticket_detail(con, ticket_id)
            if existing:
                return {"approval": existing["staged"]}
            decision = evaluate(extracted, settings, con, ticket_id)
            approval = executor.stage(ticket_id, decision, settings)
            db.record_analysis(con, ticket_id, decision, approval)
        return {"approval": approval}

    def review(state):
        return {"review": interrupt(state["approval"])}

    def execute_approved(state):
        status = executor.execute(settings, state["ticket_id"], state["review"])
        return {"status": status}

    def export_outcome(state):
        if state["status"] in ("SIMULATED", "EXECUTED", "FAILED", "REJECTED"):
            with db.connect(settings.db_path) as con:
                status = db.execution_status(con, state["ticket_id"])
            if status or state["status"] == "REJECTED":
                integrations.export(settings, state["ticket_id"], status or "REJECTED")
        return {}

    graph = StateGraph(State)
    graph.add_node("analyze_and_stage", analyze_and_stage)
    graph.add_node("review", review)
    graph.add_node("execute_approved", execute_approved)
    graph.add_node("export_outcome", export_outcome)
    graph.add_edge(START, "analyze_and_stage")
    graph.add_edge("analyze_and_stage", "review")
    graph.add_edge("review", "execute_approved")
    graph.add_edge("execute_approved", "export_outcome")
    graph.add_edge("export_outcome", END)
    return graph.compile(checkpointer=saver)


@contextmanager
def open_graph(settings):
    db.initialize(settings.db_path)
    with closing(sqlite3.connect(settings.db_path, check_same_thread=False, timeout=15)) as con:
        serializer = JsonPlusSerializer(pickle_fallback=False, allowed_msgpack_modules=None,
                                        allowed_json_modules=())
        yield build_graph(settings, SqliteSaver(con, serde=serializer))


def thread(ticket_id):
    return {"configurable": {"thread_id": ticket_id}}


def submit(settings, raw, *, demo=False, portal=False):
    ticket = {key: clean(raw.get(key), 12000 if key == "text" else 250) for key in (*FIELDS, "text")}
    if portal:
        ticket["capture_id"] = ""
        ticket["portal"] = True
    if not ticket["text"]:
        raise ValueError("Enter a customer complaint before submitting.")
    ticket_id = uuid4().hex
    with open_graph(settings) as graph:
        db.receive(settings.db_path, ticket_id, ticket, demo)
        graph.invoke({"ticket_id": ticket_id}, thread(ticket_id))
    if not demo:
        with db.connect(settings.db_path) as con:
            record = db.ticket_detail(con, ticket_id)
        if record["route"] == "ESCALATE" and any(
            check["code"] == "AMOUNT_THRESHOLD" and not check["passed"] for check in record["details"]["checks"]
        ):
            integrations.escalation(settings, ticket_id)
    return ticket_id


def review_ticket(settings, ticket_id, action, reviewer, note="", **edits):
    review = {"action": action, "reviewer": clean(reviewer), "note": clean(note, 1000)}
    review.update({key: clean(edits[key], 4000 if key == "reply" else 350)
                   for key in ("amount", "reason", "reply") if key in edits})
    db.initialize(settings.db_path)
    with db.connect(settings.db_path) as con:
        demo_record = db.demo_state(con, ticket_id)
    if demo_record:
        if demo_record["archived"]:
            raise ValueError("This demo ticket was archived.")
        settings = replace(settings, mode="SIMULATED", openai_key="", slack_url="", notion_token="", resend_key="", smtp_fallback=False)
    with open_graph(settings) as graph:
        with db.connect(settings.db_path, write=True) as con:
            record = db.ticket_detail(con, ticket_id)
            if not record:
                raise ValueError("Ticket does not exist.")
            pending = record["status"] == "PENDING_APPROVAL"
            if pending:
                executor.review_candidate(con, record, review, settings)
            else:
                db.audit(con, ticket_id, review["reviewer"] or "reviewer", "DUPLICATE_BLOCKED",
                         record["status"], record["status"], "This review has already been handled.")
        if not pending:
            raise ValueError("This review has already been handled.")
        config = thread(ticket_id)
        checkpoint = graph.get_state(config)
        if not checkpoint.interrupts:
            if checkpoint.values.get("review"):
                raise ValueError("A review was already submitted to LangGraph. Check the ticket audit record.")
            graph.invoke({"ticket_id": ticket_id}, config)
            if not graph.get_state(config).interrupts:
                raise ValueError("The approval checkpoint is unavailable. Check the ticket audit record.")
        result = graph.invoke(Command(resume=review), config)
        return result["status"]
