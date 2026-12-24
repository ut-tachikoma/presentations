"""Tests for tools/slide_relay.py (run with tools/.venv/bin/python -m pytest tools/tests)."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
import pytest_asyncio
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import slide_relay  # noqa: E402


async def _recv_json(ws, timeout=2):
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


@pytest_asyncio.fixture
async def relay():
    """Start a relay on 127.0.0.1 with an ephemeral port and key 'testkey'."""
    r = slide_relay.Relay(key="testkey")
    server = await r.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield r, f"ws://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


@pytest_asyncio.fixture
async def relay_nokey():
    r = slide_relay.Relay(key=None)
    server = await r.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield r, f"ws://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_controller_command_is_forwarded_to_pages(relay):
    _, base = relay
    async with websockets.connect(f"{base}/page?key=testkey") as page, \
            websockets.connect(f"{base}/ctl?key=testkey") as ctl:
        await ctl.send(json.dumps({"cmd": "goto", "n": 3}))
        assert await _recv_json(page) == {"cmd": "goto", "n": 3}


@pytest.mark.asyncio
async def test_page_state_is_forwarded_to_controllers(relay):
    _, base = relay
    async with websockets.connect(f"{base}/page?key=testkey") as page, \
            websockets.connect(f"{base}/ctl?key=testkey") as ctl:
        state = {"type": "state", "slide": 2, "total": 11, "title": "x"}
        await page.send(json.dumps(state))
        assert await _recv_json(ctl) == state


@pytest.mark.asyncio
async def test_state_query_answered_from_cache_without_page_roundtrip(relay):
    _, base = relay
    async with websockets.connect(f"{base}/page?key=testkey") as page:
        state = {"type": "state", "slide": 5, "total": 11, "title": "five"}
        await page.send(json.dumps(state))
        await asyncio.sleep(0.1)
        async with websockets.connect(f"{base}/ctl?key=testkey") as ctl:
            await ctl.send(json.dumps({"cmd": "state"}))
            assert await _recv_json(ctl) == state
        # the page must not have been asked
        with pytest.raises(asyncio.TimeoutError):
            await _recv_json(page, timeout=0.3)


@pytest.mark.asyncio
async def test_state_query_without_page_returns_error(relay):
    _, base = relay
    async with websockets.connect(f"{base}/ctl?key=testkey") as ctl:
        await ctl.send(json.dumps({"cmd": "state"}))
        assert await _recv_json(ctl) == {"type": "error", "error": "no page connected"}


@pytest.mark.asyncio
async def test_command_without_page_returns_error(relay):
    _, base = relay
    async with websockets.connect(f"{base}/ctl?key=testkey") as ctl:
        await ctl.send(json.dumps({"cmd": "next"}))
        assert await _recv_json(ctl) == {"type": "error", "error": "no page connected"}


@pytest.mark.asyncio
async def test_wrong_key_is_rejected(relay):
    _, base = relay
    with pytest.raises(websockets.exceptions.InvalidStatus) as ei:
        async with websockets.connect(f"{base}/page?key=wrong"):
            pass
    assert ei.value.response.status_code == 401


@pytest.mark.asyncio
async def test_missing_key_is_rejected(relay):
    _, base = relay
    with pytest.raises(websockets.exceptions.InvalidStatus) as ei:
        async with websockets.connect(f"{base}/ctl"):
            pass
    assert ei.value.response.status_code == 401


@pytest.mark.asyncio
async def test_unknown_role_is_rejected(relay):
    _, base = relay
    with pytest.raises(websockets.exceptions.InvalidStatus) as ei:
        async with websockets.connect(f"{base}/other?key=testkey"):
            pass
    assert ei.value.response.status_code == 404


@pytest.mark.asyncio
async def test_role_can_be_given_as_query_param(relay):
    _, base = relay
    async with websockets.connect(f"{base}/?role=page&key=testkey") as page, \
            websockets.connect(f"{base}/?role=ctl&key=testkey") as ctl:
        await ctl.send(json.dumps({"cmd": "prev"}))
        assert await _recv_json(page) == {"cmd": "prev"}


@pytest.mark.asyncio
async def test_no_key_configured_allows_connection(relay_nokey):
    _, base = relay_nokey
    async with websockets.connect(f"{base}/page") as page, websockets.connect(f"{base}/ctl") as ctl:
        await ctl.send(json.dumps({"cmd": "next"}))
        assert await _recv_json(page) == {"cmd": "next"}


@pytest.mark.asyncio
async def test_invalid_json_from_controller_is_ignored(relay):
    _, base = relay
    async with websockets.connect(f"{base}/page?key=testkey") as page, \
            websockets.connect(f"{base}/ctl?key=testkey") as ctl:
        await ctl.send("not json")
        await ctl.send(json.dumps({"cmd": "next"}))
        assert await _recv_json(page) == {"cmd": "next"}


def test_refuses_non_loopback_bind_without_key():
    with pytest.raises(SystemExit):
        slide_relay.check_bind_policy("0.0.0.0", None)
    slide_relay.check_bind_policy("127.0.0.1", None)
    slide_relay.check_bind_policy("0.0.0.0", "k")
