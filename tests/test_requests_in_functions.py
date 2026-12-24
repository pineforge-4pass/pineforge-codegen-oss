"""Every call of a function that holds a request has a request of its own.

What the payload takes from the function is the caller's argument, worked out
on the requested bar as it would be in the function's place, whatever the
argument looks like: ``g(bar_index % 2 + 1)`` below is
``request.security(..., ta.highest(high, bar_index % 2 + 1))``, whose
``bar_index`` counts the requested bars
(``tests/test_codegen_ta_dynamic_length.py``). A name that the function itself
declares has the value there that the lines above the request give it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.callable_history_names import authored_callable_text
from tests._compile import run_emitted_tu

HEAD = '//@version=6\nstrategy("Requests in functions")\n'
NA = float("nan")

# The hours close at 7, 3, 9, 4 and 10; each has one price only.
HOURS = (7.0, 3.0, 9.0, 4.0, 10.0)
HIGHEST = 'g(len) => request.security(syminfo.tickerid, "60", ta.highest(high, len))\n'
# The average of the last len closes, and a hundred times the move over them.
AVERAGE_AND_MOVE = (
    "    [average, moved] = request.security(syminfo.tickerid, {tf}, "
    "[ta.sma(close, len), ta.change(close, len)])\n"
    "    average + 100.0 * moved\n")
# A hundred times the number that a call hands in, kept in an object, and the close.
KEPT_IN_AN_OBJECT = (
    "g(string tf, int n) =>\n    kept = Reading.new(n)\n"
    "    kept.number := kept.number * 100\n"
    "    kept.number + request.security(syminfo.tickerid, tf, close)\n"
    'p = g("60", 1)\nq = g("30", 2)\n')
# A sum that a request works out in lines of its own, and a method that asks for it.
SUMMED = (
    "s = 0.0\nfor v in array.from(close, close[1])\n    s := s + nz(v)\n"
    'method scaled(float factor) => request.security(syminfo.tickerid, "60", s * factor)\n')

# For each row a script and what its variables show at the end of each hour.
ROWS = {
    # The lengths are 1, 2, 1, 2, 1 and 1, 2, 3, 1, 2.
    "a_length_that_moves": (
        HIGHEST + "p = g(bar_index % 2 + 1)\nq = g(bar_index % 3 + 1)\n",
        {"p": (7, 7, 9, 9, 10), "q": (7, 7, 9, 4, 10)}),
    # The lengths 1, 2, 1, 2, 1 again, beside a call that writes its length.
    "a_length_that_moves_beside_a_written_one": (
        HIGHEST + "p = g(bar_index % 2 + 1)\nq = g(1)\n",
        {"p": (7, 7, 9, 9, 10), "q": (7, 3, 9, 4, 10)}),
    # The highest and a hundred times the lowest over the same lengths.
    "a_tuple": (
        'g(len) => request.security(syminfo.tickerid, "60", '
        "[ta.highest(high, len), ta.lowest(low, len)])\n"
        "[a, c] = g(bar_index % 2 + 1)\n[b, d] = g(bar_index % 3 + 1)\n"
        "p = a + 100.0 * c\nq = b + 100.0 * d\n",
        {"p": (707, 307, 909, 409, 1010), "q": (707, 307, 309, 404, 410)}),
    # n + 1 takes 1, 2, 1, 2, 1 and 1, 2, 3, 1, 2 again.
    "through_two_functions": (
        HIGHEST + "h(n) => g(n + 1)\np = h(bar_index % 2)\nq = h(bar_index % 3)\n",
        {"p": (7, 7, 9, 9, 10), "q": (7, 7, 9, 4, 10)}),
    # No average yet, then (7 + 3) / 2, (3 + 9) / 2, (9 + 4) / 2, (4 + 10) / 2;
    # and one less than the close.
    "a_value_of_the_script": (
        "avg = ta.sma(close, 2)\n"
        'g(v) => request.security(syminfo.tickerid, "60", nz(v, -1.0))\n'
        "p = g(avg)\nq = g(close - 1.0)\n",
        {"p": (-1, 5, 6, 6.5, 7), "q": (6, 2, 8, 3, 9)}),
    "a_tuple_of_one_value": (
        'g(v) => request.security(syminfo.tickerid, "60", [v, v * 2])\n[p, q] = g(close)\n',
        {"p": (7, 3, 9, 4, 10), "q": (14, 6, 18, 8, 20)}),
    # The second value is a number because the call hands one in.
    "a_tuple_with_its_argument_in_it": (
        'g(len, v) => request.security(syminfo.tickerid, "60", [ta.highest(high, len), v])\n'
        "[p, q] = g(bar_index % 2 + 1, high + close)\n",
        {"p": (7, 7, 9, 9, 10), "q": (14, 6, 18, 8, 20)}),
    # The closes one hour and two hours before.
    "a_tuple_of_its_arguments_past": (
        'g(v) => request.security(syminfo.tickerid, "60", [v[1], v[2]])\n'
        "[p, q] = g(math.abs(close))\n",
        {"p": (NA, 7, 3, 9, 4), "q": (NA, NA, 7, 3, 9)}),
    # back is 1, 0, 1, 0, 1: the close before, the close, and so on.
    "an_offset_that_a_line_writes": (
        "var int back = 0\nback := 1 - back\n"
        'g(n) => request.security(syminfo.tickerid, "60", close[n])\np = g(back)\n',
        {"p": (NA, 3, 3, 4, 4)}),
    # 9 - 7, 4 - 3 and 10 - 9.
    "a_length_of_a_single_call": (
        'g(n) => request.security(syminfo.tickerid, "60", ta.change(close, n))\np = g(2)\n',
        {"p": (NA, NA, 2, 1, 1)}),
    # Over one hour 3 + 100 * (3 - 7), 9 + 100 * (9 - 3) and so on; over two
    # (3 + 9) / 2 + 100 * (9 - 7), 6.5 + 100 * (4 - 3) and 7 + 100 * (10 - 9).
    "a_tuple_over_written_lengths": (
        "g(len) =>\n" + AVERAGE_AND_MOVE.format(tf='"60"') + "p = g(1)\nq = g(2)\n",
        {"p": (NA, -397, 609, -496, 610), "q": (NA, NA, 206, 106.5, 107)}),
    # The same over two hours. Both halves of an hour close at one price, so the
    # second half shows that price and no move.
    "a_tuple_on_two_timeframes": (
        "g(tf, len) =>\n" + AVERAGE_AND_MOVE.format(tf="tf")
        + 'p = g("60", 2)\nq = g("30", 1)\n',
        {"p": (NA, NA, 206, 106.5, 107), "q": (7, 3, 9, 4, 10)}),
    # The closes, and their averages over two hours as above.
    "a_length_declared_var": (
        'g(len) => request.security(syminfo.tickerid, "60", ta.sma(close, len))\n'
        "var int one = 1\np = g(one)\nq = g(2)\n",
        {"p": (7, 3, 9, 4, 10), "q": (NA, 5, 6, 6.5, 7)}),
    # The same with 0 + 1 and 1 + 1. TradingView's tape ``xa_payload_param``
    # has a length for each call too (``tests/test_security_payload_params.py``).
    "a_length_that_the_function_works_out": (
        "g(n) =>\n    len = n + 1\n"
        '    request.security(syminfo.tickerid, "60", ta.sma(close, len))\n'
        "p = g(0)\nq = g(1)\n",
        {"p": (7, 3, 9, 4, 10), "q": (NA, 5, 6, 6.5, 7)}),
    # An hour before: the average of two closes, twice the close, a number, the
    # close of the hour before that, how far the close is from 5, and the close
    # but at least 5.
    "the_past_of_an_argument": (
        "average() => ta.sma(close, 2)\nvar float twice = 0.0\ntwice := close * 2.0\n"
        "before = close[1]\naway = math.abs(close - 5.0)\n"
        "higher(v) =>\n    kept = v\n    if v < 5.0\n        kept := 5.0\n    kept\n"
        'g(v) => request.security(syminfo.tickerid, "60", v[1])\n'
        "p = g(average())\nq = g(twice)\nr = g(1.5)\ns = g(before)\nt = g(away)\n"
        "u = g(higher(close))\n",
        {"p": (NA, NA, 5, 6, 6.5), "q": (NA, 14, 6, 18, 8), "r": (NA, 1.5, 1.5, 1.5, 1.5),
         "s": (NA, NA, 7, 3, 9), "t": (NA, 2, 2, 4, 1), "u": (NA, 7, 5, 9, 5)}),
    # In two rows one call needs a function for its argument, and what the other one
    # writes stands in a line of the script. Whether the input is "A", by its name and as
    # the call writes it: it was in every hour before, and the first one has none.
    "the_past_of_a_comparison_that_a_call_writes": (
        'mode = input.string("A")\nsame = mode == "A"\n'
        'was(bool v) => request.security(syminfo.tickerid, "60", v[1])\n'
        'a = was(same)\nb = was(mode == "A")\np = a ? 1 : 0\nq = b ? 1 : 0\n',
        {"p": (0, 1, 1, 1, 1), "q": (0, 1, 1, 1, 1)}),
    # The close an hour before, twice that, and 0 where it wasn't above 5.
    "the_past_of_a_product_that_a_call_writes": (
        'g(float v) => request.security(syminfo.tickerid, "60", v[1])\n'
        "p = g(math.abs(close))\nq = g(close * 2.0)\nr = g(close > 5.0 ? close : 0.0)\n",
        {"p": (NA, 7, 3, 9, 4), "q": (NA, 14, 6, 18, 8), "r": (NA, 7, 0, 9, 0)}),
    # A loop works s out: each close and the one before it, 7, 10, 12, 13 and 14. An hour
    # before: twice that and the negative of it, whether it was above 11, whether it was above
    # 5 with the input as it is, and the number with a 0 behind it.
    "the_past_of_what_a_call_works_out": (
        "s = 0.0\nfor v in array.from(close, close[1])\n    s := s + nz(v)\n"
        'mode = input.string("A")\n'
        'g(float v) => request.security(syminfo.tickerid, "60", v[1])\n'
        'was(bool v) => request.security(syminfo.tickerid, "60", v[1] ? 1 : 0)\n'
        'reads(string v) => request.security(syminfo.tickerid, "60", str.tonumber(v[1]))\n'
        "p = g(s * 2.0)\nq = g(-s)\nr = was(s > 11.0)\n"
        't = was(mode == "A" and s > 5.0)\nu = reads(str.tostring(s) + "0")\n',
        {"p": (NA, 14, 20, 24, 26), "q": (NA, -7, -10, -12, -13), "r": (0, 0, 0, 1, 1),
         "t": (0, 1, 1, 1, 1), "u": (NA, 70, 100, 120, 130)}),
    # The same s and twice that, each out of a call, and through a second function.
    "the_past_of_a_call_that_a_call_is_given": (
        "s = 0.0\nfor v in array.from(close, close[1])\n    s := s + nz(v)\n"
        "twice(float v) => v * 2.0\n"
        'g(float v) => request.security(syminfo.tickerid, "60", v[1])\n'
        "through(float v) => g(v + 1.0)\n"
        "p = g(math.abs(s))\nq = g(twice(s))\nr = through(s)\n",
        {"p": (NA, 7, 10, 12, 13), "q": (NA, 14, 20, 24, 26), "r": (NA, 8, 11, 13, 14)}),
    # The first bar opens at 0.
    "the_time_an_hour_before": (
        'g(v) => request.security(syminfo.tickerid, "60", v[1])\np = g(time)\n',
        {"p": (NA, 0, 3_600_000, 7_200_000, 10_800_000)}),
    # Names that the function or a block of the script declares. Twice the
    # close, and one more above 5, is 15, 6, 19, 8 and 21: how far it moves.
    "the_past_of_a_name": (
        "g() =>\n    m = close * 2\n    if close > 5.0\n        m := m + 1\n"
        '    request.security(syminfo.tickerid, "60", m - m[1])\np = g()\n',
        {"p": (NA, -9, 13, -11, 13)}),
    # The first call is given close + 1, the second one twice that.
    "a_name_written_between_two_calls": (
        'g(v) => request.security(syminfo.tickerid, "60", v)\n'
        "h() =>\n    m = close\n    m := m + 1\n    first = g(m)\n    m := m * 2\n"
        "    first + 100 * g(m)\np = h()\n",
        {"p": (1608, 804, 2010, 1005, 2211)}),
    # Twice what the function is given above 5, and that itself below.
    "an_if_that_gives_the_argument": (
        'g(v) => request.security(syminfo.tickerid, "60", v)\n'
        "h(x) =>\n    y = if x > 5.0\n        x * 2\n    else\n        x\n    g(y)\n"
        "p = h(close)\n",
        {"p": (14, 3, 18, 4, 20)}),
    # The past of what an if or a switch gives: all that it reads, and what a line behind it
    # reads, belongs to the hours. The price before is none, 7, 3, 9 and 4, here an hour later.
    "the_past_of_a_number_that_an_if_gives": (
        "g() =>\n    level = if close > 5.0\n        close[1]\n    else\n        high[1]\n"
        '    request.security(syminfo.tickerid, "60", level[1])\np = g()\n',
        {"p": (NA, NA, 7, 3, 9)}),
    # The hours 2 and 4 close higher than the one before.
    "the_past_of_a_bool_that_an_if_gives": (
        "g() =>\n    bool up = if close < 5.0\n        false\n    else\n        close > close[1]\n"
        '    request.security(syminfo.tickerid, "60", up[1] ? 1 : 0)\np = g()\n',
        {"p": (0, 0, 0, 1, 0)}),
    # The close, and in the hours 1 and 3 the one before: 7, 7, 9, 9 and 10, an hour later.
    "the_past_of_a_number_that_a_switch_gives": (
        "g() =>\n    level = switch\n        close > 5.0 => close\n        => close[1]\n"
        '    request.security(syminfo.tickerid, "60", level[1])\np = g()\n',
        {"p": (NA, 7, 7, 9, 9)}),
    # None, none, 9, 3 and 10, an hour later; with the low before, 9 + 9 and 3 + 4.
    "an_if_in_an_arm_and_a_line_behind_it": (
        "g() =>\n    level = if close > 8.0\n        close\n    else\n"
        "        if close > 5.0\n            close[1]\n        else\n            close[2]\n"
        "    before = low[1]\n"
        '    request.security(syminfo.tickerid, "60", level[1] + before)\np = g()\n',
        {"p": (NA, NA, NA, 18, 7)}),
    # The same as an if. The function behind it adds the two lows before: 7, 3 + 7 and so on.
    "a_function_behind_one_that_an_if_fills": (
        "g() =>\n    level = if close > 5.0\n        close\n    else\n        close[1]\n"
        '    request.security(syminfo.tickerid, "60", level[1])\n'
        "h() =>\n    s = 0.0\n    for i = 1 to 2\n        s := s + nz(low[i])\n"
        '    request.security(syminfo.tickerid, "60", s)\np = g()\nq = h()\n',
        {"p": (NA, 7, 7, 9, 9), "q": (0, 7, 10, 12, 13)}),
    # Each call keeps a highest value: of the close, and of 3, 7, 1, 6 and 0.
    "a_var_of_the_function": (
        "g(v) =>\n    var float top = 0.0\n    top := math.max(top, v)\n"
        '    request.security(syminfo.tickerid, "60", top)\n'
        "p = g(close)\nq = g(10.0 - close)\n",
        {"p": (7, 7, 9, 9, 10), "q": (3, 7, 7, 7, 7)}),
    # 2 * close + 1. In a loop TradingView refuses such a variable
    # (tests/test_request_reads_function_locals.py).
    "a_name_of_a_block": (
        "p = 0.0\n"
        "if close > 0.0\n    m = close * 2\n    m := m + 1\n"
        '    p := request.security(syminfo.tickerid, "60", m)\n',
        {"p": (15, 7, 19, 9, 21)}),
    # The line that adds to the sum stands below the requests, so every pass reads the 0 from
    # ahead of the loop (recorded on TradingView, 192 of 192 bars, also for the hour before):
    # twice the close, and twice the one an hour before.
    "a_name_that_a_loop_changes_below_the_request": (
        "total = 0.0\np = 0.0\nq = 0.0\nfor i = 1 to 2\n    m = total + close\n"
        '    p += request.security(syminfo.tickerid, "60", m)\n'
        '    q += request.security(syminfo.tickerid, "60", m[1])\n'
        "    total += close\n",
        {"p": (14, 6, 18, 8, 20), "q": (NA, 14, 6, 18, 8)}),
    "a_name_that_a_loop_of_the_function_changes_below_the_request": (
        "g() =>\n    total = 0.0\n    out = 0.0\n    for i = 1 to 2\n        m = total + close\n"
        '        out += request.security(syminfo.tickerid, "60", m)\n'
        "        total += close\n    out\np = g()\n",
        {"p": (14, 6, 18, 8, 20)}),
    "a_name_of_a_method": (
        "method g(float v) =>\n    m = v * 2\n    m := m + 1\n"
        '    request.security(syminfo.tickerid, "60", m)\np = close.g()\n',
        {"p": (15, 7, 19, 9, 21)}),
    # s is each close and the one before it: 7, 10, 12, 13 and 14. Times the close,
    # and times 3, 7, 1, 6 and 0.
    "a_method_that_two_values_call": (
        SUMMED + "p = close.scaled()\nq = (10.0 - close).scaled()\n",
        {"p": (49, 30, 108, 52, 140), "q": (21, 70, 12, 78, 0)}),
    "a_method_that_a_function_calls_with_two_values": (
        SUMMED + "through(float value) => value.scaled()\n"
        "p = through(close)\nq = through(10.0 - close)\n",
        {"p": (49, 30, 108, 52, 140), "q": (21, 70, 12, 78, 0)}),
    # The close, and its average over two hours as above. A method that no line
    # calls names the function too.
    "beside_a_method_that_no_line_calls": (
        'g(len) => request.security(syminfo.tickerid, "60", ta.sma(close, len))\n'
        "method never(int len) => g(len)\np = g(1)\nq = g(2)\n",
        {"p": (7, 3, 9, 4, 10), "q": (NA, 5, 6, 6.5, 7)}),
    # Only the call of f tells whose method its line means.
    "a_method_of_a_parameter_without_a_type": (
        "type T\n    float zero\n"
        "method pull(T this) =>\n"
        '    this.zero + request.security(syminfo.tickerid, "60", close)\n'
        'method other(float v) => request.security(syminfo.tickerid, "60", v * 2)\n'
        "f(x) => x.pull()\nt = T.new(0.0)\np = f(t)\nq = close.other()\n",
        {"p": (7, 3, 9, 4, 10), "q": (14, 6, 18, 8, 20)}),
    # The list has one close more each hour: ten times its size and that close.
    "a_list_that_the_function_fills": (
        "var array<float> seen = array.new<float>()\n"
        "g(array<float> list) =>\n    list.push(close)\n"
        '    request.security(syminfo.tickerid, "60", list.size() * 10 + list.last())\n'
        "p = g(seen)\n",
        {"p": (17, 23, 39, 44, 60)}),
    # Ten times the close, the number of the hour, and a half above 5.
    "a_tuple_of_a_name": (
        "g() =>\n    m = close\n    m := m * 10\n"
        '    [number, tenfold, up, half] = request.security(syminfo.tickerid, "60", '
        "[bar_index, m, close > 5.0, 0.5])\n"
        "    tenfold + number + (up ? half : 0.0)\np = g()\n",
        {"p": (70.5, 31, 92.5, 43, 104.5)}),
    # Ten times the close, and the number of the hour.
    "an_object_of_a_name": (
        "type Reading\n    int number\n    float tenfold\n"
        "g() =>\n    m = close\n    m := m * 10\n"
        '    got = request.security(syminfo.tickerid, "60", Reading.new(bar_index, m))\n'
        "    got.tenfold + got.number\np = g()\n",
        {"p": (70, 31, 92, 43, 104)}),
    # As above, and the number is one more.
    "an_object_of_two_names": (
        "type Reading\n    int number\n    float tenfold\n"
        "g() =>\n    m = close\n    m := m * 10\n    n = bar_index\n    n := n + 1\n"
        '    got = request.security(syminfo.tickerid, "60", Reading.new(n, m))\n'
        "    got.tenfold + got.number\np = g()\n",
        {"p": (71, 32, 93, 44, 105)}),
    # Each timeframe has a copy of the function, with an object of its own.
    "an_object_that_the_function_keeps": (
        "type Reading\n    int number\n" + KEPT_IN_AN_OBJECT,
        {"p": (107, 103, 109, 104, 110), "q": (207, 203, 209, 204, 210)}),
    # In the rows from here on the script or Pine itself has a variable of the
    # same name. The closes 0, 1, 0, 1, 0 and 0, 1, 2, 3, 4 hours before.
    "an_offset_that_the_script_has_too": (
        "k = input.int(2)\n"
        'g(int k) => request.security(syminfo.tickerid, "60", close[k])\n'
        "p = g(bar_index % 2)\nq = g(bar_index)\n",
        {"p": (7, 7, 9, 9, 10), "q": (7, 7, 7, 7, 7)}),
    # The closes times 1, 2, 1, 2, 1, and the closes and these numbers.
    "a_tuple_that_reads_a_name_the_script_has_too": (
        "k = 3.0\n"
        'g(float k) => request.security(syminfo.tickerid, "60", [close * k, close + k])\n'
        "[p, q] = g(bar_index % 2 + 1)\n",
        {"p": (7, 6, 9, 8, 10), "q": (8, 5, 10, 6, 11)}),
    "through_two_functions_and_the_script_has_the_name_too": (
        "k = 3.0\n"
        'g(float k) => request.security(syminfo.tickerid, "60", close * k)\n'
        "h(float k) => g(k)\np = h(bar_index % 2 + 1)\n",
        {"p": (7, 6, 9, 8, 10)}),
    "a_method_and_the_script_has_the_name_too": (
        "k = 3.0\n"
        "method g(float v, float k) =>\n"
        '    request.security(syminfo.tickerid, "60", v * k)\n'
        "p = close.g(bar_index % 2 + 1)\n",
        {"p": (7, 6, 9, 8, 10)}),
    # The closes and twice 1, 2, 1, 2, 1.
    "a_function_of_the_request_is_given_a_name_the_script_has_too": (
        "k = 3.0\ntwice(float k) => k * 2\n"
        'g(float k) => request.security(syminfo.tickerid, "60", close + twice(k))\n'
        "p = g(bar_index % 2 + 1)\n",
        {"p": (9, 7, 11, 8, 12)}),
    # The highest price over 1, 2, 1, 2, 1 hours.
    "a_length_that_the_script_has_too": (
        "len = input.int(1)\n" + HIGHEST + "p = g(bar_index % 2 + 1)\n",
        {"p": (7, 7, 9, 9, 10)}),
    # The number of the hour from 1 on, and one more than the close.
    "names_of_prices": (
        'g(float high) => request.security(syminfo.tickerid, "60", high)\n'
        "h() =>\n    low = close\n    low := low + 1\n"
        '    request.security(syminfo.tickerid, "60", low)\n'
        "p = g(bar_index + 1.0)\nq = h()\n",
        {"p": (1, 2, 3, 4, 5), "q": (8, 4, 10, 5, 11)}),
    # The closes times 5, 6, 5, 6, 5.
    "a_name_written_again_that_the_script_has_too": (
        "int k = 1\nf() =>\n    int k = 5\n    k := k + bar_index % 2\n"
        '    request.security(syminfo.tickerid, "60", close * k)\np = f()\n',
        {"p": (35, 18, 45, 24, 50)}),
    # The hours close above 5, not, above, not and above. Before the first one no
    # hour did. The chart's own quarter before has the close of the same hour.
    "a_bool_one_hour_back_that_the_script_has_too": (
        "up = close\nwas() =>\n    bool up = close > 5\n    up[1] ? 1 : 0\n"
        'p = request.security(syminfo.tickerid, "60", was())\nq = up[1]\n',
        {"p": (0, 1, 0, 1, 0), "q": (7, 3, 9, 4, 10)}),
    # The same hours.
    "a_bool_one_hour_back_that_goes_through_a_function": (
        "same(v) => v\nwas() =>\n    up = close > 5\n    same(up[1]) ? 1 : 0\n"
        'p = request.security(syminfo.tickerid, "60", was())\n',
        {"p": (0, 1, 0, 1, 0)}),
    # Twice the closes: both calls hand the script's own k in.
    "a_name_that_is_given_the_scripts_own": (
        "k = input.float(2.0)\n"
        'g(float k) => request.security(syminfo.tickerid, "60", close * k)\n'
        "h(float k) => g(k)\np = g(k)\nq = h(k)\n",
        {"p": (14, 6, 18, 8, 20), "q": (14, 6, 18, 8, 20)}),
    # The object of the script keeps its 9.
    "an_object_that_the_function_keeps_and_the_script_has_too": (
        "type Reading\n    int number\nkept = Reading.new(9)\n"
        + KEPT_IN_AN_OBJECT + "r = kept.number\n",
        {"p": (107, 103, 109, 104, 110), "q": (207, 203, 209, 204, 210),
         "r": (9, 9, 9, 9, 9)}),
    # Twice the close where that is above 5. The past of the script's object, the
    # quarter before, has the close of the same hour.
    "an_object_in_a_block_that_the_script_has_too": (
        "type Reading\n    float number\n"
        "twice() =>\n    float out = 0.0\n    if close > 5\n"
        "        Reading kept = Reading.new(close * 2)\n        out := kept.number\n    out\n"
        'kept = Reading.new(close)\np = request.security(syminfo.tickerid, "60", twice())\n'
        "q = na(kept[1]) ? 0.0 : (kept[1]).number\n",
        {"p": (14, 0, 18, 0, 20), "q": (7, 3, 9, 4, 10)}),
    # The script has no other name here. The number of the hour from 1 on, whose
    # change the function works out on the chart as well.
    "an_argument_whose_past_another_line_reads": (
        "g(float v) =>\n    moved = v - v[1]\n"
        '    asked = request.security(syminfo.tickerid, "60", v)\n'
        "    asked + 0.0 * nz(moved)\n"
        "p = g(bar_index + 1.0)\n",
        {"p": (1, 2, 3, 4, 5)}),
    # The close two hours before.
    "an_offset_that_a_line_of_the_function_gives": (
        "g() =>\n    n = 2\n"
        '    request.security(syminfo.tickerid, "60", close[n])\np = g()\n',
        {"p": (NA, NA, 7, 3, 9)}),
}

DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>

struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << @NAMES@ << '\n';
    }
};

int main() {
    std::vector<Bar> bars;
    for (const double price : {@CLOSES@})
        for (int part = 0; part < @PARTS@; ++part)
            bars.push_back(
                {price, price, price, price, 1, 900'000 * std::int64_t(bars.size())});
    std::cout << std::setprecision(17);
    Observer strategy;
    strategy.run(bars.data(), int(bars.size()), "15", "@CHART_TIMEFRAME@");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
}
"""


def _shown(source: str, names, closes, *, parts: int, chart: str,
           head: str = HEAD) -> list[list[float]]:
    """What the script's variables ``names`` hold on each bar of the chart."""
    output = run_emitted_tu(
        transpile(head + source + "".join(f"plot({name})\n" for name in names)),
        DRIVER
        .replace("@NAMES@", " << ' ' << ".join(names))
        .replace("@CLOSES@", ", ".join(map(str, closes)))
        .replace("@PARTS@", str(parts))
        .replace("@CHART_TIMEFRAME@", chart),
        opt="-O0", label="request in a function",
    )
    return [[float(value) for value in line.split()] for line in output.splitlines()]


@pytest.mark.parametrize("name", list(ROWS))
def test_a_call_works_out_its_own_argument_on_the_requested_bar(name):
    source, expected = ROWS[name]
    bars = _shown(source, list(expected), HOURS, parts=4, chart="15")
    # The chart shows an hour's value from the hour's last quarter on.
    shown = dict(zip(expected, map(list, zip(*bars[3::4]))))
    assert shown == {variable: pytest.approx(list(values), nan_ok=True)
                     for variable, values in expected.items()}


# The close one requested bar before, on the twenty quarters of HOURS: a chart
# bar shows the last requested bar that has ended by then.
OF_HOURS = (NA,) * 7 + (7,) * 4 + (3,) * 4 + (9,) * 4 + (4,)
OF_HALVES = (NA,) * 3 + (7,) * 4 + (3,) * 4 + (9,) * 4 + (4,) * 4 + (10,)
OF_QUARTERS = (NA,) + (7,) * 4 + (3,) * 4 + (9,) * 4 + (4,) * 4 + (10,) * 3
# Hours while the close is above 5, half hours below: 7, 3, 9, 4 and 10.
IN_TURN = OF_HOURS[:4] + OF_HALVES[4:8] + OF_HOURS[8:12] + OF_HALVES[12:16] + OF_HOURS[16:]

CHOICE = 'close > 5.0 ? "60" : "30"'
CHOSEN = f"tf = {CHOICE}\n"
BEFORE = "f(v) => request.security(syminfo.tickerid, tf, v[1])\n"
BEFORE_ON = "f(v, t) => request.security(syminfo.tickerid, t, v[1])\n"
CALLED = "p = f(math.abs(close))\n"

# For each row the script's lines, a function that asks for the close one bar
# before, the timeframe of the same request outside of a function, and what both
# show.
TIMEFRAMES = {
    "a_choice_of_two_texts": (CHOSEN, BEFORE + CALLED, "tf", IN_TURN),
    # Only the bar knows this text.
    "a_text_that_the_script_builds": (
        "tf = str.tostring(close > 5.0 ? 60 : 30 + 0 * bar_index)\n",
        BEFORE + CALLED, "tf", IN_TURN),
    "a_name_that_a_line_writes_again": (
        'tf = "60"\nif close < 5.0\n    tf := "30"\n', BEFORE + CALLED, "tf", IN_TURN),
    # The first call asks for hours on every bar, the second one for halves.
    "a_name_written_between_two_calls": (
        'tf = "60"\n',
        BEFORE + 'a = f(math.abs(close))\ntf := "30"\nb = f(math.abs(close))\n'
        "p = close > 5.0 ? a : b\n", CHOICE, IN_TURN),
    "a_name_read_two_functions_down": (
        CHOSEN, BEFORE + "g(w) => f(math.abs(w))\np = g(close)\n", "tf", IN_TURN),
    "a_name_that_a_function_hands_on": (
        CHOSEN, BEFORE_ON + "g(w) => f(math.abs(w), tf)\np = g(close)\n", "tf", IN_TURN),
    "beside_a_name_of_the_function": (
        CHOSEN,
        "f() =>\n    m = close\n    m := math.abs(m)\n"
        "    request.security(syminfo.tickerid, tf, m[1])\np = f()\n", "tf", IN_TURN),
    "handed_over_by_the_script": (
        CHOSEN, BEFORE_ON + "p = f(math.abs(close), tf)\n", "tf", IN_TURN),
    "written_in_the_request": (
        "", BEFORE.replace("tf", CHOICE) + CALLED, CHOICE, IN_TURN),
    "a_constant": ('tf = "60"\n', BEFORE + CALLED, "tf", OF_HOURS),
    "an_input": ('tf = input.timeframe("30")\n', BEFORE + CALLED, "tf", OF_HALVES),
    "the_charts_own": ("tf = timeframe.period\n", BEFORE + CALLED, "tf", OF_QUARTERS),
}


@pytest.mark.parametrize("name", list(TIMEFRAMES))
def test_a_function_asks_for_the_timeframe_that_the_script_has(name):
    script, function, timeframe, expected = TIMEFRAMES[name]
    outside = f"p = request.security(syminfo.tickerid, {timeframe}, math.abs(close)[1])\n"
    for source in (script + function, script + outside):
        bars = _shown(source, ["p"], HOURS, parts=4, chart="15")
        assert [value for value, in bars] == pytest.approx(list(expected), nan_ok=True)


def test_an_array_of_a_lower_timeframe_takes_its_own_calls_length():
    # The quarters of two hours. The averages over two quarters end at
    # (9 + 4) / 2 and (8 + 6) / 2, those over four at 23 / 4 and 26 / 4.
    source = ('g(len) => request.security_lower_tf(syminfo.tickerid, "15", ta.sma(close, len))\n'
              "u = g(2)\nv = g(4)\np = array.last(u)\nq = array.last(v)\n")
    bars = _shown(source, ["p", "q"], (7.0, 3.0, 9.0, 4.0, 10.0, 2.0, 8.0, 6.0),
                  parts=1, chart="60")
    assert bars == [pytest.approx([6.5, 5.75]), pytest.approx([7.0, 6.5])]


# A function that finer bars work out, and what it gives in the last quarter of
# each hour. The quarters close at 7, 3, 9, 4 and at 10, 2, 8, 6.
OF_THE_QUARTERS = {
    # The sum of all closes so far.
    "a_kept_object": (
        "type Held\n    float sum = 0.0\n"
        "worked() =>\n    var Held held = Held.new()\n    held.sum += close\n    held.sum\n",
        (23, 49)),
    # The last two closes: 9 + 4 and 8 + 6.
    "a_kept_map": (
        "worked() =>\n    var seen = map.new<int, float>()\n"
        "    seen.put(bar_index % 2, close)\n    seen.get(0) + nz(seen.get(1))\n",
        (13, 14)),
    "a_kept_matrix": (
        "worked() =>\n    var sheet = matrix.new<float>(1, 2, 0.0)\n"
        "    sheet.set(0, bar_index % 2, close)\n    sheet.get(0, 0) + sheet.get(0, 1)\n",
        (13, 14)),
    "a_kept_list_of_objects": (
        "type Held\n    float sum = 0.0\n"
        "worked() =>\n    var list = array.new<Held>()\n    list.push(Held.new(close))\n"
        "    if list.size() > 2\n        list.shift()\n    list.first().sum + list.last().sum\n",
        (13, 14)),
    # Twice the close before: 9 and 8.
    "the_list_of_the_bar_before": (
        "worked() =>\n    xs = array.from(close, close * 2)\n    earlier = xs[1]\n"
        "    na(earlier) ? 0.0 : earlier.get(1)\n",
        (18, 16)),
    # Three times the close. What a method of a list gives is the function's last line.
    "the_sum_of_a_list": (
        "worked() =>\n    xs = array.from(close, close * 2)\n    xs.sum()\n", (12, 18)),
    # The number of the bar before, which the first bar doesn't have.
    "a_number_that_can_be_missing_in_a_list": (
        "worked() =>\n    xs = array.from(bar_index[1], 5)\n    xs.get(0) * 1.0\n", (2, 6)),
    "a_number_that_can_be_missing_in_a_map": (
        "worked() =>\n    m = map.new<string, int>()\n"
        '    m.put("k", bar_index[1])\n    m.get("k") * 1.0\n', (2, 6)),
    "a_number_that_can_be_missing_in_an_object": (
        "type Seen\n    int at\nworked() =>\n    Seen s = Seen.new(bar_index[1])\n    s.at * 1.0\n",
        (2, 6)),
}


def _finer(function: str, *timeframes: str) -> list[list[float]]:
    """The last element of ``ask`` with each of the two timeframes."""
    source = function + "ask(tf) => request.security_lower_tf(syminfo.tickerid, tf, worked())\n"
    for name, timeframe in zip("uv", timeframes):
        source += f'{name} = ask("{timeframe}")\nlast_{name} = array.last({name})\n'
    return _shown(source, ["last_u", "last_v"], (7.0, 3.0, 9.0, 4.0, 10.0, 2.0, 8.0, 6.0),
                  parts=1, chart="60")


@pytest.mark.parametrize("name", list(OF_THE_QUARTERS))
def test_each_call_gets_what_a_function_gives_on_finer_bars(name):
    # Two calls with one timeframe share a request, which calls the function once.
    function, (first, second) = OF_THE_QUARTERS[name]
    assert _finer(function, "15", "15") == [[first, first], [second, second]]


def test_calls_with_two_finer_timeframes_have_a_state_each():
    # The halves close at 3 and 4, and then at 2 and 6.
    function, (first, second) = OF_THE_QUARTERS["a_kept_object"]
    assert _finer(function, "15", "30") == [[first, 7], [second, 15]]


def test_a_function_gives_back_a_tuple_of_finer_bars():
    # The last quarter's close, its place among all quarters, and twice the close.
    source = ("ask(tf) => request.security_lower_tf("
              "syminfo.tickerid, tf, [close, bar_index, close * 2])\n"
              '[closes, places, doubled] = ask("15")\n'
              "p = array.last(closes)\nq = array.last(places)\nr = array.last(doubled)\n")
    assert _shown(source, ["p", "q", "r"], (7.0, 3.0, 9.0, 4.0, 10.0, 2.0, 8.0, 6.0),
                  parts=1, chart="60") == [[4, 3, 8], [6, 7, 12]]


@pytest.mark.parametrize("declaration, count", [
    # Stable names denote the same length as the literal, even through an alias.
    ("two = 2", 1),
    ("n = 2\ntwo = n", 1),
    # The input can differ from its default, so it needs its own request.
    ('two = input.int(2, "Length")', 2),
])
def test_calls_that_pass_one_length_share_a_request(declaration, count):
    cpp = transpile(HEAD + declaration + "\ng(len) =>\n" + AVERAGE_AND_MOVE.format(tf='"60"')
                    + "plot(g(two) + g(2))\n")
    assert cpp.count("register_security_eval(") == count


def test_a_parameter_that_is_given_the_variable_of_its_name_reads_that_variable():
    # Both names stand for one value, which the request can read itself.
    cpp = transpile(HEAD + "k = input.float(2.0)\n"
                    'g(float k) => request.security(syminfo.tickerid, "60", close * k)\n'
                    "h(float k) => g(k)\nplot(h(k) + g(k))\n")
    assert "_pf_requested_lines_" not in cpp


def test_a_message_names_the_function_that_was_written():
    program = SimpleNamespace(annotations=None)
    assert authored_callable_text(program, "'g__pfreq2' and h__pfctx1") == "'g' and h"
