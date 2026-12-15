"""Cognee memory layer for Karma Fraud-Guard.

Owner: Person B.

Loading (once), then investigating:

    remember_accounts(accounts)          source 1 -> DATASET_ACCOUNTS
    remember_refunds(refunds)            source 2 -> DATASET_REFUNDS
    evidence = recall("A008")            pass this to karma.compute_karma
    remember_refund(refund)              one new refund
    improve(refunds)                     new evidence + cognee.improve()
    forget_refunds(ids, reason=...)      remove resolved refunds, with an audit record
    graph_snapshot()                     nodes and edges for the UI
    remember_tickets / search_tickets    optional semantic search over ticket text

Two kinds of memory
-------------------
Exact: accounts and refunds are structured, so cognee.add() plus a custom Cognee
pipeline writes the agreed ontology with no model involved. Reads go through
cognee.recall() with a pinned CYPHER query.

Semantic (optional): ticket text goes through cognee.remember() into its own
dataset, DATASET_TICKETS, and is searched with cognee.recall(). It never feeds
recall(account_id), so a model's output cannot change a score. Set LLM_API_KEY
in .env BEFORE the first remember_tickets(): without a key Cognee falls back to
local models, installing torch and downloading about 1.5 GB, and the two setups'
embeddings cannot be mixed in one dataset.

SHARES_ADDRESS / SHARES_IP / SHARES_PAYMENT are worked out at read time from
accounts that point at the same node, so they cannot go stale. A shared
identifier is evidence of a possible connection, not proof of fraud or of
common ownership.

Nothing here falls back to data/*.json: if memory is missing, recall raises.

Only one process at a time can open the store (a limit of the embedded graph
database), so load the data before starting the UI. Storage: state/cognee_v2, or
$KARMA_COGNEE_DIR. (state/cognee held the earlier refund format, with "status"
instead of "outcome"; such a store is refused rather than mis-scored.)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

ROOT = Path(__file__).resolve().parent

# The generator (data/generate_synthetic.py) uses the same two names.
DATASET_ACCOUNTS = "karma_fraud_guard_accounts"
DATASET_REFUNDS = "karma_fraud_guard_refunds"
DATASET_TICKETS = "karma_fraud_guard_tickets"

# The team's refund outcomes. karma.py ignores a value it does not know, so anything
# else is refused here instead of quietly losing a penalty.
REFUND_OUTCOMES = frozenset({"APPROVED", "CONFIRMED_ABUSE", "PENDING", "DISPUTED"})

# Direct relation -> (inferred relation, the name karma.py uses for it)
SHARED_BY = {
    "USES_ADDRESS": ("SHARES_ADDRESS", "address"),
    "USES_IP": ("SHARES_IP", "ip"),
    "USES_PAYMENT": ("SHARES_PAYMENT", "payment"),
}

_ACCOUNT_ID = re.compile(r"A[0-9]{3,12}")
_REFUND_ID = re.compile(r"R[0-9]{3,12}")


class MemoryNotLoadedError(RuntimeError):
    """Cognee holds no data for this yet. Never treat this as a clean account."""


class MemoryBusyError(RuntimeError):
    """Another process has the Cognee store open."""


class UnknownAccountError(LookupError):
    """The account is not in memory. Never treat this as a clean account."""


# ---------------------------------------------------------------------------
# Cognee setup, and a sync facade over its async API
# ---------------------------------------------------------------------------
_lock = threading.RLock()
_loop: asyncio.AbstractEventLoop | None = None
_cognee: Any = None
_store: Path | None = None


def _run(make_coroutine: Callable[[], Any]) -> Any:
    """Run on one long-lived event loop: Cognee's database connections belong to a loop."""
    global _loop
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="cognee", daemon=True).start()
        return asyncio.run_coroutine_threadsafe(make_coroutine(), _loop).result()


async def _client() -> Any:
    global _cognee, _store
    if _cognee is None:
        # Read before importing cognee, whose .env loading overrides the environment.
        chosen = os.environ.get("KARMA_COGNEE_DIR")
        default = ROOT / "state" / "cognee_v2"
        os.environ.setdefault("LOG_LEVEL", "ERROR")
        os.environ.setdefault("TELEMETRY_DISABLED", "1")
        os.environ.setdefault("COGNEE_LOGS_DIR", str(Path(chosen or default).resolve() / "logs"))
        import cognee
        from cognee.modules.engine.operations.setup import setup

        _store = Path(chosen or os.environ.get("KARMA_COGNEE_DIR") or default).resolve()
        cognee.config.system_root_directory(str(_store / "system"))
        cognee.config.data_root_directory(str(_store / "data"))
        # Raw Cypher is off by default. Queries here are fixed text plus validated ids.
        os.environ["ALLOW_CYPHER_QUERY"] = "true"
        # Keeps one graph per dataset, which the Account nodes in DATASET_REFUNDS rely on.
        os.environ["ENABLE_BACKEND_ACCESS_CONTROL"] = "true"
        await setup()
        _cognee = cognee
    return _cognee


async def _dataset_id(name: str) -> Any:
    cognee = await _client()
    return next((d.id for d in await cognee.datasets.list_datasets() if d.name == name), None)


def _unwrap(value: Any) -> Any:
    """Cognee wraps each Cypher row and cell as {"value": ...}."""
    if isinstance(value, dict) and set(value) == {"value"}:
        return _unwrap(value["value"])
    if isinstance(value, (list, tuple)):
        return [_unwrap(v) for v in value]
    return value


async def _cypher(dataset: str, query: str) -> list[list[Any]]:
    """Read rows from one dataset's graph through cognee.recall()."""
    cognee = await _client()
    if await _dataset_id(dataset) is None:
        raise MemoryNotLoadedError(f"Cognee dataset {dataset!r} is empty; load the data first")
    try:
        results = await cognee.recall(query, query_type=cognee.SearchType.CYPHER,
                                      datasets=[dataset])
    except Exception as error:
        if "lock" in f"{error} {error.__cause__}".lower():
            raise MemoryBusyError("another process has the Cognee store open; "
                                  "stop it (for example the UI) and retry") from error
        raise
    rows = []
    for result in results:
        if result.source != "graph":  # a status marker, e.g. "last build failed"
            raise MemoryNotLoadedError(f"{dataset}: {getattr(result, 'text', result)}")
        rows.append(_unwrap(result.raw))
    return rows


def _checked_id(value: Any, pattern: re.Pattern, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"invalid {what} {value!r}")
    return value


def _quoted_accounts(account_ids: Iterable[str]) -> str:
    """Account ids as a Cypher list. cognee.recall() takes no query parameters, so
    only ids matching _ACCOUNT_ID ("A" and digits) ever reach a query."""
    return "[" + ", ".join(f"'{_checked_id(a, _ACCOUNT_ID, 'account id')}'"
                           for a in account_ids) + "]"


# ---------------------------------------------------------------------------
# Ontology
# ---------------------------------------------------------------------------
def _need(record: Mapping[str, Any], key: str) -> Any:
    value = record.get(key)
    if value is None or value == "":
        raise ValueError(f"record is missing {key}: {dict(record)!r}")
    return value


def _check_account(a: Mapping[str, Any]) -> str:
    account_id = _checked_id(a.get("account_id"), _ACCOUNT_ID, "account id")
    for key in ("address", "ip_address", "payment_fingerprint"):
        if not isinstance(_need(a, key), str):
            raise ValueError(f"{account_id}: {key} must be text, got {a[key]!r}")
    ipaddress.ip_address(a["ip_address"])
    for order in a.get("orders") or ():
        _need(order, "order_id")
        _need(order, "status")
    return account_id


def _check_refund(r: Mapping[str, Any]) -> str:
    refund_id = _checked_id(r.get("refund_id"), _REFUND_ID, "refund id")
    _checked_id(r.get("account_id"), _ACCOUNT_ID, "account id")
    for key in ("reason", "outcome", "timestamp"):
        _need(r, key)
    if r["outcome"] not in REFUND_OUTCOMES:
        raise ValueError(f"{refund_id}: unknown outcome {r['outcome']!r}; "
                         f"expected one of {sorted(REFUND_OUTCOMES)}")
    return refund_id


def _stored_refund(properties: str) -> dict:
    """The refund record held by a RefundEvent node."""
    record = json.loads(json.loads(properties)["record_json"])
    if "outcome" not in record:
        raise RuntimeError(f"{_store} holds refunds in an older format (no outcome), which would "
                           "be scored wrongly; set KARMA_COGNEE_DIR to a new folder and load again.")
    return record


def _ontology() -> dict[str, Callable[[dict, str], Any]]:
    """Record -> Cognee nodes. Built lazily because it needs cognee imported."""
    from cognee.infrastructure.engine import DataPoint, Edge

    # identity_fields derives each node id from its name, so the same card, address
    # or account is always the same node however often it is loaded.
    def meta(identity: str = "name") -> dict:
        return {"index_fields": [], "identity_fields": [identity]}

    # Cognee lowercases and trims identity values. Addresses and fingerprints must
    # match exactly, so those nodes are identified by a hash of the exact text.
    def exact(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    class Address(DataPoint):
        name: str
        exact_key: str
        metadata: dict = meta("exact_key")

    class IPAddress(DataPoint):
        name: str
        metadata: dict = meta()

    class PaymentMethod(DataPoint):
        name: str  # payment_fingerprint
        exact_key: str
        metadata: dict = meta("exact_key")

    class RefundEvent(DataPoint):
        name: str  # refund_id
        record_json: str
        record_hash: str
        metadata: dict = meta()

    class Account(DataPoint):
        name: str  # account_id
        record_json: str = ""
        record_hash: str = ""
        uses_address: tuple[Edge, Address] | None = None
        uses_ip: tuple[Edge, IPAddress] | None = None
        uses_payment: tuple[Edge, PaymentMethod] | None = None
        requested: tuple[Edge, RefundEvent] | None = None
        metadata: dict = meta()

    def account_nodes(a: dict, digest: str) -> Any:
        address, card = a["address"], a["payment_fingerprint"]
        return Account(
            name=a["account_id"], record_json=json.dumps(a), record_hash=digest,
            uses_address=(Edge(relationship_type="USES_ADDRESS"),
                          Address(name=address, exact_key=exact(address))),
            uses_ip=(Edge(relationship_type="USES_IP"),
                     IPAddress(name=str(ipaddress.ip_address(a["ip_address"])))),
            uses_payment=(Edge(relationship_type="USES_PAYMENT"),
                          PaymentMethod(name=card, exact_key=exact(card))))

    def refund_nodes(r: dict, digest: str) -> Any:
        return Account(name=r["account_id"], requested=(
            Edge(relationship_type="REQUESTED"),
            RefundEvent(name=r["refund_id"], record_json=json.dumps(r), record_hash=digest)))

    return {DATASET_ACCOUNTS: account_nodes, DATASET_REFUNDS: refund_nodes}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def _records(source: Any, key: str, dataset: str,
             check: Callable[[Mapping], str]) -> dict[str, dict]:
    """Accept a list of records or a whole generator file; return {record id: record}."""
    if isinstance(source, Mapping):
        if source.get("dataset_name", dataset) != dataset:
            raise ValueError(f"expected dataset {dataset!r}, got {source['dataset_name']!r}")
        source = source[key]
    records: dict[str, dict] = {}
    for record in source:
        record_id = check(record)
        if records.setdefault(record_id, dict(record)) != dict(record):
            raise ValueError(f"two different records for {record_id}")
    return records


def _digest(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:16]


async def _items(dataset: str) -> list[tuple[str, str, Any]]:
    """Stored Cognee items as (record id, record hash, data id)."""
    dataset_id = await _dataset_id(dataset)
    if dataset_id is None:
        return []
    cognee = await _client()
    return [(*(item.label or "").partition("#")[::2], item.id)
            for item in await cognee.datasets.list_data(dataset_id)]


async def _stored_hashes(dataset: str) -> dict[str, str]:
    """{record id: hash} of what is in the graph, so a half-finished load is retried."""
    if await _dataset_id(dataset) is None:
        return {}
    node_type = "Account" if dataset == DATASET_ACCOUNTS else "RefundEvent"
    rows = await _cypher(dataset, f"MATCH (n:Node {{type: '{node_type}'}}) "
                                  "RETURN n.name, n.properties")
    if dataset == DATASET_REFUNDS:
        for _, properties in rows:
            _stored_refund(properties)
    return {name: json.loads(properties)["record_hash"] for name, properties in rows}


async def _ingest(dataset: str, records: dict[str, dict], skip: frozenset[str] = frozenset()) -> dict:
    """Store new and changed records. Loading the same records again does nothing."""
    cognee = await _client()
    from cognee.infrastructure.files.utils.open_data_file import open_data_file
    from cognee.modules.pipelines.tasks.task import Task
    from cognee.tasks.ingestion.data_item import DataItem
    from cognee.tasks.storage import add_data_points

    stored = await _stored_hashes(dataset)
    id_format = _ACCOUNT_ID if dataset == DATASET_ACCOUNTS else _REFUND_ID
    if not all(id_format.fullmatch(i) for i in stored):
        raise RuntimeError(f"{_store} holds records in an older id format. Mixing formats would "
                           "link unrelated accounts; set KARMA_COGNEE_DIR to a new folder.")
    digests = {record_id: _digest(r) for record_id, r in records.items()}
    skipped = sorted(i for i in records if i in skip and i not in stored)
    write = {i: r for i, r in records.items()
             if i not in skipped and stored.get(i) != digests[i]}
    report = {"dataset": dataset,
              "added": sorted(i for i in write if i not in stored),
              "updated": sorted(i for i in write if i in stored),
              "unchanged": sorted(set(records) - set(write) - set(skipped)),
              "skipped_forgotten": skipped}
    if not write:
        return report

    to_nodes = _ontology()[dataset]

    async def to_ontology(items: list) -> list:
        nodes = []
        for item in items:
            async with open_data_file(item.raw_data_location, mode="r", encoding="utf-8") as f:
                record = json.loads(f.read())
            nodes.append(to_nodes(record, _digest(record)))
        return nodes

    await cognee.add([DataItem(data=json.dumps(r, sort_keys=True), label=f"{i}#{digests[i]}",
                               literal_text=True) for i, r in write.items()],
                     dataset_name=dataset, skip_connection_test=True)
    items = [item for item in await _items(dataset) if item[0] in write]
    await cognee.run_custom_pipeline(
        tasks=[Task(to_ontology), Task(add_data_points, graph_only=True)],
        data=[data_id for i, digest, data_id in items if digest == digests[i]],
        dataset=dataset, pipeline_name="karma_ontology", skip_connection_test=True)
    # Only after the new version is written, drop the version it replaces.
    dataset_id = await _dataset_id(dataset)
    for i, digest, data_id in items:
        if digest != digests[i]:
            await cognee.forget(data_id=data_id, dataset_id=dataset_id)
    return report


async def _remember_refunds(refunds: dict[str, dict], restore: bool) -> dict:
    known = {name for name, in await _cypher(
        DATASET_ACCOUNTS, "MATCH (a:Node {type: 'Account'}) RETURN a.name")}
    unknown = sorted({r["account_id"] for r in refunds.values()} - known)
    if unknown:
        raise UnknownAccountError(f"load these accounts before their refunds: {unknown}")
    skip = frozenset() if restore else frozenset(e["refund_id"] for e in _forget_log())
    return await _ingest(DATASET_REFUNDS, refunds, skip)


def remember_accounts(accounts: Iterable[Mapping[str, Any]] | Mapping[str, Any]) -> dict:
    """Load accounts (a list, or the whole accounts_orders.json object). Idempotent."""
    records = _records(accounts, "accounts", DATASET_ACCOUNTS, _check_account)
    return _run(lambda: _ingest(DATASET_ACCOUNTS, records))


def remember_refunds(refunds: Iterable[Mapping[str, Any]] | Mapping[str, Any]) -> dict:
    """Load refunds (a list, or the whole refunds_tickets.json object). Idempotent.

    Accounts must be loaded first. Refunds removed by forget_refunds() are skipped,
    so reloading the source file does not bring resolved claims back.
    """
    records = _records(refunds, "refunds", DATASET_REFUNDS, _check_refund)
    return _run(lambda: _remember_refunds(records, restore=False))


def remember_refund(refund: Mapping[str, Any]) -> dict:
    """Store one refund: new, updated (same refund_id), or deliberately restored."""
    records = _records([refund], "refunds", DATASET_REFUNDS, _check_refund)
    return _run(lambda: _remember_refunds(records, restore=True))


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _refund_evidence(r: Mapping[str, Any]) -> dict:
    return {key: r.get(key) for key in
            ("refund_id", "reason", "outcome", "timestamp", "order_id", "amount")}


async def _recall(account_id: str) -> dict:
    me = _quoted_accounts([account_id])
    found = await _cypher(DATASET_ACCOUNTS, f"MATCH (a:Node {{type: 'Account'}}) "
                                            f"WHERE a.name IN {me} RETURN a.properties")
    if not found:
        raise UnknownAccountError(f"{account_id} is not in memory")
    account = json.loads(json.loads(found[0][0])["record_json"])

    shared: dict[str, set[str]] = {}
    for other, relation in await _cypher(DATASET_ACCOUNTS, (
            "MATCH (a:Node {type: 'Account'})-[r1:EDGE]->(s:Node)"
            "<-[r2:EDGE]-(o:Node {type: 'Account'}) "
            f"WHERE a.name IN {me} AND o.id <> a.id "
            "AND r1.relationship_name = r2.relationship_name "
            "RETURN o.name, r1.relationship_name")):
        if relation in SHARED_BY:
            shared.setdefault(other, set()).add(SHARED_BY[relation][1])

    refunds: dict[str, list[dict]] = {}
    for owner, properties in await _cypher(DATASET_REFUNDS, (
            "MATCH (a:Node {type: 'Account'})-[r:EDGE]->(f:Node {type: 'RefundEvent'}) "
            f"WHERE a.name IN {_quoted_accounts([account_id, *shared])} "
            "AND r.relationship_name = 'REQUESTED' RETURN a.name, f.properties")):
        refunds.setdefault(owner, []).append(
            _refund_evidence(_stored_refund(properties)))
    for rows in refunds.values():
        rows.sort(key=lambda r: (r["timestamp"], r["refund_id"]))

    return {
        "account_id": account_id,
        "refunds": refunds.get(account_id, []),
        "pending_order_ids": [o["order_id"] for o in account.get("orders") or ()
                              if o["status"] == "pending"],
        "linked_accounts": [{"account_id": other, "shared": sorted(shared[other]),
                             "refunds": refunds.get(other, [])} for other in sorted(shared)],
    }


def recall(account_id: str) -> dict:
    """Evidence for one account, in the shape karma.compute_karma() expects.

    Raises ValueError for a malformed id, UnknownAccountError for an account that is
    not in memory, and MemoryNotLoadedError when nothing has been loaded. None of
    these mean "clean": do not score them.
    """
    _checked_id(account_id, _ACCOUNT_ID, "account id")
    return _run(lambda: _recall(account_id))


async def _graph_snapshot() -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    users: dict[tuple[str, str], list[str]] = {}
    for dataset in (DATASET_ACCOUNTS, DATASET_REFUNDS):
        for a_name, relation, kind, name, raw_account, raw_target in await _cypher(dataset, (
                "MATCH (a:Node {type: 'Account'})-[r:EDGE]->(t:Node) "
                "RETURN a.name, r.relationship_name, t.type, t.name, a.properties, t.properties")):
            source, target = f"Account:{a_name}", f"{kind}:{name}"
            if dataset == DATASET_ACCOUNTS:
                account = json.loads(json.loads(raw_account)["record_json"])
                nodes[source] = {"id": source, "type": "Account",
                                 "label": account.get("name") or a_name,
                                 "properties": {"account_id": a_name,
                                                "orders": account.get("orders") or []}}
            details = _stored_refund(raw_target) if kind == "RefundEvent" else {}
            nodes[target] = {"id": target, "type": kind, "label": name, "properties": details}
            edges.append({"source": source, "target": target, "type": relation,
                          "inferred": False})
            if relation in SHARED_BY:
                users.setdefault((relation, target), []).append(source)
    for (relation, target), accounts in users.items():
        accounts.sort()
        for i, first in enumerate(accounts):
            for second in accounts[i + 1:]:
                edges.append({"source": first, "target": second, "type": SHARED_BY[relation][0],
                              "inferred": True, "via": target})
    return {"nodes": sorted(nodes.values(), key=lambda n: n["id"]),
            "edges": sorted(edges, key=lambda e: (e["type"], e["source"], e["target"]))}


def graph_snapshot() -> dict:
    """The whole identity graph for the UI: {"nodes": [...], "edges": [...]}.

    SHARES_* edges have "inferred": True and "via" naming the shared node.
    """
    return _run(_graph_snapshot)


# ---------------------------------------------------------------------------
# Semantic memory of ticket text (optional)
# ---------------------------------------------------------------------------
async def _remember_tickets(refunds: dict[str, dict]) -> dict:
    cognee = await _client()
    from cognee.tasks.ingestion.data_item import DataItem

    skip = {e["refund_id"] for e in _forget_log()} - set(await _stored_hashes(DATASET_REFUNDS))
    texts = {i: f"Refund {i} for account {r['account_id']}. Reason: "
                f"{r['reason']}. Outcome: {r['outcome'].replace('_', ' ').lower()}. "
                f"Customer message: {r['support_message']}"
             for i, r in refunds.items() if r.get("support_message") and i not in skip}
    digests = {i: _digest({"text": text}) for i, text in texts.items()}
    before = [item for item in await _items(DATASET_TICKETS) if item[0] in texts]
    stored = {(i, digest) for i, digest, _ in before}
    new = {i: text for i, text in texts.items() if (i, digests[i]) not in stored}
    if new:
        await cognee.remember(
            [DataItem(data=text, label=f"{i}#{digests[i]}", literal_text=True)
             for i, text in new.items()],
            dataset_name=DATASET_TICKETS, self_improvement=False)
        dataset_id = await _dataset_id(DATASET_TICKETS)
        for i, digest, data_id in before:
            if digest != digests[i]:
                await cognee.forget(data_id=data_id, dataset_id=dataset_id)
    return {"dataset": DATASET_TICKETS, "remembered": sorted(new),
            "unchanged": sorted(set(texts) - set(new))}


def remember_tickets(refunds: Iterable[Mapping[str, Any]] | Mapping[str, Any]) -> dict:
    """Put refund reasons and ticket messages into semantic memory with cognee.remember().

    Slow, and uses a model: see the module docstring about LLM_API_KEY first.
    """
    records = _records(refunds, "refunds", DATASET_REFUNDS, _check_refund)
    return _run(lambda: _remember_tickets(records))


async def _search_tickets(query: str, limit: int) -> list[dict]:
    cognee = await _client()
    refund_ids = {str(data_id): i for i, _, data_id in await _items(DATASET_TICKETS)}
    if not refund_ids:
        raise MemoryNotLoadedError("no tickets in semantic memory; call remember_tickets() first")
    results = await cognee.recall(query, query_type=cognee.SearchType.CHUNKS,
                                  datasets=[DATASET_TICKETS], top_k=limit)
    return [{"refund_id": refund_ids.get(str(r.metadata.get("data_id"))),
             "text": r.text, "distance": r.score}
            for r in results if r.source == "graph"]


def search_tickets(query: str, limit: int = 5) -> list[dict]:
    """Tickets closest in meaning to the query, best first (lower distance is closer)."""
    if not query.strip():
        raise ValueError("query is empty")
    return _run(lambda: _search_tickets(query, limit))


# ---------------------------------------------------------------------------
# Improve and forget
# ---------------------------------------------------------------------------
async def _improve(refunds: dict[str, dict]) -> dict:
    cognee = await _client()
    has_tickets = await _dataset_id(DATASET_TICKETS) is not None
    report = {
        "refunds": await _remember_refunds(refunds, restore=True) if refunds else None,
        "tickets": await _remember_tickets(refunds) if refunds and has_tickets else None,
    }
    if has_tickets:
        result = await cognee.improve(dataset=DATASET_TICKETS)
    else:  # no text to index, so do not load an embedding model for it
        result = await cognee.improve(dataset=DATASET_REFUNDS, build_global_context_index=False)
    report["status"] = str(getattr(result.status, "value", result.status))
    report["stages"] = [{"stage": s.stage, "status": str(getattr(s.status, "value", s.status)),
                         "reason": s.reason} for s in result.stages]
    return report


def improve(refunds: Iterable[Mapping[str, Any]] = ()) -> dict:
    """Store new refund evidence, then run cognee.improve() over memory.

    Karma moves because of the new evidence: call recall() and score again.
    cognee.improve() only enriches the semantic side, and the report's "stages"
    say what it really did or skipped.
    """
    records = _records(refunds, "refunds", DATASET_REFUNDS, _check_refund)
    return _run(lambda: _improve(records))


def _forget_log() -> list[dict]:
    path = _store / "forgotten_refunds.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


async def _forget_refunds(refund_ids: list[str], reason: str) -> dict:
    cognee = await _client()
    rows = await _cypher(DATASET_REFUNDS,
                         "MATCH (f:Node {type: 'RefundEvent'}) RETURN f.name, f.properties")
    stored = {name: _stored_refund(p) for name, p in rows}
    present = [i for i in refund_ids if i in stored]
    if present:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # Written first: no refund may disappear without a record of it.
        with open(_store / "forgotten_refunds.jsonl", "a", encoding="utf-8") as f:
            for i in present:
                f.write(json.dumps({"refund_id": i, "reason": reason, "forgotten_at": now,
                                    "record": stored[i]}) + "\n")
    for dataset in (DATASET_REFUNDS, DATASET_TICKETS):
        dataset_id = await _dataset_id(dataset)
        for record_id, _, data_id in await _items(dataset):
            if record_id in present:
                await cognee.forget(data_id=data_id, dataset_id=dataset_id)
    return {"forgotten": present, "not_found": [i for i in refund_ids if i not in stored]}


def forget_refunds(refund_ids: Iterable[str], *, reason: str) -> dict:
    """Remove resolved refunds from memory so they stop counting as evidence.

    A reason is required, and the removed record is kept with it in the audit log
    (see forgotten_refunds), so investigation history is never lost silently.
    """
    if isinstance(refund_ids, str):
        raise TypeError("refund_ids must be a list of ids, not one string")
    ids = list(dict.fromkeys(_checked_id(i, _REFUND_ID, "refund id") for i in refund_ids))
    if not reason or not reason.strip():
        raise ValueError("a reason is required to forget refunds")
    return _run(lambda: _forget_refunds(ids, reason.strip()))


def forgotten_refunds() -> list[dict]:
    """Audit log of forgotten refunds, for display only: never score these."""
    async def read() -> list[dict]:
        await _client()
        return _forget_log()
    return _run(read)


# ---------------------------------------------------------------------------
# CLI: python cognee_client.py load | recall A008 | snapshot | search "..."
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Karma Fraud-Guard memory.")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load", help="load the two synthetic sources into Cognee")
    load.add_argument("--tickets", action="store_true",
                      help="also load ticket text into semantic memory (uses a model)")
    commands.add_parser("recall", help="print evidence for karma.py").add_argument("account_id")
    commands.add_parser("snapshot", help="print the identity graph")
    commands.add_parser("search", help="semantic ticket search").add_argument("query")
    args = parser.parse_args(argv)
    try:
        if args.command == "load":
            # The only place the source files are read.
            accounts, refunds = (json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
                                 for name in ("accounts_orders.json", "refunds_tickets.json"))
            output = [remember_accounts(accounts), remember_refunds(refunds)]
            if args.tickets:
                output.append(remember_tickets(refunds))
        elif args.command == "recall":
            output = recall(args.account_id)
        elif args.command == "snapshot":
            output = graph_snapshot()
        else:
            output = search_tickets(args.query)
    except (ValueError, LookupError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
