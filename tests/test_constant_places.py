"""The numbers a script is written with, as TradingView's running script has them.

TradingView works out constants before the script runs, with all their digits, and
hands the result over with 16 places. Every text here was recorded on TradingView
(2026-12-23) from made-up numbers, printed with room for forty places.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_text_end import REPEAT_WORDS, WORDS


DECLARATIONS = """//@version=6
strategy("constants")
type box7
    float x = 0.14285714285714285
float zero = close - close
float one = 1.0 + zero
p(float x) => str.tostring(x, "#.########################################")

const float cb = 1.0 / 7.0
float vb = 1.0 / 7.0
float vc = vb
var float wb = 1.0 / 7.0
varip float pb = 1.0 / 7.0
float seven = 7.0
int iseven = 7
bool sure = true
float r2 = 0.0
r2 := 1.0 / 7.0
float g1 = 1.0 / 7.0
g1 := g1 * 7.0
float g2 = 0.0
g2 += 1.0 / 7.0
float g4 = 0.0
if true
    g4 := 1.0 / 7.0
float g9 = 0.0
if sure
    g9 := 1.0 / 7.0
else
    g9 := 2.0 / 7.0
float block = 0.0
if close > 0
    float y = 1.0 / 7.0
    block := y * 7.0
pair() => [1.0 / 7.0, 2.0]
[t1, t2] = pair()

float ifrac = input.float(1.0 / 7.0, "f")
int len = input.int(14, "len")
int iseven2 = input.int(7, "seven")
bool asked = input.bool(true, "asked")
float g5 = 1.0 / 7.0
float g6 = g5 * 7.0
if bar_index < 0
    g5 := 2.0
var float g3 = 0.0
g3 := 1.0 / 7.0
float g7 = 1.0 / 7.0
float g8 = g7[1]
box7 b7 = box7.new()
array<float> arr = array.new<float>(1, 1.0 / 7.0)
float sw = switch
    close > 0 => 1.0 / 7.0
    => 0.0
float total = 0.0
for k = 1 to 3
    total += 0.1

float bar5 = 5.0 + zero
float bar7 = 7.0 + zero
float bar9 = 9.0 + zero
float h1 = 0.1
float h2 = 0.5
h2 := 0.1
float h3 = 0.5
if close > 0
    h3 := 0.1
float u1 = 0.1
u1 += 0.2 + zero
float u2 = 0.1
u2 *= 0.2 * bar9
float u3 = 0.1
u3 := u3 + (0.2 + zero)
product(float a, float b, float c) => a * (b * c)
balance(float a, float b, float c) => a + (b - c)
grown(float a, float b, float c) =>
    float s = a
    s += b + c
    s

dflt(float x = 0.14285714285714285) => x
same(float x) => x
mul(float x) => x * 7.0
seventh() => 1.0 / 7.0
glob() => vb * 7.0
inner() =>
    float y = 1.0 / 7.0
    y * 7.0
f1(int m) => 1.0 / m
f2(float s, int m) => s * (1.0 / m)
f3(float s, int m) =>
    float a = 2.0 / (m + 1)
    s * a
f4(float s, int m) => ta.sma(s, 1) * (1.0 / m)
f5(float s) => f3(s, 14)
f6(float s, int m = 7) => s * (1.0 / m)
f7(int m) =>
    if m > 5
        1.0 / m
    else
        2.0 / m
f8(string m) =>
    switch m
        "a" => 1.0 / 7.0
        => 2.0 / 7.0
f9(float s, int m) =>
    var float k = 1.0 / m
    s * k
f10(float s, int m) =>
    float r = 0.0
    for i = 1 to 1
        r += s * (1.0 / m)
    r
method part(float s, int m) => (1.0 / m) * s
"""

SHORT, WHOLE = "0.1428571428571428", "0.14285714285714285"
# 0.1428571428571428 times seven, worked out while the script runs.
JUST_BELOW_ONE = "0.9999999999999996"

ROWS = {
    # Sixteen places from 0.001 on; a number nearer to zero stays whole.
    "a number": {
        "0.12345678901234025": "0.1234567890123403",
        "0.12345678901230045": "0.1234567890123004",
        "0.12345678901230055": "0.1234567890123005",
        "16181.0 / 131072.0": "0.1234512329101562",
        "16183.0 / 131072.0": "0.1234664916992188",
        "1234567.1234567892": "1234567.1234567892",
        "99999999999999984.0": "99999999999999984",
        "0.012345678901234567": "0.0123456789012346",
        "0.0012345678901234567": "0.0012345678901235",
        "0.00012345678901234567": "0.00012345678901234567",
        "0.0010000000000000123": "0.001",
        "0.00099999999999999123": "0.0009999999999999911",
        "1.0 / 999.5": "0.0010005002501251",
        "1.0 / 1000.5": "0.0009995002498750624",
        "-1.0 / 999.5": "-0.0010005002501251",
        "-1.0 / 1000.5": "-0.0009995002498750624",
        "1e-20": "0.00000000000000000001",
    },
    # A calculation is rounded at its end only.
    "a calculation": {
        "1.0 / 7.0": SHORT,
        "1 / 7": SHORT,
        "-(1.0 / 7.0)": "-" + SHORT,
        "(1.0 / 7.0) * 7.0": "1",
        "1.0 / 7.0 * 1000000.0": "142857.14285714284",
        "0.1 + 0.2": "0.3",
        "(0.1 + 0.2) * 10.0": "3.0000000000000004",
        "1.0 - 0.9": "0.1",
        "3 * 0.1": "0.3",
        "2.0 / (14 + 1)": "0.1333333333333333",
        "5.3 % 0.17": "0.0299999999999994",
        "0.1 + 0.2 + zero": "0.3",
        "zero + (0.1 + 0.2)": "0.3",
        "zero + 0.1 + 0.2": "0.30000000000000004",
        "1.0 / 7.0 + close * 0.0": SHORT,
        # Not recorded with a division: tests/test_constant_folding.py has the recording, that
        # 9007199254740993 is equal to 9007199254740992, and that plus one less itself is 0.
        "(9007199254740993 == 9007199254740992 ? 1.0 : 3.0) / 7.0": SHORT,
        "(9007199254740992 + 1 - 9007199254740992 == 0 ? 1.0 : 3.0) / 7.0": SHORT,
    },
    "a built-in function": {
        "math.sqrt(0.05)": "0.223606797749979",
        "math.pow(0.7, 5)": "0.1680699999999999",
        "math.log(1.1)": "0.0953101798043249",
        "math.log10(1.25)": "0.0969100130080564",
        "math.exp(-1.5)": "0.2231301601484298",
        "math.sin(0.15)": "0.1494381324735992",
        "math.cos(1.45)": "0.1205027693673666",
        "math.tan(0.15)": "0.1511352180582951",
        "math.asin(0.15)": "0.150568272776686",
        "math.acos(0.985)": "0.1734223210956046",
        "math.atan(0.15)": "0.1488899476094973",
        "math.todegrees(0.0021)": "0.1203211369774729",
        "math.toradians(1.0)": "0.0174532925199433",
        "math.pi / 20.0": "0.1570796326794897",
        "math.e / 20.0": "0.1359140914229522",
        "math.phi / 10.0": "0.1618033988749895",
        "math.rphi / 5.0": "0.123606797749979",
        "(math.rphi + zero) / 5.0": "0.12360679774997896",
        "math.rphi": "0.6180339887498948",
        "math.abs(0.1 - 0.4)": "0.3",
        "math.max(0.1 + 0.2, zero)": "0.3",
        'str.tonumber("0.14285714285714285")': SHORT,
        "math.abs(-1.0) / 7.0": SHORT,
        "math.max(1.0, 0.5) / 7.0": SHORT,
        "math.min(1.0, 2.0) / 7.0": SHORT,
        "math.round(1.2) / 7.0": SHORT,
        "math.round(1.04, 1) / 7.0": SHORT,
        "math.floor(1.5) / 7.0": SHORT,
        "math.ceil(0.5) / 7.0": SHORT,
        "math.sign(2.0) / 7.0": SHORT,
        "int(1.5) / 7.0": SHORT,
        "float(1) / 7.0": SHORT,
        "math.abs(number = -1.0) / 7.0": SHORT,
        "math.pow(base = 1.0, exponent = 2.0) / 7.0": SHORT,
        "math.round(number = 1.04, precision = 1) / 7.0": SHORT,
        "math.sqrt(number = 1.0) / 7.0": SHORT,
        'str.length("a") / 7.0': SHORT,
        'str.length(str.tostring(1)) / 7.0': SHORT,
        'str.length(str.upper("a")) / 7.0': SHORT,
        'str.length(str.trim(" a ")) / 7.0': SHORT,
        'str.length(str.repeat("a", 1)) / 7.0': SHORT,
        'str.length(str.substring("ab", 1)) / 7.0': SHORT,
        'str.length(str.replace("ab", "b", "")) / 7.0': SHORT,
        'str.pos("ab", "b") / 7.0': SHORT,
        '(str.contains("ab", "b") ? 1.0 : 2.0) / 7.0': SHORT,
        '(str.startswith("ab", "a") ? 1.0 : 2.0) / 7.0': SHORT,
        '(str.endswith("ab", "b") ? 1.0 : 2.0) / 7.0': SHORT,
        'str.length(str.lower("A")) / 7.0': SHORT,
        'str.length(str.repeat("a", 2, "b")) / 7.0': "0.4285714285714285",
        'str.length(str.replace("aab", "a", "", 1)) / 11.0': "0.1818181818181818",
        'str.length(str.tostring(true)) / 11.0': "0.3636363636363636",
        'str.length(string("a")) / 7.0': SHORT,
        "(bool(1) ? 1.0 : 2.0) / 7.0": SHORT,
        "math.todegrees(1.1)": "63.02535746439057",
        "math.toradians(67.0)": "1.1693705988362006",
        # Not recorded as a constant: tests/test_str_trim_set.py has what is taken off.
        'str.length(str.trim("\ufeffa\u3000")) / 7.0': SHORT,
        # These wait for the bar.
        "math.avg(1.0, 1.0) / 7.0": WHOLE,
        "nz(1.0) / 7.0": WHOLE,
        "(na(1.0) ? 2.0 : 1.0) / 7.0": WHOLE,
        "math.round_to_mintick(1.0) / 7.0": WHOLE,
        'str.length(str.format("{0}", 1)) / 7.0': WHOLE,
        'str.length(str.replace_all("aab", "a", "")) / 7.0': WHOLE,
        'str.length(str.tostring(1.5)) / 7.0': "0.42857142857142855",
    },
    # The last digit is that of an older library, not always the nearest one.
    "a mathematical function": {
        "math.exp(1.0)": "2.718281828459045",
        "math.exp(1.7)": "5.473947391727199",
        "math.exp(0.36)": "1.4333294145603404",
        "math.exp(-0.6)": "0.5488116360940265",
        "math.exp(33.4)": "320210593514763.6",
        "math.log(3.0)": "1.0986122886681096",
        "math.log(2.3)": "0.832909122935104",
        "math.log(5.7)": "1.7404661748405044",
        "math.log(0.00589)": "-5.134499281318641",
        "math.log10(3.23)": "0.5092025223311027",
        "math.log10(5.6)": "0.7481880270062004",
        "math.log10(50.0)": "1.6989700043360185",
        "math.log10(1000.0)": "2.9999999999999996",
        "math.sin(0.537)": "0.5115605558584817",
        "math.sin(1.018)": "0.851059586529205",
        "math.sin(1.39)": "0.9837008148112765",
        "math.sin(27.7)": "0.5432756692322478",
        "math.sin(824637.5)": "0.7475456497085669",
        "math.cos(0.1)": "0.9950041652780257",
        "math.cos(0.77)": "0.7179106696109434",
        "math.cos(0.95)": "0.5816830894638835",
        "math.cos(12.7)": "0.9910848718142533",
        "math.cos(823974.5)": "-0.7515358970452415",
        "math.tan(0.53)": "0.585917012598471",
        "math.tan(0.94)": "1.3692344810875625",
        "math.tan(1.49)": "12.3498564416258",
        "math.tan(7.0)": "0.8714479827243187",
        "math.tan(823600.5)": "0.6408767095391223",
        "math.asin(0.507)": "0.5317007169557098",
        "math.asin(0.58)": "0.6187286906722511",
        "math.asin(0.96)": "1.2870022175865685",
        "math.asin(0.987)": "1.409375976646468",
        "math.acos(-0.94)": "2.793426632316832",
        "math.acos(-0.32)": "1.896525814089527",
        "math.acos(0.29)": "1.2765694890459143",
        "math.acos(0.558)": "0.9788225856024486",
        "math.atan(0.36)": "0.3455555805817121",
        "math.atan(0.58)": "0.5255837935516101",
        "math.atan(0.87)": "0.7159911144163003",
        "math.atan(2.4)": "1.1760052070951352",
        "math.atan(4.4)": "1.3473197256542635",
        "math.atan(9.6)": "1.4670039863378537",
    },
    # Times seven: 1 with all digits of the constant, a little less with the rounded one.
    "a name": {
        "cb": SHORT,
        "cb * 7.0": "1",
        "-cb * 7.0": "-1",
        "vb * 7.0": "1",
        "vc * 7.0": "1",
        "wb * 7.0": "1",
        "pb * 7.0": "1",
        "1.0 / seven": SHORT,
        "1 / iseven": SHORT,
        "r2 * 7.0": "1",
        "g1": "1",
        "g2": SHORT,
        "g2 * 7.0": "1",
        "g4 * 7.0": "1",
        "g6": "1",
        "g9 * 7.0": "1",
        "t1 * 7.0": "1",
        "block": "1",
        "(true ? 1.0 / 7.0 : 0.0) * 7.0": "1",
        "(sure ? 1.0 / 7.0 : 0.0) * 7.0": "1",
    },
    # What the bar decides or stores holds the rounded number; an input keeps all digits.
    "a value of the bar": {
        "g5 * 7.0": JUST_BELOW_ONE,
        "g3 * 7.0": JUST_BELOW_ONE,
        "g8": SHORT,
        "g8 * 7.0": JUST_BELOW_ONE,
        "b7.x": SHORT,
        "b7.x * 7.0": JUST_BELOW_ONE,
        "array.get(arr, 0)": SHORT,
        "array.get(arr, 0) * 7.0": JUST_BELOW_ONE,
        "sw": SHORT,
        "total": "0.30000000000000004",
        "(close > 0 ? 1.0 / 7.0 : 0.0) * 7.0": JUST_BELOW_ONE,
        "(asked ? 1.0 / 7.0 : 0.0) * 7.0": JUST_BELOW_ONE,
        "ifrac": WHOLE,
        "ifrac * 7.0": "1",
        "2.0 / (len + 1)": "0.13333333333333333",
        "math.sqrt(0.05 + zero)": "0.22360679774997896",
    },
    # A constant only if every argument is one, those left out too.
    "a function of the script": {
        "dflt()": SHORT,
        "same(1.0 / 7.0)": SHORT,
        "same(1.0 / 7.0) * 7.0": "1",
        "same(x = 1.0 / 7.0)": SHORT,
        "same(x = 1.0 / 7.0) * 7.0": "1",
        "mul(1.0 / 7.0)": "1",
        "seventh() * 7.0": "1",
        "glob()": "1",
        "inner()": "1",
        "f1(7)": SHORT,
        "f1(7) * 7.0": "1",
        "f7(7)": SHORT,
        "f7(7) * 7.0": "1",
        'f8("a")': SHORT,
        'f8("a") * 7.0': "1",
        "f2(one, 7)": WHOLE,
        "f2(one, iseven2)": WHOLE,
        "f3(one, 14)": "0.13333333333333333",
        "f4(one, 7)": WHOLE,
        "f5(one)": "0.13333333333333333",
        "f6(one)": WHOLE,
        "f9(one, 7)": WHOLE,
        "f10(one, 7)": WHOLE,
        "one.part(7)": WHOLE,
    },
    # Constants are worked out first, on the script as written. Only then a product behind a
    # `*`, and a sum or a difference behind a `+`, lose their parentheses: what this puts side
    # by side is no constant. 0.1 * 0.2 is 0.02, but 0.020000000000000004 in the second row.
    "a group that loses its parentheses": {
        "0.1 * 0.2 * bar9": "0.18",
        "0.1 * (0.2 * bar9)": "0.18000000000000005",
        "0.1 * (0.7 * bar7)": "0.48999999999999994",
        "0.1 + (0.2 + zero)": "0.30000000000000004",
        "0.1 + (0.2 - zero)": "0.30000000000000004",
        "0.1 * 0.2 * (0.9 * bar9)": "0.16200000000000003",
        "0.1 * (0.4 * 0.8 * bar5)": "0.1600000000000001",
        "u1": "0.30000000000000004",
        "u2": "0.18000000000000005",
        "u3": "0.30000000000000004",
        "bar9 * (0.1 * 0.2)": "0.18",
        "bar9 * (h1 * 0.2)": "0.18",
        "bar9 * (h2 * 0.2)": "0.18",
        "zero + (h2 + 0.2)": "0.3",
        "bar9 * (h3 * 0.2)": "0.18000000000000002",
        "product(0.4, 0.6, 1.3)": "0.3120000000000001",
        "balance(0.1, 0.4, 0.7)": "-0.1999999999999999",
        "product(0.1, 0.2, bar9)": "0.18000000000000005",
        "product(0.1, 0.7, bar7)": "0.48999999999999994",
        # 2.0020000000000002 and 3.6000000000000005 from the left: no 16 places hide that.
        "product(1.1, 1.3, 1.4)": "2.002",
        "grown(1.1, 1.3, 1.2)": "3.6",
    },
}


@pytest.fixture(scope="module")
def printed():
    """What the generated program prints for each row, by group."""
    rows = [(group, expression) for group in ROWS for expression in ROWS[group]]
    cpp = transpile(DECLARATIONS + "".join(
        f"row{n} = p({expression})\n" for n, (_, expression) in enumerate(rows)))
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[2]{{1.0, 1.0, 1.0, 1.0, 1.0, 1791300600000LL},
                {1.0, 1.0, 1.0, 1.0, 1.0, 1791301500000LL}};
    strategy.run(bars, 2);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
''' + "".join(f'    std::cout << strategy.row{n} << "\\n";\n' for n in range(len(rows))) + "}\n"
    texts = run_emitted_tu(cpp, driver, opt="-O0", label="constants").splitlines()
    assert len(texts) == len(rows)
    found = {group: {} for group in ROWS}
    for (group, expression), text in zip(rows, texts):
        found[group][expression] = text
    return found


@pytest.mark.parametrize("group", ROWS)
def test_the_running_script_has_the_number_tradingview_has(printed, group):
    assert printed[group] == ROWS[group]


def test_a_constant_text_that_is_too_long_still_stops_the_run():
    cpp = transpile('''//@version=6
strategy("long text")
four(string t) => t + t + t + t
string longest = four(four(four(four(four(four("0123456789"))))))
way = input.int(1, "Way")
float part = 0.0
if way == 1
    part := 100.0 / str.length(longest)
if way == 2
    part := 100.0 / str.length(longest + "a")
if way == 3
    part := 100.0 / str.length(str.repeat("a", 40961))
if way == 4
    part := 100.0 / str.length(str.replace_all("ab", "a", longest))
''')
    driver = r'''
#include <iostream>
int main() {
    for (const char* way : {"1", "2", "3", "4"}) {
        GeneratedStrategy strategy;
        strategy_set_input(&strategy, "Way", way);
        Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
        strategy.run(&bar, 1);
        std::cout << "[" << strategy.last_error() << "]\n";
    }
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="long text").splitlines() == [
        "[]", f"[{WORDS}]", f"[{REPEAT_WORDS.format('a', 40961)}]", f"[{WORDS}]"]
