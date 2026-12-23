"""#557: a helper reached first inside a skipped method body keeps its reads."""

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_495_history_location import _four_hour_values_after_warmup


def test_helper_reached_inside_skipped_method_keeps_requested_reads():
    # The method body reads persistent state (`var float saved`), so its own
    # reads are skipped. Walking `f()` inside `m` must not mark `f` as walked
    # for the rest of the request payload: the direct `f()` call still puts
    # `u` in the replay set and reads the requested value of `u`.
    source = """//@version=6
strategy("helper reached first inside a skipped method body")
var float saved = 0.0
saved += 1
float u = na
u := close
f() => u * 2
method m(float r) => r + saved + f()
htf = request.security(syminfo.tickerid, "240", close.m() + f())
plot(htf)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [("u",)]
    # The method, both calls of f() and the line that counts `saved` run on the
    # requested bars (docs/reference/support-contracts.md, "What a request reads
    # is ordinary code of the script that runs on the requested bars"; recorded
    # on TradingView for a `var`, tests/test_codegen_ta_stable_var_literal.py).
    # A bar gives close + saved + 2 * close + 2 * close. The third to fifth
    # requested bars close at 316, 2024 and 5, and saved is 3, 4 and 5:
    # 5 * 316 + 3 = 1583, 5 * 2024 + 4 = 10124 and 5 * 5 + 5 = 30.
    # With the chart's u, f() would read 10002, 100002 and 1000002 for the close.
    assert _four_hour_values_after_warmup(source) == [1583, 10124, 30]


def test_helper_in_later_payload_statement_keeps_requested_reads():
    # Walking the payload's statements reaches the typed method call before
    # the separate f() call. Discarding the method's persistent-state reads
    # must leave f() available to contribute u to the request's replay set.
    source = """//@version=6
strategy("helper after a skipped method in a payload function")
var float saved = 0.0
saved += 1
float u = na
u := close
f() => u * 2
method m(float r) => r + saved + f()
payload(float price) =>
    float part = price.m()
    part + f()
htf = request.security(syminfo.tickerid, "240", payload(close))
plot(htf)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [("u",)]
