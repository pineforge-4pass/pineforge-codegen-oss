"""Collection consumers and storage follow the resolved binding."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError


HEADER = '//@version=6\nstrategy("collection spellings")\n'
NUMBERS = "a = array.from(close, open)\n"
STRINGS = 'a = array.from("one", "two")\n'
MATRIX = "m = matrix.new<float>(1, 1, close)\n"


def _cpp(body):
    return transpile(HEADER + body)


def _refusal(body):
    with pytest.raises(CompileError) as caught:
        _cpp(body)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.location is not None
    return diagnostic.code, diagnostic.message


def _snapshot(body):
    # Compare the operation on the snapshot, independent of the owner name
    # (a method and a function have different written-call histories).
    cpp = _cpp(body)
    return re.findall(r"\b_pf_(?:local|collection)_hist_\w+\.(at|value|reference)\(1\b", cpp)


def _global_read(declaration, body):
    return _snapshot(declaration + f"readIt() =>{body}\nobserved = readIt()\n")


def test_number_element_and_array_result():
    direct = _global_read(NUMBERS, " array.sum(a[1])")
    copied = _global_read(NUMBERS, " array.sum(array.copy(a[1]))")
    assert direct == copied == ["at"]


def test_local_and_method_consumers_of_copy():
    local = _global_read(NUMBERS, "\n    part = array.copy(a[1])\n    part.size()")
    chained = _global_read(NUMBERS, " array.copy(a[1]).size()")
    assert local == chained == ["at"]


def test_element_copy_as_argument_or_receiver():
    namespace = _global_read(NUMBERS, " array.size(array.copy(a[1]))")
    method = _global_read(NUMBERS, " array.size((a[1]).copy())")
    assert namespace == method == ["at"]


def test_string_element_is_not_the_array():
    def read(expr):
        return _refusal(STRINGS + f"readIt() => {expr}\nobserved = readIt()\n")

    namespace = read("array.size(a[1])")
    assert namespace == read("(a[1]).size()")
    assert namespace[0] == "PF-E6074"


@pytest.mark.parametrize("access", ["array.get(a[1], 0)", "array.join(a[1])"])
def test_string_element_direct_and_returned(access):
    direct = _snapshot(STRINGS + f"readIt() => str.length({access})\n"
                       "observed = readIt()\n")
    returned = _snapshot(STRINGS + f"readIt() => {access}\n"
                         "observed = str.length(readIt())\n")
    assert direct == returned == ["at"]


@pytest.mark.parametrize("formal", ["array<float> ", ""])
def test_typed_and_inferred_parameter_history_alias(formal):
    def read(parameter, hint):
        return _snapshot(f"readIt({parameter}x) =>\n"
                         f"    {hint}prior = x[1]\n"
                         "    prior.size()\n" + NUMBERS + "observed = readIt(a)\n")

    assert read("array<float> ", "array<float> ") == read(formal, "") == ["reference"]


def test_string_parameter_direct_and_bound_element():
    def read(body):
        return _snapshot("readIt(array<string> x) =>\n    " + body + "\n"
                         + STRINGS + "observed = readIt(a)\n")

    direct = read("str.length(array.get(x[1], 0))")
    bound = read("part = array.get(x[1], 0)\n    str.length(part)")
    assert direct == bound == ["at"]


def test_matrix_receiver_argument_and_method():
    def read(body):
        return _refusal(f"method previousRows(matrix<float> x) => {body}\n"
                        + MATRIX + "observed = m.previousRows()\n")

    namespace = read("matrix.rows(x[1])")
    assert namespace == read("(x[1]).rows()")
    assert namespace[0] == "PF-E6068"


@pytest.mark.parametrize("selection", [
    "if close > open\n    a[1]\nelse\n    b",
    "switch\n    close > open => a[1]\n    => b",
])
def test_concat_after_selection(selection):
    def lower(value):
        cpp = _cpp(NUMBERS + "b = array.from(high)\n"
                   f"selected = {value}\nselected.concat(b)\n")
        return (cpp.count("::_pf_concat_read("),
                cpp.count("._pf_concat_target(this->bar_index_)"),
                bool(re.search(r"_PFArrayHistoryValue<[^;\n]+> selected\b", cpp)))

    assert lower("close > open ? a[1] : b") == lower(selection) == (1, 1, True)


def test_unused_matrix_history_alias():
    assert _snapshot(MATRIX + "matrix<float> prior = m[1]\n") == (
        _snapshot(MATRIX + "prior = m[1]\n")
    ) == ["value"]


def test_matrix_parameter_and_method_receiver():
    method = _refusal("method previousRows(matrix<float> x) => matrix.rows(x[1])\n"
                      + MATRIX + "observed = m.previousRows()\n")
    function = _refusal("previousRows(matrix<float> x) => matrix.rows(x[1])\n"
                        + MATRIX + "observed = previousRows(m)\n")
    assert method == function
    assert method[0] == "PF-E6068"


def test_selection_of_one_history_binding():
    def read(receiver):
        cpp = _cpp(NUMBERS + "k = bar_index % 2\n"
                   f"observed = array.size({receiver}[k])\n")
        return re.findall(r"\b_pf_collection_hist_a\.(open_slot|at|close)\(", cpp)

    assert read("a") == read("(close > open ? a : a)") == ["open_slot", "at", "close"]


def _shadow(outer, inner):
    cpp = _cpp(f"{outer}amount = 2.0\n"
               'seen = ""\n'
               "if close > open\n"
               f'    {inner}amount = "local"\n'
               "    seen := amount\n"
               "observed = amount + 1\n")
    return set(re.findall(r"\b(double|std::string) amount\b", cpp))


def test_written_and_inferred_outer_float_keep_both_declarations():
    assert _shadow("float ", "string ") == _shadow("", "string ") == {"double", "std::string"}


def test_written_and_inferred_inner_string_keep_both_declarations():
    assert _shadow("float ", "string ") == _shadow("float ", "") == {"double", "std::string"}


def test_int_write_keeps_the_float_declaration_written_or_inferred():
    def read(hint):
        cpp = _cpp(f"{hint}amount = 2.0\n"
                   "seen = 0.0\n"
                   "if bar_index > 0\n"
                   "    amount = 3\n"
                   "    seen := amount\n"
                   "observed = amount + 1\n")
        return re.findall(r"\b(double|int|int64_t) amount\b", cpp)

    declared = read("float ")
    assert "double" in declared
    assert declared == read("")


def test_new_prefixed_method_on_a_value_receiver():
    def result(receiver):
        cpp = _cpp("type Reading\n    float price\n"
                   "method newPrice(Reading self) => self.price + 1.0\n"
                   f"readPrice(Reading {receiver}) => {receiver}.newPrice()\n"
                   "item = Reading.new(close)\nobserved = readPrice(item)\n")
        return re.findall(r"^    (\S+) readPrice\(", cpp, re.M)

    assert result("itemArg") == result("Reading") == ["double"]


def test_table_array_switch_arm():
    # TradingView builds an array of tables; a size is optional, as for the
    # other ``array.new_*``.
    ordinary = _cpp("items = array.new_table()\nobserved = items.size()\n")
    selected = _cpp("items = switch 0\n    0 => array.new_table()\nobserved = items.size()\n")
    assert "std::vector<double> items;" in ordinary
    assert "std::vector<double> items;" in selected


def test_bound_array_constructor_name_is_not_fresh():
    def pass_alias(receiver):
        return _refusal("saved = array.from(close)\n"
                        "method new_float(float self) =>\n"
                        "    saved.push(self)\n    saved\n"
                        "touch(array<float> xs) =>\n    xs.push(open)\n    xs.size()\n"
                        f"readIt(float {receiver}) => touch({receiver}.new_float())\n"
                        "observed = readIt(close)\n")

    ordinary = pass_alias("price")
    assert ordinary == pass_alias("array")
    assert "would pass a copy" in ordinary[1]


def test_bound_untyped_concat_receiver():
    def storage(receiver):
        # Methods are registered even without calls. The second parameter
        # has a lexical binding but no call-site TypeSpec at planning time.
        cpp = _cpp(f"method appendAverage(float price, {receiver}) =>\n"
                   f"    {receiver}.concat(array.from(ta.sma(price, 2)))\n"
                   + NUMBERS + "observed = a.size()\n")
        return re.findall(r"class _PFSliceArray\b", cpp)

    assert storage("items") == storage("matrix") == ["class _PFSliceArray"]


def test_tostring_value_binding():
    def reads(argument):
        cpp = _cpp("z = close - close\nshares = math.floor(100 / z)\n"
                   "positive = shares > 0\n"
                   f"textValue = str.tostring({argument})\n")
        # The text takes the number itself
        # (docs/reference/known-codegen-quirks.md, 9).
        return (cpp.count("double shares = 0.0;"),
                cpp.count("auto _pna_l = (shares);"),
                cpp.count("pine_str_tostring_tv(shares, "))

    assert reads("shares") == reads("value=shares") == (1, 1, 1)
