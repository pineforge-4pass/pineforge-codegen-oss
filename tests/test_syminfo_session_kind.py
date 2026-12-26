"""``syminfo.session`` is the kind of session, not the trading hours.

The engine's public header says that ``session_kind`` "sets the chart's
syminfo.session to "regular" (default) or "extended"" and that the trading
hours are set separately. The member read the hours ("0930-1600"), so
``syminfo.session == session.regular`` was false on every chart.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp

HEAD = '//@version=6\nstrategy("session kind")\n'
ENTRY = 'if isRegular\n    strategy.entry("L", strategy.long)\n'
KIND = "_pf_syminfo_session_()"
# A text that is only compared is a view (codegen/helpers.py, compared_text).
IS_REGULAR = KIND + ' == std::string_view("regular")'
HELPER = "\n".join((
    "    const std::string& _pf_syminfo_session_() const {",
    "        return syminfo_.session_kind;",
    "    }",
))


def _assigned(cpp: str, name: str) -> str:
    (expression,) = re.findall(rf"^\s+{name} = ([^\n]+);", cpp, re.MULTILINE)
    return expression


def test_the_member_reads_the_kind_through_one_helper():
    cpp = transpile(HEAD + "kindValue = syminfo.session\nplot(str.length(kindValue))\n")
    assert _assigned(cpp, "kindValue") == KIND
    assert cpp.count(HELPER) == 1
    # The other text members and a script without the member get no helper.
    other = transpile(HEAD + "typeValue = syminfo.type\nplot(str.length(typeValue))\n")
    assert _assigned(other, "typeValue") == "syminfo_.type"
    assert "_pf_syminfo_session_" not in other


def test_the_comparison_with_a_session_constant_reads_the_kind():
    cpp = transpile(HEAD + "isRegular = syminfo.session == session.regular\n" + ENTRY)
    assert IS_REGULAR in _assigned(cpp, "isRegular")
    assert "syminfo_.session ==" not in cpp
    compile_cpp(cpp, label="session kind comparison")


@pytest.mark.parametrize("symbol", ["syminfo.tickerid", '"PF:A"'],
                         ids=["chart-symbol", "other-symbol"])
def test_a_request_reads_the_kind_of_the_requested_symbol(symbol):
    # The engine puts the requested symbol's record in place while the payload
    # runs, so the payload reads the same helper as the chart does.
    cpp = transpile(HEAD + f'isRegular = request.security({symbol}, "D", '
                    "syminfo.session == session.regular)\n" + ENTRY)
    assert IS_REGULAR in cpp
    assert "syminfo_.session ==" not in cpp
    assert cpp.count(HELPER) == 1


def test_a_ticker_id_built_with_the_member_takes_the_kind():
    # ticker.new accepts "regular" or "extended" only; the hours stopped the run.
    cpp = transpile(HEAD + 'sessionId = ticker.new("X", "ABC", syminfo.session)\n'
                    "plot(str.length(sessionId))\n")
    assert f"const std::string _pf_session = {KIND};" in cpp


@pytest.mark.parametrize("written, handed_over", [
    ("syminfo.session", KIND),
    ("kindValue", "kindValue"),
    ("session.extended", 'std::string("extended")'),
])
def test_time_takes_the_word_however_the_script_writes_it(written, handed_over):
    # The engine's docs/pages/mtf.md: 'In `time` and `time_close`, the words
    # "regular" and "extended" stand for hours of the symbol.'
    cpp = transpile(HEAD + "kindValue = syminfo.session\n"
                    f'thisHour = time("60", {written})\n'
                    f'thisClose = time_close("60", {written})\n'
                    f'nextHour = time("60", {written}, -1)\n'
                    "plot(str.length(kindValue) + thisHour + thisClose + nextHour)\n")
    assert _assigned(cpp, "kindValue") == KIND
    plain = f'std::string("60"), {handed_over}, std::string(""), script_tf_'
    assert "pine_time(current_bar_.timestamp, " + plain in cpp
    assert "pine_time_close(current_bar_.timestamp, " + plain in cpp
    assert f'std::string("60"), {handed_over}, std::string(""), 0, false)' in cpp
