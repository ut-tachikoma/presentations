#!/usr/bin/env python3
"""Tiny WebSocket relay between a slide page and controllers.

Roles are chosen by path (/page, /ctl) or query (?role=page|ctl).
Controller JSON commands ({"cmd": ...}) are forwarded to every connected page.
Page state messages ({"type": "state", ...}) are forwarded to every controller
and cached; a controller's {"cmd": "state"} is answered from the cache.

Security: binds to 127.0.0.1 by default. A room key may be set via
SLIDE_RELAY_KEY or --key; clients must then pass ?key=<ROOM_KEY>.
Without a key the relay refuses to bind to a non-loopback address.
"""
import argparse
import asyncio
import hmac
import ipaddress
import json
import logging
import os
import sys
from http import HTTPStatus
from urllib.parse import parse_qs, urlparse

import websockets

log = logging.getLogger("slide_relay")

DEFAULT_PORT = 8765
NO_PAGE = json.dumps({"type": "error", "error": "no page connected"})


def is_loopback(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_bind_policy(host, key):
    """Exit if asked to listen on a non-loopback address without a key."""
    if not key and not is_loopback(host):
        sys.exit("refusing to bind to non-loopback address %r without a room key "
                 "(set SLIDE_RELAY_KEY or --key)" % host)


class Relay:
    def __init__(self, key=None):
        self.key = key or None
        self.pages = set()
        self.ctls = set()
        self.last_state = None

    # --- connection admission -------------------------------------------
    def _classify(self, request_path):
        u = urlparse(request_path)
        q = parse_qs(u.query)
        if self.key is not None:
            given = (q.get("key") or [""])[0]
            if not hmac.compare_digest(given.encode(), self.key.encode()):
                return None, (HTTPStatus.UNAUTHORIZED, "bad or missing key")
        path = u.path.rstrip("/")
        role = (q.get("role") or [""])[0]
        if path.endswith("/page") or role == "page":
            return "page", None
        if path.endswith("/ctl") or role == "ctl":
            return "ctl", None
        return None, (HTTPStatus.NOT_FOUND, "unknown role: use /page or /ctl")

    async def handler(self, ws):
        role, err = self._classify(ws.request.path)
        if err:
            status, text = err
            log.info("rejected %s: %s", ws.remote_address, text)
            await ws.close(code=1008, reason=text)
            return
        peers = self.pages if role == "page" else self.ctls
        peers.add(ws)
        log.info("%s connected (%d pages, %d ctls)", role, len(self.pages), len(self.ctls))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                if role == "page":
                    await self._from_page(msg, raw)
                else:
                    await self._from_ctl(ws, msg, raw)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)
            log.info("%s disconnected (%d pages, %d ctls)", role, len(self.pages), len(self.ctls))

    # --- message routing -------------------------------------------------
    async def _from_page(self, msg, raw):
        if msg.get("type") == "state":
            self.last_state = msg
        await self._broadcast(self.ctls, raw)

    async def _from_ctl(self, ws, msg, raw):
        if "cmd" not in msg:
            return
        if not self.pages:
            await ws.send(NO_PAGE)
            return
        if msg.get("cmd") == "state" and self.last_state is not None:
            await ws.send(json.dumps(self.last_state))
            return
        await self._broadcast(self.pages, raw)

    @staticmethod
    async def _broadcast(targets, raw):
        for t in list(targets):
            try:
                await t.send(raw)
            except websockets.exceptions.ConnectionClosed:
                targets.discard(t)


    # --- server ------------------------------------------------------------
    def _process_request(self, connection, request):
        """Reject bad key / unknown role at the HTTP handshake with a status code."""
        role, err = self._classify(request.path)
        if err:
            status, text = err
            log.info("rejected %s: %s", connection.remote_address, text)
            return connection.respond(status, text + "\n")
        return None

    async def start(self, host, port):
        """Start listening; returns the websockets server object."""
        return await websockets.serve(self.handler, host, port,
                                      process_request=self._process_request)


async def serve(host, port, key):
    relay = Relay(key)
    server = await relay.start(host, port)
    actual = server.sockets[0].getsockname()[1]
    log.info("slide relay listening on ws://%s:%d  (key %s)", host, actual,
             "required" if key else "not set")
    async with server:
        await asyncio.Future()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--host", default=os.environ.get("SLIDE_RELAY_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int,
                   default=int(os.environ.get("SLIDE_RELAY_PORT", DEFAULT_PORT)))
    p.add_argument("--key", default=os.environ.get("SLIDE_RELAY_KEY") or None,
                   help="room key (default: env SLIDE_RELAY_KEY)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    check_bind_policy(a.host, a.key)
    try:
        asyncio.run(serve(a.host, a.port, a.key))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
