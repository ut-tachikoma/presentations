"""Browser tests for the opt-in WebSocket client in agent-leader/index.html.

Uses the system Google Chrome via Playwright. Run:
  tools/.venv/bin/python -m pytest tools/tests/test_page.py
"""
import asyncio
import json
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import pytest_asyncio
import websockets
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import slide_relay  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
CHROME = "/usr/bin/google-chrome"
KEY = "testkey"


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def http_url():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(REPO)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


@pytest_asyncio.fixture
async def relay():
    r = slide_relay.Relay(key=KEY)
    server = await r.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    r.server = server
    yield r, port, f"ws://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


@pytest_asyncio.fixture
async def browser():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
        yield b
        await b.close()


@pytest_asyncio.fixture
async def page(browser):
    ctx = await browser.new_context(viewport={"width": 1280, "height": 720})
    pg = await ctx.new_page()
    pg.errors = []
    pg.sockets = []
    # Chrome requests /favicon.ico on its own; that 404 predates this work and is not ours.
    pg.on("console", lambda m: pg.errors.append(m.text)
          if m.type == "error" and "favicon.ico" not in (m.location or {}).get("url", "") else None)
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("websocket", lambda ws: pg.sockets.append(ws.url))
    yield pg
    await ctx.close()


async def _ctl(base):
    return await websockets.connect(f"{base}/ctl?key={KEY}")


async def _recv_state(ws, timeout=3):
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if m.get("type") == "state":
            return m


async def _counter(pg):
    return await pg.locator("#counter").inner_text()


async def _wait_counter(pg, text):
    await pg.wait_for_function("t => document.querySelector('#counter').textContent === t", arg=text, timeout=3000)


async def _indicator_state(pg):
    return await pg.evaluate("() => { const e = document.getElementById('ws-indicator'); return e ? e.dataset.state : null; }")


async def _wait_indicator(pg, state, timeout=12000):
    await pg.wait_for_function(
        "s => { const e = document.getElementById('ws-indicator'); return !!e && e.dataset.state === s; }",
        arg=state, timeout=timeout)


# --- without ?ws= : page must be unchanged -----------------------------------

@pytest.mark.asyncio
async def test_without_ws_param_no_indicator_no_socket_no_errors(http_url, page):
    await page.goto(f"{http_url}/agent-leader/")
    await page.wait_for_timeout(500)
    assert await _indicator_state(page) is None
    assert page.sockets == []
    assert page.errors == []
    assert await _counter(page) == "1 / 11"


@pytest.mark.asyncio
async def test_without_ws_param_keys_and_click_still_navigate(http_url, page):
    await page.goto(f"{http_url}/agent-leader/")
    await page.keyboard.press("ArrowRight")
    await _wait_counter(page, "2 / 11")
    assert await page.evaluate("location.hash") == "#2"
    await page.mouse.click(1200, 360)  # right half -> next
    await _wait_counter(page, "3 / 11")
    await page.mouse.click(80, 360)    # left half -> prev
    await _wait_counter(page, "2 / 11")
    assert page.errors == []


# --- with ?ws= ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_connects_with_key_and_sends_initial_state(http_url, relay, page):
    r, port, base = relay
    ctl = await _ctl(base)
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key={KEY}")
    st = await _recv_state(ctl)
    assert st == {"type": "state", "slide": 1, "total": 11, "title": "タイトル"}
    await _wait_indicator(page, "connected")
    await page.wait_for_timeout(200)  # let Playwright deliver the websocket event
    assert page.sockets == [f"{base}/page?key={KEY}"]
    assert page.errors == []
    await ctl.close()


@pytest.mark.asyncio
async def test_ws_url_existing_query_is_preserved_when_adding_key(http_url, relay, page):
    r, port, base = relay
    await page.goto(f"{http_url}/agent-leader/?ws={base}/?role=page&key={KEY}")
    await _wait_indicator(page, "connected")
    assert page.sockets[0] == f"{base}/?role=page&key={KEY}"


@pytest.mark.asyncio
async def test_commands_drive_slides_and_keep_query_string(http_url, relay, page):
    r, port, base = relay
    ctl = await _ctl(base)
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key={KEY}")
    await _recv_state(ctl)

    await ctl.send(json.dumps({"cmd": "next"}))
    assert (await _recv_state(ctl))["slide"] == 2
    assert await _counter(page) == "2 / 11"
    assert await page.evaluate("location.hash") == "#2"
    assert await page.evaluate("location.search") == f"?ws={base}/page&key={KEY}"
    assert await page.locator(".slide.active").get_attribute("aria-label") == "困っていること"

    await ctl.send(json.dumps({"cmd": "goto", "n": 3}))
    st = await _recv_state(ctl)
    assert st["slide"] == 3 and st["title"] == "エージェントリーダーとは"
    assert await _counter(page) == "3 / 11"

    await ctl.send(json.dumps({"cmd": "prev"}))
    assert (await _recv_state(ctl))["slide"] == 2

    await ctl.send(json.dumps({"cmd": "goto", "n": 11}))
    assert (await _recv_state(ctl))["slide"] == 11
    assert await page.evaluate("location.hash") == "#11"

    await ctl.send(json.dumps({"cmd": "state"}))  # relay answers from cache
    assert (await _recv_state(ctl))["slide"] == 11
    assert await _counter(page) == "11 / 11"
    assert page.errors == []
    await ctl.close()


@pytest.mark.asyncio
async def test_state_is_sent_on_keyboard_click_and_hash_navigation(http_url, relay, page):
    r, port, base = relay
    ctl = await _ctl(base)
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key={KEY}")
    await _recv_state(ctl)
    await page.keyboard.press("ArrowRight")
    assert (await _recv_state(ctl))["slide"] == 2
    await page.mouse.click(1200, 360)
    assert (await _recv_state(ctl))["slide"] == 3
    await page.evaluate("location.hash = '#7'")
    st = await _recv_state(ctl)
    assert st["slide"] == 7 and st["title"] == "現在地とダッシュボード"
    await ctl.close()


@pytest.mark.asyncio
async def test_invalid_json_and_unknown_commands_are_ignored(http_url, relay, page):
    r, port, base = relay
    ctl = await _ctl(base)
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key={KEY}")
    await _recv_state(ctl)
    # relay only forwards parsable JSON, so inject garbage straight into the page sockets
    for p in list(r.pages):
        await p.send("not json")
        await p.send(json.dumps({"cmd": "explode"}))
        await p.send(json.dumps({"cmd": "goto", "n": 99}))
        await p.send(json.dumps({"cmd": "goto", "n": "abc"}))
        await p.send(json.dumps([1, 2]))
    await page.wait_for_timeout(300)
    assert await _counter(page) == "1 / 11"
    assert page.errors == []
    await ctl.close()


@pytest.mark.asyncio
async def test_wrong_key_shows_grey_indicator_and_keys_still_work(http_url, relay, page):
    r, port, base = relay
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key=wrong")
    await page.wait_for_timeout(800)
    assert await _indicator_state(page) == "connecting"
    assert r.pages == set()
    await page.keyboard.press("ArrowRight")
    await _wait_counter(page, "2 / 11")


@pytest.mark.asyncio
async def test_reconnects_after_relay_restart(http_url, relay, page):
    r, port, base = relay
    await page.goto(f"{http_url}/agent-leader/?ws={base}/page&key={KEY}")
    await _wait_indicator(page, "connected")
    # take the relay down (stop listening and drop the page connection)
    r.server.close()
    await r.server.wait_closed()
    await _wait_indicator(page, "connecting")
    # bring a fresh relay up on the same port
    r2 = slide_relay.Relay(key=KEY)
    # the original server must stop listening so the page sees failures while it retries
    srv2 = None
    for _ in range(50):
        try:
            srv2 = await r2.start("127.0.0.1", port)
            break
        except OSError:
            await asyncio.sleep(0.1)
    assert srv2 is not None
    try:
        await _wait_indicator(page, "connected")
        assert len(r2.pages) == 1
        assert r2.last_state is not None and r2.last_state["slide"] == 1
    finally:
        srv2.close()
        await srv2.wait_closed()
