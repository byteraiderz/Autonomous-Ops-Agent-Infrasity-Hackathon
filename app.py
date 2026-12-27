"""Streamlit command center and independent customer intake view."""

from hmac import compare_digest
from html import escape

import ui_components as ui
import streamlit as st

import db
import demo
import email_reader
import integrations
import reports
from agent import review_ticket, submit
from config import get_integration_status, get_settings
from dates import display_timestamp
from intake import FIELDS, SCENARIOS, demo_tickets

VIEWS = {
    "command": "Command Center", "queue": "Approval Queue", "portal": "Customer Portal",
    "history": "History & Vouchers", "audit": "Reconciliation & Audit",
    "integrations": "Integrations",
}

def run_action(callback, success):
    try:
        callback()
    except ValueError as error:
        st.error(str(error))
    else:
        st.session_state["notice"] = success
        st.rerun()


def resolve_view(value):
    return value if value in VIEWS else "command"


def navigate(view, ticket_id=None):
    if ticket_id:
        st.session_state["ticket"] = ticket_id
    st.query_params["view"] = view


def sidebar(settings, view, count):
    icons = ("space_dashboard", "inbox", "person_outline", "receipt_long", "fact_check", "hub")
    with st.sidebar:
        ui.brand()
        ui.html(f'<style>:root{{--pending:"{count}"}}</style>')
        for index, ((key, label), icon) in enumerate(zip(VIEWS.items(), icons)):
            if index in (0, 3):
                ui.html(f'<div class="navgroup">{"Workspace" if index == 0 else "Governance"}</div>')
            if key == "portal":
                st.link_button(label, "?view=portal", icon=f":material/{icon}:", width="stretch")
            else:
                widget = ("current" if key == view else "") + ("count" if key == "queue" else key)
                st.button(label, key=widget, width="stretch", icon=f":material/{icon}:",
                          on_click=navigate, args=(key,))
        st.space("medium")
        ui.html(f'<div class="box"><div class="sub">Execution mode</div>{ui.tag(settings.mode, "green")}'
                f'<div class="sub" style="margin-top:10px">Engine</div>{ui.tag(settings.model_label)}'
                '<div class="sub" style="margin-top:14px">Phone intake · append to app URL</div></div>')
        st.code("?view=portal", language=None)


def header(view, settings, connectors):
    subtitles = {"command": "Refunds, exceptions and approvals at a glance.",
                 "queue": "Review the evidence and authorize the next action.",
                 "history": "Inspect completed actions and print vouchers.",
                 "audit": "Compare approvals, execution records and audit events.",
                 "integrations": "Credential presence and delivery checks."}
    live = sum(item["configured"] for item in connectors)
    badges = ui.tag(settings.mode, "green") + ui.tag(settings.model_label, "amber")
    badges += ui.tag(f"{live}/{len(connectors)} Live", "green" if live else "gray")
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container():
            ui.html(f'<div class="head"><div><div class="page">{VIEWS[view]}</div>'
                    f'<div class="sub">{subtitles[view]}</div></div><div class="badges">{badges}</div></div>')
        if view == "command" and st.button("New Ticket", icon=":material/add:", type="primary"):
            new_ticket(settings)


@st.dialog("New Ticket")
def new_ticket(settings):
    ticket_form(settings, public=False)


def ticket_form(settings, public):
    defaults = st.session_state.get("sample", {}) if public else {}
    with st.form("ticket"):
        text = st.text_area("Customer complaint", defaults.get("text", ""), height=100)
        columns = st.columns(2)
        fields = {key: columns[index % 2].text_input(label, defaults.get(key, ""))
                  for index, (key, label) in enumerate(FIELDS.items()) if not public or key != "capture_id"}
        if st.form_submit_button("Submit ticket", type="primary", width="stretch"):
            try:
                ticket_id = submit(settings, fields | {"text": text}, portal=public)
            except ValueError as error:
                st.error(str(error))
            else:
                if public:
                    st.session_state["receipt"] = ticket_id
                    st.session_state.pop("sample", None)
                else:
                    navigate("queue", ticket_id)
                st.rerun()


def render_portal(settings):
    with st.container(key="portal"):
        ui.brand()
        st.title("Customer Portal")
        if ticket_id := st.session_state.get("receipt"):
            st.success("Request received and awaiting review")
            st.code(ticket_id, language=None)
            ui.stepper()
            if st.button("Submit another request"):
                del st.session_state["receipt"]
                st.rerun()
            return
        st.caption("Start with an example or enter your own request.")
        scenario = st.pills("Examples", [SCENARIOS[i] for i in (0, 1, 3, 4)], label_visibility="collapsed")
        if scenario != st.session_state.get("last_example"):
            st.session_state["last_example"] = scenario
            st.session_state["sample"] = demo_tickets(scenario, settings)[0] if scenario else {}
        ticket_form(settings, True)


def complete_review(settings, ticket_id, action, reviewer, note="", **edits):
    try:
        status = review_ticket(settings, ticket_id, action, reviewer, note, **edits)
    except ValueError as error:
        st.error(str(error))
        return
    st.session_state.update(notice="Review recorded.", review_status=status)
    st.rerun()


@st.dialog("Review changes")
def edit_review(settings, ticket, reviewer, reject):
    with st.form("decision"):
        edits = {}
        note = ""
        if reject:
            note = st.text_area("Reviewer note (required)")
        else:
            if ticket["route"] == "REFUND":
                edits["amount"] = st.text_input("Refund amount", ticket["details"]["extracted"]["amount"])
            edits["reason"] = st.text_input("Action reason", ticket["staged"]["reason"])
            edits["reply"] = st.text_area("Customer reply", ticket["staged"]["reply"])
        if st.form_submit_button("Confirm rejection" if reject else "Confirm edited approval", type="primary"):
            complete_review(settings, ticket["id"], "REJECT" if reject else "EDIT_AND_APPROVE", reviewer, note, **edits)


def render_queue(settings):
    tickets = db.queue(settings.db_path)
    if not tickets:
        st.info("No tickets are awaiting review.")
        return
    queue, detail = st.columns([32, 68])
    with queue:
        ui.html(f'<div class="section">{len(tickets)} awaiting review</div>')
        selected = next((t for t in tickets if t["id"] == st.session_state.get("ticket")), tickets[0])
        for ticket in tickets:
            fields, route = ticket["details"]["extracted"], ticket["route"]
            key = ("ticketactive" if ticket == selected else "ticket") + ticket["id"]
            color = ui.COLORS[ui.TONES.get(route, "gray")]
            ui.html(f'<style>.st-key-{key}{{--stripe:{color}}}</style>')
            amount = ui.money(fields["amount"], fields["currency"])
            model = fields["product_model"] or "Model missing"
            model = "".join(char for char in model if char.isalnum() or char in " .-")
            label = (f"`{ticket['id'][:8]}` · **{route}** · `{amount}`  \n"
                     f"● Pending · {model} · {ui.risk(route)[0]}")
            st.button(label, width="stretch", key=key, on_click=navigate, args=("queue", ticket["id"]))
    with detail, st.container(key="detail"):
        render_ticket(settings, selected)


def gate(check):
    if check["passed"]:
        label, tone = "Pass", "green"
    elif check["code"] in ("REQUIRED_IDS", "PURCHASE_DATE") or "MISSING" in check["detail"]:
        label, tone = "Missing", "amber"
    elif check["code"] in ("CONFIDENCE", "CLEAR_INTENT"):
        label, tone = "Warn", "amber"
    else:
        label, tone = "Fail", "rose"
    title = check["code"].replace("_", " ").title()
    return (f'<div class="gate {tone}">{ui.tag(label, tone)} {escape(title)}'
            f'<div class="sub">{escape(check["detail"])}</div></div>')


def render_ticket(settings, ticket):
    fields, staged = ticket["details"]["extracted"], ticket["staged"]
    route = ticket["route"]
    amount = ui.money(fields["amount"], fields["currency"], True)
    ui.html(f'<div class="head"><div class="row"><b class="mono">#{ticket["id"][:8]}</b>'
            f'{ui.tag(route)}{ui.tag(*ui.risk(route))}{ui.tag(staged["mode"])}</div>'
            f'<div class="amount">{amount}</div></div>')
    ui.stepper()
    reviewer = st.text_input("Reviewer name", placeholder="Reviewer name", label_visibility="collapsed", key="reviewer")
    with st.container(horizontal=True):
        with st.container(key="approve", width="content"):
            if st.button("Approve", type="primary", icon=":material/check:"):
                complete_review(settings, ticket["id"], "APPROVE", reviewer)
        if st.button("Edit & Approve", icon=":material/edit:"):
            edit_review(settings, ticket, reviewer, False)
        with st.container(key="reject", width="content"):
            if st.button("Reject", icon=":material/close:"):
                edit_review(settings, ticket, reviewer, True)
    checks = sorted(ticket["details"]["checks"], key=lambda check: check["passed"])
    failed = [check for check in checks if not check["passed"]]
    passed = len(checks) - len(failed)
    overview, gates, payload = st.tabs(["Overview", f"Policy Gates ({passed}/{len(checks)})", "Payload & Idempotency"])
    with overview:
        for check in failed:
            ui.html(gate(check))
        ui.html(f'<div class="inset">{escape(ticket["input"]["text"])}</div>')
        values = {**fields, "amount": amount if fields["amount"] else None}
        cells = "".join(f'<div><small>{label}</small><span class="mono">{escape(str(values[key]))}</span></div>'
                        if values[key] else f'<div><small>{label}</small><span class="sub">Not assigned</span></div>'
                        for key, label in FIELDS.items())
        ui.html(f'<div class="meta">{cells}</div>')
        ui.html(f'<div class="box"><div class="head"><b>Analysis summary</b>{ui.tag(fields["confidence"] + " confidence", "sky")}</div>'
                f'<small>{escape(fields["source"])}</small><div>{escape(fields["reason"])}</div></div>')
        if fields["flags"]:
            st.caption(" · ".join(fields["flags"]))
    with gates:
        ui.html(ui.tag(f"{passed} of {len(checks)} checks passed", "rose" if failed else "green"))
        ui.html('<div class="gates">' + "".join(gate(check) for check in checks) + '</div>')
    with payload:
        st.caption(staged["mode"] + " · " + (staged["target"] or "No outbound payment call"))
        st.code(staged["idempotency_key"], language=None)
        st.json(staged)


def render_history(tickets, executions):
    ui.metrics([("Execution records", len(executions), "All execution records", "sky"),
                ("Simulated", sum(e["status"] == "SIMULATED" for e in executions), "Local actions", "green"),
                ("Rejected", sum(t["status"] == "REJECTED" for t in tickets), "Reviewer decisions", "rose")])
    filters = st.columns(3)
    start = filters[0].date_input("Start date (IST)", value=None)
    end = filters[1].date_input("End date (IST)", value=None)
    statuses = filters[2].multiselect("Status", reports.FINAL_STATUSES, placeholder="All statuses") or reports.FINAL_STATUSES
    if start and end and start > end:
        st.error("Start date must be on or before end date.")
        return
    rows = reports.history(tickets, executions, start, end, statuses)
    if not rows:
        st.info("No execution or rejection rows match the filters.")
        return
    by_id = {t["id"]: t for t in tickets}
    body = []
    for row in rows:
        ticket = by_id[row["ticket_id"]]
        action = ticket["approved"] or ticket["staged"]
        amount = ui.totals([action["payload"]]) if row["route"] == "REFUND" else "N/A"
        body.append(f'<div class="feedrow"><b class="mono">{ticket["id"][:8]}</b>'
                    f'<small class="mono">{display_timestamp(row["created_at"])}</small>{ui.tag(row["route"])}'
                    f'{ui.tag(row["status"])}<span class="mono">{amount}</span>{ui.tag(row["lock"])}</div>'
                    f'<div class="sub">{row["mode"]}</div>')
    ui.html('<div class="box">' + "".join(body) + '</div>')
    options = {row["ticket_id"]: f"{row['status']} · {row['ticket_id'][:12]}" for row in rows}
    ticket_id = st.selectbox("Action voucher", options, format_func=options.get)
    ticket = next(item for item in tickets if item["id"] == ticket_id)
    execution = next((item for item in executions if item["ticket_id"] == ticket_id), None)
    html = reports.voucher(ticket, execution)
    preview = html.replace("</style>", "body{background:#0f1522;color:#f1f5f9;font-size:14px;margin:0 auto}"
                           "dl{grid-template-columns:minmax(80px,28%) 1fr;border-color:#334155}dt{color:#94a3b8}"
                           "dd{font-family:monospace}</style>")
    st.iframe(preview, height=470)
    st.download_button("Download printable HTML", html, f"action-{ticket_id}.html", "text/html")


def downloads(name, rows, fields=None):
    csv_button, json_button = st.columns(2)
    csv_button.download_button("Export CSV", reports.csv_export(rows, fields), f"{name}.csv", "text/csv")
    json_button.download_button("Export JSON", db.encode(rows), f"{name}.json", "application/json")


def render_audit(tickets, executions, audit, events):
    issues = reports.reconcile(tickets, executions, audit)
    approvals = [t["approved"]["payload"] for t in tickets if t["approval_status"] == "APPROVED" and t["approved"]]
    completed = [e["payload"] for e in executions if e["status"] in ("SIMULATED", "EXECUTED")]
    audited = [r["details"]["payload"] for r in audit if r["action"] in ("SIMULATED", "EXECUTED") and "payload" in r["details"]]
    if issues:
        st.error(f"MISMATCH DETECTED · {len(issues)} findings")
        st.dataframe(issues, hide_index=True)
    else:
        st.success("RECONCILED")
    ui.metrics([(label, len(items), ui.totals(items), tone) for label, items, tone in
                (("Approved", approvals, "sky"), ("Executed incl. simulations", completed, "green"),
                 ("Audited", audited, "green"))])
    downloads("reconciliation", issues, ["ticket_id", "finding", "detail"])
    st.subheader("Audit timeline")
    if audit:
        timeline = []
        for row in reversed(audit):
            tone = ui.TONES.get(row["action"], "sky")
            timeline.append(f'<div class="event {tone}"><div class="head"><div class="row">{ui.tag(row["action"], tone)}'
                            f'<span class="mono">{row["ticket_id"][:8]}</span>{escape(row["actor"])}</div>'
                            f'<time class="sub">{display_timestamp(row["created_at"])}</time></div>'
                            f'<div class="sub">{escape(row["reason"])}</div></div>')
        ui.html('<div class="box">' + "".join(timeline) + '</div>')
    else:
        st.info("The audit timeline is empty.")
    downloads("audit", audit, ["id", "ticket_id", "actor", "action", "before_state", "after_state",
                              "reason", "details", "created_at"])
    st.subheader("Integration delivery")
    if events:
        st.dataframe([row | {"created_at": display_timestamp(row["created_at"])} for row in events], hide_index=True)
    else:
        st.info("No integration delivery attempts recorded.")



def render_command(settings, tickets, executions, events):
    labels = ("Awaiting human review", "Executions and rejections", "Pending refunds only",
              "Approved refunds only", "Manual review required", "Unsuccessful deliveries")
    metrics = reports.kpis(tickets, executions, events, settings.currency)
    tones = ("amber", "green", "sky", "green", "rose", "rose" if metrics["Failed integrations"] else "gray")
    ui.metrics([(label, str(value).removeprefix(settings.currency + " ") if reports.currency_label(settings.currency)
                 else value, helper, tone) for (label, value), helper, tone in zip(metrics.items(), labels, tones)])
    decisions, values, failures = reports.analytics(tickets, settings.currency)
    charts = [
        [{"label": row["decision"], "value": row["count"], "display": str(row["count"]),
          "color": ui.COLORS[ui.TONES.get(row["decision"], "gray")]} for row in decisions],
        [{"label": row["stage"], "value": row["amount"], "display": ui.money(row["amount"], row["currency"]),
          "color": ui.COLORS["green" if row["stage"] == "Approved" else "sky"]} for row in values],
        [{"label": row["reason"], "value": row["count"], "display": str(row["count"]),
          "color": ui.COLORS["amber" if row["reason"] == "Required Ids" else "rose"]} for row in failures],
    ]
    for index, (column, title) in enumerate(zip(st.columns(3), ("Decisions", "Staged vs. approved", "Policy exceptions"))):
        with column:
            ui.bars(title, charts[index], index)
    pending = [t for t in tickets if t["status"] == "PENDING_APPROVAL"]
    with st.container(key="feed"):
        ui.html(f'<div class="head"><span class="section">Priority Review Feed</span>{ui.tag(f"{len(pending)} pending", "amber")}</div>')
        if not pending:
            st.caption("All requests reviewed.")
        for ticket in sorted(pending, key=lambda t: t["route"] != "ESCALATE")[:5]:
            fields, route = ticket["details"]["extracted"], ticket["route"]
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container():
                    ui.html(f'<div class="feedrow"><span class="mono">#{ticket["id"][:8]}</span>'
                            f'<div>{escape(fields["product_model"] or "Model missing")}<small>{escape(fields["customer_email"])}</small></div>'
                            f'{ui.tag(route)}{ui.tag(*ui.risk(route))}<b class="mono">{ui.money(fields["amount"], fields["currency"])}</b>'
                            f'<small>{ui.age(ticket["created_at"])}</small></div>')
                st.button("Review →", key="feed" + ticket["id"], on_click=navigate, args=("queue", ticket["id"]))
    with st.expander("Settings / Demo"):
        st.caption("Reset archives only seeded tickets and starts a fresh set of five.")
        if st.button("Reset Demo Data"):
            run_action(lambda: demo.seed_if_empty(settings, reset=True), "Demo data reset.")
        columns = st.columns(2)
        for index, scenario in enumerate(SCENARIOS):
            if columns[index % 2].button(scenario, width="stretch"):
                run_action(lambda: demo.seed_scenario(settings, scenario), "Demo ticket added.")


def render_integrations(settings, connectors):
    with st.expander("Streamlit Secrets · TOML template"):
        keys = dict.fromkeys(key for item in connectors for key in item["keys"])
        st.code('[secrets]\nEXECUTION_MODE = "SIMULATED"\nOPERATOR_ACCESS_CODE = "<replace>"\n' +
                "\n".join(f'{key} = ""' for key in keys), language="toml")
    st.caption("Configuration badges show credential presence. Test pings verify delivery.")
    columns = st.columns(2)
    for index, item in enumerate(connectors):
        name = item["name"]
        with columns[index % 2], st.container(key=f"connector{index}"):
            state = ui.tag("Configured", "green") if item["configured"] else ui.tag("Not configured")
            ui.html(f'<div class="head"><b>{name}</b>{state}</div><div class="sub">{item["mode"]}</div>')
            ui.html('<div class="badges mono">' + "".join(ui.tag(key) for key in item["keys"]) + '</div>')
            if name in ("Slack", "Notion") and st.button(f"Send Test Ping · {name}", disabled=not item["configured"]):
                status, detail, _ = integrations.ping(settings, name)
                show_result = st.success if status == "SENT" else st.error
                show_result(detail)
            if name == "Gmail" and settings.email_enabled:
                if st.button("Check port reachability"):
                    for result in email_reader.health(settings):
                        st.text(result)
                if st.button("Verify SMTP sign-in"):
                    try:
                        st.info(email_reader.verify_smtp(settings))
                    except ValueError as error:
                        st.error(str(error))
                if st.button("Fetch latest unread email", disabled=not item["configured"]):
                    try:
                        raw = email_reader.fetch_latest_customer_email(settings)
                        if raw:
                            run_action(lambda: submit(settings, raw), "Gmail ticket submitted for review.")
                        else:
                            st.info("No unread email in the Gmail inbox.")
                    except ValueError as error:
                        st.error(str(error))


def main():
    st.set_page_config(page_title="Operations Command Center", layout="wide")
    ui.html(ui.CSS)
    try:
        settings = get_settings(st.secrets)
    except ValueError as error:
        st.error(str(error))
        return
    view = resolve_view(st.query_params.get("view"))
    if view == "portal":
        render_portal(settings)
        return
    if settings.operator_code and st.session_state.get("operator_code") != settings.operator_code:
        st.title("Operations Command Center")
        with st.form("operator"):
            code = st.text_input("Operator access code", type="password")
            if st.form_submit_button("Unlock dashboard", type="primary"):
                if compare_digest(code.encode(), settings.operator_code.encode()):
                    st.session_state["operator_code"] = settings.operator_code
                    st.rerun()
                else:
                    st.error("Incorrect access code.")
        st.link_button("Open Customer Portal", "?view=portal")
        return

    db.initialize(settings.db_path)
    demo.seed_if_empty(settings)
    tickets, executions, audit, events = reports.report_data(settings.db_path)
    connectors = get_integration_status(settings)
    sidebar(settings, view, sum(t["status"] == "PENDING_APPROVAL" for t in tickets))
    header(view, settings, connectors)
    with st.container(key="smallnav"):
        destination = st.selectbox("Navigation", list(VIEWS), index=list(VIEWS).index(view),
                                   format_func=VIEWS.get, label_visibility="collapsed", key=f"jump-{view}")
        if destination != view:
            navigate(destination)
            st.rerun()
    if notice := st.session_state.pop("notice", None):
        status = st.session_state.pop("review_status", None)
        show_notice = st.warning if status == "FAILED" else st.success
        show_notice(f"{notice} {status}" if status else notice)
    if view == "command":
        render_command(settings, tickets, executions, events)
    elif view == "queue":
        render_queue(settings)
    elif view == "history":
        render_history(tickets, executions)
    elif view == "audit":
        render_audit(tickets, executions, audit, events)
    else:
        render_integrations(settings, connectors)


if __name__ == "__main__":
    main()





