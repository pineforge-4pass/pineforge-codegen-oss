"""A ``ta.*`` length made of a chain of names.

The run sizes an indicator before the script's own statements have set their
variables, so a length is written out down to the inputs it is made of. A name
that the length reads more than once is worked out once, in a constant: the
C++ grows with the lines of the chain, not with the ways through it.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.codegen.helpers import is_emitter_temporary
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

# Every line has the value of the line before it: 2 * n - n, and n + n - n.
TWO_NAMES = "{0} * 2 - {0}"
THREE_NAMES = "{0} + {0} - {0}"


def _chain(line: str, lines: int, name: str = "a") -> str:
    """``a1`` made from ``a0``, ``a2`` from ``a1`` and so on."""
    return "".join(
        f"{name}{i} = {line.format(f'{name}{i - 1}' if i > 1 else 'a0')}\n"
        for i in range(1, lines + 1))


def _steps(lines: int, name: str = "a") -> str:
    """One name per line, one more and one less by turns: line 40 is ``a0``."""
    return "".join(
        f"{name}{i} = {f'{name}{i - 1}' if i > 1 else 'a0'} {'+' if i % 2 else '-'} 1\n"
        for i in range(1, lines + 1))


def _script(chain: str, length: str) -> str:
    return ('//@version=6\nstrategy("length chain")\n'
            f'a0 = input.int(10)\n{chain}plot(ta.sma(close, {length}))\n')


def _reset(cpp: str) -> str:
    """The statement that sizes the average for the run, without its texts."""
    line = next(line for line in cpp.splitlines()
                if re.match(r"\s*_ta_sma_\d+ = ", line))
    return re.sub(r'"[^"]*"', '""', line)


@pytest.fixture(autouse=True)
def texts(monkeypatch):
    """Count the texts a translation reads. Reading a name again for every way
    to it would fill the memory: stop that inside the call."""
    count = {"read": 0, "limit": 20_000}
    dependencies = CodeGen._ctor_dependencies

    def counted(self, node):
        count["read"] += 1
        assert count["read"] <= count["limit"], (
            "a length was read once for every way through its names")
        return dependencies(self, node)

    monkeypatch.setattr(CodeGen, "_ctor_dependencies", counted)
    return count


@pytest.mark.parametrize("line", [TWO_NAMES, THREE_NAMES])
def test_a_chain_takes_one_constant_per_line(texts, line):
    sizes = []
    for lines in (20, 40):
        # The work grows with the lines, too.
        texts.update(read=0, limit=50 * lines)
        cpp = transpile(_script(_chain(line, lines), f"a{lines}"))
        reset = _reset(cpp)
        assert len(re.findall(r"const double _pf_len_\d+ = ", reset)) == lines
        assert re.findall(r"\ba\d+\b", reset) == []
        sizes.append(len(cpp))
    # Twice the lines: at most twice the C++, which also has a fixed part.
    assert sizes[1] < 2 * sizes[0]


def test_a_long_chain_reads_no_variable_before_it_is_set():
    # Past 33 names inside each other the length read a variable of the
    # script, which holds nothing yet when the run sizes the average.
    reset = _reset(transpile(_script(_steps(40), "a40")))
    assert re.findall(r"\ba\d+\b", reset) == []
    assert "get_input_int(" in reset


def test_a_length_that_reads_each_name_once_takes_no_constant():
    # Their complete C++ is compared with an earlier commit's in
    # test_ta_float_setting_from_input.py (integer-arithmetic and others).
    reset = _reset(transpile(_script("half = a0 * 2 - 1\n", "half")))
    # 32 bits may not hold the product. Recorded on TradingView: a whole number
    # has 64 bits, 100000 * 100000 is exact.
    assert '(static_cast<int64_t>(get_input_int("", 10)) * 2) - 1' in reset
    assert "_pf_len_" not in reset
    assert "_pf_len_" not in _reset(transpile(_script(_steps(33), "a33")))


def test_a_name_of_the_script_is_not_taken_for_a_constant():
    assert is_emitter_temporary("_pf_len_0")
    reset = _reset(transpile(_script(
        "_pf_len_0 = a0 * 2\nn = _pf_len_0 - a0\n", "n + n - n")))
    # The script's name is worked out here, too: 2 * a0 comes first, then n.
    assert re.findall(r"const double (\w+) = ", reset) == ["_pf_len_0_", "_pf_len_1"]
    assert not re.search(r"\b_pf_len_0\b", reset)


def test_the_token_renderer_works_each_name_out_once(monkeypatch):
    monkeypatch.setattr(
        CodeGen, "_lower_reset_expr_via_visitor", lambda self, *arguments: None)
    reset = _reset(transpile(_script(_chain(THREE_NAMES, 6), "a6")))
    assert ("const auto _pf_len_1 = (_pf_len_0 + _pf_len_0) - _pf_len_0; "
            "const auto _pf_len_2 = " in reset)
    assert len(re.findall(r"const auto _pf_len_\d+ = ", reset)) == 6
    assert "return _pf_len_5; " in reset


def _windows(length: int) -> list[tuple[int, int | None]]:
    """The average over ``length`` bars: its window and the sum in it, na
    until that many bars are there."""
    return [(length, sum(oracle.CLOSES[end - length:end]) if end >= length else None)
            for end in range(1, oracle.BARS + 1)]


@pytest.mark.parametrize("inputs, length, picked", [
    # half = round(10 / 2) = 5 and picked = 5 + 5 - 1 = 9
    ((), 10, 9),
    # half = 4, the input itself, and picked = half
    ((("Length", 4), ("Mode", "slow")), 4, 4),
])
def test_a_chain_sizes_the_average_by_the_value_of_its_last_line(inputs, length, picked):
    cpp = transpile(
        '//@version=6\nstrategy("length chain values")\n'
        'a0 = input.int(10, "Length")\n'
        + _chain(TWO_NAMES, 40, "b") + _chain(THREE_NAMES, 40, "c") + _steps(40, "d")
        + 'quick = input.string("fast", "Mode") == "fast"\n'
        'half = quick ? math.round(a0 / 2) : a0\n'
        'picked = quick ? half + half - 1 : half\n'
        'two = ta.sma(close, b40)\n'
        'three = ta.sma(close, c40)\n'
        'one = ta.sma(close, d40)\n'
        'mixed = ta.sma(close, picked)\n'
        'plot(two + three + one + mixed)\n')
    members = ("two", "three", "one", "mixed")
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members, inputs), opt="-O0",
                       label=f"length chain of {length}"),
        len(members))
    for index, name in enumerate(members):
        oracle.assert_per_bar(
            oracle.column(rows, index),
            _windows(picked if name == "mixed" else length), name)
