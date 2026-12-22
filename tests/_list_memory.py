"""A program's text without its list checks, its list document, its list ends
and what frees its objects.

All are additions: taken out, the text is what the converter wrote before it
knew an end of a list or of an object. Tests that pin older text compare after
taking them out.
"""

import re

from pineforge_codegen.codegen.object_memory import without_object_memory
from pineforge_codegen.codegen.run_stops import FORMAT_TEXT_END, TEXT_END_CPP
from pineforge_codegen.codegen.run_stops import LIST_MEMORY_BEGIN, LIST_MEMORY_END

_BLOCK = re.compile(
    rf"^{re.escape(LIST_MEMORY_BEGIN)}\n.*?^{re.escape(LIST_MEMORY_END)}\n", re.M | re.S)
# The settings receipt names the ends that a caller moved.
_RECEIPT = (
    "    #ifdef PINEFORGE_HAS_LIST_LIMITS_V1\n"
    "        _pf_document.insert(1, pineforge::source::PineStrategyHost::list_limits_receipt());\n"
    "    #endif\n"
)
# The name of the drawing arenas that keep nothing of a deleted drawing.
_STANDING_DRAWINGS = """\
// Unbounded as well, and nothing is kept of a deleted drawing.
#if defined(PINEFORGE_HAS_STANDING_DRAWINGS_V1)
constexpr StandingDrawings _PF_DRAWING_STANDING{};
#else
constexpr int _PF_DRAWING_STANDING = _PF_DRAWING_UNBOUNDED;
#endif
"""
_CHECK = "_PF_LIST_ROOM("
# A quoted text, whose brackets do not count, or one bracket.
_PART = re.compile(r'"(?:\\.|[^"\\])*"|' + r"'(?:\\.|[^'\\])*'|[()]")


def list_checks(cpp: str) -> list[tuple[int, int]]:
    """Where each check stands in ``cpp``, from its name to its own bracket."""
    found = []
    end = 0
    while (start := cpp.find(_CHECK, end)) >= 0:
        depth = 0
        for part in _PART.finditer(cpp, start):
            depth += {"(": 1, ")": -1}.get(part[0], 0)
            if part[0] == ")" and depth == 0:
                break
        else:
            raise AssertionError(f"a check without an end: {cpp[start:start + 80]!r}")
        end = part.end()
        found.append((start, end))
    return found


def without_standing_drawings(cpp: str) -> str:
    """``cpp`` with the older drawing arenas, which keep deleted drawings too."""
    return cpp.replace(_STANDING_DRAWINGS, "", 1).replace(
        "{_PF_DRAWING_STANDING};", "{_PF_DRAWING_UNBOUNDED};")


def without_text_end(cpp: str) -> str:
    """The same for the end of a text. Only ``str.format`` gets its older lines
    back: no older text that is compared makes one longer in another way."""
    for without_end, with_end in FORMAT_TEXT_END:
        cpp = cpp.replace(with_end, without_end, 1)
    return cpp.replace(TEXT_END_CPP, "", 1)


def without_list_memory(cpp: str) -> str:
    cpp = _BLOCK.sub("", without_object_memory(cpp)).replace(_RECEIPT, "")
    pieces = []
    last = 0
    for start, end in list_checks(cpp):
        pieces.append(cpp[last:start])
        last = end
    return without_standing_drawings(without_text_end("".join(pieces) + cpp[last:]))
