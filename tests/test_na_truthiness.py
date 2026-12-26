"""Pine's two conversion rules at numeric boundaries.

The engine represents floating ``na`` as NaN and integer ``na`` as the type's
minimum value.  C++ truthiness is different for both values, so these tests
pin the generated helper at every boolean boundary that used to rely on an
implicit conversion.  The runtime row is the compact semantic witness for
``if`` / ternary / ``and`` / ``or``; the TradingView probe tape is
kept outside this repository as external evidence rather than a
repository fixture.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import signatures, transpile, transpile_full
from pineforge_codegen.errors import CompileError
from pineforge_codegen.symbols import PineType

from tests._compile import run_emitted_tu
from tests._numeric_expected import int64_store, whole_part


TRUTH_PINE = """//@version=6
strategy("na truth")
var bool ifNa = false
var bool ternaryNa = false
var bool andNa = false
var bool orNa = false
var bool notNa = false
if bool(na)
    ifNa := true
ternaryNa := bool(na) ? true : false
andNa := bool(na) and true
orNa := bool(na) or true
notNa := not bool(na)
"""


def test_numeric_boolean_boundaries_use_pine_truthiness() -> None:
    cpp = transpile(TRUTH_PINE)
    # Each explicit bool() conversion guards numeric na before it reaches
    # the bool-only operators and conditional.
    assert cpp.count("_pf_bool_v") >= 5
    assert "is_na(_pf_bool_v) ? false : (_pf_bool_v != 0)" in cpp
    assert "if (na<double>())" not in cpp


def test_int_na_is_kept_in_a_double() -> None:
    cpp = transpile(
        "//@version=6\nstrategy(\"na int\")\n"
        "var int slot = int(na)\n"
    )
    # A whole number that can be missing is kept in a double (quirk 9 in
    # docs/reference/known-codegen-quirks.md).
    # expectation corrected: std::trunc(...) -> (std::trunc(...) + 0.0), because a zero of
    # int() has no sign (docs/reference/support-contracts.md, "Sign of a zero").
    assert "slot = (std::trunc(na<double>()) + 0.0);" in cpp
    assert "(int)(na<double>())" not in cpp


_TRUTH_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %d %d %d %d\n", s.ifNa, s.ternaryNa, s.andNa, s.orNa, s.notNa);
}
"""


def test_na_truth_rows_match_pine_false_semantics() -> None:
    out = run_emitted_tu(
        transpile(TRUTH_PINE), _TRUTH_DRIVER, opt="-O0", label="na-truth"
    )
    # bool(na) is false: or true and not bool(na) become true.
    assert out.strip() == "0 0 0 1 1"


_INT_DRIVER = r"""
#include <cmath>
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d\n", std::isnan(s.slot));
}
"""


def test_int_na_runtime_row_is_missing() -> None:
    out = run_emitted_tu(
        transpile(
            "//@version=6\nstrategy(\"na int\")\n"
            "var int slot = int(na)\n"
        ),
        _INT_DRIVER,
        opt="-O0",
        label="int-na",
    )
    assert out.strip() == "1"


def test_int_cast_preserves_wide_integer_na_before_narrowing() -> None:
    pine = (
        '//@version=6\nstrategy("wide int na")\n'
        'var int stamp = time_close\n'
        'stamp := na\n'
        'var int narrowed = na\n'
        'narrowed := int(stamp)\n'
        'indexed = close[stamp]\n'
    )
    cpp = transpile(pine)
    # Each of the two can be missing: a double keeps a time exactly, and na is
    # na in it (quirk 9 in docs/reference/known-codegen-quirks.md).
    assert "double stamp = na<double>();" in cpp
    assert "double narrowed;" in cpp
    # No whole number of C++ stands between them, so none can lose the na.
    # expectation corrected: std::trunc(stamp) -> one that stops at 2 to the 63rd, because
    # that is the end of int() (the same quirk); an index asked for na in the double itself ->
    # in the whole number of 64 bits that is made of it, where a missing one is na, too.
    assert f"narrowed = {whole_part('stamp')};" in cpp
    # The index asks whether it is missing before it becomes a whole number.
    # expectation corrected: na -> 0, because TradingView reads the bar itself there (recorded).
    index = (
        "([&]() { auto _pf_idx_v = (stamp); "
        "return (std::is_floating_point_v<decltype(_pf_idx_v)> "
        "? std::isnan((double)_pf_idx_v) : is_na(_pf_idx_v)) ? 0 : _pf_idx_v; }())")
    assert f"auto _pf_idx_v = (({int64_store(index)}));" in cpp
    driver = r"""
#include <cmath>
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %g\n", std::isnan(s.narrowed), s.indexed);
}
"""
    out = run_emitted_tu(
        cpp, driver, opt="-O0", label="wide-int-na",
    )
    assert out.strip() == "1 100"


def test_integer_na_widens_into_timestamp_slot_and_calendar_arg() -> None:
    pine = (
        '//@version=6\nstrategy("wide timestamp na")\n'
        'var int stamp = time_close\n'
        'stamp := int(na)\n'
        'yearMissing = year(int(na))\n'
        'monthMissing = month(int(na))\n'
        'dayMissing = dayofmonth(int(na))\n'
        'weekdayMissing = dayofweek(int(na))\n'
        'hourMissing = hour(int(na))\n'
        'minuteMissing = minute(int(na))\n'
        'secondMissing = second(int(na))\n'
        'weekMissing = weekofyear(int(na))\n'
        'nyYearMissing = year(int(na), "America/New_York")\n'
        'nyMonthMissing = month(int(na), "America/New_York")\n'
        'nyDayMissing = dayofmonth(int(na), "America/New_York")\n'
        'nyWeekMissing = weekofyear(int(na), "America/New_York")\n'
    )
    # What a calendar function gives for a time that can be missing is kept in a
    # double (quirk 9 in docs/reference/known-codegen-quirks.md).
    driver = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    auto whole = [](double value) { return static_cast<int>(value); };
    std::printf("%d %d %d %d %d %d %d %d %d %d %d %d %d\n", is_na(s.stamp),
                whole(s.yearMissing), whole(s.monthMissing), whole(s.dayMissing),
                whole(s.weekdayMissing), whole(s.hourMissing), whole(s.minuteMissing),
                whole(s.secondMissing), whole(s.weekMissing), whole(s.nyYearMissing),
                whole(s.nyMonthMissing), whole(s.nyDayMissing), whole(s.nyWeekMissing));
}
"""
    out = run_emitted_tu(
        transpile(pine), driver, opt="-O0", label="wide-timestamp-na"
    )
    assert out.strip() == "1 1970 1 1 5 0 0 0 1 1969 12 31 1"


_COLOR_PINE = """//@version=6
strategy("color na conversions")
c1 = color.new(color.red, na)
c2 = color.new(na, 20)
c3 = color.rgb(na, 0, 0, 10)
c4 = color.rgb(255, 0, 0, na)
color explicitNa = na
"""

_COLOR_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %d %d %d %d %d\n", is_na(s.c1), is_na(s.c2),
                pine_color::t(s.c1), pine_color::t(s.c4),
                pine_color::r(s.c3), is_na(s.explicitNa));
}
"""


def test_color_na_conversions_match_tradingview_rows() -> None:
    """The covered TradingView color probe pins these five observable rows.

    Missing alpha means transparency 100, a missing RGB channel becomes 0,
    and a missing base color remains `na`.  The sixth row pins the typed
    color slot's 64-bit sentinel, which was formerly lost in a double slot.
    """
    out = run_emitted_tu(
        transpile(_COLOR_PINE), _COLOR_DRIVER, opt="-O0", label="color-na"
    )
    assert out.strip() == "0 1 100 100 0 1"


_PERCENTILE_PINE = """//@version=6
strategy("percentile na conversions")
a = array.from(1.0, 2.0, 3.0)
nearest = array.percentile_nearest_rank(a, na)
linear = array.percentile_linear_interpolation(a, na)
"""

_PERCENTILE_DRIVER = r"""
#include <cmath>
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%.0f %d\n", s.nearest, std::isnan(s.linear));
}
"""


def test_percentile_na_rows_match_tradingview() -> None:
    """TV returns the first sorted value for nearest-rank(na), and na for linear."""
    out = run_emitted_tu(
        transpile(_PERCENTILE_PINE), _PERCENTILE_DRIVER,
        opt="-O0", label="percentile-na",
    )
    assert out.strip() == "1 1"


# A bool variable and a bool field take a number only through bool() on
# TradingView (CE10173, CE10083, CE10123), recorded on 23 December 2026. So do
# the first value of an array and of a matrix of bools (CE10123, recorded). That
# matrix.set() does the same follows from them.
_BOOL_SLOTS_PINE = """//@version=6
strategy("bool slot na")
type Holder
    bool flag
src = ta.sma(close, 20)
bool plain = bool(src)
var bool persistent = false
persistent := bool(src)
h = Holder.new(bool(src))
a = array.new_bool(1, bool(src))
m = matrix.new<bool>(1, 1, bool(src))
m.set(0, 0, bool(src))
"""

_BOOL_SLOTS_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %d %d %d\n", (int)s.plain, (int)s.persistent,
                (int)(bool)s.a[0], (int)s.m.get(0, 0));
}
"""


def test_na_into_scalar_and_collection_bool_slots_is_false() -> None:
    """An na-valued SMA must not become true at any emitted bool slot."""
    out = run_emitted_tu(
        transpile(_BOOL_SLOTS_PINE), _BOOL_SLOTS_DRIVER,
        opt="-O0", label="bool-slots-na",
    )
    assert out.strip() == "0 0 0 0"


def test_bool_series_history_alias_keeps_bool_storage() -> None:
    cpp = transpile(
        '//@version=6\nstrategy("bool history alias")\n'
        'flag = close > open\nprior = flag[1]\n'
        'signal = flag and prior\n'
    )
    assert "Series<bool> flag" in cpp
    assert "bool prior = false;" in cpp
    assert "prior = flag[1];" in cpp


# The built-in variables that are true or false: ``session.ismarket``, ``barstate.isfirst``.
BUILT_IN_FLAGS = sorted(
    name for table in (signatures.BUILTIN_VARIABLES, signatures.BARSTATE_VARIABLES,
                       signatures.TIMEFRAME_VARIABLES)
    for name, kind in table.items() if kind == PineType.BOOL)


@pytest.mark.parametrize("flag", BUILT_IN_FLAGS)
def test_a_built_in_flag_is_a_bool_wherever_it_is_kept(flag) -> None:
    # A C++ number marks a missing value with another number, which counts as true.
    cpp = transpile(
        '//@version=6\nstrategy("built-in flag")\n'
        f"given() => {flag}\nheld = {flag}\ncopied = held\n"
        "flagNow = given()\nflagBefore = given()[1]\nflagOlder = copied[1]\n"
        "signal = flagNow and flagBefore and flagOlder\n"
    )
    assert re.search(r"\bbool given\w*\(\)", cpp)
    assert "Series<bool> copied" in cpp
    for name in ("flagNow", "flagBefore", "flagOlder"):
        assert f"bool {name} = false;" in cpp, name


_FLAG_PINE = """//@version=6
strategy("a flag before the first bar")
given() => session.ismarket
before = given()[1]
taken = before ? 1 : 0
denied = not before ? 1 : 0
compared = before == false ? 1 : 0
said = str.tostring(before)
"""

_FLAG_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %d %d %s\n", (int)s.taken, (int)s.denied, (int)s.compared,
                s.said.c_str());
}
"""


def test_a_flag_that_a_function_gives_is_false_before_the_first_bar() -> None:
    # As ``session.ismarket[1]`` is there ("Session flag history" in
    # docs/reference/support-contracts.md).
    out = run_emitted_tu(
        transpile(_FLAG_PINE), _FLAG_DRIVER, opt="-O0", label="flag-before-the-first-bar"
    )
    assert out.strip() == "0 1 1 false"


# What an indicator gives is kept as a decimal in the past of a variable and in a function's
# result, and no bar comes before the first one.
_KEPT_AS_NUMBER_PINE = """//@version=6
strategy("an indicator's bool before the first bar")
crossOf() => ta.crossover(close, open)
cross = ta.crossover(close, open)
up = close > open
before = crossOf()[1]
isFalse = cross[1] == false ? 1 : 0
notTrue = cross[1] != true ? 1 : 0
ofAFunction = before == false ? 1 : 0
twoOfThem = cross[1] == before ? 1 : 0
besideABool = cross[1] == up[1] ? 1 : 0
chosen = switch cross[1]
    true => 1
    false => 2
    => 3
"""

_KEPT_AS_NUMBER_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%d %d %d %d %d %d\n", (int)s.isFalse, (int)s.notTrue, (int)s.ofAFunction,
                (int)s.twoOfThem, (int)s.besideABool, (int)s.chosen);
}
"""


def test_a_missing_bool_is_false_in_a_comparison_and_a_switch() -> None:
    out = run_emitted_tu(
        transpile(_KEPT_AS_NUMBER_PINE), _KEPT_AS_NUMBER_DRIVER,
        opt="-O0", label="bool-kept-as-a-number",
    )
    assert out.strip() == "1 1 1 1 1 2"


_REPEAT_PINE = """//@version=6
strategy("repeat na")
int times = close > 1 ? 2 : na
repeated = str.repeat("ab", times, ",")
"""

_REPEAT_DRIVER = r"""
#include <iostream>
int main() {
    for (double close : {1.0, 2.0}) {
        GeneratedStrategy strategy;
        Bar bar{close, close, close, close, 1.0, 0};
        strategy.run(&bar, 1);
        std::cout << is_na(strategy.repeated) << "[" << strategy.repeated << "]";
    }
}
"""


def test_repeat_with_a_missing_count_needs_no_warning() -> None:
    result = transpile_full(_REPEAT_PINE)
    assert not any("str.repeat" in d.message for d in result["diagnostics"])
    (repeated,) = re.findall(r"^\s+repeated = (.*);$", result["cpp"], re.MULTILINE)
    assert "return na<std::string>();" in repeated


def test_repeat_with_a_missing_count_is_a_missing_text() -> None:
    # A close of 1 has no count; a close of 2 has "ab" twice with one "," between.
    out = run_emitted_tu(
        transpile(_REPEAT_PINE), _REPEAT_DRIVER, opt="-O0", label="repeat-na")
    assert out == "1[]0[ab,ab]"


def test_repeat_keyword_count_and_invalid_number_spelling() -> None:
    # TradingView names the count `repeat` (TradingView probe `kw_names`).
    def script(count):
        return transpile(
            '//@version=6\nstrategy("repeat keyword")\n'
            f's = str.repeat("x", {count})\n'
        )
    assert script("repeat=int(na)") == script("int(na)")
    # TradingView refuses `number=` and `count=`: "The str.repeat function
    # does not have an argument with the name count".
    for keyword in ("number", "count"):
        with pytest.raises(CompileError) as refused:
            transpile_full(
                '//@version=6\nstrategy("repeat invalid keyword")\n'
                f's = str.repeat("x", {keyword}=int(na))\n'
            )
        diagnostic, = refused.value.diagnostics
        assert diagnostic.code == "PF-E1088"
        assert (f'The "str.repeat" function does not have an argument with the name "{keyword}"'
                in diagnostic.message)


def test_an_earlier_array_that_nothing_reads_is_kept_without_a_warning() -> None:
    # expectation corrected: a warning that an element of the present array is read ->
    # none, because the name holds the array of the bar before, as any other name does
    # (docs/reference/support-contracts.md, "Array and matrix history").
    result = transpile_full(
        '//@version=6\nstrategy("collection history gap")\n'
        'a = array.from(1.0, 2.0)\nv = a[1]\n'
    )
    assert result["diagnostics"] == []
    assert "_pf_collection_hist_a.reference(1)" in result["cpp"]


_REPLACE_PINE = """//@version=6
strategy("replace na occurrence")
s = str.replace("aba", "a", "z", int(na))
"""

_REPLACE_DRIVER = r"""
#include <cstdio>
int main() {
    GeneratedStrategy s;
    pineforge::Bar b{100.0, 101.0, 99.0, 100.0, 1.0, 1743466500000LL};
    s.run(&b, 1);
    std::printf("%s\n", s.s.c_str());
}
"""


def test_replace_na_occurrence_uses_first_match_as_tradingview_does() -> None:
    out = run_emitted_tu(
        transpile(_REPLACE_PINE), _REPLACE_DRIVER,
        opt="-O0", label="replace-na-occurrence",
    )
    assert out.strip() == "zba"
