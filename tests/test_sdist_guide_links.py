"""Readers of the source archive can follow the root guides' local links."""

import re
import tomllib
from os.path import normpath
from pathlib import Path
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
# Inline destinations and reference definitions, with or without angle brackets.
DESTINATION = re.compile(
    r"(?:\]\(\s*|^ {0,3}\[[^\]\n]+\]:\s*)(<[^>\n]+>|[^\s)]+)", re.MULTILINE
)


def test_sdist_includes_files_linked_from_root_guides():
    with (ROOT / "pyproject.toml").open("rb") as stream:
        sdist = tomllib.load(stream)["tool"]["hatch"]["build"]["targets"]["sdist"]
    included = {Path(name) for name in sdist["only-include"]}
    guides = {p for p in included if len(p.parts) == 1 and p.suffix.lower() == ".md"}
    assert guides, "NOT COMPARED: expected at least one root Markdown guide in the sdist, found none"
    missing = set()
    for guide in guides:
        text = (ROOT / guide).read_text(encoding="utf-8")
        for destination in DESTINATION.findall(text):
            url = urlsplit(destination.strip("<>"))
            if url.scheme or url.netloc or not url.path:
                continue
            target = Path(normpath(unquote(url.path)))
            if target.is_absolute() or ".." in target.parts or not (ROOT / target).is_file():
                continue
            if target not in included and included.isdisjoint(target.parents):
                missing.add(f"{guide} -> {target}")
    assert not missing, f"guide links missing from the sdist: {sorted(missing)}"
