"""An untyped function parameter keeps each written call's type.

TradingView compiles a function whose parameter has no declared type once
per argument type: ``s(x) => str.tostring(x)`` spells ``s(2.5)`` as "2.5"
beside ``s(5)``'s "5", and ``twice(x) => x * 2`` returns 2.5 for
``twice(1.25)``. PineForge emitted one body typed from the first call
(``std::string s(int x)``), so every later float argument was narrowed to an
int: ``s(2.5)`` read "2", ``twice(1.25)`` 2.

A function that keeps nothing between its calls is emitted once for each
mixture of types its calls hand it, and so is a function it hands such a
parameter to, however many calls or paths lead there. One that keeps a value
has a copy for each path of calls. No call runs a body made for the types of
another one: a script whose copies do not fit is refused at the call that
needs one more.
TradingView's tape of ``fixtures/silent2_tv/cgs2_untyped_params`` spells
every value on each close.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pineforge_codegen import limits, transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay, source, tape_exits

FIXTURES = Path(__file__).parent / "fixtures" / "silent2_tv"
NAME = "cgs2_untyped_params"


def test_the_untyped_parameter_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    exits = replay(engine, tmp_path, {NAME: Build(source(NAME, FIXTURES))})[NAME]
    tape = tape_exits(NAME, FIXTURES)
    assert len(tape) == 336
    assert all(s.startswith("5|2.5|6|2.5|07|0") for s in tape.values())
    missed = mismatches(tape, exits)
    assert not missed, f"{len(missed)} of {len(tape)} exits differ:\n" + "\n".join(missed[:5])
    print(f"untyped params: {len(tape)} of {len(tape)} exit Signals equal TradingView's")


def _script(body: str) -> str:
    return ('//@version=6\nstrategy("untyped")\n' + body
            + '\nif bar_index > 0\n    strategy.entry("L", strategy.long)\n')


def test_each_call_gets_its_own_typed_body():
    cpp = transpile(_script(
        "s(x) => str.tostring(x)\n"
        "a = s(5)\n"
        "b = s(2.5)\n"))
    # expectation corrected: s_cs0(int64_t x) -> s_cs0(double x), because one call gives ``x`` a
    # fraction, so a double holds it in both bodies (quirk 9 in
    # docs/reference/known-codegen-quirks.md). 5 still spells "5", as in the tape above.
    assert "std::string s_cs0(double x)" in cpp
    assert "std::string s_cs1(double x)" in cpp
    assert "a = s_cs0(5);" in cpp and "b = s_cs1(2.5);" in cpp
    compile_cpp(cpp)


def test_a_forwarded_parameter_is_typed_per_path():
    cpp = transpile(_script(
        "twice(x) => x * 2\n"
        "wrap(y) => twice(y) + 1\n"
        "k = wrap(2)\n"
        "w = wrap(0.75)\n"))
    assert "double twice_cs1(double x)" in cpp
    assert "double wrap_cs1(double y)" in cpp
    assert "double w = " in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize("body", [
    # One family at every call: one shared body, as before.
    "s(x) => str.tostring(x)\na = s(5)\nb = s(6)\n",
    # A declared type is authoritative.
    "s(float x) => str.tostring(x)\na = s(5)\nb = s(2.5)\n",
])
def test_calls_of_one_family_keep_one_body(body):
    cpp = transpile(_script(body))
    assert "s_cs0" not in cpp and "s_cs1" not in cpp
    compile_cpp(cpp)


def test_a_whole_number_after_a_fraction_has_its_own_body():
    cpp = transpile(_script(
        "s(x) => str.tostring(x)\n"
        "b = s(2.5)\n"
        "a = s(5)\n"))
    assert "std::string s_cs0(double x)" in cpp
    # expectation corrected: s_cs1(int64_t x) -> s_cs1(double x), because a double holds ``x``
    # in both bodies (quirk 9 in docs/reference/known-codegen-quirks.md).
    assert "std::string s_cs1(double x)" in cpp
    assert "b = s_cs0(2.5);" in cpp and "a = s_cs1(5);" in cpp
    compile_cpp(cpp)


def test_shared_call_splits_by_family_beside_an_integer_call():
    """The second call runs the body for a whole number in both variants of the wrapper."""
    full = transpile_full(_script(
        "s(x) => str.tostring(x)\n"
        "g(y) => s(y) + s(1)\n"
        "a = g(1)\n"
        "b = g(2.5)\n"))
    cpp = full["cpp"]
    assert not [d for d in full["diagnostics"] if d.code == "PF-W2002"]
    # expectation corrected: int64_t for the whole number's bodies -> double, because one call
    # gives ``y`` a fraction, so a double holds it, and ``x`` behind it, in every body (quirk 9
    # in docs/reference/known-codegen-quirks.md). So the names tell the bodies apart, not the types.
    assert sorted(re.findall(r"std::string s_\w+\((\w+) x\)", cpp)) == ["double", "double"]
    called = []
    for index in (0, 1):
        signature = f"std::string g_cs{index}(double y)"
        assert signature in cpp
        body = cpp.split(signature, 1)[1].split("\n    }", 1)[0]
        called.append({arg: name for name, arg in re.findall(r"\b(s_\w+)\((y|1)\)", body)})
    whole, fraction = called
    assert whole["y"] == whole["1"] == fraction["1"] != fraction["y"]
    compile_cpp(cpp)


def _doubled(depth, first="x * 2"):
    """Helpers that each call the one before twice: 2**depth paths to f0."""
    return f"f0(x) => {first}\n" + "".join(
        f"f{k}(x) => f{k - 1}(x) + f{k - 1}(x)\n" for k in range(1, depth + 1))


def _many_calls(name, count):
    return "".join(f"v{k} = {name}({'close' if k % 2 else 'bar_index'})\n"
                   for k in range(count))


@pytest.mark.parametrize("body, names", [
    pytest.param(_doubled(16) + "a = f16(1)\nb = f16(1.5)\n",
                 [f"f{k}" for k in range(17)], id="many-paths"),
    pytest.param("s(x) => x * 2\n" + _many_calls("s", 70), ["s"], id="many-calls"),
    pytest.param("g(x) => x * 2\ns(x) => g(x)\n" + _many_calls("s", 70), ["g", "s"],
                 id="many-calls-of-a-helper"),
    pytest.param("f0(x) => x * 2\n"
                 + "".join(f"f{k}(x) => f{k - 1}(x)\n" for k in range(1, 30))
                 + _many_calls("f29", 100), [f"f{k}" for k in range(30)], id="many-helpers"),
])
def test_a_function_has_one_body_for_each_type_it_is_given(body, names):
    cpp = transpile(_script(body))
    bodies = re.findall(r"^    \w+ (\w+?)_(?:cs|_ni)\d+\((\w+) x\) \{$", cpp, re.M)
    # expectation corrected: one body with int64_t and one with double -> two with double,
    # because some calls give ``x`` a fraction, so a double holds it in both (quirk 9 in
    # docs/reference/known-codegen-quirks.md).
    assert sorted(bodies) == sorted((name, "double") for name in names for _ in range(2))
    compile_cpp(cpp)


def test_copies_that_do_not_fit_are_refused_at_their_call(monkeypatch):
    # An average keeps a value, so each of the 63 paths needs a copy.
    monkeypatch.setattr(limits, "MAX_FUNCTION_COPIES_CHARS",
                        20 * limits.MIN_FUNCTION_COPY_CHARS)
    with pytest.raises(CompileError) as refused:
        transpile(_script(_doubled(5, "ta.ema(x, 3)") + "a = f5(close)\n"))
    [found] = refused.value.diagnostics
    assert found.code == "PF-E0047"
    called = re.match(r"Too many copies of functions: this call of 'f(\d)' needs number 21,",
                      found.message)
    # f0 stands on line 3, and each helper after it calls the one before.
    assert called and found.location.line == 4 + int(called[1])
