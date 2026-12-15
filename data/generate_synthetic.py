"""Generate the two synthetic data sources for Karma Fraud-Guard.

Owner: Person A.

Everything here is fictional: made-up names, example.com/.net/.org emails,
IPs from the documentation-only ranges (RFC 5737), and fake payment
fingerprints. No real customer data.

Outputs (written to data/ by default):

    accounts_orders.json  source 1, load into Cognee dataset DATASET_ACCOUNTS
    refunds_tickets.json  source 2, load into Cognee dataset DATASET_REFUNDS
    demo_events.json      NOT loaded at startup; fed in live during the demo

The output is deterministic (no randomness, no clock), so every teammate's
agent loads exactly the same graph.

Shapes (what cognee_client.py ingests):

    accounts_orders.json
      {"dataset_name", "as_of", "synthetic": true, "accounts": [
        {"account_id": "ACC-1001", "name", "email", "created_at": "YYYY-MM-DD",
         "address": {"address_id": "ADDR-01", "line1", "city", "region",
                     "postal_code", "country"},
         "ip_address": "198.51.100.11",
         "payment_method": {"payment_method_id": "PM-01", "brand", "last4",
                            "fingerprint"},
         "orders": [{"order_id": "ORD-1001-01", "placed_at": "YYYY-MM-DD",
                     "sku", "item", "amount", "status"}]}]}

    refunds_tickets.json
      {"dataset_name", "as_of", "synthetic": true, "refunds": [
        {"refund_id": "RF-1001-01", "account_id", "order_id",
         "created_at": "YYYY-MM-DD", "reason", "status", "amount",
         "description"}]}

Node identity for the ontology: two accounts share an Address node when their
address_id matches, an IPAddress node when ip_address matches, and a
PaymentMethod node when payment_method_id (and fingerprint) matches.

Enums:
    order status   delivered | shipped | pending
    refund reason  item_never_arrived | damaged | wrong_item | not_as_described
    refund status  approved | denied | pending | disputed

Planted scenarios (for the demo story; the app must discover these through
Cognee at runtime, never read them from here):
    - a three-account ring sharing one card, plus an address and an IP,
      with a cluster of "item never arrived" claims on one of them
    - a solo refund abuser with a never-arrived cluster and no linked accounts
    - a two-person household sharing an address and IP (a benign link)
    - a customer whose never-arrived claims were genuine (a carrier loss),
      resolved later by a demo event that should be handled with forget
    - several clean accounts
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

# PROPOSED dataset names: agree these with the team before anyone loads data.
DATASET_ACCOUNTS = "karma_fraud_guard_accounts"
DATASET_REFUNDS = "karma_fraud_guard_refunds"
AS_OF = "2026-12-15"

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

# key -> (line1, city, region, postal_code). IDs follow this order: ADDR-01, ...
ADDRESSES = {
    "portland": ("14 Larkspur Lane", "Portland", "OR", "97201"),
    "austin": ("2210 Cedar Hollow Dr", "Austin", "TX", "78704"),
    "seattle": ("507 Wren Street Unit 3", "Seattle", "WA", "98103"),
    "denver": ("91 Aspen Ridge Rd", "Denver", "CO", "80205"),
    "san_diego": ("302 Juniper Ct", "San Diego", "CA", "92104"),
    "tampa_harbor": ("88 Harbor View Rd Apt 4B", "Tampa", "FL", "33602"),
    "tampa_bayshore": ("1200 Bayshore Blvd Unit 12", "Tampa", "FL", "33606"),
    "phoenix": ("4415 Saguaro Way", "Phoenix", "AZ", "85016"),
    "chicago": ("760 Kingsbury Ave Apt 9", "Chicago", "IL", "60642"),
    "boston": ("33 Beacon Terrace", "Boston", "MA", "02116"),
}

# key -> (brand, last4). IDs follow this order: PM-01, ...
PAYMENT_METHODS = {
    "maya": ("visa", "1881"),
    "daniel": ("mastercard", "5320"),
    "priya": ("amex", "3005"),
    "lucas": ("visa", "7712"),
    "sofia": ("visa", "2093"),
    "tomas": ("mastercard", "6648"),
    "tampa_card": ("visa", "4417"),
    "riley": ("mastercard", "9051"),
    "ethan": ("visa", "3390"),
    "hannah": ("amex", "1450"),
}

INR = "item_never_arrived"

# orders: (placed_at, sku, status), listed oldest first; ORD-<n>-01 is the first.
# refunds: (1-based order index, created_at, reason, status, description)
ACCOUNTS = [
    {
        "account_id": "ACC-1001", "name": "Maya Chen",
        "email": "maya.chen@example.com", "created_at": "2024-03-12",
        "address": "portland", "ip": "198.51.100.11", "payment": "maya",
        "orders": [("2026-08-02", "SKU-MUG", "delivered"),
                   ("2026-10-14", "SKU-LAMP", "delivered"),
                   ("2026-12-10", "SKU-SHOE", "shipped")],
        "refunds": [(2, "2026-10-20", "damaged", "approved",
                     "Lamp arrived with a cracked base. Photo attached.")],
    },
    {
        "account_id": "ACC-1002", "name": "Daniel Okafor",
        "email": "daniel.okafor@example.net", "created_at": "2023-11-05",
        "address": "austin", "ip": "198.51.100.12", "payment": "daniel",
        "orders": [("2026-06-18", "SKU-BKPK", "delivered"),
                   ("2026-09-01", "SKU-SPKR", "delivered"),
                   ("2026-11-11", "SKU-JCKT", "delivered"),
                   ("2026-12-12", "SKU-BLND", "pending")],
        "refunds": [],
    },
    {
        "account_id": "ACC-1003", "name": "Priya Raman",
        "email": "priya.raman@example.org", "created_at": "2025-01-20",
        "address": "seattle", "ip": "198.51.100.13", "payment": "priya",
        "orders": [("2026-07-09", "SKU-SHOE", "delivered"),
                   ("2026-10-30", "SKU-WTCH", "delivered"),
                   ("2026-12-05", "SKU-MUG", "delivered")],
        "refunds": [(1, "2026-07-15", "wrong_item", "approved",
                     "Received size 7 instead of the size 9 I ordered.")],
    },
    {
        "account_id": "ACC-1004", "name": "Lucas Moreau",
        "email": "lucas.moreau@example.com", "created_at": "2025-06-02",
        "address": "denver", "ip": "198.51.100.14", "payment": "lucas",
        "orders": [("2026-09-22", "SKU-TABL", "delivered"),
                   ("2026-12-11", "SKU-HDPH", "pending")],
        "refunds": [],
    },
    # Household: 1005 and 1006 share an address and home IP (benign link).
    {
        "account_id": "ACC-1005", "name": "Sofia Alvarez",
        "email": "sofia.alvarez@example.com", "created_at": "2024-08-15",
        "address": "san_diego", "ip": "198.51.100.15", "payment": "sofia",
        "orders": [("2026-05-03", "SKU-JCKT", "delivered"),
                   ("2026-10-02", "SKU-BLND", "delivered"),
                   ("2026-12-01", "SKU-LAMP", "delivered")],
        "refunds": [(2, "2026-10-08", "wrong_item", "approved",
                     "Box contained a hand mixer, not the blender.")],
    },
    {
        "account_id": "ACC-1006", "name": "Tomas Alvarez",
        "email": "tomas.alvarez@example.net", "created_at": "2024-09-01",
        "address": "san_diego", "ip": "198.51.100.15", "payment": "tomas",
        "orders": [("2026-08-19", "SKU-SPKR", "delivered"),
                   ("2026-11-28", "SKU-BKPK", "delivered")],
        "refunds": [],
    },
    # Ring: 1007, 1008, 1009 share one card; 1008 shares 1007's address;
    # 1009 shares 1007's IP. 1007 has the never-arrived cluster.
    {
        "account_id": "ACC-1007", "name": "Jordan Blake",
        "email": "jordan.blake@example.com", "created_at": "2025-12-01",
        "address": "tampa_harbor", "ip": "203.0.113.77", "payment": "tampa_card",
        "orders": [("2026-08-14", "SKU-MUG", "delivered"),
                   ("2026-10-28", "SKU-HDPH", "delivered"),
                   ("2026-11-02", "SKU-WTCH", "delivered"),
                   ("2026-11-06", "SKU-TABL", "delivered"),
                   ("2026-11-12", "SKU-SPKR", "delivered"),
                   ("2026-12-13", "SKU-WTCH", "pending")],
        "refunds": [
            (2, "2026-11-03", INR, "approved",
             "Headphones never showed up. Tracking says delivered but nothing at my door."),
            (3, "2026-11-08", INR, "approved", "Watch never arrived."),
            (4, "2026-11-12", INR, "approved", "Tablet package not received."),
            (5, "2026-11-21", INR, "denied",
             "Speaker never came. Agent note: carrier GPS scan and photo show "
             "delivery to the front door; claim denied."),
        ],
    },
    {
        "account_id": "ACC-1008", "name": "Jamie Black",
        "email": "jamie.black@example.org", "created_at": "2026-02-14",
        "address": "tampa_harbor", "ip": "203.0.113.78", "payment": "tampa_card",
        "orders": [("2026-08-30", "SKU-JCKT", "delivered"),
                   ("2026-09-03", "SKU-SHOE", "delivered"),
                   ("2026-11-15", "SKU-HDPH", "delivered"),
                   ("2026-12-14", "SKU-TABL", "pending")],
        "refunds": [
            (1, "2026-09-06", INR, "approved", "Jacket never arrived."),
            (2, "2026-09-10", "damaged", "approved", "Shoes arrived with a torn sole."),
            (3, "2026-11-20", INR, "approved", "Headphones not delivered."),
        ],
    },
    {
        "account_id": "ACC-1009", "name": "J. Blakeley",
        "email": "jblakeley@example.net", "created_at": "2026-12-08",
        "address": "tampa_bayshore", "ip": "203.0.113.77", "payment": "tampa_card",
        "orders": [("2026-12-09", "SKU-SPKR", "delivered"),
                   ("2026-12-14", "SKU-WTCH", "pending")],
        "refunds": [],
    },
    # Solo refund abuser: never-arrived cluster, no shared identifiers.
    {
        "account_id": "ACC-1010", "name": "Riley Quinn",
        "email": "riley.quinn@example.com", "created_at": "2025-04-10",
        "address": "phoenix", "ip": "192.0.2.20", "payment": "riley",
        "orders": [("2026-06-11", "SKU-BKPK", "delivered"),
                   ("2026-10-05", "SKU-TABL", "delivered"),
                   ("2026-10-12", "SKU-WTCH", "delivered"),
                   ("2026-10-20", "SKU-HDPH", "delivered"),
                   ("2026-12-12", "SKU-SHOE", "pending")],
        "refunds": [
            (2, "2026-10-09", INR, "approved", "Tablet never arrived."),
            (3, "2026-10-17", INR, "approved", "Smart watch missing, never delivered."),
            (4, "2026-10-29", INR, "denied",
             "Headphones never arrived. Agent note: signed for at delivery; claim denied."),
        ],
    },
    # Genuine carrier loss: three disputed claims, resolved by demo event EVT-02.
    {
        "account_id": "ACC-1011", "name": "Ethan Park",
        "email": "ethan.park@example.org", "created_at": "2023-07-22",
        "address": "chicago", "ip": "192.0.2.21", "payment": "ethan",
        "orders": [("2026-08-08", "SKU-BLND", "delivered"),
                   ("2026-12-01", "SKU-SPKR", "shipped"),
                   ("2026-12-01", "SKU-LAMP", "shipped"),
                   ("2026-12-02", "SKU-JCKT", "shipped"),
                   ("2026-12-13", "SKU-MUG", "pending")],
        "refunds": [
            (1, "2026-08-14", "damaged", "approved", "Blender jar cracked in transit."),
            (2, "2026-12-07", INR, "disputed",
             "Speaker never arrived; tracking stuck at the Chicago hub since Dec 3."),
            (3, "2026-12-07", INR, "disputed",
             "Lamp never arrived; same stuck tracking as my other order."),
            (4, "2026-12-08", INR, "disputed",
             "Jacket never arrived; a third order stuck at the Chicago hub."),
        ],
    },
    {
        "account_id": "ACC-1012", "name": "Hannah Weiss",
        "email": "hannah.weiss@example.com", "created_at": "2024-12-03",
        "address": "boston", "ip": "192.0.2.22", "payment": "hannah",
        "orders": [("2026-07-27", "SKU-HDPH", "delivered"),
                   ("2026-11-19", "SKU-BKPK", "delivered"),
                   ("2026-12-09", "SKU-MUG", "shipped")],
        "refunds": [],
    },
]


def _num(account_id: str) -> str:
    return account_id.split("-", 1)[1]


def _order_id(account_id: str, index: int) -> str:
    return f"ORD-{_num(account_id)}-{index:02d}"


def _refund_id(account_id: str, index: int) -> str:
    return f"RF-{_num(account_id)}-{index:02d}"


def _address(key: str) -> dict:
    line1, city, region, postal_code = ADDRESSES[key]
    index = list(ADDRESSES).index(key) + 1
    return {"address_id": f"ADDR-{index:02d}", "line1": line1, "city": city,
            "region": region, "postal_code": postal_code, "country": "US"}


def _payment(key: str) -> dict:
    brand, last4 = PAYMENT_METHODS[key]
    index = list(PAYMENT_METHODS).index(key) + 1
    fingerprint = "fp_" + hashlib.sha256(f"kfg-synthetic-{key}".encode()).hexdigest()[:16]
    return {"payment_method_id": f"PM-{index:02d}", "brand": brand,
            "last4": last4, "fingerprint": fingerprint}


def _orders(spec: dict) -> list[dict]:
    orders = []
    for i, (placed_at, sku, status) in enumerate(spec["orders"], start=1):
        item, price = CATALOG[sku]
        orders.append({"order_id": _order_id(spec["account_id"], i), "placed_at": placed_at,
                       "sku": sku, "item": item, "amount": price, "status": status})
    return orders


def build_accounts_orders() -> dict:
    """Source 1: accounts with their address, IP, payment method and orders."""
    accounts = []
    for spec in ACCOUNTS:
        accounts.append({
            "account_id": spec["account_id"],
            "name": spec["name"],
            "email": spec["email"],
            "created_at": spec["created_at"],
            "address": _address(spec["address"]),
            "ip_address": spec["ip"],
            "payment_method": _payment(spec["payment"]),
            "orders": _orders(spec),
        })
    return {"dataset_name": DATASET_ACCOUNTS, "as_of": AS_OF, "synthetic": True,
            "accounts": accounts}


def build_refunds_tickets() -> dict:
    """Source 2: refund requests (support tickets), one record per refund."""
    refunds = []
    for spec in ACCOUNTS:
        orders = _orders(spec)
        for i, (order_index, created_at, reason, status, description) in enumerate(
                spec["refunds"], start=1):
            order = orders[order_index - 1]
            refunds.append({
                "refund_id": _refund_id(spec["account_id"], i),
                "account_id": spec["account_id"],
                "order_id": order["order_id"],
                "created_at": created_at,
                "reason": reason,
                "status": status,
                "amount": order["amount"],
                "description": description,
            })
    return {"dataset_name": DATASET_REFUNDS, "as_of": AS_OF, "synthetic": True,
            "refunds": refunds}


def build_demo_events() -> dict:
    """Evidence that arrives during the demo, after the two sources are loaded.

    The stories describe what happened, not what the karma result should be:
    the score must come from recalling memory at runtime.
    """
    speaker = CATALOG["SKU-SPKR"][1]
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
                "account_id": "ACC-1009",
                "refund": {
                    "refund_id": _refund_id("ACC-1009", 1),
                    "account_id": "ACC-1009",
                    "order_id": _order_id("ACC-1009", 1),
                    "created_at": "2026-12-15",
                    "reason": INR,
                    "status": "pending",
                    "amount": speaker,
                    "description": "Speaker never arrived.",
                },
                "story": "A week-old account files its first never-arrived claim.",
            },
            {
                "event_id": "EVT-02",
                "type": "refunds_confirmed_legit",
                "cognee_op": "forget",
                "dataset_name": DATASET_REFUNDS,
                "account_id": "ACC-1011",
                "refund_ids": [_refund_id("ACC-1011", i) for i in (2, 3, 4)],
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent),
                        help="output folder (default: this data/ folder)")
    args = parser.parse_args(argv)
    for path in write(args.out):
        print(f"wrote {path}")
    accounts = build_accounts_orders()["accounts"]
    refunds = build_refunds_tickets()["refunds"]
    orders = sum(len(a["orders"]) for a in accounts)
    print(f"{len(accounts)} accounts, {orders} orders, {len(refunds)} refunds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
