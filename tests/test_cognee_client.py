"""Tests for cognee_client against a real Cognee store in a temporary folder.

    python -m unittest tests/test_cognee_client.py

No API key or model is needed. The semantic ticket test runs only with
KARMA_TEST_SEMANTIC=1, because it uses a model (see cognee_client's docstring).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
STORE = tempfile.mkdtemp(prefix="karma-cognee-test-")
os.environ["KARMA_COGNEE_DIR"] = STORE
os.environ["COGNEE_LOGS_DIR"] = str(Path(STORE) / "logs")

from helpers import ROOT, evidence_from_synthetic, load_generator

import cognee_client as cc
import karma

gen = load_generator()
ACCOUNTS = gen.build_accounts_orders()
REFUNDS = gen.build_refunds_tickets()
EVENTS = {e["event_id"]: e for e in gen.build_demo_events()["events"]}
ACCOUNT_IDS = [a["account_id"] for a in ACCOUNTS["accounts"]]


def tearDownModule():
    shutil.rmtree(STORE, ignore_errors=True)


def in_new_process(code, store=STORE):
    """Run code in a fresh Python, from a folder with no data files, and parse its output."""
    env = {**os.environ, "KARMA_COGNEE_DIR": str(store), "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", code], cwd=tempfile.gettempdir(), env=env,
                          capture_output=True, text=True, timeout=180)
    if done.returncode:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout.strip().splitlines()[-1])


class RestartTest(unittest.TestCase):
    """Uses its own store, opened only by child processes (one process at a time)."""

    def test_memory_survives_restart_and_is_load_bearing(self):
        store = Path(STORE) / "restart"
        empty = in_new_process(
            "import json, cognee_client as c\n"
            "try: c.recall('A008'); print(json.dumps('recalled'))\n"
            "except c.MemoryNotLoadedError: print(json.dumps('not loaded'))", store)
        self.assertEqual(empty, "not loaded")

        load = ("import json, sys, cognee_client as c\n"
                f"d = {str(ROOT / 'data')!r}\n"
                "c.remember_accounts(json.load(open(d + '/accounts_orders.json')))\n"
                "r = c.remember_refunds(json.load(open(d + '/refunds_tickets.json')))\n"
                "print(json.dumps(len(r['added'])))")
        self.assertEqual(in_new_process(load, store), len(REFUNDS["refunds"]))

        # The reading process cannot open the source files at all.
        read = ("import builtins, io, json, pathlib, cognee_client as c\n"
                "real = io.open\n"
                "def guarded(f, *a, **k):\n"
                "    assert 'accounts_orders' not in str(f) and 'refunds_tickets' not in str(f)\n"
                "    return real(f, *a, **k)\n"
                "builtins.open = io.open = guarded\n"
                "print(json.dumps(c.recall('A008')))")
        evidence = in_new_process(read, store)
        self.assertEqual(karma.compute_karma(evidence).score, 47)


class CogneeClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.first_load = (cc.remember_accounts(ACCOUNTS), cc.remember_refunds(REFUNDS))

    def assert_matches_source(self, account_id, refunds=None):
        expected = evidence_from_synthetic(account_id, ACCOUNTS["accounts"],
                                           refunds or REFUNDS["refunds"])
        actual = cc.recall(account_id)
        self.assertEqual(karma.compute_karma(actual), karma.compute_karma(expected))
        parse = karma.AccountEvidence.from_dict
        self.assertEqual({r.refund_id: r for r in parse(actual).refunds},
                         {r.refund_id: r for r in parse(expected).refunds})
        self.assertEqual([(k.account_id, k.shared) for k in parse(actual).linked_accounts],
                         [(k.account_id, k.shared) for k in parse(expected).linked_accounts])

    def test_both_sources_are_ingested(self):
        accounts, refunds = self.first_load
        self.assertEqual(accounts["added"], sorted(ACCOUNT_IDS))
        self.assertEqual(refunds["added"], sorted(r["refund_id"] for r in REFUNDS["refunds"]))

    def test_dataset_names_match_generator(self):
        self.assertEqual((cc.DATASET_ACCOUNTS, cc.DATASET_REFUNDS),
                         (gen.DATASET_ACCOUNTS, gen.DATASET_REFUNDS))
        with self.assertRaises(ValueError):
            cc.remember_accounts(REFUNDS)

    def test_every_account_recalls_the_evidence_karma_expects(self):
        for account_id in ACCOUNT_IDS:
            with self.subTest(account_id):
                self.assert_matches_source(account_id)

    def test_shared_payment_address_and_ip(self):
        links = {k["account_id"]: k["shared"] for k in cc.recall("A007")["linked_accounts"]}
        self.assertEqual(links, {"A008": ["address", "payment"],
                                 "A009": ["ip", "payment"]})

    def test_historical_refunds(self):
        refunds = cc.recall("A007")["refunds"]
        self.assertEqual([r["refund_id"] for r in refunds],
                         ["R004", "R005", "R006", "R007"])
        self.assertEqual(refunds[-1], {
            "refund_id": "R007", "reason": "item_never_arrived", "status": "denied",
            "timestamp": "2026-11-21", "order_id": "O022", "amount": 99.0})

    def test_clean_account(self):
        self.assertEqual(cc.recall("A012"), {
            "account_id": "A012", "refunds": [], "pending_order_ids": [],
            "linked_accounts": []})

    def test_unknown_and_malformed_accounts_are_not_clean(self):
        with self.assertRaises(cc.UnknownAccountError):
            cc.recall("A999")
        for bad in ("", "a001", "A001\n", "A001' OR '1'='1", None):
            with self.subTest(bad), self.assertRaises(ValueError):
                cc.recall(bad)
        orphan = {**REFUNDS["refunds"][0], "refund_id": "R999", "account_id": "A999"}
        with self.assertRaises(cc.UnknownAccountError):
            cc.remember_refund(orphan)

    def test_duplicate_ingestion_changes_nothing(self):
        before = cc.graph_snapshot()
        accounts, refunds = cc.remember_accounts(ACCOUNTS), cc.remember_refunds(REFUNDS)
        self.assertEqual((accounts["added"], accounts["updated"]), ([], []))
        self.assertEqual((refunds["added"], refunds["updated"]), ([], []))
        self.assertEqual(cc.graph_snapshot(), before)

    def test_graph_snapshot(self):
        snapshot = cc.graph_snapshot()
        kinds = [n["type"] for n in snapshot["nodes"]]
        self.assertEqual({k: kinds.count(k) for k in set(kinds)}, {
            "Account": 12, "Address": 10, "IPAddress": 10, "PaymentMethod": 10,
            "RefundEvent": len(REFUNDS["refunds"])})
        relations = [e["type"] for e in snapshot["edges"]]
        self.assertEqual({k: relations.count(k) for k in set(relations)}, {
            "USES_ADDRESS": 12, "USES_IP": 12, "USES_PAYMENT": 12,
            "REQUESTED": len(REFUNDS["refunds"]),
            "SHARES_ADDRESS": 2, "SHARES_IP": 2, "SHARES_PAYMENT": 3})
        ids = [n["id"] for n in snapshot["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        for edge in snapshot["edges"]:
            self.assertTrue({edge["source"], edge["target"]} <= set(ids))
            self.assertEqual(edge["inferred"], edge["type"].startswith("SHARES_"))
        json.dumps(snapshot)

    def test_changed_account_drops_its_old_link(self):
        original = next(a for a in ACCOUNTS["accounts"] if a["account_id"] == "A006")
        moved = {**original, "address": ACCOUNTS["accounts"][0]["address"]}
        try:
            self.assertEqual(cc.remember_accounts([moved])["updated"], ["A006"])
            links = {k["account_id"]: k["shared"]
                     for k in cc.recall("A006")["linked_accounts"]}
            self.assertEqual(links, {"A001": ["address"], "A005": ["ip"]})
        finally:
            cc.remember_accounts([original])
        self.assert_matches_source("A006")

    def test_addresses_match_only_when_identical(self):
        original = next(a for a in ACCOUNTS["accounts"] if a["account_id"] == "A012")
        other = ACCOUNTS["accounts"][0]["address"]
        try:
            cc.remember_accounts([{**original, "address": other.lower()}])
            self.assertEqual(cc.recall("A012")["linked_accounts"], [])
            cc.remember_accounts([{**original, "address": other}])
            self.assertEqual([k["account_id"] for k in cc.recall("A012")["linked_accounts"]],
                             ["A001"])
        finally:
            cc.remember_accounts([original])
        self.assert_matches_source("A012")

    def test_old_account_format_is_rejected(self):
        original = ACCOUNTS["accounts"][0]
        for bad in ({"account_id": "ACC-1001"}, {"address": {"address_id": "ADDR-01"}},
                    {"payment_fingerprint": None}, {"ip_address": "not-an-ip"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                cc.remember_accounts([{**original, **bad}])

    def test_new_refund_is_remembered_updated_and_forgotten(self):
        refund = EVENTS["EVT-01"]["refund"]
        try:
            report = cc.improve([refund])
            self.assertEqual(report["refunds"]["added"], ["R018"])
            self.assertTrue(report["stages"])
            self.assert_matches_source("A009", REFUNDS["refunds"] + [refund])
            self.assertEqual(cc.remember_refund({**refund, "status": "denied"})["updated"],
                             ["R018"])
            self.assertEqual([r["status"] for r in cc.recall("A009")["refunds"]], ["denied"])
        finally:
            cc.forget_refunds(["R018"], reason="test cleanup")
        self.assert_matches_source("A009")

    def test_forget_needs_a_reason_keeps_history_and_survives_reload(self):
        event = EVENTS["EVT-02"]
        ids = event["refund_ids"]
        with self.assertRaises(ValueError):
            cc.forget_refunds(ids, reason=" ")
        try:
            result = cc.forget_refunds([*ids, "R999"], reason=event["story"])
            self.assertEqual(result, {"forgotten": ids, "not_found": ["R999"]})
            self.assertEqual(karma.compute_karma(cc.recall("A011")).score, 98)
            log = {e["refund_id"]: e for e in cc.forgotten_refunds()}
            self.assertEqual(log[ids[0]]["reason"], event["story"])
            self.assertEqual(log[ids[0]]["record"]["account_id"], "A011")
            self.assertEqual(cc.remember_refunds(REFUNDS)["skipped_forgotten"], ids)
            self.assertEqual(len(cc.recall("A011")["refunds"]), 1)
        finally:
            for refund in REFUNDS["refunds"]:
                if refund["refund_id"] in ids:
                    cc.remember_refund(refund)
        self.assert_matches_source("A011")

    @unittest.skipUnless(os.environ.get("KARMA_TEST_SEMANTIC") == "1",
                         "set KARMA_TEST_SEMANTIC=1 to run (uses a model)")
    def test_semantic_ticket_search(self):
        wanted = {"R001", "R002", "R005", "R014"}
        tickets = [r for r in REFUNDS["refunds"] if r["refund_id"] in wanted]
        self.assertEqual(set(cc.remember_tickets(tickets)["remembered"]), wanted)
        self.assertEqual(cc.remember_tickets(tickets)["remembered"], [])
        hits = cc.search_tickets("footwear was the incorrect size", limit=2)
        self.assertEqual(hits[0]["refund_id"], "R002", hits)
        cc.forget_refunds(["R002"], reason="test cleanup")
        hits = cc.search_tickets("footwear was the incorrect size", limit=4)
        self.assertNotIn("R002", [h["refund_id"] for h in hits])
        cc.remember_refund(next(r for r in tickets if r["refund_id"] == "R002"))


if __name__ == "__main__":
    unittest.main()
