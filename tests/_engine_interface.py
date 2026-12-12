"""Select the expectation for the engine used to build the strategy."""

import re

import pytest

from tests import _compile


def expected(*, old, new):
    include = _compile._ENGINE_INC
    if include is None:
        pytest.fail("Cannot read PF_ABI_VERSION: the engine include directory is missing.")
    header = include / "pineforge" / "pineforge.h"
    try:
        source = header.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        pytest.fail(f"Cannot read PF_ABI_VERSION from {header}: {error}")

    for line in source.splitlines():
        match = re.fullmatch(r"\s*#\s*define\s+PF_ABI_VERSION\s+([0-9]+)\s*(?://.*)?", line)
        if match:
            return old if int(match[1]) < 8 else new
    pytest.fail(f"{header} must define PF_ABI_VERSION as a whole number.")
