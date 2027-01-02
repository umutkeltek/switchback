"""Command Code's native client configuration and subscription preflight."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from provider_account_usage import collect, commandcode_account, https_json, UsageError

FLASH = "deepseek/deepseek-v4.1-flash"
BASE = "https://api.commandcode.ai/provider/v1"
WIRES = {"opencode": "/chat/completions", "codex": "/responses", "claude": "/messages", "api": "/chat/completions"}
EFFORTS = ("low", "medium", "high")


def require_room(account):
    if not account or account.get("_error"):
        raise UsageError("Run sb connect commandcode --replace-key to install an owner-only key")
    windows, _, balances = collect(account, 12, time.time(), lambda name, pct, *args: {"used_percent": pct})
    if balances[0]["balance"] != 0 or balances[1]["balance"] <= 0 or len(windows) != 2 or any(not 0 <= w["used_percent"] < 100 for w in windows):
        raise UsageError("No verified GOAT room without purchased credits")


def save(path, body):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
        stream.write(body)
    os.replace(stream.name, path)


def defaults(lane):
    result = {agent: [FLASH, "high"] for agent in WIRES}
    if lane.exists():
        for line in lane.read_text().splitlines():
            match = re.fullmatch(r"SB_LANE_(OPENCODE|CODEX|CLAUDE|API)_(MODEL|EFFORT)='([a-zA-Z0-9_./:-]+)'", line)
            if match:
                agent, field, value = match.groups()
                result[agent.lower()][int(field == "EFFORT")] = value
    return result


def model_catalog(account):
    result = https_json("api.commandcode.ai", "/provider/v1/models", account["_token"], 10)
    return {item["id"]: item["supported_endpoints"] for item in result["data"]
            if re.fullmatch(r"[A-Za-z0-9_./:-]+", item["id"])}


def connect(root, args):
    parser = argparse.ArgumentParser(prog="sb connect commandcode")
    parser.add_argument("--agent", choices=tuple(WIRES), default="opencode")
    parser.add_argument("--model")
    parser.add_argument("--effort", choices=EFFORTS)
    parser.add_argument("--models", action="store_true")
    parser.add_argument("--replace-key", action="store_true")
    options = parser.parse_args(args)
    path = root / "config/commandcode.key"
    account = commandcode_account(root)
    if options.replace_key and options.models:
        parser.error("--replace-key and --models cannot be combined")
    if options.replace_key or not account:
        token = os.environ.get("CMD_API_KEY") or getpass.getpass("Command Code API key: ")
        if not token or not token.isascii() or not token.isprintable() or " " in token or "..." in token:
            raise UsageError("Invalid API key")
        account = {"provider": "commandcode", "region": "global", "_token": token}
    require_room(account)
    lane = root / "config/lanes/commandcode.env"
    presets = defaults(lane)
    model, effort = presets[options.agent]
    model = options.model or model
    if lane.exists() and "SB_LANE_NAME='commandcode'" not in lane.read_text().splitlines():
        raise UsageError("Existing lane belongs to another setup")
    if options.models or model != FLASH:
        names = sorted(name for name, endpoints in model_catalog(account).items() if WIRES[options.agent] in endpoints)
        if options.models:
            print(*names, sep="\n")
            return
        if model not in names:
            raise UsageError("Model unavailable for this client. Check --models")
    presets[options.agent] = [model, options.effort or effort]
    body = "SB_LANE_NAME='commandcode'\nSB_LANE_KEY_ENV='CMD_API_KEY'\n"
    body += f"SB_LANE_MODEL='{presets['opencode'][0]}'\n"
    for agent, (model, effort) in presets.items():
        body += f"SB_LANE_{agent.upper()}_MODEL='{model}'\nSB_LANE_{agent.upper()}_EFFORT='{effort}'\n"
    if options.replace_key or not path.exists():
        save(path, account["_token"])
    if not lane.exists() or body != lane.read_text():
        save(lane, body)
    for agent, (model, effort) in presets.items():
        print(f"sb run {agent} --with commandcode    {model}    {effort}")


def opencode_config(root, model, effort):
    slug = "commandcode-goat/" + model
    variants = {level: {"reasoningEffort": level} for level in EFFORTS}
    models = {name: {"name": name, "reasoning": True, "variants": variants,
                     "options": {"reasoningEffort": effort}} for name in {model, FLASH}}
    models[FLASH]["name"] = "DeepSeek V4.1 Flash"
    return {"model": slug, "small_model": "commandcode-goat/" + FLASH, "enabled_providers": ["commandcode-goat"],
            "provider": {"commandcode-goat": {"name": "Command Code GOAT", "npm": "@ai-sdk/openai-compatible",
            "options": {"baseURL": BASE, "apiKey": "{file:" + str(root / "config/commandcode.key") + "}"},
            "models": models}}}


def main(root, action, *args):
    if action == "connect":
        return connect(root, args)
    if action == "status":
        account = commandcode_account(root)
        return print("file" if account and not account.get("_error") else "unset")
    if action == "doctor":
        account = commandcode_account(root)
        require_room(account)
        catalog = model_catalog(account)
        for agent, (model, effort) in defaults(root / "config/lanes/commandcode.env").items():
            if WIRES[agent] not in catalog.get(model, ()):
                raise UsageError(f"Model unavailable for {agent}. Check sb connect commandcode --agent {agent} --models")
            print(agent, model, effort)
        return print("GOAT subscription and model compatibility verified. No inference requested.")
    agent, model, effort = args
    preset = defaults(root / "config/lanes/commandcode.env")[agent]
    model, effort = model or preset[0], effort or preset[1]
    if not re.fullmatch(r"[A-Za-z0-9_./:-]+", model) or effort not in EFFORTS:
        raise UsageError("Expected a model ID and low, medium or high effort")
    require_room(commandcode_account(root))
    print(model)
    print(effort)
    if agent == "opencode":
        print(json.dumps(opencode_config(root, model, effort), separators=(",", ":")))


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), *sys.argv[2:])
    except UsageError as error:
        sys.exit("Command Code: " + str(error))
    except (KeyError, IndexError, TypeError, ValueError, OSError):
        sys.exit("Command Code: invalid configuration or provider response")
