import io
import ipaddress
import json
import os
import tempfile
import unittest
from collections import defaultdict
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path

from helpers import load_generator

gen = load_generator()

DOC_NETWORKS = [ipaddress.ip_network(n) for n in
                ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]

# The team's accounts.json and refunds.json formats from the shared doc.
# Orders add "status", which the hold action needs to find pending orders.
ACCOUNT_KEYS = {"account_id", "name", "address", "ip_address", "payment_fingerprint", "orders"}
ORDER_KEYS = {"order_id", "amount", "timestamp", "status"}
REFUND_KEYS = {"refund_id", "account_id", "order_id", "amount", "reason", "support_message",
               "timestamp", "outcome"}
REASONS = {"Item never arrived", "Damaged", "Wrong item", "Not as described"}
OUTCOMES = {"APPROVED", "CONFIRMED_ABUSE", "PENDING", "DISPUTED"}


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.accounts = gen.build_accounts_orders()["accounts"]
        self.refunds = gen.build_refunds_tickets()["refunds"]
        self.events = gen.build_demo_events()["events"]

    def test_deterministic(self):
        self.assertEqual(gen.build_accounts_orders(), gen.build_accounts_orders())
        self.assertEqual(gen.build_refunds_tickets(), gen.build_refunds_tickets())
        self.assertEqual(gen.build_demo_events(), gen.build_demo_events())

    def test_matches_team_account_format(self):
        for a in self.accounts:
            self.assertEqual(set(a), ACCOUNT_KEYS, a["account_id"])
            self.assertRegex(a["account_id"], r"^A\d{3}$")
            self.assertRegex(a["payment_fingerprint"], r"^P\d{2}$")
            self.assertIsInstance(a["address"], str)
            for o in a["orders"]:
                self.assertEqual(set(o), ORDER_KEYS, o["order_id"])
                self.assertRegex(o["order_id"], r"^O\d{3}$")
                date.fromisoformat(o["timestamp"])
                self.assertIn(o["status"], {"delivered", "shipped", "pending"})
        for r in self.refunds:
            self.assertEqual(set(r), REFUND_KEYS, r["refund_id"])
            self.assertRegex(r["refund_id"], r"^R\d{3}$")
            self.assertIn(r["reason"], REASONS)
            self.assertIn(r["outcome"], OUTCOMES)
            date.fromisoformat(r["timestamp"])

    def test_account_count_in_spec_range(self):
        self.assertTrue(8 <= len(self.accounts) <= 12, len(self.accounts))

    def test_nearly_every_account_has_refunds(self):
        # The doc asks for a handful of refunds per account. One account is
        # left without any, so a demo event can give it its first claim.
        with_refunds = {r["account_id"] for r in self.refunds}
        without = [a["account_id"] for a in self.accounts if a["account_id"] not in with_refunds]
        self.assertLessEqual(len(without), 1, without)

    def test_ids_unique(self):
        for ids in ([a["account_id"] for a in self.accounts],
                    [o["order_id"] for a in self.accounts for o in a["orders"]],
                    [r["refund_id"] for r in self.refunds]):
            self.assertEqual(len(ids), len(set(ids)))

    def test_refunds_point_at_their_own_accounts_orders(self):
        owner = {o["order_id"]: a["account_id"] for a in self.accounts for o in a["orders"]}
        for r in self.refunds:
            self.assertEqual(owner[r["order_id"]], r["account_id"], r["refund_id"])

    def test_synthetic_ips_only(self):
        for a in self.accounts:
            ip = ipaddress.ip_address(a["ip_address"])
            self.assertTrue(any(ip in n for n in DOC_NETWORKS), a["ip_address"])

    def test_planted_linkage_and_clusters_exist(self):
        linked = set()
        for key in ("address", "ip_address", "payment_fingerprint"):
            groups = defaultdict(set)
            for a in self.accounts:
                groups[a[key]].add(a["account_id"])
            for members in groups.values():
                if len(members) > 1:
                    linked |= members
        self.assertGreaterEqual(len(linked), 3)

        inr = defaultdict(list)
        for r in self.refunds:
            if r["reason"] == "Item never arrived":
                inr[r["account_id"]].append(date.fromisoformat(r["timestamp"]))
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
                self.assertEqual(set(e["refund"]), REFUND_KEYS)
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


class OutDirTest(unittest.TestCase):
    """--out must stay inside the project (Snyk Code: path traversal)."""

    def test_folders_inside_the_project_are_accepted(self):
        self.assertEqual(gen.checked_out_dir(gen.PROJECT_DIR), Path(gen.PROJECT_DIR))
        data = Path(gen.PROJECT_DIR, "data")
        self.assertEqual(gen.checked_out_dir(data), data)
        self.assertEqual(gen.checked_out_dir(Path(data, "new", "..", "sub")), Path(data, "sub"))

    def test_folders_outside_the_project_are_refused(self):
        for raw in (os.path.join(gen.PROJECT_DIR, "..", "outside"),
                    gen.PROJECT_DIR + "-sibling"):
            with self.assertRaisesRegex(ValueError, "inside the project"):
                gen.checked_out_dir(raw)

    def test_cli_refuses_out_outside_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
                gen.main(["--out", tmp])
            self.assertEqual(cm.exception.code, 2)
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
