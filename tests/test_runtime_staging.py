"""The staged script runtime must be traceable and usable without engine sources."""

import re
from pathlib import Path


RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
COUNTERPARTS = {
    "include/pineforge/color.hpp": "include/pineforge/color.hpp",
    "include/pineforge/drawing.hpp": "include/pineforge/drawing.hpp",
    "include/pineforge/map.hpp": "include/pineforge/map.hpp",
    "include/pineforge/source/script_lifecycle.hpp": "include/pineforge/engine.hpp",
    "include/pineforge/source/session_aliases.hpp": "include/pineforge/session_time.hpp",
    "include/pineforge/source/timeframe_detection.hpp": "include/pineforge/timeframe.hpp",
    "src/timeframe_detection.cpp": "src/timeframe.cpp",
}
ENGINE_HEADERS = {
    "pineforge/bar.hpp",
    "pineforge/detail/o1_store.hpp",
    "pineforge/detail/scratch_file.hpp",
    "pineforge/detail/script_store.hpp",
    "pineforge/map_capacity.hpp",
    "pineforge/na.hpp",
    "pineforge/run_failure.hpp",
    "pineforge/script_string.hpp",
    "pineforge/session_time.hpp",
}


def test_runtime_sources_and_includes():
    assert RUNTIME.is_dir(), "missing staged runtime/ tree"
    files = {p.relative_to(RUNTIME).as_posix() for p in RUNTIME.rglob("*") if p.is_file()}
    assert files == {"README.md", *COUNTERPARTS}
    index = (RUNTIME / "README.md").read_text(encoding="utf-8")
    staged = {p.removeprefix("include/") for p in files if p.startswith("include/")}
    allowed = {f"<{h}>" for h in ENGINE_HEADERS | staged}
    for path, source in COUNTERPARTS.items():
        text = (RUNTIME / path).read_text(encoding="utf-8")
        origin = rf"engine-main/{re.escape(source)}:[1-9]\d*"
        assert re.search(origin, text), f"{path}: missing source {source} and line"
        assert re.search(origin, index), f"README.md: missing source {source} and line"
        for target in re.findall(r"^[ \t]*#[ \t]*include\b(.*)", text, re.MULTILINE):
            target = target.strip()
            if re.fullmatch(r"<[a-z_0-9]+>", target):  # Standard library
                continue
            assert target in allowed, f"{path}: expected an installed or staged header: {target}"
