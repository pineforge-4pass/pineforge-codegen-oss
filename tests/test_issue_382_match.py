"""Issue #382, item 4: regex atoms consume characters, not UTF-8 bytes.

The first four rows are the issue's measured TradingView examples. The next
three exercise its stated counted-repeat, non-word and non-space rules on the
same texts. The ASCII controls are its verified normalization workaround.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.pine_spelling import pine_string_literal
from tests._compile import run_emitted_tu


ROWS = (
    # The dot takes the single unit between the literals a and b.
    ("aéb", "a.b", "aéb"),
    # The middle unit is not x.
    ("aéb", "a[^x]b", "aéb"),
    # The class contains the middle unit itself.
    ("aéb", "a[é]b", "aéb"),
    # The repeated literal takes both accents before b.
    ("aééb", "aé+b", "aééb"),
    # Exactly two units separate a and b.
    ("aééb", "a.{2}b", "aééb"),
    # The accented letter is outside the ASCII word class.
    ("aéb", r"a\Wb", "aéb"),
    # The accented letter is not whitespace.
    ("aéb", r"a\Sb", "aéb"),
    # The dot consumes one ASCII letter.
    ("aeb", "a.b", "aeb"),
    # The only class member is e.
    ("aeb", "a[e]b", "aeb"),
    # The lowercase range includes e.
    ("aeb", "a[a-z]b", "aeb"),
)

DRIVER = r"""
#include <iostream>

int main() {
    std::vector<pineforge::Bar> bars(3);
    for (std::size_t i = 0; i < bars.size(); ++i) {
        bars[i].open = bars[i].high = bars[i].low = bars[i].close = 100.0;
        bars[i].volume = 1.0;
        bars[i].timestamp = 1704067200000LL + static_cast<long long>(i) * 60000LL;
    }
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 14;
    }
    // OBSERVE
}
"""


LARGE_ALPHABET = "".join(chr(0x400 + i) for i in range(129))


def test_match_repeats_units_after_a_large_alphabet():
    # The prefix supplies 129 distinct units; + consumes both whole accents.
    text = LARGE_ALPHABET + "aééb"
    source = (
        '//@version=6\nstrategy("repeated units")\n'
        f'matched = str.match({pine_string_literal(text)}, "aé+b")\n'
        "plot(str.length(matched))\n"
    )
    output = run_emitted_tu(
        transpile(source), DRIVER.replace("// OBSERVE", "std::cout << strategy.matched;"),
        opt="-O0", label="large alphabet",
    )
    assert output == "aééb"


def _assert_match_rows(rows):
    source = '//@version=6\nstrategy("issue 382 match")\n'
    for i, (text, pattern, _) in enumerate(rows):
        source += (
            f"result{i} = str.match({pine_string_literal(text)}, "
            f"{pine_string_literal(pattern)})\n"
        )
    source += "plot(str.length(result0))\n"
    # LF and Unicode line separators can be part of a match.
    observe = r" << '\0' << ".join(
        f"strategy.result{i}" for i in range(len(rows))
    )
    output = run_emitted_tu(
        transpile(source), DRIVER.replace("// OBSERVE", f"std::cout << {observe};"),
        opt="-O0", label="issue 382 str.match",
    ).split("\0")
    assert len(output) == len(rows), output
    for (text, pattern, expected), actual in zip(rows, output):
        assert actual == expected, (text, pattern, actual, expected)


def test_issue_382_match_examples_and_ascii_controls():
    _assert_match_rows(ROWS)


def test_match_whitespace_classes():
    # TradingView results (2026-11-25): only LF matches \s among these inputs.
    _assert_match_rows((
        ("a\u2028b", r"a\sb", ""),
        ("a\u2028b", r"a\Sb", "a\u2028b"),
        ("a\u2029b", r"a\sb", ""),
        ("a\u2029b", r"a\Sb", "a\u2029b"),
        ("a\nb", r"a\sb", "a\nb"),
        ("a\nb", r"a\Sb", ""),
        ("aéb", r"a\sb", ""),
        ("aéb", r"a\Sb", "aéb"),
    ))


# One translation unit per row, so each row has its own outcome. The ASCII
# rows hold on the base lowering too (bytes and characters agree there); the
# pattern-sensitive rows give one text several patterns whose answers differ
# (a proper substring, no match), so an answer that ignores the pattern, or
# returns the whole source, cannot satisfy them.
SINGLE_ROWS = [
    # One letter fits the dot.
    pytest.param("aeb", "a.b", "aeb", id="ascii-dot"),
    # The single-member class takes e.
    pytest.param("aeb", "a[e]b", "aeb", id="ascii-class"),
    # The range includes e.
    pytest.param("aeb", "a[a-z]b", "aeb", id="ascii-range"),
    # Neither the leading x nor trailing z belongs to the match.
    pytest.param("xaebz", "a.b", "aeb", id="ascii-proper-substring"),
    # expectation corrected: "e" -> "aeb"; TradingView gives the whole match.
    pytest.param("xaebz", "a(.)b", "aeb", id="ascii-capture-group"),
    # The middle letter is not a digit.
    pytest.param("xaebz", r"a\db", "", id="ascii-no-match"),
    # The accent fills the dot and the outer letters stay outside.
    pytest.param("xaébz", "a.b", "aéb", id="unicode-proper-substring"),
    # expectation corrected: "é" -> "aéb"; the letters around the group belong to it.
    pytest.param("xaébz", "a(.)b", "aéb", id="unicode-capture-group"),
    # One accent cannot fill two dots.
    pytest.param("xaébz", "a.{2}b", "", id="unicode-no-match"),
    # The accent lies between the two range endpoints.
    pytest.param("aéb", "a[à-ÿ]b", "aéb", id="unicode-range"),
    # The class names the accent literally.
    pytest.param("aéb", "a[é]b", "aéb", id="unicode-class"),
    # An emoji counts as two in str.length(), and in a pattern one dot takes all of it
    # (recorded on TradingView).
    pytest.param("x\U0001f680y", "x.y", "x\U0001f680y", id="one-dot-for-an-emoji"),
    # expectation corrected: the whole text -> "", because on TradingView two dots need two
    # characters. The old row had a dot for each half.
    pytest.param("x\U0001f680y", "x..y", "", id="two-dots-for-an-emoji"),
    # expectation corrected: "éø" -> "aéøb"; neither the prefix nor z belongs to the match.
    pytest.param(LARGE_ALPHABET + "aéøbz", "a(.{2})b", "aéøb", id="large-capture"),
    # One accent is still only one unit even after a long distinct prefix.
    pytest.param(LARGE_ALPHABET + "aébz", "a..b", "", id="large-no-match"),
    # So is an emoji.
    pytest.param(LARGE_ALPHABET + "x\U0001f680yz", "x.y", "x\U0001f680y", id="large-emoji"),
]


@pytest.mark.parametrize("text, pattern, expected", SINGLE_ROWS)
def test_match_answers_one_text_and_pattern(text, pattern, expected):
    source = (
        '//@version=6\nstrategy("issue 382 match row")\n'
        f"matched = str.match({pine_string_literal(text)}, "
        f"{pine_string_literal(pattern)})\n"
        "plot(str.length(matched))\n"
    )
    output = run_emitted_tu(
        transpile(source),
        DRIVER.replace("// OBSERVE", 'std::cout << "[" << strategy.matched << "]\\n";'),
        opt="-O0", label="issue 382 str.match row",
    )
    assert output == f"[{expected}]\n", (text, pattern, output)
