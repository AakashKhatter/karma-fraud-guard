import ipaddress
import json
import tempfile
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path

from helpers import load_generator

gen = load_generator()

DOC_NETWORKS = [ipaddress.ip_network(n) for n in
                ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.accounts = gen.build_accounts_orders()["accounts"]
        self.refunds = gen.build_refunds_tickets()["refunds"]
        self.events = gen.build_demo_events()["events"]

    def test_deterministic(self):
        self.assertEqual(gen.build_accounts_orders(), gen.build_accounts_orders())
        self.assertEqual(gen.build_refunds_tickets(), gen.build_refunds_tickets())
        self.assertEqual(gen.build_demo_events(), gen.build_demo_events())

    def test_account_count_in_spec_range(self):
        self.assertTrue(8 <= len(self.accounts) <= 12, len(self.accounts))

    def test_ids_unique(self):
        for ids in ([a["account_id"] for a in self.accounts],
                    [o["order_id"] for a in self.accounts for o in a["orders"]],
                    [r["refund_id"] for r in self.refunds]):
            self.assertEqual(len(ids), len(set(ids)))

    def test_refunds_point_at_their_own_accounts_orders(self):
        owner = {o["order_id"]: a["account_id"] for a in self.accounts for o in a["orders"]}
        for r in self.refunds:
            self.assertEqual(owner[r["order_id"]], r["account_id"], r["refund_id"])

    def test_synthetic_identifiers_only(self):
        for a in self.accounts:
            ip = ipaddress.ip_address(a["ip_address"])
            self.assertTrue(any(ip in n for n in DOC_NETWORKS), a["ip_address"])
            self.assertRegex(a["email"], r"@example\.(com|net|org)$")
            self.assertTrue(a["payment_method"]["fingerprint"].startswith("fp_"))

    def test_shared_identifiers_resolve_to_one_node(self):
        # Same node id must always carry the same details, or the graph forks.
        for key in ("address", "payment_method"):
            by_id = defaultdict(list)
            for a in self.accounts:
                node = a[key]
                by_id[node[f"{key}_id"]].append(node)
            for nodes in by_id.values():
                self.assertTrue(all(n == nodes[0] for n in nodes))

    def test_planted_linkage_and_clusters_exist(self):
        linked = set()
        for kind in ("address", "ip", "payment"):
            groups = defaultdict(set)
            for a in self.accounts:
                value = {"address": a["address"]["address_id"], "ip": a["ip_address"],
                         "payment": a["payment_method"]["payment_method_id"]}[kind]
                groups[value].add(a["account_id"])
            for members in groups.values():
                if len(members) > 1:
                    linked |= members
        self.assertGreaterEqual(len(linked), 3)

        inr = defaultdict(list)
        for r in self.refunds:
            if r["reason"] == "item_never_arrived":
                inr[r["account_id"]].append(date.fromisoformat(r["created_at"]))
        clustered = [acc for acc, days in inr.items()
                     if any(sum(0 <= (d - start).days <= 30 for d in days) >= 3 for start in days)]
        self.assertGreaterEqual(len(clustered), 2)

    def test_demo_events_reference_existing_records(self):
        account_ids = {a["account_id"] for a in self.accounts}
        order_ids = {o["order_id"] for a in self.accounts for o in a["orders"]}
        refund_ids = {r["refund_id"] for r in self.refunds}
        for e in self.events:
            self.assertIn(e["account_id"], account_ids)
            if e["type"] == "new_refund":
                self.assertNotIn(e["refund"]["refund_id"], refund_ids)
                self.assertIn(e["refund"]["order_id"], order_ids)
            else:
                self.assertTrue(set(e["refund_ids"]) <= refund_ids)

    def test_write_produces_parseable_files_with_dataset_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {p.name: p for p in gen.write(tmp)}
            accounts = json.loads(Path(paths["accounts_orders.json"]).read_text("utf-8"))
            refunds = json.loads(Path(paths["refunds_tickets.json"]).read_text("utf-8"))
            self.assertEqual(accounts["dataset_name"], gen.DATASET_ACCOUNTS)
            self.assertEqual(refunds["dataset_name"], gen.DATASET_REFUNDS)
            self.assertNotEqual(gen.DATASET_ACCOUNTS, gen.DATASET_REFUNDS)


if __name__ == "__main__":
    unittest.main()
