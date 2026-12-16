"""Runs the dashboard against a real Cognee store in a temporary folder."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# In a child process: the store and Cognee's settings are per process.
CHECK = """
import json, sys
sys.path.insert(0, sys.argv[1])
import cognee_client as c
for load, name in ((c.remember_accounts, "accounts_orders"), (c.remember_refunds, "refunds_tickets")):
    load(json.load(open(f"{sys.argv[1]}/data/{name}.json")))
from streamlit.testing.v1 import AppTest
app = AppTest.from_file(f"{sys.argv[1]}/ui/app.py", default_timeout=60).run()
out = {}
for account in ("A008", "A012"):
    app.selectbox[0].set_value(account).run()
    assert not app.exception and not app.error, (app.exception, app.error)
    out[account] = [m.value for m in app.metric] + [sum("Hold" in b.label for b in app.button)]
app.selectbox[0].set_value("A008").run()
next(b for b in app.button if "Hold" in b.label).click().run()
assert not app.exception, app.exception
import karma
out["message"] = app.success[0].value
out["held"] = [o["order_id"] for o in karma.list_held_orders()]
app.selectbox[0].set_value("A009").run()
out["before"] = app.metric[0].value
next(b for b in app.button if "Simulate" in b.label).click().run()
assert not app.exception, app.exception
out["after"] = [app.metric[0].value, app.metric[1].value, app.info[0].value]
out["graph_updated"] = any("R901" in e.proto.spec for e in app.main if e.type == "graphviz_chart")
print(json.dumps(out))
"""
# Starts the dashboard on whatever store KARMA_COGNEE_DIR points at, loading nothing first.
AUTOLOAD = """
import json, sys
from streamlit.testing.v1 import AppTest
app = AppTest.from_file(f"{sys.argv[1]}/ui/app.py", default_timeout=300).run()
assert not app.exception and not app.error, (app.exception, app.error)
info = [i.value for i in app.info]
app.selectbox[0].set_value("A008").run()
assert not app.exception and not app.error, (app.exception, app.error)
print(json.dumps({"info": info, "A008": [m.value for m in app.metric][:2]}))
"""
RESTART = """
import json, sys
sys.path.insert(0, sys.argv[1])
import cognee_client, karma
e = cognee_client.recall("A009")
print(json.dumps([[r["refund_id"] for r in e["refunds"]], [r["outcome"] for r in e["refunds"]], karma.compute_karma(e).score]))
"""


class DashboardTest(unittest.TestCase):
    def test_scores_decisions_and_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "KARMA_COGNEE_DIR": f"{tmp}/cognee",
                   "COGNEE_LOGS_DIR": f"{tmp}/logs", "KARMA_ACTIONS_DB": f"{tmp}/actions.db"}
            done = subprocess.run([sys.executable, "-c", CHECK, str(ROOT)], env=env,
                                  capture_output=True, text=True, timeout=180)
            again = subprocess.run([sys.executable, "-c", RESTART, str(ROOT)], env=env,
                                   capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.assertEqual(again.returncode, 0, again.stderr[-3000:])
        out = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(out["A008"], ["47 / 100", "HOLD", "O027", 1])
        self.assertEqual(out["A012"], ["98 / 100", "OK", "None", 0])
        self.assertEqual(out["held"], ["O027"])
        self.assertIn("O027", out["message"])
        print(out["before"], out["after"], again.stdout.strip().splitlines()[-1])
        self.assertEqual(out["before"], "65 / 100")
        self.assertEqual(out["after"][:2], ["57 / 100", "HOLD"])
        self.assertTrue(out["graph_updated"])
        self.assertEqual(json.loads(again.stdout.strip().splitlines()[-1]), [["R901"], ["PENDING"], 57])

    def test_empty_memory_is_loaded_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "KARMA_COGNEE_DIR": f"{tmp}/cognee",
                   "COGNEE_LOGS_DIR": f"{tmp}/logs", "KARMA_ACTIONS_DB": f"{tmp}/actions.db"}
            runs = [subprocess.run([sys.executable, "-c", AUTOLOAD, str(ROOT)], env=env,
                                   capture_output=True, text=True, timeout=400)
                    for _ in range(2)]  # the second run is a restart on the same store
        for run in runs:
            self.assertEqual(run.returncode, 0, run.stderr[-3000:])
        first, second = (json.loads(r.stdout.strip().splitlines()[-1]) for r in runs)
        self.assertEqual(len(first["info"]), 1)
        self.assertIn("memory was empty", first["info"][0])
        self.assertEqual(first["A008"], ["47 / 100", "HOLD"])
        self.assertEqual(second["info"], [])  # already in memory: nothing is loaded again
        self.assertEqual(second["A008"], ["47 / 100", "HOLD"])


if __name__ == "__main__":
    unittest.main()
