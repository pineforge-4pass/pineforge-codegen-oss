"""A closed trade's text is compared like any other text of a script. The engine
lends it (codegen/lent_texts.py), and a written text is compared where it stands."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._numeric_expected import integer_store
from tests.test_runtime_var_initialization import _compile_and_run


_HEADER = '//@version=6\nstrategy("closed trade text")\n'


def _assert_retains_rows(cpp: str) -> None:
    # The getter reads a closed row, so the export is 1 and retirement stays off.
    assert "int strategy_reads_trade_history(void) {\n        return 1;\n" in cpp
    assert "set_trade_history_streamable(true);" not in cpp


_LOOP_COMPARISONS = [
    # The single stored L matches once.
    ('strategy.closedtrades.entry_id(i) == "L"', "1\n"),
    # Reversing equality keeps index i and the one matching stored L.
    ('"L" == strategy.closedtrades.entry_id(i)', "1\n"),
    # The stored L gives inequality zero hits.
    ('strategy.closedtrades.entry_id(i) != "L"', "0\n"),
    # Reversed inequality also gives zero hits.
    ('"L" != strategy.closedtrades.entry_id(i)', "0\n"),
]

_LOOP_SOURCE = (
    "matches = 0\n"
    "for i = 0 to strategy.closedtrades - 1\n"
    "    if {expression}\n"
    "        matches += 1\n"
)


def _entry_id(requested: bool) -> str:
    """The getter that a script calls: a request's expression takes a string."""
    return "closed_trade_entry_id" if requested else "closed_trade_entry_id_text"


@pytest.mark.parametrize("requested", [False, True], ids=["chart", "request"])
def test_na_trade_index_reuses_typed_na_coercion(requested):
    expression = 'strategy.closedtrades.entry_id(na) == "L"'
    value = (f'request.security(syminfo.tickerid, "60", {expression})'
             if requested else expression)
    cpp = transpile(_HEADER + f"result = {value}\n")
    # Bare na emits na<double>(), then the int slot directly selects na<int>().
    expected = f'({_entry_id(requested)}(na<int>()) == std::string_view("L"))'
    target = "_req_sec_0" if requested else "result"
    assert f"{target} = {expected};" in cpp
    assert cpp.count(expected) == 1
    _assert_retains_rows(cpp)


# The C++ of these rows moved, no value did: test_comparisons_execute_in_source_host holds them.
_TEXT_EMISSION = [
    # A written text is compared with the text that the engine lends.
    ('strategy.closedtrades.entry_id(0) == "L"',
     '(closed_trade_entry_id_text(0) == std::string_view("L"))'),
    # With the text on the left, both operands keep their places.
    ('"L" != strategy.closedtrades.exit_comment(0)',
     '(std::string_view("L") != closed_trade_exit_comment_text(0))'),
    # A literal with a NUL keeps its whole length: the view is given the
    # emitted byte count (L, NUL and tail are six bytes), so the text is not
    # cut at the NUL.
    ('strategy.closedtrades.entry_id(0) == "L\0tail"',
     r'(closed_trade_entry_id_text(0) == std::string_view("L\000tail", 6))'),
    # The same holds when the literal is on the left.
    ('"L\0tail" != strategy.closedtrades.entry_id(0)',
     r'(std::string_view("L\000tail", 6) != closed_trade_entry_id_text(0))'),
    # The other three texts of a trade are lent as well.
    ('strategy.closedtrades.exit_id(0) == "\0"',
     r'(closed_trade_exit_id_text(0) == std::string_view("\000", 1))'),
    ('strategy.closedtrades.entry_comment(0) != "\0"',
     r'(closed_trade_entry_comment_text(0) != std::string_view("\000", 1))'),
    ('"\0" == strategy.closedtrades.exit_comment(0)',
     r'(std::string_view("\000", 1) == closed_trade_exit_comment_text(0))'),
    # Two lent texts are compared where both lie.
    ('strategy.closedtrades.entry_id(0) == strategy.closedtrades.exit_id(1)',
     '(closed_trade_entry_id_text(0) == closed_trade_exit_id_text(1))'),
    # Inequality between two getters also remains an ordinary comparison.
    ('strategy.closedtrades.exit_comment(1) != strategy.closedtrades.entry_comment(0)',
     '(closed_trade_exit_comment_text(1) != closed_trade_entry_comment_text(0))'),
    # An input-backed variable remains a variable, even with a literal default.
    ('strategy.closedtrades.entry_id(0) == wanted',
     '(closed_trade_entry_id_text(0) == wanted)'),
    # Reversed variable inequality keeps both its order and its operator.
    ('wanted != strategy.closedtrades.exit_id(0)',
     '(wanted != closed_trade_exit_id_text(0))'),
    # The text a function returns is compared the same way.
    ('strategy.closedtrades.entry_comment(0) == textValue()',
     '(closed_trade_entry_comment_text(0) == textValue())'),
    # So is a trade's text that a function returns.
    ('tradeText() == "L"', '(tradeText() == std::string_view("L"))'),
    # A variable of the script is a std::string: it keeps the text it is given.
    ('strategy.closedtrades.entry_id(0)', 'closed_trade_entry_id_text(0)'),
    ('strategy.closedtrades.exit_id(0)', 'closed_trade_exit_id_text(0)'),
    ('strategy.closedtrades.entry_comment(0)', 'closed_trade_entry_comment_text(0)'),
    ('strategy.closedtrades.exit_comment(0)', 'closed_trade_exit_comment_text(0)'),
    # A join takes strings: its ``+`` checks the length of the joined text.
    ('strategy.closedtrades.entry_id(0) + "!"',
     '(std::string(closed_trade_entry_id_text(0)) + std::string("!"))'),
    ('strategy.closedtrades.entry_id(0) + strategy.opentrades.entry_comment(0)',
     '(std::string(closed_trade_entry_id_text(0)) + std::string(open_trade_entry_comment_text(0)))'),
    # Open-trade text is compared the same way.
    ('strategy.opentrades.entry_id(0) == "L"',
     '(open_trade_entry_id_text(0) == std::string_view("L"))'),
    ('strategy.position_entry_name == "L"',
     '(position_entry_name_text() == std::string_view("L"))'),
    # An ordinary comparison makes no string of its literal either.
    ('wanted == "L"', '(wanted == std::string_view("L"))'),
    # A search only reads both texts.
    ('str.contains(strategy.closedtrades.entry_id(0), "L")',
     '(closed_trade_entry_id_text(0).find(std::string_view("L")) != std::string::npos)'),
    ('str.startswith(strategy.closedtrades.entry_id(0), "L")',
     '(closed_trade_entry_id_text(0).substr(0, std::string_view("L").length()) == std::string_view("L"))'),
]


@pytest.mark.parametrize("expression, expected", _TEXT_EMISSION)
def test_texts_are_lent_to_who_only_reads_them(expression, expected):
    source = (_HEADER
              + 'wanted = input.string("L", "Wanted")\n'
              + 'textValue() => "L"\n'
              + 'tradeText() => strategy.closedtrades.entry_id(0)\n'
              + f"result = {expression}\n")
    assert f"result = {expected};" in transpile(source)


# The rows that name nothing of that script. A request's C++ keeps what it works out in
# names that take the type of their value, and joins them later: it takes strings.
@pytest.mark.parametrize("expression, expected", [
    *((expression, expected.replace("_text(", "(")) for expression, expected in _TEXT_EMISSION[:9]),
    ('strategy.closedtrades.entry_id(0) + "!"', '(closed_trade_entry_id(0) + std::string("!"))'),
])
def test_requested_texts_are_compared_as_strings(expression, expected):
    cpp = transpile(_HEADER
                    + f'result = request.security(syminfo.tickerid, "60", {expression})\n')
    assert f"_req_sec_0 = {expected};" in cpp
    _assert_retains_rows(cpp)


def test_a_request_takes_the_name_of_the_position_as_a_string():
    cpp = transpile(_HEADER + 'result = request.security(syminfo.tickerid, "60", '
                    'strategy.position_entry_name + "!")\n')
    assert '_req_sec_0 = (position_entry_name() + std::string("!"));' in cpp


@pytest.mark.parametrize("requested", [False, True], ids=["chart", "request"])
def test_fractional_trade_index_reuses_na_preserving_coercion(requested):
    # TradingView takes 3 / 4 for an int trade_num. Division keeps its fraction.
    expression = 'strategy.closedtrades.entry_id(3 / 4) == "L"'
    value = (f'request.security(syminfo.tickerid, "60", {expression})'
             if requested else expression)
    cpp = transpile(_HEADER + f"result = {value}\n")
    # 0.75 narrows to index 0; the existing cast binds its source exactly once.
    quotient = "((double)(3) / (double)(4))"
    expected = f'({_entry_id(requested)}({integer_store(quotient)}) == std::string_view("L"))'
    target = "_req_sec_0" if requested else "result"
    assert f"{target} = {expected};" in cpp
    assert cpp.count(f"auto _pf_v = ({quotient});") == 1


_RUNTIME_ROWS = [
    # Identical one-byte fields give equality, inequality, reversed equality, inequality.
    ('std::string("L")', '"L"', "0", "1010 1010 1010 1010\n"),
    # Different fields make both equalities false and both inequalities true.
    ('std::string("other")', '"L"', "0", "0101 0101 0101 0101\n"),
    # At index zero the stored L differs from the empty literal in both orders.
    ('std::string("L")', '""', "0", "0101 0101 0101 0101\n"),
    # Two plus three UTF-8 bytes compare equal.
    ('std::string("é猫")', '"é猫"', "0", "1010 1010 1010 1010\n"),
    # Both spellings decode to a, quote, backslash, newline and tab.
    (r'std::string("a\"\\\n\t")', r'"a\"\\\n\t"', "0", "1010 1010 1010 1010\n"),
    # A negative index reads the same empty text as the existing getter.
    ('std::string("L")', '""', "-1", "1010 1010 1010 1010\n"),
    # One row has no index 1; its empty result differs from L.
    ('std::string("L")', '"L"', "1", "0101 0101 0101 0101\n"),
    # Truncation toward zero makes 3 / 4 (0.75) read the one stored row at index 0.
    ('std::string("L")', '"L"', "3 / 4", "1010 1010 1010 1010\n"),
    # A literal with a NUL keeps its six bytes, so it differs from the stored L.
    ('std::string("L")', '"L\0tail"', "0", "0101 0101 0101 0101\n"),
]

_EMPTY_ID_REFUSAL = (
    "The 'strategy.entry' call requires a non-empty 'id'.",
    ('"argument":"RE10131"',),
)
_NUL_ID_REFUSAL = (
    "strategy identifiers cannot contain NUL or unit separator",
    ('"argument":"id"', '"rule":"unsupported_combination"'),
)
_REFUSAL_ROWS = [
    ('std::string()', '""', "0", *_EMPTY_ID_REFUSAL),
    ('std::string()', '"L"', "0", *_EMPTY_ID_REFUSAL),
    (r'std::string("L\0tail", 6)', '"L"', "0", *_NUL_ID_REFUSAL),
    (r'std::string("L\0tail", 6)', '"L\0tail"', "0", *_NUL_ID_REFUSAL),
]

_FIELDS = ("entry_id", "exit_id", "entry_comment", "exit_comment")
_FORMS = (("eq", "{read} == {literal}"), ("ne", "{read} != {literal}"),
          ("req", "{literal} == {read}"), ("rne", "{literal} != {read}"))

_SEEDED_HOST = r'''
#include <iostream>
#include <utility>
#include <pineforge/run_failure.hpp>

class TextStrategy : public GeneratedStrategy {
    std::string text_;
public:
    explicit TextStrategy(std::string text) : text_(std::move(text)) {}
    void on_source_bar(const Bar& bar) override {
        if (bar_index_ == 0) {
            strategy_entry(text_, true, na<double>(), na<double>(), 1.0, text_, "", 0, -1);
        } else if (bar_index_ == 1) {
            // Sell the one unit with our own exit ID. strategy_close would relabel it.
            strategy_order(text_, false, 1.0, na<double>(), na<double>(), "", 0, text_);
        }
        GeneratedStrategy::on_source_bar(bar);
    }
};
'''


def _seeded_driver(stored: str, output: str) -> str:
    return _SEEDED_HOST + rf'''
int main() {{
    Bar bars[] = {{
        Bar{{100.0, 100.0, 100.0, 100.0, 1.0, 60000}},
        Bar{{100.0, 100.0, 100.0, 100.0, 1.0, 120000}},
        Bar{{100.0, 100.0, 100.0, 100.0, 1.0, 180000}},
    }};
    TextStrategy strategy{{{stored}}};
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) {{
        std::cerr << "LASTERR " << strategy.last_error() << "\n";
        std::cerr << "ARGS " << pineforge::run_failure_args_of(strategy) << "\n";
        std::cerr << "TRADES " << strategy.trade_count() << "\n";
        return 2;
    }}
    if (strategy.trade_count() != 1) return 3;
    std::cout{output} << "\n";
}}
'''


@pytest.mark.parametrize("expression, expected_stdout", _LOOP_COMPARISONS)
def test_loop_variable_comparisons_execute_in_source_host(expression, expected_stdout):
    cpp = transpile(_HEADER + _LOOP_SOURCE.format(expression=expression))
    driver = _seeded_driver('std::string("L")', " << strategy.matches")
    assert _compile_and_run(cpp + driver) == expected_stdout


def _comparison_program(stored: str, literal: str, index: str) -> str:
    body = []
    output = []
    for field in _FIELDS:
        read = f"strategy.closedtrades.{field}({index})"
        for suffix, form in _FORMS:
            name = f"{field}_{suffix}"
            body.append(f"{name} = {form.format(read=read, literal=literal)}\n")
            output.append(f" << strategy.{name}")
        output.append(' << " "')
    cpp = transpile(_HEADER + "".join(body))
    _assert_retains_rows(cpp)
    return cpp + _seeded_driver(stored, "".join(output[:-1]))


@pytest.mark.parametrize("stored, literal, index, expected", _RUNTIME_ROWS)
def test_comparisons_execute_in_source_host(stored, literal, index, expected):
    assert _compile_and_run(_comparison_program(stored, literal, index)) == expected


def _run_for_refusal(program: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    # A build failure is fatal, but the test needs the driver's exit code and stderr.
    compile_env.skip_if_no_engine_lib()
    assert compile_env._COMPILER is not None and compile_env._ENGINE_LIB is not None
    source = tmp_path / "closed_trade.cpp"
    executable = tmp_path / "closed_trade"
    source.write_text(program)
    subprocess.run([
        compile_env._COMPILER, "-std=c++17", "-O0", *compile_env.STRATEGY_FP_FLAGS,
        *compile_env._include_flags(isolate_headers=False),
        str(source), str(compile_env._ENGINE_LIB), "-pthread", "-o", str(executable),
    ], check=True)
    return subprocess.run([str(executable)], capture_output=True, text=True)


@pytest.mark.parametrize("stored, literal, index, message, arg_fragments", _REFUSAL_ROWS)
def test_invalid_entry_id_refused_in_source_host(
    stored, literal, index, message, arg_fragments, tmp_path,
):
    run = _run_for_refusal(_comparison_program(stored, literal, index), tmp_path)
    assert run.returncode == 2, run.stderr
    lines = run.stderr.splitlines()
    assert any(line.startswith("LASTERR ") and message in line for line in lines), run.stderr
    assert any(
        line.startswith("ARGS ") and all(part in line for part in arg_fragments)
        for line in lines
    ), run.stderr
    assert "TRADES 0" in lines


@pytest.mark.parametrize("expression, expected_stdout", [
    # Empty equals L is false; one index evaluation on each of three bars.
    ('strategy.closedtrades.entry_id(nextIndex()) == "L"', "0 3\n"),
    # Reversing equality operands still calls the index once per bar.
    ('"L" == strategy.closedtrades.entry_id(nextIndex())', "0 3\n"),
    # Empty differs from L; inequality must not duplicate the index evaluation.
    ('strategy.closedtrades.entry_id(nextIndex()) != "L"', "1 3\n"),
    # Reversed inequality has the same true result and three evaluations.
    ('"L" != strategy.closedtrades.entry_id(nextIndex())', "1 3\n"),
])
def test_side_effecting_index_is_evaluated_once_per_bar(expression, expected_stdout):
    cpp = transpile(_HEADER + '''var calls = array.new<int>(1, 0)
nextIndex() =>
    calls.set(0, calls.get(0) + 1)
    0
''' + f"result = {expression}\nevaluationCount = calls.get(0)\n")
    # The getter's index holds the only call.
    on_bar = cpp[cpp.index("    void on_source_bar("):]
    assert on_bar.count("nextIndex()") == 1
    _assert_retains_rows(cpp)
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 180000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) return 2;
    std::cout << strategy.result << " " << strategy.evaluationCount << "\n";
}
'''
    assert _compile_and_run(cpp + driver) == expected_stdout
