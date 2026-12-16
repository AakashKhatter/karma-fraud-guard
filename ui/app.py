"""Karma Fraud-Guard demo dashboard.

Owner: Person D.

    python cognee_client.py load      # optional: the UI also loads an empty memory
    streamlit run ui/app.py

Everything shown is recalled from Cognee on each run. The source JSON files are
read only when Cognee's memory is empty, to load them into it (the same step as
`cognee_client.py load`, for hosts such as Streamlit Community Cloud where
nothing runs before the app); they are never scored directly. Only one process
can open the store, so stop the UI before using cognee_client.py from a terminal.
"""

import json
import os
import sys
from datetime import date
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Holds made against the earlier data format stay in state/actions.db, untouched.
os.environ.setdefault("KARMA_ACTIONS_DB", str(ROOT / "state" / "actions_v2.db"))

import cognee_client
import karma

COLORS = {"Account": "#bfdbfe", "Address": "#bbf7d0", "IPAddress": "#ddd6fe",
          "PaymentMethod": "#fde68a", "RefundEvent": "#e5e7eb"}


def graph_dot(snapshot: dict, account_id: str) -> str:
    """The selected account, the accounts linked to it, and everything they use."""
    me = f"Account:{account_id}"
    group = {me}
    for e in snapshot["edges"]:
        if e["inferred"] and me in (e["source"], e["target"]):
            group |= {e["source"], e["target"]}
    edges = [e for e in snapshot["edges"] if e["source"] in group
             and (not e["inferred"] or e["target"] in group)]
    used = group | {e["target"] for e in edges}
    q = json.dumps
    lines = ["digraph {", "rankdir=LR; bgcolor=white;",
             'node [style="filled,rounded" shape=box fontname=Helvetica fontsize=11];',
             "edge [fontname=Helvetica fontsize=9 color=gray50];"]
    for n in snapshot["nodes"]:
        if n["id"] in used:
            label = n["label"]
            if n["type"] == "Account":
                label += f" ({n['properties']['account_id']})"
            border = " penwidth=3" if n["id"] == me else ""
            lines.append(f"{q(n['id'])} [label={q(label)} fillcolor={q(COLORS[n['type']])}{border}];")
    for e in edges:
        style = (" style=dashed color=red fontcolor=red dir=none constraint=false"
                 if e["inferred"] else "")
        lines.append(f"{q(e['source'])} -> {q(e['target'])} [label={q(e['type'])}{style}];")
    return "\n".join([*lines, "}"])


SOURCES = ((cognee_client.remember_accounts, "accounts_orders.json"),
           (cognee_client.remember_refunds, "refunds_tickets.json"))


def snapshot_loading_if_empty() -> tuple[dict, bool]:
    """The graph snapshot, after loading the two sources if memory is empty.

    Returns (snapshot, loaded). Loading is idempotent and skips refunds removed
    with forget_refunds(), so a store that already has data is never changed here.
    """
    try:
        return cognee_client.graph_snapshot(), False
    except cognee_client.MemoryNotLoadedError:
        with st.spinner("Cognee memory is empty: loading the two sources from data/..."):
            for remember, name in SOURCES:
                remember(json.loads((ROOT / "data" / name).read_text(encoding="utf-8")))
        return cognee_client.graph_snapshot(), True


st.set_page_config(page_title="Karma Fraud-Guard", layout="wide")
st.title("Karma Fraud-Guard")

try:
    with st.spinner("Recalling from Cognee..."):
        snapshot, loaded = snapshot_loading_if_empty()
        if loaded:
            st.info("Cognee's memory was empty, so the two sources in data/ were loaded "
                    "into it. Everything below is recalled from Cognee.")
        names = {n["properties"]["account_id"]: n["label"]
                 for n in snapshot["nodes"] if n["type"] == "Account"}
        account_id = st.selectbox("Customer account", sorted(names),
                                  format_func=lambda a: f"{a}: {names[a]}")
        evidence = cognee_client.recall(account_id)
except (RuntimeError, LookupError) as error:  # never show missing memory as a clean account
    st.error(f"No evidence available: {error}")
    st.stop()

result = karma.compute_karma(evidence)

score, decision, pending = st.columns(3)
score.metric("Karma score", f"{result.score} / 100")
decision.metric("Decision", result.band.upper())
pending.metric("Pending orders", ", ".join(result.pending_order_ids) or "None")

st.subheader("Simulate Incoming Refund")
st.caption("SYNTHETIC EVENT: a made-up, unreviewed claim, saved to Cognee memory for this demo.")
st.write(f"Current karma: **{result.score}** ({result.band.upper()})")
change = st.session_state.get("simulated")
if change and change["account_id"] == account_id:
    st.info(f"Synthetic refund {change['refund_id']} remembered. Karma before: {change['score']} "
            f"({change['band'].upper()}), after: {result.score} ({result.band.upper()}), "
            f"difference: {result.score - change['score']:+d}")
refunds = [n["properties"] for n in snapshot["nodes"] if n["type"] == "RefundEvent"]
claimed = {r["order_id"] for r in refunds}
orders = next(n["properties"]["orders"] for n in snapshot["nodes"]
              if n["id"] == f"Account:{account_id}")
order = next((o for o in orders if o["status"] != "pending" and o["order_id"] not in claimed), None)
if order is None:
    st.write("Every fulfilled order on this account already has a refund claim.")
elif st.button(f"Simulate never-arrived claim on {order['order_id']}"):
    refund_id = f"R{max([900, *(int(r['refund_id'][1:]) for r in refunds)]) + 1}"
    cognee_client.remember_refund({
        "refund_id": refund_id, "account_id": account_id, "order_id": order["order_id"],
        "timestamp": date.today().isoformat(), "reason": "Item never arrived",
        "outcome": "PENDING", "amount": order["amount"],
        "support_message": "SYNTHETIC demo event: customer says the order never arrived."})
    st.session_state["simulated"] = {"account_id": account_id, "refund_id": refund_id,
                                     "score": result.score, "band": result.band}
    st.rerun()  # recalls from Cognee again, so every section shows the new evidence

st.subheader("Why")
if result.deductions:
    st.table([{"Points": f"{-d.points:+d}", "Reason": d.detail} for d in result.deductions])
else:
    st.write("No deductions: no refunds and no risky links recalled.")

st.subheader("Order action")
if result.should_hold:
    if st.button("Hold pending orders", type="primary"):
        action = karma.enforce(result)
        st.success(f"Account flagged. Held: {', '.join(action.order_ids) or 'no pending orders'}")
else:
    st.write("No hold needed for this account.")
held = [o for o in karma.list_held_orders() if o["account_id"] == account_id]
if held:
    st.table([{"Held order": o["order_id"], "Karma": o["karma"], "Held at": o["held_at"]}
              for o in held])

left, right = st.columns(2)
with left:
    st.subheader("Historical refunds")
    if evidence["refunds"]:
        st.dataframe(evidence["refunds"], hide_index=True)
    else:
        st.write("No refunds in memory.")
with right:
    st.subheader("Linked accounts")
    if evidence["linked_accounts"]:
        st.dataframe([{"account": k["account_id"], "name": names.get(k["account_id"], ""),
                       "shares": ", ".join(k["shared"]), "refunds": len(k["refunds"])}
                      for k in evidence["linked_accounts"]], hide_index=True)
        st.caption("A shared identifier suggests a possible connection. It is not proof of fraud.")
    else:
        st.write("No linked accounts.")

st.subheader("Knowledge graph")
st.graphviz_chart(graph_dot(snapshot, account_id))
st.caption("Dashed red lines are inferred SHARES_* links.")
