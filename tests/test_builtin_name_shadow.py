"""A user variable named like a builtin variable is read as the user variable.

``float second = na`` declares a script variable; its reads were emitted as the
builtin ``pine_second(...)`` because the builtin lookup came before the user's
declaration binding. A read bound to a user declaration is the user's; a read
of the builtin itself keeps its emitted text.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp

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


def test_read_of_the_builtin_variable_keeps_its_emitted_text():
    cpp = transpile(HEADER + "float s = second + minute\nplot(s)\n")
    assert "pine_second(current_bar_.timestamp, syminfo_.timezone)" in cpp
    assert "pine_minute(current_bar_.timestamp, syminfo_.timezone)" in cpp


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
        "level = math.max(open, low)\n{name} = level\n",
        "{name}[1]", "[_hidx - 1]", id="GA7-builtin-alias",
    ),
    pytest.param(
        "level = math.max(open, low)\n{name} = level[2]\n",
        "{name}", "[_hidx - 1]", id="GA8-initializer",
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


def test_requested_string_parameter_by_binding():
    source = _requested(
        "lag(string {name}) => str.length({name}[1])\n", "lag(str.tostring(open))",
    )
    refusals = []
    for name in ("close", "plain"):
        with pytest.raises(CompileError) as caught:
            transpile(source.format(name=name))
        diagnostic, = caught.value.diagnostics
        refusals.append((diagnostic.code, diagnostic.message, diagnostic.hint,
                         diagnostic.location.line, diagnostic.location.col))
    assert refusals[0] == refusals[1]
    assert refusals[0][0] == "PF-E3100"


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


@pytest.mark.parametrize("payload", ["value[1]", "lag(value)"])
def test_requested_history_follows_session_value_through_bindings(payload):
    declarations = (
        "flag = session.ispremarket\n"
        "alias = flag\n"
        "weight(bool flag) => flag ? 1.0 : 0.0\n"
        "lag(float x) => x[1]\n"
        "value = nz(weight({argument})) + open\n"
    )
    source = _requested(declarations, payload)
    with pytest.raises(CompileError) as caught:
        transpile(source.format(argument="alias"))
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E5047"
    assert "request.security" in diagnostic.message

    # The parameter hides the session-derived global in this call.
    cpp = transpile(source.format(argument="high > low"))
    assert "Series<double> _sec0_expr_hist_" in cpp
