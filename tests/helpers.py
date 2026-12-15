"""Test-only helpers.

evidence_from_synthetic stands in for cognee_client.recall so the karma
scenarios can be checked without Cognee. It is for tests only: the app
must get its evidence from a Cognee recall at runtime (hackathon rules 2, 5).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_generator():
    """Import data/generate_synthetic.py by path (data/ is not a package)."""
    path = ROOT / "data" / "generate_synthetic.py"
    spec = importlib.util.spec_from_file_location("generate_synthetic", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _identifiers(account: dict) -> dict[str, str]:
    return {
        "address": account["address"]["address_id"],
        "ip": account["ip_address"],
        "payment": account["payment_method"]["payment_method_id"],
    }


def evidence_from_synthetic(account_id: str, accounts: list[dict], refunds: list[dict]) -> dict:
    by_id = {a["account_id"]: a for a in accounts}
    me = by_id[account_id]
    mine = _identifiers(me)
    linked = []
    for other in accounts:
        if other["account_id"] == account_id:
            continue
        theirs = _identifiers(other)
        shared = [kind for kind in mine if mine[kind] == theirs[kind]]
        if shared:
            linked.append({
                "account_id": other["account_id"],
                "shared": shared,
                "refunds": [r for r in refunds if r["account_id"] == other["account_id"]],
            })
    return {
        "account_id": account_id,
        "refunds": [r for r in refunds if r["account_id"] == account_id],
        "pending_order_ids": [o["order_id"] for o in me["orders"] if o["status"] == "pending"],
        "linked_accounts": linked,
    }
