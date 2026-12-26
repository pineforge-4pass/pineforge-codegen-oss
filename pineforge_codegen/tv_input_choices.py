"""TradingView-aligned choice sets for `input.*` (compile-time metadata).

PineForge does not render the TradingView Settings UI; these frozensets document
the same **identifier** choices TV offers in common dropdowns so the analyzer
can validate **const** `defval` / `options` expressions with warnings (not hard
errors), matching TV’s intent without a runtime UI.
"""

from __future__ import annotations

import re

# Built-in OHLCV and common derived series (typical "Source" dropdown entries).
INPUT_SOURCE_SERIES_IDS: frozenset[str] = frozenset({
    "open",
    "high",
    "low",
    "close",
    "volume",
    "hl2",
    "hlc3",
    "ohlc4",
    "hlcc4",
})

# Common Pine timeframe strings (chart + typical dropdown values).
# See: https://www.tradingview.com/pine-script-reference/v6/#fun_timeframe
_INPUT_TF_NUMERIC = frozenset(
    str(m) for m in (
        1, 2, 3, 4, 5, 10, 15, 30, 45, 60, 90, 120, 180, 240, 360, 720,
    )
)
_INPUT_TF_SEC = frozenset(f"{s}S" for s in (1, 5, 15, 30, 45))
_INPUT_TF_DAY = frozenset(("1D", "2D", "3D", "D"))
_INPUT_TF_WEEK = frozenset(("1W", "2W", "3W", "W"))
_INPUT_TF_MONTH = frozenset(("1M", "2M", "3M", "6M", "12M", "M"))

INPUT_TIMEFRAME_CHOICES: frozenset[str] = (
    frozenset({""})
    | _INPUT_TF_NUMERIC
    | _INPUT_TF_SEC
    | _INPUT_TF_DAY
    | _INPUT_TF_WEEK
    | _INPUT_TF_MONTH
)


def is_valid_timeframe_string(s: str) -> bool:
    """Whether *s* is a timeframe, or empty for the chart's own."""
    from .support_checker import names_timeframe
    return not s or names_timeframe(s)


# Usual sessions for an editor to offer. What is a session text is asked in
# `is_plausible_session_string`.
INPUT_SESSION_PRESETS: frozenset[str] = frozenset({
    "",
    "24x7",
    "0000-2359",
})

# The words of syminfo.session. They stand for the hours the symbol gives for them.
_SESSION_WORDS = frozenset({"regular", "extended"})

# The whole day or windows joined by commas, then the days from 1 (Sunday) to
# 7 (Saturday). The engine reads a session argument by the same rule.
_CLOCK = "(?:[01][0-9]|2[0-3])[0-5][0-9]"
_WINDOW = rf"\s*{_CLOCK}-(?:{_CLOCK}|2400)\s*"
_SESSION_TEXT = re.compile(
    rf"(?:\s*(?:24x7)?\s*|{_WINDOW}(?:,{_WINDOW})*)(?::[1-7]+\s*)?", re.ASCII)


def is_plausible_session_string(s: str) -> bool:
    """Return True if *s* is a session text: hours, days, or a word for them."""
    return s in _SESSION_WORDS or _SESSION_TEXT.fullmatch(s) is not None
