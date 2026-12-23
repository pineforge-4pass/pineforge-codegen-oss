"""A request's fixed timeframe string is a Pine timeframe wherever the
transpiler resolves it from the script, and every timeframe is emitted as an
escaped C++ string literal.

``request.security`` / ``request.security_lower_tf`` register their
timeframe before the first bar. A timeframe written in the call is checked
by the support checker (``tests/test_security_tf_literal.py``); one the
codegen resolves -- a never-reassigned constant or its alias, a helper
parameter fed a literal (directly or through the request contexts of
``security_contexts``) -- is refused with the diagnostic the literal written
in the call gets, and every timeframe the C++ spells goes through the
codegen's string escape. A text in a switch or ternary arm, or a request
there, is the run's to refuse: it can choose the other arm.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.security import SecurityEmitter
from pineforge_codegen.errors import CompileError
from pineforge_codegen.pine_spelling import pine_string_literal

from tests._cpp_tokens import assert_inert, assert_only_in_strings, string_values

PRELUDE = '//@version=6\nstrategy("t")\n'

SAMPLES = {
    "quote": '60" PFTF "',
    "backslash": '60\\" PFTF \\',
    "newline": "60\nPFTF",
    "comment_close": '60*/ PFTF " /*',
    "line_comment": '60" // PFTF',
    "carriage_return": "60\rPFTF",
    "crlf": "60\r\nPFTF",
    "nul_digit": "60\0" + "7PFTF",
    "line_directive": "60\n#PFTF",
    "line_splice": "60\\\nPFTF",
    "trigraph": "60??=PFTF",
    "bmp": "60前PFTFé",
    "non_bmp": "60🐧PFTF🧭",
    "unicode_line_separator": "60\u2028PFTF",
    "unicode_next_line": "60\u0085PFTF",
    "long": "60" + "x" * 100_000 + "PFTF",
}

SECURITY = "request.security"
LOWER_TF = "request.security_lower_tf"


def _shapes(fn: str) -> dict[str, str]:
    """Each way a script hands ``{tf}`` (a Pine string literal) to ``fn``."""
    use = "x" if fn == SECURITY else "array.size(x)"
    req = f"{fn}(syminfo.tickerid, {{arg}}, close)"
    return {
        "constant": f"tf = {{tf}}\nx = {req.format(arg='tf')}\nplot({use})\n",
        "const_keyword": f"const string tf = {{tf}}\nx = {req.format(arg='tf')}\nplot({use})\n",
        "alias": f"tf0 = {{tf}}\ntf = tf0\nx = {req.format(arg='tf')}\nplot({use})\n",
        "helper_param": f"f(t) => {req.format(arg='t')}\nx = f({{tf}})\nplot({use})\n",
        "nested_helper": (f"g(t) => {req.format(arg='t')}\nf(t) => g(t)\n"
                          f"x = f({{tf}})\nplot({use})\n"),
        "helper_two_contexts": (f"f(t) => {req.format(arg='t')}\n"
                                f"x = f({{tf}})\ny = f(\"240\")\nplot({use})\n"),
        "switch_arm_request": (f"m = input.int(1)\nx = switch m\n"
                               f"    1 => {req.format(arg='{tf}')}\n"
                               f"    => {req.format(arg=chr(34) + '240' + chr(34))}\n"
                               f"plot({use})\n"),
        "switch_value": (f"m = input.int(1)\ntf = switch m\n    1 => {{tf}}\n    => \"240\"\n"
                         f"x = {req.format(arg='tf')}\nplot({use})\n"),
        "ternary_value": (f"useA = input.bool(true)\ntf = useA ? {{tf}} : \"240\"\n"
                          f"x = {req.format(arg='tf')}\nplot({use})\n"),
    }


# The payload reads the requested timeframe: tf_multiplier and the
# timeframe.* members spell it again inside the evaluator.
PAYLOAD_READS = {
    "timeframe_multiplier": "timeframe.multiplier",
    "timeframe_period": "str.length(timeframe.period)",
    "timeframe_isintraday": "timeframe.isintraday ? 1 : 0",
    "timeframe_in_seconds": "timeframe.in_seconds()",
}


def _reach_source(expression: str, tf: str) -> str:
    return (PRELUDE + f"tf = {tf}\n"
            f"x = request.security(syminfo.tickerid, tf, {expression})\nplot(x)\n")


def _cases():
    for fn in (SECURITY, LOWER_TF):
        for shape, template in _shapes(fn).items():
            if shape in ("switch_arm_request", "switch_value", "ternary_value"):
                continue  # the run chooses there
            for name, sample in SAMPLES.items():
                yield pytest.param(fn, template, sample, id=f"{fn}-{shape}-{name}")


def _literal_diagnostic(fn: str, sample: str):
    """The diagnostic of the same string written in the call."""
    use = "x" if fn == SECURITY else "array.size(x)"
    src = (PRELUDE + f"x = {fn}(syminfo.tickerid, {pine_string_literal(sample)}, close)\n"
           f"plot({use})\n")
    with pytest.raises(CompileError) as caught:
        transpile(src)
    (diagnostic,) = [d for d in caught.value.diagnostics if d.level.name == "ERROR"]
    return diagnostic


@pytest.mark.parametrize(("fn", "template", "sample"), list(_cases()))
def test_resolved_timeframe_string_is_refused_as_the_literal_is(fn, template, sample):
    src = PRELUDE + template.format(tf=pine_string_literal(sample))
    expected = _literal_diagnostic(fn, sample)
    with pytest.raises(CompileError) as caught:
        transpile(src)
    errors = [d for d in caught.value.diagnostics if d.level.name == "ERROR"]
    assert [(d.code, d.message, d.hint) for d in errors] == [
        (expected.code, expected.message, expected.hint)]
    # expectation corrected: PF-E1090 to PF-E1097 -> PF-E1098, because the refusal has the
    # words TradingView stops the run with, and new words are a new code.
    assert expected.code == "PF-E1098"
    assert "PFTF" in expected.message


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
@pytest.mark.parametrize("expression", PAYLOAD_READS.values(), ids=PAYLOAD_READS.keys())
def test_timeframe_read_inside_the_payload_is_refused(expression, sample):
    with pytest.raises(CompileError) as caught:
        transpile(_reach_source(expression, pine_string_literal(sample)))
    errors = [d for d in caught.value.diagnostics if d.level.name == "ERROR"]
    assert [d.code for d in errors] == [_literal_diagnostic(SECURITY, sample).code]
    assert all("PFTF" in diagnostic.message for diagnostic in errors)


@pytest.fixture
def unchecked_timeframes(monkeypatch):
    """The codegen without its timeframe check: what reaches the C++ is the
    string escape's alone (defense in depth)."""
    monkeypatch.setattr(SecurityEmitter, "_refuse_invalid_security_tf",
                        lambda self, value, node: None, raising=False)


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
@pytest.mark.parametrize("expression", ["close", *PAYLOAD_READS.values()],
                         ids=["close", *PAYLOAD_READS.keys()])
def test_every_timeframe_paste_is_escaped(unchecked_timeframes, expression, sample):
    cpp = transpile(_reach_source(expression, pine_string_literal(sample)))
    assert cpp.isascii()
    assert_inert(cpp, "PFTF")
    assert_only_in_strings(cpp, "PFTF")
    (registration,) = [line.strip() for line in cpp.split("\n")
                       if line.lstrip().startswith("register_security_eval(")]
    assert registration.startswith("register_security_eval(0, ")
    assert registration.endswith(", input_tf_, false, false);")
    assert string_values(registration) == [sample]
    assert sample in string_values(cpp)
    assert "\0" not in cpp


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
@pytest.mark.parametrize("shape", ["constant", "helper_param"])
def test_every_lower_timeframe_paste_is_escaped(unchecked_timeframes, shape, sample):
    template = _shapes(LOWER_TF)[shape]
    cpp = transpile(PRELUDE + template.format(tf=pine_string_literal(sample)))
    assert cpp.isascii()
    assert_inert(cpp, "PFTF")
    assert_only_in_strings(cpp, "PFTF")
    (registration,) = [line.strip() for line in cpp.split("\n")
                       if line.lstrip().startswith("register_security_lower_tf_eval(")]
    assert registration.startswith("register_security_lower_tf_eval(0, ")
    assert registration.endswith(", input_tf_);")
    assert string_values(registration) == [sample]
    assert sample in string_values(cpp)
    assert "\0" not in cpp


# expectation corrected: "2H" registered -> refused, because TradingView stops the run at an
# hour letter; two hours are "120".
VALID = ["1", "5", "15", "60", "120", "240", "1440", "1S", "30S", "1D", "D",
         "1W", "W", "1M", "M", "3M", "12M"]


@pytest.mark.parametrize("tf", VALID)
@pytest.mark.parametrize("shape", ["constant", "const_keyword", "alias", "helper_param",
                                   "nested_helper"])
def test_valid_timeframe_registers_as_before(shape, tf):
    cpp = transpile(PRELUDE + _shapes(SECURITY)[shape].format(tf=f'"{tf}"'))
    assert f'register_security_eval(0, "{tf}", input_tf_, false, false);' in cpp
    assert_inert(cpp, "PFTF")


@pytest.mark.parametrize("tf", VALID)
def test_valid_timeframe_reads_in_the_payload_as_before(tf):
    cpp = transpile(_reach_source("timeframe.multiplier", f'"{tf}"'))
    assert f'tf_multiplier("{tf}")' in cpp


@pytest.mark.parametrize("shape", ["switch_value", "ternary_value"])
def test_valid_timeframe_arms_reach_registration(shape):
    cpp = transpile(PRELUDE + _shapes(SECURITY)[shape].format(tf='"60"'))
    (registration,) = [line.strip() for line in cpp.splitlines()
                       if line.lstrip().startswith("register_security_eval(")]
    input_name = "m" if shape == "switch_value" else "useA"
    assert string_values(registration) == [input_name, "60", "240"]
    assert registration.startswith("register_security_eval(0, ")
    assert registration.endswith(", input_tf_, false, false);")


@pytest.mark.parametrize("sample", [*SAMPLES.values(), "4H"], ids=[*SAMPLES, "hour"])
@pytest.mark.parametrize("fn", [SECURITY, LOWER_TF])
@pytest.mark.parametrize(("shape", "strings"), [
    ("switch_value", ["m", "{tf}", "240"]),
    ("ternary_value", ["useA", "{tf}", "240"]),
    # Only the other arm's request is registered: this text names no bars.
    ("switch_arm_request", ["240"]),
], ids=["switch_value", "ternary_value", "switch_arm_request"])
def test_text_in_an_arm_is_left_to_the_run(shape, strings, fn, sample):
    # expectation corrected: PF-E1098 -> translated, because its words are the ones TradingView
    # stops the run with (docs/PUBLIC_CONTRACT.md), and a run can choose the other arm. The
    # registration refuses the text a run chooses.
    cpp = transpile(PRELUDE + _shapes(fn)[shape].format(tf=pine_string_literal(sample)))
    assert_inert(cpp, "PFTF")
    (registration,) = [line.strip() for line in cpp.split("\n")
                       if line.lstrip().startswith("register_security_")]
    assert string_values(registration) == [text.replace("{tf}", sample) for text in strings]
    if shape == "switch_arm_request":
        # Making the other request stops the run there.
        assert _literal_diagnostic(fn, sample).message in string_values(cpp)


def test_empty_constant_timeframe_still_reads_the_chart():
    # An empty string is the chart's timeframe: it registers what
    # timeframe.period does, and never reaches the C++ as a literal.
    # expectation corrected: input_tf_ -> script_tf_, because input_tf_ is the timeframe
    # of the bars the chart is made from (test_empty_timeframe_is_the_chart.py).
    cpp = transpile(PRELUDE + _shapes(SECURITY)["constant"].format(tf='""'))
    assert "register_security_eval(0, script_tf_, input_tf_, false, false);" in cpp


@pytest.mark.parametrize("tf", ["²", "1²", "①"])
@pytest.mark.parametrize("shape", ["literal", "constant"])
def test_non_decimal_digit_timeframe_is_refused(shape, tf):
    # A digit that is no decimal digit is no timeframe magnitude: refused,
    # where the magnitude's int() used to raise out of the transpiler.
    if shape == "literal":
        src = PRELUDE + f'x = request.security(syminfo.tickerid, "{tf}", close)\nplot(x)\n'
    else:
        src = PRELUDE + _shapes(SECURITY)["constant"].format(tf=f'"{tf}"')
    with pytest.raises(CompileError) as caught:
        transpile(src)
    errors = [d for d in caught.value.diagnostics if d.level.name == "ERROR"]
    # expectation corrected: PF-E1091 -> PF-E1098, the refusal in TradingView's words.
    assert [d.code for d in errors] == ["PF-E1098"]
