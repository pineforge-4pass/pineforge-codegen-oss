"""Module entry points and the operations selected by a Pine directive."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import Literal

from .ast_nodes import ColorLiteral, MemberAccess
from .color_constants import COLOR_CONSTANT_VALUES
from .source_dialect import SourceDialect, _DYNAMIC, _FIXED, _unsupported


_DIRECTIVE = re.compile(r"[ \t\f]*//[ \t\f]*@version[ \t\f]*=[ \t\f]*([0-9]+)[ \t\f]*")


def source_version(source: str) -> int | None:
    """First complete directive line, even inside a multiline string."""
    for line in re.split(r"\r\n|\r|\n", source):
        match = _DIRECTIVE.fullmatch(line)
        if match is not None:
            return int(match.group(1))
    return None


@dataclass(frozen=True, slots=True)
class BodyOperations:
    logical: Literal["short_circuit", "eager"] = "short_circuit"
    boolean: Literal["two_state", "nullable"] = "two_state"
    array_index: Literal["relative", "nonnegative"] = "relative"
    # What a call does with a second keyword argument of one name.
    repeated_argument: Literal["refused", "dropped"] = "refused"


DEFAULT_OPERATIONS = BodyOperations()


class PeriodFormat(Enum):
    """How a single day, week or month reads: "1D" or "D"."""

    EXPLICIT = auto()
    CALENDAR_UNIT = auto()


def unit_period_source(node: MemberAccess) -> str | None:
    """A period that omits a single unit's number, as version 6 source; else None.

    An expression kept as text is parsed again, and text carries no version.
    """
    if (node.annotations or {}).get("period_format") is not PeriodFormat.CALENDAR_UNIT:
        return None
    return ('(timeframe.multiplier == 1 and timeframe.isdwm ? (timeframe.isdaily ? "D" : '
            f'(timeframe.isweekly ? "W" : "M")) : timeframe.{node.member})')


def _builtins(colors, period):
    return {**{("color", name): value for name, value in colors.items()},
            ("timeframe", "period"): period,
            ("timeframe", "main_period"): period}


@dataclass(frozen=True, slots=True)
class Grammar:
    digit: Callable[[str], bool]
    ident_start: Callable[[str], bool]
    ident_char: Callable[[str], bool]
    color_width: Callable[[int], bool]
    case_after_default: Callable[[list], bool]
    builtins: dict[tuple[str, str], int | PeriodFormat]
    operations: BodyOperations

    def _starts_token(self, ch: str) -> bool:
        return self.digit(ch) or self.ident_start(ch)

    def excludes_start(self, ch: str) -> bool:
        """A fragment can start a token here but the module grammar cannot."""
        return _FRAGMENT._starts_token(ch) and not self._starts_token(ch)

    def bind_member(self, namespace: str, node: MemberAccess) -> ColorLiteral | MemberAccess:
        """Only called for a namespace member, after lexical name resolution."""
        value = self.builtins.get((namespace, node.member))
        if isinstance(value, int):
            notes = dict(node.annotations or {}, builtin_constant=node.member)
            return ColorLiteral(value=f"#{value & 0xFFFFFF:06X}", loc=node.loc, annotations=notes)
        if isinstance(value, PeriodFormat):
            node.annotations = dict(node.annotations or {}, period_format=value)
        return node


_CURRENT = Grammar(
    digit=lambda ch: "0" <= ch <= "9",
    ident_start=lambda ch: ch.isascii() and (ch.isalpha() or ch == "_"),
    ident_char=lambda ch: ch.isascii() and (ch.isalnum() or ch == "_"),
    color_width=lambda width: width in (6, 8),
    case_after_default=bool,
    builtins=_builtins(COLOR_CONSTANT_VALUES, PeriodFormat.EXPLICIT),
    operations=DEFAULT_OPERATIONS,
)
_LEGACY = Grammar(
    digit=str.isdigit,
    ident_start=lambda ch: ch.isalpha() or ch == "_",
    ident_char=lambda ch: ch.isalnum() or ch == "_",
    color_width=lambda width: width > 0,
    case_after_default=lambda cases: True,
    builtins=_builtins(
        dict(COLOR_CONSTANT_VALUES, red=0xFFFF5252, teal=0xFF00897B, yellow=0xFFFFEB3B),
        PeriodFormat.CALENDAR_UNIT,
    ),
    operations=BodyOperations(
        logical="eager", boolean="nullable", array_index="nonnegative",
        repeated_argument="dropped",
    ),
)
_FRAGMENT = replace(_LEGACY, operations=DEFAULT_OPERATIONS)
_DIRECTIVES = {
    6: SourceDialect(_DYNAMIC, _CURRENT),
    5: SourceDialect(_FIXED, _LEGACY, _unsupported(5)),
    None: SourceDialect(_DYNAMIC, _FRAGMENT, _unsupported(None), "no //@version directive"),
}
