from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import commandcode as client
import provider_account_usage as meter
import native_account_usage as usage


class CommandCodeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "config/commandcode.key"
        self.now = datetime(2027, 1, 15, 8, tzinfo=timezone.utc).timestamp()
        self.plan = dict(success=True, data=dict(status="active", planId="individual-goat",
                         currentPeriodEnd="2027-02-02T07:54:12Z"))
        window = dict(used=2, cap=14, exceeded=False, resetAt=(self.now + 3600) * 1000)
        self.data = dict(credits=dict(monthlyCredits=66.25, purchasedCredits=0),
                         windowLimits=dict(limited=True, exceeded=None, fiveHour=window, weekly=dict(window)))

    def test_ineligible_funding_still_refreshes(self):
        def policy(argv, timeout):
            items = json.loads(argv[argv.index("--observations-json") + 1])
            return {"schema": "switchback/usage-refresh-plan@1",
                    "collectors": [{"key": item["key"], "due": item["enabled"]} for item in items]}, None
        for credits in (None, 0, 50):
            row = dict(provider="commandcode", slot="goat", source="native/commandcode",
                       enabled=False, balances=[] if credits is None else [dict(kind="subscription", balance=credits)])
            groups = usage.refresh_groups({"accounts": [row], "coverage": []})
            with patch.object(usage, "query", policy):
                plan = usage.refresh_plan(groups, {}, "sb")
                self.assertTrue(plan["collectors"][0]["due"])
                self.assertFalse(row["enabled"])

    def test_billing(self):
        wins, _, balances = meter.parse_commandcode(self.plan, self.data, self.now, usage.window)
        self.assertEqual([w["state"] for w in wins], ["fresh", "fresh"])
        self.assertEqual([b["balance"] for b in balances], [0, 66.25])
        for field, value in [("status", "ended"), ("planId", "individual-go"), ("currentPeriodEnd", None)]:
            with patch.dict(self.plan["data"], {field: value}), self.assertRaises(meter.UsageError):
                meter.parse_commandcode(self.plan, self.data, self.now, usage.window)
        for field in ["monthlyCredits", "purchasedCredits"]:
            for value in [None, False, -1, "NaN"]:
                with patch.dict(self.data["credits"], {field: value}), self.assertRaises(meter.UsageError):
                    meter.parse_commandcode(self.plan, self.data, self.now, usage.window)

    def test_before_launch(self):
        account = {"provider": "commandcode", "region": "global", "_token": "fixture"}
        def fetch(host, path, token, timeout):
            self.assertEqual(host, "api.commandcode.ai")
            return self.plan if path == "/alpha/billing/subscriptions" else self.data
        def collect(*args):
            return meter.collect(*args, transport=fetch)
        with patch.object(client, "collect", collect), patch.object(client.time, "time", return_value=self.now):
            client.require_room(account)
            for obj, values in [(self.data["credits"], {"purchasedCredits": 1}),
                                (self.data["credits"], {"monthlyCredits": 0}),
                                (self.data["windowLimits"], {"exceeded": "weekly"}),
                                (self.data["windowLimits"]["weekly"], {"exceeded": True}),
                                (self.data["windowLimits"]["fiveHour"], {"used": 14}),
                                (self.data["windowLimits"]["fiveHour"], {"resetAt": self.now})]:
                with patch.dict(obj, values), self.assertRaises(meter.UsageError):
                    client.require_room(account)

    def test_only_key_owner(self):
        self.assertIsNone(meter.commandcode_account(self.root))
        client.save(self.path, "fixture-value")
        self.assertEqual(meter.commandcode_account(self.root)["_token"], "fixture-value")
        self.path.chmod(0o644)
        self.assertEqual(meter.commandcode_account(self.root)["_error"], "credential_unavailable")
        config = client.opencode_config(self.root, client.FLASH, "high")
        self.assertNotIn("fixture-value", json.dumps(config))
        self.assertEqual(config["small_model"], config["model"])
        self.assertEqual(config["enabled_providers"], ["commandcode-goat"])

    def test_separate_harness_effort(self):
        client.save(self.path, "fixture-value")
        with patch.object(client, "require_room"), patch("builtins.print"):
            client.connect(self.root, ["--agent", "codex", "--effort", "medium"])
            client.connect(self.root, ["--agent", "claude", "--effort", "low"])
        lane = self.root / "config/lanes/commandcode.env"
        self.assertNotIn("fixture-value", lane.read_text())
        presets = client.defaults(lane)
        self.assertEqual(presets["codex"], [client.FLASH, "medium"])
        self.assertEqual(presets["opencode"], [client.FLASH, "high"])
        self.assertEqual(presets["claude"], [client.FLASH, "low"])


if __name__ == "__main__":
    unittest.main()
