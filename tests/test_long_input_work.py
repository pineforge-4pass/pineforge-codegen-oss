"""Count the work of converting long selections and array constructors."""

import cProfile
import subprocess
import sys

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.ast_nodes import BoolLiteral, NumberLiteral, Ternary
from pineforge_codegen.codegen.constant_fold import fold_constant_binding
from pineforge_codegen.codegen.helpers import NamingHelper
from pineforge_codegen.codegen.types import TypeInferer, ternary_target_cpp_type
from tests._checked_ta_cpp import with_long_comparisons
from tests._e2e import reference_codegen
from tests._legacy_cpp import SETTER_STATUS, without_host_class_read
from tests._saved_state import without_saved_state


HEAD = '//@version=6\nstrategy("Long expressions")\n'
CHAINS = (64, 128, 256)
ARRAYS = (100, 200, 400)
CASES = ("int", "float", "string", "color", "last_na", "middle_na", "sum", "argument",
         "constant")


def _chain(size, nested, case):
    values = [str(i) for i in range(size + 1)]
    if case == "float":
        values = [f"{i}.5" for i in values]
    elif case == "string":
        values = [f'"{i}"' for i in values]
    elif case == "color":
        values = [f"#{i:06X}" for i in range(size + 1)]
    elif case == "last_na":
        values[-1] = "na"
    elif case == "middle_na":
        values[size // 2] = "na"
    if nested == "true":
        expr = "c ? " * size + values[-1] + "".join(f" : {v}" for v in reversed(values[:-1]))
    else:
        expr = "".join(f"c ? {v} : " for v in values[:-1]) + values[-1]
    if case == "sum":
        expr = f"({expr}) + 1"
    elif case == "argument":
        expr = f"math.abs({expr})"
    # Select the deepest arm when the condition is known during translation.
    condition = nested if case == "constant" else "close > open"
    return HEAD + f"c = {condition}\nresult = {expr}\n"


def _array(size):
    numbers = ", ".join(str(i) for i in range(1, size + 1))
    return HEAD + f"items = array.from({numbers})\n"


def _calls(function, *args):
    profile = cProfile.Profile(builtins=False)
    result = profile.runcall(function, *args)
    assert result is not None
    return {entry.code.co_qualname: entry.callcount for entry in profile.getstats()
            if not isinstance(entry.code, str)}


def _linear(counts, name):
    # Doubling the input allows twice the work plus a small margin for rounding.
    rows = [row.get(name, 0) for row in counts]
    assert all(large <= 2.25 * small + 2 for small, large in zip(rows, rows[1:])), (name, rows)
    return rows


@pytest.mark.parametrize("nested", ["false", "true"])
@pytest.mark.parametrize("case", CASES)
def test_ternary_work_grows_with_the_number_of_links(nested, case):
    counts = [_calls(transpile, _chain(size, nested, case)) for size in CHAINS]
    assert all(_linear(counts, TypeInferer._selection_contains_na.__qualname__))
    doubles = _linear(counts, TypeInferer._emitted_value_is_double.__qualname__)
    # A bare na can decide the target without asking about any double arms.
    if case == "int":
        assert all(doubles)
    assert all(_linear(counts, NamingHelper._walk_ast.__qualname__))


def test_array_width_work_grows_with_the_number_of_values():
    counts = [_calls(transpile, _array(size)) for size in ARRAYS]
    assert all(_linear(counts, "prepare_array_widths.<locals>.spec_of"))
    assert all(_linear(counts, NamingHelper._walk_ast.__qualname__))


def test_nested_operator_checks_reuse_known_arm_types():
    counts = [_calls(transpile, HEAD + "result = " + "true ? 1 : " * size + "2\n")
              for size in CHAINS]
    assert all(_linear(counts, Analyzer._operator_operand_type_uncached.__qualname__))


def test_constant_folding_follows_the_selected_chain_once():
    counts = []
    for size in CHAINS:
        expr = NumberLiteral(value=0)
        for i in range(size):
            expr = Ternary(condition=BoolLiteral(value=True), true_val=expr,
                           false_val=NumberLiteral(value=i + 1))
        counts.append(_calls(fold_constant_binding, expr, {}, {}))
    assert all(_linear(counts, TypeInferer._selection_contains_na.__qualname__))


def test_an_intermediate_integer_store_can_force_a_ternary_conversion():
    def link(tail):
        return Ternary(condition=BoolLiteral(value=True),
                       true_val=NumberLiteral(value=1), false_val=tail)

    inner = link(NumberLiteral(value=2))
    outer = link(inner)
    types = TypeInferer()
    types._index_int_widths = {types._INDEX_INT_SPOT: "int64_t"}
    types._index_int_stores = {id(inner): types._INDEX_INT_SPOT}
    types._index_int_reads = {}
    types._index_int_doubles = True
    types._asked_numbers = set()
    # A store that must retain infinity is emitted as a double even though
    # every number in the chain is written as an integer.
    assert ternary_target_cpp_type(
        [outer, inner], types._infer_type, types._emitted_value_is_double,
        index_int_target=types._index_int_target,
    ) == "double"


@pytest.mark.parametrize("nested,case", [
    (arm, case) for arm in ("false", "true") for case in CASES
] + [(None, "array")])
def test_long_inputs_keep_the_complete_cpp(nested, case):
    # Ask the converter before the traversal changes for the entire translation unit.
    base = "1ff0c4fe1b9940568fa8de62701f3699373a6ecb"
    tree = reference_codegen(base)
    assert tree is not None, f"NOT COMPARED: expected {base}, reference unavailable"
    for size in (ARRAYS if nested is None else CHAINS):
        source = _array(size) if nested is None else _chain(size, nested, case)
        before = subprocess.run(
            # That converter gives up after 120 seconds on the clock, and a busy machine
            # can need longer. Its text is asked for here, not its speed.
            [sys.executable, "-c",
             "import sys\nfrom pineforge_codegen import limits, transpile\n"
             "limits.MAX_TRANSPILE_SECONDS = 3600\n"
             "sys.stdout.buffer.write(transpile(sys.stdin.read()).encode())"],
            cwd=tree, input=source.encode(), capture_output=True,
        )
        assert before.returncode == 0 and before.stdout, (
            f"NOT COMPARED: expected C++ from {base}, got exit {before.returncode}, "
            f"{len(before.stdout)} bytes: {before.stderr.decode()}"
        )
        # That converter wrote neither the status of a refused setter nor what a live run saves,
        # its receipt doesn't name the host class, and it asked each question of a float comparison
        # by itself.
        after = with_long_comparisons(without_host_class_read(
            without_saved_state(transpile(source)).replace(SETTER_STATUS, "", 1)))
        assert after.encode() == before.stdout, size
