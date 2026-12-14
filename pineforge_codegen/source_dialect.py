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


def _unsupported(directive: int) -> tuple[str, str]:
    return (
        f"PineForge supports PineScript v6 only (found //@version={directive}).",
        "Migrate the script to //@version=6 using TradingView's editor.",
    )


_DYNAMIC = LoopRules()
_FIXED = LoopRules(BoundEvaluation.ON_ENTRY, StepRule.MAGNITUDE, Continuation.INCLUSIVE)
