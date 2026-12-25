"""Coded stops preserve legacy English and cannot be selected by Pine text."""

import json
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import (
    CPP_EMITTER_NAMES, CPP_STANDARD_MACROS, is_emitter_temporary,
)
from pineforge_codegen.codegen.run_stops import (
    RUN_STOP_SHIMS_CPP, TIMEZONE_STOP_SHIM_CPP, request_stop,
)
from pineforge_codegen.external_requests import request_stop_marker
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import compile_cpp, run_emitted_tu
from tests._legacy_cpp import _without_run_failure_scaffold
from tests.test_timestamp_rejected_zone import MISSPELLED_ZONE_MESSAGE
from tests.test_timezone_lambda_validation import _render_lambdas


PRELUDE = '//@version=6\nstrategy("coded stops")\n'
HELPERS = (
    "pine_no_data_stop", "pine_other_symbol_stop", "pine_array_stop",
    "pine_collection_stop", "pine_na_stop", "pine_limit_stop",
    "pine_unsupported_stop", "pine_string_stop", "pine_timezone_stop",
    "pine_engine_invariant",
    "note_run_failure", "note_run_failure_unknown",
    "_pf_invariant_at", "_pf_setting_failure_info_",
    "_pf_setting_error_base", "_pf_latched_setting_error",
    "_PFText", "_pf_text_end", "_pf_text_units", "_pf_text_check", "_pf_text_room",
    "_pf_text_repeat_room", "_pf_text_replace_room", "_pf_text_replace_all_room", "_pf_text_put",
)
SHIMS = (
    "_PF_NO_DATA_STOP", "_PF_OTHER_SYMBOL_STOP", "_PF_ARRAY_STOP",
    "_PF_COLLECTION_STOP", "_PF_NA_STOP", "_PF_LIMIT_STOP",
    "_PF_UNSUPPORTED_STOP", "_PF_STRING_STOP", "_PF_ENGINE_INVARIANT",
    "_PF_INVARIANT_AT", "_PF_SETTING_FAILURE",
    "_PF_TIMEZONE_STOP", "PINEFORGE_HAS_TIMEZONE_STOP_V1",
    "_PF_LIST_ROOM", "_PFListRoom", "_PF_LIST_MOST", "PINEFORGE_HAS_LIST_LIMITS_V1",
)
TEMPORARIES = (
    "_pf_number_text", "_pf_substring_text", "_pf_substring_begin",
    "_pf_substring_end", "_pf_substring_error", "_pf_substring_arg0",
    "_pf_array_new_size", "_pf_array_new_value", "_pf_array_new_size_type",
    "_pf_array_new_error",
)


# expectation corrected: runtime.error() stops the run with an empty message -> refused
# before the run, because it needs its message (tests/test_one_table_of_arguments.py).
@pytest.mark.parametrize("statement, expected", [
    ('runtime.error("positional")', 'pine_runtime_error(std::string("positional"))'),
    ('runtime.error(message = "named")', 'pine_runtime_error(std::string("named"))'),
    ('string text = switch\n    => runtime.error(message = "arm"), ""',
     'pine_runtime_error(std::string("arm"))'),
])
def test_runtime_error_messages(statement, expected):
    cpp = transpile(PRELUDE + statement + "\n")
    assert expected in cpp.split("class GeneratedStrategy", 1)[1]


@pytest.mark.parametrize("statement, expected", [
    ('runtime.error(message = "named")', "named"),
    ('string text = switch\n    => runtime.error(message = "arm"), ""', "arm"),
])
def test_runtime_error_really_throws(statement, expected):
    cpp = transpile(PRELUDE + statement + "\n")
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    try { strategy.on_source_bar(bar); assert(false); }
    catch (const std::exception& error) { std::cout << error.what(); }
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="runtime.error messages") == expected


def test_tonumber_evaluates_before_its_narrow_parse_catches():
    cpp = transpile(PRELUDE + '''
fail() =>
    runtime.error("argument stopped")
    "12"
amount = str.tonumber(fail())
strategy.entry("L", strategy.long, qty=amount)
''')
    statement = next(line for line in cpp.splitlines()
                     if "[&](std::string _pf_number_text)" in line)
    assert "_pf_number_text=" not in statement
    assert re.search(r"}\(\(.*fail\(\).*\)\)", statement)
    assert "std::stod(_pf_number_text)" in statement
    assert "catch (const std::invalid_argument&)" in statement
    assert "catch (const std::out_of_range&)" in statement
    assert "catch (...)" not in statement
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    try { strategy.on_source_bar(bar); assert(false); }
    catch (const std::exception& error) { std::cout << error.what(); }
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="tonumber stop propagation") == "argument stopped"


def test_stop_shims_compile_and_keep_english():
    cpp, bodies = _render_lambdas("America/Newyork")
    assert cpp.count(TIMEZONE_STOP_SHIM_CPP) == 1
    driver = r'''
#include <cassert>
#include <iostream>
template <typename Action>
void stop(Action action, const char* expected_code) {
    try { action(); assert(false); }
    catch (const std::exception& error) {
        assert(std::string(error.what()) == "unchanged");
        assert(std::string(run_failure_code_name(classify_run_failure(error).code)) == expected_code);
    }
}
int main() {
    stop([] { _PF_NO_DATA_STOP("request.financial", "request.financial(...)", 3, "unchanged"); }, "no_data_request");
    stop([] { _PF_OTHER_SYMBOL_STOP("request.security", "A:X", "request.security(...)", 3, "unchanged"); }, "other_symbol_request");
    stop([] { _PF_OTHER_SYMBOL_STOP("request.security_lower_tf", nullptr, "request.security_lower_tf(...)", 3, "unchanged"); }, "other_symbol_request");
    stop([] { _PF_ARRAY_STOP("index_out_of_bounds", "get", "unchanged"); }, "pine_array_error");
    stop([] { _PF_ARRAY_STOP("slice_range_inverted", "slice", "unchanged"); }, "pine_array_error");
    stop([] { _PF_ARRAY_STOP("empty_array_access", "first", "unchanged"); }, "pine_array_error");
    stop([] { _PF_ARRAY_STOP("size_invalid", "new", "unchanged"); }, "pine_array_error");
    stop([] { _PF_COLLECTION_STOP("historical_modified", "array", "unchanged"); }, "pine_array_error");
    stop([] { _PF_COLLECTION_STOP("historical_modified", "matrix", "unchanged"); }, "pine_array_error");
    stop([] { _PF_COLLECTION_STOP("na_reference", "array", "unchanged"); }, "pine_na_reference");
    stop([] { _PF_COLLECTION_STOP("na_reference", "matrix", "unchanged"); }, "pine_na_reference");
    stop([] { _PF_NA_STOP("udt_object", "unchanged"); }, "pine_na_reference");
    stop([] { _PF_LIMIT_STOP("udt_objects", 2147483647LL, "unchanged"); }, "pine_runtime_limit");
    stop([] { _PF_UNSUPPORTED_STOP("nested_heikinashi_request", 3, "unchanged"); }, "request_unsupported");
    stop([] { _PF_STRING_STOP("substring_out_of_range", "unchanged"); }, "pine_string_error");
    stop([] { _PF_STRING_STOP("format_index_overflow", "unchanged"); }, "pine_string_error");
    stop([] { _PF_ENGINE_INVARIANT("unchanged", std::runtime_error); }, "engine_invariant");
    try {
        const auto value = (TIMESTAMP_LAMBDA);
        std::cout << "unexpected timestamp value " << value;
        assert(false);
    } catch (const std::exception& error) {
        assert(std::string(error.what()) == std::string("Error before the first bar: ") + EXPECTED_MESSAGE);
        const auto failure = ::pineforge::classify_run_failure(error);
        assert(failure.code == ::pineforge::RunFailureCode::pine_timezone_error);
        assert(failure.args);
        assert(*failure.args == R"({"bar_index":-1,"function":"timestamp","zone":"America/Newyork"})");
    }
    std::cout << "all stops propagated";
}
'''
    driver = driver.replace("TIMESTAMP_LAMBDA", bodies[0])
    driver = driver.replace("EXPECTED_MESSAGE", json.dumps(MISSPELLED_ZONE_MESSAGE))
    assert run_emitted_tu(cpp, driver, opt="-O2", label="run stops") == "all stops propagated"


@pytest.mark.parametrize("helper", HELPERS + SHIMS + TEMPORARIES)
def test_helper_names_are_reserved(helper):
    assert (helper in CPP_EMITTER_NAMES or helper in CPP_STANDARD_MACROS
            or is_emitter_temporary(helper))
    cpp = transpile(PRELUDE + f"{helper} = close\nplot({helper})\n"
                    + 'stamp = timestamp("UTC", 2024, 1, 1, 0, 0)\n')
    assert cpp.count(TIMEZONE_STOP_SHIM_CPP) == 1
    assert not re.search(rf"\bdouble {helper}\b", cpp)
    compile_cpp(cpp, label=f"reserved {helper}")


@pytest.mark.parametrize(
    "helper", ["_PF_NO_DATA_STOP", "_pf_invariant_at", "_PF_TIMEZONE_STOP"],
)
def test_script_function_with_emitter_name_is_reserved(helper):
    cpp = transpile(PRELUDE + f"{helper}(value) => value + 1\n"
                    + f"result = {helper}(41)\n"
                    + 'stamp = timestamp("UTC", 2024, 1, 1, 0, 0)\n')
    assert cpp.count(TIMEZONE_STOP_SHIM_CPP) == 1
    assert not re.search(rf"\bdouble {helper}\(", cpp)
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{41.0, 41.0, 41.0, 41.0, 1.0, 0};
    strategy.on_source_bar(bar);
    assert(strategy.result == 42.0);
    std::cout << "reserved function ran";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="reserved function") == "reserved function ran"


def test_tonumber_script_temporary_name_is_not_captured():
    cpp = transpile(PRELUDE + '_pf_number_text = "12.5"\n'
                    + 'result = str.tonumber(_pf_number_text)\n')
    assert "_pf_number_text=_pf_number_text" not in cpp
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.on_source_bar(bar);
    assert(strategy.result == 12.5);
    std::cout << "number argument was not captured";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="tonumber argument name") == "number argument was not captured"


def test_feature_macro_is_reserved_and_shim_is_emitted_once():
    assert "PINEFORGE_HAS_RUN_FAILURE_CODES_V1" in CPP_STANDARD_MACROS
    cpp = transpile(PRELUDE + "PINEFORGE_HAS_RUN_FAILURE_CODES_V1 = close\n")
    assert cpp.count(RUN_STOP_SHIMS_CPP) == 1
    assert not re.search(r"\bdouble PINEFORGE_HAS_RUN_FAILURE_CODES_V1\b", cpp)


def test_legacy_normalization_keeps_actual_stop_calls_and_nested_settings_guards():
    cpp = transpile(PRELUDE + 'runtime.error(message="named")\n')
    normalized = _without_run_failure_scaffold(cpp)
    assert "PINEFORGE_HAS_RUN_FAILURE_CODES_V1" not in normalized
    assert 'pine_runtime_error(std::string("named"))' in normalized
    assert "#ifdef PF_SETTINGS_API_VERSION" in normalized
    assert "checked_settings::LatchedSettingsFailure" in normalized
    conditional = ("#ifndef PINEFORGE_HAS_RUN_FAILURE_CODES_V1\nlegacy_only();\n"
                   "#else\ncoded_only();\n#endif\n")
    assert _without_run_failure_scaffold(conditional) == "legacy_only();\n"


def test_setter_stop_metadata_has_only_literal_entrypoints_and_reasons():
    cpp = transpile(PRELUDE)
    for entrypoint in ("strategy_set_input", "strategy_set_override",
                       "strategy_set_magnifier_volume_weighted"):
        assert f'_PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "{entrypoint}",' in cpp
    assert '{"reason", reason}' in RUN_STOP_SHIMS_CPP
    # The older override setter refuses what the checked one refuses
    # (docs/PUBLIC_CONTRACT.md, "Optional generated settings extension").
    assert '_PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.message, "unparseable_value")' in cpp
    for entrypoint in ("strategy_set_input", "strategy_set_override",
                       "strategy_set_magnifier_volume_weighted"):
        assert f'_PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "{entrypoint}", _pf_error.what(), nullptr)' in cpp


@pytest.mark.parametrize("method, arguments", [
    ("get", "3"), ("set", "3, 5.0"), ("insert", "3, 5.0"),
    ("remove", "3"), ("percentrank", "3"), ("fill", "5.0, 0, 3"),
    ("slice", "0, 3"),
])
def test_array_bounds_have_literal_reason_and_method(method, arguments):
    cpp = transpile(PRELUDE + f"items = array.new_float(2)\narray.{method}(items, {arguments})\n")
    assert f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}",' in cpp


@pytest.mark.parametrize("method", ["first", "last", "pop", "shift"])
def test_empty_array_stops_have_literal_method(method):
    cpp = transpile(PRELUDE + f"items = array.new_float()\narray.{method}(items)\n")
    assert f'_PF_ARRAY_STOP("empty_array_access", "{method}", "Cannot use {method}() if array is empty.")' in cpp


def test_collection_and_udt_stop_sites_are_coded():
    cpp = transpile(PRELUDE + '''
type Record
    float value
var record = Record.new(close)
items = array.from(record.value)
count = array.size(items[1])
''')
    for fragment in (
        '_PF_COLLECTION_STOP("historical_modified", "array",',
        '_PF_COLLECTION_STOP("na_reference", "array",',
        '_PF_NA_STOP("udt_object", "UDT access on na or invalid object ID")',
        '_PF_LIMIT_STOP("udt_objects", 2147483647LL, "UDT object-ID capacity exceeded")',
        '_PF_ENGINE_INVARIANT("UDT checkpoint generation exhausted", std::overflow_error)',
        '_PF_ENGINE_INVARIANT("invalid UDT undo generation", std::runtime_error)',
        '_PF_ENGINE_INVARIANT("invalid UDT coordinator checkpoint token", std::runtime_error)',
        '_PF_ENGINE_INVARIANT("UDT arena requires undo coordinator", std::invalid_argument)',
        '_PF_ENGINE_INVARIANT("UDT coordinator checkpoint is not active", std::runtime_error)',
        '_PF_ENGINE_INVARIANT("invalid UDT checkpoint token", std::runtime_error)',
        '_PF_INVARIANT_AT(_pf_records_, index)',
    ):
        assert fragment in cpp
    compile_cpp(cpp, label="collection and UDT coded stops")


@pytest.mark.parametrize("symbol, literal", [('"A:X"', '"A:X"'), ('symbol', "nullptr")])
def test_other_symbol_metadata_never_reads_the_computed_symbol(symbol, literal):
    cpp = transpile(PRELUDE + 'symbol = input.string("A:X")\n'
                    + f'price = request.security({symbol}, "60", close)\n'
                    + 'strategy.entry("L", strategy.long, qty=price)\n')
    body = cpp.split("class GeneratedStrategy", 1)[1]
    assert f'_PF_OTHER_SYMBOL_STOP("request.security", {literal},' in body
    assert '_PF_OTHER_SYMBOL_STOP("request.security", _pf_symbol,' not in body


def test_forged_english_does_not_select_a_request_stop():
    english = 'request.security("A:X", "60", ...) at line 3: no data is pinned for this request, and its value was read'
    cpp = transpile(PRELUDE + f"runtime.error({json.dumps(english)})\n")
    body = cpp.split("class GeneratedStrategy", 1)[1]
    assert "pine_runtime_error(std::string(" in body
    assert "_PF_NO_DATA_STOP(" not in body and "_PF_OTHER_SYMBOL_STOP(" not in body


def test_request_stop_escapes_only_compile_time_metadata():
    marker = {"function": "request.security", "kind": "other_symbol", "symbol_literal": 'A:"X',
              "call": 'request.security("A:\"X", "60", ...)', "line": 7,
              "message": 'quote " and newline\n'}
    stop = request_stop(marker)
    assert '\\"' in stop and '\\n' in stop
    assert '\n' not in stop


@pytest.mark.parametrize("expression, expected", [
    ('request.financial("A:X", "TOTAL_SHARES_OUTSTANDING", "FQ")',
     'request.financial("A:X", "TOTAL_SHARES_OUTSTANDING", ...)'),
    ('request.security(input.symbol("A:X"), "60", close)',
     'request.security(input.symbol("A:X") at line 3, "60", ...)'),
])
def test_request_call_omits_only_its_top_level_line_suffix(expression, expected):
    source = PRELUDE + f"price = {expression}\n"
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    marker = request_stop_marker(program.body[-1].value)
    call, line, english = marker["call"], marker["line"], marker["message"]
    assert call == expected
    assert line == 3
    assert f"{call} at line {line}: no data is pinned for this request, and its value was read" == english


def test_checked_string_and_array_operations():
    cpp = transpile(PRELUDE + '''
text = str.substring("abcd", 1, 3)
value = str.tonumber("12.5")
missing = str.tonumber("not a number")
overflow = str.tonumber("1e9999")
formatted = str.format("{0} {1}", "text", 7)
items = array.new_int(2, 3)
''')
    assert "[&](const std::string& _pf_substring_text," in cpp
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.on_source_bar(bar);
    assert(strategy.text == "bc");
    assert(strategy.value == 12.5);
    assert(is_na(strategy.missing));
    assert(is_na(strategy.overflow));
    assert(strategy.formatted == "text 7");
    assert(strategy.items.size() == 2 && strategy.items[0] == 3);
    const auto format = [](const std::string& number) {
        return pine_str_format_tv("{" + number + "}", {_PFTvFormatValue(1)});
    };
    const auto stop = [&](const std::string& number) -> std::string {
        try { format(number); }
        catch (const std::exception& error) { return error.what(); }
        return "no stop";
    };
    const auto reason = [&](const std::string& pattern) -> std::string {
        try { pine_str_format_tv(pattern, {_PFTvFormatValue("text")}); }
        catch (const std::exception& error) {
            const auto failure = ::pineforge::classify_run_failure(error);
            return failure.args ? *failure.args : "no arguments";
        }
        return "no stop";
    };
    assert(reason("{0") == R"({"reason":"format_pattern_invalid"})");
    assert(reason("{a}") == R"({"reason":"format_pattern_invalid"})");
    assert(reason("{0,number}") == R"({"reason":"format_argument_type"})");
    assert(reason("{10000}") == R"({"reason":"format_index_overflow"})");
    // A number without its argument stays as text up to 9999.
    assert(format("1") == "{1}" && format("9999") == "{9999}");
    for (const std::string number : {"10000", "10001", "999999999"})
        assert(stop(number) == number + " exceeds the ArgumentIndex implementation limit");
    for (const std::string number : {"2147483648", "99999999999999999999"})
        assert(stop(number) == "can't parse argument number: " + number);
    std::cout << "valid operations unchanged; overflow stopped";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="checked string operations") == "valid operations unchanged; overflow stopped"


def test_a_faulty_format_pattern_or_argument_stops_the_run():
    rows = [
        # Recorded on TradingView, word for word.
        ('text := str.format("a {0", 7)', "stop: Unmatched braces in the pattern."),
        ('text := str.format("{0,number,currency} {", 1234.5, "text")',
         "stop: Unmatched braces in the pattern."),
        ('text := str.format("{a} x", 7)', "stop: can't parse argument number: a"),
        ('text := str.format("{9} {x} {0,unknown,style}", 1234.5, "text")',
         "stop: can't parse argument number: x"),
        ('text := str.format("{18446744073709551616}:{0}", 7)',
         "stop: can't parse argument number: 18446744073709551616"),
        ('text := str.format("{}", 7)', "stop: can't parse argument number: "),
        ('text := str.format("{0,number,#.####} and x", "1.2345")',
         "stop: Cannot format given Object as a Number"),
        ('''text := str.format("'{0}' '' {1,number,percent}", 1234.5, "text")''',
         "stop: Cannot format given Object as a Number"),
        ('text := str.format("{0,date,short}", "text")',
         "stop: Cannot format given Object as a Date"),
        ('text := str.format("{9999}", 7)', "text: {9999}"),
        ('text := str.format("{10000}", 7)',
         "stop: 10000 exceeds the ArgumentIndex implementation limit"),
        ('text := str.format("{00000000001}:{00000000000}", 7, 8)', "text: 8:7"),
        ('''text := str.format("'{0}'", 7)''', "text: {0}"),
        # Of two faults the pattern's comes first.
        ('text := str.format("{0,number} {", "text")',
         "stop: Unmatched braces in the pattern."),
        ('text := str.format("{ 0}", 7)', "stop: can't parse argument number:  0"),
        ('text := str.format("{0 }", 7)', "stop: can't parse argument number: 0 "),
        ('text := str.format("{0,unknown}", 7)', "stop: unknown format type: unknown"),
        # Number patterns that Java refuses (24 December 2026).
        ('text := str.tostring(1.234, "#.#0")',
         'stop: Incorrect `format` used in `str.tostring()`: "#.#0".'),
        ('text := str.tostring(1.234, "0#")',
         'stop: Incorrect `format` used in `str.tostring()`: "0#".'),
        ('text := str.tostring(1.234, "#,")',
         'stop: Incorrect `format` used in `str.tostring()`: "#,".'),
        ('text := str.format("{0,number,#.#0}", 1.25)', 'stop: Malformed pattern "#.#0"'),
        # Derived from Java's MessageFormat, not recorded.
        ('text := str.format("{0} {1,number,0#}", 7)', 'stop: Malformed pattern "0#"'),
        # A missing number is never asked for its places.
        ('text := str.tostring(float(na), "0#")', "text: NaN"),
        ('text := str.format("{-1}", 7)', "stop: negative argument number: -1"),
        ('text := str.format("{0,number}", true)',
         "stop: Cannot format given Object as a Number"),
        ('text := str.format("{0,time}", "text")',
         "stop: Cannot format given Object as a Date"),
        ('text := str.format("{0,choice,0#a}", "text")',
         "stop: Cannot format given Object as a Number"),
        # A choice without a number in front of its sign, with a word there, with limits
        # that don't grow and with a sign inside a text.
        *((f'text := str.format("{{0,choice,{choices}}}", 7)',
           f"stop: Choice Pattern incorrect: {choices}")
          for choices in ("#a", "x#a", "1#a|1#b", "0#a#b")),
        ('text := str.format("{0,choice}", 7)', "stop: Index 0 out of bounds for length 0"),
        # The text that is taken is a pattern, too.
        ('text := str.format("{0,choice,0#{x}}", 7)', "stop: can't parse argument number: x"),
        # TradingView's manual: with arguments, log.*() formats as str.format()
        # does. A message alone is no pattern.
        ('log.error("{0} {", 7)', "stop: Unmatched braces in the pattern."),
        ('log.warning("{0,choice,#a}", 7)', "stop: Choice Pattern incorrect: #a"),
        ('log.error("{0} {")', "text: "),
    ]
    cpp = transpile(PRELUDE + 'string text = ""\n' + "".join(
        f"if close == {row}\n    {statement}\n"
        for row, (statement, _) in enumerate(rows, start=1)))
    driver = r'''
#include <iostream>
int main() {
    for (int row = 1; row <= ROWS; ++row) {
        GeneratedStrategy strategy;
        const double price = row;
        Bar bar{price, price, price, price, 1.0, row};
        strategy.run(&bar, 1);
        if (strategy.last_error().empty()) std::cout << "text: " << strategy.text << "\n";
        else std::cout << "stop: " << strategy.last_error() << "\n";
    }
}
'''.replace("ROWS", str(len(rows)))
    output = run_emitted_tu(cpp, driver, opt="-O2", label="format patterns")
    assert output.splitlines() == [expected for _, expected in rows]


# TradingView printed a number with each of these (recorded on 23 December 2026, the last one
# a day later).
READ_PATTERNS = (
    "", "x", "Price: ", "#", "#.", "0.", ".##", ".00", "#.00", "#.##", "00", "000.0", "00.00",
    "0,0", "0,000", "00,0000", "0,000.0", "#,###", "#,####", "#,##0.00", "#,##0.0##", "#,##,##0.00",
    "#,###.00", "#00.##", "#.1", "#.##1", "#.#2", "$#,##0.00", "¤#.##", "x #.## y", "#.## USD",
    "%#.##", "#.##%", "0.0000%", "‰", "#.##‰", "#.##'%'", "#.## o''clock", "#.##'x''y'",
    "'a;b' #.##", "#E0", "#.##E0", "0.00E00", "0.##E0 USD", "##0.##E0", "00.#E00",
    "x#.##;", "x#.##;x#.##", "#.##;neg", "#.00;-0", "#.##;(#.##%)", "+0.0%;-0.0%",
    "#,##0.00;(#,##0.00)", "up 0.00;down 0.0", "0 0",
)
# Java takes these, too: the places behind a text go on counting.
PLACES_BEHIND_A_TEXT = ("# ##0.00", "0.00 of 100", "#, ##0")
# What Java's DecimalFormat says of the others. TradingView shows its words in str.format: recorded
# for the first (24 December 2026), and that the next two, "0 o'clock", "0.00EUR" and "0%%" stop
# the run.
REFUSED_PATTERNS = {
    "#.#0": "Malformed", "0#": "Malformed", "#,": "Malformed",
    # A place that may stay empty stands on the wrong side.
    "0#.0": "Unexpected '0' in", "0#0": "Unexpected '0' in", "0.0#0": "Unexpected '0' in",
    "0#.#": "Malformed", "#.##0": "Malformed",
    # A comma without a place behind it in front of the point, and a quote that stays open.
    "#,.00": "Malformed", "0.0,0": "Malformed", "0 o'clock": "Malformed",
    "0.0.0": "Multiple decimal separators in",
    # An E behind the places asks for the places of an exponent.
    "0.00EUR": "Malformed exponential", "#E": "Malformed exponential",
    "0%%": "Too many percent/per mille characters in",
    "%0‰": "Too many percent/per mille characters in",
    ";0": "Unquoted special character ';' in", "0;-0;x": "Unquoted special character ';' in",
    # The places behind a text count with those in front of it. Recorded for the first, that it
    # stops the run.
    "#.## pts.": "Multiple decimal separators in", "#.## of 100": "Malformed", "0 #": "Malformed",
    "0E0 0E0": "Multiple exponential symbols in",
}


def test_a_number_pattern_is_refused_where_java_refuses_it():
    cpp = transpile(PRELUDE + 'text = str.tostring(close, "#")\n')
    read = (*READ_PATTERNS, *PLACES_BEHIND_A_TEXT)
    patterns = (*read, *REFUSED_PATTERNS)
    driver = ("#include <iostream>\nint main() {\n    for (const std::string pattern : {"
              + ", ".join(map(json.dumps, patterns))
              + '})\n        std::cout << _pf_tv_pattern_fault(pattern) << "\\n";\n}\n')
    said = run_emitted_tu(cpp, driver, opt="-O0", label="number patterns").split("\n")
    assert dict(zip(patterns, said)) == {
        **dict.fromkeys(read, ""),
        **{pattern: f'{words} pattern "{pattern}"' for pattern, words in REFUSED_PATTERNS.items()}}


@pytest.mark.parametrize("body, english", [
    ('items = array.new_float(-1)', "cannot create std::vector larger than max_size()"),
    ('text = str.substring("abc", 5)', "basic_string::substr"),
])
def test_invalid_sizes_and_substring_stop(body, english):
    cpp = transpile(PRELUDE + body + "\n")
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    try { strategy.on_source_bar(bar); assert(false); }
    catch (const std::exception& error) { std::cout << error.what(); }
}
'''
    assert english in run_emitted_tu(cpp, driver, opt="-O2", label="checked invalid size or substring")


def test_a_missing_array_size_builds_the_empty_array_and_the_run_goes_on():
    # 7f2cdbd1: TradingView builds an empty array for a size that is na and the
    # script goes on; a size that is present and invalid (-1, above) keeps its stop.
    cpp = transpile(PRELUDE + "items = array.new_float(int(na))\n")
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.on_source_bar(bar);
    assert(strategy.items.empty());
    std::cout << "empty array, run went on";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="missing array size") == "empty array, run went on"


def test_checked_substring_keeps_argument_single_evaluation_order():
    cpp = transpile(PRELUDE + '''
type State
    int order
var state = State.new(0)
text() =>
    state.order := state.order * 10 + 1
    "abcd"
begin() =>
    state.order := state.order * 10 + 2
    1
end() =>
    state.order := state.order * 10 + 3
    3
result = str.substring(text(), begin(), end())
order_snapshot = state.order
''')
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.on_source_bar(bar);
    assert(strategy.result == "bc");
    assert(strategy.order_snapshot == 123);
    std::cout << "substring arguments retained their order";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="checked substring argument order") == "substring arguments retained their order"


def test_wrapper_keeps_the_inner_code_not_its_english():
    cpp = transpile(PRELUDE)
    before = "try { _pf_run_backtest_full_impl(s, bars, n, input_tf, script_tf, bar_magnifier, magnifier_samples, magnifier_dist, out); }"
    after = 'try { _PF_NO_DATA_STOP("request.financial", "request.financial(...)", 3, "copied text"); }'
    assert cpp.count(before) == 1
    cpp = cpp.replace(before, after)
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    ReportC report{};
    run_backtest_full(&strategy, nullptr, 0, "", "", 0, 4, 0, &report);
    assert(strategy.last_error() == "run_backtest_full: copied text");
    assert(std::string(run_failure_code_of(strategy)) == "no_data_request");
    assert(std::string(run_failure_args_of(strategy)) == R"args({"call":"request.financial(...)","function":"request.financial","line":3})args");
    std::cout << "wrapper kept failure";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="wrapper inner code") == "wrapper kept failure"


def test_setter_latch_retains_its_first_code_and_native_exception_type():
    cpp = transpile(PRELUDE + 'quantity = input.float(1.0, "Quantity")\n')
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    // The older override setter refuses what the checked one refuses, with the same words
    // (docs/PUBLIC_CONTRACT.md, "Optional generated settings extension").
    GeneratedStrategy strategy, other;
    char refused[256]{};
    assert(strategy_set_override_checked(&other, "initial_capital", "invalid", refused, sizeof(refused))
           == PF_SETTINGS_INVALID_ARGUMENT);
    const std::string failure = std::string("strategy_set_override: ") + refused;
    strategy_set_override(&strategy, "initial_capital", "invalid");
    assert(refused[0] && strategy.last_error() == failure);
    strategy_set_override(&strategy, "slippage", "invalid");
    assert(strategy.last_error() == failure);
    try { strategy._pf_require_settings_ok(); assert(false); }
    catch (const checked_settings::LatchedSettingsFailure& error) {
        assert(std::string(error.what()) == failure);
        assert(classify_run_failure(error).code == RunFailureCode::setting_rejected);
    }
    assert(std::string(run_failure_code_of(strategy)) == "setting_rejected");
    assert(std::string(run_failure_args_of(strategy)) == R"({"entrypoint":"strategy_set_override","reason":"unparseable_value"})");
    std::cout << "first setting refusal retained";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="setter failure code") == "first setting refusal retained"


@pytest.mark.parametrize("entrypoint, original, exception", [
    ("strategy_set_input", "set_input(key, value)", 'std::runtime_error("not a parse")'),
    ("strategy_set_magnifier_volume_weighted", "set_magnifier_volume_weighted(on != 0)", "17"),
])
def test_nonparse_setter_failure_omits_the_parse_reason(entrypoint, original, exception):
    cpp = transpile(PRELUDE)
    before = f"try {{ static_cast<GeneratedStrategy*>(s)->{original}; }}"
    assert cpp.count(before) == 1
    cpp = cpp.replace(before, f"try {{ throw {exception}; }}")
    invocation = ('strategy_set_input(&strategy, "value", "text");'
                  if entrypoint == "strategy_set_input" else
                  'strategy_set_magnifier_volume_weighted(&strategy, 1);')
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    INVOCATION
    assert(std::string(run_failure_code_of(strategy)) == "setting_rejected");
    assert(std::string(run_failure_args_of(strategy)) == R"({"entrypoint":"ENTRYPOINT"})");
    assert(!strategy.last_error().empty());
    std::cout << "nonparse setting refusal retained";
}
'''.replace("INVOCATION", invocation).replace("ENTRYPOINT", entrypoint)
    assert run_emitted_tu(cpp, driver, opt="-O2", label="nonparse setter reason") == "nonparse setting refusal retained"


def test_checked_construction_exposes_the_original_error():
    cpp = transpile(PRELUDE)
    assert cpp.count("        this->configure_pine_strategy(cfg);") == 1
    cpp = cpp.replace("        this->configure_pine_strategy(cfg);", '        throw std::runtime_error("constructor stopped");')
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    assert(strategy_create(nullptr) == nullptr);
    void* strategy = nullptr;
    char error[64];
    assert(strategy_create_checked(nullptr, &strategy, error, sizeof(error)) == PF_SETTINGS_EXCEPTION);
    assert(strategy == nullptr && std::string(error) == "constructor stopped");
    std::cout << "checked creation kept text";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="checked creation failure") == "checked creation kept text"


def test_legacy_construction_keeps_ignoring_reserved_params_json():
    cpp = transpile(PRELUDE)
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    const char* parameter_values[] = {nullptr, "", "{}", "{\"legacy\":1}"};
    for (const char* parameters : parameter_values) {
        void* strategy = strategy_create(parameters);
        assert(strategy != nullptr);
        strategy_free(strategy);
    }
    void* strategy = nullptr;
    char error[128];
    assert(strategy_create_checked("{}", &strategy, error, sizeof(error)) == PF_SETTINGS_UNSUPPORTED);
    assert(strategy == nullptr);
    std::cout << "legacy creation still ignores reserved parameters";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O2", label="legacy create compatibility") == "legacy creation still ignores reserved parameters"


def test_matrix_collection_history_uses_its_literal_collection():
    cpp = transpile(PRELUDE + 'var values = matrix.new<float>(1, 1, 2.0)\ncount = matrix.rows(values[1])\n')
    assert '_PF_COLLECTION_STOP("historical_modified", "matrix",' in cpp
    assert '_PF_COLLECTION_STOP("na_reference", "matrix",' in cpp
    compile_cpp(cpp, label="matrix collection code")
