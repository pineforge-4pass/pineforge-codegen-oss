"""Missing numeric elements and persistent rounding operands."""

from math import nan, sqrt

import pytest

from pineforge_codegen import Analyzer, CodeGen, Lexer, Parser, transpile
from pineforge_codegen.codegen.constant_values import constant_number
from tests.test_array_missing_elements import _observe


_FOUR = (52, 13, 28, 2, 115, 460 / 3)
_NONE = (nan,) * 6
_NAMES = {None: "gap", 2: "two", 6: "six", 14: "fourteen", 30: "thirty"}


@pytest.mark.parametrize("kind", ["int", "float"])
@pytest.mark.parametrize("values,summary,rank", [
    ((None, 2, 6, 14, 30), _FOUR, 25),
    ((2, 6, None, 14, 30), _FOUR, 25),
    ((2, 6, 14, 30, None), _FOUR, 25),
    ((2, None, 6, 14, None, 30), _FOUR, 20),
    ((None, None), _NONE, nan),
    ((), _NONE, nan),
    ((None, 6, None), (6, 6, 0, 6, 0, nan), 0),
    ((6, None, 6), (12, 6, 0, 6, 0, 0), 50),
    ((2, None, 6, 6, None), (14, 14 / 3, 4, 6, 32 / 9, 16 / 3), 50),
    ((2, 6, 14, 30), _FOUR, 100 / 3),
], ids=["first", "middle", "last", "twice", "missing", "empty", "one", "equal",
        "repeated-mode", "complete"])
def test_numeric_array_readings(kind, values, summary, rank):
    def array(prefix):
        if not values:
            return f"array.new<{kind}>(0)"
        args = ["gap" if x is None else prefix + _NAMES[x] for x in values]
        return f"array.from({', '.join(args)})"

    actual = _observe(kind, f"""
values = {array("")}
peers = {array("-")}
float totalValue = array.sum(values)
float meanValue = values.avg()
float spanValue = values.range()
float commonValue = array.mode(values)
float popVar = values.variance()
float sampleVar = array.variance(values, false)
float popDev = array.stdev(values)
float sampleDev = values.stdev(biased=false)
float popCov = array.covariance(values, peers)
float sampleCov = values.covariance(peers, false)
float sixRank = values.percentrank({values.index(6) if 6 in values else 0})
float gapRank = array.percentrank(values, {values.index(None) if None in values else 0})
bool hasGap = values.includes(na)
float firstGap = array.indexof(values, gap)
float lastGap = values.lastindexof(na)
magnitudes = peers.abs()
scores = array.standardize(values)
string joined = values.join("|")
""", """
    std::cout.precision(17);
    show(s.totalValue); show(s.meanValue); show(s.spanValue); show(s.commonValue);
    show(s.popVar); show(s.sampleVar); show(s.popDev); show(s.sampleDev);
    show(s.popCov); show(s.sampleCov); show(s.sixRank); show(s.gapRank);
    std::cout << s.hasGap << ' ';
    show(s.firstGap); show(s.lastGap);
    for (auto x : s.magnitudes) show(x);
    for (auto x : s.scores) show(x);
    std::cout << ':' << s.joined;
""")
    _, mean, _, _, variance, sample = summary
    expected = [*summary, sqrt(variance), sqrt(sample), -variance, -sample,
                rank, nan if None in values or not values else 0, 0, -1, -1]
    expected.extend(nan if x is None else x for x in values)
    expected.extend(1 if variance == 0 else nan if x is None else (x - mean) / sqrt(variance)
                    for x in values)
    # expectation corrected: 2.000000 -> 2.0, because TradingView joins a float with the
    # digits it needs and at least one place (recorded on 2026-12-23).
    joined = "|".join("NaN" if x is None else str(x) if kind == "int" else f"{x}.0"
                      for x in values)
    assert actual.pop() == ":" + joined
    assert [nan if x == "na" else float(x) for x in actual] == pytest.approx(expected, nan_ok=True)


@pytest.mark.parametrize("items", ["na, 2, 6", "2, na, 6", "2, 6, na", "2, int(na), 6"])
def test_array_from_missing_position_keeps_the_integer_type(items):
    # Bare na takes the present ints' type; int(na) already has it.
    # The joins are NaN|2|6, 2|NaN|6, 2|6|NaN and 2|NaN|6.
    source = f'//@version=6\nstrategy("Gaps")\nreadings = array.from({items})\n'
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    ctx = Analyzer(program).analyze()
    assert str(ctx.collection_types["readings"]) == "array<int>"
    cpp = CodeGen(ctx).generate()
    # expectation corrected: a vector of int -> one of double, because an element can be
    # missing (docs/reference/known-codegen-quirks.md, 9).
    assert "std::vector<double> readings;" in cpp
    assert "readings = std::vector<double>{" in cpp
    assert "na<double>()" in cpp


def test_returned_array_keeps_cast_element_types():
    # int(na) is a missing int and int(6) is 6. Returning the array does
    # not promote either element: joining it with "|" gives NaN|6.
    # expectation corrected: vectors of int -> vectors of double, for the same reason.
    cpp = transpile("""//@version=6
strategy("Returned gaps")
gap = int(na)
six = int(6)
makeReadings() => array.from(gap, six)
readings = makeReadings()
plot(readings.size())
""")
    assert "std::vector<double> makeReadings" in cpp
    assert "std::vector<double>{" in cpp
    assert "std::vector<double> readings;" in cpp


def test_float_array_destination_promotes_integer_elements():
    # The declared element type converts 6 to 6.0 and keeps na missing:
    # the float join is NaN|6.0.
    cpp = transpile("""//@version=6
strategy("Float destination")
array<float> readings = array.from(int(na), 6)
plot(readings.size())
""")
    assert "std::vector<double> readings;" in cpp
    assert "readings = std::vector<double>{" in cpp


def test_equal_decimals_with_a_gap_have_no_scores():
    # Recorded on TradingView: the variance of three times 0.1 comes out a little
    # below zero, and it has no root.
    actual = _observe("float", """
values = array.from(gap, 0.1, 0.1, 0.1)
scores = values.standardize()
""", "for (auto x : s.scores) show(x);")
    assert actual == ["na", "na", "na", "na"]


# TradingView's recording: ``math.round(250.12499999, 2)`` gives 250.13 written
# out and where the constant is handed through a function, and 250.12 where the
# number is an input's or a bar's. The rows with a ``var`` are derived: written
# once, it holds the constant.
@pytest.mark.parametrize("prefix,expression", [
    ("var float amount = 250.12499999", "math.round(amount, 2)"),
    ("var places = 2", "math.round(250.12499999, places)"),
    ("var amount = 250.12499999\nvar int places = 2",
     "math.round(precision=places, number=amount)"),
    ("var baseValue = 250.0\namount = baseValue + 0.12499999", "math.round(amount, 2)"),
    ("var amount = 250.12499999\nsnap(float x) => math.round(x, 2)", "snap(amount)"),
])
def test_round_follows_single_assignment_operands(prefix, expression):
    cpp = transpile(f"""//@version=6
strategy("Round")
{prefix}
pf_result = {expression}
plot(pf_result)
""")
    assert "pf_result = 250.13;" in cpp


@pytest.mark.parametrize("prefix,arguments", [
    ("var amount = 250.12499999\namount := 250.12499999", "amount, 2"),
    ("varip float amount = 250.12499999", "amount, 2"),
    ("var amount = input.float(250.12499999)", "amount, 2"),
    ("var amount = close", "amount, 2"),
    ("var places = 2\nplaces := 2", "250.12499999, places"),
    ("varip int places = 2", "250.12499999, places"),
    ("var amount = 250.12499999\nplaces = input.int(2)", "amount, places"),
])
def test_round_needs_both_values_before_the_run(prefix, arguments):
    cpp = transpile(f"""//@version=6
strategy("Round")
{prefix}
pf_result = math.round({arguments})
plot(pf_result)
""")
    assert "pf_result = ::_pf_round_digits(" in cpp


def test_round_proof_does_not_change_other_numeric_reads():
    source = """//@version=6
strategy("Round")
var int places = 2
rounded = math.round(250.12499999, places)
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    gen = CodeGen(Analyzer(program).analyze())
    call = program.body[-1].value
    assert gen._constant_round_literal(call) == "250.13"
    assert constant_number(gen, program, call) is None
