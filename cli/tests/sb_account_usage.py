#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLI))
import native_account_usage as usage
import native_claude_key_usage as key_usage

spec = importlib.util.spec_from_file_location("native_accounts", CLI / "native-accounts.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.cache = {"cachedUsageUtilization": {"fetchedAtMs": self.now * 1000,
            "accountUuid": "account-one", "utilization": {
                "five_hour": {"utilization": 20, "resets_at": usage.iso(self.now + 3600)},
                "seven_day": {"utilization": 100, "resets_at": usage.iso(self.now + 86400)},
                "seven_day_breakdown": {"rows": []}}}}

    def test_identity_mismatch_never_borrows_another_accounts_quota(self):
        self.assertEqual(usage.claude_windows(self.cache, "account-two", self.now), [])

    def test_resets_usage_and_countdown_remain_distinct_per_window(self):
        windows = usage.claude_windows(self.cache, "account-one", self.now)
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]["remaining_percent"], 80)
        self.assertEqual(windows[1]["remaining_percent"], 0)
        self.assertEqual(windows[0]["reset_in_seconds"], 3600)
        self.assertEqual(windows[1]["reset_in_seconds"], 86400)

    def test_stale_and_expired_windows_are_not_current_capacity(self):
        windows = usage.claude_windows(self.cache, "account-one", self.now + 4000)
        self.assertEqual(windows[0]["state"], "reset_passed")
        self.assertEqual(windows[1]["state"], "stale")
        self.assertIn("stale", usage.summary(windows))

    def test_missing_malformed_and_future_samples_do_not_become_zero_usage(self):
        for value in (None, True, "20", float('nan'), float('inf'), -1, 101):
            row = usage.window("primary", value, None, self.now, self.now)
            self.assertIsNone(row["remaining_percent"])
            self.assertEqual(row["state"], "unknown")
        row = usage.window("primary", 10, None, self.now + 3600, self.now)
        self.assertEqual(row["state"], "unknown")

    def test_codexbar_balance_placeholder_is_not_unlimited_capacity(self):
        payload = [{"provider": "fixture", "usage": {"updatedAt": usage.iso(self.now),
            "primary": {"usedPercent": 0, "resetDescription": "$12.34 balance"},
            "providerCost": {"used": 2, "limit": 14, "currencyCode": "USD", "token": "never-output"},
            "accessToken": "never-output"}}]
        rows = usage.codexbar_rows(payload, self.now)
        self.assertEqual(rows[0]["windows"], [])
        self.assertEqual(rows[0]["notes"], ["$12.34 balance"])
        self.assertNotIn("never-output", json.dumps(rows))

    def test_codexbar_keeps_each_token_account_separate(self):
        payload = [{"provider": "fixture", "account": name, "usage": {
            "updatedAt": usage.iso(self.now), "primary": {"usedPercent": percent,
            "windowMinutes": 300, "resetsAt": usage.iso(self.now + 3600)}}}
            for name, percent in (("first", 15), ("second", 90))]
        rows = usage.codexbar_rows(payload, self.now)
        self.assertEqual([r["slot"] for r in rows], ["first", "second"])
        self.assertEqual([r["windows"][0]["remaining_percent"] for r in rows], [85, 10])

    def test_refresh_failure_preserves_last_sample_without_freshening_it(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            state.mkdir()
            sampled = self.now - 3600
            previous = {"provider": "fixture", "slot": "one", "source": "codexbar/api",
                        "observed_at": usage.iso(sampled),
                        "windows": [usage.window("primary", 70, self.now + 3600, sampled, self.now, 300)]}
            native.write_json(state / "account-usage.json", {"schema": usage.SCHEMA, "accounts": [previous]})
            fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                safe_dir=native.safe_dir, lock=native.lock,
                valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)
            args = SimpleNamespace(provider="fixture", slot=None, timeout=30, refresh=True)
            def query(command, timeout):
                if command[1:3] == ["config", "providers"]:
                    return {"providers": [{"id": "fixture"}]}, None
                return None, "timeout"
            with patch.object(usage, "query", side_effect=query), patch.object(usage.time, "time", return_value=self.now), \
                    patch.object(usage.shutil, "which", return_value="/fixture/bin"), patch.object(Path, "home", return_value=root):
                result = usage.report(args, root, "fixture-sb", fs)
            row = result["accounts"][0]
            self.assertEqual(row["refresh_error"], "timeout")
            self.assertEqual(row["observed_at"], usage.iso(sampled))
            self.assertEqual(row["windows"][0]["state"], "stale")
            self.assertEqual(row["windows"][0]["remaining_percent"], 30)

    def test_default_codex_cache_does_not_follow_a_changed_login_or_home(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
            root = Path(tmp).resolve()
            home = root / ".codex"
            home.mkdir()
            auth = home / "auth.json"
            auth.write_text("synthetic login one")
            state = root / "state"
            state.mkdir()
            previous = {"provider": "codex", "slot": "default", "source": "native/codex",
                        "login_revision": usage.login_revision(home), "account_id": {"value": "one"},
                        "observed_at": usage.iso(self.now),
                        "windows": [usage.window("primary", 70, self.now + 3600, self.now, self.now, 300)]}
            native.write_json(state / "account-usage.json", {"schema": usage.SCHEMA, "accounts": [previous]})
            fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                                 safe_dir=native.safe_dir, lock=native.lock,
                                 valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)
            args = SimpleNamespace(provider="codex", slot="default", timeout=30, refresh=False)
            with patch.object(usage, "query", return_value=({"providers": []}, None)), \
                 patch.object(Path, "home", return_value=root), \
                 patch.dict(usage.os.environ, {"CODEX_HOME": str(home)}):
                unchanged = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                self.assertEqual(unchanged["windows"][0]["used_percent"], 70)
                auth.write_text("different synthetic login")
                changed = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                self.assertEqual(changed["windows"], [])
                self.assertNotIn("account_id", changed)
                other = root / "other-codex"
                other.mkdir()
                (other / "auth.json").write_text("synthetic login one")
                with patch.dict(usage.os.environ, {"CODEX_HOME": str(other)}):
                    changed = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                    self.assertEqual(changed["windows"], [])

    def test_codex_history_uses_latest_per_account_window_and_ignores_future(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
            path = Path(tmp) / "history.jsonl"
            rows = [{"provider": "codex", "accountKey": account, "windowKind": "primary",
                     "sampledAt": usage.iso(at), "usedPercent": percent, "windowMinutes": 300}
                    for account, at, percent in (("one", self.now - 60, 20), ("one", self.now, 30),
                                                 ("one", self.now + 3600, 90), ("two", self.now, 75))]
            path.write_text(''.join(json.dumps(x) + '\n' for x in rows))
            result = usage.history_rows(path, self.now)
            self.assertEqual([(r["slot"], r["windows"][0]["used_percent"]) for r in result],
                             [("one", 30), ("two", 75)])

    def test_malformed_collector_metadata_is_not_a_traceback(self):
        self.assertEqual(usage.account_rows({"accounts": None}), [])
        self.assertEqual(usage.account_rows({"accounts": [None, "invalid", {"id": "ok"}]}), [{"id": "ok"}])
        self.assertFalse(usage.number(10 ** 1000))

    def test_codex_login_change_during_refresh_discards_usage(self):
        import native_codex_account as codex
        with patch.object(codex, "App") as app_type:
            app = app_type.return_value
            app.call.side_effect = [{},
                {"account": {"type": "chatgpt"}, "workspaceRouting": {"chatgptAccountId": "one"}},
                {"rateLimits": {"primary": {"usedPercent": 20}}, "ordinaryUsageAllowed": True},
                {"account": {"type": "chatgpt"}, "workspaceRouting": {"chatgptAccountId": "two"}}]
            with self.assertRaisesRegex(usage.Refusal, "account changed"):
                codex.inspect_account(Path("/fixture"), {}, "fixture-codex")
            app.close.assert_called_once()

    def test_enrolled_default_claude_reads_its_native_metadata_home(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
            root = Path(tmp).resolve()
            (root / ".claude").mkdir()
            slot = root / "config/native-account-slots/claude/personal"
            slot.mkdir(parents=True)
            native.write_json(slot / "slot.json", {"provider": "claude", "slot": "personal",
                "native_home": {"kind": "existing_default"},
                "identity": {"account_uuid": "account-one", "organization_uuid": "organization-one"}})
            native.write_json(root / ".claude.json", {**self.cache, "oauthAccount": {
                "accountUuid": "account-one", "organizationUuid": "organization-one"}})
            fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                                 safe_dir=native.safe_dir, lock=native.lock,
                                 valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)
            args = SimpleNamespace(provider="claude", slot="personal", timeout=30, refresh=True)
            with patch.object(usage, "query", return_value=({"providers": []}, None)), \
                 patch.object(Path, "home", return_value=root):
                row = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                self.assertEqual(row["slot"], "personal")
                self.assertEqual(row["windows"][0]["used_percent"], 20)
                self.assertNotIn("refresh_error", row)

    def test_rejected_login_and_unsuccessful_refresh_are_visible_with_saved_usage(self):
        for rejected, login in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(rejected=rejected, login=login), tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
                root = Path(tmp).resolve()
                slot = root / "config/native-account-slots/claude/one"
                slot.mkdir(parents=True)
                meta = {"provider": "claude", "slot": "one", "enabled": True,
                        "identity": {"account_uuid": "account-one", "organization_uuid": "org"}}
                if rejected:
                    meta["cooldown"] = {"reason": "authentication_failed", "reset": None}
                native.write_json(slot / "slot.json", meta)
                home = root / "config/claude/one"
                home.mkdir(parents=True)
                native.write_json(home / ".claude.json", {**self.cache, "oauthAccount": {
                    "accountUuid": "account-one", "organizationUuid": "org"}})
                fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                    safe_dir=native.safe_dir, lock=native.lock,
                    valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)
                args = SimpleNamespace(provider="claude", slot="one", timeout=30, refresh=True)
                def query(command, timeout):
                    return ({"quota_error": "refresh_failed_or_invalid_cache"}, None) if command[1] == "account" else ({"providers": []}, None)
                other = {"provider": "codex", "slot": "other", "windows": [], "observed_at": None}
                fs.safe_dir(root / "state", create=True)
                native.write_json(root / "state/account-usage.json", {"schema": usage.SCHEMA, "accounts": [other]})
                with patch.object(usage, "query", side_effect=query) as probe, patch.object(Path, "home", return_value=root), \
                     patch.object(usage.time, "time", return_value=self.now):
                    if login:
                        result = usage.publish_claude_login(root, "fixture-sb", fs, "one",
                            {"quota_error": "refresh_failed_or_invalid_cache"})
                        self.assertFalse(any(call.args[0][1] == "account" for call in probe.call_args_list))
                    else:
                        result = usage.report(args, root, "fixture-sb", fs)
                    row = result["accounts"][0]
                saved = native.read_json(root / "state/account-usage.json")
                self.assertIn(other, saved["accounts"])
                self.assertIn(row, saved["accounts"])
                self.assertEqual(row["relogin_required"], rejected)
                self.assertEqual(row["refresh_error"], "authentication_required" if rejected else "native_usage_unavailable")
                self.assertEqual(row["observed_at"], usage.iso(self.now))

    def test_saved_claude_usage_comes_from_published_snapshot(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-fixture-") as tmp:
            root = Path(tmp).resolve()
            slot = root / "config/native-account-slots/claude/one"
            slot.mkdir(parents=True)
            identity = {"account_uuid": "account-one", "organization_uuid": "org"}
            native.write_json(slot / "slot.json", {"provider": "claude", "slot": "one",
                "enabled": True, "identity": identity})
            home = root / "config/claude/one"
            home.mkdir(parents=True)
            native.write_json(home / ".claude.json", {**self.cache, "oauthAccount": {
                "accountUuid": "account-one", "organizationUuid": "org"}})
            (root / "state").mkdir()
            previous = {"provider": "claude", "slot": "one", "source": "native/claude",
                "account_id": identity, "observed_at": usage.iso(self.now - 60),
                "windows": [usage.window("five_hour", 70, self.now + 3600, self.now - 60, self.now, 300)]}
            cache_path = root / "state/account-usage.json"
            native.write_json(cache_path, {"schema": usage.SCHEMA, "accounts": [previous]})
            before = cache_path.read_bytes()
            fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                safe_dir=native.safe_dir, lock=native.lock,
                valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)
            args = SimpleNamespace(provider="claude", slot="one", timeout=30, refresh=False)
            with patch.object(usage, "query", return_value=({"providers": []}, None)), \
                 patch.object(Path, "home", return_value=root), \
                 patch.object(usage.time, "time", return_value=self.now):
                row = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                self.assertEqual(row["windows"][0]["used_percent"], 70)
                self.assertEqual(row["observed_at"], usage.iso(self.now - 60))
                self.assertEqual(cache_path.read_bytes(), before)
                native.write_json(home / ".claude.json", {**self.cache, "oauthAccount": {
                    "accountUuid": "different-account", "organizationUuid": "org"}})
                row = usage.report(args, root, "fixture-sb", fs)["accounts"][0]
                self.assertEqual(row["windows"], [])
                self.assertEqual(row["refresh_error"], "identity_mismatch")

    def test_scope_and_estimate_metadata_survive_window_aging(self):
        observed = usage.window("monthly_mcp", 100, self.now + 86400, self.now, self.now)
        observed.update(scope="tools", estimated=True, usage_kind="estimated", model="fixture-model")
        row = usage.age_rows([{"provider": "fixture", "slot": "one",
            "observed_at": usage.iso(self.now), "windows": [observed]}], self.now)[0]
        self.assertEqual(row["windows"][0]["scope"], "tools")
        self.assertEqual(row["windows"][0]["usage_kind"], "estimated")
        self.assertTrue(row["windows"][0]["estimated"])
        self.assertEqual(row["windows"][0]["model"], "fixture-model")

    def recorded(self, utilization):
        """A cachedUsageUtilization block in the shape Claude Code records, with synthetic values."""
        empty = {key: None for key in ("seven_day_oauth_apps", "seven_day_opus", "seven_day_sonnet",
                                       "seven_day_cowork", "pace", "indicator")}
        return {"cachedUsageUtilization": {"fetchedAtMs": self.now * 1000, "accountUuid": "account-one",
            "utilization": {**empty, "extra_usage": {"is_enabled": False, "utilization": None},
                            "seven_day_breakdown": {"rows": [{"key": "chat", "percent": 0}]}, **utilization}}}

    def limit(self, kind, percent, reset, model=None):
        scope = {"model": {"id": None, "display_name": model}, "surface": None} if model else None
        return {"kind": kind, "group": "session" if kind == "session" else "weekly", "percent": percent,
                "severity": "normal", "resets_at": usage.iso(self.now + reset), "scope": scope, "is_active": False}

    def test_model_scoped_weekly_limit_becomes_its_own_named_window(self):
        data = self.recorded({
            "five_hour": {"utilization": 20, "resets_at": usage.iso(self.now + 3600)},
            "seven_day": {"utilization": 59, "resets_at": usage.iso(self.now + 86400)},
            "limits": [self.limit("session", 20, 3600), self.limit("weekly_all", 59, 86400),
                       self.limit("weekly_scoped", 73, 86399, "Fable")],
            "weekly_scoped_shares": [{"limit_index": 2, "used_percent_of_weekly": 37}]})
        windows = usage.claude_windows(data, "account-one", self.now)
        self.assertEqual([w["name"] for w in windows], ["five_hour", "seven_day", "seven_day_fable"])
        fable = windows[2]
        self.assertEqual((fable["model"], fable["limit_kind"]), ("Fable", "weekly_scoped"))
        self.assertEqual((fable["used_percent"], fable["remaining_percent"]), (73, 27))
        self.assertEqual((fable["window_minutes"], fable["state"]), (10080, "fresh"))
        # Account-wide rows are not counted twice: the limits copies of 5-hour and weekly add nothing.
        self.assertEqual(sum(1 for w in windows if w["name"] == "seven_day"), 1)
        # Model and kind survive the aging pass that every published row goes through.
        row = usage.age_rows([{"provider": "claude", "slot": "one", "observed_at": usage.iso(self.now),
                               "windows": windows}], self.now)[0]
        self.assertEqual((row["windows"][2]["model"], row["windows"][2]["limit_kind"]), ("Fable", "weekly_scoped"))

    def test_used_up_model_limit_without_a_session_keeps_five_hour_unknown(self):
        data = self.recorded({"five_hour": None,
            "seven_day": {"utilization": 89, "resets_at": usage.iso(self.now + 86400)},
            "limits": [self.limit("weekly_all", 89, 86400), self.limit("weekly_scoped", 100, 86400, "Fable")]})
        windows = {w["name"]: w for w in usage.claude_windows(data, "account-one", self.now)}
        self.assertIsNone(windows["five_hour"]["used_percent"])
        self.assertEqual(windows["five_hour"]["state"], "unknown")
        self.assertEqual(windows["seven_day_fable"]["remaining_percent"], 0)

    def test_limits_fill_missing_named_windows_and_win_over_legacy_model_keys(self):
        data = self.recorded({"five_hour": None, "seven_day": None,
            "seven_day_opus": {"utilization": 10, "resets_at": usage.iso(self.now + 86400)},
            "limits": [self.limit("session", 30, 3600), self.limit("weekly_all", 40, 86400),
                       self.limit("weekly_scoped", 50, 86400, "Opus"),
                       self.limit("weekly_scoped", 60, 86400, "Claude Next 2.1"),
                       self.limit("weekly_scoped", 70, 86400, "")]})
        windows = {w["name"]: w for w in usage.claude_windows(data, "account-one", self.now)}
        self.assertEqual(set(windows), {"five_hour", "seven_day", "seven_day_opus", "seven_day_claude_next_2_1"})
        self.assertEqual((windows["five_hour"]["used_percent"], windows["seven_day"]["used_percent"]), (30, 40))
        self.assertEqual((windows["seven_day_opus"]["used_percent"], windows["seven_day_opus"]["model"]), (50, "Opus"))
        self.assertEqual(windows["seven_day_claude_next_2_1"]["model"], "Claude Next 2.1")

    def test_malformed_limits_never_invent_a_window(self):
        for limits in ("nope", [None, 3, {"kind": "weekly_scoped", "percent": 120,
                       "scope": {"model": {"display_name": "Fable"}}}]):
            data = self.recorded({"five_hour": {"utilization": 5, "resets_at": usage.iso(self.now + 60)},
                                  "seven_day": {"utilization": 6, "resets_at": usage.iso(self.now + 60)},
                                  "limits": limits})
            windows = usage.claude_windows(data, "account-one", self.now)
            extra = [w for w in windows if w["name"] not in ("five_hour", "seven_day")]
            self.assertTrue(all(w["used_percent"] is None and w["state"] == "unknown" for w in extra), extra)

    def test_family_without_a_usage_source_is_reported_once_and_never_scheduled(self):
        with tempfile.TemporaryDirectory(prefix="sb-usage-source-fixture-") as tmp:
            root = Path(tmp).resolve()
            (root / ".codexbar").mkdir()
            native.write_json(root / ".codexbar/config.json", {"providers": [
                {"id": "fixturebridge", "enabled": True}, {"id": "fixtureoff", "enabled": False}]})
            fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
                safe_dir=native.safe_dir, lock=native.lock, valid_name=lambda x: bool(native.NAME.fullmatch(x)))
            args = SimpleNamespace(provider="all", slot=None, timeout=30, refresh=True)
            bridged = []

            def query(command, timeout):
                if command[1:] == ["config", "providers"]:
                    return {"providers": [{"id": "gatewayonly"}, {"id": "fixtureoff"}, {"id": "fixturebridge"}]}, None
                self.assertEqual(command[0], "codexbar")
                bridged.append(command[command.index("--provider") + 1])
                return [{"provider": "fixturebridge", "usage": {"updatedAt": usage.iso(self.now),
                         "primary": {"usedPercent": 10, "windowMinutes": 300,
                                     "resetsAt": usage.iso(self.now + 300)}}}], None
            with patch.object(usage, "query", side_effect=query), patch.object(Path, "home", return_value=root), \
                 patch.object(usage.shutil, "which", return_value="/fixture/codexbar"), \
                 patch.object(usage.time, "time", return_value=self.now):
                result = usage.report(args, root, "fixture-sb", fs)
            self.assertEqual(bridged, ["fixturebridge"])
            coverage = {row["provider"]: row["reason"] for row in result["coverage"]}
            self.assertEqual(coverage, {"fixtureoff": usage.NO_COLLECTOR, "gatewayonly": usage.NO_COLLECTOR})
            self.assertEqual(set(usage.refresh_groups(result)), {"fixturebridge/*"})


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
log = os.environ["FAKE_KEY_LOG"]
with open(log, "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                        "home": os.environ.get("CLAUDE_CONFIG_DIR")}) + "\\n")
with open(os.environ["FAKE_KEY_REPLY"]) as f:
    sys.stdout.write(f.read())
sys.exit(int(os.environ.get("FAKE_KEY_RC", "0")))
"""


class KeyUsageTests(unittest.TestCase):
    """A seat whose sign-in reading failed reads its windows from one small call with its key."""
    KEY = "fixture-key-value-never-shown"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sb-key-usage-fixture-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.now = time.time()
        self.identity = {"account_uuid": "account-one", "organization_uuid": "org"}
        slot = self.root / "config/native-account-slots/claude/one"
        slot.mkdir(parents=True)
        native.write_json(slot / "slot.json", {"provider": "claude", "slot": "one", "enabled": True,
                                               "identity": self.identity})
        self.home = self.root / "config/claude/one"
        self.home.mkdir(parents=True)
        self.signin(age=86400)
        keys = self.root / "keys"
        keys.mkdir(mode=0o700)
        self.key = keys / "one.token"
        self.key.write_text(self.KEY + "\n")
        self.key.chmod(0o600)
        self.config = self.root / "elsewhere/claude-usage-keys.json"
        self.config.parent.mkdir()
        native.write_json(self.config, {"schema": key_usage.CONFIG_SCHEMA, "slots": {"one": str(self.key)}})
        fake = self.root / "fake-claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o700)
        self.log, self.reply = self.root / "calls.jsonl", self.root / "reply.txt"
        self.answer(self.event("allowed", 0.15, 0.07))
        env = {"SB_NATIVE_CLAUDE": str(fake), "FAKE_KEY_LOG": str(self.log), "FAKE_KEY_REPLY": str(self.reply),
               key_usage.CONFIG_ENV: str(self.config), "FAKE_KEY_RC": "0"}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fs = SimpleNamespace(read_json=native.read_json, write_json=native.write_json,
            safe_dir=native.safe_dir, lock=native.lock,
            valid_name=lambda x: isinstance(x, str) and native.NAME.fullmatch(x) is not None)

    def signin(self, age, fable=37, oauth=True):
        fetched = (self.now - age) * 1000
        data = {"cachedUsageUtilization": {"fetchedAtMs": fetched, "accountUuid": "account-one", "utilization": {
            "five_hour": {"utilization": 40, "resets_at": usage.iso(self.now + 3600)},
            "seven_day": {"utilization": 50, "resets_at": usage.iso(self.now + 86400)},
            "limits": [{"kind": "weekly_scoped", "percent": fable, "resets_at": usage.iso(self.now + 86400),
                        "scope": {"model": {"display_name": "Fable"}}}]}}}
        if oauth:
            data["oauthAccount"] = {"accountUuid": "account-one", "organizationUuid": "org"}
        native.write_json(self.home / ".claude.json", data)

    def event(self, status, five, week, kind="five_hour"):
        info = {"status": status, "resetsAt": int(self.now + 7200), "rateLimitType": kind,
                "unifiedWindows": {"five_hour": {"utilization": five, "resetsAt": int(self.now + 7200),
                                                 "status": "rejected" if status == "rejected" and kind == "five_hour" else "allowed"},
                                   "seven_day": {"utilization": week, "resetsAt": int(self.now + 500000),
                                                 "status": "allowed"},
                                   "seven_day_overage_included": {"utilization": 0, "resetsAt": int(self.now + 500000)}}}
        return [{"type": "system", "subtype": "init"}, {"type": "rate_limit_event", "rate_limit_info": info},
                {"type": "result", "subtype": "success" if status != "rejected" else "error", "is_error": status == "rejected"}]

    def answer(self, events):
        self.reply.write_text("".join(json.dumps(e) + "\n" for e in events))

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def report(self, refresh=True, account=None):
        account = account if account is not None else {"quota_error": "refresh_failed_or_invalid_cache"}
        def query(command, timeout):
            if command[1] == "account":
                return account, None
            return {"providers": []}, None
        args = SimpleNamespace(provider="claude", slot="one", timeout=30, refresh=refresh)
        with patch.object(usage, "query", side_effect=query), patch.object(Path, "home", return_value=self.root):
            return usage.report(args, self.root, "fixture-sb", self.fs)["accounts"][0]

    def default_profile(self, age=30, **changes):
        data = native.read_json(self.home / ".claude.json")
        data["cachedUsageUtilization"]["fetchedAtMs"] = (self.now - age) * 1000
        data["oauthAccount"].update(changes)
        native.write_json(self.root / ".claude.json", data)

    def test_matching_default_reports_the_scoped_week_without_a_key_call(self):
        self.default_profile()
        row = self.report()
        self.assertEqual(row["usage_profile"], "default")
        self.assertEqual(row["source"], "native/claude")
        self.assertEqual(self.calls(), [])
        self.assertNotIn("refresh_error", row)
        self.assertEqual(row["observed_at"], usage.iso(self.now - 30))
        self.assertEqual([w["remaining_percent"] for w in row["windows"]], [60, 50, 63])
        self.default_profile(organizationUuid="different")
        saved = self.report(refresh=False)
        self.assertEqual(saved["windows"], row["windows"])
        self.assertEqual(saved["usage_profile"], "default")
        self.assertEqual(self.calls(), [])

    def test_failed_signin_without_a_key_cannot_borrow_a_good_reading(self):
        self.default_profile()
        native.write_json(self.config, {"schema": key_usage.CONFIG_SCHEMA, "slots": {}})
        row = self.report()
        self.assertFalse(row["usage_key_configured"])
        self.assertNotIn("usage_profile", row)
        self.assertEqual(row["refresh_error"], "native_usage_unavailable")
        self.assertNotEqual(row["state"], "fresh")
        self.assertEqual(self.calls(), [])

    def test_cancelled_default_refresh_never_starts_a_key_call(self):
        def cancel(home, timeout, propagate_cancel):
            self.assertTrue(propagate_cancel)
            raise InterruptedError("quota refresh cancelled")
        self.fs.refresh_quota = cancel
        self.default_profile(86400)
        with self.assertRaisesRegex(usage.Refusal, "usage refresh cancelled"):
            self.report()
        self.assertEqual(self.calls(), [])

    def test_other_identity_or_wrong_cache_never_replaces_the_key(self):
        for change in ({"organizationUuid": "other"}, {"accountUuid": "other"}, {}):
            self.default_profile(**change)
            if not change:
                data = native.read_json(self.root / ".claude.json")
                data["cachedUsageUtilization"]["accountUuid"] = "other"
                native.write_json(self.root / ".claude.json", data)
            self.assertEqual(self.report()["source"], key_usage.SOURCE)
        self.assertEqual(len(self.calls()), 3)

    def test_default_refresh_rechecks_identity_and_observation(self):
        calls = []
        def refresh(home, timeout, propagate_cancel=False):
            calls.append(home)
            self.default_profile(1)
            return True
        self.fs.refresh_quota = refresh
        self.default_profile(86400)
        self.report(refresh=False)
        self.assertEqual(calls, [])
        self.assertEqual(self.report()["usage_profile"], "default")
        self.assertEqual(calls, [self.root / ".claude"])
        self.assertEqual(self.calls(), [])
        for update in (lambda: self.default_profile(1, organizationUuid="different"),
                       lambda: self.default_profile(86400)):
            self.default_profile(86400)
            self.fs.refresh_quota = lambda home, timeout, propagate_cancel=False: update() or True
            self.assertEqual(self.report()["source"], key_usage.SOURCE)

    def test_managed_usage_wins_and_a_broken_default_preserves_key_fallback(self):
        self.signin(age=10, fable=81)
        self.default_profile(1)
        data = native.read_json(self.root / ".claude.json")
        data["cachedUsageUtilization"]["utilization"]["limits"][0]["percent"] = 15
        native.write_json(self.root / ".claude.json", data)
        self.assertEqual(self.report(account={"quota_current": True})["windows"][2]["used_percent"], 81)
        (self.root / ".claude.json").write_text("broken")
        self.signin(age=86400)
        self.assertEqual(self.report()["source"], key_usage.SOURCE)

    def test_failed_signin_reads_windows_from_one_key_call(self):
        row = self.report()
        self.assertEqual((row["source"], row["state"]), (key_usage.SOURCE, "fresh"))
        self.assertNotIn("refresh_error", row)
        windows = {w["name"]: w for w in row["windows"]}
        self.assertEqual((windows["five_hour"]["used_percent"], windows["seven_day"]["used_percent"]), (15, 7))
        self.assertEqual(windows["five_hour"]["resets_at"], usage.iso(int(self.now + 7200)))
        self.assertEqual(windows["seven_day"]["resets_at"], usage.iso(int(self.now + 500000)))
        self.assertEqual((windows["five_hour"]["state"], windows["seven_day"]["state"]), ("fresh", "fresh"))
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["token"], self.KEY)
        self.assertNotEqual(calls[0]["home"], str(self.home))
        self.assertIn("haiku", calls[0]["argv"])
        self.assertFalse(Path(calls[0]["home"]).exists(), "the empty settings folder is removed")
        # Every reader between refreshes sees the published key reading, also after the sign-in is gone.
        self.signin(age=86400, oauth=False)
        saved = self.report(refresh=False)
        self.assertEqual((saved["source"], saved["state"]), (key_usage.SOURCE, "fresh"))
        self.assertEqual(saved["windows"][1]["used_percent"], 7)
        self.assertNotIn("refresh_error", saved)
        self.assertEqual(len(self.calls()), 1, "a read never calls")
        cache = (self.root / "state/account-usage.json").read_text()
        self.assertNotIn(self.KEY, cache)

    def test_working_signin_stays_first_and_never_spends_a_key_call(self):
        self.signin(age=5)
        row = self.report(account={"quota_current": True})
        self.assertEqual(row["source"], "native/claude")
        self.assertEqual(row["windows"][0]["used_percent"], 40)
        self.assertEqual(self.calls(), [])

    def test_model_window_the_key_cannot_see_is_unknown_never_old_or_zero(self):
        row = self.report()
        fable = next(w for w in row["windows"] if w["name"] == "seven_day_fable")
        self.assertEqual((fable["model"], fable["limit_kind"]), ("Fable", "weekly_scoped"))
        self.assertIsNone(fable["used_percent"])
        self.assertIsNone(fable["remaining_percent"])
        self.assertIsNone(fable["resets_at"])
        self.assertEqual(fable["state"], "unknown")

    def test_limit_reply_is_a_reading_of_no_room_until_the_reset(self):
        self.answer(self.event("rejected", 1.0, 0.4))
        os.environ["FAKE_KEY_RC"] = "1"
        row = self.report()
        self.assertEqual((row["source"], row["state"]), (key_usage.SOURCE, "fresh"))
        self.assertNotIn("refresh_error", row)
        five = row["windows"][0]
        self.assertEqual((five["used_percent"], five["remaining_percent"]), (100, 0))
        self.assertEqual(five["resets_at"], usage.iso(int(self.now + 7200)))
        self.assertEqual(row["windows"][1]["used_percent"], 40)
        # Even when the window's own figure lags, the rejection itself means no room.
        self.assertEqual(key_usage.parse("".join(json.dumps(e) + "\n" for e in self.event("rejected", 0.98, 0.4)))["five_hour"][0], 100)

    def test_failed_key_call_keeps_the_old_number_stale_with_an_error(self):
        self.answer([{"type": "result", "subtype": "error", "is_error": True}])
        row = self.report()
        self.assertEqual(row["source"], "native/claude")
        self.assertEqual(row["refresh_error"], "native_usage_unavailable")
        self.assertNotEqual(row["state"], "fresh")
        self.assertTrue(all(w["state"] != "fresh" for w in row["windows"]))

    def test_no_configured_key_or_unsafe_key_file_makes_no_call(self):
        self.key.chmod(0o644)
        row = self.report()
        self.assertEqual(self.calls(), [])
        self.assertEqual(row["source"], "native/claude")
        self.assertNotIn(self.KEY, json.dumps(row))
        self.key.chmod(0o600)
        native.write_json(self.config, {"schema": key_usage.CONFIG_SCHEMA, "slots": {"other": str(self.key)}})
        row = self.report()
        self.assertEqual(self.calls(), [])
        self.assertFalse(row["usage_key_configured"])

    def test_signed_out_seat_with_a_key_is_still_scheduled(self):
        observed = []
        def query(command, timeout):
            observed.extend(json.loads(command[command.index("--observations-json") + 1]))
            return {"schema": "switchback/usage-refresh-plan@1",
                    "collectors": [{"key": "claude/one", "due": False}]}, None
        row = {"provider": "claude", "slot": "one", "source": key_usage.SOURCE, "relogin_required": True,
               "usage_key_configured": True, "windows": [], "observed_at": None}
        with patch.object(usage, "query", side_effect=query):
            usage.refresh_plan({"claude/one": [row]}, {}, "fixture-sb")
            usage.refresh_plan({"claude/one": [{**row, "usage_key_configured": False}]}, {}, "fixture-sb")
        self.assertEqual([o["needs_login"] for o in observed], [False, True])


if __name__ == "__main__":
    unittest.main()
