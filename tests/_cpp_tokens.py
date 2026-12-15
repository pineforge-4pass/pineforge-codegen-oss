"""Where a script's text lands in the generated C++: code, a comment or a
string literal (its value read back through the C++ escapes).

A string a script spells may reach the C++ only as the value of a string
literal, or as comment text: never as code.
"""

from __future__ import annotations

import re

from pineforge_codegen.cpp_allowlist import REASONS
from pineforge_codegen.errors import CompileError, Level, Phase

_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'",
                   "?": "?", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
_RAW_START = re.compile(r'(?:u8|u|U|L)?R"([^ ()\\\t\r\n]{0,16})\(')
_QUOTED_START = re.compile(r'''(?:u8|u|U|L)?(["'])''')


def with_engine_includes(cpp: str) -> str:
    """Restore only complete script type blocks to their original includes."""
    from pineforge_codegen.script_types import SCRIPT_TYPE_HEADERS, script_type_header

    for name in SCRIPT_TYPE_HEADERS:
        if f"#if __has_include(<pineforge/{name}>)" in cpp:
            cpp = cpp.replace(
                f"\n{script_type_header(name)}\n", f"\n#include <pineforge/{name}>\n", 1)
    return cpp


def is_allowlist_refusal(error: CompileError) -> bool:
    """True when ``error`` is the translation pipeline refusing generated C++
    for allowlist findings and nothing else: every diagnostic is a code-phase
    error whose message is one of the allowlist's fixed reasons. A parser,
    analyzer or support error never qualifies."""
    reasons = set(REASONS.values())
    return bool(error.diagnostics) and all(
        d.level == Level.ERROR and d.phase == Phase.CODEGEN and d.message in reasons
        for d in error.diagnostics
    )


def regions(cpp: str) -> list[tuple[str, int, int, str]]:
    """``(kind, start, end, value)`` for every comment and string or character
    literal of ``cpp``; ``kind`` is ``comment``, ``string``, ``char`` or
    ``broken`` (a literal a raw line break ends: no compiler reads it as one).
    ``value`` is a string literal's value, else the region's text."""
    out = []
    i, n = 0, len(cpp)
    while i < n:
        if cpp.startswith("//", i):
            line_ends = [end for newline in ("\r", "\n")
                         if (end := cpp.find(newline, i)) >= 0]
            j = min(line_ends, default=n)
            out.append(("comment", i, j, cpp[i:j]))
            i = j
            continue
        if cpp.startswith("/*", i):
            j = cpp.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(("comment", i, j, cpp[i:j]))
            i = j
            continue
        raw_start = _RAW_START.match(cpp, i)
        if raw_start:
            closing = ")" + raw_start.group(1) + '"'
            closing_at = cpp.find(closing, raw_start.end())
            if closing_at < 0:
                out.append(("broken", i, n, cpp[raw_start.end():]))
                break
            j = closing_at + len(closing)
            out.append(("string", i, j, cpp[raw_start.end():closing_at]))
            i = j
            continue
        quoted_start = _QUOTED_START.match(cpp, i)
        if quoted_start and (quoted_start.group(1) == '"'
                             or not (i > 0 and (cpp[i - 1].isalnum() or cpp[i - 1] == "_"))):
            c = quoted_start.group(1)
            j = quoted_start.end()
            # C++ octal escapes denote bytes; decode UTF-8 after joining them.
            value = bytearray()
            kind = "string" if c == '"' else "char"
            while j < n:
                d = cpp[j]
                if d == "\\" and j + 1 < n:
                    if cpp[j + 1] in "01234567":
                        octal_end = j + 2
                        while octal_end < min(j + 4, n) and cpp[octal_end] in "01234567":
                            octal_end += 1
                        value.append(int(cpp[j + 1:octal_end], 8))
                        j = octal_end
                        continue
                    value.extend(_SIMPLE_ESCAPES.get(cpp[j + 1], cpp[j + 1]).encode("utf-8"))
                    j += 2
                    continue
                if d == c:
                    j += 1
                    break
                if d in "\r\n":
                    kind = "broken"
                    break
                value.extend(d.encode("utf-8"))
                j += 1
            else:
                kind = "broken"
            out.append((kind, i, j, value.decode("utf-8", errors="surrogateescape")))
            i = j
            continue
        i += 1
    return out


def code_only(cpp: str) -> str:
    """``cpp`` with every comment and well-formed literal blanked out."""
    parts = []
    last = 0
    for kind, start, end, _value in regions(cpp):
        if kind == "broken":
            continue
        parts.append(cpp[last:start])
        parts.append(" ")
        last = end
    parts.append(cpp[last:])
    return "".join(parts)


def assert_inert(cpp: str, marker: str) -> None:
    """``marker`` (a word inside a script's string) never lands in code, and
    no literal of the C++ is broken by a raw line break."""
    broken = [cpp[start:end][:120] for kind, start, end, _ in regions(cpp) if kind == "broken"]
    assert not broken, f"a string literal ends at a raw line break: {broken}"
    code = code_only(cpp)
    assert marker not in code, (
        "script text reached the C++ as code: "
        + code[max(code.find(marker) - 160, 0):code.find(marker) + 40])
    assert '"' not in code, "a stray quote is left in the C++ code"


def string_values(cpp: str) -> list[str]:
    """The value of every string literal of ``cpp``."""
    return [value for kind, _start, _end, value in regions(cpp) if kind == "string"]


def assert_only_in_strings(cpp: str, marker: str) -> None:
    """Every occurrence of ``marker`` sits inside a well-formed string literal."""
    assert marker in cpp, "script text was not emitted"
    spans = [(start, end) for kind, start, end, _ in regions(cpp) if kind == "string"]
    at = cpp.find(marker)
    while at >= 0:
        assert any(start < at < end for start, end in spans), (
            "script text left its string literal: " + cpp[max(at - 160, 0):at + 40])
        at = cpp.find(marker, at + 1)
