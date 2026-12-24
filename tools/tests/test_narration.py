"""agent-leader/narration.json must match the slides and be TTS-friendly."""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HTML = REPO / "agent-leader" / "index.html"
NARR = REPO / "agent-leader" / "narration.json"


def _slide_labels():
    src = HTML.read_text(encoding="utf-8")
    return re.findall(r'<section class="slide[^"]*" aria-label="([^"]*)"', src)


def _data():
    return json.loads(NARR.read_text(encoding="utf-8"))


def test_one_entry_per_slide_in_order():
    labels = _slide_labels()
    slides = _data()["slides"]
    assert [s["n"] for s in slides] == list(range(1, len(labels) + 1))
    assert len(labels) == 11


def test_titles_match_slide_aria_labels():
    labels = _slide_labels()
    assert [s["title"] for s in _data()["slides"]] == labels


def test_narration_is_plain_spoken_japanese():
    for s in _data()["slides"]:
        t = s["narration"]
        assert t.strip(), s["n"]
        assert not re.search(r"[→←№#*_`|\[\]<>]", t), (s["n"], t)
        assert "\n" not in t
        sentences = [x for x in re.split(r"[。！？]", t) if x.strip()]
        assert 2 <= len(sentences) <= 4, (s["n"], len(sentences))


def test_narration_has_no_hosts_or_secrets():
    raw = NARR.read_text(encoding="utf-8")
    assert not re.search(r"\d+\.\d+\.\d+\.\d+", raw)
    assert not re.search(r"(?i)(ws://|http://|https://|token|password|\.ts\.net)", raw)
