"""A script stops growing at a limit while it is converted.

The converter writes some parts of a script more than once: a function that
keeps something from bar to bar for each way that leads to it, the length of an
indicator in a function or the expression of a request for each read of the
names it is made of. Where every step uses the one before it twice, thirty
short lines ask for a billion copies. The converter counts the copies before it
makes them, and refuses a script that needs more of them than
``expansion_limit``.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

import pineforge_codegen
from gate.glue import transpile_json as glue_json
from pineforge_codegen import (
    limits, transpile, transpile_full, transpile_with_request_inventory,
)
from pineforge_codegen.errors import CompileError
from tests._private_fixtures import private_scripts

ROOT = Path(__file__).resolve().parent.parent
FUNCTION_GROWS = "PF-E0048"
VALUE_GROWS = "PF-E0049"

# Converts the script it reads with one gigabyte of memory and prints the code,
# the values and the line of the refusal, or null.
CONVERT = """
import json, resource, sys
resource.setrlimit(resource.RLIMIT_AS, (2 ** 30, 2 ** 30))
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
refusal = None
try:
    transpile(sys.stdin.read())
except CompileError as error:
    first = error.diagnostics[0]
    refusal = first.code, first.args, first.location.line
print(json.dumps(refusal))
"""

TWICE = "f{0}() => f{1}() + f{1}()"
USED = "v = f{0}()\nplot(v)"
IN_A_REQUEST = 'v = request.security(syminfo.tickerid, "D", {0})\nplot(v)'


def chain(first: str, step: str, use: str, levels: int = 30) -> str:
    """A script whose step number {0} is made from the step before it, {1}."""
    steps = [step.format(level, level - 1) for level in range(2, levels + 1)]
    return "\n".join(["//@version=6", 'strategy("Growth")', first, *steps,
                      use.format(levels), ""])


def convert_apart(source: str):
    """The refusal of a conversion in a process of its own, which may take one
    gigabyte of memory and a minute."""
    child = subprocess.run([sys.executable, "-c", CONVERT], input=source, cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
    assert child.returncode == 0, child.stderr[-2000:]
    return json.loads(child.stdout)


@pytest.mark.parametrize("first, step, use, place", [
    pytest.param("f1() => ta.sma(close, 2)", TWICE, USED, None, id="indicators"),
    pytest.param("f1() => fixnan(close)", TWICE, USED, None, id="fixnan"),
    pytest.param("f1() =>\n    var float x = 0.0\n    x := x + close\n    x",
                 TWICE, USED, None, id="variables-kept-from-bar-to-bar"),
    pytest.param("type P\n    float v\nmethod m1(P p) => ta.sma(p.v, 2)",
                 "method m{0}(P p) => p.m{1}() + p.m{1}()",
                 "p = P.new(close)\nv = p.m{0}()\nplot(v)", None, id="methods"),
    pytest.param("f1(n) => ta.sma(close, n)", "f{0}(n) => f{1}(n + n)",
                 "v = f{0}(1)\nplot(v)", "n + n", id="a-length"),
    pytest.param("f1() => close[1]", TWICE, IN_A_REQUEST.format("f{0}()"),
                 None, id="functions-in-a-request"),
    pytest.param("f1(x) => x + 1", "f{0}(x) => f{1}(x + x)",
                 IN_A_REQUEST.format("f{0}(close)"), "x + x",
                 id="an-argument-in-a-request"),
    pytest.param("f1(x) => ta.sma(x, 2)", "f{0}(x) => f{1}(x + x)",
                 IN_A_REQUEST.format("f{0}(close)"), "x + x",
                 id="an-argument-of-an-indicator-in-a-request"),
    pytest.param("a1 = close", "a{0} = a{1} + a{1}", IN_A_REQUEST.format("a{0}"),
                 '"D", a30)', id="names-in-a-request"),
    pytest.param('g(x) => request.security(syminfo.tickerid, "D", x)\na1 = close',
                 "a{0} = a{1} + a{1}", "v = g(a{0})\nplot(v)",
                 " + a", id="names-handed-to-a-function-with-a-request"),
    pytest.param('g(x) => request.security(syminfo.tickerid, "D", x)\nf1() => ta.sma(close, 2)',
                 TWICE, "a = f{0}()\nv = g(a)\nplot(v)",
                 None, id="functions-handed-to-a-function-with-a-request"),
    pytest.param('tf = if close > open\n    a1 = "1"', "    a{0} = a{1} + a{1}",
                 '    a{0}\nelse\n    "5"\n'
                 "v = request.security(syminfo.tickerid, tf, close)\nplot(v)",
                 " + a", id="names-in-a-block-that-chooses-a-timeframe"),
    pytest.param('f1() => "1"', TWICE,
                 'c = input.bool(true)\ntf = if c\n    y = f{0}()\n    y\nelse\n    "5"\n'
                 "v = request.security(syminfo.tickerid, tf, close)\nplot(v)",
                 None, id="functions-in-a-block-that-chooses-a-timeframe"),
    pytest.param("f1(tf) => request.security(syminfo.tickerid, tf, close)",
                 "f{0}(tf) => f{1}(tf + tf)", 'v = f{0}("1")\nplot(v)',
                 "tickerid, tf, close)", id="a-timeframe-handed-on"),
    pytest.param('f(x) =>\n    a1 = "1"\n    a1 := x > 0 ? "5" : "1"',
                 "    a{0} = a{1}, a{0} := x > 0 ? a{1} : a{1}",
                 "    request.security(syminfo.tickerid, a{0}, close)\nv = f(close)\nplot(v)",
                 "x > 0 ? a", id="a-timeframe-that-lines-of-a-function-write"),
    pytest.param("c = input.bool(true)\nl1 = c ? barmerge.lookahead_off : barmerge.lookahead_on",
                 "l{0} = c ? l{1} : l{1}",
                 'v = request.security(syminfo.tickerid, "D", close, lookahead=l{0})\nplot(v)',
                 "lookahead=l30", id="a-choice-of-lookahead"),
    pytest.param("k1 = 1", "k{0} = k{1} + k{1}",
                 'v = request.security(syminfo.tickerid, "D", close, lookahead=k{0} > 5 ? '
                 "barmerge.lookahead_on : barmerge.lookahead_off)\nplot(v)",
                 "lookahead=k30", id="names-in-the-condition-of-a-choice"),
])
def test_a_script_that_doubles_with_every_step_is_refused(first, step, use, place):
    source = chain(first, step, use)
    code, args, line = convert_apart(source)
    assert args["expanded"] > args["expansion_limit"] == limits.DEFAULT_EXPANSION_LIMIT
    text = source.splitlines()[line - 1]
    if place is None:
        assert code == FUNCTION_GROWS
        # The line is the one that defines the function; a method has its type before it.
        assert f"{args['name'].split('.')[-1]}(" in text.split("=>")[0]
    else:
        assert code == VALUE_GROWS
        assert place in text


def test_a_request_with_another_timeframe_on_every_way_is_refused():
    # The function is written again and its timeframe grows: either is named.
    source = chain("f1(tf) => request.security(syminfo.tickerid, tf, close)",
                   'f{0}(tf) => f{1}(tf + "1") + f{1}(tf + "2")', 'v = f{0}("1")\nplot(v)')
    code, args, line = convert_apart(source)
    head, _, body = source.splitlines()[line - 1].partition("=>")
    if code == FUNCTION_GROWS:
        assert head.startswith(f"{args['name']}(")
    else:
        assert code == VALUE_GROWS
        assert "tf" in body


@pytest.mark.parametrize("first, step, use", [
    pytest.param('const string s1 = "a"', "const string s{0} = s{1} + s{1}",
                 "v = input.string(s{0})\nplot(close)", id="text"),
    pytest.param('s1 = "a"', "s{0} = s{1} + s{1}", "n = input.int(1, s{0})\nplot(n)",
                 id="the-title-of-an-input"),
    pytest.param("i1 = 3", "i{0} = i{1} * i{1}",
                 "v = 0.0\nfor i = i{0} / 3 to 5\n    v += 1.0\nplot(v)", id="whole-number"),
])
def test_a_constant_that_doubles_with_every_step_is_not_worked_out(first, step, use):
    # A text or a number is one value, not a copy: its own length has a bound.
    convert_apart(chain(first, step, use, levels=32))


@pytest.mark.parametrize("first, step", [
    pytest.param("a1 = x + 1", "a{0} = a{1} + a{1}", id="numbers"),
    pytest.param("a1 = ta.sma(x, 2)", "a{0} = a{1} + a{1}", id="an-indicator"),
    pytest.param("a1 = x + 1", "a{0} = a{1} + a{1}[1]", id="earlier-values"),
])
def test_lines_of_a_requested_function_are_no_copies(first, step):
    # The evaluator writes each line once. The way from a line back to the
    # first one doubles with every step, and a second way finds nothing new.
    source = chain(f"f(x) =>\n    {first}", f"    {step}",
                   "    a{0}\n" + IN_A_REQUEST.format("f(close)"))
    assert convert_apart(source) is None


EIGHT = chain("f1() => ta.sma(close, 2)", TWICE, USED, levels=8)


def copied_parts(source: str, check_support: bool = True) -> int:
    """How far the script grew while it was converted."""
    generator, *_ = pineforge_codegen._generate(source, check_support, "<input>")
    return generator._budget.expanded


def test_a_script_grows_by_the_same_number_each_time():
    number = copied_parts(EIGHT)
    assert number > 0
    assert copied_parts(EIGHT) == number
    assert copied_parts(EIGHT, check_support=False) == number


def test_a_script_converts_with_its_own_number_as_the_limit(monkeypatch):
    number = copied_parts(EIGHT)
    cpp = transpile(EIGHT)
    assert transpile(EIGHT, expansion_limit=number) == cpp
    for limit in (number - 1, 1):
        with pytest.raises(CompileError) as refused:
            transpile(EIGHT, expansion_limit=limit)
        [diagnostic] = refused.value.diagnostics
        assert diagnostic.code == FUNCTION_GROWS
        assert diagnostic.args["expansion_limit"] == limit < diagnostic.args["expanded"]
    # Counting changes nothing in the C++.
    monkeypatch.setattr(limits.TimeBudget, "expand", lambda *asked, **named: None)
    assert transpile(EIGHT) == cpp


def mixtures(places: int) -> str:
    """A script whose functions each hand a whole number and a fraction to the
    one before, so that the first gets either in each of its places."""
    names = ", ".join("abcdefgh"[:places])
    return chain(f"f1({names}) => {names.replace(', ', ' + ')}",
                 f"f{{0}}({names}) => f{{1}}({names[3:]}, 1) + f{{1}}({names[3:]}, 1.5)",
                 "v = f{0}(bar_index" + ", 1" * (places - 1) + ")\nplot(v)", levels=places + 1)


def test_every_further_mixture_of_types_counts():
    number = copied_parts(mixtures(6))
    assert number > 2 * copied_parts(mixtures(5))
    # A written type sends all functions through the search for overloads as well.
    typed = mixtures(6).replace("f1(", "kept(float x) => x\nf1(", 1)
    assert copied_parts(typed) > number
    with pytest.raises(CompileError) as refused:
        transpile(mixtures(6), expansion_limit=number - 1)
    assert refused.value.diagnostics[0].code == FUNCTION_GROWS


def test_a_copy_is_named_as_the_script_wrote_its_function():
    # While the script is converted, the first overload has a name of its own,
    # and so has its copy for the second timeframe, which is called twice.
    source = chain("f(string tf) => request.security(syminfo.tickerid, tf, close) + "
                   "ta.sma(close, 2)\nf(string tf, float y) => y", "",
                   'v = f("1") + f("2") + f("2")\nplot(v)', levels=1)
    with pytest.raises(CompileError) as refused:
        transpile(source, expansion_limit=copied_parts(source) - 1)
    [diagnostic] = refused.value.diagnostics
    assert (diagnostic.code, diagnostic.args["name"]) == (FUNCTION_GROWS, "f")


def test_a_script_that_grew_too_far_is_not_converted_a_second_time(monkeypatch):
    conversions = []
    convert = pineforge_codegen._run_pipeline

    def counted(*args, **kwargs):
        conversions.append(args)
        return convert(*args, **kwargs)

    monkeypatch.setattr(pineforge_codegen, "_run_pipeline", counted)
    # The quotient is rounded, so another refusal comes from the script as it
    # is written, in a second conversion.
    script = EIGHT + "w = close * (1.0 / 7.0)\nplot(w)\n"
    with pytest.raises(CompileError):
        transpile(script + "int n = 1.5\nplot(n)\n")
    assert len(conversions) == 2
    conversions.clear()
    with pytest.raises(CompileError) as refused:
        transpile(script, expansion_limit=1)
    assert refused.value.diagnostics[0].code == FUNCTION_GROWS
    assert len(conversions) == 1


def test_a_request_whose_lines_grow_too_far_is_refused():
    # Lines of the script work the request out, in a second conversion. The C++
    # of the first one does without them, so it can't stand in for this one.
    source = chain("var float kept = 0.0\nkept := close\n"
                   'g(x) => request.security(syminfo.tickerid, "D", x[1])', "",
                   'v = g(kept)\nif v > close\n    strategy.entry("L", strategy.long)', levels=1)
    number = copied_parts(source)
    assert "_pf_requested_lines_0_" in transpile(source, expansion_limit=number)
    with pytest.raises(CompileError) as refused:
        transpile(source, expansion_limit=number - 1)
    assert refused.value.diagnostics[0].code in (FUNCTION_GROWS, VALUE_GROWS)


def refusal(door, source: str, **options):
    """The code and the text of the first refusal, or None."""
    if door is glue_json:
        answer = json.loads(door(source, **options))
        if answer["ok"]:
            return None
        first = answer["diagnostics"][0]
        return first["code"], first["message"]
    try:
        door(source, **options)
    except CompileError as error:
        return error.diagnostics[0].code, error.diagnostics[0].message
    return None


@pytest.mark.parametrize("door", (
    transpile, transpile_full, transpile_with_request_inventory, glue_json))
def test_every_door_takes_the_limit(door):
    number = copied_parts(EIGHT)
    assert refusal(door, EIGHT, expansion_limit=number) is None
    assert refusal(door, EIGHT, expansion_limit=number - 1)[0] == FUNCTION_GROWS
    for wrong in (0, -1, True, 0.5, "1"):
        assert refusal(door, EIGHT, expansion_limit=wrong) == (
            "PF-E5094",
            "Codegen option expansion_limit must be an integer of at least 1, or None.")


def long_script() -> str:
    """Fifty averages of the chart, each with its input, and a function with indicators for some of them."""
    lines = ["//@version=6", 'strategy("A long text")',
             "strength(float source, int length) =>",
             "    change = ta.change(source)",
             "    rise = ta.rma(math.max(change, 0.0), length)",
             "    fall = ta.rma(-math.min(change, 0.0), length)",
             "    fall == 0.0 ? 100.0 : 100.0 - 100.0 / (1.0 + rise / fall)"]
    for k in range(1, 51):
        lines += [f'length{k} = input.int({k + 2}, "Length of the average {k}", minval=1, maxval=200, step=1)',
                  f"average{k} = ta.ema(close, length{k})",
                  f"strength{k} = " + (f"strength(average{k}, length{k})" if k % 5 == 0 else "50.0"),
                  f"above{k} = close > average{k} and strength{k} >= 50.0"]
    lines += ["score = " + " + ".join(f"(above{k} ? 1.0 : 0.0)" for k in range(1, 51)),
              "if ta.crossover(score, 25.0)", '    strategy.entry("Long", strategy.long)',
              "if ta.crossunder(score, 25.0)", '    strategy.close("Long")', "plot(score)", ""]
    text = "\n".join(lines)
    assert len(text) > 10_000
    return text


ONE_FUNCTION_IN_THREE_REQUESTS = '''//@version=6
strategy("Three requests")
swing(float source, int fast, int slow) =>
    gap = ta.ema(source, fast) - ta.ema(source, slow)
    gap - ta.sma(gap, 9)
hour = request.security(syminfo.tickerid, "60", swing(close, 12, 26))
fourHours = request.security(syminfo.tickerid, "240", swing(close, 12, 26))
day = request.security(syminfo.tickerid, "D", swing(close, 12, 26))
rising = (hour > 0 ? 1 : 0) + (fourHours > 0 ? 1 : 0) + (day > 0 ? 1 : 0)
if rising == 3
    strategy.entry("Long", strategy.long)
if rising < 2
    strategy.close("Long")
plot(rising)
'''


@pytest.mark.parametrize("source", [
    pytest.param(long_script(), id="a-long-text"),
    pytest.param(ONE_FUNCTION_IN_THREE_REQUESTS, id="one-function-in-three-requests"),
])
def test_a_large_script_needs_less_than_a_tenth_of_the_limit(source):
    assert transpile(source, expansion_limit=limits.DEFAULT_EXPANSION_LIMIT // 10)


def test_no_private_script_needs_a_tenth_of_the_limit():
    for path in private_scripts():
        source = path.read_text(encoding="utf-8")
        assert transpile(source, filename=path.name, expansion_limit=limits.DEFAULT_EXPANSION_LIMIT // 10)
