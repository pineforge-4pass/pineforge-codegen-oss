"""Persistent block state is independent of a plain sibling declaration."""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.run_stops import TIMEZONE_STOP_SHIM_CPP
from tests._checked_ta_cpp import (
    with_checked_ta, with_pine_source_ta, without_nonfinite_float_forms,
    without_ordered_na_predicate,
)
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp, without_loop_watchdog
from tests._numeric_expected import (
    require_numeric_hunk, without_missing_questions, without_missing_reads,
)
from tests.test_e2e_series_var_init import _SHAPES as _SERIES_INITIALIZERS
from tests.test_runtime_var_initialization import _RUNTIME_PINE, _compile_and_run
from tests.test_timestamp_zone_switch import STOP_BRANCH_HEADER
from tests.test_udf_series_parameter_history import _SOURCE as _ARGUMENT_HISTORY


CPP_REFERENCE = "a156a7d2785c8729e54da7eb01c5d41ddd03df14"
# The reference reads a zone the engine refuses as UTC.
OLD_BRANCH_HEADER = (
    'if (_tz.empty() || _tz == "UTC" || _tz == "Etc/UTC" || '
    '!pineforge::native_calendar::timezone_accepted(_tz)) { '
    '_res = (int64_t)timegm(&t) * 1000; } else { '
)
_CLOSES = tuple(100.0 + index for index in range(120))

# The source and its distinct-name control are kept verbatim.
_SOURCE = """//@version=6
strategy("var in sibling if block", overlay = true)
var int n = -1
if time >= timestamp("UTC", 2024, 1, 1, 0, 0)
    n += 1
var float kept = na
var float other = na
if n >= 0 and n % 10 == 8
    sp = close * 2
    other := sp
if n >= 0 and n % 10 == 9
    var float sp = close
    kept := sp
if n == 99
    strategy.entry("L", strategy.long, qty = kept == close[90] ? 0.01 : 0.02)
if n == 100
    strategy.close_all()
"""

_CONTROL = """//@version=6
strategy("var in sibling if block", overlay = true)
var int n = -1
if time >= timestamp("UTC", 2024, 1, 1, 0, 0)
    n += 1
var float kept = na
var float other = na
if n >= 0 and n % 10 == 8
    sp = close * 2
    other := sp
if n >= 0 and n % 10 == 9
    var float sp2 = close
    kept := sp2
if n == 99
    strategy.entry("L", strategy.long, qty = kept == close[90] ? 0.01 : 0.02)
if n == 100
    strategy.close_all()
"""

_PLAIN_BLOCK = """if n >= 0 and n % 10 == 8
    sp = close * 2
    other := sp
"""


def _run(source: str, *members: str, closes: tuple = _CLOSES) -> tuple[float, ...]:
    prices = ", ".join(repr(value) for value in closes)
    output = ' << " " << '.join(f"strategy.{name}" for name in members)
    driver = f"""
#include <iomanip>
#include <iostream>

int main() {{
    const double closes[] = {{{prices}}};
    Bar bars[{len(closes)}];
    for (int i = 0; i < {len(closes)}; ++i) {{
        const double value = closes[i];
        bars[i] = Bar{{value, value, value, value, 1.0,
                      1704067200000LL + i * 3600000LL}};
    }}
    GeneratedStrategy strategy;
    strategy.run(bars, {len(closes)});
    if (!strategy.last_error().empty()) {{
        std::cerr << strategy.last_error();
        return 2;
    }}
    std::cout << std::setprecision(17) << {output} << '\\n';
}}
"""
    return tuple(float(value) for value in _compile_and_run(
        transpile(source) + driver,
    ).split())


@pytest.fixture(scope="module")
def distinct_name_values():
    return _run(_CONTROL, "kept", "other", "n")


def test_distinct_names_keep_the_first_value(distinct_name_values):
    assert distinct_name_values == (_CLOSES[9], 2 * _CLOSES[118], 119)


def test_sibling_var_matches_the_verbatim_control(distinct_name_values):
    observed = _run(_SOURCE, "kept", "other", "n")
    assert observed == distinct_name_values
    assert observed[0] == _CLOSES[9]


def _variant(source: str, shape: str) -> str:
    if shape == "var-before-plain":
        source = source.replace(_PLAIN_BLOCK, "").replace(
            "if n == 99\n", _PLAIN_BLOCK + "if n == 99\n",
        )
    elif shape == "varip":
        source = source.replace("var float sp", "varip float sp")
    elif shape == "plain-var-plain":
        source = source.replace(
            "var float other = na\n",
            "var float other = na\nvar float third = na\n",
        ).replace(
            "if n == 99\n",
            "if n >= 0 and n % 10 == 0\n"
            "    sp = close * 3\n"
            "    third := sp\n"
            "if n == 99\n",
        )
    elif shape == "for":
        source = source.replace(
            _PLAIN_BLOCK,
            "for index = 0 to 0\n"
            "    sp = close * 2\n"
            "    other := sp\n",
        )
    elif shape == "while":
        source = source.replace(
            _PLAIN_BLOCK,
            "int remaining = 1\n"
            "while remaining > 0\n"
            "    sp = close * 2\n"
            "    other := sp\n"
            "    remaining -= 1\n",
        )
    elif shape == "switch":
        source = source.replace(
            _PLAIN_BLOCK,
            "switch\n"
            "    n >= 0 and n % 10 == 8 =>\n"
            "        sp = close * 2\n"
            "        other := sp\n",
        )
    else:
        raise AssertionError(f"Unknown block shape: {shape}")
    source = re.sub(r"\bsp2\b", "saved", source)
    return re.sub(r"\bsp\b", "pending", source)


@pytest.mark.parametrize(
    ("shape", "last_plain"),
    [
        pytest.param("var-before-plain", 118, id="var-before-plain"),
        pytest.param("varip", 118, id="varip"),
        pytest.param("plain-var-plain", 118, id="plain-var-plain"),
        pytest.param("for", 119, id="plain-for-body"),
        pytest.param("while", 119, id="plain-while-body"),
        pytest.param("switch", 118, id="plain-switch-case"),
    ],
)
def test_persistent_block_matches_distinct_name_control(shape, last_plain):
    # A different price range and spelling exercise the declaration rule
    # independently of the verbatim source.
    closes = tuple(700.0 + 3 * index for index in range(120))
    members = ("kept", "other")
    if shape == "plain-var-plain":
        members += ("third",)
    expected = _run(_variant(_CONTROL, shape), *members, closes=closes)
    assert expected[:2] == (closes[9], 2 * closes[last_plain])
    if shape == "plain-var-plain":
        assert expected[2] == 3 * closes[110]
    assert _run(_variant(_SOURCE, shape), *members, closes=closes) == expected


_HISTORY = """//@version=6
strategy("persistent block history")
var float kept = na
var float other = na
var float previous = na
var bool firstMissing = false
if bar_index % 2 == 0
    pending = close * 2
    other := pending
if bar_index >= 3
    var float {name} = close
    if bar_index == 3
        firstMissing := na({name}[1])
    previous := {name}[1]
    {name} += 1.0
    kept := {name}
"""


def test_history_and_reassignment_belong_to_the_persistent_declaration():
    members = ("kept", "other", "previous", "firstMissing")
    expected = _run(_HISTORY.format(name="saved"), *members)
    assert expected == (
        _CLOSES[3] + len(_CLOSES) - 3,
        2 * _CLOSES[118],
        _CLOSES[3] + len(_CLOSES) - 4,
        1,
    )
    assert _run(_HISTORY.format(name="pending"), *members) == expected


# Two blocks with a ``var`` of one name and one type, in the script and in a function. Whatever
# reads the second one has to know its type.
_SAME_TYPES = """//@version=6
strategy("one name in two blocks")
var float letters = na
var float missing = na
var float flagged = na
var float third = na
if bar_index % 2 == 0
    var string word = "even"
    var int count = 4
    var bool flag = true
    letters := str.length(word + "!")
    third := count / 3
    flagged := str.tostring(flag) == "true" ? 1 : 0
if bar_index % 2 == 1
    var string word = "odd"
    var int count = na
    var bool flag = false
    word += "."
    letters := str.length(word + "!") + (word == "odd." ? 1000 : 0)
    missing := na(count + 1) ? 1 : 0
    flagged := str.tostring(flag) == "false" ? 1 : 0
inFunction(bool even) =>
    string out = ""
    if even
        var string part = "a"
        out := part + "!"
    else
        var string part = "b"
        part += "."
        out := part + "!"
    str.length(out)
lettersInFunction = inFunction(bar_index % 2 == 0)
"""


def test_the_second_block_knows_the_type_of_its_own_var():
    # The last bar is the 60th of the second block. It has added 60 points: 3 + 60 letters of
    # "odd." and so on, 1 + 60 of "b.", and one more for the "!" in both.
    assert _run(
        _SAME_TYPES, "letters", "missing", "flagged", "third", "lettersInFunction",
    ) == (64, 1, 1, 4 / 3, 62)


_SHADOWS = """//@version=6
strategy("persistent block nested reads")
var float kept = na
var float other = na
var float nested = na
var float after = na
if bar_index % 10 == 8
    pending = close * 2
    other := pending
if bar_index % 10 == 9
    var float {name} = close
    if close > 0
        kept := {name}
{shadow}
    after := {name}
"""


@pytest.mark.parametrize(
    ("shadow", "nested"),
    [
        pytest.param(
            "    if close > 0\n"
            "        pending = close * 3\n"
            "        nested := pending",
            3 * _CLOSES[-1],
            id="nested-declaration",
        ),
        pytest.param(
            "    for pending = 0 to 1\n"
            "        nested := pending",
            1,
            id="counter-binder",
        ),
        pytest.param(
            "    for pending in array.from(close, open)\n"
            "        nested := pending",
            _CLOSES[-1],
            id="collection-binder",
        ),
    ],
)
def test_nested_reads_preserve_declaration_and_loop_shadows(shadow, nested):
    members = ("kept", "other", "nested", "after")
    expected = _run(_SHADOWS.format(name="saved", shadow=shadow), *members)
    assert expected == (_CLOSES[9], 2 * _CLOSES[118], nested, _CLOSES[9])
    assert _run(_SHADOWS.format(name="pending", shadow=shadow), *members) == expected


@pytest.fixture(scope="module")
def reference():
    tree = reference_codegen(CPP_REFERENCE)
    assert tree is not None, f"The C++ reference commit {CPP_REFERENCE} is required"
    return tree


_UNCHANGED_PAIRS = [
    pytest.param(
        """//@version=6
strategy("sibling persistent flags")
var bool upper = false
var bool lower = false
if close > open
    var bool valid = close > high
    upper := valid
if close <= open
    var bool valid = close < low
    lower := valid
""",
        id="two-vars",
    ),
]

_TIMESTAMP_PAIRS = [
    pytest.param(
        _SOURCE.replace("    var float sp = close\n", "    sp = close\n"),
        id="two-plain-doubles",
    ),
    pytest.param(_CONTROL, id="different-names"),
]

# A declaration above the two blocks, and what its name holds at the end of the script.
_DIRECT_DECLARATIONS = [
    pytest.param(
        _SOURCE.replace(
            "var float kept = na\n",
            declaration + "\nvar float kept = na\n",
        ) + "outside = sp\n",
        outside, id=identity,
    )
    for declaration, outside, identity in [
        ("float sp = close", _CLOSES[-1], "direct-plain"),
        ("var float sp = close", _CLOSES[0], "direct-var"),
        ("varip float sp = close", _CLOSES[0], "direct-varip"),
        (
            "pair(float source) => [source, source * 2]\n"
            "[sp, unused] = pair(close)",
            _CLOSES[-1], "direct-tuple",
        ),
    ]
]


# Sources from the existing runtime-initializer, series-initializer and
# argument-history tests pin the complete output of unrelated routes.
_UNCHANGED_SCRIPTS = [
    pytest.param(_RUNTIME_PINE, id="runtime-scalar-seeds"),
    pytest.param(_SERIES_INITIALIZERS, id="series-initializer-shapes"),
    pytest.param(_ARGUMENT_HISTORY, id="argument-history"),
    pytest.param(
        """//@version=6
strategy("runtime scalar dependency order")
length = input.int(3, "Length")
emaValue = ta.ema(close, length)
plainValue = emaValue + 2.0
var int fromInput = length
var float fromTA = emaValue
var float fromPlain = plainValue
var float directInput = input.float(4.5, "Direct Seed")
""",
        id="runtime-dependencies",
    ),
    pytest.param(
        """//@version=6
strategy("if else mixed var init")
length = input.float(4.0, "Length")
if close > 0
    var float branchValue = length
    branchValue += 1.0
else
    var float branchValue = 7.0
    branchValue += 2.0
""",
        id="if-else-persistent-seeds",
    ),
    pytest.param(
        """//@version=6
strategy("switch mixed var init")
switch
    close > 10 =>
        var float caseValue = low
        caseValue += 1.0
    close > 0 =>
        var float caseValue = 2.0
        caseValue += 2.0
    =>
        var float caseValue = high
        caseValue += 3.0
""",
        id="switch-persistent-seeds",
    ),
    pytest.param(
        """//@version=6
strategy("if expression runtime var init")
float result = if close > 0
    var float branchState = low
    branchState
else
    var float branchState = high
    branchState
""",
        id="if-expression-seeds",
    ),
    pytest.param(
        """//@version=6
strategy("switch expression runtime var init")
float result = switch
    close > 10 =>
        var float caseState = low
        caseState
    =>
        var float caseState = high
        caseState
""",
        id="switch-expression-seeds",
    ),
]


def _with_a_first_value_from_its_bar(cpp):
    """The average that gives a ``var`` its first value, as the bar works it out."""
    # expectation corrected: read from the values worked out before the run -> worked out on
    # the bar, because only the first bar reaches the first value of a ``var``.
    step = ("(history_advances_new_bar() ? _ta_sma_1.compute(current_bar_.close)"
            " : _ta_sma_1.recompute(current_bar_.close))")
    for earlier, today in (
            (f"(_use_precalc ? _precalc__ta_sma_1[bar_index_] : {step})", step),
            ('\\"bar_index_\\",', "")):
        assert cpp.count(earlier) == 1, f"NOT COMPARED: expected one earlier {earlier}"
        cpp = cpp.replace(earlier, today)
    return cpp


def _with_earlier_whole_numbers(cpp):
    """The earlier values of three whole numbers, compared as they lie in memory."""
    # expectation corrected: whole numbers are compared -> doubles are, because an earlier
    # value can be missing and is made a double wherever it is read
    # (docs/reference/known-codegen-quirks.md, 9).
    cpp = without_missing_reads(cpp, 3)
    there = "return !is_na(_pna_l) && !is_na(_pna_r) && "
    for name, op in (("z", ">"), ("t1", ">"), ("i1", "<")):
        operands = f"([&]{{ auto _pna_l = ({name}[1]); auto _pna_r = (0); "
        cpp = require_numeric_hunk(
            cpp, f"{operands}{there}(_pna_l {op} _pna_r); }}())",
            f"{operands}double _pfc_l = static_cast<double>(_pna_l); "
            "double _pfc_r = static_cast<double>(_pna_r); "
            "bool _pfc_eq = (_pfc_l == _pfc_r) || (std::isfinite(_pfc_l) && "
            "std::isfinite(_pfc_r) && std::fabs(_pfc_l - _pfc_r) <= 1e-10); "
            f"{there}((_pfc_l {op} _pfc_r) && !_pfc_eq); }}())")
    return cpp


@pytest.mark.parametrize("source", _UNCHANGED_PAIRS + _UNCHANGED_SCRIPTS)
def test_unaffected_scripts_keep_complete_cpp(source, reference, tmp_path, request):
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before
    expected = before["cpp"]
    actual = transpile(source)
    if request.node.callspec.id == "runtime-dependencies":
        expected = with_checked_ta(expected, precalc=True)
    elif source == _ARGUMENT_HISTORY:
        actual = without_loop_watchdog(actual)
    elif source == _SERIES_INITIALIZERS:
        expected = _with_a_first_value_from_its_bar(expected)
    # The series-initializer script has a ``ta.sma(close, L)`` call, which is
    # built from the checked fixed-length type today; a reference without
    # such a call is returned as it is.
    expected = with_pine_source_ta(expected)
    actual = legacy_tickerid_cpp(actual)
    actual = without_nonfinite_float_forms(without_ordered_na_predicate(actual))
    if source == _SERIES_INITIALIZERS:
        actual = _with_earlier_whole_numbers(actual)
        # expectation corrected: std::max -> the greater one, and of two equal zeros the one
        # without a minus sign, as on TradingView (docs/reference/support-contracts.md,
        # "Sign of a zero").
        actual = require_numeric_hunk(
            actual, "_out = std::max(_out, _v1);",
            "if (_v1 > _out || (_v1 == _out && std::signbit(_out))) _out = _v1;")
    assert actual == expected


def _undo_timestamp_stop(cpp: str) -> str:
    """Undo only the timezone shim insertion and the pinned branch header."""
    assert cpp.count(TIMEZONE_STOP_SHIM_CPP) == 1, (
        "expected exactly one timezone stop shim"
    )
    # The emitter joins its sections with a newline in addition to the
    # trailing newline in the shim. Remove only that insertion's separator.
    emitted_shim = TIMEZONE_STOP_SHIM_CPP + "\n"
    assert cpp.count(emitted_shim) == 1, (
        "expected exactly one timezone stop shim with its separator"
    )
    assert cpp.count(STOP_BRANCH_HEADER) == 1, (
        "expected exactly one rejected-zone stop branch header"
    )
    cpp = cpp.replace(emitted_shim, "", 1)
    return cpp.replace(STOP_BRANCH_HEADER, OLD_BRANCH_HEADER, 1)


@pytest.mark.parametrize("source", _TIMESTAMP_PAIRS)
def test_timestamp_scripts_keep_compatible_cpp(source, reference, tmp_path):
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before
    assert before["cpp"].count(OLD_BRANCH_HEADER) == 1
    assert TIMEZONE_STOP_SHIM_CPP not in before["cpp"]
    assert STOP_BRANCH_HEADER not in before["cpp"]
    cpp = transpile(source)
    # expectation corrected: each step of ``n`` and ``n % 10`` ask whether ``n`` is missing ->
    # they don't, because ``n`` is always there: every value written to it is a number
    # (docs/reference/known-codegen-quirks.md, 9).
    expected = without_missing_questions(before["cpp"], "n")
    assert legacy_tickerid_cpp(without_nonfinite_float_forms(_undo_timestamp_stop(cpp))) == expected

    # Exercise both missing-input refusals on the real complete output.
    # The successful inverse above establishes each replacement's count.
    with pytest.raises(AssertionError, match="expected exactly one timezone stop shim"):
        _undo_timestamp_stop(cpp.replace(TIMEZONE_STOP_SHIM_CPP + "\n", "", 1))
    with pytest.raises(
        AssertionError, match="expected exactly one rejected-zone stop branch header",
    ):
        _undo_timestamp_stop(cpp.replace(STOP_BRANCH_HEADER, OLD_BRANCH_HEADER, 1))


@pytest.mark.parametrize("source,outside", _DIRECT_DECLARATIONS)
def test_a_direct_declaration_and_the_blocks_keep_their_own_values(source, outside):
    # expectation corrected: refused, as by the older converter -> the values of the script with
    # three different names, because each declaration of ``sp`` has its own scope in Pine and
    # keeps a value of its own now (issue #839).
    assert _run(source, "kept", "other", "n", "outside") == (
        _CLOSES[9], 2 * _CLOSES[118], 119, outside)
