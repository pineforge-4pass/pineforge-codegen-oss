# SPDX-License-Identifier: Apache-2.0
"""C++ definitions shipped with strategies that use maps, matrices or drawings."""

from functools import cache
from pathlib import Path


SCRIPT_TYPE_HEADERS = ("map.hpp", "generic_matrix.hpp", "drawing.hpp")


@cache
def script_type_header(name: str) -> str:
    """Prefer the engine header when present, otherwise use its packaged text."""
    path = Path(__file__).with_name(name)
    header = path.read_text(encoding="utf-8")
    body = header.replace("\n#pragma once\n", "\n", 1)
    if name == "map.hpp":
        # Only the embedded map needs its own choice of capacity header.
        body = body.replace(
            "#include <pineforge/map_capacity.hpp>",
            script_type_header("map_capacity.hpp"), 1,
        )
    return (
        f"#if __has_include(<pineforge/{name}>)\n"
        f"#include <pineforge/{name}>\n"
        "#else\n"
        "// From the PineForge engine, Apache License 2.0.\n"
        f"{body}#endif"
    )
