"""Generate the two synthetic data sources for Karma Fraud-Guard.

Owner: Person A.

Everything here is fictional: made-up names and addresses, IPs from the
documentation-only ranges (RFC 5737), and made-up payment fingerprints.
No real customer data.

Outputs (written to data/ by default):

    accounts_orders.json  source 1, load into Cognee dataset DATASET_ACCOUNTS
    refunds_tickets.json  source 2, load into Cognee dataset DATASET_REFUNDS
    demo_events.json      NOT loaded at startup; fed in live during the demo

The output is deterministic (no randomness, no clock), so every teammate's
agent loads exactly the same graph.

Account format: the team's Account.json from the shared doc, plus one
field, "status" on each order. The hold action needs it to know which
orders are still pending.

    accounts_orders.json
      {"dataset_name", "as_of", "synthetic": true, "accounts": [
        {"account_id": "A001",
         "name": "Maya Chen",
         "address": "14 Larkspur Lane, Portland, OR 97201",
         "ip_address": "198.51.100.11",
         "payment_fingerprint": "P01",
         "orders": [{"order_id": "O001", "amount": 24.0,
                     "timestamp": "2026-08-02", "status": "delivered"}]}]}

    refunds_tickets.json (the team's refunds.json format from the shared doc)
      {"dataset_name", "as_of", "synthetic": true, "refunds": [
        {"refund_id": "R001", "account_id": "A001", "order_id": "O002",
         "amount": 39.5, "reason": "Damaged",
         "support_message": "Lamp arrived with a cracked base. Photo attached.",
         "timestamp": "2026-10-20", "outcome": "APPROVED"}]}

Node identity for the ontology: two accounts share an Address node when
their address strings are identical, an IPAddress node when ip_address
matches, and a PaymentMethod node when payment_fingerprint matches.

Values:
    order status    delivered | shipped | pending
    refund reason   Item never arrived | Damaged | Wrong item | Not as described
    refund outcome  APPROVED | CONFIRMED_ABUSE | PENDING | DISPUTED
                    (CONFIRMED_ABUSE: the claim was investigated and rejected,
                    e.g. the carrier has proof of delivery)

Planted scenarios (for the demo story; the app must discover these through
Cognee at runtime, never read them from here):
    - a three-account ring sharing one card, plus an address and an IP,
      with a cluster of "item never arrived" claims on one of them
    - a solo refund abuser with a never-arrived cluster and no linked accounts
    - a two-person household sharing an address and IP (a benign link)
    - a customer whose never-arrived claims were genuine (a carrier loss),
      resolved later by a demo event that should be handled with forget
    - several honest accounts, most with an ordinary return or two
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

# PROPOSED dataset names: agree these with the team before anyone loads data.
DATASET_ACCOUNTS = "karma_fraud_guard_accounts"
DATASET_REFUNDS = "karma_fraud_guard_refunds"
AS_OF = "2026-12-15"

# sku -> (item, price). Items only appear in refund descriptions.
CATALOG = {
    "SKU-HDPH": ("Wireless headphones", 129.00),
    "SKU-WTCH": ("Smart watch", 249.00),
    "SKU-SHOE": ("Running shoes", 89.00),
    "SKU-LAMP": ("Desk lamp", 39.50),
    "SKU-BLND": ("Blender", 74.99),
    "SKU-JCKT": ("Rain jacket", 110.00),
    "SKU-TABL": ("10-inch tablet", 329.00),
    "SKU-MUG": ("Ceramic mug set", 24.00),
    "SKU-BKPK": ("Backpack", 59.00),
    "SKU-SPKR": ("Bluetooth speaker", 99.00),
}

ADDRESSES = {
    "portland": "14 Larkspur Lane, Portland, OR 97201",
    "austin": "2210 Cedar Hollow Dr, Austin, TX 78704",
    "seattle": "507 Wren Street Unit 3, Seattle, WA 98103",
    "denver": "91 Aspen Ridge Rd, Denver, CO 80205",
    "san_diego": "302 Juniper Ct, San Diego, CA 92104",
    "tampa_harbor": "88 Harbor View Rd Apt 4B, Tampa, FL 33602",
    "tampa_bayshore": "1200 Bayshore Blvd Unit 12, Tampa, FL 33606",
    "phoenix": "4415 Saguaro Way, Phoenix, AZ 85016",
    "chicago": "760 Kingsbury Ave Apt 9, Chicago, IL 60642",
    "boston": "33 Beacon Terrace, Boston, MA 02116",
}

# One fingerprint per card, in this order: P01, P02, ...
PAYMENT_CARDS = ["maya", "daniel", "priya", "lucas", "sofia", "tomas",
                 "tampa_card", "riley", "ethan", "hannah"]

# Refund reasons
INR = "Item never arrived"
DAMAGED = "Damaged"
WRONG_ITEM = "Wrong item"
NOT_AS_DESCRIBED = "Not as described"

# Refund outcomes
APPROVED = "APPROVED"
CONFIRMED_ABUSE = "CONFIRMED_ABUSE"
PENDING = "PENDING"
DISPUTED = "DISPUTED"

# orders: (timestamp, sku, status), listed oldest first.
# refunds: (1-based index into this account's orders, timestamp, reason, outcome,
#           support_message)
ACCOUNTS = [
    {
        "account_id": "A001", "name": "Maya Chen",
        "address": "portland", "ip": "198.51.100.11", "card": "maya",
        "orders": [("2026-08-02", "SKU-MUG", "delivered"),
                   ("2026-10-14", "SKU-LAMP", "delivered"),
                   ("2026-12-10", "SKU-SHOE", "shipped")],
        "refunds": [(2, "2026-10-20", DAMAGED, APPROVED,
                     "Lamp arrived with a cracked base. Photo attached.")],
    },
    {
        "account_id": "A002", "name": "Daniel Okafor",
        "address": "austin", "ip": "198.51.100.12", "card": "daniel",
        "orders": [("2026-06-18", "SKU-BKPK", "delivered"),
                   ("2026-09-01", "SKU-SPKR", "delivered"),
                   ("2026-11-11", "SKU-JCKT", "delivered"),
                   ("2026-12-12", "SKU-BLND", "pending")],
        "refunds": [
            (1, "2026-06-25", DAMAGED, APPROVED, "Backpack zipper broke the first time I used it."),
            (3, "2026-11-16", WRONG_ITEM, APPROVED, "Jacket came in size L; I ordered M."),
        ],
    },
    {
        "account_id": "A003", "name": "Priya Raman",
        "address": "seattle", "ip": "198.51.100.13", "card": "priya",
        "orders": [("2026-07-09", "SKU-SHOE", "delivered"),
                   ("2026-10-30", "SKU-WTCH", "delivered"),
                   ("2026-12-05", "SKU-MUG", "delivered")],
        "refunds": [(1, "2026-07-15", WRONG_ITEM, APPROVED,
                     "Received size 7 instead of the size 9 I ordered.")],
    },
    {
        "account_id": "A004", "name": "Lucas Moreau",
        "address": "denver", "ip": "198.51.100.14", "card": "lucas",
        "orders": [("2026-09-22", "SKU-TABL", "delivered"),
                   ("2026-12-11", "SKU-HDPH", "pending")],
        "refunds": [(1, "2026-09-29", DAMAGED, APPROVED,
                     "Tablet screen has a line of dead pixels down the middle.")],
    },
    # Household: A005 and A006 share an address and home IP (benign link).
    {
        "account_id": "A005", "name": "Sofia Alvarez",
        "address": "san_diego", "ip": "198.51.100.15", "card": "sofia",
        "orders": [("2026-05-03", "SKU-JCKT", "delivered"),
                   ("2026-10-02", "SKU-BLND", "delivered"),
                   ("2026-12-01", "SKU-LAMP", "delivered")],
        "refunds": [(2, "2026-10-08", WRONG_ITEM, APPROVED,
                     "Box contained a hand mixer, not the blender.")],
    },
    {
        "account_id": "A006", "name": "Tomas Alvarez",
        "address": "san_diego", "ip": "198.51.100.15", "card": "tomas",
        "orders": [("2026-08-19", "SKU-SPKR", "delivered"),
                   ("2026-11-28", "SKU-BKPK", "delivered")],
        "refunds": [(2, "2026-12-03", NOT_AS_DESCRIBED, APPROVED,
                     "Backpack is much smaller than the listing photos suggest.")],
    },
    # Ring: A007, A008, A009 share one card; A008 shares A007's address;
    # A009 shares A007's IP. A007 has the never-arrived cluster.
    {
        "account_id": "A007", "name": "Jordan Blake",
        "address": "tampa_harbor", "ip": "203.0.113.77", "card": "tampa_card",
        "orders": [("2026-08-14", "SKU-MUG", "delivered"),
                   ("2026-10-28", "SKU-HDPH", "delivered"),
                   ("2026-11-02", "SKU-WTCH", "delivered"),
                   ("2026-11-06", "SKU-TABL", "delivered"),
                   ("2026-11-12", "SKU-SPKR", "delivered"),
                   ("2026-12-13", "SKU-WTCH", "pending")],
        "refunds": [
            (2, "2026-11-03", INR, APPROVED,
             "Headphones never showed up. Tracking says delivered but nothing at my door."),
            (3, "2026-11-08", INR, APPROVED, "Watch never arrived."),
            (4, "2026-11-12", INR, APPROVED, "Tablet package not received."),
            (5, "2026-11-21", INR, CONFIRMED_ABUSE,
             "Speaker never came. Agent note: carrier GPS scan and photo show "
             "delivery to the front door; claim denied."),
        ],
    },
    {
        "account_id": "A008", "name": "Jamie Black",
        "address": "tampa_harbor", "ip": "203.0.113.78", "card": "tampa_card",
        "orders": [("2026-08-30", "SKU-JCKT", "delivered"),
                   ("2026-09-03", "SKU-SHOE", "delivered"),
                   ("2026-11-15", "SKU-HDPH", "delivered"),
                   ("2026-12-14", "SKU-TABL", "pending")],
        "refunds": [
            (1, "2026-09-06", INR, APPROVED, "Jacket never arrived."),
            (2, "2026-09-10", DAMAGED, APPROVED, "Shoes arrived with a torn sole."),
            (3, "2026-11-20", INR, APPROVED, "Headphones not delivered."),
        ],
    },
    {
        "account_id": "A009", "name": "J. Blakeley",
        "address": "tampa_bayshore", "ip": "203.0.113.77", "card": "tampa_card",
        "orders": [("2026-12-09", "SKU-SPKR", "delivered"),
                   ("2026-12-14", "SKU-WTCH", "pending")],
        "refunds": [],
    },
    # Solo refund abuser: never-arrived cluster, no shared identifiers.
    {
        "account_id": "A010", "name": "Riley Quinn",
        "address": "phoenix", "ip": "192.0.2.20", "card": "riley",
        "orders": [("2026-06-11", "SKU-BKPK", "delivered"),
                   ("2026-10-05", "SKU-TABL", "delivered"),
                   ("2026-10-12", "SKU-WTCH", "delivered"),
                   ("2026-10-20", "SKU-HDPH", "delivered"),
                   ("2026-12-12", "SKU-SHOE", "pending")],
        "refunds": [
            (2, "2026-10-09", INR, APPROVED, "Tablet never arrived."),
            (3, "2026-10-17", INR, APPROVED, "Smart watch missing, never delivered."),
            (4, "2026-10-29", INR, CONFIRMED_ABUSE,
             "Headphones never arrived. Agent note: signed for at delivery; claim denied."),
        ],
    },
    # Genuine carrier loss: three disputed claims, resolved by demo event EVT-02.
    {
        "account_id": "A011", "name": "Ethan Park",
        "address": "chicago", "ip": "192.0.2.21", "card": "ethan",
        "orders": [("2026-08-08", "SKU-BLND", "delivered"),
                   ("2026-12-01", "SKU-SPKR", "shipped"),
                   ("2026-12-01", "SKU-LAMP", "shipped"),
                   ("2026-12-02", "SKU-JCKT", "shipped"),
                   ("2026-12-13", "SKU-MUG", "pending")],
        "refunds": [
            (1, "2026-08-14", DAMAGED, APPROVED, "Blender jar cracked in transit."),
            (2, "2026-12-07", INR, DISPUTED,
             "Speaker never arrived; tracking stuck at the Chicago hub since Dec 3."),
            (3, "2026-12-07", INR, DISPUTED,
             "Lamp never arrived; same stuck tracking as my other order."),
            (4, "2026-12-08", INR, DISPUTED,
             "Jacket never arrived; a third order stuck at the Chicago hub."),
        ],
    },
    {
        "account_id": "A012", "name": "Hannah Weiss",
        "address": "boston", "ip": "192.0.2.22", "card": "hannah",
        "orders": [("2026-07-27", "SKU-HDPH", "delivered"),
                   ("2026-11-19", "SKU-BKPK", "delivered"),
                   ("2026-12-09", "SKU-MUG", "shipped")],
        "refunds": [(1, "2026-08-02", DAMAGED, APPROVED,
                     "Left ear cup crackles at any volume; sending them back.")],
    },
]


def _fingerprint(card: str) -> str:
    return f"P{PAYMENT_CARDS.index(card) + 1:02d}"


def _build() -> tuple[list[dict], list[dict], dict, dict]:
    """Build both sources with global IDs: O001.. for orders, R001.. for refunds.

    Also returns lookups from (account_id, 1-based index) to order and refund IDs.
    """
    accounts, refunds = [], []
    order_ids, refund_ids = {}, {}
    for spec in ACCOUNTS:
        account_id = spec["account_id"]
        orders = []
        for i, (timestamp, sku, status) in enumerate(spec["orders"], start=1):
            order_id = f"O{sum(len(a['orders']) for a in accounts) + i:03d}"
            order_ids[(account_id, i)] = order_id
            orders.append({"order_id": order_id, "amount": CATALOG[sku][1],
                           "timestamp": timestamp, "status": status})
        accounts.append({
            "account_id": account_id,
            "name": spec["name"],
            "address": ADDRESSES[spec["address"]],
            "ip_address": spec["ip"],
            "payment_fingerprint": _fingerprint(spec["card"]),
            "orders": orders,
        })
        for i, (order_index, timestamp, reason, outcome, message) in enumerate(
                spec["refunds"], start=1):
            refund_id = f"R{len(refunds) + 1:03d}"
            refund_ids[(account_id, i)] = refund_id
            order = orders[order_index - 1]
            refunds.append({
                "refund_id": refund_id,
                "account_id": account_id,
                "order_id": order["order_id"],
                "amount": order["amount"],
                "reason": reason,
                "support_message": message,
                "timestamp": timestamp,
                "outcome": outcome,
            })
    return accounts, refunds, order_ids, refund_ids


def build_accounts_orders() -> dict:
    """Source 1: accounts in the team's Account.json format."""
    accounts, _, _, _ = _build()
    return {"dataset_name": DATASET_ACCOUNTS, "as_of": AS_OF, "synthetic": True,
            "accounts": accounts}


def build_refunds_tickets() -> dict:
    """Source 2: refund requests (support tickets), one record per refund."""
    _, refunds, _, _ = _build()
    return {"dataset_name": DATASET_REFUNDS, "as_of": AS_OF, "synthetic": True,
            "refunds": refunds}


def build_demo_events() -> dict:
    """Evidence that arrives during the demo, after the two sources are loaded.

    The stories describe what happened, not what the karma result should be:
    the score must come from recalling memory at runtime.
    """
    _, refunds, order_ids, refund_ids = _build()
    return {
        "note": "Not loaded at startup. Feed these in, in order, during the demo.",
        "as_of": AS_OF,
        "synthetic": True,
        "events": [
            {
                "event_id": "EVT-01",
                "type": "new_refund",
                "cognee_op": "remember",
                "dataset_name": DATASET_REFUNDS,
                "account_id": "A009",
                "refund": {
                    "refund_id": f"R{len(refunds) + 1:03d}",
                    "account_id": "A009",
                    "order_id": order_ids[("A009", 1)],
                    "amount": CATALOG["SKU-SPKR"][1],
                    "reason": INR,
                    "support_message": "Speaker never arrived.",
                    "timestamp": "2026-12-15",
                    "outcome": PENDING,
                },
                "story": "A recently opened account files its first never-arrived claim.",
            },
            {
                "event_id": "EVT-02",
                "type": "refunds_confirmed_legit",
                "cognee_op": "forget",
                "dataset_name": DATASET_REFUNDS,
                "account_id": "A011",
                "refund_ids": [refund_ids[("A011", i)] for i in (2, 3, 4)],
                "story": "The carrier confirms the three parcels were lost at its "
                         "Chicago hub, so the claims were genuine.",
            },
        ],
    }


OUTPUT_FILES = {
    "accounts_orders.json": build_accounts_orders,
    "refunds_tickets.json": build_refunds_tickets,
    "demo_events.json": build_demo_events,
}


def write(out_dir: Path | str = Path(__file__).resolve().parent) -> list[Path]:
    """Write all output files to out_dir and return their paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, build in OUTPUT_FILES.items():
        path = out_dir / name
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(build(), f, indent=2)
            f.write("\n")
        paths.append(path)
    return paths


PROJECT_DIR = os.path.realpath(Path(__file__).parents[1])


def checked_out_dir(raw: Path | str) -> Path:
    """Resolve raw (following symlinks) and refuse it unless it is the project
    folder or inside it. Guards --out against path traversal."""
    real = os.path.realpath(raw)
    if real == PROJECT_DIR:
        return Path(PROJECT_DIR)
    prefix = os.path.join(PROJECT_DIR, "")
    if not real.startswith(prefix):
        raise ValueError(f"{raw}: --out must be a folder inside the project")
    # Rebuild it from the project folder, one plain name per level: this is
    # what lets Snyk Code see the path as sanitized, so keep it.
    path = PROJECT_DIR
    for part in real[len(prefix):].split(os.sep):
        path = os.path.join(path, os.path.basename(part))
    return Path(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent),
                        help="output folder inside the project (default: this data/ folder)")
    args = parser.parse_args(argv)
    try:
        out_dir = checked_out_dir(args.out)
    except ValueError as e:
        parser.error(str(e))
    for path in write(out_dir):
        print(f"wrote {path}")
    accounts = build_accounts_orders()["accounts"]
    refunds = build_refunds_tickets()["refunds"]
    orders = sum(len(a["orders"]) for a in accounts)
    print(f"{len(accounts)} accounts, {orders} orders, {len(refunds)} refunds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
