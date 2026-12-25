"""What ``str.format`` prints for the parts of a pattern, and ``str.tostring`` for an empty one.

TradingView reads a pattern as Java's ``MessageFormat`` does, in English and in
UTC. A pattern or an argument that stops the run is in ``test_coded_run_stops``.
"""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


# The bar opens on Tuesday, 2026-10-06, at 15:30 UTC.
RECORDED = [
    ('str.format("a}", 7)', "a}"),
    ('str.format("{0}}", 7)', "7}"),
    ('str.format("{0, number, #.#}", 1.25)', " 1.2"),
    ('str.format("{0,}", 7)', "7"),
    ('str.format("{9,number} x", 7)', "{9} x"),
    ('str.format("{0,date,yyyy-MM-dd}", time)', "2026-10-06"),
    # Recorded half an hour earlier, as 15:00:00, on a chart in New York.
    ('str.format("{0,time,HH:mm:ss}", time)', "15:30:00"),
    ('str.format("{0,date,short}", time)', "10/6/26"),
    # In front of AM and PM the named forms have a narrow no-break space.
    ('str.format("{0,date} {0,time}", time)', "Oct 6, 2026 3:30:00\u202fPM"),
    ('str.format("{0}", 1e300 * 1e300)', "∞"),
    # Recorded on 23 December 2026 with this moment: the eight named forms.
    ('str.format("{0,date,short}", 1700000000000)', "11/14/23"),
    ('str.format("{0,date}", 1700000000000)', "Nov 14, 2023"),
    ('str.format("{0,date,long}", 1700000000000)', "November 14, 2023"),
    ('str.format("{0,date,full}", 1700000000000)', "Tuesday, November 14, 2023"),
    ('str.format("{0,time,short}", 1700000000000)', "10:13\u202fPM"),
    ('str.format("{0,time}", 1700000000000)', "10:13:20\u202fPM"),
    ('str.format("{0,time,long}", 1700000000000)', "10:13:20\u202fPM UTC"),
    ('str.format("{0,time,full}", 1700000000000)', "10:13:20\u202fPM Coordinated Universal Time"),
    # expectation corrected: NaN -> the first moment of 1970, because a missing
    # time was recorded on 23 December 2026 and prints as that moment.
    ('str.format("{0,date}", int(na))', "Jan 1, 1970"),
    ('str.format("{0,time}", int(na))', "12:00:00\u202fAM"),
    ('str.format("{0,date,yyyy-MM-dd}", int(na))', "1970-01-01"),
    ('str.format("{0}", int(na))', "NaN"),
    # str.tostring writes an infinity out only as a price on the tick grid (2026-12-23).
    ('str.tostring(-1e300 * (1e300 + zero), format.mintick)', "-Infinity"),
    # A rounded number below zero keeps its sign as a zero, but not one rounded to places.
    ('str.format("{0} {1}", math.round(-0.4 + zero), math.round(-0.004 + zero, 2))', "-0 0"),
    # With 0 places it does (2026-12-23).
    ('str.format("{0}", math.round(-0.4 + zero, 0))', "-0"),
    # A zero that has the sign already loses it in math.round, not in floor and ceil
    # (2026-12-24).
    ('str.format("{0} {1} {2}", math.round(-zero), math.floor(-zero), math.ceil(-zero))',
     "0 -0 -0"),
    # An empty pattern isn't the same as none.
    ('str.tostring(1234.56789012345 + zero, "")', "1,234.56789012345"),
    ('str.tostring(1234.56789012345 + zero)', "1234.5678901235"),
    # array.join writes a float as Java does without a pattern (2026-12-23).
    ('array.join(array.from(1.5 + zero, 2.0 + zero, 1.0 / (7.0 + zero), 1234567.891 + zero, '
     '-0.5 + zero, 0.00000000005 + zero, 1e21 + zero, 0.1 + zero + 0.2, float(na)), "|")',
     "1.5|2.0|0.14285714285714285|1234567.891|-0.5|5.0E-11|1.0E21|0.30000000000000004|NaN"),
    ('array.join(array.from(0.001 + zero, 0.00099 + zero, 9999999.9 + zero, 1e7 + zero, '
     '12345678.9 + zero, -zero, 1e300 * (1e300 + zero)), "|")',
     "0.001|9.9E-4|9999999.9|1.0E7|1.23456789E7|-0.0|Infinity"),
    # array.from begins with plain zeros: a zero in front of the first other value has no
    # sign (2026-12-23).
    ('array.join(array.from(-zero, zero, -zero), "|")', "0.0|0.0|0.0"),
    ('array.join(array.from(-zero, 1.0 + zero), "|")', "0.0|1.0"),
    # A new list is filled with the zero as it comes (2026-12-24).
    ('array.join(array.new<float>(2, -zero), "|")', "-0.0|-0.0"),
    # Without a separator nothing stands between the elements (2026-12-23).
    ('array.join(array.from("x", "y"))', "xy"),
    ('array.join(array.from("x", "y"), "")', "xy"),
    # A zero that the script is written with loses its sign before the run (2026-12-23).
    ('str.format("{0} {1}", -0.0 * (0.5 + zero), -zero)', "0 -0"),
]
# Not recorded: they follow from the public description of MessageFormat.
DERIVED = [
    # Capitals don't count in a type or a style, and a number may have a sign.
    ('str.format("{+0,DATE,Short}", time)', "10/6/26"),
    # Without a type the style doesn't count.
    ('str.format("{0,,#}", 1234.5)', "1,234.5"),
    # Braces inside a placeholder nest, and quotes hide them.
    ('str.format("{0,date,yyyy{}}", time)', "2026{}"),
    ('''str.format("{0,date,yyyy'}'}", time)''', "2026}"),
    # A brace inside that has no end takes the rest of the pattern with it.
    ('str.format("a {0,date,{", time)', "a "),
    ('str.format("{0,number,#.##}", big)', "∞"),
    ('str.format("{0}", -big)', "-∞"),
    # As the recorded empty pattern: a whole number, and a pattern known only while it runs.
    ('str.tostring(1234567 + int(zero), close > 0 ? "" : "#")', "1,234,567"),
    # As the recorded list of texts.
    ('array.join(array.from(1.5 + zero, 2.0 + zero))', "1.52.0"),
    # A choice, as Java's ChoiceFormat reads it: a text is for the numbers from its limit on,
    # and `<` leaves the limit itself to the text in front of it. The first text is also for
    # a number below all limits and for a missing one.
    *((f'str.format("{{0,choice,0#none|1#one|1<{{0}} of them}}", {number})', text)
      for number, text in (
          ("-3", "none"), ("0", "none"), ("0.5", "none"), ("1", "one"),
          ("1.5", "1.5 of them"), ("1234", "1,234 of them"), ("int(na)", "none"))),
    ('str.format("{0,choice,-∞#below|0≤from zero on}", -5)', "below"),
    ('str.format("{0,choice,-∞#below|0≤from zero on}", 0)', "from zero on"),
    # Quotes hide a sign of the choice, and two of them are one. The text that is taken is
    # read as a pattern once more when it has a brace.
    ('''str.format("{0,choice,0#it''s '#'1|1#'{1,choice,0#low|1#high}'}", 0, 1)''', "it's #1"),
    ('''str.format("{0,choice,0#it''s '#'1|1#'{1,choice,0#low|1#high}'}", 1, 1)''', "high"),
    # What stands behind the last bar without a sign is no choice.
    ('str.format("{0,choice,0#some|1}", 5)', "some"),
    # TradingView's reference names the text and the first two values.
    ('str.format(arg1 = 8, formatString = "{0} of {1}", arg0 = 7)', "7 of 8"),
    ('str.format("{0} of {1}", 7, arg1 = 8)', "7 of 8"),
    # A number can be read out of such a text again.
    ('str.tostring(str.tonumber(str.format(formatString = "{0}", arg0 = close + 0.5)) * 2)', "3"),
    # Whether it takes a later name, or one behind a gap, isn't recorded: as in 1.16.0 the
    # text stands without the values that such a call gives by name.
    ('str.format(formatString = "{0} and {2}", arg0 = 7, arg2 = 9)', "{0} and {2}"),
    ('str.format(formatString = "{1}", arg1 = 8)', "{1}"),
    ('str.format("{0} {1} {2}", 7, arg2 = 9)', "7 {1} {2}"),
    # A list takes the zero that comes, with its sign.
    ('after_a_set(1.0 + zero, -zero)', "-0.0|1.0"),
    # expectation corrected: 0.0|0.0 -> -0.0|0.0, because a list doesn't know its past here.
    # Recorded on TradingView (2026-12-24): 0.0|0.0 in this list, which never held another
    # number, and -0.0|0.0 in one that did, also when it is all zeros again. That is for the
    # next version.
    ('after_a_set(zero, -zero)', "-0.0|0.0"),
    # Adding 0.0 takes the sign away.
    ('after_a_set(zero, -zero + 0.0)', "0.0|0.0"),
]


def test_the_parts_of_a_pattern_print_as_on_tradingview():
    rows = RECORDED + DERIVED
    cpp = transpile('//@version=6\nstrategy("format patterns")\nfloat big = 1e300 * 1e300\n'
                    'float zero = close - close\n'
                    'after_a_set(float filled, float value) =>\n'
                    '    pair = array.new<float>(2, filled)\n'
                    '    pair.set(0, value)\n'
                    '    array.join(pair, "|")\n'
                    + "".join(f"row{n} = {call}\n" for n, (call, _) in enumerate(rows)))
    driver = r'''
#include <iostream>
struct NewYork : GeneratedStrategy {
    NewYork() { syminfo_.timezone = "America/New_York"; }
};
int main() {
    NewYork strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 1791300600000LL};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
''' + "".join(f'    std::cout << strategy.row{n} << "\\n";\n' for n in range(len(rows))) + "}\n"
    output = run_emitted_tu(cpp, driver, opt="-O0", label="format patterns")
    assert output.splitlines() == [text for _, text in rows]
