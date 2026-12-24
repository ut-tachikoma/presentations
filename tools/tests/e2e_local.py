#!/usr/bin/env python3
"""End-to-end check with real processes: relay + http.server + headless Chrome + slidectl.

Writes screenshots and a log under OUT (default /workspace/slides-ws-test).
Run: tools/.venv/bin/python tools/tests/e2e_local.py
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

REPO = Path(__file__).resolve().parents[2]
PY = sys.executable
OUT = Path(os.environ.get("OUT", "/workspace/slides-ws-test"))
CHROME = "/usr/bin/google-chrome"
KEY = "e2e-test-key-" + str(int(time.time()))
LOG = []


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line)
    LOG.append(line)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise RuntimeError("port %d not open" % port)


def slidectl(*args, key=KEY, url):
    env = dict(os.environ, SLIDE_RELAY_URL=url)
    if key is not None:
        env["SLIDE_RELAY_KEY"] = key
    else:
        env.pop("SLIDE_RELAY_KEY", None)
    r = subprocess.run([PY, str(REPO / "tools" / "slidectl.py"), "--json", *args],
                       capture_output=True, text=True, env=env, timeout=15)
    return r


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        log(("PASS " if ok else "FAIL ") + name + (" -- " + detail if detail else ""))

    relay_port, http_port = free_port(), free_port()
    relay = subprocess.Popen([PY, str(REPO / "tools" / "slide_relay.py"), "--port", str(relay_port)],
                             env=dict(os.environ, SLIDE_RELAY_KEY=KEY),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    http = subprocess.Popen([sys.executable, "-m", "http.server", str(http_port), "--bind", "127.0.0.1"],
                            cwd=str(REPO), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_port(relay_port)
        wait_port(http_port)
        log("relay on 127.0.0.1:%d (key set), http.server on 127.0.0.1:%d" % (relay_port, http_port))
        ctl_url = "ws://127.0.0.1:%d/ctl" % relay_port
        page_ws = "ws://127.0.0.1:%d/page" % relay_port

        # no page yet -> slidectl must fail clearly
        r = slidectl("state", url=ctl_url)
        check("slidectl without page exits non-zero", r.returncode != 0 and "no page connected" in r.stderr,
              r.stderr.strip())
        # wrong key -> rejected
        r = slidectl("state", url=ctl_url, key="wrong-key")
        check("slidectl with wrong key is rejected", r.returncode != 0 and "key" in r.stderr.lower(),
              r.stderr.strip())

        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
            ctx = await browser.new_context(viewport={"width": 1280, "height": 720})
            page = await ctx.new_page()
            errors, sockets = [], []
            page.on("console", lambda m: errors.append(m.text)
                    if m.type == "error" and "favicon.ico" not in (m.location or {}).get("url", "") else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("websocket", lambda ws: sockets.append(ws.url))

            # --- page with ?ws= --------------------------------------------------
            url = "http://127.0.0.1:%d/agent-leader/?ws=%s&key=%s" % (http_port, page_ws, KEY)
            await page.goto(url)
            await page.wait_for_function(
                "() => { const e = document.getElementById('ws-indicator'); return !!e && e.dataset.state === 'connected'; }",
                timeout=5000)
            log("opened %s" % url.replace(KEY, "<ROOM_KEY>"))
            await page.wait_for_timeout(400)
            check("indicator connected (green)", True)
            await page.screenshot(path=str(OUT / "slide1.png"))
            log("screenshot %s" % (OUT / "slide1.png"))

            async def page_state():
                return await page.evaluate(
                    "() => ({counter: document.querySelector('#counter').textContent,"
                    " label: document.querySelector('.slide.active').getAttribute('aria-label'),"
                    " hash: location.hash, search: location.search})")

            steps = [("next", 2), ("next", 3), ("prev", 2), ("goto 3", 3), ("goto 1", 1), ("goto 11", 11), ("state", 11)]
            for cmd, expect in steps:
                r = slidectl(*cmd.split(), url=ctl_url)
                out = json.loads(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
                await page.wait_for_timeout(150)
                st = await page_state()
                ok = (out is not None and out["slide"] == expect and out["total"] == 11
                      and st["counter"] == "%d / 11" % expect and st["hash"] == "#%d" % expect
                      and st["label"] == out["title"] and bool(out["narration"]))
                check("slidectl %s -> slide %d" % (cmd, expect), ok,
                      "ctl=%s page=%s" % (json.dumps(out, ensure_ascii=False)[:120] if out else r.stderr.strip(), st))
                if cmd == "goto 3":
                    await page.wait_for_timeout(900)  # let the reveal animation settle
                    await page.screenshot(path=str(OUT / "slide3.png"))
                    log("screenshot %s" % (OUT / "slide3.png"))
            st = await page_state()
            check("?ws= query string preserved after hash updates",
                  st["search"] == "?ws=%s&key=%s" % (page_ws, KEY), st["search"].replace(KEY, "<ROOM_KEY>"))
            check("exactly one websocket opened, to the relay with key",
                  sockets == [page_ws + "?key=" + KEY], str([s.replace(KEY, "<ROOM_KEY>") for s in sockets]))
            check("no console errors with ?ws=", errors == [], str(errors))

            # keyboard navigation reports state to the relay
            await page.keyboard.press("Home")
            await page.wait_for_timeout(200)
            r = slidectl("state", url=ctl_url)
            out = json.loads(r.stdout.strip()) if r.returncode == 0 else None
            check("state after keyboard Home reports slide 1", out is not None and out["slide"] == 1,
                  json.dumps(out, ensure_ascii=False) if out else r.stderr)

            # narrate --auto, quick
            r = slidectl("narrate", "--auto", "--delay", "0", url=ctl_url)
            lines = [json.loads(l) for l in r.stdout.strip().splitlines()] if r.returncode == 0 else []
            check("narrate --auto walks slides 1..11 with narration",
                  [l["slide"] for l in lines] == list(range(1, 12)) and all(l["narration"] for l in lines),
                  "%d lines" % len(lines))

            # wrong key on the page side: no connection, grey indicator, keys still work
            page2 = await ctx.new_page()
            await page2.goto("http://127.0.0.1:%d/agent-leader/?ws=%s&key=wrong" % (http_port, page_ws))
            await page2.wait_for_timeout(800)
            state = await page2.evaluate("() => document.getElementById('ws-indicator').dataset.state")
            await page2.keyboard.press("ArrowRight")
            await page2.wait_for_timeout(200)
            c = await page2.locator("#counter").inner_text()
            check("page with wrong key stays grey and keys still navigate", state == "connecting" and c == "2 / 11",
                  "indicator=%s counter=%s" % (state, c))
            await page2.close()

            # --- page WITHOUT ?ws= -----------------------------------------------
            errors2, sockets2 = [], []
            page3 = await ctx.new_page()
            page3.on("console", lambda m: errors2.append(m.text)
                     if m.type == "error" and "favicon.ico" not in (m.location or {}).get("url", "") else None)
            page3.on("pageerror", lambda e: errors2.append(str(e)))
            page3.on("websocket", lambda ws: sockets2.append(ws.url))
            await page3.goto("http://127.0.0.1:%d/agent-leader/" % http_port)
            await page3.wait_for_timeout(600)
            has_ind = await page3.evaluate("() => !!document.getElementById('ws-indicator')")
            await page3.keyboard.press("ArrowRight")
            await page3.wait_for_timeout(150)
            c1 = await page3.locator("#counter").inner_text()
            await page3.mouse.click(1200, 360)
            await page3.wait_for_timeout(150)
            c2 = await page3.locator("#counter").inner_text()
            await page3.mouse.click(80, 360)
            await page3.wait_for_timeout(150)
            c3 = await page3.locator("#counter").inner_text()
            await page3.keyboard.press("Home")
            await page3.wait_for_timeout(600)
            await page3.screenshot(path=str(OUT / "nows.png"))
            log("screenshot %s" % (OUT / "nows.png"))
            check("without ?ws=: no indicator element", not has_ind)
            check("without ?ws=: no websocket opened", sockets2 == [], str(sockets2))
            check("without ?ws=: no console errors", errors2 == [], str(errors2))
            check("without ?ws=: keys and click navigate", (c1, c2, c3) == ("2 / 11", "3 / 11", "2 / 11"),
                  str((c1, c2, c3)))
            await browser.close()
    finally:
        relay.terminate()
        http.terminate()
        relay.wait(timeout=5)
        http.wait(timeout=5)
        log("stopped relay and http.server")

    passed, total = sum(results), len(results)
    log("RESULT: %d/%d checks passed" % (passed, total))
    (OUT / "test-log.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
