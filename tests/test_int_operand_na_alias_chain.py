"""Missingness queries visit shared aliases once, without changing emission."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.types import TypeInferer

HEAD = '//@version=6\nstrategy("Alias missingness", currency=currency.NONE)\n'


def _chain(depth):
    # From 0 or 1, forty doublings stay below 2 to the 53rd, so each alias is
    # stored as a whole number.
    return (
        HEAD
        + 'a0 = input.int(0, minval=0, maxval=1)\n'
        + ''.join(f'a{i} = a{i - 1} + a{i - 1}\n'
                  for i in range(1, depth + 1))
        + f'float acc = 0.0\nfor walkIndex = a{depth} to 0\n'
        '    acc += walkIndex\nplot(acc)\n'
        + f'observed = na(a{depth})\nplot(observed ? 1 : 0)\n'
    )


def _translate_with_linear_query_guard(monkeypatch, depth):
    # Only translation can be long. Fail *during* that call, rather than
    # timing an exponential walk after it finishes. This is a test assertion,
    # not a production work/depth cap. The 40-level translation hangs on the
    # base without this guard; with it the old code fails after bounded work.
    active = calls = maximum = 0

    def counted(walk):
        def wrapper(self, *args, **kwargs):
            nonlocal active, calls, maximum
            if active == 0:
                calls = 0
            calls += 1
            assert calls <= 32 * (depth + 1), "alias query revisited shared subgraphs"
            active += 1
            try:
                return walk(self, *args, **kwargs)
            finally:
                active -= 1
                if active == 0:
                    maximum = max(maximum, calls)
        return wrapper

    with monkeypatch.context() as patch:
        for name in ("_can_be", "_whole_number_parts", "_emitted_value_is_double"):
            patch.setattr(TypeInferer, name, counted(getattr(TypeInferer, name)))
        cpp = transpile(_chain(depth))
    assert maximum > 0
    return cpp, maximum


def _assignment(cpp, name):
    statements = [line.strip() for line in cpp.splitlines()
                  if re.match(rf'\s*{re.escape(name)} = ', line)]
    assert len(statements) == 1, statements
    return statements[0]


def test_forty_level_alias_chain_is_linear_and_keeps_statement_cpp(monkeypatch):
    shallow, small_work = _translate_with_linear_query_guard(monkeypatch, 3)
    deep, large_work = _translate_with_linear_query_guard(monkeypatch, 40)
    # 41/4 aliases, allowing the extra wide-arithmetic checks first reached
    # by the deep source. The per-query guard above also scales with depth.
    assert large_work <= 32 * small_work

    # Compare exactly a1's assignment and observed = na(aN). a1 has identical
    # operands in both scripts; observed tests the final alias for missingness
    # in both, with only the final alias spelling changed. All aliases are sums
    # of a nonmissing integer input. Neither comparison assumes equal numeric
    # values for a3 and a40 or equal widths for their arithmetic assignments.
    assert _assignment(deep, "a1") == _assignment(shallow, "a1")
    assert re.sub(r'\ba40\b', 'final_alias', _assignment(deep, "observed")) == re.sub(
        r'\ba3\b', 'final_alias', _assignment(shallow, "observed"))


# A number that can be missing is stored as a double, any other one of these as
# a whole number (docs/reference/known-codegen-quirks.md, 9).
WHOLE = r"int(64_t)?"


@pytest.mark.parametrize("written, stored", [("1", WHOLE), ("close > open ? 1 : int(na)", "double")])
def test_two_names_that_take_each_others_value_share_one_answer(written, stored):
    # The walk from left to right and back to left ends.
    cpp = transpile(HEAD + (
        "f() =>\n    int left = 0\n    int right = left\n"
        f"    right := {written}\n    left := right\n    left\nobserved = f()\nplot(observed)\n"))
    for name in ("left", "right"):
        assert re.search(rf"\b{stored} {name} = ", cpp), name


def test_a_name_has_the_answer_of_its_own_function():
    cpp = transpile(HEAD + (
        "f() =>\n    int left = close > open ? 1 : int(na)\n    left\n"
        "g() =>\n    int left = 0\n    left\nobserved = nz(f()) + g()\nplot(observed)\n"))
    assert re.search(r"\bdouble left = ", cpp)
    assert re.search(rf"\b{WHOLE} left = 0;", cpp)


def test_a_builtin_and_a_tuple_part_of_its_name_keep_distinct_answers():
    # The calendar's second always has a value, that of the tuple does not. ``clock`` begins with
    # 0: a variable that begins with a built-in number has a double for its slot whatever it holds
    # (docs/reference/known-codegen-quirks.md, 9).
    cpp = transpile(HEAD + (
        "pair() => [1, close > open ? 5 : int(na)]\nkept = 0\nclock = 0\nif close > 0\n"
        "    [one, second] = pair()\n    kept := second\nclock := second\nplot(kept + clock)\n"))
    assert "double kept = 0.0;" in cpp
    assert re.search(rf"\b{WHOLE} clock = 0;", cpp)
