"""An int that can be na keeps its na wherever it is stored.

The codegen holds an int that can be na (``int q = switch ... => na``) in a ``double``
(NaN is its na), and so every place that is given it: an element, a tuple slot, a
field, a parameter and a result (quirk 9 in docs/reference/known-codegen-quirks.md). A
conversion of NaN to int is undefined and gave 0 on the engine runs, where Pine
stores na. A store of a present int keeps its spelling, unless a matrix or a map
takes it: they hold whole numbers in 64 bits.
"""

import re

import pytest

from pineforge_codegen import transpile
from tests._checked_ta_cpp import without_nonfinite_float_forms
from tests._numeric_expected import INT64_STORE_BRANCHES, integer_to_double

HEADER = (
    '//@version=6\nstrategy("int na stores", initial_capital = 100000)\n'
    'missing = input.bool(true, "Missing")\n'
    'fixed = input.int(2, "Fixed", minval = 1, maxval = 2)\n'
)
Q_SWITCH = "int q = switch\n    not missing => fixed\n    => na\n"
# An element that is a double takes ``q`` so.
Q_HELD = integer_to_double("q")


def _emitted_line(cpp: str, needle: str) -> str:
    lines = [line for line in cpp.splitlines() if needle in line]
    assert len(lines) == 1, (needle, lines)
    return lines[0]


ARRAY_READ = "float t = na(arr.get(0)) ? 1.0 : 0.0\n"
MATRIX_READ = "float t = na(m.get(0, 0)) ? 1.0 : 0.0\n"
MAP_READ = 'float t = na(mp.get("q")) ? 1.0 : 0.0\n'


@pytest.mark.parametrize(
    "body, needle",
    [
        pytest.param(
            "arr = array.new_int(1, q)\n" + ARRAY_READ,
            "arr = [&](auto _pf_array_new_size", id="array-new-int",
        ),
        pytest.param(
            "arr = array.new<int>(1, q)\n" + ARRAY_READ,
            "arr = [&](auto _pf_array_new_size", id="array-new-generic",
        ),
        pytest.param(
            "arr = array.new_int(0)\narr.push(q)\n" + ARRAY_READ,
            "arr.push_back(", id="array-push",
        ),
        pytest.param(
            "arr = array.new_int(0)\narr.unshift(q)\n" + ARRAY_READ,
            "arr.insert(arr.begin(),", id="array-unshift",
        ),
        pytest.param(
            "arr = array.new_int(1, 0)\narr.set(0, q)\n" + ARRAY_READ,
            '"index_out_of_bounds", "set"', id="array-set",
        ),
        pytest.param(
            "arr = array.new_int(1, 0)\narr.fill(q)\n" + ARRAY_READ,
            "std::fill(arr.begin(), arr.end(),", id="array-fill",
        ),
        pytest.param(
            "arr = array.new_int(0)\narr.insert(0, q)\n" + ARRAY_READ,
            '"index_out_of_bounds", "insert"', id="array-insert",
        ),
        pytest.param(
            "arr = array.from(q, q)\n" + ARRAY_READ,
            "arr = std::vector<double>{", id="array-from",
        ),
        pytest.param(
            "m = matrix.new<int>(1, 1, q)\n" + MATRIX_READ,
            "m = PineMatrix::new_(1, 1,", id="matrix-new",
        ),
        pytest.param(
            "m = matrix.new<int>(1, 1, 0)\nm.set(0, 0, q)\n" + MATRIX_READ,
            "m.set((int)(0), (int)(0),", id="matrix-set",
        ),
        pytest.param(
            "m = matrix.new<int>(1, 1, 0)\nm.fill(q)\n" + MATRIX_READ,
            "m.fill(", id="matrix-fill",
        ),
        pytest.param(
            'mp = map.new<string, int>()\nmp.put("q", q)\n' + MAP_READ,
            "put(__pf_map_param_arg_0", id="map-put",
        ),
    ],
)
def test_int_held_as_double_is_stored_na_preserving(body, needle):
    cpp = transpile(HEADER + Q_SWITCH + body)
    assert "double q = 0.0;" in cpp
    assert Q_HELD in _emitted_line(cpp, needle)


@pytest.mark.parametrize(
    "body, needle",
    [
        pytest.param(
            "arr = array.new_int(0)\narr.push(fixed)\n" + ARRAY_READ,
            "arr.push_back(", id="array-push-input",
        ),
        pytest.param(
            "arr = array.new_int(1, 5)\n" + ARRAY_READ,
            "arr = [&](auto _pf_array_new_size", id="array-new-literal",
        ),
        pytest.param(
            "arr = array.from(fixed, 3)\n" + ARRAY_READ,
            "arr = std::vector<int>{", id="array-from-present",
        ),
    ],
)
def test_store_of_a_present_int_keeps_its_spelling(body, needle):
    cpp = transpile(HEADER + body)
    line = _emitted_line(cpp, needle)
    assert not re.search(r"auto _pf_[vw]\b", line)
    assert "2147483648.0" not in line


@pytest.mark.parametrize(
    "body, needle",
    [
        pytest.param(
            "m = matrix.new<int>(1, 1, fixed)\n" + MATRIX_READ,
            "m = PineGenericMatrix<int64_t>::new_(1, 1,", id="matrix-new-input",
        ),
        pytest.param(
            'mp = map.new<string, int>()\nmp.put("k", fixed)\n' + MAP_READ,
            "put(__pf_map_param_arg_0", id="map-put-input",
        ),
    ],
)
def test_a_matrix_and_a_map_widen_a_present_int(body, needle):
    # expectation corrected: the name alone -> its store in 64 bits, because a matrix and
    # a map hold whole numbers in 64 bits now. Recorded on TradingView: 5000000000 in a
    # map is exact.
    line = _emitted_line(transpile(HEADER + body), needle)
    assert "auto _pf_v = (fixed); " + INT64_STORE_BRANCHES in line


PAIR_SOURCE = (
    '//@version=6\nstrategy("tuple na", initial_capital = 100000)\n'
    "pair(bool missing, int fixed) =>\n"
    "    int q = switch\n        not missing => fixed\n        => na\n"
    "    [q, fixed + 5]\n"
    'missing = input.bool(true, "Missing")\n'
    'fixed = input.int(2, "Fixed", minval = 1, maxval = 2)\n'
    "[x, tag] = pair(missing, fixed)\n"
    "float code = na(x) ? 1.0 : 2.0\n"
)


def test_tuple_return_keeps_an_int_held_as_double():
    cpp = transpile(PAIR_SOURCE)
    line = _emitted_line(cpp, "return std::make_tuple(")
    assert "return std::make_tuple(q, " in line


UDT_SOURCE = (
    '//@version=6\nstrategy("udt na field", initial_capital = 100000)\n'
    "type Size\n    int value\n"
    "method read(Size self, int value) =>\n    na(self.value) ? self.value : value\n"
    'missing = input.bool(true, "Missing")\n'
    'fixed = input.int(2, "Fixed", minval = 1, maxval = 2)\n'
    "int q = switch\n    not missing => fixed\n    => na\n"
    "s = Size.new(q)\n"
    "x = s.read(s.value)\n"
    "float code = na(x) ? 1.0 : 2.0\n"
)


def test_udt_int_field_that_may_hold_na_keeps_it_through_parameter_and_return():
    cpp = transpile(UDT_SOURCE)
    # The field, the parameter and the result are doubles, so nothing is converted.
    assert re.search(r"\bdouble _udt_Size_read\([^()]* self, double value\)", cpp)
    call = _emitted_line(cpp, "x = _udt_Size_read(")
    assert "_udt_Size_read(s, _pf_udt_Size.read(s).value)" in call
    # expectation corrected: is_na() of the field -> na() of a double, which is true for an
    # infinity as well, because the field is one (docs/reference/known-codegen-quirks.md, 9).
    returned = _emitted_line(
        without_nonfinite_float_forms(cpp), "is_na(_pf_udt_Size.read(self).value)")
    assert not re.search(r"\b_pf_[vw]\b", returned)


def test_udt_int_field_that_cannot_hold_na_keeps_its_spelling():
    cpp = transpile(
        '//@version=6\nstrategy("udt present field", initial_capital = 100000)\n'
        "type Counter\n    int n\n"
        "method read(Counter self, int extra) =>\n    na(self.n) ? self.n : extra\n"
        'fixed = input.int(2, "Fixed", minval = 1, maxval = 2)\n'
        "c = Counter.new(fixed)\n"
        "x = c.read(c.n)\n"
        "float code = na(x) ? 1.0 : 2.0\n"
    )
    call = _emitted_line(cpp, "x = _udt_Counter_read(")
    assert not re.search(r"\b_pf_[vw]\b", call)
    returned = _emitted_line(cpp, "is_na(_pf_udt_Counter.read(self).n)")
    assert not re.search(r"\b_pf_[vw]\b", returned)
