import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import evidence_from_synthetic, load_generator

import karma

gen = load_generator()

# Expected outcome of the synthetic scenario under the proposed formula.
EXPECTED = {
    "A001": (98, "ok"), "A002": (96, "ok"), "A003": (98, "ok"),
    "A004": (98, "ok"), "A005": (98, "ok"), "A006": (98, "ok"),
    "A007": (48, "hold"), "A008": (47, "hold"), "A009": (65, "watch"),
    "A010": (56, "hold"), "A011": (59, "hold"), "A012": (98, "ok"),
}


def inr(refund_id, timestamp=None, outcome="APPROVED"):
    return {"refund_id": refund_id, "reason": "Item never arrived",
            "outcome": outcome, "timestamp": timestamp}


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        self.accounts = gen.build_accounts_orders()["accounts"]
        self.refunds = gen.build_refunds_tickets()["refunds"]
        self.events = {e["event_id"]: e for e in gen.build_demo_events()["events"]}

    def score(self, account_id, refunds=None):
        ev = evidence_from_synthetic(account_id, self.accounts, refunds or self.refunds)
        return karma.compute_karma(ev)

    def test_every_account_matches_expected(self):
        for account_id, (score, band) in EXPECTED.items():
            with self.subTest(account_id):
                result = self.score(account_id)
                self.assertEqual((result.score, result.band), (score, band), result.explain())

    def test_alt_account_is_held_because_of_linkage(self):
        result = self.score("A008")
        self.assertEqual(result.refund_score, 82)  # fine on its own refunds
        codes = {d.code for d in result.deductions}
        self.assertTrue({"link_address", "link_payment"} <= codes)
        self.assertNotIn("link_ip", codes)

    def test_household_link_costs_nothing(self):
        for account_id in ("A005", "A006"):
            codes = {d.code for d in self.score(account_id).deductions}
            self.assertFalse(any(c.startswith("link_") for c in codes), account_id)

    def test_new_claim_pushes_fresh_account_into_hold(self):
        event = self.events["EVT-01"]
        result = self.score("A009", self.refunds + [event["refund"]])
        self.assertEqual((result.score, result.band), (57, "hold"), result.explain())
        self.assertEqual(result.pending_order_ids, ("O029",))

    def test_forgetting_genuine_claims_restores_karma(self):
        forgotten = set(self.events["EVT-02"]["refund_ids"])
        remaining = [r for r in self.refunds if r["refund_id"] not in forgotten]
        result = self.score("A011", remaining)
        self.assertEqual((result.score, result.band), (98, "ok"), result.explain())

    def test_no_memory_means_no_signal(self):
        # Rule 5: with nothing recalled, the app cannot tell anyone apart.
        for account_id in EXPECTED:
            result = karma.compute_karma({"account_id": account_id})
            self.assertEqual((result.score, result.band), (100, "ok"))


class FormulaTest(unittest.TestCase):
    def test_cluster_needs_dates_inside_the_window(self):
        spread = [inr("a", "2026-01-01"), inr("b", "2026-02-15"), inr("c", "2026-04-01")]
        close = [inr("a", "2026-01-01"), inr("b", "2026-01-10"), inr("c", "2026-01-31")]
        undated = [inr("a"), inr("b"), inr("c")]
        self.assertEqual(karma.refund_karma(spread)[0], 76)
        self.assertEqual(karma.refund_karma(close)[0], 61)
        self.assertEqual(karma.refund_karma(undated)[0], 76)

    def test_duplicate_recall_results_are_not_double_counted(self):
        once = karma.compute_karma({"account_id": "X", "refunds": [inr("a", "2026-01-01")]})
        twice = karma.compute_karma({"account_id": "X",
                                     "refunds": [inr("a", "2026-01-01"), inr("a", "2026-01-01")]})
        self.assertEqual(once.score, twice.score)

    def test_relation_names_and_split_links_are_merged(self):
        bad = [inr(f"n{i}", f"2026-01-0{i}", "CONFIRMED_ABUSE") for i in range(1, 5)]
        split = karma.compute_karma({"account_id": "X", "linked_accounts": [
            {"account_id": "Y", "shared": ["SHARES_ADDRESS"], "refunds": bad},
            {"account_id": "Y", "shared": "shares_payment", "refunds": bad}]})
        joined = karma.compute_karma({"account_id": "X", "linked_accounts": [
            {"account_id": "Y", "shared": ["address", "payment"], "refunds": bad}]})
        self.assertEqual(split.to_dict(), joined.to_dict())
        self.assertEqual(split.score, 65)

    def test_linkage_penalty_is_capped(self):
        bad = [inr(f"n{i}", f"2026-01-0{i}", "CONFIRMED_ABUSE") for i in range(1, 5)]
        links = [{"account_id": f"Y{i}", "shared": ["address", "ip", "payment"], "refunds": bad}
                 for i in range(3)]
        result = karma.compute_karma({"account_id": "X", "linked_accounts": links})
        self.assertEqual(result.score, 100 - karma.LINK_PENALTY_CAP)

    def test_score_never_goes_below_zero(self):
        many = [inr(f"r{i}", outcome="CONFIRMED_ABUSE") for i in range(20)]
        self.assertEqual(karma.compute_karma({"account_id": "X", "refunds": many}).score, 0)

    def test_contract_violations_fail_loudly(self):
        with self.assertRaises(ValueError):
            karma.compute_karma({"account_id": "X", "linked_accounts": [
                {"account_id": "Y", "shared": ["phone"]}]})
        with self.assertRaises(ValueError):
            karma.compute_karma({"account_id": "X", "refunds": [{"reason": "damaged"}]})
        with self.assertRaises(ValueError):
            karma.compute_karma({"account_id": "X", "refunds": [
                {"refund_id": "a", "reason": "damaged", "timestamp": "Nov 3"}]})


class EnforceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "actions.db"

    def tearDown(self):
        self.tmp.cleanup()

    def result(self, score, pending=("O999",)):
        return karma.KarmaResult("A999", score, score, karma.band_for(score), (), tuple(pending))

    def test_hold_then_release(self):
        held = karma.enforce(self.result(40), self.db)
        self.assertEqual((held.kind, held.order_ids), ("hold", ("O999",)))
        self.assertEqual([o["order_id"] for o in karma.list_held_orders(self.db)], ["O999"])
        self.assertEqual([a["account_id"] for a in karma.list_flagged_accounts(self.db)], ["A999"])

        released = karma.enforce(self.result(90), self.db)
        self.assertEqual((released.kind, released.order_ids), ("release", ("O999",)))
        self.assertEqual(karma.list_held_orders(self.db), [])
        self.assertEqual(karma.list_flagged_accounts(self.db), [])
        self.assertEqual(len(karma.list_held_orders(self.db, include_released=True)), 1)

    def test_enforce_is_idempotent(self):
        karma.enforce(self.result(40), self.db)
        karma.enforce(self.result(40), self.db)
        self.assertEqual(len(karma.list_held_orders(self.db, include_released=True)), 1)
        self.assertEqual(karma.enforce(self.result(90), self.db).kind, "release")
        self.assertEqual(karma.enforce(self.result(90), self.db).kind, "none")

    def test_healthy_account_is_left_alone(self):
        self.assertEqual(karma.enforce(self.result(85), self.db).kind, "none")
        self.assertEqual(karma.list_held_orders(self.db), [])


class PathCheckTest(unittest.TestCase):
    """Paths from the command line or the environment (Snyk Code: path traversal)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # The root of the home folder's drive: not inside the project, home or temp.
        self.outside = Path(Path.home().anchor) / "karma-outside-test"

    def tearDown(self):
        self.tmp.cleanup()

    def test_accepts_db_in_temp_and_project(self):
        self.assertEqual(karma.checked_path(self.dir / "sub" / "a.db", ".db"),
                         (self.dir / "sub" / "a.db").resolve())
        in_project = karma.PROJECT_DIR / "state" / "x.db"
        self.assertEqual(karma.checked_path(in_project, ".db"), in_project)

    def test_refuses_wrong_suffix(self):
        with self.assertRaisesRegex(ValueError, "expected a .db file"):
            karma.checked_path(self.dir / "notes.txt", ".db")

    def test_refuses_path_outside_allowed_folders(self):
        with self.assertRaisesRegex(ValueError, "must be inside"):
            karma.checked_path(self.outside / "actions.db", ".db")

    def test_dot_dot_cannot_climb_out(self):
        climb = self.dir.joinpath(*[".."] * 40, "karma-outside-test", "a.db")
        with self.assertRaisesRegex(ValueError, "must be inside"):
            karma.checked_path(climb, ".db")

    def test_enforce_refuses_env_path_outside(self):
        result = karma.KarmaResult("A999", 40, 40, "hold", (), ("O999",))
        with mock.patch.dict(os.environ, {"KARMA_ACTIONS_DB": str(self.outside / "a.db")}):
            with self.assertRaisesRegex(ValueError, "must be inside"):
                karma.enforce(result)
        self.assertFalse(self.outside.exists())

    def test_cli_refuses_evidence_outside(self):
        with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
            karma.main([str(self.outside / "evidence.json")])
        self.assertEqual(cm.exception.code, 2)

    def test_cli_scores_and_enforces_with_paths_in_temp(self):
        evidence = self.dir / "evidence.json"
        evidence.write_text(json.dumps({"account_id": "X", "refunds": []}), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = karma.main([str(evidence), "--json", "--enforce", "--db", str(self.dir / "a.db")])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())[0]["score"], 100)
        self.assertTrue((self.dir / "a.db").exists())


if __name__ == "__main__":
    unittest.main()
