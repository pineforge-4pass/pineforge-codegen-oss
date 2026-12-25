"""A user variable named like a builtin variable is read as the user variable.

``float second = na`` declares a script variable; its reads were emitted as the
builtin ``pine_second(...)`` because the builtin lookup came before the user's
declaration binding. A read bound to a user declaration is the user's; a read
of the builtin itself keeps its emitted text.

The other way round, a call such as ``hour(time)`` means the function and has its
type, whatever a variable named ``hour`` holds, and a request reads the built-in
``hour`` where the script's own one can't be seen.

Once a line of the script has read the built-in one, TradingView refuses a variable of
that name below it.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests.test_requests_in_functions import HOURS, _shown
from tests.test_security_helper_arg_history import _assert_completed, _run_requested

HEADER = '//@version=6\nstrategy("builtin name shadow", initial_capital = 100000)\n'


def test_user_variable_named_like_a_builtin_is_read_as_the_user_variable():
    cpp = transpile(
        HEADER
        + "float second = na\n"
        "float minute = na\n"
        "for i = 1 to 2\n"
        "    float observed = close + i\n"
        "    if i == 1\n"
        "        second := observed\n"
        "    else\n"
        "        minute := observed\n"
        "float code = math.abs(second - minute) < 0.5 ? 1.0 : 2.0\n"
        "plot(code)\n"
    )
    assert "pine_second(" not in cpp
    assert "pine_minute(" not in cpp
    assignments = [line for line in cpp.splitlines() if line.startswith("        code = ")]
    assert len(assignments) == 1
    assert "std::abs((second - minute))" in assignments[0]


def test_trace_of_a_variable_named_like_a_builtin_reads_the_variable():
    cpp = transpile(HEADER + "float second = close * 2\nplot(second)\n"
                    "// @pf-trace observed=second\n")
    trace, = [line.strip() for line in cpp.splitlines()
              if 'trace(std::string("observed")' in line]
    assert "pine_second(" not in trace
    assert re.search(r"\(double\)\(second(\[0\])?\)\);$", trace), trace


def test_read_of_the_builtin_variable_keeps_its_emitted_text():
    cpp = transpile(HEADER + "float s = second + minute\nplot(s)\n")
    assert "pine_second(current_bar_.timestamp, syminfo_.timezone)" in cpp
    assert "pine_minute(current_bar_.timestamp, syminfo_.timezone)" in cpp


def _by_the_hour(lines, *names):
    """What ``names`` hold on five bars of an hour, the first of which opens at 0."""
    return _shown(lines, names, HOURS, parts=4, chart="60")


ASKED = 'request.security(syminfo.tickerid, "60", {})'
# The hour by a call of the function, below a text of the script that is named ``hour``.
CALLS = {
    "on_the_chart": "got = hour(time)\n",
    "in_a_choice": "got = close > 0 ? hour(time) : 0\n",
    "in_a_function": "asks(at) => hour(at)\ngot = asks(time)\n",
    "beside_a_parameter": "asks(string hour) => hour(time)\ngot = asks(hour)\n",
    "in_a_request": f"got = {ASKED.format('hour(time)')}\n",
    "in_a_requested_tuple": f"[got, price] = {ASKED.format('[hour(time), close]')}\n",
    "in_finer_bars": ('finer = request.security_lower_tf(syminfo.tickerid, "15", hour(time))\n'
                      "got = finer.last()\n"),
}


@pytest.mark.parametrize("place", list(CALLS))
def test_a_call_has_the_type_of_its_function_beside_a_text_of_that_name(place):
    # ``again`` holds what ``got`` holds, and has its type from that name.
    assert _by_the_hour(f'hour = "60"\n{CALLS[place]}again = got\n', "got", "again") == [
        [hour, hour] for hour in range(5)]


@pytest.mark.parametrize("own", [
    "hour = true\n",
    "hour = array.from(1, 2)\n",
    "type Clock\n    int at\nhour = Clock.new(5)\n",
], ids=["a_bool", "a_list", "an_object"])
def test_a_call_has_the_type_of_its_function_beside_any_variable_of_that_name(own):
    lines = f"{own}got = hour(time)\nagain = got\nasked = {ASKED.format('hour(time)')}\n"
    assert _by_the_hour(lines, "again", "asked") == [[hour, hour] for hour in range(5)]


def test_every_function_of_the_clock_has_its_type_beside_texts_of_all_their_names():
    names = ("hour", "minute", "second", "dayofmonth", "dayofweek", "month", "year", "weekofyear",
             "time", "time_close")
    calls = [f'{name}("60")' if name.startswith("time") else f"{name}(at)" for name in names]
    texts = "".join(f'{name} = "60"\n' for name in names)
    # By a call: a line that reads ``time`` itself would refuse the text of that name below it.
    again, written = [f"again{place}" for place in range(10)], 'at = time("60")\n'
    lines = "".join(f"given{place} = {call}\nagain{place} = given{place}\n"
                    for place, call in enumerate(calls))
    alone = _by_the_hour(written + lines, *again)
    assert [row[0] for row in alone] == [0, 1, 2, 3, 4]
    assert _by_the_hour(written + texts + lines, *again) == [
        pytest.approx(row, nan_ok=True) for row in alone]


# A request ``@`` for the built-in ``hour``, or a call of its function, where no variable of the
# script can be seen or none is meant. ``mine`` is 9, by the script's own ``hour``. What
# TradingView's compiler says to these scripts isn't known.
UNSEEN = {
    "in_a_function_above_it": "asks() => @\nhour = 9\nasked = asks()\nmine = hour\n",
    "in_a_block_above_it": "asked = 0\nif close > 0\n    asked := hour\nhour = 9\nmine = hour\n",
    "above_a_block": "asked = @\nmine = 0\nif close > 0\n    hour = 9\n    mine := hour\n",
    "below_a_block": "mine = 0\nif close > 0\n    hour = 9\n    mine := hour\nasked = @\n",
    "above_a_parameter": "asked = @\nthrice(int hour) => hour * 3\nmine = thrice(3)\n",
    "above_a_tuple": "pair() => [9, 1]\nasked = @\n[hour, other] = pair()\nmine = hour\n",
    "in_its_own_value": "hour = @\nasked = hour\nmine = 9\n",
    "by_a_call_above_it": "asked = hour(time)\nhour = 9\nmine = hour\n",
    "by_a_call_below_it": "hour = 9\nasked = hour(time)\nmine = hour\n",
}


@pytest.mark.parametrize("place", list(UNSEEN))
def test_a_request_reads_the_built_in_value_where_the_variable_of_its_name_is_not_seen(place):
    lines = UNSEEN[place].replace("@", ASKED.format("hour"))
    assert _by_the_hour(lines, "asked", "mine") == [[hour, 9] for hour in range(5)]


def _refused(lines):
    """The code, the text and the line of each refusal, where the first of ``lines`` is 1."""
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + lines)
    return [(error.code, error.message, error.location.line - HEADER.count("\n"))
            for error in caught.value.diagnostics]


def _shadowed(name, line):
    return ("PF-E2116", f'Cannot shadow the built-in variable "{name}" because it has already '
            "been used as a built-in.", line)


def test_a_variable_cannot_have_the_name_of_a_built_in_one_that_was_read_above():
    # Recorded on TradingView, for both declarations of one script: the chart reads both
    # built-ins above them, a request and a function the hour alone.
    assert _refused("first = hour\n"
                    "price = close\n"
                    f"asked = {ASKED.format('hour')}\n"
                    "asks() => hour\n"
                    "hour = 99\n"
                    "close = 5\n"
                    "plot(first + price + asked + asks() + hour + close)\n") == [
        _shadowed("hour", 5), _shadowed("close", 6)]


@pytest.mark.parametrize("lines, declared", [
    # expectation corrected: the request gives the hour -> refused, here and in the next row,
    # because TradingView refuses the declaration below it (recorded, the test above).
    pytest.param(f"asked = {ASKED.format('hour')}\nhour = 9\n", 2, id="in-a-request"),
    pytest.param(f"asked = {ASKED.format('hour')}\nvar int hour = 8\nhour += 1\n", 2,
                 id="above-a-var"),
    pytest.param("before = hour[1]\nhour = 9\n", 2, id="of-its-past"),
    pytest.param("seen = 0\nif hour > 12\n    seen := 1\nhour = 9\n", 4, id="in-a-condition"),
])
def test_every_read_among_the_scripts_own_lines_counts(lines, declared):
    assert _refused(lines) == [_shadowed("hour", declared)]


def test_a_text_is_a_timeframe_and_has_the_name_of_what_is_asked_for():
    # The method stands above the text, so its ``hour`` is the built-in one.
    lines = ("method asks(string self) => request.security(syminfo.tickerid, self, hour)\n"
             f'hour = "60"\nasked = hour.asks()\ncalled = {ASKED.format("hour(time)")}\n'
             "again = called\n")
    assert _by_the_hour(lines, "asked", "called", "again") == [[hour] * 3 for hour in range(5)]


def _requested(declarations, payload):
    return (HEADER + declarations
            + f'v = request.security(syminfo.tickerid, "60", {payload})\nplot(v)\n')


def _evaluator(cpp):
    return cpp.split("void _eval_security_0(", 1)[1].split("\n    }\n", 1)[0]


def _compare_emission(source, special, select, *expected):
    """Compare translation, selected C++ lines and native compilation, not runtime values."""
    units = {}
    refusals = {}
    for name in (special, "plain"):
        try:
            units[name] = transpile(source.format(name=name))
        except CompileError as error:
            refusals[name] = [(d.code, d.message) for d in error.diagnostics]
    assert not refusals, f"expected both to translate; accepted={list(units)}, refused={refusals}"
    lines = {}
    for name, cpp in units.items():
        selected = select(cpp, name)
        assert selected, f"NOT COMPARED: expected emitted lines for {name}, got {selected}"
        lines[name] = re.sub(rf"{name}(?:__pf(?:hist|var)\d+)?\b", "plain", selected)
    assert lines[special] == lines["plain"]
    for fragment in expected:
        assert fragment in lines["plain"], (fragment, lines)
    for name, cpp in units.items():
        compile_cpp(cpp, label=f"binding-{name}")


@pytest.mark.parametrize("declarations,payload,read", [
    pytest.param(
        "{name} = math.max(open, low)\nlag(x) => x[1] - x\n",
        "lag({name})", "[0]", id="GA2-global-argument",
    ),
    pytest.param(
        "pair(float x) => [x, x + 0.5]\n[{name}, other] = pair(open)\n",
        "{name}[1]", "[_hidx - 1]", id="GA5-tuple-slot",
    ),
    pytest.param(
        "bump(float x) => x + 1.0\n{name} = bump(open)\nlag() => {name}[1]\n",
        "lag() + lag()", "[_hidx - 1]", id="GA6-repeated-global",
    ),
    pytest.param(
        "{name} = math.max(open, low)\n",
        "nz({name}[1])", "[_hidx - 1]", id="GA7-global-under-nz",
    ),
])
def test_requested_global_history_by_binding(declarations, payload, read):
    def history(cpp, name):
        body = _evaluator(cpp)
        members = re.findall(r"^    Series<\w+> _sec0_\w*hist_\w+.*;", cpp, re.M)
        assert len(members) == 1, f"NOT COMPARED: expected one history for {name}, got {members}"
        uses = [line for line in body.splitlines() if "hist_" in line]
        assert body.count(".push(") == 1, (name, body)
        return "\n".join(members + uses)

    slot = "_sec0_expr_hist_0"
    _compare_emission(_requested(declarations, payload), "close", history,
                      f"Series<double> {slot}", slot + read, slot + ".push(")


def test_requested_string_local_by_binding():
    source = _requested(
        "lag() =>\n    string {name} = str.tostring(open)\n"
        "    previous = {name}[1]\n    str.length(previous)\n", "lag()",
    )

    def history(cpp, name):
        body = _evaluator(cpp)
        lines = [line for line in body.splitlines() if "_security_helper_series_str_" in line]
        return "\n".join(lines)

    _compare_emission(source, "close", history, ".push(", "[1]")


@pytest.mark.parametrize("name", ["close", "plain"])
def test_requested_string_parameter_by_binding(name):
    # The hours open at 1, 3, 5, 7 and 9: one digit an hour later, and no text
    # on the first one.
    cpp = transpile(_requested(
        "lag(string {name}) => str.length({name}[1])\n", "lag(str.tostring(open))",
    ).format(name=name))
    _assert_completed(_run_requested(cpp)["chart15"], [0, 1, 1, 1, 1])


def _member_types(cpp, binding):
    members = re.findall(
        rf"^    [\w:<>]+ (?:{binding}|_req_sec_0_0)\b.*;", cpp, re.M,
    )
    assert len(members) == 2, f"NOT COMPARED: expected two members, got {members}"
    return "\n".join(members)


@pytest.mark.parametrize("name", ["localPivots", "securityPivotPointsArray", "pivotPointsArray"])
def test_scalar_global_and_requested_element_by_type(name):
    source = (HEADER + "float {name} = open + 1.0\n"
              '[v, other] = request.security(syminfo.tickerid, "60", [{name}, low])\n'
              "plot(v + other)\n")

    _compare_emission(source, name, _member_types, "double plain", "double _req_sec_0_0")


def test_requested_array_slot_by_type():
    source = (HEADER + 'levels = ta.pivot_point_levels("Traditional", true)\n'
              '[{name}, other] = request.security(syminfo.tickerid, "60", [levels, low])\n'
              "plot(other)\n")
    _compare_emission(source, "securityPivotPointsArray", _member_types,
                      "std::vector<double> plain", "std::vector<double> _req_sec_0_0")


def test_requested_array_global_type_for_literal_and_helper():
    source = (HEADER + 'a = low\nb = ta.pivot_point_levels("Traditional", true)\n'
              "f() => [a, b]\n"
              '[price, requestedLevels] = request.security(syminfo.tickerid, "60", {payload})\n'
              "plot(price)\n")
    types = {}
    for payload in ("[a, b]", "f()"):
        cpp = transpile(source.format(payload=payload))
        members = re.findall(r"^    ([\w:<>]+) requestedLevels\b.*;", cpp, re.M)
        assert len(members) == 1, f"NOT COMPARED: expected one member for {payload}, got {members}"
        types[payload] = members[0]
    assert types["[a, b]"] == types["f()"] == "std::vector<double>"
