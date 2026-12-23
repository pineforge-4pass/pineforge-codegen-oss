"""``docs/refusals.md`` and ``docs/warnings.md``: what a user reads about a message.

``scripts/gen_diagnostics_catalog.py --write`` makes both pages;
``tests/test_diagnostic_codes.py`` runs its check, which refuses a stale page.
"""
import re
from pathlib import Path

import pytest

from pineforge_codegen.diagnostic_codes import UNCATALOGUED, diagnostics_catalog

ROOT = Path(__file__).resolve().parents[1]
PAGES = {"refusals.md": {"error"}, "warnings.md": {"warning", "note"}}


def _entries(name: str) -> list[tuple[str, str]]:
    """``(code, text)`` for each entry of a page, in its order."""
    text = (ROOT / "docs" / name).read_text(encoding="utf-8")
    parts = re.split(r"^### (PF-[EW][0-9]{4})$", text, flags=re.MULTILINE)
    return list(zip(parts[1::2], parts[2::2]))


@pytest.mark.parametrize("name", sorted(PAGES))
def test_every_code_has_one_entry(name):
    expected = sorted(code for code, entry in diagnostics_catalog()["codes"].items()
                      if entry["severity"] in PAGES[name] and code not in UNCATALOGUED.values())
    assert sorted(code for code, _ in _entries(name)) == expected


def test_an_entry_says_what_it_means_and_what_to_do():
    entry = dict(_entries("refusals.md"))["PF-E1009"]
    assert "<kind>() declarations are not supported; PineForge runs strategies only.\n" in entry
    assert "declare it with strategy() and add orders." in entry
    assert "**What to do:** Replace the declaration with strategy(...)" in entry


@pytest.mark.parametrize("name", sorted(PAGES))
def test_the_list_at_the_top_leads_to_every_section(name):
    text = (ROOT / "docs" / name).read_text(encoding="utf-8")
    links = re.findall(r"^- \[([A-Za-z ]+)\]\(#([a-z-]+)\): [0-9]+$", text, flags=re.MULTILINE)
    assert [title for title, _ in links] == re.findall(r"^## (.+)$", text, flags=re.MULTILINE)
    assert [anchor for _, anchor in links] == [title.lower().replace(" ", "-") for title, _ in links]


def test_the_front_page_leads_to_both_pages():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in PAGES:
        assert f"https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/{name}" in readme
