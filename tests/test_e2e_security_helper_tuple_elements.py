"""``request.security`` helper tuples mixing bool, numeric and string elements.

A helper returning ``[bool, float, int, bool]`` (or any tuple mixing the
families) was refused before codegen: "request.security tuple-return helpers
support two or more numeric int/float elements or homogeneous bool elements".
The result lived in one ``std::tuple`` of a single element type. It is now a
``std::tuple`` typed per element -- ``bool``, ``std::string``, and ``double``
for every numeric element and one whose type is not inferred (``src[k]`` of a
parameter) -- with TradingView's defaults: under ``gaps_on`` a chart bar that
completes no requested bar reads ``false``, ``na`` and an empty string
(tapes ``sec2_mixed_tuple`` and ``sec2_tuple_string``). A string element's
Program binding is a ``std::string`` member.

A helper parameter read at a helper-local index (``src_h[mHiAgo]`` with
``mHiAgo = -ta.highestbars(src_h, lb)``) composed the index into the
caller's scope, where the local does not exist; the index is now lowered in
the helper's scope and handed to the requested bar field's history.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay, source, tape_exits
from tests._series_sma_oracle import per_bar_driver
from tests.test_request_reads_another_request import QUARTERS
from tests.test_requests_in_functions import _shown


@pytest.mark.parametrize("name", ["sec2_mixed_tuple", "sec2_tuple_string"])
def test_mixed_helper_tuples_match_the_tape(name, tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp(name)
    exits = replay(engine, base, {"probe": Build(source(name))})
    tape = tape_exits(name)
    assert len(tape) == 265
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
    print(f"{name}: {len(tape)} of {len(tape)} exit Signals equal TradingView's")


def test_mixed_helper_tuple_storage_is_typed_per_element():
    cpp = transpile(source("sec2_mixed_tuple"))
    decl = ("std::tuple<bool, double, double, bool> _req_sec_1 = "
            "std::tuple<bool, double, double, bool>{false, na<double>(), na<double>(), false};")
    assert decl in cpp
    cpp = transpile(source("sec2_tuple_string"))
    assert ("std::tuple<std::string, double, bool> _req_sec_1 = std::tuple<std::string, "
            "double, bool>{na<std::string>(), na<double>(), false};") in cpp
    assert re.search(r"std::string d2 = ", cpp)
    assert re.search(r"bool b2 = ", cpp)


def test_helper_parameter_history_at_a_helper_local_index():
    src = """//@version=6
strategy("helper local history index")
f(src, lb) =>
    ago = -ta.highestbars(src, lb)
    hi = src[ago]
    [hi, ago, hi > src]
[hi, ago, up] = request.security(syminfo.tickerid, "60", f(high, 10))
if up and ago > 2
    strategy.entry("L", strategy.long)
plot(hi)
"""
    cpp = transpile(src)
    body = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert re.search(r"int _hidx = [^;]*_sec0_f_\d+_ago", body), body
    assert "_sec0_hist_high[_hidx - 1]" in body
    compile_env.compile_cpp(cpp, label="security-helper-local-history-index")


# expectation corrected: refused -> 404, 808, 1212 and 1616, because a request
# gives lists too, alone and in a tuple.
def test_a_list_in_a_helper_tuple_is_the_requested_bars_own():
    # The hours close at 4, 8, 12 and 16. Before the first one there is no list.
    src = """f(float src) =>
    x = array.from(src)
    [src, x]
[a, b] = request.security(syminfo.tickerid, "60", f(close))
p = na(a) ? -1.0 : a * 100 + b.get(0)
"""
    bars = _shown(src, ["p"], QUARTERS, parts=1, chart="15")
    assert [p for p, in bars[3::4]] == [404, 808, 1212, 1616]


def test_untyped_helper_tuple_element_is_typed_at_the_call():
    src = """//@version=6
strategy("call-typed element")
f(s) => [close, s]
[c, t] = request.security(syminfo.tickerid, "60", f("abc"))
if t == "abc"
    strategy.entry("L", strategy.long)
plot(c)
"""
    cpp = transpile(src)
    assert "std::tuple<double, std::string> _req_sec_0" in cpp
    compile_env.compile_cpp(cpp, label="security-call-typed-tuple-element")


def test_an_element_that_another_function_hands_on():
    """Hourly bars, read at noon, when the chart has the day before. The days
    close at 4, 9 and 2, and both elements are the day's close."""
    src = """//@version=6
strategy("untyped element")
g(x) => x
f(s) => [close, g(s)]
[c, t] = request.security(syminfo.tickerid, "D", f(close))
"""
    closes = (4,) * 47 + (9,) + (2,) * 24 + (1,) * 13
    driver = per_bar_driver(("c", "t"), closes=closes, minutes=60)
    bars = compile_env.run_emitted_tu(
        transpile(src), driver, opt="-O0", label="security-handed-on-element").splitlines()
    assert [bars[noon] for noon in (12, 36, 60, 84)] == ["na na", "4 4", "9 9", "2 2"]


def test_a_missing_whole_number_stays_missing_in_a_requested_tuple():
    """Hourly bars, read at noon, when the chart has the day before. The days
    close at 4, 9 and 2: one number is there on the day above 5 alone, the
    other from that day on."""
    src = """//@version=6
strategy("missing whole numbers in a requested tuple")
marked() =>
    int once = na
    var int kept = na
    if close > 5
        once := 3
        kept := 8
    [close, once, kept]
[price, single, held] = request.security(syminfo.tickerid, "D", marked())
"""
    closes = (4,) * 47 + (9,) + (2,) * 24 + (1,) * 13
    driver = per_bar_driver(("price", "single", "held"), closes=closes, minutes=60)
    bars = compile_env.run_emitted_tu(
        transpile(src), driver, opt="-O0", label="security-missing-integer-tuple").splitlines()
    assert [bars[noon] for noon in (12, 36, 60, 84)] == [
        "na na na", "4 na na", "9 3 8", "2 na 8"]


def test_a_missing_number_read_out_of_a_functions_array_or_map_stays_missing():
    """Hourly bars, read at noon, when the chart has the day before. The days
    close at 4 and 9: only the second finds a number in the array. The map has
    one of the two keys."""
    src = """//@version=6
strategy("numbers read out of an array and a map in a requested tuple")
picked() =>
    numbers = array.new<int>()
    numbers.push(na)
    numbers.push(5)
    counts = map.new<string, int>()
    counts.put("here", 6)
    [close, numbers.get(close > 5.0 ? 1 : 0), counts.get("here"), counts.get("gone")]
[price, number, here, gone] = request.security(syminfo.tickerid, "D", picked())
"""
    closes = (4,) * 47 + (9,) + (4,) * 13
    driver = per_bar_driver(("price", "number", "here", "gone"), closes=closes, minutes=60)
    bars = compile_env.run_emitted_tu(
        transpile(src), driver, opt="-O0", label="security-array-element-tuple").splitlines()
    assert [bars[noon] for noon in (12, 36, 60)] == [
        "na na na na", "4 na 6 na", "9 5 6 na"]


def test_what_a_method_of_an_array_gives_back_is_an_element():
    """Hourly bars, read at noon of three days. The first day closes at 4 and
    makes two elements, the second at 9 and makes three; at noon the chart has
    the day before, and on the first day nothing yet."""
    src = """//@version=6
strategy("array results in a requested tuple")
counted() =>
    values = array.new_float(close > 5 ? 3 : 2, 0.0)
    kept = values.size()
    [7, values.size(), kept, values.includes(0.0), 8]
[lead, amount, same, found, tail] = request.security(syminfo.tickerid, "D", counted())
"""
    closes = (9,) * 23 + (4,) * 24 + (9,) + (4,) * 13
    driver = per_bar_driver(("lead", "amount", "same", "found", "tail"), closes=closes, minutes=60)
    bars = compile_env.run_emitted_tu(
        transpile(src), driver, opt="-O0", label="security-array-result-tuple").splitlines()
    assert [bars[noon] for noon in (12, 36, 60)] == [
        "na na na 0 na", "7 2 2 1 8", "7 3 3 1 8"]


@pytest.mark.parametrize("src", [
    # An index argument bound to the caller's local.
    """//@version=6
strategy("local index argument")
f(float src, int k) => src[k]
g() =>
    k = 0
    f(close, k) + close
v = request.security(syminfo.tickerid, "60", g())
plot(v)
""",
    # A local the prepasses could fold (0) is still a run-time C++ local.
    """//@version=6
strategy("literal local index")
f(float src) =>
    k = 0
    src[k]
a = request.security(syminfo.tickerid, "60", f(close))
plot(a)
""",
    """//@version=6
strategy("local index through a caller parameter")
f(float src) =>
    k = bar_index % 3
    src[k]
g(int k) => f(close)
x = request.security(syminfo.tickerid, "60", g(0))
plot(x)
""",
    """//@version=6
strategy("local index beside a TA index")
f(float src) =>
    k = bar_index % 2
    src[k]
g(float x) => f(close[ta.barssince(x > open)])
v = request.security(syminfo.tickerid, "60", g(close) + g(high))
plot(v)
""",
])
def test_helper_local_index_declares_its_history_in_every_scope(src):
    compile_env.compile_cpp(transpile(src), label="security-helper-local-index-scopes")
