"""Requested string locals formerly refused by spelling use the string store."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp
from tests._number_format_cpp import with_number_formatter
from tests._numeric_expected import integer_to_double
from tests._older_codegen import with_utf16_units
from tests._pine_libraries import Layout
from tests.test_builtin_named_locals_scope import (
    _chart_local_source, _normalize_local, _program, _requested_source, _variant_source,
)
from tests.test_helper_builtin_named_locals import CPP_REFERENCE
from tests.test_security_helper_arg_history import _assert_completed, _run_requested


PRICE_FIELD_NAMES = ("open", "high", "low", "close", "hl2", "hlc3", "hlcc4", "ohlc4", "volume")
REFUSAL_MESSAGE = (
    "request.security helper-parameter history currently requires "
    "a direct OHLC/time bar-series binding"
)


@pytest.fixture(scope="module")
def reference():
    tree = reference_codegen(CPP_REFERENCE)
    assert tree is not None, f"NOT COMPARED: the C++ reference {CPP_REFERENCE} is unavailable"
    return tree


def _assert_string_history(name, source, neutral):
    control = transpile(neutral)
    cpp = transpile(source)
    assert "_security_helper_series_str_.try_emplace(" in control
    assert _normalize_local(cpp, name, control) == control


def _assert_former_refusal(name, source, reference, tmp_path):
    read = f"{name}[1]"
    number, line = next((i, line) for i, line in enumerate(source.splitlines(), 1)
                        if read in line)
    assert _reference_outcome(source, reference, tmp_path) == ("refused", [(
        Level.ERROR.value, "PF-E3011", REFUSAL_MESSAGE, number, line.index(read) + len(name) + 1,
    )])


def _reference_outcome(source, reference, tmp_path, libraries=None):
    """The reference commit's outcome for ``source``, read through its glue:
    ``("accepted", cpp)``, or ``("refused", entries)`` with one (severity,
    code, message, line, column) entry per diagnostic. ``libraries`` maps the
    import paths of the script to library text."""
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    extra_env = {}
    if libraries is not None:
        layout = Layout(tmp_path / "library_env")
        pins = {
            path: layout.add_library(path, text.encode("utf-8"))
            for path, text in libraries.items()
        }
        layout.add_probe("strategy", source.encode("utf-8"), pins)
        extra_env = layout.env
    result = transpile_json(pine, root=reference, extra_env=extra_env)
    if result["ok"]:
        return "accepted", result["cpp"]
    return "refused", [
        (entry["severity"], entry["code"], entry["message"], entry["line"], entry["col"])
        for entry in result["diagnostics"]
    ]


def _glue_entry(diagnostic):
    """A diagnostic as the glue reports it: (severity, code, message, line,
    column), with the hint, if any, joined to the message."""
    location = diagnostic.location
    message = diagnostic.message
    if diagnostic.hint:
        message += " — " + diagnostic.hint
    return (
        diagnostic.level.value, diagnostic.code, message,
        location.line if location else 1, location.col if location else 1,
    )


def _with_the_length_as_it_is(older):
    """The older text without its question whether the requested length is missing."""
    # expectation corrected: a length that is asked for na -> the length, because every text
    # has one (docs/reference/known-codegen-quirks.md, 9).
    asked, answered = map(re.escape, integer_to_double("\0").split("\0"))
    older, count = re.subn(
        rf"(?m)^( *_req_sec_0 = ){asked}(_pf_u16_length\(.*\)){answered};$", r"\1\2;", older)
    assert count == 1, f"NOT COMPARED: expected one requested length, found {count}"
    return older


def _assert_keeps_the_base_outcome(source, reference, tmp_path, libraries=None,
                                   string_join_fixed=False, uses_number_formatter=False):
    """Assert that this checkout gives ``source`` exactly what the reference
    commit gives it: the same C++ where the reference accepts the script, the
    same diagnostics where it refuses it. Accepted library rows account for
    the updated number formatter and the corrected string join. The reference
    also counted ``str.length`` in bytes, through no unit helper."""
    expected = _reference_outcome(source, reference, tmp_path, libraries)
    if uses_number_formatter:
        assert expected[0] == "accepted", expected
        expected = ("accepted", with_number_formatter(expected[1], reference))
    if string_join_fixed and expected[0] == "accepted":
        from tests.test_string_local_history_concat import with_string_join_fixed

        expected = ("accepted", with_string_join_fixed(expected[1]))
    if expected[0] == "accepted":
        expected = ("accepted", _with_the_length_as_it_is(with_utf16_units(expected[1])))
    try:
        cpp = transpile(source, libraries=libraries)
    except CompileError as error:
        # The script reaches the code generator, where the rule is, and is not
        # stopped by an earlier phase.
        errors = {d.phase for d in error.diagnostics if d.level == Level.ERROR}
        assert errors == {Phase.CODEGEN}, error.diagnostics
        actual = ("refused", [_glue_entry(d) for d in error.diagnostics])
    else:
        assert cpp.strip()
        actual = ("accepted", legacy_tickerid_cpp(cpp))
    assert actual[0] == expected[0], (actual[0], expected[0])
    assert actual[1] == expected[1]


@pytest.mark.parametrize("name", PRICE_FIELD_NAMES)
def test_price_named_string_local_history_replaces_base_refusal(name, reference, tmp_path):
    source = _variant_source(name, "typed", string=True)
    _assert_former_refusal(name, source, reference, tmp_path)
    _assert_string_history(name, source, _variant_source("aa", "typed", string=True))


@pytest.mark.parametrize("name", PRICE_FIELD_NAMES)
def test_price_named_string_local_positional_history_replaces_base_refusal(
    name, reference, tmp_path,
):
    # The history is read as the argument of a call, directly in the helper.
    def script(local):
        return _requested_source(
            f"    string {local} = str.tostring(close)\n"
            f"    bb = str.length({local}[1])\n    bb + 1\n",
            string=False,
        )

    source = script(name)
    _assert_former_refusal(name, source, reference, tmp_path)
    _assert_string_history(name, source, script("aa"))


def _string_global_source(name):
    source = _requested_source(
        f"    bb = {name}[1]\n    str.length(bb)\n", string=False,
        prelude=f"string {name} = str.tostring(close)\n",
    )
    # The chart reads the built-in close above the variable in a function. Among the script's
    # own lines TradingView refuses that (tests/test_builtin_name_shadow.py).
    return source.replace("z = close[n]\n", "past() => close[n]\nz = past()\n")


def _string_parameter_source(name):
    return _program(
        f"h({name}) =>\n    bb = {name}[1]\n    str.length(bb)\n",
        'v = request.security(syminfo.tickerid, "60", h(str.tostring(close)))\n'
        "plot(v)\n",
        prelude="n = input.int(3)\nz = close[n]\n",
    )


_LIBRARY_PATH = "pftest/Lib/1"
_LIBRARY_SCRIPT = (
    '//@version=6\nstrategy("p")\nimport pftest/Lib/1 as L\n'
    "n = input.int(3)\nz = close[n]\n"
    'v = request.security(syminfo.tickerid, "60", L.f(close))\nplot(v)\n'
)


def _library_text(name):
    return (
        '//@version=6\nlibrary("Lib")\n'
        f"export f(float x) =>\n    string {name} = str.tostring(x)\n"
        f"    bb = {name}[1]\n    str.length({name} + bb)\n"
    )


@pytest.mark.parametrize("name", PRICE_FIELD_NAMES)
def test_price_named_string_global_history_uses_its_own_requested_series(name):
    # ``string close = str.tostring(close)`` declares a script variable, and
    # ``close[1]`` in the helper below it reads that variable's requested
    # string history (#423, #495).
    cpp = transpile(_string_global_source(name))
    assert cpp.strip()
    assert f"_sec0_hist_{name}" not in cpp
    assert re.search(
        rf"^ {{4}}Series<std::string> _sec0_{re.escape(name)}(?:__pfvar\d+)?\b",
        cpp,
        re.MULTILINE,
    )
    control = transpile(_string_global_source("aa"))
    assert re.search(r"^ {4}Series<std::string> _sec0_aa\b", control, re.MULTILINE)


@pytest.mark.parametrize("name", (*PRICE_FIELD_NAMES, "aa"))
def test_price_named_string_parameter_history_reads_the_parameter(name):
    # The hours close at 3, 6, 9, 12 and 15: the lengths of the texts "3", "6",
    # "9" and "12" an hour later, and that of no text on the first one.
    cpp = transpile(_string_parameter_source(name))
    _assert_completed(_run_requested(cpp)["chart15"], [0, 1, 1, 1, 2])


@pytest.mark.parametrize("name", PRICE_FIELD_NAMES)
def test_price_named_string_library_local_history_keeps_the_base_outcome(
    name, reference, tmp_path,
):
    _assert_keeps_the_base_outcome(
        _LIBRARY_SCRIPT, reference, tmp_path,
        libraries={_LIBRARY_PATH: _library_text(name)},
        string_join_fixed=True, uses_number_formatter=True,
    )


@pytest.mark.parametrize("name,shape", [
    pytest.param(name, shape, id=f"{name}-{shape}")
    for name in PRICE_FIELD_NAMES for shape in ("nested", "two-sites")
])
def test_price_named_string_local_history_in_requested_helper_uses_string_store(name, shape):
    source = _variant_source(name, shape, string=True)
    _assert_string_history(name, source, _variant_source("aa", shape, string=True))


def _string_source(name, shape):
    if shape == "chart":
        return _chart_local_source(name, string=True)
    return _variant_source(name, shape, string=True)


@pytest.mark.parametrize("name,shape", [
    pytest.param(name, shape, id=f"{name}-{shape}")
    for name in PRICE_FIELD_NAMES for shape in ("reassigned", "chart")
] + [
    pytest.param(name, shape, id=f"{name}-{shape}")
    for name in ("second", "time") for shape in ("reassigned", "chart", "history-free")
])
def test_refusal_stays_narrow_for_shapes_the_base_accepted(name, shape):
    cpp = transpile(_string_source(name, shape))
    assert isinstance(cpp, str) and cpp.strip()
