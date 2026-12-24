#!/usr/bin/env python3
"""Controller CLI for the agent-leader slides via tools/slide_relay.py.

  slidectl.py next | prev | goto N | state | narrate [N] | narrate --auto [--delay S] [--wait-enter]

Options: --url (env SLIDE_RELAY_URL, default ws://127.0.0.1:8765/ctl),
         --key (env SLIDE_RELAY_KEY), --narration (agent-leader/narration.json), --json
Exits non-zero if the relay is unreachable, the key is rejected, or no page is connected.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse

import websockets

REPO = Path(__file__).resolve().parents[1]
DEFAULT_NARRATION = str(REPO / "agent-leader" / "narration.json")
DEFAULT_URL = "ws://127.0.0.1:8765/ctl"
TIMEOUT = 5.0


def build_url(url, key):
    if not key:
        return url
    u = urlparse(url)
    q = u.query + ("&" if u.query else "") + urlencode({"key": key})
    return urlunparse(u._replace(query=q))


def load_narration(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError:
        return {}
    return {int(s["n"]): s for s in data.get("slides", [])}


def die(msg, code=2):
    print("slidectl: " + msg, file=sys.stderr)
    sys.exit(code)


class Controller:
    def __init__(self, url, key, narration, as_json):
        self.url = build_url(url, key)
        self.narration = narration
        self.as_json = as_json
        self.ws = None

    async def __aenter__(self):
        try:
            self.ws = await asyncio.wait_for(websockets.connect(self.url), TIMEOUT)
        except websockets.exceptions.InvalidStatus as e:
            code = e.response.status_code
            if code == 401:
                die("relay rejected the connection (bad or missing key)")
            die("relay rejected the connection (HTTP %d)" % code)
        except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
            die("cannot reach relay at %s (%s)" % (self.url.split("?")[0], e.__class__.__name__))
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    async def send_and_wait(self, cmd):
        """Send a command and return the next page state message."""
        await self.ws.send(json.dumps(cmd))
        while True:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), TIMEOUT)
            except asyncio.TimeoutError:
                die("no reply from page within %gs" % TIMEOUT)
            except websockets.exceptions.ConnectionClosed:
                die("relay closed the connection")
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "error":
                die(msg.get("error", "error from relay"), 3)
            if msg.get("type") == "state":
                return msg

    def report(self, state):
        n = state.get("slide")
        entry = self.narration.get(n, {})
        out = {"slide": n, "total": state.get("total"),
               "title": state.get("title") or entry.get("title", ""),
               "narration": entry.get("narration", "")}
        if self.as_json:
            print(json.dumps(out, ensure_ascii=False), flush=True)
        else:
            print("[%s / %s] %s" % (out["slide"], out["total"], out["title"]))
            if out["narration"]:
                print(out["narration"])
            sys.stdout.flush()
        return out


def parse_args(argv):
    p = argparse.ArgumentParser(prog="slidectl.py", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=os.environ.get("SLIDE_RELAY_URL", DEFAULT_URL))
    p.add_argument("--key", default=os.environ.get("SLIDE_RELAY_KEY") or None)
    p.add_argument("--narration", default=DEFAULT_NARRATION)
    p.add_argument("--json", action="store_true", help="print one JSON line per state")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("next")
    sub.add_parser("prev")
    g = sub.add_parser("goto")
    g.add_argument("n", type=int)
    sub.add_parser("state")
    na = sub.add_parser("narrate")
    na.add_argument("n", type=int, nargs="?")
    na.add_argument("--auto", action="store_true", help="go to slide 1 and step through all slides")
    na.add_argument("--delay", type=float, default=0.0, help="seconds between slides in --auto")
    na.add_argument("--wait-enter", action="store_true", help="wait for Enter between slides in --auto")
    return p.parse_args(argv)


async def run(argv):
    a = parse_args(argv)
    narration = load_narration(a.narration)
    async with Controller(a.url, a.key, narration, a.json) as c:
        if a.command in ("next", "prev"):
            c.report(await c.send_and_wait({"cmd": a.command}))
        elif a.command == "goto":
            c.report(await c.send_and_wait({"cmd": "goto", "n": a.n}))
        elif a.command == "state":
            c.report(await c.send_and_wait({"cmd": "state"}))
        elif a.command == "narrate":
            if a.auto:
                st = await c.send_and_wait({"cmd": "goto", "n": 1})
                c.report(st)
                total = int(st.get("total") or 0)
                for _ in range(1, total):
                    await _pause(a)
                    st = await c.send_and_wait({"cmd": "next"})
                    c.report(st)
            elif a.n is not None:
                c.report(await c.send_and_wait({"cmd": "goto", "n": a.n}))
            else:
                c.report(await c.send_and_wait({"cmd": "state"}))


async def _pause(a):
    if a.wait_enter:
        await asyncio.get_running_loop().run_in_executor(None, sys.stdin.readline)
    elif a.delay > 0:
        await asyncio.sleep(a.delay)


def main(argv=None):
    try:
        asyncio.run(run(sys.argv[1:] if argv is None else argv))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
