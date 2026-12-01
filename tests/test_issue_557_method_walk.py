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
    values = _four_hour_values_after_warmup(source)
    # At the closing bars of groups 2..4 (closes 316, 2024, 5), saved is
    # 11, 15, 19 and the previous chart bar's u is 10002, 100002, 1000002.
    # Replaying u makes direct f() read requested u: 20963, 206091, 2000038
    # when m() reads chart u, or 1591, 10135, 44 when m() also reads
    # requested u. Without u in the replay set both f() calls read chart u
    # and produce 40335, 402047, 4000032.
    assert values in ([20963, 206091, 2000038], [1591, 10135, 44]), (
        f"read {values}; expected direct f() on the requested clock "
        "([20963, 206091, 2000038] with chart m or [1591, 10135, 44] with "
        "inlined m; un-replayed u reads [40335, 402047, 4000032])"
    )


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
