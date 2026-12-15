"""Cognee smoke test: remember, then recall from a separate Python process.

Owner: Person B. Not collected by the unit tests (no test_ prefix).

    python tests/smoke_cognee.py            # full check, each step in its own process
    python tests/smoke_cognee.py recall     # recall only: never ingests anything
    python tests/smoke_cognee.py reset      # delete the smoke-test storage

Isolation: uses its own dataset (karma_smoke_test) and its own storage root
(state/cognee_smoke, gitignored), so it cannot touch the demo datasets.

No LLM or API key is needed. Our records are already structured, so instead of
cognee.remember() (which has a model extract the graph from text) this stores
each record with cognee.add() and writes the agreed ontology with a custom
pipeline. Reads go through cognee.recall() with a pinned CYPHER query.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "state" / "cognee_smoke"
DATASET = "karma_smoke_test"

# Must be set before cognee is imported.
os.environ["COGNEE_LOGS_DIR"] = str(STORE / "logs")
os.environ.setdefault("LOG_LEVEL", "ERROR")
os.environ.setdefault("TELEMETRY_DISABLED", "1")

# Fictional. SMOKE-A and SMOKE-B share a card; SMOKE-C is unrelated.
RECORDS = [
    {"account_id": "SMOKE-A", "address": "SMOKE-ADDR-1", "ip": "192.0.2.1", "payment": "SMOKE-PM-1",
     "refunds": [{"refund_id": "SMOKE-RF-1", "reason": "item_never_arrived",
                  "status": "denied", "created_at": "2026-12-01"}]},
    {"account_id": "SMOKE-B", "address": "SMOKE-ADDR-2", "ip": "192.0.2.2", "payment": "SMOKE-PM-1",
     "refunds": []},
    {"account_id": "SMOKE-C", "address": "SMOKE-ADDR-3", "ip": "192.0.2.3", "payment": "SMOKE-PM-3",
     "refunds": []},
]


def load_cognee():
    import cognee

    # Set after import: cognee loads .env on import and lets it override the
    # environment, which could otherwise point this test at the demo storage.
    cognee.config.system_root_directory(str(STORE / "system"))
    cognee.config.data_root_directory(str(STORE / "data"))
    os.environ["ALLOW_CYPHER_QUERY"] = "true"
    return cognee


async def remember() -> None:
    cognee = load_cognee()
    from cognee.infrastructure.engine import DataPoint, Edge
    from cognee.infrastructure.files.utils.open_data_file import open_data_file
    from cognee.modules.pipelines.tasks.task import Task
    from cognee.tasks.ingestion.data_item import DataItem
    from cognee.tasks.storage import add_data_points

    def meta() -> dict:
        # identity_fields makes the node id deterministic, so two accounts that
        # name the same card point at one PaymentMethod node.
        return {"index_fields": [], "identity_fields": ["name"]}

    class Address(DataPoint):
        name: str
        metadata: dict = meta()

    class IPAddress(DataPoint):
        name: str
        metadata: dict = meta()

    class PaymentMethod(DataPoint):
        name: str
        metadata: dict = meta()

    class RefundEvent(DataPoint):
        name: str
        reason: str
        status: str
        refunded_on: str
        metadata: dict = meta()

    class Account(DataPoint):
        name: str
        uses_address: tuple[Edge, Address]
        uses_ip: tuple[Edge, IPAddress]
        uses_payment: tuple[Edge, PaymentMethod]
        requested: tuple[Edge, list[RefundEvent]] | None = None
        metadata: dict = meta()

    async def to_ontology(items: list) -> list[DataPoint]:
        accounts = []
        for item in items:
            async with open_data_file(item.raw_data_location, mode="r", encoding="utf-8") as f:
                r = json.loads(f.read())
            refunds = [RefundEvent(name=x["refund_id"], reason=x["reason"], status=x["status"],
                                   refunded_on=x["created_at"]) for x in r["refunds"]]
            accounts.append(Account(
                name=r["account_id"],
                uses_address=(Edge(relationship_type="USES_ADDRESS"), Address(name=r["address"])),
                uses_ip=(Edge(relationship_type="USES_IP"), IPAddress(name=r["ip"])),
                uses_payment=(Edge(relationship_type="USES_PAYMENT"),
                              PaymentMethod(name=r["payment"])),
                requested=(Edge(relationship_type="REQUESTED"), refunds) if refunds else None,
            ))
        return accounts

    await cognee.add(
        [DataItem(data=json.dumps(r), label=r["account_id"], literal_text=True) for r in RECORDS],
        dataset_name=DATASET, skip_connection_test=True)
    await cognee.run_custom_pipeline(
        tasks=[Task(to_ontology), Task(add_data_points, graph_only=True)],
        dataset=DATASET, pipeline_name="karma_smoke_ontology", skip_connection_test=True)
    print(f"[pid {os.getpid()}] remembered {len(RECORDS)} accounts in {DATASET!r}")


async def recall_rows(cognee, cypher: str) -> list:
    results = await cognee.recall(cypher, query_type=cognee.SearchType.CYPHER, datasets=[DATASET])
    return [r.raw if hasattr(r, "raw") else r for r in results]


async def recall() -> None:
    cognee = load_cognee()
    links = await recall_rows(cognee, (
        "MATCH (a:Node {name: 'SMOKE-B'})-[r1:EDGE]->(s:Node)<-[r2:EDGE]-(o:Node) "
        "WHERE o.id <> a.id AND o.type = 'Account' AND r1.relationship_name = r2.relationship_name "
        "RETURN o.name, r1.relationship_name, s.name"))
    refunds = await recall_rows(cognee, (
        "MATCH (a:Node {name: 'SMOKE-A'})-[r:EDGE]->(f:Node) "
        "WHERE r.relationship_name = 'REQUESTED' RETURN f.name, f.properties"))
    counts = await recall_rows(cognee, "MATCH (n:Node) RETURN n.type, count(*) ORDER BY n.type")
    print(f"[pid {os.getpid()}] recalled, nothing ingested in this process")
    print("  SMOKE-B linked through:", links)
    print("  SMOKE-A refunds:", refunds)
    print("  node counts:", counts)

    links_text, refunds_text = json.dumps(links, default=str), json.dumps(refunds, default=str)
    assert "SMOKE-A" in links_text and "USES_PAYMENT" in links_text, "shared card not recalled"
    assert "SMOKE-C" not in links_text, "unrelated account was linked"
    assert "SMOKE-RF-1" in refunds_text and "denied" in refunds_text, "refund not recalled"


def reset() -> None:
    shutil.rmtree(STORE, ignore_errors=True)


def run_all() -> int:
    reset()
    script = str(Path(__file__).resolve())
    # Control: with no memory, recall must fail rather than invent an answer.
    control = subprocess.run([sys.executable, script, "recall"], cwd=ROOT,
                             capture_output=True, text=True)
    if control.returncode == 0:
        print("FAIL: recall succeeded with empty memory")
        return 1
    print("control: recall with empty memory fails, as it should "
          f"({(control.stderr.strip().splitlines() or ['no error text'])[-1][:160]})")
    for step in ("remember", "recall", "recall"):
        code = subprocess.run([sys.executable, script, step], cwd=ROOT).returncode
        if code:
            print(f"FAIL: {step} exited with {code}")
            return 1
    print("PASS: memory persisted across separate Python processes")
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "all"
    if command == "all":
        raise SystemExit(run_all())
    if command == "reset":
        reset()
    elif command in ("remember", "recall"):
        asyncio.run({"remember": remember, "recall": recall}[command]())
    else:
        raise SystemExit(f"unknown command {command!r}; use all, remember, recall or reset")
