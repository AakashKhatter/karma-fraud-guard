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
    out[account] = [m.value for m in app.metric] + [len(app.button)]
app.selectbox[0].set_value("A008").run()
app.button[0].click().run()
assert not app.exception, app.exception
import karma
out["message"] = app.success[0].value
out["held"] = [o["order_id"] for o in karma.list_held_orders()]
print(json.dumps(out))
"""


class DashboardTest(unittest.TestCase):
    def test_scores_decisions_and_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "KARMA_COGNEE_DIR": f"{tmp}/cognee",
                   "COGNEE_LOGS_DIR": f"{tmp}/logs", "KARMA_ACTIONS_DB": f"{tmp}/actions.db"}
            done = subprocess.run([sys.executable, "-c", CHECK, str(ROOT)], env=env,
                                  capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        out = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(out["A008"], ["47 / 100", "HOLD", "O027", 1])
        self.assertEqual(out["A012"], ["100 / 100", "OK", "None", 0])
        self.assertEqual(out["held"], ["O027"])
        self.assertIn("O027", out["message"])


if __name__ == "__main__":
    unittest.main()
