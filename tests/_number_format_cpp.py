"""Compare historical C++ with the current emitted number formatter."""

from functools import cache
from pathlib import Path
from runpy import run_path

from pineforge_codegen.codegen.tv_number_format import TV_NUMBER_FORMAT_CPP


class NumberFormatCase(str):
    """A test input whose reference C++ must contain the formatter."""


@cache
def _reference_formatter(reference: Path) -> str:
    path = reference / "pineforge_codegen/codegen/tv_number_format.py"
    block = run_path(str(path)).get("TV_NUMBER_FORMAT_CPP")
    assert isinstance(block, str) and block, f"missing formatter text in {path}"
    return block


def with_number_formatter(cpp: str, reference: Path) -> str:
    """Replace the one complete formatter emitted by this reference tree."""
    old = _reference_formatter(reference)
    count = cpp.count(old)
    assert count == 1, (
        f"NOT COMPARED: expected 1 complete number formatter from {reference}, found {count}"
    )
    return cpp.replace(old, TV_NUMBER_FORMAT_CPP, 1)
