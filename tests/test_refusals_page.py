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


def _earlier(name: str) -> list[str]:
    """The codes at the end of a page that only earlier versions gave."""
    text = (ROOT / "docs" / name).read_text(encoding="utf-8")
    return re.findall(r"PF-[EW][0-9]{4}", text.partition("\n## Codes of earlier versions\n")[2])


@pytest.mark.parametrize("name", sorted(PAGES))
def test_every_code_has_one_entry(name):
    """An entry for a code that this version gives, its name at the end for any other."""
    expected = sorted(code for code, entry in diagnostics_catalog()["codes"].items()
                      if entry["severity"] in PAGES[name] and code not in UNCATALOGUED.values())
    assert sorted([code for code, _ in _entries(name)] + _earlier(name)) == expected


def test_a_refusal_that_is_gone_has_no_entry():
    """A map takes keys of other types than text, and ``request.currency_rate`` and
    ``timeframe.from_seconds`` are converted."""
    gone = {"PF-E1001", "PF-E1025", "PF-E1035"}
    assert gone <= set(_earlier("refusals.md"))
    assert not gone & {code for code, _ in _entries("refusals.md")}


def test_a_refusal_whose_text_is_put_together_has_an_entry():
    """A missing name after a dot, a script of another version, and an earlier
    value of an array or a matrix in a function."""
    put_together = {"PF-E0034", "PF-E2102", "PF-E2103", "PF-E2104", "PF-E2109", "PF-E6067", "PF-E6072"}
    assert put_together <= {code for code, _ in _entries("refusals.md")}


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
