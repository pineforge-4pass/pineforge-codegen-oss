"""Source rules selected at entry to a script or library."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

from .symbols import PineType

if TYPE_CHECKING:
    from .dialects import Grammar


class BoundEvaluation(Enum):
    ON_ENTRY = auto()
    EACH_TEST = auto()


class StepRule(Enum):
    UNIT = auto()
    MAGNITUDE = auto()
    REQUIRE_POSITIVE = auto()


class Continuation(Enum):
    INCLUSIVE = PineType.INT
    SIGNED_DISTANCE = PineType.FLOAT


@dataclass(frozen=True, slots=True)
class LoopRules:
    bound: BoundEvaluation = BoundEvaluation.EACH_TEST
    explicit_step: StepRule = StepRule.REQUIRE_POSITIVE
    continuation: Continuation | None = None

    @property
    def counter_type(self) -> PineType | None:
        return self.continuation.value if self.continuation is not None else None


@dataclass(frozen=True, slots=True)
class SourceDialect:
    loops: LoopRules
    grammar: Grammar
    main_error: tuple[str, str] | None = None
    library_error: str | None = None

    @classmethod
    def bind(cls, directive: int | None) -> SourceDialect:
        from .dialects import _DIRECTIVES, _FRAGMENT
        return _DIRECTIVES.get(directive) or cls(
            _DYNAMIC, _FRAGMENT, _unsupported(directive), f"//@version={directive}",
        )


def _unsupported(directive: int | None) -> tuple[str, str]:
    if directive is None:
        message = (
            "This script has no version directive, so TradingView reads it as v1. "
            "PineForge supports Pine Script v6 only."
        )
    elif 1 <= directive <= 5:
        message = f"PineForge supports Pine Script v6 only (found //@version={directive})."
    else:
        # The editor's converter is for older versions, not arbitrary numbers.
        return (
            f"PineForge supports PineScript v6 only (found //@version={directive}).",
            "Migrate the script to //@version=6 using TradingView's editor.",
        )

    if directive is None or directive < 3:
        menu = (
            "TradingView's editor converts scripts from version 3 on, so bring this "
            "script to version 3 by hand first. Then open it in TradingView's Pine Editor. "
        )
    else:
        menu = "Open the script in TradingView's Pine Editor. "
    if directive is None:
        # A version 6 script can have lost its first line on the way here.
        menu = (
            "If this script is written for version 6, add //@version=6 as its first line. "
            "If it is older: " + menu
        )
    menu += 'In the "Manage script" menu (three dots), '
    if directive != 5:
        menu += "convert to v5 one version at a time, then "
    return message, menu + 'choose "Convert code to v6".'


_DYNAMIC = LoopRules()
_FIXED = LoopRules(BoundEvaluation.ON_ENTRY, StepRule.MAGNITUDE, Continuation.INCLUSIVE)
