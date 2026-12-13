#!/usr/bin/env python3
"""Helpers for the live Codex session-fault scripts in this folder.

Subcommands:
  auth NAME ACCOUNT_ID        print a fake ChatGPT auth.json (unsigned tokens, 30-day expiry);
                              ACCOUNT_ID "api-key" prints an API-key sign-in instead
  mock PORT LOG               fake Responses API (WebSocket and SSE) that drives a long tool loop
  cutproxy PORT TARGET STATE LOG
                              TCP proxy; STATE file "down" silently drops traffic on every open
                              connection and every new one; "up" serves new connections again
                              while connections cut earlier stay dead, as when a VPN tunnel goes away
  report LOG SESSION_TAG      print one JSON summary of the mock log for a prompt tag
  stamp                       copy stdin to stdout, each line prefixed by the epoch time and a tab

The mock answers a prompt that contains "LONGTASK tag=T steps=N delay=D stream=S":
it asks Codex to run `sleep D` N times through exec_command, then streams a final
message "LONGTASK_DONE tag=T account=A" over S seconds (a retried final answer
comes at once, so a timed retry measures the recovery, not the stream). Every request is logged with
the account named inside its bearer token, so a script can prove which sign-in each
session used.
"""

import asyncio
import base64
import datetime
import json
import os
import re
import sys
import time

TASK_RE = re.compile(r"LONGTASK tag=(\S+) steps=(\d+) delay=([\d.]+)(?: stream=([\d.]+))?")


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def jwt(claims):
    return b64({"alg": "none", "typ": "JWT"}) + "." + b64(claims) + ".sig"


def cmd_auth(name, account_id):
    if account_id == "api-key":
        print(json.dumps({"OPENAI_API_KEY": "sk-fault-lab-" + name, "tokens": None}))
        return
    now = int(time.time())
    exp = now + 30 * 86400
    claims = {
        "https://api.openai.com/auth": {
            "chatgpt_plan_type": "pro",
            "chatgpt_account_id": account_id,
            "chatgpt_user_id": "user-" + name,
        }
    }
    id_token = jwt({"email": name + "@example.invalid", "exp": exp, "iat": now, **claims})
    access_token = jwt({"exp": exp, "iat": now, "sub": "fault-lab:" + name, **claims})
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    print(json.dumps({
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": id_token,
            "access_token": access_token,
            "refresh_token": "fault-lab-refresh-" + name,
            "account_id": account_id,
        },
        "last_refresh": stamp,
    }))


def token_account(headers):
    value = headers.get("authorization", "")
    if not value.lower().startswith("bearer "):
        return None
    if value[7:].startswith("sk-fault-lab-"):
        return value[7 + len("sk-fault-lab-"):]
    parts = value[7:].split(".")
    if len(parts) < 2:
        return "unparsed"
    try:
        pad = "=" * (-len(parts[1]) % 4)
        sub = json.loads(base64.urlsafe_b64decode(parts[1] + pad)).get("sub", "")
    except Exception:
        return "unparsed"
    return sub.split(":", 1)[1] if sub.startswith("fault-lab:") else "foreign"


def turn_session(headers):
    raw = headers.get("x-codex-turn-metadata")
    if raw:
        try:
            return json.loads(raw).get("session_id")
        except Exception:
            pass
    return headers.get("session_id") or headers.get("session-id")


def find_task(body):
    for item in body.get("input") or []:
        if item.get("type") != "message" or item.get("role") != "user":
            continue
        content = item.get("content")
        texts = [content] if isinstance(content, str) else [c.get("text", "") for c in content or []]
        for text in texts:
            match = TASK_RE.search(text or "")
            if match:
                return match
    return None


def usage():
    return {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0}}


SESSIONS = {}


def session_task(session, body):
    state = SESSIONS.setdefault(session or "none", {"task": None, "outputs": set(), "finals": 0})
    match = find_task(body)
    if match:
        state["task"] = {"tag": match.group(1), "steps": int(match.group(2)),
                         "delay": match.group(3), "stream": float(match.group(4) or 0)}
    for item in body.get("input") or []:
        if item.get("type") == "function_call_output" and item.get("call_id"):
            state["outputs"].add(item["call_id"])
    return state


async def answer(body, account, session, send):
    rid = "resp_%d" % int(time.time() * 1e6)
    await send({"type": "response.created", "response": {"id": rid}})
    if body.get("generate") is False:
        await send({"type": "response.completed", "response": {"id": rid, "usage": usage()}})
        return {"kind": "prewarm"}
    state = session_task(session, body)
    task = state["task"]
    done = len(state["outputs"])
    if task and done < task["steps"]:
        call_id = "call_%s_%d" % (task["tag"], done + 1)
        item = {"type": "function_call", "id": "fc_%s_%d" % (task["tag"], done + 1),
                "name": "exec_command", "call_id": call_id,
                "arguments": json.dumps({"cmd": "sleep %s; echo step-%d" % (task["delay"], done + 1)})}
        await send({"type": "response.output_item.added", "output_index": 0, "item": item})
        await send({"type": "response.output_item.done", "output_index": 0, "item": item})
        await send({"type": "response.completed", "response": {"id": rid, "usage": usage()}})
        return {"kind": "step", "tag": task["tag"], "step": done + 1}
    tag = task["tag"] if task else "none"
    text = "LONGTASK_DONE tag=%s account=%s" % (tag, account)
    state["finals"] += 1
    stream_s = task["stream"] if task and state["finals"] == 1 else 0.0
    words = text.split(" ")
    await send({"type": "response.output_item.added", "output_index": 0,
                "item": {"type": "message", "role": "assistant", "id": "msg_" + rid, "content": []}})
    for index, word in enumerate(words):
        await send({"type": "response.output_text.delta", "output_index": 0, "item_id": "msg_" + rid,
                    "content_index": 0, "delta": word if index == 0 else " " + word})
        if stream_s:
            await asyncio.sleep(stream_s / len(words))
    await send({"type": "response.output_item.done", "output_index": 0,
                "item": {"type": "message", "role": "assistant", "id": "msg_" + rid,
                         "content": [{"type": "output_text", "text": text}]}})
    await send({"type": "response.completed", "response": {"id": rid, "usage": usage()}})
    return {"kind": "final", "tag": tag, "steps_done": done}


def cmd_mock(port, log_path):
    from aiohttp import web, WSMsgType

    log_file = open(log_path, "a", buffering=1)

    def log(**fields):
        fields["t"] = round(time.time(), 3)
        log_file.write(json.dumps(fields) + "\n")

    async def responses_ws(request):
        ws = web.WebSocketResponse(heartbeat=None)
        await ws.prepare(request)
        account = token_account(request.headers)
        session = turn_session(request.headers)
        log(event="ws_open", account=account, session=session,
            header_account_id=request.headers.get("chatgpt-account-id"))

        async def send(event):
            await ws.send_str(json.dumps(event))

        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            body = json.loads(message.data)
            task = session_task(session, body)["task"]
            log(event="request", transport="ws", account=account, session=session,
                tag=task["tag"] if task else None)
            try:
                result = await answer(body, account, session, send)
            except (ConnectionResetError, RuntimeError) as error:
                log(event="send_failed", transport="ws", session=session, error=str(error))
                break
            log(event="answered", transport="ws", account=account, session=session, **result)
        log(event="ws_close", session=session)
        return ws

    async def responses_http(request):
        body = await request.json()
        account = token_account(request.headers)
        session = turn_session(request.headers)
        task = session_task(session, body)["task"]
        log(event="request", transport="http", account=account, session=session,
            tag=task["tag"] if task else None)
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)

        async def send(event):
            await response.write(("event: %s\ndata: %s\n\n" % (event["type"], json.dumps(event))).encode())

        result = await answer(body, account, session, send)
        log(event="answered", transport="http", account=account, session=session, **result)
        await response.write_eof()
        return response

    async def responses(request):
        if request.headers.get("upgrade", "").lower() == "websocket":
            return await responses_ws(request)
        return await responses_http(request)

    async def other(request):
        await request.read()
        log(event="side", method=request.method, path=request.path, account=token_account(request.headers))
        if request.path.endswith("/models"):
            return web.json_response({"models": []})
        if request.method == "GET":
            return web.json_response({})
        return web.json_response({}, status=404)

    app = web.Application()
    app.router.add_route("*", "/v1/responses", responses)
    app.router.add_route("*", "/responses", responses)
    app.router.add_route("*", "/{tail:.*}", other)
    web.run_app(app, host="127.0.0.1", port=int(port), print=None, handle_signals=True)


def cmd_cutproxy(port, target, state_path, log_path):
    host, target_port = target.rsplit(":", 1)
    log_file = open(log_path, "a", buffering=1)
    state = {"up": True}
    live = set()

    class Link:
        def __init__(self, dead):
            self.dead = dead

    def log(**fields):
        fields["t"] = round(time.time(), 3)
        log_file.write(json.dumps(fields) + "\n")

    async def watch_state():
        while True:
            try:
                with open(state_path) as handle:
                    up = handle.read().strip() != "down"
            except OSError:
                up = True
            if up != state["up"]:
                state["up"] = up
                if not up:
                    for link in live:
                        link.dead = True
                log(event="state", up=up, cut_connections=0 if up else len(live))
            await asyncio.sleep(0.05)

    async def pump(reader, writer, link):
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                if link.dead:
                    continue
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        if not link.dead:
            writer.close()

    async def handle(client_reader, client_writer):
        link = Link(dead=not state["up"])
        log(event="accept", dead=link.dead)
        if link.dead:
            try:
                while await client_reader.read(65536):
                    pass
            except (ConnectionError, OSError):
                pass
            return
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(host, int(target_port))
        except OSError:
            client_writer.close()
            return
        live.add(link)
        try:
            await asyncio.gather(pump(client_reader, upstream_writer, link),
                                 pump(upstream_reader, client_writer, link))
        finally:
            live.discard(link)

    async def main():
        server = await asyncio.start_server(handle, "127.0.0.1", int(port))
        log(event="listening", port=int(port), target=target)
        async with server:
            await asyncio.gather(server.serve_forever(), watch_state())

    asyncio.run(main())


def cmd_report(log_path, tag):
    rows = []
    with open(log_path) as handle:
        for line in handle:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    sessions = {row.get("session") for row in rows if row.get("tag") == tag and row.get("session")}
    mine = [row for row in rows if row.get("session") in sessions]
    accounts = sorted({row.get("account") for row in mine if row.get("account")})
    finals = [row for row in mine if row.get("event") == "answered" and row.get("kind") == "final"]
    print(json.dumps({
        "tag": tag,
        "sessions": sorted(s for s in sessions if s),
        "accounts_seen": accounts,
        "requests": sum(1 for row in mine if row.get("event") == "request"),
        "steps_answered": max([row.get("step", 0) for row in mine if row.get("kind") == "step"] or [0]),
        "final_answered": bool(finals),
        "request_times": [row["t"] for row in mine if row.get("event") == "request"],
        "answered_times": [row["t"] for row in mine if row.get("event") == "answered"],
    }))


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 64
    command, args = argv[0], argv[1:]
    if command == "auth" and len(args) == 2:
        cmd_auth(*args)
    elif command == "mock" and len(args) == 2:
        cmd_mock(*args)
    elif command == "cutproxy" and len(args) == 4:
        cmd_cutproxy(*args)
    elif command == "report" and len(args) == 2:
        cmd_report(*args)
    elif command == "stamp" and not args:
        for line in sys.stdin:
            sys.stdout.write("%.3f\t%s" % (time.time(), line))
            sys.stdout.flush()
    else:
        print(__doc__, file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
