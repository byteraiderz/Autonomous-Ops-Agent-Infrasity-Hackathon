"""Visual components shared across the OpsDesk views."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from html import escape

import altair as alt
import streamlit as st

from executor import refund_amount
from reports import currency_label

COLORS = {"green": "#10B981", "sky": "#38BDF8", "amber": "#F59E0B", "rose": "#F43F5E", "gray": "#64748B"}
TONES = {"REFUND": "green", "REPLACEMENT": "sky", "ASK_INFO": "amber", "ESCALATE": "rose",
         "REJECTED": "rose", "FAILED": "rose", "EXECUTED": "green", "SIMULATED": "sky"}
CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700&display=swap');
:root{--line:rgba(148,163,184,.10);--card:#0F1522;--inset:#141C2B;--sub:#94A3B8;--mono:'JetBrains Mono',Consolas,monospace}
.stApp,.stApp p,.stApp button,.stApp input,.stApp textarea,.stApp h1,.stApp h2,.stApp h3{
font-family:Inter,system-ui,sans-serif;font-variant-numeric:tabular-nums}
.stApp{background:radial-gradient(ellipse at 50% 0%,rgba(16,185,129,.06),transparent 55%),#080B12;color:#F1F5F9}
#MainMenu,footer,[data-testid=stToolbar],[data-testid=stDecoration]{display:none}
header[data-testid=stHeader]{background:transparent;height:2rem;pointer-events:none}
header button,[data-testid=stExpandSidebarButton]{pointer-events:auto}
.block-container{max-width:1520px;padding:2rem clamp(18px,3vw,54px) 3rem}
[data-testid=stSidebar]{background:#0C101A;border-right:1px solid var(--line)}
[data-testid=stSidebarUserContent]{padding:2rem 1rem}
[data-testid=stSidebar] [data-testid=stVerticalBlock]{gap:6px}
[data-testid=stSidebar] :is(button,a)[data-testid*=BaseButton]{justify-content:flex-start;border:0;border-radius:8px;
background:transparent;color:var(--sub);padding:10px 12px;gap:10px}
[data-testid=stSidebar] :is(button,a) p{font-size:13px;font-weight:500}
[data-testid=stSidebar] :is(button,a):hover{background:#141C2B!important;color:#F1F5F9!important}
[data-testid=stSidebar] [class*=st-key-current] button{box-shadow:inset 3px 0 #10B981;background:rgba(16,185,129,.1)!important;color:#34D399!important}
[data-testid=stSidebar] .st-key-count button:after,[data-testid=stSidebar] .st-key-currentcount button:after{
content:var(--pending);margin-left:auto;background:#1c3034;color:#63e5bb;font:600 11px var(--mono);border-radius:6px;padding:2px 6px}
.brand{display:flex;align-items:center;gap:11px;margin:0 6px 18px;font-weight:700;font-size:20px;letter-spacing:-.6px}
.brand small{display:block;font-size:11px;color:var(--sub);font-weight:400;letter-spacing:0}
.eyebrow,.navgroup{font-size:11px;text-transform:uppercase;letter-spacing:1.15px;color:var(--sub);font-weight:600}
.navgroup{margin:22px 12px 5px;font-size:10px}
.mono,.stApp code,.stApp pre,.stApp table,.stApp time{font-family:var(--mono);font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.box,[data-testid=stForm],[data-testid=stVerticalBlockBorderWrapper],.st-key-detail,.st-key-feed,[class*=st-key-connector]{
background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;transition:border-color .18s}
.box:hover,.st-key-detail:hover,[class*=st-key-connector]:hover{border-color:rgba(148,163,184,.22)}
[data-baseweb=input],[data-baseweb=textarea],.stApp pre,[data-baseweb=select]>div{background:var(--inset)!important;border-color:var(--line)!important}
.stApp :is(button,a)[data-testid*='primary' i],.stApp :is(button,a)[data-testid*='primary' i] *{background-color:#10B981!important;color:#041510!important;font-weight:600}
.stApp button,.stApp a[data-testid*=BaseButton]{border-color:var(--line);border-radius:9px}
.st-key-approve button p:after{content:" & Execute"}
.st-key-reject button{border-color:#713047;color:#fb7185;background:#281623}
.st-key-portal{max-width:670px;margin:auto}
.stApp h1,.page{font-weight:700;font-size:27px;letter-spacing:-1px;line-height:1.25}
.sub,.box small,.meta small{font-size:12px;color:var(--sub);line-height:1.6}
.row,.badges,.head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.head{justify-content:space-between;gap:12px}
.green{--c:#34D399;--bg:rgba(16,185,129,.12)}
.sky{--c:#38BDF8;--bg:rgba(56,189,248,.12)}
.amber{--c:#F59E0B;--bg:rgba(245,158,11,.12)}
.rose{--c:#fb7185;--bg:rgba(244,63,94,.12)}
.gray{--c:#94A3B8;--bg:rgba(148,163,184,.1)}
.tag{display:inline-flex;align-items:center;gap:6px;color:var(--c);background:var(--bg);border-radius:6px;padding:4px 8px;
font-size:10.5px;font-weight:600;letter-spacing:.15px;overflow-wrap:anywhere;max-width:100%}
.tag:before{content:"";height:6px;width:6px;flex:none;background:var(--c);border-radius:50%}
.grid,.meta,.gates{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.gates{grid-template-columns:repeat(2,minmax(0,1fr))}
.metric{padding:15px 18px}
.metric b,.amount{font:600 26px var(--mono);letter-spacing:-1px;display:block;margin:4px 0;overflow-wrap:anywhere}
.metric .icon{background:var(--bg);color:var(--c);padding:5px;border-radius:8px;display:flex}
.metric .eyebrow:before{content:"";display:inline-block;width:6px;height:6px;background:var(--c);border-radius:50%;margin:0 8px 1px 0}
.section{font-size:15px;letter-spacing:-.25px;font-weight:600}
[class*=st-key-chart]{border:1px solid var(--line);background:var(--card);padding:15px;border-radius:14px}
[class*=st-key-chart] [data-testid=stVerticalBlock]{gap:5px}
.feedrow{display:grid;grid-template-columns:.8fr 1.8fr 1fr 1fr 1fr .7fr;gap:10px;align-items:center;font-size:12px;padding:7px 0;overflow-wrap:anywhere}
.feedrow small{display:block;color:var(--sub)}
.feedrow .tag{justify-self:start}
[class*=st-key-ticket] button{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--stripe);
text-align:left;justify-content:flex-start;padding:15px;border-radius:12px}
[class*=st-key-ticket] button p{font-size:12px;line-height:2;color:#cbd5e1;overflow-wrap:anywhere}
[class*=st-key-ticket] button strong{color:var(--stripe);font-size:11px}
[class*=st-key-ticket] button code{font-size:12px;background:transparent;padding:0;color:#f1f5f9}
[class*=st-key-ticketactive] button{background:#1a2537;border-top-color:#344259}
.steps{display:flex;padding:14px 0 4px}
.step{flex:1;position:relative;text-align:center;font-size:11px;color:#94a3b8}
.step i{display:grid;place-items:center;font:700 12px Inter,system-ui;margin:0 auto 7px;border-radius:50%;height:21px;width:21px;border:2px solid #334155;position:relative;background:var(--card)}
.step:not(:last-child):before{content:"";position:absolute;top:10px;left:50%;width:100%;height:2px;background:#293548}
.step.done:before,.step.done i{background:#10b981;border-color:#10b981;color:#041510}
.step.active i{color:#34d399;border-color:#10b981;animation:pulse 2s infinite}
.step.active{color:#34d399}
@keyframes pulse{50%{box-shadow:0 0 0 5px #10b98125}}
@media(prefers-reduced-motion:reduce){.step.active i{animation:none}}
.inset,.meta>div,.gate{background:#141c2b;border-radius:10px;padding:12px;overflow-wrap:anywhere;font-size:13px}
.inset{white-space:pre-wrap;line-height:1.7;border-left:3px solid #38bdf8}
.meta small{display:block;margin-bottom:5px}
.gate{border-left:2px solid var(--c)}
.gate .sub{margin-top:7px}
.event{padding:12px 14px;border-left:2px solid #28354b;position:relative;font-size:13px;overflow-wrap:anywhere}
.event:before{content:"";position:absolute;top:19px;left:-5px;width:8px;height:8px;border-radius:50%;background:var(--c)}
.stApp [data-testid=stCodeBlock] pre{font:12px var(--mono)}
@media(max-width:1050px){.feedrow{grid-template-columns:repeat(3,1fr)}.meta{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:740px){.block-container{padding:2.4rem 16px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}
.gates{grid-template-columns:1fr}.metric{padding:12px}.metric b,.amount{font-size:20px}.feedrow{grid-template-columns:repeat(2,1fr)}
.step{font-size:10px}.st-key-detail{padding:12px}.page{font-size:24px}.tag{font-size:10px}}
[data-testid=stSidebar] [data-testid=stSidebarUserContent]{padding:0 1rem 1rem}
[data-testid=stSidebar] [data-testid=stSidebarHeader]{height:42px;padding:0 1rem}
.stApp [data-testid=stFormSubmitButton] button[kind=primary],.stApp button[kind=primary] p{color:#041510!important}
.st-key-smallnav{display:none}
[data-testid=stSidebar] a[href*="view=portal"]{background:transparent;border:0;color:var(--sub);justify-content:flex-start;padding:10px 12px}
.grid{margin-bottom:14px}
[data-baseweb=tag],[data-baseweb=tag] *{background:#15332e!important;color:#65e6bd!important}
@media(max-width:850px){.st-key-smallnav{display:block}.metric .icon{display:none}
[class*=st-key-ticket] button{padding:7px 10px}
[class*=st-key-ticket] button p{line-height:1.5}
.st-key-detail [data-baseweb=tab] p{font-size:11px}
.st-key-detail [data-baseweb=tab-list]{gap:9px}
.st-key-detail .amount{font-size:18px}
.st-key-detail .head{gap:4px}}
</style>
"""


def html(markup):
    if "<svg" in markup:
        st.markdown(markup, unsafe_allow_html=True)
    else:
        st.html(markup)


def tag(label, tone=None):
    tone = tone or TONES.get(label, "gray")
    return f'<span class="tag {tone}">{escape(str(label))}</span>'


def brand():
    html('<div class="brand"><svg width="35" height="35" viewBox="0 0 36 36">'
         '<path fill="#10b981" d="M18 1 35 10 18 19 1 10Z M1 16 18 25 35 16V24L18 34 1 24Z"/>'
         '</svg><div>OpsDesk ' + tag("v2", "green") + '<small>Autonomous Refund &amp; Triage</small></div></div>')


def risk(route):
    return {"ESCALATE": ("High risk", "rose"), "ASK_INFO": ("Missing info", "amber"),
            "UNKNOWN": ("Manual review", "amber")}.get(route, ("Standard", "gray"))


def money(value, code, show_code=False):
    if value is None:
        return "Not assigned"
    symbol = currency_label(code)
    suffix = f" {code}" if show_code or not symbol else ""
    return f"{symbol}{Decimal(value):,.2f}{suffix}"


def age(timestamp):
    seconds = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)).total_seconds()))
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def stepper():
    labels = ("Received", "Analyzed", "Pending approval", "Executed")
    steps = "".join(f'<div class="step {state}"><i>{icon}</i>{label}</div>'
                    for label, state, icon in zip(labels, ("done", "done", "active", ""), ("✓", "✓", "●", "")))
    html(f'<div class="steps">{steps}</div>')


def metrics(items):
    icons = ("M12 6v6l4 2 M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0",
             "M4 12l5 5L20 6", "M3 5h18v14H3z M3 9h18 M6 15h4", "M4 17l6-6 4 4 7-9 M15 6h6v6",
             "M12 3 2 21h20Z M12 9v5 M12 17v1", "M4 4l16 16 M20 4 4 20")
    cards = []
    for (label, value, helper, tone), path in zip(items, icons):
        cards.append(f'<div class="box metric {tone}"><div class="head"><span class="eyebrow">{escape(label)}</span>'
                     f'<span class="icon"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                     f'stroke-width="2" stroke-linecap="round"><path d="{path}"/></svg></span></div>'
                     f'<b>{escape(str(value))}</b><small>{escape(helper)}</small></div>')
    html('<div class="grid">' + "".join(cards) + '</div>')


def bars(title, data, key):
    with st.container(key=f"chart{key}"):
        html(f'<div class="section">{title}</div>')
        if not data:
            st.caption("No failed checks")
            return
        maximum = max(row["value"] for row in data) or 1
        base = alt.Chart(alt.Data(values=data)).encode(
            x=alt.X("value:Q", axis=None, scale=alt.Scale(domain=[0, maximum * (1.75 if key == 1 else 1.24)])),
            y=alt.Y("label:N", sort=None, axis=alt.Axis(title=None, domain=False, ticks=False, labelPadding=9,
                                                       labelColor="#94A3B8", labelLimit=125, labelFontSize=11)),
            tooltip=["label:N", "display:N"])
        chart = base.mark_bar(size=11, cornerRadiusEnd=6).encode(color=alt.Color("color:N", scale=None))
        labels = base.mark_text(align="left", dx=5, color="#F1F5F9", fontSize=11).encode(text="display:N")
        st.altair_chart((chart + labels).properties(height=max(114, len(data) * 24), background="transparent")
                        .configure_view(stroke=None), theme=None, width="stretch")


def totals(payloads):
    amounts = defaultdict(Decimal)
    for payload in payloads:
        amount, code = refund_amount(payload)
        if amount:
            amounts[code] += Decimal(amount)
    return " · ".join(money(value, code, True) for code, value in amounts.items()) or "No refund value"





