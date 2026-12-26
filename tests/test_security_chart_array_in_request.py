"""An array that a request reads is made on the requested bar, whatever fills it.

What stands in the expression of ``request.security`` is worked out on the
requested bar, and so is an array in it, with every line that writes it.
"""

import re

import pytest

from pineforge_codegen import transpile
from tests.test_requested_loop_state import _closed_and_open_runs, HOUR_MS, NA


PRELUDE = '//@version=6\nstrategy("Array request")\n'
ARRAY = 'array<float> samples = array.from(close - open, open - close)\n'
VAR_ARRAY = "var array<float> samples = array.new<float>()\n"

HELD = "float held = 0.0\nheld := close * 2.0\n"
COUNTS = "counts() =>\n    var int n = 0\n    n += 1\n    n\n"

# For each row the lines ahead of the request, its expression, and the value on
# the hours 0 to 4. They open at 3, 8, 5, 11 and 5 and close at 7, 3, 9, 4 and 10.
ROWS = {
    # (7 + 3) / 2, (3 + 9) / 2, (9 + 4) / 2, (4 + 10) / 2.
    "an_indicator": (
        "array<float> samples = array.from(ta.sma(close, 2), open)\n",
        "samples.get(0)", (NA, 5, 6, 6.5, 7)),
    # The close of the hour before.
    "the_past": (
        "array<float> samples = array.from(close[1], open)\n",
        "samples.get(0)", (NA, 7, 3, 9, 4)),
    # Twice the close.
    "a_variable": (
        HELD + "array<float> samples = array.from(held, open)\n",
        "samples.get(0)", (14, 6, 18, 8, 20)),
    # (14 + 6) / 2, (6 + 18) / 2, (18 + 8) / 2, (8 + 20) / 2.
    "an_indicator_of_the_array": (
        HELD + "array<float> samples = array.from(held, open)\n",
        "ta.sma(samples.get(0), 2)", (NA, 10, 12, 13, 14)),
    # Read twice, made once: 1 + 10 * 1, 2 + 10 * 2 and so on.
    "a_function_with_a_var": (
        COUNTS + "array<int> samples = array.from(counts(), 0)\n",
        "samples.get(0) + 10 * samples.get(0)", (11, 22, 33, 44, 55)),
    # The declaration is a line of every hour, so the hours that don't read the
    # array count too.
    "behind_a_condition": (
        COUNTS + "array<int> samples = array.from(counts(), 0)\n",
        "close > 5.0 ? samples.get(0) : -1.0", (1, -1, 3, -1, 5)),
    # The means of the first row.
    "written_in_the_expression": (
        "", "array.get(array.from(ta.sma(close, 2), open), 0)", (NA, 5, 6, 6.5, 7)),
    # The larger of open and close, and 100 times their sum: 7 + 100 * 10,
    # 8 + 100 * 11, 9 + 100 * 14, 11 + 100 * 15, 10 + 100 * 15.
    "other_functions_of_an_array": (
        "array<float> samples = array.from(open, close)\n",
        "samples.max() + 100.0 * array.sum(samples)", (1007, 1108, 1409, 1511, 1510)),
    # The number of the hour before. Hour 0 has none.
    "whole_numbers": (
        "array<int> samples = array.from(bar_index[1], 0)\n",
        "samples.get(0)", (NA, 0, 1, 2, 3)),
    # Twice the close and the open: 14 + 3, 6 + 8, 18 + 5, 8 + 11, 20 + 5. The
    # variables are not the ``.size()`` and ``std::vector`` of the C++.
    "variables_called_size_and_vector": (
        "float size = 0.0\nsize := close * 2.0\nfloat vector = 0.0\nvector := open\n"
        "array<float> samples = array.from(size, vector)\n",
        "samples.get(0) + samples.get(1)", (17, 14, 23, 19, 25)),
    # The high of each hour, not its time.
    "a_variable_called_time": (
        "var float time = na\ntime := high\n"
        "array<float> samples = array.from(time, open)\n",
        "samples.get(0)", (9, 8, 10, 11, 11)),
    # (3 + 7 * 2) / 4, (8 + 3 * 2) / 4, (5 + 9 * 2) / 4, (11 + 4 * 2) / 4 and
    # (5 + 10 * 2) / 4. The array is one of float, made from whole numbers.
    "a_functions_own_array": (
        "weighted() =>\n    array<float> weights = array.from(1, 2)\n"
        "    (open * weights.get(0) + close * weights.get(1)) / 4\n",
        "nz(weighted())", (4.25, 3.5, 5.75, 4.75, 6.25)),
    # The close less the open: 7 - 3, 3 - 8, 9 - 5, 4 - 11 and 10 - 5.
    "an_array_given_to_a_function": (
        "first_of(array<float> values) => values.get(0)\n" + ARRAY,
        "nz(first_of(samples))", (4, -5, 4, -7, 5)),
    # The close, which a line has put into the array.
    "an_array_that_a_line_fills_given_to_a_function": (
        "first_of(values) => nz(array.size(values) > 0 ? array.get(values, 0) : na, -1)\n"
        "samples = array.new<float>()\nsamples.push(close)\n",
        "first_of(samples)", (7, 3, 9, 4, 10)),
    # The mean of the closes so far: 7, 10 / 2, 19 / 3, 23 / 4 and 33 / 5.
    "a_var_array_given_to_a_function": (
        "mean_of(array<float> values) => values.avg()\n"
        "var array<float> samples = array.new<float>()\nsamples.push(close)\n",
        "mean_of(samples)", (7, 5, 19 / 3, 5.75, 6.6)),
    # The highest close so far less the last: 7 - 7, 7 - 3, 9 - 9, 9 - 4 and
    # 10 - 10. Both parameters are called like the array.
    "an_array_that_a_function_hands_on": (
        "highest_of(array<float> samples) => samples.max()\n"
        "below_it(array<float> samples) => highest_of(samples) - samples.last()\n"
        "var array<float> samples = array.new<float>()\nsamples.push(close)\n",
        "below_it(samples)", (0, 4, 0, 5, 0)),
    # 7, 7 + 3, 10 + 9, 19 + 4 and 23 + 10.
    "a_method_of_an_array": (
        "method total(array<float> values) => values.sum()\n"
        "var array<float> samples = array.new<float>()\nsamples.push(close)\n",
        "samples.total()", (7, 10, 19, 23, 33)),
    # The close of hour 0, on every hour.
    "a_var_array": (
        "var array<float> samples = array.from(close, 1.0)\n",
        "samples.get(0)", (7, 7, 7, 7, 7)),
    # 7, 7 + 3, 10 + 9, 19 + 4 and 23 + 10: one value for each hour, however
    # often an open hour is worked out.
    "a_var_array_that_grows": (
        "var array<float> samples = array.new<float>()\nsamples.push(close)\n",
        "samples.sum()", (7, 10, 19, 23, 33)),
    # Hours 0, 2 and 4 close above 5. Hours 1 and 3 are above it only while
    # they are open.
    "a_var_array_behind_a_condition": (
        "var array<float> samples = array.new<float>()\n"
        "if close > 5.0\n    samples.push(close)\n",
        "samples.size()", (1, 1, 2, 2, 3)),
    # Pine var holds na until hour 1, then one push per requested bar.
    "a_missing_var_array": (
        "var array<float> samples = na\n"
        "if bar_index == 1\n    samples := array.new<float>()\n"
        "if bar_index > 0\n    samples.push(close)\n",
        "na(samples) ? -1 : samples.size()", (-1, 1, 2, 3, 4)),
    # The second requested bar closes at 3. The function keeps that array
    # through all later hours, including updates of the open hour.
    "a_missing_array_in_a_function": (
        "saved() =>\n    var array<float> x = na\n"
        "    if bar_index == 1\n        x := array.from(close)\n"
        "    na(x) ? -1.0 : x.get(0)\n",
        "saved()", (-1, 3, 3, 3, 3)),
    # Without var the declaration runs every hour. Only hour 1 has an array.
    "a_fresh_missing_array_in_a_function": (
        "sample() =>\n    array<float> x = na\n"
        "    if bar_index == 1\n        x := array.from(close)\n"
        "    na(x) ? -1.0 : x.get(0)\n",
        "sample()", (-1, 3, -1, -1, -1)),
    # The means of the first row.
    "an_indicator_in_a_var_array": (
        "var array<float> samples = array.new<float>()\nsamples.push(ta.sma(close, 2))\n",
        "samples.last()", (NA, 5, 6, 6.5, 7)),
    # The number of the hour before. Hour 0 has none.
    "whole_numbers_in_a_var_array": (
        "var samples = array.new<int>()\narray.unshift(samples, bar_index[1])\n",
        "samples.get(0)", (NA, 0, 1, 2, 3)),
    # Two values, the oldest out and the newest in: the close of the hour before.
    "a_window_of_two": (
        "var samples = array.from(0.0, 0.0)\nsamples.shift()\nsamples.push(close)\n",
        "samples.first()", (0, 7, 3, 9, 4)),
    # The highest close so far.
    "a_sorted_var_array": (
        "var samples = array.new<float>()\nsamples.push(close)\n"
        "samples.sort(order.descending)\n",
        "samples.first()", (7, 7, 9, 9, 10)),
    # The open of the last hour that closed above 5.
    "a_var_array_that_is_replaced": (
        "var array<float> samples = array.from(0.0)\n"
        "if close > 5.0\n    samples := array.from(open, close)\n",
        "samples.get(0)", (3, 3, 5, 5, 5)),
    # The open of an hour that closes above 5, else its close.
    "an_array_that_is_replaced": (
        "array<float> samples = array.from(close)\n"
        "if close > 5.0\n    samples := array.from(open)\n",
        "samples.get(0)", (3, 3, 5, 4, 5)),
    # 7 + 3, 3 + 8, 9 + 5, 4 + 11 and 10 + 5.
    "an_array_that_lines_fill": (
        "samples = array.new<float>()\nsamples.push(close)\nsamples.push(open)\n",
        "samples.sum()", (10, 11, 14, 15, 15)),
    # Hours 0, 2 and 4 close above 5. The array is new on every hour.
    "an_array_filled_behind_a_condition": (
        "samples = array.new<float>()\nif close > 5.0\n    samples.push(close)\n",
        "samples.size()", (1, 0, 1, 0, 1)),
    # The close of the hour before.
    "an_array_filled_in_a_loop": (
        "samples = array.new<float>()\nfor i = 0 to 1\n    samples.push(close[i])\n",
        "samples.get(1)", (NA, 7, 3, 9, 4)),
    # Twice the close, and 0 + 1: the loop goes round until the other array
    # holds two.
    "two_arrays_in_one_loop": (
        "samples = array.new<float>()\ntaken = array.new<float>()\n"
        "while taken.size() < 2\n    samples.push(close + taken.size())\n    taken.push(open)\n",
        "samples.sum()", (15, 7, 19, 9, 21)),
    # The open of hour 0 and the close: 3 + 7, 3 + 3, 3 + 9, 3 + 4 and 3 + 10. The
    # second variable is not the member that says whether ``level`` has started.
    "beside_a_variable_called_level_initialized": (
        "var float level = na\nvar bool level_initialized = false\n"
        "if not level_initialized\n    level := open\n    level_initialized := true\n"
        "samples = array.from(level)\nsamples.push(close)\n",
        "samples.sum()", (10, 6, 12, 7, 13)),
    # The close of the hour before.
    "a_var_array_written_in_a_loop": (
        "var array<float> samples = array.from(0.0, 0.0)\n"
        "for i = 0 to 1\n    samples.set(i, close[i])\n",
        "samples.get(1)", (NA, 7, 3, 9, 4)),
    # The close of an hour that closes above 5, else its open.
    "a_var_array_filled_in_a_switch": (
        "var array<float> samples = array.new<float>()\n"
        "switch\n    close > 5.0 => samples.push(close)\n    => samples.push(open)\n",
        "samples.last()", (7, 8, 9, 11, 10)),
    # The sums of the array that grows. Each bar of a backtest is new, so 0 is added.
    "a_var_array_beside_a_fact_of_the_chart": (
        "var array<float> samples = array.new<float>()\nsamples.push(close)\n",
        "samples.sum() + (barstate.isnew ? 0 : 1)", (7, 10, 19, 23, 33)),
    # The high of each hour.
    "an_array_that_a_function_hands_back": (
        ARRAY + "samples.set(0, high)\npick() => samples\n",
        "pick().get(0)", (9, 8, 10, 11, 11)),
    # The closes so far.
    "a_function_that_writes_it": (
        VAR_ARRAY + "note() =>\n    samples.push(close)\n    0\nn = note()\n",
        "samples.sum()", (7, 10, 19, 23, 33)),
    "a_function_that_it_is_handed_to": (
        "grow(array<float> values) =>\n    values.push(close)\n    0\n"
        + VAR_ARRAY + "n = grow(samples)\n",
        "samples.sum()", (7, 10, 19, 23, 33)),
    # Hours 0, 2 and 4 close above their opens.
    "a_line_in_a_block_whose_value_is_taken": (
        VAR_ARRAY + "n = if close > open\n    samples.push(close)\n    1\nelse\n    0\n",
        "samples.size()", (1, 1, 2, 2, 3)),
    # The closes of the same hours.
    "a_block_with_an_array_of_its_own": (
        VAR_ARRAY + "if close > open\n    own = array.from(close)\n"
        "    samples.push(own.get(0))\n",
        "samples.sum()", (7, 7, 16, 16, 26)),
    "a_loop_over_the_values_of_an_array": (
        VAR_ARRAY + "for value in array.from(1.0, 2.0)\n    samples.push(value)\n",
        "samples.size()", (2, 4, 6, 8, 10)),
    # One position on every hour, and 0 each time.
    "filled_with_what_only_the_chart_knows": (
        VAR_ARRAY + "samples.push(strategy.position_size)\n",
        "samples.size() + samples.sum()", (1, 2, 3, 4, 5)),
    # The close of the hour before, which the matrix kept.
    "filled_from_a_matrix": (
        ARRAY + "var grid = matrix.new<float>(1, 1, 0.0)\nfloat held = 0.0\n"
        "held := grid.get(0, 0)\nsamples.push(held)\ngrid.set(0, 0, close)\n",
        "samples.last()", (0, 7, 3, 9, 4)),
    # The closes so far, put in through a second name of the array.
    "filled_through_a_second_name": (
        VAR_ARRAY + "other = samples\nother.push(close)\n",
        "samples.sum()", (7, 10, 19, 23, 33)),
    # The high of each hour.
    "read_through_a_second_name": (
        ARRAY + "other = samples\nsamples.push(high)\n",
        "other.last()", (9, 8, 10, 11, 11)),
    # The two names share one array for as long as an hour runs, as they do on a
    # chart (tests/test_array_names.py): 1 + 1 elements each on hour 0. Then the
    # first keeps its two, and the second goes on to 3, 4, 5 and 6.
    "one_array_on_the_first_hour": (
        "var a = array.from(1)\nvar b = array.new<int>()\n"
        "if bar_index == 0\n    b := a\nb.push(2)\n",
        "a.size() * 10 + b.size()", (22, 23, 24, 25, 26)),
    # The same from an empty array on: 1 and 1, then 1 and 2 to 5.
    "a_var_that_begins_as_another": (
        VAR_ARRAY + "var other = samples\nother.push(close)\n",
        "samples.size() * 10 + other.size()", (11, 12, 13, 14, 15)),
}


def _evaluator(cpp: str, sec_id: int = 0) -> str:
    start = cpp.index(f"    void _eval_security_{sec_id}(")
    end = cpp.index("\n    }\n", start)
    return " ".join(cpp[start:end].split())


def _script(declarations: str, payload: str, timeframe="60", flags="") -> str:
    return (PRELUDE + declarations
            + f'x = request.security(syminfo.tickerid, "{timeframe}", {payload}{flags})\n'
            + 'plot(x)\n')


@pytest.mark.parametrize("timeframe, flags", [
    # Default merging changes the array's inputs, not the request's clock.
    ("60", ""),
    # A different fixed timeframe still supplies its own open and close.
    ("240", ", lookahead = barmerge.lookahead_off"),
    # Calendar bars and lookahead use the same expression on the supplied bar.
    ("D", ", lookahead = barmerge.lookahead_on, gaps = barmerge.gaps_on"),
])
@pytest.mark.parametrize("payload", [
    # Method syntax selects element zero from the requested array.
    "samples.get(0)",
    # Namespace syntax selects the same receiver and index.
    "array.get(samples, 0)",
    # Keywords bind by slot even when the index is written first.
    "array.get(index = 0, id = samples)",
    # The method's index keyword is the same argument as positional zero.
    "samples.get(index = 0)",
])
def test_fresh_array_uses_requested_inputs(timeframe, flags, payload):
    body = _evaluator(transpile(_script(ARRAY, payload, timeframe, flags)))
    # Both elements are constructed from the supplied bar before checked access.
    assert ("const auto _pf_shared_0_0 = "
            "std::vector<double>{(bar.close - bar.open), (bar.open - bar.close)};") in body
    # Index zero is checked against the requested array, with no chart read.
    assert "}((0)); }((_pf_shared_0_0));" in body
    assert "}((samples))" not in body


def test_scalar_dependencies_and_input_getters_are_recomputed():
    cpp = transpile(_script(
        'gain = input.float(2.0, "Gain")\n'
        'delta = close - open\n'
        'scaled = delta * gain\n'
        'array<float> samples = array.from(scaled, math.abs(delta))\n',
        "samples.get(0)"))
    body = _evaluator(cpp)
    # input.float reads get_input_double; expanding scaled and delta uses the requested bar.
    assert ('std::vector<double>{((bar.close - bar.open) * get_input_double("Gain", 2.0)), '
            'std::abs((bar.close - bar.open))}') in body
    assert "}((samples))" not in body


def test_reused_scalar_dependencies_do_not_exhaust_array_analysis():
    declarations = "v0 = close\n" + "".join(
        f"v{i + 1} = v{i} + v{i}\n" for i in range(10))
    body = _evaluator(transpile(_script(
        declarations + "array<float> samples = array.from(v10, open)\n",
        "samples.get(0)")))
    assert "std::vector<double>{" in body and "bar.close" in body
    assert "}((samples))" not in body


def _made(body: str) -> str:
    """The array the evaluator makes, up to the value of the request."""
    return body.split("const auto _pf_shared_0_0 = ", 1)[1].split(" _req_sec_0 = ", 1)[0]


@pytest.mark.parametrize("read, past", [("time", ""), ("time[1]", r"\[1\]")])
def test_a_variable_called_like_a_bar_field_stays_the_scripts_variable(read, past):
    body = _evaluator(transpile(_script(
        "var float time = na\ntime := high\n"
        f"array<float> samples = array.from({read}, open)\n", "samples.get(0)")))
    # The evaluator's copy of the variable, not the time of the bar.
    assert re.search(rf"\b_sec0_\w*time\w*{past}", _made(body))
    assert "bar.timestamp" not in _made(body)
    assert "}((samples))" not in body


def test_a_history_index_is_evaluated_at_the_getter():
    body = _evaluator(transpile(_script(ARRAY, "samples.get(close[1] > open ? 0 : 1)")))
    assert "std::vector<double>{(bar.close - bar.open), (bar.open - bar.close)}" in body
    assert "}((samples))" not in body


def test_pure_helper_arguments_are_requested_values():
    cpp = transpile(_script(
        'difference(float source) => source - open\n'
        'array<float> samples = array.from(difference(close), difference(high))\n',
        "samples.get(1)"))
    body = _evaluator(cpp)
    # Each helper substitutes its argument and the requested open.
    assert "std::vector<double>{(bar.close - bar.open), (bar.high - bar.open)}" in body
    assert "}((1)); }((_pf_shared_0_0));" in body


def test_repeated_reads_share_one_array_per_evaluation():
    body = _evaluator(transpile(_script(
        ARRAY, "samples.get(0) + array.get(samples, 1)")))
    # One declaration constructs the two elements; both getters borrow it.
    assert body.count("std::vector<double>{") == 1
    assert body.count("}((_pf_shared_0_0))") == 2
    assert "}((samples))" not in body


def test_requests_have_separate_array_values():
    cpp = transpile(PRELUDE + ARRAY
                    + 'x = request.security(syminfo.tickerid, "60", samples.get(0))\n'
                    + 'y = request.security(syminfo.tickerid, "240", samples.get(0))\n'
                    + 'plot(x + y)\n')
    # Each evaluator constructs its own value from its own supplied bar.
    assert "const auto _pf_shared_0_0 = std::vector<double>{" in _evaluator(cpp, 0)
    assert "const auto _pf_shared_1_0 = std::vector<double>{" in _evaluator(cpp, 1)


@pytest.mark.parametrize("payload", [
    # Negative one selects the last of two elements after bounds normalization.
    "samples.get(-1)",
    # Two equals the size, so the existing bounds check must stop the run.
    "samples.get(2)",
    # An na integer index reaches the typed missing value path.
    "samples.get(int(na))",
])
def test_checked_access_and_element_na_are_preserved(payload):
    body = _evaluator(transpile(_script(
        'array<float> samples = array.from(na, close)\n', payload)))
    # Element na remains a typed na and the other element is the requested close.
    assert "std::vector<double>{na<double>(), bar.close}" in body
    # The normal checked getter still handles negative, invalid and na indices.
    assert ("__pf_array_index="
            "__pf_raw_index<0?__pf_raw_index+__pf_array_size:__pf_raw_index;") in body
    # Derived, not measured: requested reads use the same missing value as chart reads.
    assert ("return na<__pf_array_value_type>();" in body) == ("int(na)" in payload)
    assert 'if(std::isinf(__pf_raw_index_value)) _PF_ARRAY_STOP("index_out_of_bounds", "get",' in body
    assert 'if(__pf_array_index<0||__pf_array_index>=__pf_array_size)' in body


def test_a_skipped_getter_keeps_its_bounds_check_in_the_branch():
    body = _evaluator(transpile(_script(
        'take = input.bool(false, "Take")\n' + ARRAY, "take ? samples.get(2) : 0.0")))
    # Index two is invalid only when the true arm is evaluated.
    assert '_req_sec_0 = ((get_input_bool("Take", false)) ? ([&](auto&& __pf_array)' in body
    assert "}((2)); }((_pf_shared_0_0))) : (0.0));" in body


def test_a_getter_under_a_builtin_uses_the_requested_array():
    body = _evaluator(transpile(_script(ARRAY, "nz(samples.get(0), 7.0)")))
    # nz wraps the checked result; it must not capture the chart's receiver.
    assert "std::vector<double>{(bar.close - bar.open), (bar.open - bar.close)}" in body
    assert "auto _nz_v = ([&](auto&& __pf_array)" in body
    assert "}((0)); }((_pf_shared_0_0)));" in body


def test_an_input_index_is_read_before_the_chart_member_is_assigned():
    body = _evaluator(transpile(_script(
        'index = input.int(1, "Index")\n' + ARRAY, "samples.get(int(index))")))
    # The first evaluator can run before on_bar, so the index needs its getter.
    assert "const auto _pf_shared_0_0 = std::vector<double>{" in body
    assert 'get_input_int("Index", 1)' in body
    assert "}((samples))" not in body


def test_unrelated_matrix_keywords_do_not_bind_as_array_arguments():
    body = _evaluator(transpile(_script(
        ARRAY + 'matrix<float> grid = matrix.new<float>(1, 1, close)\n'
        + 'cell = grid.get(row = 0, column = 0)\n', "samples.get(0)")))
    # The matrix read does not escape samples; its two indices belong to matrix.get.
    assert "const auto _pf_shared_0_0 = std::vector<double>{" in body
    assert "}((0)); }((_pf_shared_0_0));" in body


@pytest.mark.parametrize("declarations, payload", [
    # A write changes the object after construction, so its initializer is insufficient.
    (ARRAY + "samples.set(0, high)\n", "samples.get(0)"),
    # Namespace writes have the same alias and lifetime constraints as method writes.
    (ARRAY + "array.set(samples, 0, high)\n", "array.get(samples, 0)"),
    # An alias can carry writes; an initializer alone does not prove the object immutable.
    (ARRAY + "alias = samples\nalias.set(0, high)\n", "samples.get(0)"),
    # A function can hand the array on to one that writes it.
    ('widen(array<float> a) =>\n    a.set(0, high)\n    a.size()\n'
     'count(array<float> b) => widen(b)\n' + ARRAY + "n = count(samples)\n",
     "samples.get(0)"),
    # Such a method can be called on a parameter that has no type.
    ('method widen(array<float> a) =>\n    a.set(0, high)\n    a.size()\n'
     'count(b) => b.widen()\n' + ARRAY + "n = count(samples)\n",
     "samples.get(0)"),
    # A persistent array's first initialization belongs to its existing state machine.
    ('var array<float> samples = array.from(close - open, open - close)\n',
     "samples.get(0)"),
    # Intrabar persistence likewise cannot use a fresh requested-bar constructor.
    ('varip array<float> samples = array.from(close - open, open - close)\n',
     "samples.get(0)"),
    # A reassigned object cannot be rebuilt from its first declaration.
    (ARRAY + "samples := array.from(high, low)\n", "samples.get(0)"),
])
def test_stateful_or_unproven_arrays_keep_the_existing_lowering(declarations, payload):
    body = _evaluator(transpile(_script(declarations, payload)))
    # These shapes never construct a shared requested array.
    assert "_pf_shared_" not in body


@pytest.mark.parametrize("declarations, filled_with", [
    # Every element of a sized array is the requested close.
    ("array<float> samples = array.new_float(2, close)\n", "((2), (bar.close))"),
    # The evaluator's copy of a variable that other lines fill.
    ("var float held = na\nheld := close\n"
     "array<float> samples = array.from(held, open)\n", "_sec0_held"),
    # The indicator of the requested bars.
    ("array<float> samples = array.from(ta.sma(close, 2), open)\n", "{_secval_"),
    # The close of the requested bar before.
    ("array<float> samples = array.from(close[1], open)\n", "{_sec0_hist_close[0], bar.open}"),
    # A number that the request draws itself, once on each requested bar.
    ("array<float> samples = array.from(math.random(), close)\n",
     "_sec0_random_streams[0].draw("),
    # Another line that only reads the array leaves it to its declaration.
    (ARRAY + "n = samples.size()\n", "{(bar.close - bar.open), (bar.open - bar.close)}"),
    # So does one that gives it to a function that only reads it.
    ('count(array<float> a) => array.size(a)\n' + ARRAY + "n = count(samples)\n",
     "{(bar.close - bar.open), (bar.open - bar.close)}"),
])
def test_an_array_only_its_declaration_fills_is_made_on_the_requested_bar(
        declarations, filled_with):
    body = _evaluator(transpile(_script(declarations, "samples.get(0)")))
    assert filled_with in _made(body)
    assert "}((samples))" not in body


@pytest.mark.parametrize("name", list(ROWS))
def test_the_array_holds_the_requested_bars_values(name):
    """The run "closed" works an hour out with its last close. The run "open"
    works it out on each of its four chart bars, and ends it at the same value."""
    declarations, payload, values = ROWS[name]
    output = _closed_and_open_runs(
        _script(declarations, payload, flags=", lookahead = barmerge.lookahead_on"),
        f"{name} in an array on requested bars")
    hours = {"closed": [], "open": []}
    for line in output.splitlines():
        run, timestamp, closed, _close, value = line.split()
        if closed == "1":
            hours[run].append((int(timestamp) // HOUR_MS, float(value)))
    for run in ("closed", "open"):
        assert [hour for hour, _ in hours[run]] == list(range(5)), run
        assert [value for _, value in hours[run]] == pytest.approx(
            list(values), nan_ok=True), run


def test_array_history_needs_a_replayable_requested_source():
    body = _evaluator(transpile(_script(ARRAY, "array.get(samples[1], 0)")))
    assert "std::vector<double>{(bar.close - bar.open), (bar.open - bar.close)}" in body
    scalar = _evaluator(transpile(_script("delta = close - open\n", "delta[1]")))
    for evaluator in (scalar, body):
        slot = "_sec0_expr_hist_0"
        stage = evaluator.index(f"if (is_complete) {{ {slot}_next = _hv; {slot}_set = true; }}")
        read = evaluator.index(f"return (_hidx <= 0) ? _hv : {slot}[_hidx - 1];")
        commit = evaluator.index(f"{slot}.push(")
        assert stage < read < commit
        assert evaluator.count(f"{slot}.push(") == 1
        assert f"{slot}_next" in evaluator[commit:]
        assert "if (is_complete) {" in evaluator[read:commit]
    # A written array cannot be reconstructed from the initializer: the lines
    # that write it run on the requested bars.
    body = _evaluator(transpile(_script(ARRAY + "samples.push(close)\n",
                                        "array.get(samples[1], 0)")))
    assert "_pf_requested_lines_0_();" in body


@pytest.mark.parametrize("payload", [
    "samples.get(0) + (barstate.isnew ? 0 : 1)",
    # The same under a built-in.
    "nz(samples.get(0)) + (barstate.isnew ? 0 : 1)",
])
def test_an_array_beside_a_fact_of_the_chart_stays_on_the_requested_bar(payload):
    body = _evaluator(transpile(_script(ARRAY, payload)))
    # Only the chart knows whether its bar is new. The array does not follow it there.
    assert ("const auto _pf_shared_0_0 = "
            "std::vector<double>{(bar.close - bar.open), (bar.open - bar.close)};") in body
    assert "}((0)); }((_pf_shared_0_0))" in body
    assert "}((samples))" not in body


def test_lower_timeframe_getters_borrow_the_same_requested_array():
    cpp = transpile(PRELUDE + ARRAY
                    + 'x = request.security_lower_tf(syminfo.tickerid, "5", '
                      'float(samples.get(0)))\n'
                    + 'plot(array.size(x))\n')
    body = _evaluator(cpp)
    ordinary = _evaluator(transpile(_script(ARRAY, "float(samples.get(0))", "5")))
    construction = ordinary.split("const auto ", 1)[1].split(";", 1)[0]
    assert construction in body
    assert "}((samples))" not in body


def test_scalar_and_inline_array_requests_keep_the_existing_text():
    cpp = transpile(_script(
        "delta = close - open\n", "delta"))
    # A scalar global has always expanded to this one requested expression.
    assert _evaluator(cpp) == (
        "void _eval_security_0(const Bar& bar, bool is_complete) { "
        "_req_sec_0 = (bar.close - bar.open);")
    body = _evaluator(transpile(_script("", "array.get(array.from(close, open), 0)")))
    # An inline constructor already spells the supplied bar and has no chart binding.
    assert "}((0)); }((std::vector<double>{bar.close, bar.open}));" in body
    assert "_pf_shared_" not in body
