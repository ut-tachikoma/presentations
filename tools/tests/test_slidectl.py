"""Tests for tools/slidectl.py against a real relay and a fake page."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
import pytest_asyncio
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import slide_relay  # noqa: E402
import slidectl  # noqa: E402

NARR = {"slides": [
    {"n": 1, "title": "一枚目", "narration": "最初のスライドです。"},
    {"n": 2, "title": "二枚目", "narration": "二番目のスライドです。"},
    {"n": 3, "title": "三枚目", "narration": "最後のスライドです。"},
]}


@pytest.fixture
def narration_file(tmp_path):
    p = tmp_path / "narration.json"
    p.write_text(json.dumps(NARR, ensure_ascii=False), encoding="utf-8")
    return str(p)


class FakePage:
    """Behaves like the slide page: applies commands and reports state."""

    def __init__(self, base, key, total=3):
        self.base, self.key, self.total, self.cur = base, key, total, 1
        self.received = []

    def state(self):
        return {"type": "state", "slide": self.cur, "total": self.total,
                "title": NARR["slides"][self.cur - 1]["title"]}

    async def run(self):
        async with websockets.connect(f"{self.base}/page?key={self.key}") as ws:
            self.ws = ws
            await ws.send(json.dumps(self.state()))
            async for raw in ws:
                msg = json.loads(raw)
                self.received.append(msg)
                c = msg.get("cmd")
                if c == "next" and self.cur < self.total:
                    self.cur += 1
                elif c == "prev" and self.cur > 1:
                    self.cur -= 1
                elif c == "goto" and 1 <= msg.get("n", 0) <= self.total:
                    self.cur = msg["n"]
                await ws.send(json.dumps(self.state()))


@pytest_asyncio.fixture
async def relay():
    r = slide_relay.Relay(key="k")
    server = await r.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield f"ws://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


@pytest_asyncio.fixture
async def page(relay):
    p = FakePage(relay, "k")
    task = asyncio.create_task(p.run())
    await asyncio.sleep(0.1)
    yield p
    task.cancel()


def _args(relay, narration_file, *rest):
    return ["--url", f"{relay}/ctl", "--key", "k", "--narration", narration_file, *rest]


# --- pure helpers --------------------------------------------------------

def test_build_url_appends_key_and_keeps_existing_query():
    assert slidectl.build_url("ws://127.0.0.1:1/ctl", "abc") == "ws://127.0.0.1:1/ctl?key=abc"
    assert slidectl.build_url("ws://127.0.0.1:1/?role=ctl", "abc") == "ws://127.0.0.1:1/?role=ctl&key=abc"
    assert slidectl.build_url("ws://127.0.0.1:1/ctl", None) == "ws://127.0.0.1:1/ctl"


def test_load_narration_maps_slide_numbers(narration_file):
    n = slidectl.load_narration(narration_file)
    assert n[2]["title"] == "二枚目"
    assert n[3]["narration"] == "最後のスライドです。"


def test_default_narration_path_points_into_repo():
    assert slidectl.DEFAULT_NARRATION.endswith("agent-leader/narration.json")
    assert Path(slidectl.DEFAULT_NARRATION).is_absolute()


# --- commands ------------------------------------------------------------

@pytest.mark.asyncio
async def test_next_moves_page_and_prints_state_with_narration(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "next"))
    out = capsys.readouterr().out
    assert page.cur == 2
    assert "2 / 3" in out and "二枚目" in out and "二番目のスライドです。" in out


@pytest.mark.asyncio
async def test_json_output_is_one_json_line(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "--json", "goto", "3"))
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    d = json.loads(lines[0])
    assert d["slide"] == 3 and d["total"] == 3 and d["title"] == "三枚目"
    assert d["narration"] == "最後のスライドです。"


@pytest.mark.asyncio
async def test_prev_at_first_slide_still_reports_state(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "prev"))
    assert page.cur == 1
    assert "1 / 3" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_state_does_not_move_the_page(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "state"))
    assert page.received == []  # answered from the relay's cached state
    assert "1 / 3" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_narrate_with_number_goes_there_first(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "narrate", "3"))
    assert page.cur == 3
    assert "最後のスライドです。" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_narrate_without_number_uses_current_slide(relay, page, narration_file, capsys):
    await slidectl.run(_args(relay, narration_file, "next"))
    capsys.readouterr()
    await slidectl.run(_args(relay, narration_file, "narrate"))
    assert "二番目のスライドです。" in capsys.readouterr().out
    assert [m["cmd"] for m in page.received] == ["next"]


@pytest.mark.asyncio
async def test_narrate_auto_steps_through_all_slides(relay, page, narration_file, capsys):
    page.cur = 2
    await slidectl.run(_args(relay, narration_file, "narrate", "--auto", "--delay", "0"))
    out = capsys.readouterr().out
    assert [m.get("cmd") for m in page.received] == ["goto", "next", "next"]
    assert page.received[0]["n"] == 1
    assert out.index("最初のスライドです。") < out.index("二番目のスライドです。") < out.index("最後のスライドです。")
    assert page.cur == 3


@pytest.mark.asyncio
async def test_no_page_connected_exits_nonzero(relay, narration_file, capsys):
    with pytest.raises(SystemExit) as ei:
        await slidectl.run(_args(relay, narration_file, "next"))
    assert ei.value.code != 0
    assert "no page connected" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_unreachable_relay_exits_nonzero(narration_file, capsys):
    with pytest.raises(SystemExit) as ei:
        await slidectl.run(["--url", "ws://127.0.0.1:1/ctl", "--narration", narration_file, "state"])
    assert ei.value.code != 0
    assert "relay" in capsys.readouterr().err.lower()


@pytest.mark.asyncio
async def test_wrong_key_exits_nonzero_with_message(relay, page, narration_file, capsys):
    with pytest.raises(SystemExit) as ei:
        await slidectl.run(["--url", f"{relay}/ctl", "--key", "nope", "--narration", narration_file, "state"])
    assert ei.value.code != 0
    assert "key" in capsys.readouterr().err.lower()
