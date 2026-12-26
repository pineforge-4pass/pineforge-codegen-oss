"""Array values recorded on TradingView. Each group shares one program."""

from math import inf, sqrt

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_HEADER = '''//@version=6
strategy("Array values")
top = 100 / (close - close)
gap = float(na)
'''

_DRIVER = r"""
#include <cmath>
#include <iomanip>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{9.0, 9.0, 9.0, 9.0, 1.0, 60000};
    strategy.run(&bar, 1);
    std::cout << std::setprecision(17);
    OBSERVE
}
"""


def _run(body, observe, label):
    return run_emitted_tu(
        transpile(_HEADER + body), _DRIVER.replace("OBSERVE", observe),
        opt="-O0", label=label,
    ).splitlines()


def _numbers(body, expected, label):
    observe = r"""
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    auto row = [](const auto& values) {
        for (double x : values) {
            if (std::isnan(x)) std::cout << "na ";
            else if (std::isinf(x)) std::cout << (x < 0 ? "-inf " : "inf ");
            else std::cout << x << ' ';
        }
        std::cout << '\n';
    };
    """
    observe += "".join(f"row(strategy.{name});\n" for name in expected)
    rows = _run(body, observe, label)
    actual = {
        name: [None if x == "na" else float(x) for x in line.split()]
        for name, line in zip(expected, rows, strict=True)
    }
    assert actual == expected


def test_percentile_places_and_rounding():
    linear = [
        ("ends", "2.0, 6.0, 14.0, 30.0", [0, 3, 5, 12, 12.5, 13, 87.5, 88, 95, 100],
         [2, 2, 2, 2, 2, 2.08, 30, 30, 30, 30]),
        ("singleValue", "7.0", [0, 50, 100], [7, 7, 7]),
        ("twoValues", "1.0, 3.0", [0, 10, 25, 50, 75, 90], [1, 1, 1, 2, 3, 3]),
        ("withGap", "2.0, 6.0, 14.0, gap", [0, 5, 12, 12.5, 37.5, 62.5, 63],
         [2, 2, 2, 2, 6, 14, None]),
        ("infinities", "9.0, top, 7.0, -top", [0, 12.5, 25, 37.5, 50, 62.5, 87.5, 99, 100],
         [-inf, -inf, None, 7, 8, 9, inf, inf, inf]),
        ("mixedGap", "top, 5.0, gap", [0, 16, 20, 50, 60, 100], [5, 5, None, inf, None, None]),
        ("repeated", "top, top, -top, -top, 3.0", [10, 30, 50, 70, 90],
         [-inf, -inf, 3, inf, inf]),
        ("decimals", "0.1, 0.7, 1.1, 2.3, 3.7", [13, 29, 47, 61, 83],
         [0.19, 0.6699999999999999, 1.04, 1.7599999999999998, 3.21]),
        ("overflow", "1e308, -1e308", [50], [1e308]),
    ]
    nearest = [
        ("nearestInf", "9.0, top, 7.0, -top", [0, 12.5, 25, 37.5, 50, 62.5, 87.5, 99, 100],
         [-inf, -inf, -inf, 7, 7, 9, inf, inf, inf]),
        ("nearestGap", "top, 5.0, gap", [0, 16, 20, 50, 60, 100], [5, 5, 5, inf, inf, None]),
    ]
    for n, places, values in [(14, [50], [7]), (25, [28, 56], [7, 14]),
                              (28, [25, 50, 75], [7, 14, 21])]:
        prefix = "".join(f"{i}.0, " for i in range(1, n))
        nearest.append((f"rank{n}", prefix + f"{n}.0", places, values))
        nearest.append((f"gapRank{n}", prefix + "gap", places, values))

    body = ""
    expected = {}
    for method, rows in [("linear_interpolation", linear), ("nearest_rank", nearest)]:
        for name, items, places, values in rows:
            percentages = ", ".join(str(float(p)) for p in places)
            body += f"""
{name}Data = array.from({items})
{name}Places = array.from({percentages})
{name} = array.new<float>()
for p in {name}Places
    {name}.push({name}Data.percentile_{method}(p))
"""
            expected[name] = values

    body += """
int multiplyFirst = 0
int divideFirst = 0
for n = 2 to 60
    sample = array.new<float>()
    for j = 1 to n - 1
        sample.push(float(j))
    sample.push(gap)
    for i = 1 to n - 1
        if not na(sample.percentile_linear_interpolation(100.0 * (i - 0.5) / n))
            multiplyFirst += 1
        if not na(sample.percentile_linear_interpolation(100.0 / n * (i - 0.5)))
            divideFirst += 1
counts = array.from(multiplyFirst, divideFirst)
"""
    # TradingView returns a number only at the exact places before the gap.
    expected["counts"] = [1770, 1328]
    _numbers(body, expected, "array percentiles")


def test_sort_indices_and_binary_searches():
    body = ""
    expected = {}
    for name, items, ascending in [
        ("floats", "3.0, 1.0, 3.0, 2.0, 1.0, 3.0", [1, 4, 3, 0, 2, 5]),
        ("ints", "3, 1, 3, 2, 1, 3", [1, 4, 3, 0, 2, 5]),
        ("words", '"b", "a", "b", "c", "a"', [1, 4, 0, 2, 3]),
        ("gaps", "gap, 1.0, gap, 1.0", [1, 3, 0, 2]),
    ]:
        body += f"""
{name} = array.from({items})
{name}Up = {name}.sort_indices()
{name}Down = array.sort_indices({name}, order.descending)
"""
        expected[name + "Up"] = ascending
        expected[name + "Down"] = ascending[::-1]

    # Each triple is the search result, the leftmost and the rightmost.
    for name, items, needles, triples in [
        ("emptyHits", "", "2.0", [(-1, 0, 0)]),
        ("duplicates", "1.0, 2.0, 2.0, 2.0, 3.0", "0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, gap",
         [(-1, 0, 0), (0, 0, 0), (-1, 0, 1), (2, 1, 3), (-1, 3, 4), (4, 4, 4),
          (-1, 4, 5), (-1, 4, 5)]),
        ("allEqual", "2, 2, 2, 2", "1, 2, 3", [(-1, 0, 0), (1, 0, 3), (-1, 3, 4)]),
        ("longRun", "1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0", "1.0, 1.5, 2.0",
         [(3, 0, 5), (-1, 5, 6), (6, 6, 7)]),
        ("singleton", "5", "4, 5, 6", [(-1, 0, 0), (0, 0, 0), (-1, 0, 1)]),
        ("wholeHits", "1, 2, 2, 3", "2, 0, 5", [(1, 1, 2), (-1, 0, 0), (-1, 3, 4)]),
        ("unsorted", "5, 1, 4, 2, 3", "0, 1, 2, 3, 4, 5, 6",
         [(-1, 0, 0)] * 4 + [(2, 2, 2), (-1, 4, 5), (-1, 4, 5)]),
        ("scattered", "3, 1, 2, 3, 1, 2, 1", "0, 1, 2, 3, 4",
         [(-1, 0, 0), (1, 1, 1), (2, 2, 2), (3, 3, 3), (-1, 6, 7)]),
        ("earlyGap", "1.0, gap, 3.0, 4.0", "0.0, 1.0, 2.0, 3.0, 4.0, 5.0, gap",
         [(-1, 0, 0), (0, 0, 0)] + [(-1, 0, 1)] * 4 + [(1, 1, 0)]),
        ("wholeGap", "1, int(na), 3, 4", "int(na)", [(1, 1, 0)]),
        ("lastInf", "1.0, 2.0, 3.0, top", "top, 2.0, 2.5, 9.0, -top",
         [(3, 3, 3), (1, 1, 1), (-1, 1, 2), (-1, 2, 3), (-1, 0, 0)]),
        ("lastGap", "-top, 1.0, 2.0, top, gap", "2.0, top, -top, gap, 5.0",
         [(2, 2, 2), (3, 3, 3), (0, 0, 0), (4, 4, 3), (-1, 2, 3)]),
    ]:
        data = f"array.from({items})" if items else "array.new<float>()"
        body += f"""
{name}Data = {data}
{name}Needles = array.from({needles})
{name} = array.new<int>()
for x in {name}Needles
    {name}.push({name}Data.binary_search(x))
    {name}.push({name}Data.binary_search_leftmost(x))
    {name}.push({name}Data.binary_search_rightmost(x))
"""
        expected[name] = [index for triple in triples for index in triple]
    _numbers(body, expected, "array order and searches")


def test_ranks_medians_and_standardized_values():
    body = """
ordered = array.new<float>()
for i = 1 to 26
    ordered.push(float(i))
percent = array.from(ordered.percentrank(7))
floats = array.from(4.0, 3.0, gap, 2.0, 6.0, 1.0)
ints = array.from(4, 3, int(na), 2, 6, 1)
lows = array.new<float>()
highs = array.new<float>()
intLows = array.new<int>()
intHighs = array.new<int>()
for rank = 0 to 5
    lows.push(floats.min(rank))
    highs.push(array.max(floats, rank))
    intLows.push(array.min(ints, rank))
    intHighs.push(ints.max(rank))
onePresent = array.from(gap, gap, 5.0)
oneLow = array.from(onePresent.min(0), onePresent.min(1), onePresent.min(2))
oneHigh = array.from(onePresent.max(0), onePresent.max(1), onePresent.max(2))
finite = array.from(4.0, 3.0, 7.0)
missingRank = array.from(finite.min(int(na)), finite.max(int(na)))
blank = array.new<float>()
absent = array.from(gap, gap)
noRank = array.from(blank.min(0), blank.max(-1), absent.min(-1), absent.max(2))
both = array.from(top, 7.0, -top)
extremes = array.from(both.min(0), both.max(0), both.min(), both.max())
wholeTop = int(top)
whole = array.from(wholeTop, 7, -wholeTop, wholeTop, wholeTop)
int leastWhole = whole.min(0)
int greatestWhole = whole.max(0)
int middleWhole = whole.median()
wholeResults = array.from(leastWhole, greatestWhole, middleWhole)
firstGroup = array.from(top, 7.0, 7.0, 9.0)
secondGroup = array.from(top, top, 7.0, 9.0)
thirdGroup = array.from(top, -top, 5.0, gap)
fourthGroup = array.from(top, -top, top, -top)
fifthGroup = array.from(gap, top, gap, gap)
sixthGroup = array.from(3.0, 5.0, top, 4.0)
medians = array.from(firstGroup.median(), secondGroup.median(), thirdGroup.median(), fourthGroup.median(), fifthGroup.median(), sixthGroup.median())
negative = array.from(9.0, 7.0, -top, 7.0)
negativeScores = negative.standardize()
positiveScores = secondGroup.standardize()
flatScores = thirdGroup.standardize()
noScores = fourthGroup.standardize()
"""
    # The finite scores use just 9, 7 and 7: 1.4142135624 and -0.7071067812
    # on TradingView. Keep the full precision of those operands here: their
    # sum is 23 and the sum of their squares 179.
    a, b = 9 - 23 / 3, 7 - 23 / 3
    deviation = sqrt(179 / 3 - 23 / 3 * (23 / 3))
    _numbers(body, {
        "percent": [28],
        "lows": [1, 2, 3, 4, 6, 6], "highs": [6, 4, 3, 2, 1, 1],
        "intLows": [1, 2, 3, 4, 6, 6], "intHighs": [6, 4, 3, 2, 1, 1],
        "oneLow": [5, 5, 5], "oneHigh": [5, 5, 5],
        "missingRank": [3, 7], "noRank": [None] * 4,
        "extremes": [-inf, inf, 7, 7], "wholeResults": [-inf, inf, inf],
        "medians": [8, inf, 5, None, inf, 4.5],
        "negativeScores": [a / deviation, b / deviation, -inf, b / deviation],
        "positiveScores": [inf, inf, -1, 1],
        "flatScores": [1] * 4, "noScores": [None] * 4,
    }, "array ranks and infinite elements")


@pytest.mark.parametrize("method, rank, index", [
    ("min", "3", 3), ("max", "-1", -1), ("min", "int(top)", 2147483647),
])
def test_rank_outside_the_array_stops_the_run(method, rank, index):
    body = f"""
values = array.from(4.0, gap)
nextRank() =>
    values.push(7.0)
    {rank}
result = values.{method}(nth = nextRank())
"""
    # The rank argument adds one element before TradingView checks the size.
    actual = _run(body, "std::cout << strategy.last_error();", f"array.{method} rank")
    assert actual == [
        f"In 'array.{method}()' function. Index {index} is out of bounds, array size is 3."
    ]


@pytest.mark.parametrize("method, percentage, value", [
    ("nearest_rank", "-1", "-1"), ("linear_interpolation", "101", "101"),
    ("linear_interpolation", "top", "null"),
])
def test_percentage_outside_0_to_100_stops_the_run(method, percentage, value):
    body = f"""
values = array.from(2.0, 6.0, 14.0, 30.0)
result = values.percentile_{method}({percentage})
"""
    actual = _run(body, "std::cout << strategy.last_error();", f"percentage {percentage}")
    assert actual == [
        f"Error on bar 0: Invalid value of the 'percentage' argument ({value}) in the "
        f"'array.percentile_{method}' function. It must be in the range [0..100]."
    ]


def test_missing_percentage_does_not_stop_the_run():
    body = """
missingWhole = int(na)
complete = array.from(14.0, 2.0, 30.0, 6.0)
partial = array.from(14.0, gap, 30.0, 6.0)
blank = array.new<float>()
nearest = array.from(complete.percentile_nearest_rank(gap), partial.percentile_nearest_rank(gap), blank.percentile_nearest_rank(gap), blank.percentile_nearest_rank(50))
linear = array.from(complete.percentile_linear_interpolation(gap), partial.percentile_linear_interpolation(gap), blank.percentile_linear_interpolation(gap), blank.percentile_linear_interpolation(50))
wholeGap = array.from(complete.percentile_nearest_rank(missingWhole), complete.percentile_linear_interpolation(missingWhole))
"""
    # Recorded on TradingView. A missing whole number is missing like any other.
    _numbers(body, {
        "nearest": [2, 6, None, None], "linear": [None] * 4, "wholeGap": [2, None],
    }, "missing percentage")


def _texts(body, expected, label):
    observe = "std::cout << strategy.last_error();\n" + "".join(
        f"std::cout << strategy.{name} << '\\n';\n" for name in expected)
    assert dict(zip(expected, _run(body, observe, label), strict=True)) == expected


# A window in a script gives all of its arrays another C++ type.
@pytest.mark.parametrize("beside", [
    pytest.param("one = array.from(true)\npart = one.slice(0, 0)\n", id="beside-a-window"),
    pytest.param("part = array.new<bool>()\n", id="without-a-window"),
])
def test_an_array_without_elements(beside):
    body = beside + """
show(array<int> a) =>
    string digits = ""
    for v in a
        digits += str.tostring(v)
    digits == "" ? "-" : digits
none = array.new<int>()
copied = str.tostring(none.copy().size())
full = array.from(1, 2)
behind = show(full.concat(none))
begun = array.new<int>()
before = show(begun.concat(array.from(1, 2)))
joined = str.tostring(str.length(none.join(",")))
grown = array.new<int>()
grown.insert(0, 9)
inserted = show(grown)
none.reverse()
none.sort()
ordered = str.tostring(none.size())
searched = str.tostring(none.includes(1)) + " " + str.tostring(none.indexof(1))
places = str.tostring(none.sort_indices().size())
numbers = str.tostring(none.sum()) + " " + str.tostring(none.avg()) + " " + str.tostring(none.min()) + " " + str.tostring(none.max())
flags = array.new<bool>()
answers = str.tostring(flags.every()) + " " + str.tostring(flags.some())
ofPart = str.tostring(part.every()) + " " + str.tostring(part.some())
allHold = str.tostring(array.every(array.from(true, true)))
"""
    # Recorded on TradingView, up to ``answers``. The window has no elements either.
    _texts(body, {
        "copied": "0", "behind": "12", "before": "12", "joined": "0", "inserted": "9",
        "ordered": "0", "searched": "false -1", "places": "0", "numbers": "NaN NaN NaN NaN",
        "answers": "false false", "ofPart": "false false", "allHold": "true",
    }, "an array without elements")


def test_sums_and_spreads_of_numbers_close_together():
    body = """
pico(float x) => na(x) ? "na" : str.tostring(x * 1e12, "0.######")
tiny(float x) => na(x) ? "na" : str.tostring(x * 1e20, "0.####")
totals(array<float> a) => pico(a.sum()) + "/" + pico(a.avg()) + " "
scores(array<float> a) =>
    string text = ""
    for x in a.standardize()
        text += (na(x) ? "na" : str.tostring(x, "0.######")) + ","
    text
spread(array<float> a) => tiny(a.variance()) + " " + tiny(a.variance(false)) + " " + pico(a.stdev()) + " " + pico(a.stdev(false)) + " " + tiny(a.covariance(a)) + " " + scores(a)
nearZero = totals(array.from(1.0, -1 + 2e-10)) + totals(array.from(1.0, -1 + 9e-11)) + totals(array.from(0.1, 0.2, -0.3)) + totals(array.from(5e-11, 5e-11, 5e-11, 5e-11))
onTheWay = totals(array.from(1.0, -1 + 7e-11, 1.0, -1 + 7e-11)) + totals(array.from(5e-11, 3.0)) + totals(array.from(-5e-11, -5e-11))
edges = pico(array.sum(array.from(1e-10))) + " " + pico(array.sum(array.from(1.0001e-10)))
products = pico(array.covariance(array.from(1.0, -1.0, 2.0, -2.0), array.from(1.0, 1 - 5e-11, 0.0, -2 + 5e-11)) - 1)
belowZero = spread(array.from(0.1, 0.1, 0.1))
withInfinity = spread(array.from(top, 0.1, 0.1, 0.1))
aboveZero = spread(array.from(1.1, 1.1, 1.1, 1.1, 1.1, 1.1))
furtherAbove = spread(array.from(250.12, 250.12, 250.12, 250.12, 250.12))
exactlyZero = spread(array.from(1000.1, 1000.1, 1000.1, 1000.1))
millionths = spread(array.from(1e-6, 2e-6, 3e-6))
tenThousandths = spread(array.from(1e-4, 2e-4, 3e-4))
oneApart = spread(array.from(1000.1, 1000.1, 1000.1 + 1e-9))
single = spread(array.from(4.0))
"""
    # The totals and means are in units of 1e-12. A spread shows the variance and
    # the sample variance in units of 1e-20, both deviations in units of 1e-12,
    # the covariance with itself in units of 1e-20, and the scores.
    _texts(body, {
        "nearZero": "200.000017/100.000008 0/45.000004 0/0.000019 0/50 ",
        "onTheWay": "0/35.000003 3000000000000/1500000000025 0/-50 ",
        "edges": "0 100.01", "products": "-25.000002",
        "belowZero": "-173.4723 -173.4723 na na 0 na,na,na,",
        "withInfinity": "-173.4723 -173.4723 na na 0 na,na,na,na,",
        "aboveZero": "44408.921 44408.921 21073.424255 21073.424255 0 0,0,0,0,0,0,",
        "furtherAbove": "1455191522.8367 1455191522.8367 3814697.265625 3814697.265625 0 0,0,0,0,0,",
        "exactlyZero": "0 0 0 0 0 1,1,1,1,",
        "millionths": "66666666.6667 100000000 816496.580928 1000000 0 -1.224745,0,1.224745,",
        "tenThousandths": "666666666666.666 999999999999.9984 81649658.092773 100000000 666666666666.6664 -1.224745,0,1.224745,",
        "oneApart": "0 0 0 0 0 1,1,1,",
        "single": "0 na 0 na 0 1,",
    }, "numbers close together")


def test_variances_and_scores_to_the_last_bit():
    body = """
numbers(int q) =>
    made = array.new<float>()
    for i = 0 to q % 7 + 1
        made.push(((q * 37 + i * 101 + q * i * 23) % 211 - 105) / 7.0)
    made
same(float left, float right) => (left - right) * 1e20 == 0
int variances = 0
int samples = 0
int scored = 0
int totals = 0
for q = 1 to 200
    values = numbers(q)
    float n = values.size()
    float x = 0.0
    float xx = 0.0
    for value in values
        x += value
        xx += value * value
    float mean = x / n
    float plain = xx / n - mean * mean
    variances += same(values.variance(), plain) ? 1 : 0
    samples += same(values.variance(false), xx / (n - 1) - x / n * (x / (n - 1))) ? 1 : 0
    totals += same(values.sum(), x) ? 1 : 0
    marks = values.standardize()
    bool good = true
    for [i, value] in values
        good := good and same(marks.get(i), (value - mean) / math.sqrt(plain))
    scored += good ? 1 : 0
counts = array.from(variances, samples, scored, totals)
"""
    # Recorded on TradingView. Two of the 200 totals pass zero on the way, but the
    # mean of the scores is that of the plain total. The list that is not counted
    # there, q = 69, has eight times -12: the quotient above is 0 / 0.
    _numbers(body, {"counts": [200, 200, 199, 198]}, "variances to the last bit")


def test_searches_among_numbers_close_together():
    body = """
find(float d) =>
    a = array.from(5.0, 0.3 + d, 7.0)
    str.tostring(a.indexof(0.3)) + "/" + str.tostring(a.lastindexof(0.3)) + "/" + (a.includes(0.3) ? "yes" : "no") + " "
exact(float d) =>
    a = array.from(0.1, 0.3 + d, 7.0)
    b = array.from(0.3 + d, 0.3, 5.0)
    c = array.from(0.3, 0.3 + d, 0.3 - d, 0.1, 0.1)
    e = array.from(0.3 + d, 0.3, 0.2)
    string text = str.tostring(a.binary_search(0.3)) + "/" + str.tostring(a.binary_search_leftmost(0.3)) + "/" + str.tostring(a.binary_search_rightmost(0.3))
    text += " " + str.tostring(b.percentrank(1)) + " " + str.tostring(c.mode()) + " "
    for place in e.sort_indices()
        text += str.tostring(place) + ","
    text
equal = find(0.0) + find(1e-12) + find(9e-11)
apart = find(1.1e-10) + find(1e-9) + find(1e-8)
atTheEdge = array.from(1e-10)
behindIt = array.from(1.0001e-10)
edges = str.tostring(atTheEdge.indexof(0.0)) + " " + str.tostring(behindIt.indexof(0.0))
same = exact(0.0)
other = exact(1e-12)
"""
    # Only these three searches take floats at most 1e-10 apart for equal.
    _texts(body, {
        "equal": "1/1/yes 1/1/yes 1/1/yes ", "apart": "-1/-1/no -1/-1/no -1/-1/no ",
        "edges": "0 -1",
        "same": "1/1/1 50 0.3 2,0,1,", "other": "-1/0/1 0 0.1 2,1,0,",
    }, "searches among numbers close together")
