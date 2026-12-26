"""Closed series timeframe choices register independent requested contexts."""

import csv
from pathlib import Path
import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.ast_nodes import BinOp, StringLiteral
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.codegen.timeframe_values import TimeframeValues
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.security_contexts import TIMEFRAME_SOURCES_ANNOTATION
from tests._numeric_expected import int64_store, integer_store, integer_to_double
from tests._private_fixtures import fixture_path
from tests._timeframe_value_cases import CASES as SCALAR_CASES
from tests.test_security_helper_arg_history import _assert_completed, _run_requested


FIXTURES = Path(__file__).parent / "fixtures" / "series_timeframe"
HEADER = '//@version=6\nstrategy("Selected timeframe", currency = currency.NONE)\n'
OUTSIDE_STATE_REASON = (
    "state declared outside the requested expression cannot be replayed by this request; "
    "move the state into a helper used by the requested expression")
CHART_STATE_REASON = (
    "the requested expression requires chart evaluation, which would share its state "
    "between timeframes; use an expression that can run entirely on the requested bars")
UNCOPIED_STATE_REASON = (
    "the requested expression state could not receive a separate copy for each timeframe; "
    "remove unused stateful arguments or simplify the stateful helper")


def source(name):
    return (FIXTURES / f"{name}.pine").read_text(encoding="utf-8")


def registrations(cpp):
    return re.findall(r"^\s*register_security_eval\((.*)\);$", cpp, re.MULTILINE)


def member_body(cpp, signature):
    openings = list(re.finditer(
        rf"^    {re.escape(signature)} \{{\n", cpp, re.MULTILINE))
    assert len(openings) == 1, f"Expected one definition of {signature}"
    start = openings[0].end()
    depth = 1
    # Selector lambdas can use their own indentation. Count braces outside
    # quoted literals and comments so their blocks stay inside the member.
    for token in re.finditer(
            r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{}]""",
            cpp[start:], re.DOTALL):
        if token.group() == "{":
            depth += 1
        elif token.group() == "}":
            depth -= 1
            if depth == 0:
                body = cpp[start:start + token.start()].rstrip(" \t")
                assert body.strip(), f"Expected a nonempty body for {signature}"
                return body
    raise AssertionError(f"Unterminated definition of {signature}")


def chart_body(cpp):
    return member_body(cpp, "void on_source_bar(const Bar& bar) override")


def requested_body(cpp, sec_id):
    return member_body(
        cpp, f"void _eval_security_{sec_id}(const Bar& bar, bool is_complete)")


def assert_selection_tail(cpp, *branches):
    # Each site is compared in order, followed immediately by the stop and close.
    expected = [f"    {branch}" for branch in branches]
    expected.extend((
        '    _PF_ENGINE_INVARIANT("Requested timeframe matched no registered timeframe", std::logic_error);',
        "}())",
    ))
    assert "\n".join(expected) in cpp


def export_rows(name):
    with fixture_path(FIXTURES / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def test_body_helpers_extract_complete_members_without_neighboring_methods():
    cpp = r"""class ExtractionSample {
    void preceding_member() {
        preceding_counter += 1;
    }
    void on_source_bar(const Bar& bar) override {
        chart_counter += 1;
        selected_result = ([&]() {
    if (chart_counter > 0) {
        return chart_counter;
    }
    return 0;
}());
        const char* message_text = "a brace } and an escaped quote \" {";
        const char brace_character = '}';
        // } must not close the member.
        /* { Neither should a block comment's brace. */
        chart_snapshot = chart_counter;
    }
    void _eval_security_0(const Bar& bar, bool is_complete) {
        if (is_complete) {
            requested_counter_alpha += 1;
        }
        requested_result_alpha = requested_counter_alpha;
    }
    void _eval_security_1(const Bar& bar, bool is_complete) {
        requested_counter_beta += 1;
        requested_result_beta = requested_counter_beta;
    }
    void following_member() {
        following_counter += 1;
    }
};
"""
    assert chart_body(cpp) == r"""        chart_counter += 1;
        selected_result = ([&]() {
    if (chart_counter > 0) {
        return chart_counter;
    }
    return 0;
}());
        const char* message_text = "a brace } and an escaped quote \" {";
        const char brace_character = '}';
        // } must not close the member.
        /* { Neither should a block comment's brace. */
        chart_snapshot = chart_counter;
"""
    assert requested_body(cpp, 0) == """        if (is_complete) {
            requested_counter_alpha += 1;
        }
        requested_result_alpha = requested_counter_alpha;
"""
    assert requested_body(cpp, 1) == """        requested_counter_beta += 1;
        requested_result_beta = requested_counter_beta;
"""


@pytest.mark.parametrize("cpp", (
    "class ExtractionSample {};\n",
    "    void on_source_bar(const Bar& bar) override {\n        chart_counter += 1;\n",
    "    void on_source_bar(const Bar& bar) override {\n    }\n",
    "    void on_source_bar(const Bar& bar) override {\n        chart_counter += 1;\n    }\n"
    "    void on_source_bar(const Bar& bar) override {\n        chart_counter += 2;\n    }\n",
))
def test_chart_body_rejects_missing_unterminated_empty_or_duplicate_members(cpp):
    with pytest.raises(AssertionError):
        chart_body(cpp)


@pytest.mark.parametrize("persistent", ("", "var ", "varip "))
def test_timeframe_writes_contribute_values_without_replaying_the_chart(persistent):
    pine = (HEADER + f'{persistent}string chosen_tf = "240"\n'
            'chosen_tf := close > open ? "240" : "1440"\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, bar_index)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "240", input_tf_, false, false',
        '1, "1440", input_tf_, false, false',
    ]
    configure = member_body(cpp, "void configure_security_evaluators() override")
    assert "current_bar_" not in configure
    assert "const std::string _pf_selected_tf = chosen_tf" in chart_body(cpp)


@pytest.mark.parametrize("modulus", (2, 3, 5))
def test_integer_remainder_closes_a_computed_timeframe_inventory(modulus):
    pine = (HEADER
            + f'chosen_tf = str.tostring((bar_index % {modulus} + 1) * 120)\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, bar_index)\n'
            'plot(got_v)\n')
    assert registrations(transpile(pine)) == [
        f'{index}, "{(index + 1) * 120}", input_tf_, false, false'
        for index in range(modulus)
    ]


@pytest.mark.parametrize("name,timeframes", (
    ("if-price", ("240", "1D")),
    ("ternary-price", ("240", "1D")),
    ("if-parity", ("240", "1D")),
    ("hour-if-price", ("60", "240")),
    ("hour-if-parity", ("60", "240")),
    ("hour-ternary-price", ("60", "240")),
    ("sma-parity", ("60", "240")),
    ("history-parity", ("60", "240")),
))
def test_each_literal_arm_registers_independently(name, timeframes):
    # Arm traversal retains source order; each site gets one literal timeframe.
    cpp = transpile(source(name))
    assert registrations(cpp) == [
        f'{i}, "{tf}", input_tf_, false, false'
        for i, tf in enumerate(timeframes)
    ]
    assert all("current_bar_" not in line for line in registrations(cpp))
    assert "void _eval_security_0(" in cpp
    assert "void _eval_security_1(" in cpp


@pytest.mark.parametrize("name,first,second", (
    pytest.param("counter-selected", "1D", "240", id="counter"),
    pytest.param("ternary-price", "240", "1D", id="ternary"),
    pytest.param("loop-selected", "1D", "240", id="loop"),
))
def test_series_timeframe_registration_marks_each_arm(name, first, second):
    cpp = transpile(source(name))
    setup = member_body(cpp, "void configure_security_evaluators() override")
    arms = registrations(setup)
    expected = [f'{i}, "{tf}", input_tf_, false, false' for i, tf in enumerate((first, second))]
    assert arms == expected, f"NOT COMPARED: expected registrations {expected}, got {arms}"
    assert setup.splitlines() == [
        "        security_eval_states_.clear();",
        f'        register_security_eval(0, "{first}", input_tf_, false, false);',
        "        mark_security_series_selected(0);",
        f'        register_security_eval(1, "{second}", input_tf_, false, false);',
        "        mark_security_series_selected(1);",
    ]


def test_fixed_timeframe_keeps_its_cpp_bytes_and_has_no_series_mark():
    from tests._e2e import reference_codegen, transpile_json
    from tests._legacy_cpp import legacy_tickerid_cpp

    base = reference_codegen("1936fd649445612e4f6993b6309aade38c1c17c1")
    assert base is not None, "NOT COMPARED: expected codegen 1936fd64, got no checkout"
    path = FIXTURES / "fixed-selection-name.pine"
    before, after = transpile_json(path, base), transpile_json(path)
    assert before["ok"] and after["ok"], (
        f"NOT COMPARED: base {before['diagnostics']}, current {after['diagnostics']}")
    cpp = after["cpp"]
    assert registrations(cpp) == ['0, "240", input_tf_, false, false']
    setup = member_body(cpp, "void configure_security_evaluators() override")
    assert "mark_security_series_selected(" not in setup
    assert legacy_tickerid_cpp(cpp).encode() == before["cpp"].encode()


def test_lower_timeframe_arrays_mark_each_selected_arm_and_runtime_cursor():
    pine = (HEADER
            + 'chosen_tf = close > open ? "1" : "5"\n'
            'parts_v = request.security_lower_tf(syminfo.tickerid, chosen_tf, close)\n'
            'open_tf = str.tostring(1 + bar_index)\n'
            'more_v = request.security_lower_tf(syminfo.tickerid, open_tf, close)\n'
            'plot(array.size(parts_v) + array.size(more_v))\n')
    cpp = transpile(pine)
    sites = re.findall(r"register_security_lower_tf_eval\((\d+),", cpp)
    calls = len(sites)
    templates = cpp.count(" : pineforge::RuntimeContextEvaluator {")
    assert (calls, templates) == (2, 1), (
        f"NOT COMPARED: expected 2 array registrations and 1 template, got {calls} and {templates}")
    assert re.findall(r"mark_security_series_selected\((\d+)\);", cpp) == sites
    assert cpp.count("cursor.series_selected_timeframe = true;") == templates


def test_static_and_runtime_series_requests_compile_with_the_engine_members():
    from tests._compile import compile_cpp

    pine = (HEADER + 'chosen_tf = close > open ? "1D" : "240"\n'
            'mark_security_series_selected = request.security(syminfo.tickerid, chosen_tf, bar_index)\n'
            'open_tf = str.tostring(1 + bar_index)\n'
            'other_bar = request.security(syminfo.tickerid, open_tf, bar_index)\n'
            'plot(mark_security_series_selected + other_bar)\n')
    compile_cpp(transpile(pine), label="series-timeframe-engine-members")


@pytest.mark.parametrize("name,condition", (
    ("if-price", "auto _pna_l = (current_bar_.close); auto _pna_r = (current_bar_.open);"),
    ("ternary-price", "auto _pna_l = (current_bar_.close); auto _pna_r = (current_bar_.open);"),
    ("if-parity", "std::fmod((double)(pine_bar_index()), (double)(2))"),
))
def test_chart_selection_reads_the_authored_timeframe_once(name, condition):
    # The normal chart assignment computes the condition; the request reads
    # that string once and chooses its independently updated arm's result.
    body = chart_body(transpile(source(name)))
    assert condition in body
    selected = re.search(
        r"const std::string _pf_selected_tf = ([^;]+);", body)
    assert selected is not None and "pick_tf" in selected.group(1)
    assert_selection_tail(
        body,
        'if (_pf_selected_tf == "240") return _req_sec_0;',
        'if (_pf_selected_tf == "1D") return _req_sec_1;',
    )
    assert body.index(condition) < selected.start()


@pytest.mark.parametrize("selection", (
    'close > open ? "75" : "180"',
    'if close > open\n        "75"\n    else\n        "180"',
    'switch close > open\n        true => "75"\n        => "180"',
))
@pytest.mark.parametrize("scope", ("block", "function"))
@pytest.mark.parametrize("lower_tf", (False, True))
def test_local_alias_registers_exact_declaration_arms(selection, scope, lower_tf):
    # The same-spelled global must contribute neither its input nor its arms.
    setup = 'chosen_local = input.timeframe("2D", "Outer frame")\n'
    request_name = "security_lower_tf" if lower_tf else "security"
    local = ('    chosen_local = ' + selection + '\n'
             '    alias_local = chosen_local\n'
             f'    got_local = request.{request_name}(syminfo.tickerid, alias_local, close)\n')
    result = "array.size(got_local)" if lower_tf else "got_local"
    if scope == "function":
        pine = (HEADER + setup + 'read_local() =>\n' + local
                + f'    {result}\nplot(read_local())\n')
    else:
        pine = (HEADER + setup + 'if bar_index > 0\n' + local
                + f'    strategy.entry("Long", strategy.long, qty = {result})\n')
    cpp = transpile(pine)
    if lower_tf:
        assert re.findall(
            r"^\s*register_security_lower_tf_eval\((.*)\);$", cpp, re.MULTILINE
        ) == ['0, "75", input_tf_', '1, "180", input_tf_']
    else:
        assert registrations(cpp) == [
            '0, "75", input_tf_, false, false',
            '1, "180", input_tf_, false, false',
        ]
    assert re.search(
        r"const std::string _pf_selected_tf = [^;\n]*alias_local(?:\[0\])?;",
        cpp)
    result_prefix = "_req_sec_lower_tf_" if lower_tf else "_req_sec_"
    assert_selection_tail(
        cpp,
        f'if (_pf_selected_tf == "75") return {result_prefix}0;',
        f'if (_pf_selected_tf == "180") return {result_prefix}1;',
    )


@pytest.mark.parametrize("lower_tf", (False, True))
def test_fixed_local_name_registers_what_its_block_gives_it(lower_tf):
    # The global of the same name asks for two days.
    request_name = "security_lower_tf" if lower_tf else "security"
    result = "array.size(got_local)" if lower_tf else "got_local"
    cpp = transpile(HEADER + 'chosen_local = "2D"\nif bar_index > 0\n'
                    '    chosen_local = "75"\n'
                    f'    got_local = request.{request_name}(syminfo.tickerid, chosen_local, close)\n'
                    f'    strategy.entry("Long", strategy.long, qty = {result})\n')
    row, = re.findall(rf"^\s*register_{request_name}_eval\((.*)\);$", cpp, re.MULTILINE)
    assert '"75"' in row and "2D" not in row


def test_sibling_local_aliases_keep_distinct_arm_sets():
    pine = (HEADER
            + 'if close > open\n'
            '    chosen_local = volume > 0 ? "75" : "180"\n'
            '    got_local = request.security(syminfo.tickerid, chosen_local, close)\n'
            '    strategy.entry("First", strategy.long, qty = got_local)\n'
            'if close < open\n'
            '    chosen_local = volume > 0 ? "30" : "2D"\n'
            '    got_local = request.security(syminfo.tickerid, chosen_local, open)\n'
            '    strategy.entry("Second", strategy.long, qty = got_local)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, false, false',
        '1, "30", input_tf_, false, false',
        '2, "180", input_tf_, false, false',
        '3, "2D", input_tf_, false, false',
    ]
    assert_selection_tail(
        cpp,
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_2;',
    )
    assert_selection_tail(
        cpp,
        'if (_pf_selected_tf == "30") return _req_sec_1;',
        'if (_pf_selected_tf == "2D") return _req_sec_3;',
    )


def test_request_in_loop_selects_at_each_iteration_before_retaining_last_value():
    pine = (HEADER + 'got_v = 0.0\n'
            'for step_idx = 0 to 1\n'
            '    pick_tf = if step_idx > 0\n'
            '        "240"\n    else\n        "1D"\n'
            '    got_v := request.security(syminfo.tickerid, pick_tf, bar_index)\n'
            'qty_v = 1 + int(got_v) % 5\n'
            'if bar_index > 6 and bar_index % 7 == 3\n'
            '    strategy.entry("Long", strategy.long, qty = qty_v)\n'
            'if bar_index > 6 and bar_index % 7 == 5\n'
            '    strategy.close("Long")\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "240", input_tf_, false, false',
        '1, "1D", input_tf_, false, false',
    ]
    setup = cpp.split("void configure_security_evaluators()", 1)[1].split(
        "\n    }\n", 1)[0]
    assert "pick_tf" not in setup and "step_idx" not in setup
    body = chart_body(cpp)
    selected = re.search(
        r"const std::string _pf_selected_tf = pick_tf(?:\[0\])?;", body)
    assert selected is not None
    assert body.index("for (") < selected.start() < body.index("qty_v")
    assert_selection_tail(
        body,
        'if (_pf_selected_tf == "240") return _req_sec_0;',
        'if (_pf_selected_tf == "1D") return _req_sec_1;',
    )
    for sec_id in (0, 1):
        assert f"_req_sec_{sec_id} = " in cpp
        assert f"void _eval_security_{sec_id}(" in cpp


@pytest.mark.parametrize("payload,element_type", (
    ("close", "double"), ("bar_index", "int"), ("close > open", "bool"),
))
@pytest.mark.parametrize("request_form", ("positional", "keyword"))
def test_lower_timeframe_array_selects_independent_accumulators(
        payload, element_type, request_form):
    arguments = f"syminfo.tickerid, pick_tf, {payload}"
    if request_form == "keyword":
        arguments = f"expression = {payload}, timeframe = pick_tf, symbol = syminfo.tickerid"
    pine = (HEADER + 'pick_tf = close > open ? "30" : "15"\n'
            + f'parts_v = request.security_lower_tf({arguments})\n'
            'qty_v = 1 + array.size(parts_v) % 5\n'
            'if bar_index > 6 and bar_index % 7 == 3\n'
            '    strategy.entry("Long", strategy.long, qty = qty_v)\n'
            'if bar_index > 6 and bar_index % 7 == 5\n'
            '    strategy.close("Long")\n')
    cpp = transpile(pine)
    assert re.findall(
        r"^\s*register_security_lower_tf_eval\((.*)\);$", cpp, re.MULTILINE
    ) == ['0, "30", input_tf_', '1, "15", input_tf_']
    assert registrations(cpp) == []
    body = chart_body(cpp)
    assert re.search(
        r"const std::string _pf_selected_tf = pick_tf(?:\[0\])?;", body)
    assert_selection_tail(
        body,
        'if (_pf_selected_tf == "30") return _req_sec_lower_tf_0;',
        'if (_pf_selected_tf == "15") return _req_sec_lower_tf_1;',
    )
    for sec_id in (0, 1):
        assert f"std::vector<{element_type}> _req_sec_lower_tf_{sec_id}{{}};" in cpp
        assert (
            f"if (security_lower_tf_sub_bar_index({sec_id}) == 0)"
            f" _req_sec_lower_tf_{sec_id}.clear();"
        ) in cpp
        assert f"_req_sec_lower_tf_{sec_id}.push_back(" in cpp
        assert f"case {sec_id}: _eval_security_{sec_id}(" in cpp


def test_loop_local_lower_timeframe_alias_selects_each_iterations_array():
    pine = (HEADER + 'got_count = 0\n'
            'for sample_index = 0 to 1\n'
            '    chosen_local = sample_index > 0 ? "30" : "15"\n'
            '    alias_local = chosen_local\n'
            '    parts_local = request.security_lower_tf(syminfo.tickerid, alias_local, close)\n'
            '    got_count := array.size(parts_local)\n'
            'strategy.entry("Long", strategy.long, qty = got_count + 1)\n')
    cpp = transpile(pine)
    assert re.findall(
        r"^\s*register_security_lower_tf_eval\((.*)\);$", cpp, re.MULTILINE
    ) == ['0, "30", input_tf_', '1, "15", input_tf_']
    setup = cpp.split("void configure_security_evaluators()", 1)[1].split(
        "\n    }\n", 1)[0]
    assert "sample_index" not in setup and "alias_local" not in setup
    body = chart_body(cpp)
    selected = re.search(
        r"const std::string _pf_selected_tf = alias_local(?:\[0\])?;", body)
    assert selected is not None and body.index("for (") < selected.start()
    assert_selection_tail(
        body,
        'if (_pf_selected_tf == "30") return _req_sec_lower_tf_0;',
        'if (_pf_selected_tf == "15") return _req_sec_lower_tf_1;',
    )


@pytest.mark.parametrize("lower_tf", (False, True))
def test_local_open_timeframe_arm_registers_only_when_reached(lower_tf):
    request_name = "security_lower_tf" if lower_tf else "security"
    pine = (HEADER + 'if bar_index > 0\n'
            '    chosen_local = close > open ? str.tostring(bar_index) : "15"\n'
            f'    got_local = request.{request_name}(syminfo.tickerid, chosen_local, close)\n'
            '    strategy.entry("Long", strategy.long)\n')
    cpp = transpile(pine)
    assert "runtime_contexts().enable_history();" in cpp
    assert "_runtime_request_0(chosen_local" in chart_body(cpp)
    assert not registrations(cpp)
    setup = member_body(cpp, "void configure_security_evaluators() override")
    assert "get_or_create" not in setup
    assert "service.get_or_create" in cpp


@pytest.mark.parametrize("name", ("explicit-price", "explicit-parity",
                                 "hour-fixed-fast", "hour-fixed-slow"))
def test_fixed_requests_keep_the_original_emission_path(name, monkeypatch):
    # Preservation pin, green before and after: disabling only the new
    # expansion hook recreates the unchanged fixed-timeframe emitter.
    pine = source(name)
    actual = transpile(pine)
    with monkeypatch.context() as previous:
        previous.setattr(CodeGen, "_expand_security_series_timeframes",
                         lambda self: None, raising=False)
        assert actual == transpile(pine)
    assert "_pf_selected_tf" not in actual


@pytest.mark.parametrize("setup,tf", (
    ("", '"75"'),
    ('chosen_tf = input.timeframe("90", "Frame")\n', "chosen_tf"),
    ('const string chosen_tf = "2D"\n', "chosen_tf"),
    ("", "timeframe.period"),
    ('chosen_tf = input.bool(true) ? "90" : "180"\n', "chosen_tf"),
    ('chosen_tf = if input.bool(true)\n    "90"\nelse\n    "180"\n', "chosen_tf"),
    ('chosen_tf = switch input.bool(true)\n    true => "90"\n    => "180"\n',
     "chosen_tf"),
    ('choose_mode() => true\n'
     'chosen_tf = choose_mode() ? "90" : "180"\n', "chosen_tf"),
    ('choose_mode() => input.bool(true)\n'
     'chosen_tf = if choose_mode()\n    string saved_tf = "90"\n'
     '    saved_tf\nelse\n    "180"\n', "chosen_tf"),
))
def test_setup_timeframes_are_byte_identical_without_expansion(setup, tf, monkeypatch):
    # Preservation pin: the setup proof admits every condition, so expansion
    # adds neither sites nor text nor counter allocations. The order condition
    # keeps the request live for every row, including direct input conditions.
    pine = (HEADER + setup
            + f"got_v = request.security(syminfo.tickerid, {tf}, close)\n"
            + 'if got_v > close\n    strategy.entry("Long", strategy.long)\n')
    actual = transpile(pine)
    with monkeypatch.context() as previous:
        previous.setattr(CodeGen, "_expand_security_series_timeframes",
                         lambda self: None, raising=False)
        assert actual == transpile(pine)
    # Count call openings because setup-time lambdas can span multiple lines.
    assert actual.count("register_security_eval(") == 1


@pytest.mark.parametrize("selection", (
    'close > open ? "75" : (volume > 0 ? "180" : "2D")',
    'if close > open\n    "75"\nelse\n    if volume > 0\n        "180"\n    else\n        "2D"',
    'switch\n    close > open => "75"\n    volume > 0 => "180"\n    => "2D"',
    'switch bar_index % 3\n    0 => "75"\n    1 => "180"\n    => "2D"',
    'if close > open\n    arm_tf = "75"\n    arm_tf\nelse\n'
    '    arm_tf = volume > 0 ? "180" : "2D"\n    arm_tf',
    'if close > open\n    string arm_tf = "75"\n    arm_tf\nelse\n'
    '    string arm_tf = volume > 0 ? "180" : "2D"\n    arm_tf',
))
def test_nested_selections_and_statement_prefixes_have_a_closed_arm_set(selection):
    # Flattening only the arm inventory yields three sites; chart execution
    # still uses the authored selection, including its local declarations.
    pine = (HEADER + "chosen_tf = " + selection
            + "\ngot_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n")
    cpp = transpile(pine)
    assert registrations(cpp) == [
        f'{i}, "{tf}", input_tf_, false, false'
        for i, tf in enumerate(("75", "180", "2D"))
    ]
    assert "const std::string _pf_selected_tf = " in chart_body(cpp)
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_1;',
        'if (_pf_selected_tf == "2D") return _req_sec_2;',
    )


def test_repeated_arms_share_one_site_without_collapsing_other_sites():
    # The alias and the repeated literal denote one arm; the fixed request's
    # original ID remains 1, so the new second arm receives ID 2.
    pine = (HEADER + 'const string slow_tf = "180"\n'
            'chosen_tf = close > open ? "75" : (volume > 0 ? slow_tf : "180")\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'fixed_v = request.security(syminfo.tickerid, "30", open)\n'
            'plot(got_v + fixed_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, false, false',
        '1, "30", input_tf_, false, false',
        '2, "180", input_tf_, false, false',
    ]
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_2;',
    )


def test_identical_series_arms_compare_the_single_registered_site():
    # Deduplication keeps site 0; even its sole return requires a match before the stop.
    pine = (HEADER + 'chosen_tf = close > open ? "75" : "75"\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == ['0, "75", input_tf_, false, false']
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "75") return _req_sec_0;',
    )


def test_inline_selection_preserves_the_chart_condition_and_merge_flags():
    # The argument is evaluated once inside the selector, retaining its lazy
    # ternary and the same lookahead/gaps arguments on both registrations.
    pine = (HEADER
            + 'got_v = request.security(syminfo.tickerid, close > open ? "75" : "180", '
            'close, gaps = barmerge.gaps_on, lookahead = barmerge.lookahead_on)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, true, true',
        '1, "180", input_tf_, true, true',
    ]
    assert re.search(
        r"const std::string _pf_selected_tf = .*current_bar_\.close.*"
        r'current_bar_\.open.*\? \(std::string\("75"\)\) : \(std::string\("180"\)\)',
        chart_body(cpp))
    assert 'if (_pf_selected_tf == "75") return _req_sec_0;' in chart_body(cpp)


def test_selection_temporary_does_not_shadow_a_script_binding():
    # The authored timeframe uses the preferred temporary's spelling; the
    # generated binding must differ so its initializer reads that timeframe.
    pine = (HEADER + '_pf_selected_tf = close > open ? "75" : "180"\n'
            'got_v = request.security(syminfo.tickerid, _pf_selected_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert re.search(
        r"const std::string _pf_selected_tf_ = [^;]*_pf_selected_tf",
        chart_body(cpp))
    assert 'if (_pf_selected_tf_ == "75") return _req_sec_0;' in chart_body(cpp)


def test_inputs_constants_and_timeframe_members_resolve_only_at_registration():
    # The input alias, literal constant and chart period are closed leaves;
    # only their selection depends on the current chart bar.
    pine = (HEADER + 'input_tf = input.timeframe("75", "Frame")\n'
            'const string slow_tf = "2D"\n'
            'chosen_tf = close > open ? input_tf : '
            '(volume > 0 ? slow_tf : timeframe.period)\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    lines = registrations(cpp)
    assert len(lines) == 3
    assert 'get_input_string("Frame", std::string("75"))' in lines[0]
    assert lines[1] == '1, "2D", input_tf_, false, false'
    assert lines[2] == '2, script_tf_, input_tf_, false, false'
    assert all("current_bar_" not in line for line in lines)


@pytest.mark.parametrize("setup,arm,expected_tf", (
    ('tf_slow = input.timeframe("240", "Slow frame")\n', "tf_slow",
     'get_input_string("Slow frame", std::string("240"))'),
    ("", "timeframe.period", "script_tf_"),
    ('const string tf_slow = "240"\n', "tf_slow", '"240"'),
    ("", '"240"', '"240"'),
))
@pytest.mark.parametrize("arm_first", (True, False))
def test_select_compares_the_registered_expression_for_each_arm_kind(
        setup, arm, expected_tf, arm_first):
    # Resolution supplies the same input read, chart member or quoted string
    # to registration and comparison; reversing arms also checks each last site.
    arms = (arm, '"60"') if arm_first else ('"60"', arm)
    expected_tfs = (expected_tf, '"60"') if arm_first else ('"60"', expected_tf)
    pine = (HEADER + setup
            + f'chosen_tf = close > open ? {arms[0]} : {arms[1]}\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    lines = registrations(cpp)
    assert len(lines) == 2
    body = chart_body(cpp)
    branches = []
    for sec_id, expected in enumerate(expected_tfs):
        registered = re.fullmatch(
            rf"{sec_id}, (.*), input_tf_, false, false", lines[sec_id])
        condition = f"_pf_selected_tf == {expected}"
        comparison_pattern = r"_pf_selected_tf == (.*)"
        if expected == "script_tf_":
            # expectation corrected: the two texts -> their spelling with a number, because
            # TradingView, recorded, gives a single day, week or month its number.
            condition = ("(_pf_selected_tf.empty() || ::_pf_period_text(_pf_selected_tf)"
                         " == ::_pf_period_text(script_tf_))")
            comparison_pattern = (r"\(_pf_selected_tf\.empty\(\) \|\| ::_pf_period_text\("
                                  r"_pf_selected_tf\) == ::_pf_period_text\((.*)\)\)")
        compared = re.search(
            rf"^    if \({comparison_pattern}\) return _req_sec_{sec_id};$",
            body, re.MULTILINE)
        assert registered is not None
        assert compared is not None
        assert registered.group(1) == compared.group(1) == expected
        branches.append(f"if ({condition}) return _req_sec_{sec_id};")
    assert_selection_tail(body, *branches)


@pytest.mark.parametrize("expression", (
    '"7" + "5"',
    'str.format("{0}", 75)',
    'frame_name()',
))
@pytest.mark.parametrize("template", (
    'close > open ? {arm} : "180"\n',
    'if close > open\n    {arm}\nelse\n    "180"\n',
    'switch close > open\n    true => {arm}\n    => "180"\n',
))
def test_computed_constant_arms_register_their_values(expression, template):
    pine = (HEADER + 'frame_name() => "75"\n'
            + 'tf_v = ' + template.format(arm=expression)
            + 'got_v = request.security(syminfo.tickerid, tf_v, close)\nplot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, false, false',
        '1, "180", input_tf_, false, false',
    ]
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_1;',
    )
    assert re.search(r"const std::string _pf_selected_tf = [^;]*tf_v",
                     chart_body(cpp))


@pytest.mark.parametrize("setup,expression,timeframes", (
    ("", 'close > open ? "2" + "40" : "1" + "D"', ("240", "1D")),
    ('minutes_v = close > open ? 240 : 1440\n',
     'str.tostring(minutes_v)', ("240", "1440")),
    ('minutes_v = close > open ? 240 : 1440\n',
     'str.tostring(value = minutes_v)', ("240", "1440")),
    ('minutes_v = close > open ? 240.0 : 1440.0\n',
     'str.tostring(minutes_v)', ("240", "1440")),
    ("", 'str.tostring((close > open ? 4 : 24) * 60)', ("240", "1440")),
    ("", 'str.tostring((close > open ? 480 : 2880) / 2)', ("240", "1440")),
    ("", 'str.format("{0}", close > open ? 75 : 180)', ("75", "180")),
    ("", '(close > open ? "2" : "1") + (volume > 0 ? "40" : "D")',
     ("240", "2D", "140", "1D")),
    ('frame_text(int amount_v) => str.tostring(amount_v)\n'
     'minutes_v = close > open ? 240 : 1440\n',
     'frame_text(minutes_v)', ("240", "1440")),
    ('frame_text(int amount_v) => str.tostring(amount_v)\n'
     'minutes_v = close > open ? 240 : 1440\n',
     'frame_text(amount_v = minutes_v)', ("240", "1440")),
    ('frame_text() => close > open ? "240" : "1D"\n',
     'frame_text()', ("240", "1D")),
    ('frame_text() =>\n    if close > open\n        "2" + "40"\n'
     '    else\n        "1" + "D"\n',
     'frame_text()', ("240", "1D")),
    ('frame_text() =>\n    switch close > open\n'
     '        true => "2" + "40"\n        => "1" + "D"\n',
     'frame_text()', ("240", "1D")),
    ('join_text(string first_piece, string last_piece) =>\n'
     '    string joined_piece = first_piece + last_piece\n    joined_piece\n',
     'join_text(close > open ? "2" : "1", "D")', ("2D", "1D")),
    ('join_text(string first_piece, string last_piece = "D") =>\n'
     '    first_piece + last_piece\n',
     'join_text(close > open ? "2" : "1")', ("2D", "1D")),
    ('amount_v = 15\n'
     'frame_text(int amount_v) => str.tostring(amount_v)\n'
     'minutes_v = close > open ? 240 : 1440\n',
     'frame_text(minutes_v)', ("240", "1440")),
    ('base_piece = "2"\n'
     'frame_text() =>\n    first_piece = base_piece\n'
     '    string base_piece = "1"\n    first_piece + "D"\n',
     'close > open ? frame_text() : "1D"', ("2D", "1D")),
    ('frame_text() => "2" + "40"\n',
     'close > open ? frame_text() : "240"', ("240",)),
))
def test_values_beneath_pure_operations_register_every_possible_result(
        setup, expression, timeframes):
    pine = (HEADER + setup + f'chosen_tf = {expression}\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        f'{index}, "{value}", input_tf_, false, false'
        for index, value in enumerate(timeframes)
    ]
    body = chart_body(cpp)
    assert re.search(r"const std::string _pf_selected_tf = [^;]*chosen_tf", body)
    assert_selection_tail(body, *(
        f'if (_pf_selected_tf == "{value}") return _req_sec_{index};'
        for index, value in enumerate(timeframes)
    ))
    assert all("current_bar_" not in line for line in registrations(cpp))


@pytest.mark.parametrize("lower_tf", (False, True))
def test_setup_controlled_block_can_gain_a_closed_computed_arm(lower_tf):
    # A setup-only selector does not make its arm's price-dependent value
    # fixed. Successful finite-value interpretation must extend the old setup
    # proof even though that proof refuses the arm's chart read.
    request_name = "security_lower_tf" if lower_tf else "security"
    result = "array.size(got_v)" if lower_tf else "got_v"
    pine = (HEADER + 'pick_v = input.bool(true)\n'
            'tf_v = if pick_v\n'
            '    amount_v = close > open ? 75 : 180\n'
            '    str.tostring(amount_v)\n'
            'else\n    "30"\n'
            f'got_v = request.{request_name}(syminfo.tickerid, tf_v, close)\n'
            f'plot({result})\n')
    cpp = transpile(pine)
    if lower_tf:
        assert re.findall(
            r"^\s*register_security_lower_tf_eval\((.*)\);$", cpp, re.MULTILINE
        ) == ['0, "75", input_tf_', '1, "180", input_tf_', '2, "30", input_tf_']
    else:
        assert registrations(cpp) == [
            '0, "75", input_tf_, false, false',
            '1, "180", input_tf_, false, false',
            '2, "30", input_tf_, false, false',
        ]
    result_prefix = "_req_sec_lower_tf_" if lower_tf else "_req_sec_"
    assert_selection_tail(
        chart_body(cpp),
        f'if (_pf_selected_tf == "75") return {result_prefix}0;',
        f'if (_pf_selected_tf == "180") return {result_prefix}1;',
        f'if (_pf_selected_tf == "30") return {result_prefix}2;',
    )


@pytest.mark.parametrize("version", (5, 6))
def test_imported_pure_string_helper_has_the_same_value_inventory(version):
    libraries = {"pftest/FrameText/1": (
        f'//@version={version}\nlibrary("FrameText")\n'
        'export frame_text(int amount_v) => str.tostring(amount_v)\n'
    )}
    pine = (HEADER + 'import pftest/FrameText/1 as frames_lib\n'
            'minutes_v = close > open ? 240 : 1440\n'
            'chosen_tf = frames_lib.frame_text(minutes_v)\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine, libraries=libraries)
    assert registrations(cpp) == [
        '0, "240", input_tf_, false, false',
        '1, "1440", input_tf_, false, false',
    ]
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "240") return _req_sec_0;',
        'if (_pf_selected_tf == "1440") return _req_sec_1;',
    )


@pytest.mark.parametrize("version", (5, 6))
def test_imported_ternary_supplies_a_timeframe_helper_argument(version):
    # The local helper evaluates its arguments through the fallback walk.
    # Only the ternary comes from the library, not the helper definition.
    libraries = {"pftest/Periods/1": (
        f'//@version={version}\nlibrary("Periods")\n'
        'export const int UNIT = true ? 60 : 30\n'
    )}
    pine = (HEADER + 'import pftest/Periods/1 as periods\n'
            'minutes(int unit, int n) => str.tostring(unit * n)\n'
            'chosen_tf = minutes(periods.UNIT, close > open ? 1 : 4)\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    assert registrations(transpile(pine, libraries=libraries)) == [
        '0, "60", input_tf_, false, false',
        '1, "240", input_tf_, false, false',
    ]


@pytest.mark.parametrize("expression", (
    'str.tostring(bar_index)',
    'unknown_frame',
))
@pytest.mark.parametrize("kind,template,line,column", (
    ("ternary", 'close > open ? {arm} : "180"\n', 4, 23),
    ("if", 'if close > open\n    {arm}\nelse\n    "180"\n', 5, 5),
    ("switch", 'switch close > open\n    true => {arm}\n    => "180"\n', 5, 13),
))
def test_computed_string_arm_uses_runtime_values_and_unknown_reads_still_refuse(
        expression, kind, template, line, column):
    pine = (HEADER + 'frame_name() => "75"\n'
            + 'tf_v = ' + template.format(arm=expression)
            + 'got_v = request.security(syminfo.tickerid, tf_v, close)\nplot(got_v)\n')
    if expression != "unknown_frame":
        cpp = transpile(pine)
        assert "_runtime_request_0(tf_v" in chart_body(cpp)
        assert not registrations(cpp)
        return
    with pytest.raises(CompileError) as caught:
        transpile(pine)
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.code == "PF-E3111"
    assert diagnostic.level == Level.ERROR
    assert diagnostic.phase == Phase.CODEGEN
    assert diagnostic.args == {"reason": "the timeframe set is not closed at compile time"}
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


@pytest.mark.parametrize("setup,expression", (
    ("", "str.tostring(bar_index)"),
    ("", 'str.tostring(close > open ? 75.25 : 180.0)'),
    ("", 'str.tostring(close > open ? 75 : 180, "#.0")'),
    ("", """str.format("'{0}'", close > open ? 75 : 180)"""),
    ('minutes_v = close > open ? 240 : 1440\nminutes_v := bar_index\n',
     'str.tostring(minutes_v)'),
    ('frame_text() =>\n    var string saved_tf = "75"\n    saved_tf\n',
     'close > open ? frame_text() : "180"'),
    ('frame_text() =>\n    array.push(array.new_int(), 75)\n    "75"\n',
     'close > open ? frame_text() : "180"'),
))
def test_open_string_values_execute_at_the_authored_request(setup, expression):
    pine = (HEADER + setup + f'chosen_tf = {expression}\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    if "var string saved_tf" in setup:
        assert registrations(cpp) == [
            '0, "75", input_tf_, false, false',
            '1, "180", input_tf_, false, false',
        ]
    else:
        assert "_runtime_request_0(chosen_tf" in chart_body(cpp)
        assert not registrations(cpp)


def test_value_set_optimization_limit_falls_back_to_one_runtime_template():
    from pineforge_codegen.limits import MAX_SECURITY_TIMEFRAME_VALUES

    # This bounds compiler work only. It is not a Pine reached-context rule.
    arms = "\n".join(
        f'    {index} => str.tostring({index + 1})'
        for index in range(MAX_SECURITY_TIMEFRAME_VALUES))
    pine = (HEADER + 'chosen_tf = switch bar_index\n' + arms
            + f'\n    => str.tostring({MAX_SECURITY_TIMEFRAME_VALUES + 1})\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    assert cpp.count(" : pineforge::RuntimeContextEvaluator {") == 1
    assert not registrations(cpp)
    assert "_runtime_request_0(chosen_tf" in chart_body(cpp)
    template = member_body(cpp, "struct _RuntimeSec0 : pineforge::RuntimeContextEvaluator")
    constructor = re.search(
        r"(?m)^ +_RuntimeSec0\([^\n]*\)\n +: [^\n]*cursor\(owner_value->"
        r"make_runtime_security_cursor\([^\n]* \{([^{}]*)\}", template)
    assert constructor, "NOT COMPARED: expected a cursor initializer in _RuntimeSec0, got none"
    assert "cursor.series_selected_timeframe = true;" in constructor[1]


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("selection", (
    'close > open ? "{fast_tf}" : "{slow_tf}"\n',
    'if close > open\n    "{fast_tf}"\nelse\n    "{slow_tf}"\n',
    'switch close > open\n    true => "{fast_tf}"\n    => "{slow_tf}"\n',
))
@pytest.mark.parametrize("helper,counter,fast_tf,slow_tf", (
    ("payload", "saved_v", "75", "180"),
    ("advance_count", "tally_v", "45", "2D"),
))
def test_persistent_requested_expression_has_independent_bar_counters(
        persistent, selection, helper, counter, fast_tf, slow_tf):
    # Each requested bar carries the prior count. Only varip counts another
    # update of that same bar as another step.
    pine = (HEADER + f"{helper}() =>\n    {persistent} int {counter} = 0\n"
            f"    {counter} += 1\n    {counter}\n"
            + 'tf_v = ' + selection.format(fast_tf=fast_tf, slow_tf=slow_tf)
            + f'got_v = request.security(syminfo.tickerid, tf_v, {helper}())\nplot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        f'{i}, "{tf}", input_tf_, false, false'
        for i, tf in enumerate((fast_tf, slow_tf))
    ]
    keys = []
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_{helper}_\d+_{counter})"\]',
            body))
        keys.append(key)
        check = lambda candidate: assert_counter_result(candidate, sec_id, key, persistent)
        check(body)
        ref = f'_security_helper_series_int_["{key}"]'
        assert_body_mutation_rejected(
            body, check, f"_req_sec_{sec_id} = {ref}[0];", f"_req_sec_{sec_id} = 0;")
        assert_body_mutation_rejected(
            body, check, counter_update(ref, "1"), counter_update(ref, "2"))
        assert ref not in chart_body(cpp)
        assert not re.search(rf"\b{helper}(?:_cs\d+)?\(", body)
        assert f"case {sec_id}: _eval_security_{sec_id}(bar, is_complete); break;" in cpp
    assert keys[0] != keys[1]
    assert keys[0] not in requested_body(cpp, 1)
    assert keys[1] not in requested_body(cpp, 0)
    assert_selection_tail(
        cpp,
        f'if (_pf_selected_tf == "{fast_tf}") return _req_sec_0;',
        f'if (_pf_selected_tf == "{slow_tf}") return _req_sec_1;',
    )


def assert_persistent_helper_protocol(body, sec_id, key, initializer, update, store, persistent):
    ref = f'{store}["{key}"]'
    assert body.count(update) == 1
    if persistent == "varip":
        # An update of the same slot keeps what the last update left in it.
        assert (
            f"        if ({ref}.size() == 0) {ref}.push({initializer});\n"
            f"        else if (security_series_slot_is_new({sec_id})) {ref}.push({ref}[0]);\n"
            f"        {update}"
        ) in body
        return
    seed = f'{store}["{key}@var_seed"]'
    assert (
        f"        if ({ref}.size() == 0) {{\n"
        f"            {seed}.push({initializer});\n"
        f"            {ref}.push({seed}[0]);\n"
        f"        }} else if (security_series_slot_is_new({sec_id})) {{\n"
        f"            {ref}.push({ref}[0]);\n"
        f"        }} else {{\n"
        f"            {ref}.update({ref}.size() > 1 ? {ref}[1] : {seed}[0]);\n"
        f"        }}\n"
        f"        {update}"
    ) in body


def counter_update(ref, step):
    # A counter that starts at zero is never missing, so nothing asks for it
    # (docs/reference/known-codegen-quirks.md, 9).
    return f"{ref}.update({int64_store(f'{ref}[0] + {step}')});"


def assert_counter_protocol(body, sec_id, key, persistent):
    ref = f'_security_helper_series_int_["{key}"]'
    assert_persistent_helper_protocol(
        body, sec_id, key, "0", counter_update(ref, "1"), "_security_helper_series_int_", persistent)
    return f"{ref}[0]"


def assert_counter_result(body, sec_id, key, persistent):
    value = assert_counter_protocol(body, sec_id, key, persistent)
    assert f"_req_sec_{sec_id} = {value};" in body


def assert_counter_sum_result(body, sec_id, keys, persistent, global_counter=None):
    terms = []
    if global_counter is not None:
        assert_global_counter_protocol(body, sec_id, global_counter, persistent)
        terms.append(f"_sec{sec_id}_{global_counter}")
    for key in keys:
        terms.append(assert_counter_protocol(body, sec_id, key, persistent))
    assert len(terms) == 2
    # 32 bits may not hold the sum of two counts.
    assignment = f"_req_sec_{sec_id} = (static_cast<int64_t>({terms[0]}) + {terms[1]});"
    assert assignment in body
    return assignment


def assert_body_mutation_rejected(body, check, original, replacement):
    # Start with a real accepted body; a missing surgery target is a failure,
    # rather than a mutation control that silently tests the unchanged body.
    check(body)
    assert original != replacement and body.count(original) == 1
    mutated = body.replace(original, replacement, 1)
    assert mutated != body
    with pytest.raises(AssertionError):
        check(mutated)


def assert_saved_global(body, state, persistent, history=False):
    # Only varip takes a provisional write into the next update. Each
    # timeframe saves its own value, including a missing first value.
    guard = "if (is_complete) " if persistent == "var" else ""
    value = state + ("[0]" if history else "")
    saved = f"_pf_closed{state}"
    assert f"        {guard}{saved}.emplace({value});" in body.splitlines()
    if not history:
        assert f"if ({saved}) {state} = *{saved};" in body


def assert_global_na_result(body, sec_id, expression):
    state = f"_sec{sec_id}_saved_v"
    if expression == "saved_v[1]":
        # Both a new and a revised first bar start from na.
        initial = f"_pf_closed{state} ? *_pf_closed{state} : (na<double>())"
        assert f"{state}.push({initial});" in body
        assert f"{state}.update({initial});" in body
        result = f"{state}[1]"
    else:
        assert f"{state} = na<double>();" in body
        result = state
        if expression == "payload()":
            (result,) = re.findall(
                rf"double (_sec{sec_id}_payload_\d+_local_v) = {state};", body)
    assert f"_req_sec_{sec_id} = {result};" in body
    return result


def assert_float_accumulator_result(body, sec_id, key, persistent):
    ref = f'_security_helper_series_["{key}"]'
    # The authored nz reads the prior requested value, then adds this
    # requested bar's close, with a missing once-only seed.
    nz_value = (f"([&]{{ auto _nz_v = ({ref}[0]); "
                "return is_na(_nz_v) ? (0.0) : _nz_v; }())")
    update = f"{ref}.update(({nz_value} + bar.close));"
    assert_persistent_helper_protocol(
        body, sec_id, key, "na<double>()", update, "_security_helper_series_", persistent)
    assert f"_req_sec_{sec_id} = {ref}[0];" in body
    assert "current_bar_" not in body
    return update


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("selection", (
    'close > open ? "75" : "180"\n',
    'if close > open\n    "75"\nelse\n    "180"\n',
    'switch close > open\n    true => "75"\n    => "180"\n',
))
def test_original_float_accumulator_has_independent_requested_state(
        persistent, selection):
    # Keep the six original sources from a53bfc5e, now accepted rather than
    # blanket-refused. Integer counter controls do not cover this recurrence.
    pine = (HEADER + f"payload() =>\n    {persistent} float saved_v = na\n"
            "    saved_v := nz(saved_v) + close\n    saved_v\n"
            + 'tf_v = ' + selection
            + 'got_v = request.security(syminfo.tickerid, tf_v, payload())\nplot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, false, false',
        '1, "180", input_tf_, false, false',
    ]
    keys = []
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_\["(_sec{sec_id}_payload_\d+_saved_v)"\]', body))
        keys.append(key)
        check = lambda candidate: assert_float_accumulator_result(candidate, sec_id, key, persistent)
        update = check(body)
        ref = f'_security_helper_series_["{key}"]'
        # Only var needs a separate seed to restore on the first open bar.
        seed = ref if persistent == "varip" else f'_security_helper_series_["{key}@var_seed"]'
        assert_body_mutation_rejected(
            body, check, f"{seed}.push(na<double>());", f"{seed}.push(0);")
        assert_body_mutation_rejected(
            body, check, update, update.replace("bar.close", "current_bar_.close"))
        assert_body_mutation_rejected(
            body, check, update, f"{ref}.update((0.0 + bar.close));")
        assert_body_mutation_rejected(
            body, check, f"_req_sec_{sec_id} = {ref}[0];",
            f"_req_sec_{sec_id} = 0;")
        assert ref not in chart_body(cpp)
        assert ref not in requested_body(cpp, 1 - sec_id)
        assert not re.search(r"\bpayload(?:_cs\d+)?\(", body)
    assert len(set(keys)) == 2
    assert_selection_tail(
        chart_body(cpp),
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_1;')


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("selection", (
    'close > open ? "75" : "180"\n',
    'if close > open\n    "75"\nelse\n    "180"\n',
    'switch close > open\n    true => "75"\n    => "180"\n',
))
@pytest.mark.parametrize("expression", ("saved_v", "payload()", "saved_v[1]"))
def test_global_persistent_requested_expression_uses_each_sites_replay(
        persistent, selection, expression):
    pine = (HEADER + f"{persistent} float saved_v = na\n"
            "payload() =>\n    local_v = saved_v\n    local_v\n"
            + 'tf_v = ' + selection
            + f'got_v = request.security(syminfo.tickerid, tf_v, {expression})\nplot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "75", input_tf_, false, false',
        '1, "180", input_tf_, false, false',
    ]
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        state = f"_sec{sec_id}_saved_v"
        history = expression == "saved_v[1]"
        assert_saved_global(body, state, persistent, history)
        check = lambda candidate: assert_global_na_result(candidate, sec_id, expression)
        check(body)
        initializer = (f"{state}.push(_pf_closed{state} ? *_pf_closed{state} : (na<double>()));"
                       if history
                       else f"{state} = na<double>();")
        assert_body_mutation_rejected(
            body, check, initializer, initializer.replace("na<double>()", "0"))
        result = assert_global_na_result(body, sec_id, expression)
        assert_body_mutation_rejected(
            body, check, f"_req_sec_{sec_id} = {result};",
            f"_req_sec_{sec_id} = 0;")
        assert f"_sec{1 - sec_id}_saved_v" not in body
        assert not re.search(r"\bsaved_v\b", body)
        assert not re.search(r"\bpayload(?:_cs\d+)?\(", body)
    assert "_sec0_saved_v" not in chart_body(cpp)
    assert "_sec1_saved_v" not in chart_body(cpp)


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_reassigned_alias_uses_the_replayed_global_counter(persistent):
    pine = (HEADER + f"{persistent} int saved_v = 0\n"
            "saved_v += 1\nalias_v = 0\nalias_v := saved_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, alias_v)\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        assert_global_counter_protocol(body, sec_id, "saved_v", persistent)
        assert f"_sec{sec_id}_alias_v = 0;" in body
        assert f"_sec{sec_id}_alias_v = _sec{sec_id}_saved_v;" in body
        assert f"_req_sec_{sec_id} = _sec{sec_id}_alias_v;" in body
        assert body.index(f"_sec{sec_id}_saved_v += 1;") < body.index(
            f"_sec{sec_id}_alias_v = _sec{sec_id}_saved_v;")
        assert not re.search(r"\b(?:saved_v|alias_v)\b", body)


def assert_global_counter_protocol(body, sec_id, counter, persistent):
    state = f"_sec{sec_id}_{counter}"
    assert_saved_global(body, state, persistent)
    # The counter starts at zero only before its first saved value.
    assert f"else {state} = 0;" in body
    assert body.count(f"{state} += 1;") == 1


def assert_requested_greater_condition(body, sec_id):
    # Both operands and the authored operator belong to the requested bar.
    assert re.search(
        rf"if \([^\n]*bar\.close[^\n]*bar\.open[^\n]*"
        r"static_cast<double>\(_pna_l\) - static_cast<double>\(_pna_r\) > 1e-10[^\n]*\) \{\n"
        rf"            _sec{sec_id}_count_v \+= 1;\n"
        r"        \}", body)


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("counter,fast_tf,slow_tf", (
    ("count_v", "45", "2D"),
    ("tally_v", "90", "3D"),
))
@pytest.mark.parametrize("expression", ("{counter}", "read_count()", "{counter}[1]"))
def test_outside_counter_chain_is_independent_of_the_chart_and_other_arm(
        persistent, counter, fast_tf, slow_tf, expression):
    pine = (HEADER + f"{persistent} int {counter} = 0\n{counter} += 1\n"
            f"read_count() =>\n    local_v = {counter}\n    local_v\n"
            f'tf_v = close > open ? "{fast_tf}" : "{slow_tf}"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, '
            + expression.format(counter=counter) + ')\n'
            + f'chart_v = {counter}\nplot(got_v + chart_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        f'{i}, "{tf}", input_tf_, false, false'
        for i, tf in enumerate((fast_tf, slow_tf))
    ]
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        state = f"_sec{sec_id}_{counter}"
        assert f"_sec{1 - sec_id}_{counter}" not in body
        assert not re.search(rf"\b{counter}\b", body)
        assert not re.search(r"\bread_count(?:_cs\d+)?\(", body)
        if expression == "{counter}[1]":
            assert_saved_global(body, state, persistent, history=True)
            # Restore before the increment without advancing history twice.
            initial = f"_pf_closed{state} ? *_pf_closed{state} : (0)"
            assert f"{state}.push({initial});" in body
            assert f"security_series_slot_is_new({sec_id})" in body
            assert f"{state}.update({initial});" in body
            assert body.count(f"{state}.update({state}[0] + 1);") == 1
            # expectation corrected: one conversion -> one or two, because the value of the bar
            # before can be missing, so whoever reads it takes a double (quirk 9 in
            # docs/reference/known-codegen-quirks.md), and the request's own place may ask for one
            # again. That changes no value.
            read = integer_to_double(f"{state}[1]")
            assert (f"_req_sec_{sec_id} = {read};" in body
                    or f"_req_sec_{sec_id} = {integer_to_double(f'({read})')};" in body)
        else:
            assert_global_counter_protocol(body, sec_id, counter, persistent)
    chart = chart_body(cpp)
    assert not re.search(rf"\b_sec\d+_{counter}\b", chart)
    assert re.search(rf"\bchart_v\s*=\s*{counter}(?:\[0\])?;", chart)


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_conditionally_written_counter_replays_the_requested_bar_condition(persistent):
    pine = (HEADER + f"{persistent} int count_v = 0\n"
            "if close > open\n    count_v += 1\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, count_v)\n'
            'plot(got_v + count_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        assert_global_counter_protocol(body, sec_id, "count_v", persistent)
        check = lambda candidate: assert_requested_greater_condition(candidate, sec_id)
        check(body)
        assert_body_mutation_rejected(
            body, check, "static_cast<double>(_pna_r) > 1e-10",
            "static_cast<double>(_pna_r) < -1e-10")
        assert "current_bar_" not in body
        assert not re.search(r"\bcount_v\b", body)


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_two_requests_get_four_global_counter_chains_and_keep_chart_storage(persistent):
    pine = (HEADER + f"{persistent} int count_v = 0\ncount_v += 1\n"
            'first_tf = close > open ? "45" : "2D"\n'
            'second_tf = close < open ? "75" : "180"\n'
            'first_v = request.security(syminfo.tickerid, first_tf, count_v)\n'
            'second_v = request.security(syminfo.tickerid, second_tf, count_v)\n'
            'chart_v = count_v\nplot(first_v + second_v + chart_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == [
        '0, "45", input_tf_, false, false',
        '1, "75", input_tf_, false, false',
        '2, "2D", input_tf_, false, false',
        '3, "180", input_tf_, false, false',
    ]
    for sec_id in range(4):
        body = requested_body(cpp, sec_id)
        assert_global_counter_protocol(body, sec_id, "count_v", persistent)
        assert f"_req_sec_{sec_id} = _sec{sec_id}_count_v;" in body
        assert set(re.findall(r"\b_sec\d+_count_v\b", body)) == {
            f"_sec{sec_id}_count_v"}
        assert not re.search(r"\bcount_v\b", body)
    chart = chart_body(cpp)
    assert "chart_v = count_v;" in chart
    assert not re.search(r"\b_sec\d+_count_v\b", chart)
    assert_selection_tail(
        cpp, 'if (_pf_selected_tf == "45") return _req_sec_0;',
        'if (_pf_selected_tf == "2D") return _req_sec_2;')
    assert_selection_tail(
        cpp, 'if (_pf_selected_tf == "75") return _req_sec_1;',
        'if (_pf_selected_tf == "180") return _req_sec_3;')


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_global_replay_and_helper_owned_counter_both_belong_to_the_site(persistent):
    pine = (HEADER + f"{persistent} int count_v = 0\ncount_v += 1\n"
            f"payload() =>\n    {persistent} int tally_v = 0\n"
            "    tally_v += 1\n    count_v + tally_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, payload())\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        assert_global_counter_protocol(body, sec_id, "count_v", persistent)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_payload_\d+_tally_v)"\]', body))
        check = lambda candidate: assert_counter_sum_result(
            candidate, sec_id, (key,), persistent, global_counter="count_v")
        result = check(body)
        ref = f'_security_helper_series_int_["{key}"]'
        for replacement in (
                f"_req_sec_{sec_id} = 0;",
                f"_req_sec_{sec_id} = _sec{sec_id}_count_v;",
                f"_req_sec_{sec_id} = {ref}[0];"):
            assert_body_mutation_rejected(body, check, result, replacement)
        assert_body_mutation_rejected(
            body, check, counter_update(ref, "1"), counter_update(ref, "2"))
        assert_body_mutation_rejected(
            body, check, f"_sec{sec_id}_count_v += 1;",
            f"_sec{sec_id}_count_v += 2;")
        assert not re.search(r"\b(?:count_v|tally_v)\b", body)


def test_outside_counter_value_probe_has_two_replayed_chains():
    cpp = transpile(source("outside-counter-selected"))
    assert registrations(cpp) == [
        '0, "240", input_tf_, false, false',
        '1, "1D", input_tf_, false, false',
    ]
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        assert_global_counter_protocol(body, sec_id, "runs_v", "var")
        assert f"_req_sec_{sec_id} = _sec{sec_id}_runs_v;" in body
        assert not re.search(r"\bruns_v\b", body)
    assert not re.search(r"\b_sec\d+_runs_v\b", chart_body(cpp))


COUNTING_PAYLOAD = (
    "payload() =>\n    {persistent} int saved_v = 0\n    saved_v += 1\n    saved_v\n")
# For each row lines of the script, what the request asks for, and its value at
# the end of each hour. The hours close at 3, 6, 9, 12 and 15, above their opens.
# What a chart of an hour counts there is one step an hour, two in the loop, three
# in the loop over an array, and one more on its first bar where barstate.isfirst
# adds it.
STATE_ROWS = {
    "a-loop": (
        "{persistent} int count_v = 0\nfor index_v = 0 to 1\n    count_v += 1\n",
        "count_v", (2, 4, 6, 8, 10)),
    "a-loop-over-an-array": (
        "{persistent} int count_v = 0\nfor step_v in array.from(1, 2)\n"
        "    count_v += step_v\n",
        "count_v", (3, 6, 9, 12, 15)),
    "a-switch": (
        "{persistent} int count_v = 0\n"
        "switch\n    close > open => count_v += 1\n    => count_v += 2\n",
        "count_v", (1, 2, 3, 4, 5)),
    "a-method-that-reads-a-global": (
        "{persistent} float saved_v = 0.0\n"
        "method read_saved(float receiver_v) =>\n    receiver_v + saved_v\n",
        "close.read_saved()", (3, 6, 9, 12, 15)),
    "a-global-beside-the-first-bar": (
        "{persistent} int count_v = 0\ncount_v += 1\nread_count() =>\n"
        "    local_v = count_v\n    local_v + (barstate.isfirst ? 1 : 0)\n",
        "nz(read_count())", (2, 2, 3, 4, 5)),
    "a-function-beside-the-first-bar": (
        COUNTING_PAYLOAD, "nz(payload() + (barstate.isfirst ? 1 : 0))", (2, 2, 3, 4, 5)),
    "an-argument-that-nobody-reads": (
        COUNTING_PAYLOAD + "ignore_value(float unused_v) => close\n",
        "ignore_value(payload())", (3, 6, 9, 12, 15)),
    "a-block-in-a-function": (
        "payload() =>\n    result_v = 0\n    if close > open\n"
        "        {persistent} int saved_v = 0\n        saved_v += 1\n"
        "        result_v := saved_v\n    result_v\n",
        "payload()", (1, 2, 3, 4, 5)),
}


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("mutation,updates", (
    ("for index_v = 0 to 1\n    count_v += 1\n", ("count_v += 1;",)),
    # expectation corrected: a second arm that adds two -> one that takes one away, because
    # 32 bits may not hold a counter that goes by two: it has 64, and its lines are longer.
    ("switch\n    close > open => count_v += 1\n    => count_v -= 1\n",
     ("count_v += 1;", "count_v -= 1;")),
))
def test_a_loop_and_a_switch_write_each_timeframes_own_counter(
        persistent, mutation, updates):
    cpp = transpile(
        HEADER + f"{persistent} int count_v = 0\n" + mutation
        + 'tf_v = close > open ? "45" : "2D"\n'
        + "got_v = request.security(syminfo.tickerid, tf_v, count_v)\nplot(got_v)\n")
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        for update in updates:
            assert body.count(f"_sec{sec_id}_{update}") == 1
        assert f"_req_sec_{sec_id} = _sec{sec_id}_count_v;" in body
        assert not re.search(r"\bcount_v\b", body)
    assert not re.search(r"\b_sec\d+_count_v\b", chart_body(cpp))


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("name", tuple(STATE_ROWS))
def test_each_timeframe_keeps_the_state_of_a_chart_of_its_own(name, persistent):
    # The evaluators have no copy of such state. The script's own lines do.
    lines, payload, values = STATE_ROWS[name]
    cpp = transpile(HEADER + lines.replace("{persistent}", persistent)
                    + 'tf_v = close > open ? "60" : "2D"\n'
                    f"got_v = request.security(syminfo.tickerid, tf_v, {payload})\nplot(got_v)\n")
    assert registrations(cpp) == [
        '0, "60", input_tf_, false, false',
        '1, "2D", input_tf_, false, false',
    ]
    _assert_completed(_run_requested(cpp)["chart15"], values)


@pytest.mark.parametrize("around", ("", "var int saved_v = 100\n"),
                         ids=("alone", "beside-a-global-of-its-name"))
@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_the_state_of_the_function_around_a_request_counts_the_requested_bars(persistent, around):
    # One step an hour, from the function's own start.
    cpp = transpile(HEADER + around
                    + f"read_value() =>\n    {persistent} int saved_v = 0\n"
                    "    saved_v += 1\n"
                    '    tf_v = close > open ? "60" : "2D"\n'
                    "    request.security(syminfo.tickerid, tf_v, saved_v)\n"
                    "got_v = read_value()\nplot(got_v)\n")
    _assert_completed(_run_requested(cpp)["chart15"], (1, 2, 3, 4, 5))


def assert_arm_counter_protocol(body, sec_id, key, persistent, written=counter_update):
    # An evaluation can leave the arm out, so the slot opens ahead of it: with
    # the last bar's count. Only varip keeps a first reach on an open bar.
    # ``written`` gives the line that counts.
    ref = f'_security_helper_series_int_["{key}"]'
    ran = f'_security_helper_series_["{key}@var_ran"]'
    opening = (f"        if (security_series_slot_is_new({sec_id})) "
               f"{{ {ref}.push({ref}[0]); {ran}.push({ran}[0]); }}")
    if persistent == "varip":
        opening += "\n"
        first_value = f"if (is_na({ran}[0])) {{ {ref}.update(0); {ran}.update(1.0); }}\n"
    else:
        opening += f" else {{ {ref}.update({ref}[1]); {ran}.update({ran}[1]); }}\n"
        first_value = (f"if (is_na({ran}[1])) {{ {ref}.update(0); {ran}.update(1.0); }} "
                       f"else {ref}.update({ref}[1]);")
    update = written(ref, "1")
    assert body.count(opening) == body.count(first_value) == body.count(update) == 1
    assert body.index(opening) < body.index(first_value) < body.index(update)
    return ref


def counter_store(ref, step):
    # ``n := n + 1`` written out. The count is never missing, so its sum is
    # plain (docs/reference/known-codegen-quirks.md, 9).
    return f"{ref}.update(({ref}[0] + {step}));"


def assert_selection_counter_result(body, sec_id, key, persistent):
    ref = assert_arm_counter_protocol(body, sec_id, key, persistent, counter_store)
    targets = re.findall(
        rf"_req_sec_{sec_id} = \(\[&\]\(\) -> int \{{\n"
        r"    int (__selection_value_\d+) = na<int>\(\);", body)
    assert len(targets) == 1
    target = targets[0]
    assert f"{target} = {integer_store(ref + '[0]')};" in body
    assert f"{target} = 0;" in body
    assert f"    return {target};\n}}());" in body
    return target


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_requested_selection_owns_its_persistent_declaration(persistent):
    pine = (HEADER + "chosen_v = if true\n"
            f"    {persistent} int saved_v = 0\n"
            "    saved_v := saved_v + 1\n    saved_v\nelse\n    0\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, chosen_v)\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_selection_\d+_saved_v)"\]', body))
        ref = f'_security_helper_series_int_["{key}"]'
        check = lambda candidate: assert_selection_counter_result(candidate, sec_id, key, persistent)
        target = check(body)
        assert_body_mutation_rejected(
            body, check, counter_store(ref, "1"), counter_store(ref, "2"))
        assert_body_mutation_rejected(
            body, check, f"{target} = {integer_store(ref + '[0]')};", f"{target} = 0;")
        assert_body_mutation_rejected(
            body, check, f"return {target};", "return 0;")
        assert ref not in requested_body(cpp, 1 - sec_id)


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_nested_helper_counter_shadows_unused_global_state(persistent):
    pine = (HEADER + "var int saved_v = 100\n"
            f"payload() =>\n    {persistent} int saved_v = 0\n"
            "    saved_v += 1\n    saved_v\n"
            "forward_count() =>\n    payload()\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, forward_count())\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_payload_\d+_saved_v)"\]', body))
        check = lambda candidate: assert_counter_result(candidate, sec_id, key, persistent)
        check(body)
        ref = f'_security_helper_series_int_["{key}"]'
        assert_body_mutation_rejected(
            body, check, f"_req_sec_{sec_id} = {ref}[0];", f"_req_sec_{sec_id} = 0;")
        assert_body_mutation_rejected(
            body, check, counter_update(ref, "1"), counter_update(ref, "2"))
        assert "forward_count(" not in body and "payload(" not in body


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_each_helper_call_in_one_payload_keeps_its_own_counter(persistent):
    pine = (HEADER + f"payload() =>\n    {persistent} int saved_v = 0\n"
            "    saved_v += 1\n    saved_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, payload() + payload())\n'
            'plot(got_v)\n')
    cpp = transpile(pine)
    all_keys = set()
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        keys = tuple(dict.fromkeys(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_payload_\d+_saved_v)"\]', body)))
        assert len(keys) == 2
        check = lambda candidate: assert_counter_sum_result(candidate, sec_id, keys, persistent)
        result = check(body)
        first, second = (f'_security_helper_series_int_["{key}"][0]' for key in keys)
        for replacement in (
                f"_req_sec_{sec_id} = 0;",
                f"_req_sec_{sec_id} = {first};",
                f"_req_sec_{sec_id} = {second};"):
            assert_body_mutation_rejected(body, check, result, replacement)
        for key in keys:
            ref = f'_security_helper_series_int_["{key}"]'
            assert_body_mutation_rejected(
                body, check, counter_update(ref, "1"), counter_update(ref, "2"))
        assert all_keys.isdisjoint(keys)
        all_keys.update(keys)
    assert len(all_keys) == 4


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_a_counter_under_a_builtin_has_a_copy_for_each_timeframe(persistent):
    # Recorded on TradingView for one timeframe: under a built-in call a
    # function's counter counts the requested bars, as the bare call's does.
    pine = (HEADER + f"payload() =>\n    {persistent} int saved_v = 0\n"
            "    saved_v += 1\n    saved_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, nz(payload()))\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_payload_\d+_saved_v)"\]', body))
        assert_counter_protocol(body, sec_id, key, persistent)
        assert "payload(" not in body


def test_the_state_of_a_loop_around_a_request_is_refused_where_the_request_stands():
    # expectation corrected: PF-E3111 at the timeframe -> PF-E3130 at the variable, because
    # TradingView refuses what a loop changes above a request (recorded on 2026-12-24, CE10052).
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + (
            "read_value() =>\n"
            "    var int saved_v = 0\n"
            "    got_v = 0\n"
            "    for index_v = 1 to 2\n"
            "        saved_v += 1\n"
            '        tf_v = close > open ? "45" : "2D"\n'
            "        got_v := request.security(syminfo.tickerid, tf_v, saved_v)\n"
            "    got_v\n"
            "plot(read_value())\n"))
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.code == "PF-E3130"
    assert diagnostic.level == Level.ERROR
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.args == {"name": "saved_v"}
    assert (diagnostic.location.line, diagnostic.location.col) == (9, 59)


@pytest.mark.parametrize("persistent", ("var", "varip"))
def test_a_counter_in_an_arm_has_a_cell_for_each_timeframe(persistent):
    pine = (HEADER + "payload() =>\n    result_v = 0\n    if close > open\n"
            f"        {persistent} int saved_v = 0\n"
            "        saved_v += 1\n        result_v := saved_v\n    result_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, payload())\nplot(got_v)\n')
    cpp = transpile(pine)
    for sec_id in (0, 1):
        body = requested_body(cpp, sec_id)
        (key,) = set(re.findall(
            rf'_security_helper_series_int_\["(_sec{sec_id}_payload_\d+_saved_v)"\]', body))
        assert_arm_counter_protocol(body, sec_id, key, persistent)
        assert "payload(" not in body
        assert key not in requested_body(cpp, 1 - sec_id)


def test_fixed_and_selected_requests_own_separate_historical_varip_cells():
    pine = (HEADER + "payload() =>\n    varip int saved_v = 0\n"
            "    saved_v += 1\n    saved_v\n"
            'tf_v = close > open ? "45" : "2D"\n'
            'got_v = request.security(syminfo.tickerid, tf_v, payload())\n'
            'fixed_v = request.security(syminfo.tickerid, "30", payload())\n'
            'plot(got_v + fixed_v)\n')
    cpp = transpile(pine)
    cells = []
    for sec_id in range(3):
        body = requested_body(cpp, sec_id)
        keys = set(re.findall(
            r'_security_helper_series_int_\["([^"]+saved_v)"\]', body))
        assert keys
        assert all(f"_sec{sec_id}_" in key for key in keys)
        cells.append(keys)
    assert not (cells[0] & cells[1] or cells[0] & cells[2] or cells[1] & cells[2])


@pytest.mark.parametrize("selection", (
    'close > open ? "{first_tf}" : "180"',
    'if close > open\n    "{first_tf}"\nelse\n    "180"',
    'switch close > open\n    true => "{first_tf}"\n    => "180"',
))
@pytest.mark.parametrize("first_tf", ("75", "banana", ""))
def test_other_symbol_is_opened_with_the_timeframe_that_comes(selection, first_tf):
    # No arm is registered before the first bar, so an invalid one is no reason
    # to refuse the script: a bar that asks for it finds no feed, and a read of
    # its value stops the run.
    pine = (HEADER + "tf_v = " + selection.format(first_tf=first_tf) + "\n"
            'got_v = request.security("AAA:YYY", tf_v, close)\n'
            'if got_v > close\n    strategy.entry("Long", strategy.long)\n')
    actual = transpile_full(pine)
    (warning,) = [d for d in actual["diagnostics"] if "another symbol's bars" in d.message]
    assert warning.level == Level.WARNING
    assert not registrations(actual["cpp"])
    chart = chart_body(actual["cpp"])
    assert "_runtime_request_0(" in chart
    assert '_PF_OTHER_SYMBOL_STOP("request.security",' in chart


@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("elements,slots", (
    ("[runs_v, bar_index]", 2),
    ("[runs_v, close > open, str.tostring(runs_v)]", 3),
))
def test_selected_stateful_helper_tuple_compiles_with_aggregate_slots(
        persistent, elements, slots):
    """The selected helper tuple uses its aggregate result member."""
    from tests._compile import compile_cpp

    names = ", ".join(f"part_{i}" for i in range(slots))
    pine = (HEADER + "pack_v() =>\n"
            f"    {persistent} int runs_v = 0\n"
            "    runs_v += 1\n"
            f"    {elements}\n"
            'tf_v = close > open ? "75" : "180"\n'
            f"[{names}] = request.security(syminfo.tickerid, tf_v, pack_v())\n"
            'strategy.entry("L", strategy.long, qty = 1 + nz(part_0))\n')
    cpp = transpile(pine)
    assert len(registrations(cpp)) == 2
    assert_selection_tail(
        cpp,
        'if (_pf_selected_tf == "75") return _req_sec_0;',
        'if (_pf_selected_tf == "180") return _req_sec_1;',
    )
    for sec_id in (0, 1):
        assert f"_req_sec_{sec_id}_0" not in cpp
        assert f"_req_sec_{sec_id} = " in requested_body(cpp, sec_id)
    compile_cpp(cpp, label=f"selected-helper-tuple-{persistent}-{slots}")


@pytest.mark.parametrize("payload", ("[close, open]", "ta.macd(close, 3, 6, 2)"))
def test_selected_literal_and_ta_tuple_controls_compile(payload):
    from tests._compile import compile_cpp

    slots = 2 if payload.startswith("[") else 3
    names = ", ".join(f"part_{i}" for i in range(slots))
    pine = (HEADER + 'tf_v = close > open ? "75" : "180"\n'
            f"[{names}] = request.security(syminfo.tickerid, tf_v, {payload})\n"
            'strategy.entry("L", strategy.long, qty = 1 + nz(part_0))\n')
    compile_cpp(transpile(pine), label=f"selected-tuple-control-{slots}")


@pytest.mark.parametrize("payload,element_type", (
    ("close", "double"), ("bar_index", "int"), ("close > open", "bool"),
))
@pytest.mark.parametrize("alias", (
    "parts_v = expected_a\n",
    "copy_a = expected_a\nparts_v = copy_a\n",
))
def test_fixed_lower_timeframe_array_alias_control_compiles(
        payload, element_type, alias):
    """An unannotated alias retains the selected array's element type."""
    from tests._compile import compile_cpp

    pine = (HEADER
            + f'fast_a = request.security_lower_tf(syminfo.tickerid, "5", {payload})\n'
            + f'slow_a = request.security_lower_tf(syminfo.tickerid, "1", {payload})\n'
            + "expected_a = close > open ? fast_a : slow_a\n" + alias
            + "if array.size(parts_v) != array.size(expected_a)\n"
            '    runtime.error("Selected intrabar count differs")\n'
            "if array.size(parts_v) > 0\n"
            "    for index_v = 0 to array.size(parts_v) - 1\n"
            "        if array.get(parts_v, index_v) != array.get(expected_a, index_v)\n"
            '            runtime.error("Selected intrabar value differs")\n'
            'strategy.entry("L", strategy.long, qty = 1 + array.size(parts_v))\n')
    cpp = transpile(pine)
    assert f"std::vector<{element_type}> parts_v;" in cpp
    compile_cpp(cpp, label=f"fixed-lower-tf-alias-{element_type}")


@pytest.mark.parametrize("name", ("sma-parity", "history-parity"))
def test_requested_history_and_ta_have_separate_storage_per_arm(name):
    # The same requested expression is emitted twice, with sec_id in every
    # requested history or TA member name.
    cpp = transpile(source(name))
    for sec_id in (0, 1):
        if name == "sma-parity":
            assert re.search(rf"_sec{sec_id}__ta_sma_\d+\.compute\(bar\.close\)", cpp)
        else:
            assert f"_sec{sec_id}_hist_close" in cpp
            assert f"_sec{sec_id}_hist_close.push(" in cpp
    assert "_pf_selected_tf" in chart_body(cpp)


@pytest.mark.parametrize("payload,slots", (
    ("[close, open]", 2),
    ("ta.macd(close, 3, 6, 2)", 3),
))
def test_selected_tuple_values_retain_the_existing_storage_shape(payload, slots):
    # Literal tuple payloads own element members; TA tuple payloads own one
    # result struct per site. Selection returns exactly that existing value.
    names = ", ".join(f"part_{i}" for i in range(slots))
    pine = (HEADER + 'tf_v = close > open ? "75" : "180"\n'
            f'[{names}] = request.security(syminfo.tickerid, tf_v, {payload})\n'
            'plot(part_0)\n')
    cpp = transpile(pine)
    assert len(registrations(cpp)) == 2
    if slots == 2:
        assert_selection_tail(
            cpp,
            'if (_pf_selected_tf == "75") return std::make_tuple(_req_sec_0_0, _req_sec_0_1);',
            'if (_pf_selected_tf == "180") return std::make_tuple(_req_sec_1_0, _req_sec_1_1);',
        )
    else:
        assert_selection_tail(
            cpp,
            'if (_pf_selected_tf == "75") return _req_sec_0;',
            'if (_pf_selected_tf == "180") return _req_sec_1;',
        )
        assert "_req_sec_0_0" not in cpp
        assert "_req_sec_1_0" not in cpp


@pytest.mark.parametrize("name", ("sma-parity", "history-parity"))
def test_fixture_self_consistency_state_values_follow_the_selected_fixed_arm(name):
    """Fixture self-consistency: exported selected values equal the fixed arm."""
    # Data preservation pin: even signal indices choose 60, odd ones 240;
    # every selected exported quantity equals that arm's fixed quantity.
    rows = [row for row in export_rows("tv_state_entries.tsv") if row["source"] == name]
    assert rows
    for row in rows:
        arm = "60" if int(row["signal_bar_index"]) % 2 == 0 else "240"
        assert row["arm"] == arm
        assert row["selected"] == row[f"fixed_{arm}"]


def test_fixture_self_consistency_price_forms_have_the_same_entry_quantities():
    """Fixture self-consistency: the two exported price forms agree."""
    # Data preservation pin: the if and ternary exports use the same chart
    # condition and agree on every recorded entry quantity.
    rows = {row["source"]: row for row in export_rows("tv_bar_quantities.tsv")}
    assert rows["if-price"]["entry_quantities"] == rows["ternary-price"]["entry_quantities"]
    assert rows["if-price"]["sha256"] == rows["ternary-price"]["sha256"]


def test_fixture_self_consistency_hour_forms_have_the_same_entry_quantities():
    """Fixture self-consistency: exported hour selections agree by fill time."""
    # Data preservation pin: the if and ternary price conditions select the
    # same hour values at matching fill times; fixed controls remain separate.
    rows = export_rows("tv_hour_entries.tsv")
    values = {}
    for row in rows:
        values.setdefault(row["source"], []).append(
            (row["entry_time_utc8"], row["quantity"]))
    assert values["hour-if-price"] == values["hour-ternary-price"]
    assert values["hour-fixed-fast"] != values["hour-fixed-slow"]


@pytest.mark.parametrize("case", SCALAR_CASES, ids=lambda case: case.name)
def test_authored_scalar_inventory_rows_without_the_engine(case):
    from tests._timeframe_value_cases import inventory, values

    evaluator, expression = inventory(case.source())
    assert values(evaluator, expression) == case.expected
    if case.request:
        assert registrations(transpile(case.source())) == [
            f'{index}, "{value}", input_tf_, false, false'
            for index, value in enumerate(case.expected)
        ]


@pytest.mark.parametrize("case_name", ("andor", "less", "boolcast"))
def test_literal_only_conditions_register_only_the_taken_values(case_name):
    from tests._timeframe_value_cases import BY_NAME

    # Dead 1-minute and zero arms used to stop these otherwise valid sources.
    cpp = transpile(BY_NAME[case_name].source())
    assert registrations(cpp) == [
        '0, "240", input_tf_, false, false',
        '1, "1440", input_tf_, false, false',
    ]


@pytest.mark.parametrize("mutation", ("disabled", "wrong_way"))
@pytest.mark.parametrize("fast,slow,disabled_values", (
    pytest.param(
        "str.tostring((true and false) ? 480 : 240)",
        "str.tostring((false or true) ? 1440 : 480)",
        ("480", "240", "1440"), id="andor"),
    pytest.param(
        "str.tostring(240 < 1440 ? 240 : 480)",
        "str.tostring(240 > 1440 ? 480 : 1440)",
        ("240", "480", "1440"), id="compare"),
    pytest.param(
        "str.tostring(bool(2) ? 240 : 480)",
        "str.tostring(bool(2) ? 1440 : 480)",
        ("240", "480", "1440"), id="boolcast"),
))
def test_registration_comparison_detects_a_condition_pruning_mutation(
        fast, slow, disabled_values, mutation, monkeypatch):
    # Every dead arm is a valid timeframe, so a bad prune reaches the exact
    # registration assertion rather than failing literal validation first.
    pine = (HEADER
            + f'chosen_tf = bar_index % 2 == 0 ? {fast} : {slow}\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n')

    def assert_registered_values(actual):
        assert actual == [
            '0, "240", input_tf_, false, false',
            '1, "1440", input_tf_, false, false',
        ], "registered timeframes differ from authored values"

    assert_registered_values(registrations(transpile(pine)))
    original = TimeframeValues._constant_bool

    def mutant(self, node):
        chosen = original(self, node)
        if mutation == "disabled":
            return None
        return None if chosen is None else not chosen

    monkeypatch.setattr(TimeframeValues, "_constant_bool", mutant)
    actual = registrations(transpile(pine))
    if mutation == "disabled":
        assert actual == [
            f'{index}, "{value}", input_tf_, false, false'
            for index, value in enumerate(disabled_values)
        ]
    else:
        assert actual == ['0, "480", input_tf_, false, false']
    with pytest.raises(
            AssertionError, match="registered timeframes differ from authored values"):
        assert_registered_values(actual)


@pytest.mark.parametrize("setup,condition,write,expected", (
    pytest.param(
        "c = close > open\n",
        "c",
        "c := close <= open\n",
        ("10", "15", "20", "25"),
        id="reassigned-condition"),
    pytest.param(
        "c = close > open\n",
        "c",
        "",
        ("15", "20"),
        id="stable-condition"),
))
def test_condition_key_tracks_writes_between_repeated_reads(
        setup, condition, write, expected):
    pine = (HEADER + setup
            + f'tf1 = {condition} ? "1" : "2"\n'
            + write
            + f'tf2 = {condition} ? "5" : "0"\n'
            + 'got_v = request.security(syminfo.tickerid, tf1 + tf2, close)\n'
            + 'plot(got_v)\n')
    actual = {
        re.search(r', "([^"]+)", input_tf_', row).group(1)
        for row in registrations(transpile(pine))
    }
    assert actual == set(expected)


def test_condition_key_does_not_share_nested_ta_calls():
    pine = (HEADER
            + 'tf1 = (close > open ? ta.crossover(close, open) : '
              'ta.crossover(close, open)) ? "1" : "2"\n'
            + 'tf2 = (close > open ? ta.crossover(close, open) : '
              'ta.crossover(close, open)) ? "5" : "0"\n'
            + 'got_v = request.security(syminfo.tickerid, tf1 + tf2, close)\n'
            + 'plot(got_v)\n')
    actual = {
        re.search(r', "([^"]+)", input_tf_', row).group(1)
        for row in registrations(transpile(pine))
    }
    assert actual == {"10", "15", "20", "25"}


def test_condition_key_does_not_share_untitled_input_calls():
    # Two untitled input calls are two settings that can differ. The
    # chart-parity selection expands the request, so the joined value is
    # inventoried rather than registered once from the input getters.
    pine = (HEADER
            + 'tf1 = input.bool(true) ? "1" : "2"\n'
            + 'tf2 = input.bool(true) ? "5" : "0"\n'
            + 'chosen_tf = bar_index % 2 == 0 ? tf1 + tf2 : "1440"\n'
            + 'got_v = request.security(syminfo.tickerid, chosen_tf, close)\n'
            + 'plot(got_v)\n')
    actual = {
        re.search(r', "([^"]+)", input_tf_', row).group(1)
        for row in registrations(transpile(pine))
    }
    assert actual == {"10", "15", "20", "25", "1440"}


# Derived from the rule; the old value had no TradingView reading.
def test_correlated_walk_ignores_the_source_version():
    from tests._timeframe_value_cases import BY_NAME, inventory

    evaluator, expression = inventory(BY_NAME["literal"].source())
    expression.annotations = {}
    expected = evaluator._correlated_values(expression, {})
    expression.annotations = {"pine_version": 5}
    actual = evaluator._correlated_values(expression, {})
    assert actual and actual == expected


def test_correlated_walk_uses_annotated_timeframe_sources():
    from tests._timeframe_value_cases import BY_NAME, inventory

    evaluator, expression = inventory(BY_NAME["literal"].source())
    expression.annotations = {
        TIMEFRAME_SOURCES_ANNOTATION: (
            StringLiteral(value="10"),
            StringLiteral(value="25"),
        ),
    }
    assert [value for value, _conditions
            in evaluator._correlated_values(expression, {})] == ["10", "25"]


@pytest.mark.parametrize("setup,condition", (
    ("", "close > open"),
    ("", "close[1] > open[1]"),
    ("", "true or close > open"),
    ('pick_v = input.bool(true)\n', "pick_v"),
    ('pick_v = true\n', "pick_v"),
    ('pick_frame() => true\n', "pick_frame()"),
))
def test_conditions_with_names_history_inputs_or_helper_calls_keep_both_arms(
        setup, condition, monkeypatch):
    pine = (HEADER + setup
            + f'chosen_tf = bar_index % 2 == 0 ? str.tostring({condition} ? 240 : 480) : "1440"\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n')

    def assert_registered_values(actual):
        assert actual == [
            '0, "240", input_tf_, false, false',
            '1, "480", input_tf_, false, false',
            '2, "1440", input_tf_, false, false',
        ], "registered timeframes differ from authored values"

    assert_registered_values(registrations(transpile(pine)))
    original = TimeframeValues._constant_bool

    def mutant(self, node):
        chosen = original(self, node)
        # Preserve the outer chart-parity split; only the inner condition
        # under test is incorrectly treated as a proven true condition.
        if isinstance(node, BinOp) and node.op == "==":
            return chosen
        return True if chosen is None else chosen

    monkeypatch.setattr(TimeframeValues, "_constant_bool", mutant)
    actual = registrations(transpile(pine))
    assert actual == [
        '0, "240", input_tf_, false, false',
        '1, "1440", input_tf_, false, false',
    ]
    with pytest.raises(
            AssertionError, match="registered timeframes differ from authored values"):
        assert_registered_values(actual)


@pytest.mark.parametrize("selection", (
    'if true and false\n        str.tostring(1)\n    else\n        str.tostring(240)\n',
    'switch\n        true and false => str.tostring(1)\n'
    '        true => str.tostring(240)\n        => str.tostring(0)\n',
    'switch true\n        false => str.tostring(1)\n'
    '        true => str.tostring(240)\n        => str.tostring(0)\n',
))
def test_literal_only_boolean_block_selections_inside_helpers_prune_dead_arms(selection):
    pine = (HEADER + 'frame_text() =>\n    ' + selection
            + 'chosen_tf = bar_index % 2 == 0 ? frame_text() : "1440"\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n')
    assert registrations(transpile(pine)) == [
        '0, "240", input_tf_, false, false',
        '1, "1440", input_tf_, false, false',
    ]


@pytest.mark.parametrize("arm,text", (
    ('str.format("{0}", 1440)', "1,440"),
    ("str.tostring(0)", "0"),
    ('str.tostring(4) + "H"', "4H"),
))
def test_invalid_computed_arm_emits_a_stop_at_selection(arm, text):
    # Preserve the invalid expressions; inspect the generated stop branch.
    pine = (HEADER + f'chosen_tf = bar_index >= 0 ? "240" : {arm}\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n')
    cpp = transpile(pine)
    assert registrations(cpp) == ['0, "240", input_tf_, false, false']
    # expectation corrected: any stop -> these words, because TradingView stops with them.
    assert (f'    if (_pf_selected_tf == "{text}") {{\n'
            "        pine_runtime_error(std::string(\"Invalid value of the 'timeframe' argument "
            f"('{text}') in the 'security' function.\"));\n") in chart_body(cpp)


@pytest.mark.parametrize("function,read", (
    ("security", "got_v"),
    ("security_lower_tf", "array.size(got_v)"),
))
def test_text_outside_the_listed_ones_is_judged_on_its_bar(function, read):
    # The emitted check knows the four letters and stops with the same words.
    pine = (HEADER + 'chosen_tf = close > open ? "240" : "1440"\n'
            f'got_v = request.{function}(syminfo.tickerid, chosen_tf, close)\nplot({read})\n')
    body = chart_body(transpile(pine))
    assert 'std::string("DWMS").find(_pf_tf_suffix)' in body
    assert ("pine_runtime_error(std::string(\"Invalid value of the 'timeframe' argument ('\")"
            f" + _pf_selected_tf + \"') in the '{function}' function.\");") in body


@pytest.mark.parametrize("count", (65, 128))
def test_large_closed_inventory_registers_all_values_before_the_first_bar(count):
    from tests._timeframe_value_cases import quota_source

    # An authored inventory size, not the implementation's configured cap.
    cpp = transpile(quota_source(count))
    assert registrations(cpp) == [
        f'{index}, "{index + 1}D", input_tf_, false, false'
        for index in range(count)
    ]


def test_pure_but_unevaluated_string_call_uses_authored_runtime_value():
    from pineforge_codegen.external_requests import _Taint

    assert _Taint._is_pure("str", "upper")
    pine = (HEADER + 'chosen_tf = close > open ? str.upper("240") : "1440"\n'
            'got_v = request.security(syminfo.tickerid, chosen_tf, close)\nplot(got_v)\n')
    cpp = transpile(pine)
    assert "_runtime_request_0(chosen_tf" in chart_body(cpp)
    assert not registrations(cpp)


@pytest.mark.parametrize("inner_tf,selected", (
    pytest.param('"15"', False, id="fixed"),
    pytest.param('close > open ? "15" : "30"', True, id="two-choices"),
    pytest.param('str.tostring(15 + bar_index)', True, id="open-set"),
))
def test_nested_runtime_templates_retain_the_enclosing_context(inner_tf, selected):
    pine = (HEADER
            + f"inner_value() => request.security(syminfo.tickerid, {inner_tf}, ta.cum(close))\n"
            + "chosen_tf = str.tostring(60 + bar_index)\n"
            + "requested = request.security(syminfo.tickerid, chosen_tf, inner_value())\n"
            + "plot(requested)\n")
    cpp = transpile(pine)
    assert cpp.count(" : pineforge::RuntimeContextEvaluator {") == 2
    assert cpp.count("arguments, service.active_context()") == 2
    if not selected:
        assert not registrations(cpp)
    parents = re.findall(r"_runtime_request_(\d+)\(", chart_body(cpp))
    assert len(parents) == 1, f"NOT COMPARED: expected one runtime parent, got {parents}"
    children = set(re.findall(r"struct _RuntimeSec(\d+) :", cpp)) - set(parents)
    assert len(children) == 1, f"NOT COMPARED: expected one promoted request, got {children}"
    (child,) = children
    template = member_body(cpp, f"struct _RuntimeSec{child} : pineforge::RuntimeContextEvaluator")
    assert ("cursor.series_selected_timeframe = true;" in template) == selected
    arms = [args.split(",", 1)[0] for args in registrations(cpp)]
    assert re.findall(r"mark_security_series_selected\((\d+)\);", cpp) == arms


@pytest.mark.parametrize("name", (
    "if-price", "ternary-price", "if-parity", "hour-if-price", "hour-if-parity",
    "hour-ternary-price", "sma-parity", "history-parity",
))
def test_chart_dependent_fixture_cpp_is_unchanged_by_constant_condition_pruning(
        name, monkeypatch):
    from pineforge_codegen.codegen.timeframe_values import TimeframeValues

    actual = transpile(source(name))
    monkeypatch.setattr(TimeframeValues, "_constant_bool", lambda self, node: None)
    assert actual == transpile(source(name))


def test_series_timeframe_catalog_lists_distinct_actionable_refusal_reasons():
    from pineforge_codegen import diagnostics_catalog

    reason = diagnostics_catalog()["codes"]["PF-E3111"]["args"]["reason"]
    assert reason == {"kind": "vocab", "values": [
        "the timeframe set is not closed at compile time",
        OUTSIDE_STATE_REASON,
        CHART_STATE_REASON,
        UNCOPIED_STATE_REASON,
    ]}
