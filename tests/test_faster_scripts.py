"""The guide to fast scripts: its scripts convert, and the page shows their lines."""

import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile


DOCS = Path(__file__).resolve().parents[1] / "docs"
PAGE = (DOCS / "faster-scripts.md").read_text(encoding="utf-8")
SCRIPTS = {
    path.name: path.read_text(encoding="utf-8")
    for path in sorted((DOCS / "faster-scripts").glob("*.pine"))
}
# A link to a script and, after an empty line, the block with its lines.
SHOWN = re.compile(
    r"\(faster-scripts/([\w-]+\.pine)\)[^\n]*\n\n```pine\n(.*?)^```$",
    re.DOTALL | re.MULTILINE,
)


@pytest.mark.parametrize("name", SCRIPTS)
def test_every_script_converts(name):
    assert "GeneratedStrategy" in transpile(SCRIPTS[name], filename=name)


def test_both_forms_of_a_pair_have_the_same_settings():
    pairs = {}
    for name, source in SCRIPTS.items():
        pair, form = re.fullmatch(r"(\d\d-[a-z-]+)-(slow|fast)\.pine", name).groups()
        settings = [line.replace(f" ({form})", "") for line in source.splitlines()
                    if line.startswith("strategy(") or "= input." in line]
        pairs.setdefault(pair, {})[form] = settings
    assert pairs
    for pair, forms in pairs.items():
        assert forms.keys() == {"slow", "fast"}, pair
        assert forms["slow"] == forms["fast"], pair


def test_the_page_shows_each_script_once_and_line_for_line():
    shown = SHOWN.findall(PAGE)
    assert PAGE.count("```pine") == len(shown), "a block of Pine without its script"
    assert sorted(name for name, _ in shown) == list(SCRIPTS)
    for name, lines in shown:
        assert "\n" + lines in SCRIPTS[name], name


def test_the_slow_loop_over_closed_trades_stays_a_loop():
    # The converter keeps a plain sum over the closed trades by itself. If it
    # learns to do so with this loop too, the page has nothing left to say.
    cpp = transpile(SCRIPTS["01-closed-trades-slow.pine"])
    assert "// closed-trade fold:" not in cpp
