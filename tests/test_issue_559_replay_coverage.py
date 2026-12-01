"""Coverage rows for request.security replay behavior (#559)."""

from __future__ import annotations

from tests.test_issue_495_requested_string_history import _requested_values


_SKIPPED_STRING_HISTORY = """//@version=6
strategy("skipped string history read")
txt = close == 7 ? na : str.tostring(close)
h() => close == 316 ? -1 : na(txt[1]) ? -2 : str.length(txt[1])
plot(request.security(syminfo.tickerid, "60", h(), lookahead=barmerge.lookahead_on))
"""


def test_string_history_under_default_lookahead_projection():
    # Runs the skipped-read lookahead_on script at the default historical
    # lookahead projection (provisional=False -> projection=None) and checks
    # the completed hourly bars [1:] (closes 42, 316, 2024, 5).
    assert _requested_values(_SKIPPED_STRING_HISTORY)[1:] == [-2, -1, 3, 4]
