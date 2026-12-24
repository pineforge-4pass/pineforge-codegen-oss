"""Located qualifier/variadic errors and complete-C++ controls."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._checked_ta_cpp import without_ordered_na_predicate
from tests._compile import run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp, without_order_forms, without_udt_namespace
from tests._numeric_expected import (
    integer_store, prior_array_index_checks, prior_integer_casts, require_numeric_hunk,
    without_missing_questions,
)
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


# Codegen main from before these refusals: it accepted every refused source.
CPP_REFERENCE = "47f0e8a59696a8ba9d09166bbf428730f1bee723"
# The historical generator supplies complete C++ for controls without a newer pin.
IDENTITY_REFERENCE = "af22f4b7d4db86ffc0d1a78e13ef15167c95552e"
# a loop's countdown is restored when the bar rolls back
_CONTROL_FIXTURES = {
    "loop_tail_qualifier": Path(__file__).parent / "fixtures" / "loop_tail_qualifier.cpp",
}
HEADER = '//@version=6\nstrategy("Parameter qualifiers")\n'
# A whole number has 64 bits, and those generators worked in 32. A control that
# reckons with a setting states its range: what is known to fit has 32 bits still.
_SETTING = "input.int(7, minval = 0, maxval = 9)"


def _pair(name, body, refused_text, accepted_text, token, *, at=None, code="PF-E2080"):
    source = HEADER + dedent(body).lstrip()
    assert refused_text in source
    control = source.replace(refused_text, accepted_text)
    statement = at or refused_text
    lines = source.splitlines()
    line = next(index for index, text in enumerate(lines, 1) if statement in text)
    column = lines[line - 1].rindex(token) + 1
    return pytest.param(source, control, code, (line, column), id=name)


_CASES = [
    _pair(
        "series_builtin_to_simple_function",
        """
        keep(simple int value) => value
        result = keep(time)
        """,
        "keep(time)", "keep(input.int(7))", "time",
    ),
    _pair(
        "series_to_simple_int_method",
        """
        type Counter
            int total = 0
        method record(Counter receiver, simple int amount) =>
            receiver.total := amount
        counter = Counter.new()
        counter.record(time)
        """,
        "counter.record(time)", "counter.record(input.int(7))", "time",
    ),
    _pair(
        "array_field_element_to_simple_function",
        """
        type Ledger
            array<int> values
        keep(simple int amount) => amount
        ledger = Ledger.new(array.new<int>(1, time))
        result = keep(ledger.values.get(0))
        """,
        "keep(ledger.values.get(0))", "keep(input.int(7))", "ledger",
    ),
    _pair(
        "array_field_element_to_simple_method",
        """
        type Ledger
            array<int> values
        method measure(Ledger receiver, simple int amount) =>
            amount + receiver.values.size()
        ledger = Ledger.new(array.new<int>(1, time))
        result = ledger.measure(ledger.values.get(0))
        """,
        "ledger.measure(ledger.values.get(0))",
        f"ledger.measure({_SETTING})", "ledger",
    ),
    _pair(
        "derived_series_to_simple_array_helper",
        f"""
        first(simple int amount) =>
            values = array.from(amount)
            values.get(0)
        base = {_SETTING}
        int shifted = base + bar_index
        result = first(shifted)
        """,
        "base + bar_index", "base + 1", "shifted", at="result = first(shifted)",
    ),
    _pair(
        "named_series_argument",
        """
        keep(simple int amount, int offset = 0) => amount + offset
        result = keep(offset=1, amount=time)
        """,
        "keep(offset=1, amount=time)", f"keep(offset=1, amount={_SETTING})", "time",
    ),
    _pair(
        "named_method_series_argument",
        """
        type Counter
            int total = 0
        method record(Counter receiver, simple int amount, int offset = 0) =>
            receiver.total := amount + offset
        counter = Counter.new()
        counter.record(offset=1, amount=time)
        """,
        "counter.record(offset=1, amount=time)",
        f"counter.record(offset=1, amount={_SETTING})", "time",
    ),
    _pair(
        "explicit_series_literal",
        """
        keep(simple int amount) => amount
        series int amount = 7
        result = keep(amount)
        """,
        "series int amount = 7", "simple int amount = 7", "amount",
        at="result = keep(amount)",
    ),
    _pair(
        "series_alias_reassignment",
        """
        keep(simple int amount) => amount
        int amount = 7
        amount := bar_index
        result = keep(amount)
        """,
        "amount := bar_index", "amount := 8", "amount", at="result = keep(amount)",
    ),
    _pair(
        "series_float_argument",
        """
        keep(simple float amount) => amount
        result = keep(close)
        """,
        "keep(close)", "keep(input.float(7.0))", "close",
    ),
    _pair(
        "series_bool_argument",
        """
        keep(simple bool enabled) => enabled
        result = keep(close > open)
        """,
        "keep(close > open)", "keep(input.bool(true))", "close",
    ),
    _pair(
        "session_flag_to_simple_function",
        """
        keep(simple bool enabled) => enabled
        result = keep(session.ismarket)
        """,
        "keep(session.ismarket)", "keep(input.bool(true))", "session.ismarket",
    ),
    _pair(
        "series_string_argument",
        """
        keep(simple string label) => label
        result = keep(str.tostring(time))
        """,
        "keep(str.tostring(time))", 'keep(input.string("value"))', "str.tostring",
    ),
    _pair(
        "series_to_const_parameter",
        """
        keep(const int amount) => amount
        result = keep(time)
        """,
        "keep(time)", "keep(7)", "time",
    ),
    _pair(
        "series_helper_result",
        """
        echo(int amount) => amount
        keep(simple int amount) => amount
        result = keep(echo(time))
        """,
        "keep(echo(time))", "keep(echo(input.int(7)))", "echo",
    ),
    _pair(
        "forwarded_series_to_simple",
        """
        keep(simple int amount) => amount
        relay(int value) => keep(value)
        result = relay(time)
        """,
        "relay(time)", "relay(input.int(7))", "value",
        at="relay(int value) => keep(value)",
    ),
    _pair(
        "primitive_receiver_simple_parameter",
        """
        method offset(int receiver, simple int amount) => receiver + amount
        int anchor = 1
        result = anchor.offset(time)
        """,
        "anchor.offset(time)", f"anchor.offset({_SETTING})", "time",
    ),
    _pair(
        "tuple_return_qualifier",
        """
        pair(int amount) => [amount, amount + 2]
        keep(simple int amount) => amount
        [first, second] = pair(time)
        result = keep(first)
        """,
        "pair(time)", f"pair({_SETTING})", "first", at="result = keep(first)",
    ),
    _pair(
        "switch_result_qualifier",
        """
        choose(int amount) =>
            switch amount % 2
                0 => amount
                => amount + 1
        keep(simple int amount) => amount
        result = keep(choose(time))
        """,
        "keep(choose(time))", f"keep(choose({_SETTING}))", "choose",
    ),
    _pair(
        "loop_tail_qualifier",
        """
        last(int amount) =>
            for offset = 1 to 3
                amount + offset
        keep(simple int amount) => amount
        result = keep(last(time))
        """,
        "keep(last(time))", f"keep(last({_SETTING}))", "last",
    ),
    _pair(
        "declaration_tail_qualifier",
        """
        echo(int amount) =>
            int returned = amount
        keep(simple int amount) => amount
        result = keep(echo(time))
        """,
        "keep(echo(time))", "keep(echo(input.int(7)))", "echo",
    ),
    _pair(
        "assignment_tail_qualifier",
        """
        echo(int amount) =>
            int returned = 0
            if amount > 0
                returned := amount
            else
                returned := amount + 1
        keep(simple int amount) => amount
        result = keep(echo(time))
        """,
        "keep(echo(time))", f"keep(echo({_SETTING}))", "echo",
    ),
    _pair(
        "request_payload_to_simple",
        """
        keep(simple float amount) => amount
        requested = request.security(syminfo.tickerid, "60", close)
        result = keep(requested)
        """,
        "keep(requested)", "keep(input.float(7.0))", "requested",
    ),
    _pair(
        "simple_call_inside_request",
        """
        keep(simple int amount) => amount
        requested = request.security(syminfo.tickerid, "60", keep(time))
        """,
        "keep(time)", "keep(input.int(7))", "time",
    ),
    _pair(
        "variadic_array_from_keyword",
        """
        values = array.from(arg0=7)
        result = values.get(0)
        """,
        "array.from(arg0=7)", "array.from(7)", "7", code="PF-E2082",
    ),
]


# Callable, parameter, argument rank, and required rank from each authored case.
_QUALIFIER_ARGUMENTS = {
    "series_builtin_to_simple_function": ("keep", "value", "series", "simple"),
    "series_to_simple_int_method": ("Counter.record", "amount", "series", "simple"),
    "array_field_element_to_simple_function": ("keep", "amount", "series", "simple"),
    "array_field_element_to_simple_method": ("Ledger.measure", "amount", "series", "simple"),
    "derived_series_to_simple_array_helper": ("first", "amount", "series", "simple"),
    "named_series_argument": ("keep", "amount", "series", "simple"),
    "named_method_series_argument": ("Counter.record", "amount", "series", "simple"),
    "explicit_series_literal": ("keep", "amount", "series", "simple"),
    "series_alias_reassignment": ("keep", "amount", "series", "simple"),
    "series_float_argument": ("keep", "amount", "series", "simple"),
    "series_bool_argument": ("keep", "enabled", "series", "simple"),
    "session_flag_to_simple_function": ("keep", "enabled", "series", "simple"),
    "series_string_argument": ("keep", "label", "series", "simple"),
    "series_to_const_parameter": ("keep", "amount", "series", "const"),
    "series_helper_result": ("keep", "amount", "series", "simple"),
    "forwarded_series_to_simple": ("keep", "amount", "series", "simple"),
    "primitive_receiver_simple_parameter": ("int.offset", "amount", "series", "simple"),
    "tuple_return_qualifier": ("keep", "amount", "series", "simple"),
    "switch_result_qualifier": ("keep", "amount", "series", "simple"),
    "loop_tail_qualifier": ("keep", "amount", "series", "simple"),
    "declaration_tail_qualifier": ("keep", "amount", "series", "simple"),
    "assignment_tail_qualifier": ("keep", "amount", "series", "simple"),
    "request_payload_to_simple": ("keep", "amount", "series", "simple"),
    "simple_call_inside_request": ("keep", "amount", "series", "simple"),
}


@pytest.mark.parametrize("source,control,code,position", _CASES)
def test_refusals_are_coded_and_located(source, control, code, position, request):
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="strategy.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == code
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "strategy.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == position
    if code == "PF-E2080":
        function_name, name, argument_qualifier, parameter_qualifier = (
            _QUALIFIER_ARGUMENTS[request.node.callspec.id]
        )
        assert diagnostic.args == {
            "function_name": function_name,
            "name": name,
            "argument_qualifier": argument_qualifier,
            "parameter_qualifier": parameter_qualifier,
        }
    elif code == "PF-E2082":
        assert diagnostic.args == {}
        assert diagnostic.message == (
            "Functions that accept a variable number of arguments "
            "cannot accept keyword arguments."
        )
    assert render_diagnostic(code, diagnostic.args) == (
        diagnostic.message, diagnostic.hint,
    )


@pytest.fixture(scope="module")
def reference():
    tree = reference_codegen(CPP_REFERENCE)
    assert tree is not None, f"NOT COMPARED: the C++ reference {CPP_REFERENCE} is unavailable"
    return tree


@pytest.fixture(scope="module")
def identity_reference():
    tree = reference_codegen(IDENTITY_REFERENCE)
    assert tree is not None, f"NOT COMPARED: the C++ reference {IDENTITY_REFERENCE} is unavailable"
    return tree


def _assert_unchanged(source, reference, tmp_path, *, fixture=None):
    if fixture is None:
        pine = tmp_path / "strategy.pine"
        pine.write_text(source, encoding="utf-8")
        before = transpile_json(pine, root=reference)
        assert before["ok"], before
        expected = before["cpp"]
    else:
        expected = without_order_forms(fixture.read_bytes().decode("utf-8"))
    # expectation corrected: a sum that asks whether its numbers are missing -> the plain
    # sum, because a whole number that can be missing is a double now, and every other one
    # is always there (docs/reference/known-codegen-quirks.md, 9).
    expected = without_missing_questions(expected)
    cpp = legacy_tickerid_cpp(transpile(source))
    # Derived, not measured: keep the complete qualifier control outside index checks.
    projected = without_udt_namespace(without_ordered_na_predicate(cpp))
    projected = prior_array_index_checks(projected)
    if "result = first(shifted)\n" in source:
        # expectation corrected: shifted -> shifted asked whether it is missing, because the
        # variable is a double and the parameter an int. A missing number that C++ makes a
        # whole one by itself is another one on each machine.
        asked = prior_integer_casts(integer_store("shifted"))
        projected = require_numeric_hunk(projected, "first(shifted);", f"first({asked});")
    if "Ledger.new(values=na)\n" in source:
        # expectation corrected: the whole text -> the strategy's class, and in it the two
        # places of the field, because a field that can be na is held as every other array
        # that can be na. All of the support for it is another one, and stands before the class.
        holder = "_PFArrayHistoryValue<std::vector<int>>"
        assert f"    {holder} values = {holder}();\n" in projected
        projected, expected = (text[text.index("class GeneratedStrategy : public "):]
                               for text in (projected, expected))
        field = "_pf_udt_Ledger.get(ledger).values"
        projected = require_numeric_hunk(projected, "_PFArrayField<int>()", f"{holder}()")
        projected = require_numeric_hunk(projected, f"(*{field})", f"_pf_array_id({field})")
    if fixture is not None:
        # expectation corrected: int -> double for ``result``, for ``keep`` and for its
        # parameter, because the loop in ``last`` gives na when it makes no pass, and a whole
        # number that can be missing is a double (docs/reference/known-codegen-quirks.md, 9).
        # Nothing narrows it on its way.
        given = 'last(get_input_int("result", 7))'
        for older, today in (
            ("    int result = 0;\n", "    double result = 0.0;\n"),
            ("this->result = 0;\n", "this->result = 0.0;\n"),
            ("    int keep(int amount) {\n", "    double keep(double amount) {\n"),
            (f"keep({prior_integer_casts(integer_store(given))});\n", f"keep({given});\n"),
        ):
            projected = require_numeric_hunk(projected, older, today)
    assert projected == expected


@pytest.mark.parametrize("source,control,code,position", _CASES)
def test_refused_sources_were_accepted_by_reference(
    source, control, code, position, reference, tmp_path,
):
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before


@pytest.mark.parametrize("source,control,code,position", _CASES)
def test_paired_controls_keep_complete_cpp(
        source, control, code, position, identity_reference, tmp_path, request):
    _assert_unchanged(control, identity_reference, tmp_path,
                      fixture=_CONTROL_FIXTURES.get(request.node.callspec.id))


@pytest.mark.parametrize("body", [
    "keep(simple int value) => value\nresult = keep(input.int(7))\n",
    "keep(simple int value) => value\nconst int fixed = 7\nresult = keep(fixed)\n",
    "keep(simple string value) => value\nresult = keep(syminfo.tickerid)\n",
    "keep(simple string value) => value\nresult = keep(session.regular)\n",
    "keep(simple string value) => value\nresult = keep(session.extended)\n",
    "keep(simple int value) => value\nsimple int fixed = 7\nresult = keep(fixed)\n",
    "keep(simple int value) => value\nresult = keep(dayofweek.monday)\n",
    "keep(simple float value) => value\nresult = keep(math.pi)\n",
    "keep(simple bool value) => value\nresult = keep(chart.is_standard)\n",
    "keep(series int value) => value\nresult = keep(time)\n",
    "keep(int value) => value\nresult = keep(time)\n",
    "keep(value) => value\nresult = keep(time)\n",
    "keep(series int value) => value\nsimple int fixed = 7\nresult = keep(fixed)\n",
    """
    type Ledger
        array<int> values
    ledger = Ledger.new(values=na)
    result = bar_index > 3 ? ledger.values.get(0) : 0
    """,
    """
    keep(simple int value) => value
    int amount = time
    echo(simple int amount) => keep(amount)
    result = echo(input.int(7))
    """,
    """
    method measure(array<int> receiver, simple int amount) => receiver.size()
    method measure(array<float> receiver, int amount) => receiver.size() + amount
    values = array.from<float>(1)
    read() => values.measure(time)
    result = read()
    """,
    """
    method measure(array<int> receiver, simple int amount) => receiver.size()
    method measure(array<float> receiver, int amount) => receiver.size() + amount
    values = array.from(1, 2.0)
    read() => values.measure(time)
    result = read()
    """,
])
def test_qualifier_controls_keep_complete_cpp(body, identity_reference, tmp_path):
    _assert_unchanged(HEADER + dedent(body).lstrip(), identity_reference, tmp_path)


def test_an_arm_waits_only_for_the_conditions_up_to_its_own():
    """A switch asks from the top, so what a later arm asks cannot make an
    earlier arm's write differ from bar to bar."""
    source = HEADER + dedent("""
        keep(simple int value) => value
        first = 0
        later = 0
        switch
            true => first := 1
            close > open => later := 2
        result = keep(first) + later
    """).lstrip()
    output = run_emitted_tu(
        transpile(source), per_bar_driver(("result",), closes=(11, 10, 12)),
        opt="-O0", label="conditions of an arm")
    # The first arm on every bar, rising or falling: recorded on TradingView.
    assert per_bar_rows(output, 1, 3) == [(1.0,)] * 3
    with pytest.raises(CompileError) as caught:
        transpile(source.replace("keep(first)", "keep(later)"))
    assert [diagnostic.code for diagnostic in caught.value.diagnostics] == ["PF-E2080"]
