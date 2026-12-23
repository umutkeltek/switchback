#!/usr/bin/env python3
"""Isolated native launch slots. Credentials remain owned by the vendor CLI."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import selectors
import signal
import time
import uuid
import sys
import tempfile

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
LIMIT = 1024 * 1024

from native_account_process import Refusal, supervise, admission_check, supervised_group
import native_account_catalog as catalog
import native_account_capture as capture
from native_account_login import start_login, poll_login, cancel_login

def safe_dir(path, create=False):
    path = Path(os.path.abspath(path))
    # Inspect every component; even a symlink to a seemingly safe location may
    # be swapped after validation. Never follow one as a slot directory.
    cur = Path(path.anchor)
    for part in path.parts[1:]:
        cur = cur / part
        try:
            st = cur.lstat()
        except FileNotFoundError:
            if not create:
                raise Refusal("missing directory: " + str(cur))
            cur.mkdir(mode=0o700)
            st = cur.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise Refusal("unsafe directory: " + str(cur))
        # System ancestors can be owned by root; owned state itself cannot.
        if st.st_uid not in (0, os.getuid()):
            raise Refusal("foreign-owned directory: " + str(cur))
        if st.st_uid == os.getuid() and st.st_mode & 0o022:
            raise Refusal("writable-by-others directory: " + str(cur))
    if path.stat().st_uid != os.getuid():
        raise Refusal("directory is not owned by current user: " + str(path))
    return path

def read_json(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or st.st_size > LIMIT:
            raise Refusal("unsafe metadata file")
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = -1
            return json.load(f)
    except (ValueError, UnicodeDecodeError) as e:
        raise Refusal("invalid metadata file") from e
    finally:
        if fd >= 0:
            os.close(fd)

def write_json(path, data):
    if path.exists() or path.is_symlink():
        read_json(path)
    fd, name = tempfile.mkstemp(prefix=".account-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)

@contextlib.contextmanager
def lock(path, *, coalesce=False):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise Refusal("unsafe lock file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            if coalesce:
                yield False
                return
            raise Refusal("slot is busy") from e
        yield True
    finally:
        os.close(fd)

def clean_env(provider, home):
    from native_account_env import build_env
    return build_env(provider, home, control=True, existing_default=catalog.default_home(provider, home))

def inference_env(home, capture_headers=None):
    from native_account_env import build_env
    return build_env("claude", home, existing_default=catalog.default_home("claude", home),
                     capture_headers=capture_headers)

def metadata_path(home):
    return Path.home() / ".claude.json" if catalog.default_home("claude", home) else home / ".claude.json"

def identity(home):
    data = read_json(metadata_path(home))
    obj = data.get("oauthAccount") if isinstance(data, dict) else None
    if not isinstance(obj, dict):
        raise Refusal("Claude identity unavailable; login may be incomplete")
    account, org = obj.get("accountUuid"), obj.get("organizationUuid")
    if not all(isinstance(x, str) and x and len(x) <= 256 for x in (account, org)):
        raise Refusal("Claude identity is incomplete")
    return {"account_uuid": account, "organization_uuid": org}


# Claude Code answers `/usage` from its own usage cache while that cache is younger than a
# minute, and then leaves the cache unchanged. A seat in active use keeps its cache that
# young, so a reading up to this much older than the refresh is the vendor's current answer.
VENDOR_USAGE_SNAPSHOT_MS = 60_000


def clears_cooldown(cooldown, reading, refresh_started_ms):
    """A reading may clear a cooldown only when it was written after the refresh started or after
    the cooldown was set. The vendor-cache allowance above counts an older reading as current for
    display and for setting a cooldown, but a reading taken before a rejection says nothing about it."""
    if not cooldown:
        return True
    fetched = reading["fetched_at_ms"]
    if fetched >= refresh_started_ms:
        return True
    set_at = cooldown.get("set_at_ms") if isinstance(cooldown, dict) else None
    return (isinstance(set_at, (int, float)) and not isinstance(set_at, bool)
            and math.isfinite(set_at) and fetched >= set_at)


def quota(home, account, require_complete=False):
    data = read_json(metadata_path(home))
    cached = data.get("cachedUsageUtilization") if isinstance(data, dict) else None
    if not isinstance(cached, dict) or cached.get("accountUuid") != account:
        return None
    fetched = cached.get("fetchedAtMs")
    usage = cached.get("utilization")
    now = time.time() * 1000
    if isinstance(fetched, bool) or not isinstance(fetched, (int, float)) or not math.isfinite(fetched) or not now - 600000 <= fetched <= now + 30000 or not isinstance(usage, dict):
        return None
    exhausted = False
    windows = 0
    resets = []
    for key in ("five_hour", "seven_day"):
        window = usage.get(key)
        if window is None:
            if require_complete:
                return None
            continue
        if not isinstance(window, dict):
            return None
        windows += 1
        val = window.get("utilization")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not 0 <= val <= 100:
            return None
        if val >= 100:
            exhausted = True
            reset = window.get("resets_at")
            if not isinstance(reset, str):
                return None
            try:
                from datetime import datetime
                parsed = datetime.fromisoformat(reset.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    return None
                timestamp = parsed.timestamp()
                if not math.isfinite(timestamp) or timestamp <= time.time():
                    return None
                resets.append(timestamp)
            except ValueError:
                return None
    if not windows:
        return None
    return {"exhausted": exhausted, "reset": max(resets) if resets else None, "fetched_at_ms": fetched}

def refresh_quota(home, timeout=45, propagate_cancel=False):
    env = clean_env("claude", home)
    binary = os.environ.get("SB_NATIVE_CLAUDE", "claude")
    cmd = [binary, "-p", "/usage", "--output-format", "json", "--tools", "",
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--setting-sources", "", "--no-session-persistence"]
    try:
        rc, _, _, cancelled, expired, _ = supervised_group(cmd, env, timeout, discard_output=True)
        if cancelled and propagate_cancel:
            raise InterruptedError("quota refresh cancelled")
        return rc == 0 and not cancelled and not expired
    except InterruptedError:
        raise
    except (OSError, Refusal):
        return False

def auth_status(home, timeout=15, propagate_cancel=False):
    env = clean_env("claude", home)
    binary = os.environ.get("SB_NATIVE_CLAUDE", "claude")
    try:
        rc, _, _, cancelled, expired, output = supervised_group([binary, "auth", "status", "--json"], env, timeout)
        if cancelled and propagate_cancel:
            raise InterruptedError("authentication check cancelled")
        if rc or cancelled or expired:
            return None
        status = json.loads(output)
        if (not isinstance(status, dict) or status.get("loggedIn") is not True
                or status.get("authMethod") not in ("claude.ai", "claudeai", "oauth")
                or status.get("configDirectory") != str(home)):
            return None
        return status
    except InterruptedError:
        raise
    except (OSError, ValueError, Refusal):
        return None

def verified_auth(home, binding, timeout=15, propagate_cancel=False):
    try:
        return auth_status(home, timeout, propagate_cancel) is not None and identity(home) == binding
    except InterruptedError:
        raise
    except (OSError, Refusal):
        return False

def transcript(home, session, cwd):
    projects = home / "projects"
    if not projects.exists() or projects.is_symlink():
        return None
    matches = []
    for root, dirs, files in os.walk(projects, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        if session + ".jsonl" not in files:
            continue
        path = Path(root) / (session + ".jsonl")
        if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
            continue
        # A filename is insufficient proof: the native record must name both
        # this exact session and working directory.
        try:
            with path.open("rb") as f:
                for _ in range(20):
                    line = f.readline(LIMIT + 1)
                    if not line or len(line) > LIMIT:
                        break
                    event = json.loads(line)
                    if isinstance(event, dict) and event.get("sessionId") == session and event.get("cwd") == cwd:
                        matches.append(path)
                        break
        except (OSError, ValueError):
            continue
    return str(matches[0].absolute()) if len(matches) == 1 else None


def read_owned_bytes(path):
    parent = safe_dir(Path(path).expanduser().absolute().parent.resolve(strict=True))
    target = parent / Path(path).name
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Refusal("settings source is unavailable or unsafe") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or st.st_size > LIMIT:
            raise Refusal("settings source is unsafe")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            body = stream.read(LIMIT + 1)
        if len(body) > LIMIT:
            raise Refusal("settings source exceeds limit")
        return body
    finally:
        if fd >= 0:
            os.close(fd)

def seed_instructions(source, home):
    body = read_owned_bytes(source)
    target = home / "CLAUDE.md"
    digest = hashlib.sha256(body).hexdigest()
    if target.exists() or target.is_symlink():
        if read_owned_bytes(target) != body:
            raise Refusal("existing profile instructions differ; not overwriting")
        return digest
    fd, temporary = tempfile.mkstemp(prefix=".instructions-", dir=home)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target, follow_symlinks=False)
    finally:
        os.unlink(temporary)
    return digest

def seed_settings(source, home):
    body = read_owned_bytes(source)
    try:
        settings = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        raise Refusal("settings source is not valid JSON") from e
    if not isinstance(settings, dict) or any(k in settings for k in
        ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "vertexAuthRefresh")):
        raise Refusal("settings source contains credential or provider overrides")
    env = settings.get("env", {})
    if not isinstance(env, dict):
        raise Refusal("settings env must be an object")
    from native_account_env import validate_settings_env
    validate_settings_env(env)
    blocked = ("ANTHROPIC_", "OPENAI_", "CLAUDE_CODE_OAUTH", "CLAUDE_CODE_USE_")
    if any(not isinstance(k, str) or k.upper().startswith(blocked) or
           k.upper() in ("CLAUDE_CONFIG_DIR", "CODEX_HOME") for k in env):
        raise Refusal("settings source contains credential or provider overrides")
    target = home / "settings.json"
    digest = hashlib.sha256(body).hexdigest()
    if target.exists() or target.is_symlink():
        if read_owned_bytes(target) != body:
            raise Refusal("existing profile settings differ; not overwriting")
        return digest
    fd, temporary = tempfile.mkstemp(prefix=".settings-", dir=home)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target, follow_symlinks=False)
    finally:
        os.unlink(temporary)
    return digest

def settings_digest(home):
    path = home / "settings.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Refusal("settings file unavailable for digest check") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or st.st_size > LIMIT:
            raise Refusal("unsafe settings file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            body = stream.read(LIMIT + 1)
        if len(body) > LIMIT:
            raise Refusal("settings file exceeds limit")
        return hashlib.sha256(body).hexdigest()
    finally:
        if fd >= 0:
            os.close(fd)

def mirror_default_setup(runtime, name, home, expected_digest=None):
    """Copy the default Claude profile's setup into one pool account before it is attested.

    The same step `sb claude --account` runs (native_account_mirror). It runs here,
    for the account the pool is about to use and before the settings checks,
    because the child launch below is told not to change attested settings. When
    the account's settings already have the contract's pinned digest it does not
    run: the pinned file may be a non-default one. A profile run skips it: its
    settings owner is the profile. SB_CLAUDE_MIRROR_DEFAULT=0 in the caller's
    environment turns it off. A refusal is reported and never stops the run; the
    settings checks decide. Returns True when it ran.
    """
    if os.environ.get("SB_CLAUDE_MIRROR_DEFAULT", "1") == "0":
        return False
    if expected_digest:
        try:
            if settings_digest(home) == expected_digest:
                return False
        except Refusal:
            pass
    import native_account_mirror
    if not native_account_mirror.launch_mirror(runtime, name, sys.stderr):
        print("warning: %s starts without the default Claude setup" % name, file=sys.stderr)
    return True

def run_pool(args, runtime, root):
    with contextlib.ExitStack() as session_locks:
        return _run_pool(args, runtime, root, session_locks)

def _run_pool(args, runtime, root, session_locks):
    if args.provider != "claude":
        raise Refusal("pool execution is currently supported only for Claude")
    names = args.pool.split(",") if args.pool else []
    if not names or len(set(names)) != len(names) or any(not NAME.fullmatch(n) or n.lower() == "default" for n in names):
        raise Refusal("--pool must name distinct non-default slots")
    if len(names) > 16:
        raise Refusal("pool exceeds 16 slots")
    if args.max_attempts is None:
        args.max_attempts = len(names)
    if not args.prompt or not 1 <= args.timeout <= 2700 or not 1 <= args.max_attempts <= len(names):
        raise Refusal("run requires --prompt, a bounded --timeout, and --max-attempts within the pool size")
    if (not args.permission_mode and not args.dangerously_skip_permissions) or (args.permission_mode and args.dangerously_skip_permissions):
        raise Refusal("run requires exactly one explicit permission posture")
    if args.max_budget_usd is not None and (not math.isfinite(args.max_budget_usd) or args.max_budget_usd <= 0):
        raise Refusal("max budget must be a positive finite amount")
    if args.session_id:
        try:
            if str(uuid.UUID(args.session_id)) != args.session_id.lower():
                raise ValueError()
        except ValueError as e:
            raise Refusal("session ID must be a UUID") from e
    if args.permission_mode and args.permission_mode not in ("default", "plan", "acceptEdits", "dontAsk", "bypassPermissions"):
        raise Refusal("unsupported permission mode")
    check_command = None
    if args.admission_check_command:
        try:
            check_command = json.loads(args.admission_check_command)
        except ValueError as e:
            raise Refusal("admission check command must be a JSON array") from e
        if (not isinstance(check_command, list) or not 1 <= len(check_command) <= 64
                or not all(isinstance(x, str) and x and len(x) <= 4096 for x in check_command)
                or not os.path.isabs(check_command[0])):
            raise Refusal("admission check command requires an absolute executable and string arguments")
    if args.expected_settings_sha256 and not re.fullmatch(r"[0-9a-f]{64}", args.expected_settings_sha256):
        raise Refusal("expected settings digest must be lowercase SHA-256")
    cwd = os.getcwd()
    from types import SimpleNamespace
    capture_fs = SimpleNamespace(safe_dir=safe_dir, read_json=read_json, read_owned_bytes=read_owned_bytes)
    capture_context = capture.prepare(runtime, "claude", capture_fs, required=args.require_capture)
    deadline = time.monotonic() + args.timeout
    session = args.session_id or str(uuid.uuid4())
    resume = None
    resume_home = None
    resume_session = None
    attempted = 0
    earliest = []
    sb = str(Path(__file__).absolute().parent / "sb")
    for name in names:
        if attempted >= args.max_attempts:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 124
        slot = safe_dir(root / name)
        try:
            with lock(slot / ".lock"):
                data = read_json(slot / "slot.json")
                if not isinstance(data, dict) or data.get("slot") != name or data.get("provider") != "claude" or not data.get("enabled") or not isinstance(data.get("identity"), dict):
                    continue
                catalog.check_revision(sb, args)
                catalog.check_account(args, name, data)
                home = safe_dir(catalog.account_home(runtime, "claude", name, data))
                admission_check(check_command, min(10, max(0.01, deadline - time.monotonic())))
                sync_digest = catalog.sync_settings(sb, args, name, data) if args.profile else None
                catalog.validate_claude_settings(home, cwd, read_owned_bytes, capture_required=args.require_capture)
                cooldown = data.get("cooldown")
                if cooldown:
                    if not isinstance(cooldown, dict) or cooldown.get("reason") not in ("rate_limit", "authentication_failed"):
                        continue
                    reason = cooldown["reason"]
                    reset = cooldown.get("reset")
                    if (reason == "rate_limit" and isinstance(reset, (int, float))
                            and not isinstance(reset, bool) and math.isfinite(reset) and reset > time.time()):
                        earliest.append(reset)
                        continue
                    # Refresh is native control traffic, but still requires the
                    # caller's fresh admission before it can contact the vendor.
                    admission_check(check_command, min(10, max(0.01, deadline - time.monotonic())))
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return 124
                    refresh_started_ms = int(time.time() * 1000)
                    try:
                        refreshed = refresh_quota(home, min(45, remaining), propagate_cancel=True)
                    except InterruptedError:
                        return 130
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return 124
                    current_quota = quota(home, data["identity"].get("account_uuid"), require_complete=True) if refreshed else None
                    if not current_quota or current_quota["fetched_at_ms"] < refresh_started_ms:
                        continue
                    try:
                        authenticated = verified_auth(home, data["identity"], min(15, remaining), propagate_cancel=True)
                    except InterruptedError:
                        return 130
                    if deadline - time.monotonic() <= 0:
                        return 124
                    if not authenticated:
                        continue
                    data["last_good_quota"] = current_quota
                    if current_quota["exhausted"]:
                        data["cooldown"] = {"reason": "rate_limit", "reset": current_quota["reset"],
                                            "set_at_ms": int(time.time() * 1000)}
                        write_json(slot / "slot.json", data)
                        if current_quota["reset"]:
                            earliest.append(current_quota["reset"])
                        continue
                    data.pop("cooldown", None)
                    write_json(slot / "slot.json", data)
                else:
                    current_quota = quota(home, data["identity"].get("account_uuid"))
                    if current_quota is None and getattr(args, "unknown_quota", "allow_attempt") == "refuse":
                        continue
                    if current_quota and current_quota["exhausted"]:
                        if current_quota["reset"]:
                            earliest.append(current_quota["reset"])
                        continue
                    try:
                        authenticated = verified_auth(home, data["identity"], min(15, remaining), propagate_cancel=True)
                    except InterruptedError:
                        return 130
                    if deadline - time.monotonic() <= 0:
                        return 124
                    if not authenticated:
                        continue
                if not args.profile and mirror_default_setup(runtime, name, home, args.expected_settings_sha256):
                    catalog.validate_claude_settings(home, cwd, read_owned_bytes, capture_required=args.require_capture)
                settings_attestation = catalog.check_settings(args, name, home)
                digest = sync_digest
                if args.expected_settings_sha256:
                    digest = settings_digest(home)
                    if digest != args.expected_settings_sha256:
                        raise Refusal("candidate settings digest differs from expected digest")
                session_locks.enter_context(lock(slot / (".session-" + session + ".lock")))
                if resume and transcript(resume_home, resume_session, cwd) != resume:
                    raise Refusal("continuation transcript changed or is unsafe")
                native_session = str(uuid.uuid4()) if resume else session
                attempted += 1
                flags = ["--print", "--verbose", "--output-format", "stream-json"]
                if args.model:
                    flags += ["--model", args.model]
                if args.permission_mode:
                    flags += ["--permission-mode", args.permission_mode]
                if args.dangerously_skip_permissions:
                    flags += ["--dangerously-skip-permissions"]
                if args.max_budget_usd is not None:
                    flags += ["--max-budget-usd", str(args.max_budget_usd)]
                if resume:
                    flags += ["--resume", resume, "--fork-session", "--session-id", native_session,
                              "Continue the previous task from the recorded transcript."]
                else:
                    flags += ["--session-id", session, args.prompt]
                attempt_id = str(uuid.uuid4())
                env = inference_env(home, {"x-switchback-account-attempt": attempt_id,
                                           "x-switchback-account-session": native_session,
                                           "x-switchback-account-slot": name} if capture_context.get("state") == "ready" else None)
                env = capture.configure_env(capture_context, env)
                env["SB_CLAUDE_PERMISSION_MODE"] = ""
                # The settings digest is attested above; the launcher must not copy the
                # default profile's setup over it between attestation and start.
                env["SB_CLAUDE_MIRROR_DEFAULT"] = "0"
                native_name = "default" if catalog.default_home("claude", home) else data.get("native_home", {}).get("label", name)
                cmd = [sb, "claude", "--mode", "remote", "--account", native_name] + flags
                if capture_context.get("state") == "ready":
                    # The owned entrypoint uses the selected profile environment directly.
                    # Avoid a second settings shell overriding the attested capture route.
                    cmd = [capture_context["entrypoint"], "--setting-sources", "user,project,local"] + flags
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return 124
                receipts = safe_dir(slot / "receipts", create=True)
                receipt_path = receipts / (attempt_id + ".json")
                receipt = {"schema": "switchback/native-account-attempt@1", "slot": name,
                           "attempt_id": attempt_id, "account_session_id": native_session,
                           "resumed_from_session_id": resume_session,
                           "profile": args.profile, "authority_revision": getattr(args, "authority_revision", None),
                           "profile_revision": getattr(args, "profile_revision", None), "settings_attestation": settings_attestation,
                           "provider": "claude", "session_id": session, "started_at": time.time(),
                           "settings_sha256": digest, "disposition": "running"}
                write_json(receipt_path, receipt)
                if digest and settings_digest(home) != digest:
                    receipt.update(disposition="settings_changed", finished_at=time.time())
                    write_json(receipt_path, receipt)
                    raise Refusal("candidate settings changed before launch")
                try:
                    catalog.check_revision(sb, args)
                    catalog.check_settings(args, name, home)
                    capture.recheck(capture_context, capture_fs)
                    admission_check(check_command, min(10, max(0.01, deadline - time.monotonic())))
                except Refusal:
                    receipt.update(disposition="admission_refused", finished_at=time.time())
                    write_json(receipt_path, receipt)
                    print(json.dumps({"account_attempt_receipt": str(receipt_path)}), file=sys.stderr)
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    receipt.update(disposition="timeout", finished_at=time.time())
                    write_json(receipt_path, receipt)
                    return 124
                data["last_session"] = {"id": native_session, "cwd": cwd, "state": "running"}
                write_json(slot / "slot.json", data)
                try:
                    rc, rejection, success, cancelled, timed_out = supervise(cmd, env, remaining, native_session)
                except BaseException:
                    data["last_session"]["state"] = "interrupted"
                    write_json(slot / "slot.json", data)
                    receipt.update(disposition="supervision_error", finished_at=time.time())
                    write_json(receipt_path, receipt)
                    raise
                receipt.update(disposition=("cancelled" if cancelled else "timeout" if timed_out
                                            else "succeeded" if success and rc == 0 and not rejection
                                            else rejection[0] if rejection else "failed"),
                               finished_at=time.time())
                capture.finish(receipt, capture_context, lambda value: write_json(receipt_path, value))
                write_json(receipt_path, receipt)
                print(json.dumps({"account_attempt_receipt": str(receipt_path)}), file=sys.stderr)
                path = transcript(home, native_session, cwd)
                transcript_home = home
                data["last_session"]["state"] = "finished" if success and rc == 0 else "interrupted"
                if path:
                    data["last_session"]["transcript"] = path
                if rejection:
                    kind, reset = rejection
                    data["cooldown"] = {"reason": kind, "reset": reset, "set_at_ms": int(time.time() * 1000)}
                    if reset:
                        earliest.append(reset)
                write_json(slot / "slot.json", data)
                if cancelled or timed_out:
                    print("account: interrupted; session metadata retained", file=sys.stderr)
                    return 130 if cancelled else 124
                if success and rc == 0 and not rejection:
                    return capture.capture_exit(receipt, args.require_capture)
                if not rejection:
                    return rc or 1
                if getattr(args, "continuation", "shared_transcript") == "same_account":
                    print("account: interrupted session remains bound to this account", file=sys.stderr)
                    return 75
                if args.max_budget_usd is not None:
                    print("account: continuation blocked; remaining budget is not proven", file=sys.stderr)
                    return 75
                if not path:
                    print("account: continuation blocked; exact transcript not proven", file=sys.stderr)
                    return 75
                resume_home = transcript_home
                resume_session = native_session
                resume = path
        except BlockingIOError:
            continue
        except Refusal as e:
            if str(e) == "slot is busy":
                continue
            raise
    print(json.dumps({"error": "all_unavailable", "earliest_reset": min(earliest) if earliest else None,
                      "resumable_transcript": resume}), file=sys.stderr)
    return 75

class QuietParser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal("invalid or unsupported arguments")

def main():
    argv = sys.argv[1:]
    native = None
    if "--" in argv:
        index = argv.index("--")
        native, argv = argv[index + 1:], argv[:index]
    parser = QuietParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("providers", "setup", "login", "status", "list", "enable", "disable", "run", "login-status", "login-cancel", "usage", "inspect"))
    parser.add_argument("--provider")
    parser.add_argument("--profile")
    parser.add_argument("--expected-profile-revision")
    parser.add_argument("--expected-pool-name")
    parser.add_argument("--expected-authority-revision")
    parser.add_argument("--expected-native-executable")
    parser.add_argument("--expected-native-sha256")
    parser.add_argument("--expected-account-settings-json")
    parser.add_argument("--pool-name")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--flow")
    parser.add_argument("--existing-default", action="store_true")
    parser.add_argument("--label")
    parser.add_argument("--plan")
    parser.add_argument("--organization")
    parser.add_argument("--require-capture", action="store_true")
    parser.add_argument("--slot")
    parser.add_argument("--settings-from")
    parser.add_argument("--instructions-from")
    parser.add_argument("--preset")
    parser.add_argument("--api-key-env")
    parser.add_argument("--base-url")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--view", choices=("text", "choices", "banner"), default="text")
    parser.add_argument("--preferred-account", default="default")
    parser.add_argument("--device-auth", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--refresh-if-due", action="store_true")
    parser.add_argument("--quota-refresh", action="store_true")
    parser.add_argument("--pool")
    parser.add_argument("--prompt")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--model")
    parser.add_argument("--permission-mode")
    parser.add_argument("--max-budget-usd", type=float)
    parser.add_argument("--session-id")
    parser.add_argument("--expected-settings-sha256")
    parser.add_argument("--admission-check-command")
    parser.add_argument("--approval-policy")
    parser.add_argument("--sandbox")
    parser.add_argument("--dangerously-skip-permissions", action="store_true")
    args = parser.parse_args(argv)
    if args.refresh_if_due and args.action != "usage":
        raise Refusal("--refresh-if-due is only available for limits")
    if args.expected_pool_name and not args.profile:
        raise Refusal("--expected-pool-name requires --profile")
    if native is not None:
        if args.action != "run" or args.prompt or args.model or args.permission_mode or args.session_id or args.dangerously_skip_permissions or args.max_budget_usd:
            raise Refusal("native arguments apply only to run and cannot be combined with run flags")
        vendor = QuietParser(prog="sb account run --", allow_abbrev=False)
        vendor.add_argument("--print", required=True, action="store_true")
        vendor.add_argument("--permission-mode")
        vendor.add_argument("--dangerously-skip-permissions", action="store_true")
        vendor.add_argument("--session-id")
        vendor.add_argument("--model")
        vendor.add_argument("--max-budget-usd", type=float)
        vendor.add_argument("prompt")
        passed = vendor.parse_args(native)
        args.prompt = passed.prompt
        args.permission_mode = passed.permission_mode
        args.dangerously_skip_permissions = passed.dangerously_skip_permissions
        args.session_id = passed.session_id
        args.model = passed.model
        args.max_budget_usd = passed.max_budget_usd
    sb = str(Path(__file__).absolute().parent / "sb")
    if args.action == "providers":
        def query(argv):
            p = subprocess.run([sb] + argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            if p.returncode or len(p.stdout) > LIMIT:
                raise Refusal("provider inventory unavailable")
            try:
                return json.loads(p.stdout)
            except ValueError as e:
                raise Refusal("provider inventory malformed") from e
        result = {"configured": query(["config", "providers"]), "presets": query(["provider", "presets", "--json"])}
        print(json.dumps(result) if args.json else json.dumps(result, indent=2))
        return 0
    runtime = os.environ.get("SWITCHBACK_RUNTIME_ROOT", "")
    if not runtime or not os.path.isabs(runtime):
        raise Refusal("an absolute owned runtime is required")
    runtime = os.path.realpath(runtime)
    if args.action in ("login-status", "login-cancel"):
        if not args.flow:
            raise Refusal("--flow is required")
        result = (poll_login if args.action == "login-status" else cancel_login)(runtime, args.flow)
        print(json.dumps(result) if args.json else json.dumps(result, indent=2))
        return 0
    if args.background and (args.action != "login" or args.device_auth):
        raise Refusal("background login supports browser OAuth; use foreground --device-auth for device codes")
    if args.existing_default and args.action != "setup":
        raise Refusal("--existing-default is only available for setup")
    if (args.label or args.plan or args.organization) and args.action != "setup":
        raise Refusal("declared metadata is only available during setup; use sb profile accounts update")
    for value in (args.label, args.plan, args.organization):
        if value is not None and (not value or len(value) > 256 or any(ord(c) < 32 for c in value)):
            raise Refusal("invalid account metadata")
    if args.profile or args.pool_name:
        if args.action != "run":
            raise Refusal("named profile/pool applies only to run")
        catalog.resolve(sb, args)
        catalog.resolve_pool(sb, args)
    if args.action == "inspect":
        from types import SimpleNamespace
        if args.provider != "claude" or not NAME.fullmatch(args.preferred_account):
            raise Refusal("inspect requires provider claude and a valid preferred account")
        if args.refresh or args.quota_refresh or args.background:
            raise Refusal("identity inspection is read-only")
        fs = SimpleNamespace(read_json=read_json, safe_dir=safe_dir,
                             valid_name=lambda v: isinstance(v, str) and NAME.fullmatch(v) is not None)
        result = catalog.claude_profile_inventory(runtime, fs, args.preferred_account, args.slot)
        if args.json:
            print(json.dumps(result))
        else:
            catalog.render_claude_profiles(result, args.view)
        return 0
    if args.action == "usage":
        from types import SimpleNamespace
        from native_account_usage import report, render
        fs = SimpleNamespace(read_json=read_json, write_json=write_json, safe_dir=safe_dir, lock=lock, clean_env=clean_env,
                             refresh_quota=refresh_quota, usage_snapshot_ms=VENDOR_USAGE_SNAPSHOT_MS,
                             valid_name=lambda v: isinstance(v, str) and NAME.fullmatch(v) is not None)
        result = report(args, os.path.realpath(runtime), sb, fs)
        # Operator-recorded prepaid credit: an estimate added after the cached observations, never saved in them.
        from credit_grants import attach as attach_credit_grants
        attach_credit_grants(result, os.path.realpath(runtime), args.provider, args.slot)
        if args.json and os.environ.get("SB_USAGE_COSTS") == "1":
            # Opt-in, own 2-second step; on timeout or error rows carry no cost.
            from native_account_cost import attach
            attach(result, os.path.realpath(runtime))
        if args.json:
            print(json.dumps(result))
        else:
            render(result)
        return 0
    if not args.provider:
        raise Refusal("--provider is required")
    if args.provider not in ("claude", "codex"):
        if args.action == "setup":
            if not NAME.fullmatch(args.provider) or not args.preset or not NAME.fullmatch(args.preset):
                raise Refusal("setup requires a safe provider ID and --preset")
            if not args.api_key_env or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.api_key_env):
                raise Refusal("setup requires an API key environment variable name in --api-key-env")
            command = [sb, "provider", "add", args.preset, "--id", args.provider, "--api-key-env", args.api_key_env]
            if args.base_url:
                command += ["--base-url", args.base_url]
            if args.model:
                command += ["--model", args.model]
            return subprocess.call(command)
        if args.action not in ("list", "status"):
            raise Refusal("provider login is unsupported; configure a key with 'sb provider add <preset> --api-key-env NAME' or 'sb vault'")
        result = subprocess.run([sb, "config", "providers"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode or len(result.stdout) > LIMIT:
            raise Refusal("configured provider inventory unavailable")
        try:
            matches = [x for x in json.loads(result.stdout)["providers"] if x.get("id") == args.provider]
        except (ValueError, KeyError, TypeError) as e:
            raise Refusal("configured provider inventory malformed") from e
        if not matches:
            raise Refusal("provider is not configured")
        out = {"provider": matches[0], "capabilities": {"native_login": False, "gateway_rotation": True, "native_quota": False}}
        print(json.dumps(out) if args.json else json.dumps(out, indent=2))
        return 0
    if args.action not in ("list", "run") and (not args.slot or not NAME.fullmatch(args.slot) or args.slot.lower() == "default"):
        raise Refusal("a safe non-default --slot is required")
    if (args.settings_from or args.instructions_from) and (args.action != "setup" or args.provider != "claude"):
        raise Refusal("settings and instructions seeding is only available for Claude setup")
    if args.action == "login" and not 1 <= args.timeout <= 2700:
        raise Refusal("login timeout must be between 1 and 2700 seconds")
    if args.device_auth and (args.action != "login" or args.provider != "codex"):
        raise Refusal("--device-auth is only available for Codex login")
    if args.quota_refresh and (args.action != "status" or args.provider not in ("claude", "codex")):
        raise Refusal("--quota-refresh is only available for native account status")
    runtime = os.environ.get("SWITCHBACK_RUNTIME_ROOT", "")
    if not runtime or not os.path.isabs(runtime):
        raise Refusal("an absolute owned runtime is required")
    runtime = os.path.realpath(runtime)
    root = safe_dir(Path(runtime) / "config" / "native-account-slots", create=args.action == "setup")
    provider_dir = safe_dir(root / args.provider, create=args.action == "setup")
    if args.action == "run":
        catalog.resolve_legacy(sb, args, runtime)
        catalog.validate_expectations(args)
        if args.provider == "codex":
            from types import SimpleNamespace
            from native_codex_account import run as run_codex_pool
            fs = SimpleNamespace(safe_dir=safe_dir, lock=lock, read_json=read_json,
                                 write_json=write_json, clean_env=clean_env, read_owned_bytes=read_owned_bytes,
                                 valid_name=lambda value: NAME.fullmatch(value) is not None)
            return run_codex_pool(args, runtime, provider_dir, fs)
        return run_pool(args, runtime, provider_dir)
    if args.action == "list":
        rows = []
        for child in sorted(provider_dir.iterdir()):
            if not NAME.fullmatch(child.name):
                continue
            safe_dir(child)
            data = read_json(child / "slot.json")
            if data:
                rows.append(data)
        result = {"provider": args.provider, "slots": rows, "quota": "unknown",
                  "capabilities": {"setup": True, "login": True, "status_refresh": True,
                                   "pool_run": True, "quota": True, "continuation": "experimental" if args.provider == "codex" else True}}
        print(json.dumps(result) if args.json else json.dumps(result, indent=2))
        return 0
    slot = safe_dir(provider_dir / args.slot, create=args.action == "setup")
    profile_root = Path(runtime) / "config" / args.provider
    safe_dir(profile_root, create=args.action == "setup")
    existing_data = read_json(slot / "slot.json")
    if args.existing_default and existing_data and existing_data.get("native_home") != {"kind": "existing_default"}:
        raise Refusal("existing managed slot cannot be rebound to default")
    home_binding = {"native_home": {"kind": "existing_default"}} if args.existing_default else (existing_data or {})
    home = catalog.account_home(runtime, args.provider, args.slot, home_binding)
    if args.action == "setup" and not args.existing_default and home.exists():
        safe_dir(home)
        # Explicit skeletal profiles may contain settings, never an existing auth store.
        for directory, dirs, files in os.walk(home, followlinks=False):
            for name in dirs + files:
                path = Path(directory) / name
                if path.is_symlink() or path.lstat().st_uid != os.getuid():
                    raise Refusal("unsafe existing profile")
                if name in (".claude.json", ".credentials.json", "auth.json"):
                    # An existing managed slot is idempotent; any other auth is not adopted.
                    if read_json(slot / "slot.json") is None:
                        raise Refusal("existing native credentials cannot be adopted")
    home = safe_dir(home, create=args.action == "setup" and not args.existing_default)
    if args.existing_default and (args.settings_from or args.instructions_from):
        raise Refusal("default enrollment preserves existing settings and instructions")
    if args.background:
        command = [sys.executable, "-B", str(Path(__file__).absolute()), "login",
                   "--provider", args.provider, "--slot", args.slot, "--timeout", str(args.timeout), "--json"]
        result = start_login(runtime, args.provider, args.slot, command, timeout=args.timeout)
        print(json.dumps(result) if args.json else json.dumps(result, indent=2))
        return 0
    path = slot / "slot.json"
    with lock(slot / ".lock"):
        data = read_json(path)
        if args.action == "setup":
            settings_sha = seed_settings(args.settings_from, home) if args.settings_from else None
            instructions_sha = seed_instructions(args.instructions_from, home) if args.instructions_from else None
            if data is not None:
                if data.get("slot") != args.slot or data.get("provider") != args.provider:
                    raise Refusal("slot metadata mismatch")
                if args.label:
                    data["label"] = args.label
                for key, value in (("plan", args.plan), ("organization_label", args.organization)):
                    if value:
                        data.setdefault("declared", {})[key] = value
                write_json(path, data)
                catalog.publish(sb, runtime, args.provider, args.slot, data, catalog.metadata_updates(args))
                print(json.dumps({"slot": args.slot, "provider": args.provider, "existing": True, "settings_sha256": settings_sha, "instructions_sha256": instructions_sha}))
                return 0
            data = {"schema": "switchback/native-launch-slot@1", "provider": args.provider,
                    "slot": args.slot, "enabled": True, "identity": None,
                    "native_home": {"kind": "existing_default"} if args.existing_default else {"kind": "managed", "label": args.slot},
                    "label": args.label or args.slot,
                    "declared": {key: value for key, value in (("plan", args.plan), ("organization_label", args.organization)) if value}}
            with lock(provider_dir / ".identity.lock"):
                for other in provider_dir.iterdir():
                    if other == slot or not other.is_dir() or other.is_symlink():
                        continue
                    row = read_json(other / "slot.json")
                    if row and row.get("native_home") == data["native_home"]:
                        raise Refusal("native home is already enrolled under another slot")
                write_json(path, data)
            catalog.publish(sb, runtime, args.provider, args.slot, data, catalog.metadata_updates(args))
            result = {"slot": args.slot, "provider": args.provider, "settings_sha256": settings_sha, "instructions_sha256": instructions_sha, "next": "sb account login --provider %s --slot %s" % (args.provider, args.slot)}
        else:
            if not isinstance(data, dict) or data.get("slot") != args.slot or data.get("provider") != args.provider:
                raise Refusal("slot metadata missing or invalid")
            if args.action in ("enable", "disable"):
                data["enabled"] = args.action == "enable"
                write_json(path, data)
                result = data
            elif args.action == "status" and not args.refresh and not args.quota_refresh:
                result = {"slot": args.slot, "provider": args.provider, "authenticated": "unknown", "quota": "unknown", "enabled": data["enabled"],
                          "native_home": data.get("native_home"), "declared": data.get("declared", {}),
                          "identity_bound": bool(data.get("identity")), "relogin_required": data.get("cooldown", {}).get("reason") in ("authentication_failed", "unauthorized")}
                if args.provider == "claude":
                    from types import SimpleNamespace
                    observation = catalog.claude_profile_observation(runtime, args.slot,
                        SimpleNamespace(read_json=read_json, safe_dir=safe_dir), home)
                    result.update({key: observation[key] for key in
                        ("email", "organization", "identity", "bound_identity", "identity_state")})
            else:
                env = clean_env(args.provider, home)
                binary = os.environ.get("SB_NATIVE_CLAUDE" if args.provider == "claude" else "SB_NATIVE_CODEX", args.provider)
                if args.action == "login":
                    cmd = [binary, "auth", "login", "--claudeai"] if args.provider == "claude" else [binary, "login"] + (["--device-auth"] if args.device_auth else [])
                    try:
                        rc = subprocess.run(cmd, env=env, timeout=args.timeout).returncode
                    except subprocess.TimeoutExpired:
                        raise Refusal("native login timed out; retry login when ready")
                    if rc:
                        return rc
                if args.provider == "claude":
                    native_status = auth_status(home)
                    if native_status is None:
                        raise Refusal("native status does not prove this isolated Claude login")
                    observed = identity(home)
                    data["identity_observed_at_ms"] = int(time.time() * 1000)
                    plan = native_status.get("subscriptionType")
                    if isinstance(plan, str) and 0 < len(plan) <= 128 and not any(ord(c) < 32 for c in plan):
                        data["observed_plan"] = plan
                    if data.get("identity") and data["identity"] != observed:
                        raise Refusal("login identity differs from existing slot binding")
                    # Serialize duplicate checks with a provider-wide lock.
                    with lock(provider_dir / ".identity.lock"):
                        for other in provider_dir.iterdir():
                            if other == slot or not other.is_dir() or other.is_symlink():
                                continue
                            safe_dir(other)
                            row = read_json(other / "slot.json")
                            if row and row.get("identity") == observed:
                                raise Refusal("identity is already bound to another slot")
                        data["identity"] = observed
                        write_json(path, data)
                    result = {"slot": args.slot, "provider": args.provider, "authenticated": True, "quota": "unknown"}
                    # Login completion uses the same provider-evidence recovery
                    # gate as an explicit quota refresh, including background flows.
                    if args.quota_refresh or args.action == "login":
                        refresh_started_ms = int(time.time() * 1000)
                        ok = refresh_quota(home)
                        current = quota(home, observed["account_uuid"]) if ok else None
                        # A login recovery below still requires a reading written after this refresh.
                        if current is None or current["fetched_at_ms"] < refresh_started_ms - VENDOR_USAGE_SNAPSHOT_MS:
                            result["quota_error"] = "refresh_failed_or_invalid_cache"
                            if data.get("last_good_quota"):
                                result["previous_quota"] = data["last_good_quota"]
                                result["previous_quota_stale"] = True
                        else:
                            data["last_good_quota"] = current
                            # Local auth status only proves stored login metadata.
                            # Recover a rejected login only from a fresh, complete
                            # native usage observation bound to this same identity.
                            auth_failed = data.get("cooldown", {}).get("reason") == "authentication_failed"
                            complete = quota(home, observed["account_uuid"], require_complete=True)
                            recovered = not auth_failed or (complete is not None and
                                complete["fetched_at_ms"] >= refresh_started_ms and
                                verified_auth(home, observed))
                            if recovered:
                                if current["exhausted"]:
                                    data["cooldown"] = {"reason": "rate_limit", "reset": current["reset"],
                                                        "set_at_ms": int(time.time() * 1000)}
                                elif clears_cooldown(data.get("cooldown"), current, refresh_started_ms):
                                    data.pop("cooldown", None)
                            result["quota"] = current
                            # The reading is the vendor's current answer; the scheduler counts it as a success.
                            result["quota_current"] = True
                            write_json(path, data)
                    result["relogin_required"] = data.get("cooldown", {}).get("reason") == "authentication_failed"
                else:
                    from native_codex_account import inspect_account
                    try:
                        result = inspect_account(home, env, binary)
                    except (Refusal, OSError, TimeoutError):
                        result = {"authenticated": "unknown", "state": "unknown", "quota": "unknown"}
                    observed = result.pop("_identity", None)
                    if observed:
                        data["identity_observed_at_ms"] = int(time.time() * 1000)
                        binding = observed
                        if data.get("identity") and data["identity"] != binding:
                            raise Refusal("login identity differs from existing slot binding")
                        with lock(provider_dir / ".identity.lock"):
                            for other in provider_dir.iterdir():
                                if other == slot or not other.is_dir() or other.is_symlink():
                                    continue
                                safe_dir(other)
                                row = read_json(other / "slot.json")
                                if row and row.get("identity") == binding:
                                    raise Refusal("identity is already bound to another slot")
                            data["identity"] = binding
                            if isinstance(data.get("cooldown"), dict) and data["cooldown"].get("reason") == "unauthorized":
                                data.pop("cooldown")
                            write_json(path, data)
                    result.update(slot=args.slot, provider=args.provider)
                    if result.get("state") == "ready" and isinstance(result.get("quota"), dict):
                        q = result["quota"]
                        if not q["exhausted"]:
                            data.pop("cooldown", None)
                        elif isinstance(data.get("cooldown"), dict):
                            data["cooldown"]["reset"] = q["reset"]
                        fs_data = data
                        write_json(path, fs_data)
        if args.action != "status" or args.refresh or args.quota_refresh:
            catalog.publish(sb, runtime, args.provider, args.slot, data, catalog.metadata_updates(args))
        if args.action == "login" and args.provider == "claude":
            from types import SimpleNamespace
            from native_account_usage import publish_claude_login
            fs = SimpleNamespace(read_json=read_json, write_json=write_json, safe_dir=safe_dir,
                                 lock=lock, valid_name=lambda v: isinstance(v, str) and NAME.fullmatch(v) is not None)
            publish_claude_login(runtime, sb, fs, args.slot, result)
        print(json.dumps(result) if args.json else json.dumps(result, indent=2))
        # The background supervisor observes the exit status. Never report a
        # completed recovery while the slot still retains an auth rejection.
        return 1 if args.action == "login" and result.get("relogin_required") else 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, subprocess.TimeoutExpired) as e:
        print("account: " + str(e), file=sys.stderr)
        sys.exit(1)
