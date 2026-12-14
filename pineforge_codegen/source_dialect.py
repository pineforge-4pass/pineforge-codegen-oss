"""Source rules selected at entry to a script or library."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from .symbols import PineType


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
    main_error: tuple[str, str] | None = None

    @classmethod
    def bind(cls, directive: int | None) -> SourceDialect:
        return _DIRECTIVES.get(directive) or cls(_DYNAMIC, _unsupported(directive))


def _unsupported(directive: int) -> tuple[str, str]:
    return (
        f"PineForge supports PineScript v6 only (found //@version={directive}).",
        "Migrate the script to //@version=6 using TradingView's editor.",
    )


_DYNAMIC = LoopRules()
_FIXED = LoopRules(BoundEvaluation.ON_ENTRY, StepRule.MAGNITUDE, Continuation.INCLUSIVE)
_DIRECTIVES = {
    6: SourceDialect(_DYNAMIC),
    5: SourceDialect(_FIXED, _unsupported(5)),
    None: SourceDialect(_DYNAMIC, (
        "Missing PineScript version directive. PineForge supports PineScript v6 only.",
        "Add //@version=6 as the first line of your script.",
    )),
}
