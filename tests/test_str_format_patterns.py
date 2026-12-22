"""What ``str.format`` prints for the parts of a pattern.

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
    ('str.format("{0,date} {0,time}", time)', "Oct 6, 2026 3:30:00 PM"),
    ('str.format("{0}", 1e300 * 1e300)', "∞"),
    # Recorded on 23 December 2026 with this moment: the eight named forms.
    ('str.format("{0,date,short}", 1700000000000)', "11/14/23"),
    ('str.format("{0,date}", 1700000000000)', "Nov 14, 2023"),
    ('str.format("{0,date,long}", 1700000000000)', "November 14, 2023"),
    ('str.format("{0,date,full}", 1700000000000)', "Tuesday, November 14, 2023"),
    ('str.format("{0,time,short}", 1700000000000)', "10:13 PM"),
    ('str.format("{0,time}", 1700000000000)', "10:13:20 PM"),
    ('str.format("{0,time,long}", 1700000000000)', "10:13:20 PM UTC"),
    ('str.format("{0,time,full}", 1700000000000)', "10:13:20 PM Coordinated Universal Time"),
    # expectation corrected: NaN -> the first moment of 1970, because a missing
    # time was recorded on 23 December 2026 and prints as that moment.
    ('str.format("{0,date}", int(na))', "Jan 1, 1970"),
    ('str.format("{0,time}", int(na))', "12:00:00 AM"),
    ('str.format("{0,date,yyyy-MM-dd}", int(na))', "1970-01-01"),
    ('str.format("{0}", int(na))', "NaN"),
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
]


def test_the_parts_of_a_pattern_print_as_on_tradingview():
    rows = RECORDED + DERIVED
    cpp = transpile('//@version=6\nstrategy("format patterns")\nfloat big = 1e300 * 1e300\n'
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
