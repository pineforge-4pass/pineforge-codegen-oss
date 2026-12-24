"""A counted loop carries its defining semantics across lowering contexts."""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.ast_nodes import ForStmt, FuncDef
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.codegen.endless_for import plan_endless_for_loops
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


def _parse(source):
    return Parser(Lexer(source).tokenize(), source=source).parse()


def test_requested_global_keeps_the_defining_library_bound():
    # Compare the increment expressions, excluding local names, the
    # integer missing-value guard and the surrounding evaluator.
    library = """//@version=5
library("Walk")
export count() =>
    int limit = 3
    int visits = 0
    for i = 0 to limit
        limit -= 1
        visits += 1
    visits
"""
    source = """//@version=6
strategy("Bound")
import examples/Walk/1 as W
total = W.count()
"""

    def increment(expr, start):
        cpp = transpile(source + f"plot({expr})\n", libraries={"examples/Walk/1": library})
        headers = [line for line in cpp.splitlines() if "for (int " in line and start in line]
        assert headers, cpp
        return {re.sub(r"\b\w+\b", "slot", line.split(";", 2)[2].strip()) for line in headers}

    chart = increment("total", "_for_start_")
    requested = increment("request.security(syminfo.tickerid, timeframe.period, total)",
                          "_for_start;")
    assert chart == requested == {"slot += (slot ? -slot : slot)) {"}


def _replay_header(header):
    """Analyze a v6 definition, then emit its typed body under another owner.

    This is a phase-boundary test, not a v5 source accepting a v6 header.
    Only the enclosing metadata changes after binding.
    """
    program = _parse(f"""//@version=6
strategy("Replay")
walk() =>
    int n = 0
    for i = {header}
        n += 1
    n
plot(walk())
""")
    ctx = Analyzer(program).analyze()
    owner = next(node for node in program.body if isinstance(node, FuncDef))
    owner.annotations = {**(owner.annotations or {}), "pine_version": 5}
    return CodeGen(ctx).generate()


def test_translated_end_is_read_after_each_advance():
    # The ordinary header must re-evaluate its end on continue too.
    cpp = _replay_header("0 to 3 - n")
    assert re.search(r"for \(int i = .*?; .*?; i \+= .*?, _for_end_\d+ = .*?\bn\b", cpp)


def test_translated_explicit_step_keeps_re10021():
    # The stored integer step's missing sentinel is not an error.
    cpp = _replay_header("0 to 3 by 0")
    assert re.search(
        r"if \(!is_na\((_for_step_\d+)\) && \1 <= 0\) "
        r"""pine_runtime_error\("'step' in loop must be greater than zero"\);""",
        cpp,
    )


def test_translated_header_binds_zero_then_tests_at_start():
    # The direction read precedes the first test's counter-dependent read.
    cpp = _replay_header("2 to 6 - i")
    assert re.search(
        r"int i = 0;\s+int (_for_end_\d+) = [^\n]*\bi\b[^\n]*;\s+"
        r".*?const bool _for_down_\d+ = [^\n]+;\s+"
        r"i = _for_start_\d+;\s+\1 = [^\n]*\bi\b[^\n]*;\s+for \(; ",
        cpp, re.S,
    )


def test_translated_counter_keeps_fractional_continuation():
    cpp = _replay_header("0.5 to 2.0 by 0.5")
    header = next(line for line in cpp.splitlines() if "for (" in line and "_for_start_" in line)
    assert "for (double i = " in header
    # Recorded on TradingView: a counter exactly 1e-10 past the end still counts.
    assert header.count("<= ::kTvFloatStepEnd") == 2


@pytest.mark.parametrize("requested", [False, True], ids=["chart", "request"])
@pytest.mark.parametrize("header, held", [
    pytest.param("4 / 2 to 0.5", "double", id="plain"),
    pytest.param("3 to i / 2 + 1", "double", id="reads-i"),
    # The C++ of this one is a double, but it is always a finite whole number.
    pytest.param("0 to array.size(two) - 1", "int", id="number-of-elements"),
])
def test_a_whole_number_loop_keeps_the_fraction_of_its_end(header, held, requested):
    # Recorded on TradingView: 4 / 2 to 0.5 counts 2 and 1. Cut to 0, it counted 0, too.
    call = "walk()"
    if requested:
        call = f"request.security(syminfo.tickerid, timeframe.period, {call})"
    cpp = transpile(f"""//@version=6
strategy("Kept end")
walk() =>
    two = array.from(1, 2)
    int n = 0
    for i = {header}
        n += 1
    n
plot({call})
""")
    # The chart's function has a loop of its own beside the requested one.
    starts = re.findall(
        r"\bint (\w+_for_start) = " if requested else r"\bint (_for_start_\d+) = ", cpp)
    assert starts, cpp
    for start in starts:
        end = start.replace("_for_start", "_for_end")
        assert re.search(rf"\b{held} {end} = ", cpp), cpp
        test, = [line for line in cpp.splitlines()
                 if "for (" in line and re.search(rf"\b{end}\b", line)]
        if held == "double":
            # expectation corrected: a plain comparison -> the 1e-10 by which a counter may lie
            # past its end, because TradingView counts to 115 in 0 to 1.15 * 100
            assert test.count("<= ::kTvFloatStepEnd") == 2, test
        else:
            assert f" >= {end}) : (" in test and f" <= {end}))" in test, test
    assert cpp.count("constexpr double kTvFloatStepEnd = ") == (held == "double")


def test_a_version_5_librarys_loop_cuts_its_end():
    # What its body counts from, by and to are whole numbers (support contracts).
    library = """//@version=5
library("Walk")
export count() =>
    int visits = 0
    for i = 4 to 0.5
        visits += 1
    visits
"""
    cpp = transpile(
        '//@version=6\nstrategy("Cut end")\nimport examples/Walk/1 as W\nplot(W.count())\n',
        libraries={"examples/Walk/1": library})
    assert re.search(r"\bint _for_end_\d+ = ", cpp), cpp
    assert "kTvFloatStepEnd" not in cpp


@pytest.mark.parametrize("owner", ["loop", "program"])
def test_endless_proof_uses_the_translated_bound(owner):
    # A typed chart loop can outlive either source version tag.
    program = _parse("""//@version=6
strategy("Proof")
int n = 0
for i = 0 to i
    n += 1
plot(n)
""")
    Analyzer(program).analyze()
    loop = next(node for node in program.body if isinstance(node, ForStmt))
    if owner == "loop":
        loop.annotations = {**(loop.annotations or {}), "pine_version": 5}
    else:
        program.version = 5
    assert plan_endless_for_loops(program) == {id(loop): "stop"}
