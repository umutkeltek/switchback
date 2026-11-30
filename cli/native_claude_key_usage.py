"""Claude seat usage read from one small call made with the seat's long-lived key.

A browser sign-in ends after a while; a key made with `claude setup-token` lasts much longer.
With only the key, `/usage` answers without limits, but an ordinary call streams a
`rate_limit_event` that carries the 5-hour and weekly windows. This module makes that one
call, on the cheapest model, and turns the event into usage windows.

The collector uses it only for a seat whose sign-in reading failed or is old, and only when
the operator configured a key for that seat. Where the key lives is runtime configuration
outside the repository (see `key_file`). The key value goes to the vendor CLI in its
environment only; it is never logged, stored, returned or put in an error.
"""
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time

from native_account_process import Refusal, supervised_group

SOURCE = "native/claude-key"
CONFIG_SCHEMA = "switchback/claude-usage-keys@1"
CONFIG_ENV = "SB_CLAUDE_USAGE_KEYS"
MODEL_ENV = "SB_CLAUDE_KEY_USAGE_MODEL"
DEFAULT_MODEL = "haiku"
KEY_LIMIT = 8192
# The account-wide windows the event names, with their length in minutes.
WINDOWS = (("five_hour", 300), ("seven_day", 10080))


def config_path(runtime):
    configured = os.environ.get(CONFIG_ENV)
    return Path(configured) if configured else Path(runtime) / "config/claude-usage-keys.json"


def key_file(runtime, slot, fs):
    """The configured key file for one slot, or None. Reads configuration, never the key."""
    path = config_path(runtime)
    if not path.is_absolute():
        return None
    try:
        config = fs.read_json(path)
    except (OSError, Refusal):
        return None
    if not isinstance(config, dict) or config.get("schema") != CONFIG_SCHEMA:
        return None
    slots = config.get("slots")
    value = slots.get(slot) if isinstance(slots, dict) else None
    if not isinstance(value, str) or not value or "\0" in value or not os.path.isabs(value):
        return None
    return Path(value)


def read_key(path):
    """Read a key file owned by this user and closed to everyone else. Errors never carry it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Refusal("usage key unavailable") from e
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > KEY_LIMIT):
            raise Refusal("usage key file is unsafe")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            body = stream.read(KEY_LIMIT + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        value = body.decode("ascii").strip()
    except UnicodeDecodeError:
        raise Refusal("usage key file is malformed") from None
    if not value or len(body) > KEY_LIMIT or any(not c.isprintable() or c.isspace() for c in value):
        raise Refusal("usage key file is malformed")
    return value


def _fraction(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return None
    # The event reports a fraction of the window; past the limit it can exceed one.
    return min(100.0, round(value * 100, 2))


def _epoch(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value <= 0:
        return None
    return float(value)


def parse(output):
    """The last rate-limit event in a stream-json reply as {window: (used, reset)}, or None.

    A rejected reply (the seat is at its limit) is a reading, not an error: the rejected
    window is fully used until its reset time.
    """
    info = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            candidate = event.get("rate_limit_info")
            if isinstance(candidate, dict):
                info = candidate
    if info is None:
        return None
    unified = info.get("unifiedWindows")
    unified = unified if isinstance(unified, dict) else {}
    result = {}
    for name, _ in WINDOWS:
        raw = unified.get(name)
        if not isinstance(raw, dict):
            continue
        used, reset = _fraction(raw.get("utilization")), _epoch(raw.get("resetsAt"))
        if raw.get("status") == "rejected":
            used = 100.0
        if used is not None:
            result[name] = (used, reset)
    rejected = info.get("rateLimitType")
    if info.get("status") == "rejected" and rejected in dict(WINDOWS):
        reset = _epoch(info.get("resetsAt"))
        result[rejected] = (100.0, reset if reset is not None else result.get(rejected, (None, None))[1])
    return result or None


def probe(key_path, timeout):
    """Make the one small call and return ({window: (used, reset)}, sampled_at) or raise Refusal."""
    token = read_key(key_path)
    from native_account_env import build_env
    home = tempfile.mkdtemp(prefix="sb-claude-key-usage-")
    try:
        # An empty settings folder: the call never touches the seat's own sign-in or settings.
        env = build_env("claude", home, control=True)
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        binary = os.environ.get("SB_NATIVE_CLAUDE", "claude")
        model = os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        cmd = [binary, "-p", "Reply with the single word OK.", "--model", model,
               "--output-format", "stream-json", "--verbose", "--tools", "",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--setting-sources", "", "--no-session-persistence"]
        try:
            _, _, _, cancelled, expired, output = supervised_group(cmd, env, timeout, output_limit=1024 * 1024)
        except OSError as e:
            raise Refusal("key usage call unavailable") from e
        if cancelled:
            raise Refusal("usage refresh cancelled")
        sampled = time.time()
        reading = parse(output.decode("utf-8", "replace"))
        if reading is None:
            raise Refusal("key usage timeout" if expired else "key usage unavailable")
        return reading, sampled
    finally:
        shutil.rmtree(home, ignore_errors=True)


def windows(reading, sampled, now, previous_windows, window):
    """Usage windows from a key reading. A model-scoped window the key cannot see (for example
    Fable) stays listed as unknown: never zero and never an older number shown as fresh."""
    result = [{**window(name, *reading.get(name, (None, None)), sampled, now, minutes)}
              for name, minutes in WINDOWS]
    seen = {name for name, _ in WINDOWS}
    for old in previous_windows:
        name = old.get("name") if isinstance(old, dict) else None
        if not isinstance(name, str) or not name.startswith("seven_day_") or name in seen:
            continue
        seen.add(name)
        result.append({**window(name, None, None, sampled, now, 10080),
                       **{k: old[k] for k in ("model", "limit_kind") if k in old}})
    return result
