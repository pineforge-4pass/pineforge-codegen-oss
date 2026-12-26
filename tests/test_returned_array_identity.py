"""An array that a call gives back is handed on as itself.

A Pine array is a reference. ``addTwo(getHeld(held2))`` pushes to ``held2`` on
TradingView; ``tests/test_e2e_tail_f_tapes.py`` replays a recording of it. The
rows here read the array after three bars, for every way in which a function
can give one back.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_request_inside_request import HEADER as REQUESTS, OTHERS_DRIVER, TAPE
from tests.test_requested_loop_state import _request_run


HEADER = '''//@version=6
strategy("returned arrays")
add(array<int> a) => a.push(4)
pass(array<int> a) => a
'''
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743466500000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743467400000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743468300000LL},
    };
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''


def _observe(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O2", label="returned arrays",
    ).strip()


# Each array starts with one element and gets one more on each of three bars:
# 1 + 3 = 4. A push that went to a copy would leave 1.
@pytest.mark.parametrize("body", [
    pytest.param('''var owner = array.from(2)
add(pass(owner))
observed = owner.size()
''', id="its argument"),
    pytest.param('''var owner = array.from(2)
mine() => owner
add(mine())
observed = owner.size()
''', id="a variable of the script"),
    pytest.param('''type Bag
    array<int> items
method content(Bag this) => this.items
var bag = Bag.new(array.from(2))
add(bag.content())
observed = bag.items.size()
''', id="a field, through a method"),
    pytest.param('''twice(array<int> a) => pass(a)
var owner = array.from(2)
add(twice(owner))
observed = owner.size()
''', id="the result of another function"),
    pytest.param('''second(array<int> a) =>
    b = a
    b
var owner = array.from(2)
add(second(owner))
observed = owner.size()
''', id="a second name of its argument"),
    pytest.param('''grow(a) =>
    array.push(a, 4)
    a.size()
var owner = array.from(2)
var prices = array.from(1.5)
grow(prices)
grow(pass(owner))
observed = owner.size()
''', id="its argument, to a parameter without a type"),
])
def test_what_a_function_gives_back_is_the_array_itself(body):
    assert _observe(body) == "4"


def test_an_array_whose_past_is_read_is_handed_on():
    # On the third bar ``owner`` has 1 + 3 = 4 elements. A bar before it had
    # one less: 4 * 10 + 3 = 43.
    assert _observe('''var owner = array.from(2)
add(pass(owner))
before = owner[1]
observed = na(before) ? owner.size() : owner.size() * 10 + before.size()
''') == "43"


def test_a_requested_function_hands_on_the_array_it_was_given():
    # A new array of one element on every hour, and one push: 1 + 1 = 2.
    output = _request_run(HEADER + '''grow(array<int> a) =>
    a.push(4)
    a.size()
row = request.security(syminfo.tickerid, "60", grow(pass(array.from(2))))
plot(row)
''', "closed", "a returned array in a request")
    hours = [line.split() for line in output.splitlines()]
    assert [float(value) for _run, _time, closed, _close, value in hours
            if closed == "1"] == [2.0] * 5


def test_a_function_gives_back_a_held_or_a_new_array():
    # ``owner`` is given back on the first and the third bar: 1 + 2 = 3. On the
    # second bar the push goes to the function's own array.
    assert _observe('''pick(array<int> a, int n) =>
    if n % 2 == 0
        a
    else
        b = array.from(7, 8)
        b
var owner = array.from(2)
add(pick(owner, bar_index))
observed = owner.size()
''') == "3"


def test_a_selection_hands_on_the_array_it_picks():
    # The first call picks ``held`` on every bar: 1 + 3 = 4. The second one
    # always picks the new array, so its pushes do not count.
    assert _observe('''var held = array.from(2)
add(close > 0 ? held : array.new_int())
add(close < 0 ? held : array.new_int())
observed = held.size()
''') == "4"


def test_a_selection_hands_on_the_array_beside_na():
    # One element and one push on each of three bars: 1 + 3 = 4.
    assert _observe('''var held = array.from(2)
add(close > 0 ? held : na)
observed = held.size()
''') == "4"


def test_a_time_pushed_through_a_returned_array_stays_whole():
    # A time in milliseconds needs 64 bits. All three bars' times are there.
    assert _observe('''stamp(array<int> a) => a.push(time)
var owner = array.new_int()
stamp(pass(owner))
observed = owner.last() == time ? owner.size() : 0
''') == "3"


def test_a_returned_array_beside_a_slice():
    # The window keeps its one element while its array grows to 1 + 3 = 4.
    assert _observe('''var owner = array.from(2)
part = owner.slice(0, 1)
add(pass(owner))
observed = owner.size() * 10 + part.size()
''') == "41"


@pytest.mark.parametrize("receiver", ["price", "array"])
def test_a_method_called_like_a_constructor_gives_back_its_array(receiver):
    # ``new_float`` is the script's own method, also where the parameter it is
    # called on has the name ``array``: one element and two pushes.
    assert _observe('''saved = array.from(close)
method new_float(float self) =>
    saved.push(self)
    saved
touch(array<float> xs) => xs.push(open)
''' + f"readIt(float {receiver}) => touch({receiver}.new_float())\n" + '''readIt(close)
observed = saved.size()
''') == "3"


JOINED = '''counted(array<int> a) => a.size()
grown(array<int> a) =>
    a.push(4)
    a.size()
two() => array.new<int>(2, 7)
var owner = array.from(1, 2, 3)
'''


# Two elements and the three of ``owner``. The third row has two more.
@pytest.mark.parametrize("joined, size", [
    pytest.param("two().concat(owner)", 5, id="behind the array of a function"),
    pytest.param("array.concat(array.from(7, 8), owner)", 5, id="behind a new array"),
    pytest.param("two().concat(owner).concat(two())", 7, id="behind a joined array"),
    pytest.param("close > 0 ? two().concat(owner) : owner", 5, id="in a selection"),
])
def test_a_function_is_given_a_joined_array_without_a_name(joined, size):
    assert _observe(f"{JOINED}observed = counted({joined}) * 10 + owner.size()\n") == str(
        size * 10 + 3)


def test_a_change_of_a_joined_array_without_a_name_reaches_no_other():
    # 2 + 3 elements and one push. ``owner`` keeps its three.
    assert _observe(
        JOINED + "observed = grown(two().concat(owner)) * 10 + owner.size()\n") == "63"


OTHER = 'request.security_lower_tf("PF:A", "15", close)'


# The chart's k-th bar closes at k, that of PF:A at 100 + k and that of PF:B at 500 + k.
@pytest.mark.parametrize("given, first, last, step", [
    pytest.param(OTHER, 101, 112, 1, id="of another symbol"),
    pytest.param('request.security("PF:A", "15", array.from(close, close))', 202, 224, 2,
                 id="that a request makes"),
    # Only the run knows this timeframe.
    pytest.param("request.security_lower_tf(syminfo.tickerid, "
                 "str.tostring(15 * math.ceil(close / 100)), close)", 1, 12, 1,
                 id="of a timeframe that the run finds"),
    pytest.param(f"{OTHER}.concat(array.from(1000.0))", 1101, 1112, 1, id="joined with another"),
    pytest.param(f'close > 0 ? {OTHER} : request.security_lower_tf("PF:B", "15", close)',
                 101, 112, 1, id="in a selection of two"),
])
def test_a_function_is_given_the_array_of_a_request(given, first, last, step):
    cpp = transpile(f"{REQUESTS}total(array<float> xs) => xs.sum()\nv = total({given})\n{TAPE}")
    shown = run_emitted_tu(cpp, OTHERS_DRIVER, opt="-O0", label="the array of a request")
    assert shown.split() == [str(value) for value in range(first, last + 1, step)]


def test_a_method_is_given_the_array_of_a_request_beside_its_receiver():
    # k and 100 + k.
    cpp = transpile(f"{REQUESTS}method plus(float v, array<float> xs) => v + xs.sum()\n"
                    f"v = close.plus({OTHER})\n{TAPE}")
    shown = run_emitted_tu(cpp, OTHERS_DRIVER, opt="-O0", label="the array of a request")
    assert shown.split() == [str(value) for value in range(102, 125, 2)]
