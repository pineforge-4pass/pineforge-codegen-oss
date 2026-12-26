"""Compile the emitted formatter and check numeric rounding and padding.

The test driver uses the exact C++ helper that codegen emits. Only the engine's
mintick and time helpers are stubbed; none of these cases calls those separate
paths, whose TradingView behavior is covered by test_e2e_tv_number_rendering.py
and test_str_format_patterns.py. The same driver source is also compiled on
Linux amd64 with GCC 13 in the C6 gate.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pineforge_codegen.codegen.tv_number_format import TV_NUMBER_FORMAT_CPP
from pineforge_codegen.codegen.run_stops import RUN_STOP_SHIMS_CPP
from tests import _compile as compile_env


# Values such as 1.0049999999999999 are rounded to an IEEE double before
# formatting. Its shortest round-trip text is "1.005", so it ties upward.
# nextafter supplies doubles whose shortest text is genuinely below/above it.
CASES = (
    ("exact_0125", '_pf_tv_pattern(0.125, "#.##")', "0.13"),
    ("exact_25", '_pf_tv_pattern(2.5, "#")', "3"),
    ("short_1005", '_pf_tv_pattern(1.005, "#.##")', "1.01"),
    ("short_1015", '_pf_tv_pattern(1.015, "#.##")', "1.02"),
    ("short_0285", '_pf_tv_pattern(0.285, "#.##")', "0.29"),
    ("literal_10049999999999999",
     '_pf_tv_pattern(1.0049999999999999, "#.##")', "1.01"),
    ("below_1005", '_pf_tv_pattern(std::nextafter(1.005, 0.0), "#.##")',
     "1"),
    ("above_1005", '_pf_tv_pattern(std::nextafter(1.005, 2.0), "#.##")',
     "1.01"),
    ("below_0125", '_pf_tv_pattern(std::nextafter(0.125, 0.0), "#.##")',
     "0.12"),
    ("above_0125", '_pf_tv_pattern(std::nextafter(0.125, 1.0), "#.##")',
     "0.13"),
    ("large_1e15", '_pf_tv_pattern(1e15, "#,###")',
     "1,000,000,000,000,000"),
    ("large_half_1e15", '_pf_tv_pattern(999999999999999.5, "#,###")',
     "1,000,000,000,000,000"),
    ("large_below_1e15",
     '_pf_tv_pattern(std::nextafter(999999999999999.5, 0.0), "#,###")',
     "999,999,999,999,999"),
    ("large_above_1e15",
     "_pf_tv_pattern(std::nextafter(999999999999999.5, "
     'std::numeric_limits<double>::infinity()), "#,###")',
     "1,000,000,000,000,000"),
    ("large_1e17", '_pf_tv_pattern(1e17, "#,###")',
     "100,000,000,000,000,000"),
    ("large_below_1e17", '_pf_tv_pattern(std::nextafter(1e17, 0.0), "#,###")',
     "99,999,999,999,999,984"),
    ("large_above_1e17",
     "_pf_tv_pattern(std::nextafter(1e17, "
     'std::numeric_limits<double>::infinity()), "#,###")',
     "100,000,000,000,000,016"),
    ("negative_tie", '_pf_tv_pattern(-0.125, "#.##")', "-0.13"),
    ("negative_rounded_zero",
     '_pf_tv_pattern(-std::nextafter(0.005, 0.0), "#.##")', "0"),
    ("negative_005", '_pf_tv_pattern(-0.005, "#.##")', "-0.01"),
    ("negative_zero", '_pf_tv_pattern(-0.0, "#.##")', "0"),
    ("min_fraction", '_pf_tv_pattern(1.2, "#.00")', "1.20"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_two", '_pf_tv_pattern(2.5, "0.000000000000000000")',
     "2.500000000000000000"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_three", '_pf_tv_pattern(3.5, "0.000000000000000000")',
     "3.500000000000000000"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_four", '_pf_tv_pattern(4.5, "0.000000000000000000")',
     "4.500000000000000000"),
    # The numbers reach the formatter as a running script has them. TradingView rounds a
    # number written in the source to 16 places before the script runs, so a text recorded
    # from a written number belongs to the rounded one.
    # Recorded on TradingView from the default of an input (2026-12-23).
    # expectation corrected: 0.1234567890123403 -> 0.12345678901234025, because the
    # recording of 2026-12-02 read a written number. The next two rows are that recording.
    ("optional_20_seventeen_digits", '_pf_tv_pattern(0.12345678901234025, "#.####################")',
     "0.12345678901234025"),
    # measured on TradingView with owned scripts (2026-12-02): 0.12345678901234025, written
    ("optional_20_above_tie", '_pf_tv_pattern(0.1234567890123403, "#.####################")',
     "0.1234567890123403"),
    # measured on TradingView with owned scripts (2026-12-02): 0.12345678901234025, written
    ("required_20_above_tie", '_pf_tv_pattern(0.1234567890123403, "0.00000000000000000000")',
     "0.12345678901234030000"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.1428571428571428 -> 0.14285714285714285, because the
    # recording of 2026-12-05 read a written quotient.
    ("optional_20_one_seventh", '_pf_tv_pattern(1.0 / 7.0, "#.####################")',
     "0.14285714285714285"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.14285714285714280000 -> 0.14285714285714285000, because the
    # recording of 2026-12-05 read a written quotient.
    ("required_20_one_seventh", '_pf_tv_pattern(1.0 / 7.0, "0.00000000000000000000")',
     "0.14285714285714285000"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    ("format_20_one_seventh",
     'pine_str_format_tv("{0,number,#.####################}", {1.0 / 7.0})',
     "0.14285714285714285"),
    # measured on TradingView with owned scripts (2026-12-05): 0.12345678901230045, written
    ("optional_20_below_tie_even", '_pf_tv_pattern(0.1234567890123004, "#.####################")',
     "0.1234567890123004"),
    # measured on TradingView with owned scripts (2026-12-05): 0.12345678901230045, written
    ("required_20_below_tie_even", '_pf_tv_pattern(0.1234567890123004, "0.00000000000000000000")',
     "0.12345678901230040000"),
    # measured on TradingView with owned scripts (2026-12-05): 0.12345678901230055, written
    ("optional_20_below_tie_odd", '_pf_tv_pattern(0.1234567890123005, "#.####################")',
     "0.1234567890123005"),
    # measured on TradingView with owned scripts (2026-12-05): 0.12345678901230055, written
    ("required_20_below_tie_odd", '_pf_tv_pattern(0.1234567890123005, "0.00000000000000000000")',
     "0.12345678901230050000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_short_decimal", '_pf_tv_pattern(0.3, "#.####################")',
     "0.3"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_short_decimal", '_pf_tv_pattern(0.3, "0.00000000000000000000")',
     "0.30000000000000000000"),
    # Recorded on TradingView, added while the script runs (2026-12-23).
    # expectation corrected: 0.3 -> 0.30000000000000004, because the recording of
    # 2026-12-05 read a written sum.
    ("optional_20_inexact_sum", '_pf_tv_pattern(0.1 + 0.2, "#.####################")',
     "0.30000000000000004"),
    # Recorded on TradingView, added while the script runs (2026-12-23).
    # expectation corrected: 0.30000000000000000000 -> 0.30000000000000004000, because the
    # recording of 2026-12-05 read a written sum.
    ("required_20_inexact_sum", '_pf_tv_pattern(0.1 + 0.2, "0.00000000000000000000")',
     "0.30000000000000004000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_full_integer", '_pf_tv_pattern(99999999999999984.0, "#.####################")',
     "99999999999999984"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_full_integer", '_pf_tv_pattern(99999999999999984.0, "0.00000000000000000000")',
     "99999999999999984.00000000000000000000"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.1234512329101562 -> 0.12345123291015625, because the
    # recording of 2026-12-05 read a written quotient.
    ("optional_20_last_five_even", '_pf_tv_pattern(16181.0 / 131072.0, "#.####################")',
     "0.12345123291015625"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.12345123291015620000 -> 0.12345123291015625000, because the
    # recording of 2026-12-05 read a written quotient.
    ("required_20_last_five_even", '_pf_tv_pattern(16181.0 / 131072.0, "0.00000000000000000000")',
     "0.12345123291015625000"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.1234664916992188 -> 0.12346649169921875, because the
    # recording of 2026-12-05 read a written quotient.
    ("optional_20_last_five_odd", '_pf_tv_pattern(16183.0 / 131072.0, "#.####################")',
     "0.12346649169921875"),
    # Recorded on TradingView, divided while the script runs (2026-12-23).
    # expectation corrected: 0.12346649169921880000 -> 0.12346649169921875000, because the
    # recording of 2026-12-05 read a written quotient.
    ("required_20_last_five_odd", '_pf_tv_pattern(16183.0 / 131072.0, "0.00000000000000000000")',
     "0.12346649169921875000"),
    # Seventeen digits above a million: ten places are enough for all of them.
    # Recorded on TradingView (2026-12-23).
    ("optional_10_seventeen_digits", '_pf_tv_pattern(1234567.1234567892, "#.##########")',
     "1234567.1234567892"),
    # Recorded on TradingView, multiplied while the script runs (2026-12-14).
    ("optional_20_large_seventeen_digits",
     '_pf_tv_pattern(14636698788954.111, "#.####################")', "14636698788954.111"),
    # Seventeen digits under 38 zeros, above and below 1.
    # Recorded on TradingView, multiplied while the script runs (2026-12-14).
    ("required_38_above_one",
     '_pf_tv_pattern(100000.00000000003, "0.00000000000000000000000000000000000000")',
     "100000.00000000003000000000000000000000000000"),
    # Recorded on TradingView, divided while the script runs (2026-12-14).
    ("required_38_below_one",
     '_pf_tv_pattern(0.0030001000000000003, "0.00000000000000000000000000000000000000")',
     "0.00300010000000000030000000000000000000"),
    # A last 5 behind the pattern goes up by the written digits. The exact value of the
    # first number lies below the half, that of the second above it.
    # Recorded on TradingView (2026-12-23).
    ("optional_10_five_below", '_pf_tv_pattern(0.12345678915, "#.##########")',
     "0.1234567892"),
    # Recorded on TradingView (2026-12-23).
    ("optional_10_five_above", '_pf_tv_pattern(1.12345678905, "#.##########")',
     "1.1234567891"),
    ("default_tostring", "pine_str_tostring_tv(0.1234567890123)",
     "0.123456789"),
    # Without a pattern a number is rounded to ten places by its exact value, and an exact
    # half goes to the even digit. With ten places in a pattern a 5 goes up by the written
    # digits. Recorded on TradingView (2026-12-23), from numbers of a running script.
    ("default_exact_half_even", "pine_str_tostring_tv(1.0 / 2048.0)", "0.0004882812"),
    ("pattern_exact_half_even", 'pine_str_tostring_tv(1.0 / 2048.0, "#.##########")',
     "0.0004882813"),
    ("default_exact_half_odd", "pine_str_tostring_tv(3.0 / 2048.0)", "0.0014648438"),
    ("default_exact_half_negative", "pine_str_tostring_tv(-1.0 / 2048.0)",
     "-0.0004882812"),
    ("pattern_exact_half_negative", 'pine_str_tostring_tv(-1.0 / 2048.0, "#.##########")',
     "-0.0004882813"),
    # The exact values of the next two lie below and above the half.
    ("default_five_below", "pine_str_tostring_tv(0.12345678915)", "0.1234567891"),
    ("default_five_above", "pine_str_tostring_tv(1.12345678905)", "1.1234567891"),
    ("default_five_below_whole", "pine_str_tostring_tv(12.00000000005)", "12"),
    ("pattern_five_below_whole", 'pine_str_tostring_tv(12.00000000005, "#.##########")',
     "12.0000000001"),
    # A single digit behind the last place.
    ("default_five_alone_above", "pine_str_tostring_tv(0.00000000005)", "0.0000000001"),
    # A whole number has all its digits below 2^58. From there on its last digit is rounded
    # to a zero, from 2^61 on its last two. From 2^63 on it has the fewest digits that lie
    # closer to it than half the way to the next number. Recorded on TradingView (2026-12-14
    # and 2026-12-23), from numbers of a running script.
    ("whole_below_2_58", '_pf_tv_pattern(254156141371026592.0, "#.####################")',
     "254156141371026592"),
    ("whole_2_58_down", '_pf_tv_pattern(321651588986383232.0, "#")', "321651588986383230"),
    ("whole_2_58_up", '_pf_tv_pattern(321651588986428288.0, "#.####################")',
     "321651588986428290"),
    ("whole_2_58_negative", '_pf_tv_pattern(-321651588986383232.0, "#")',
     "-321651588986383230"),
    ("whole_2_61_down", '_pf_tv_pattern(4572054341706527744.0, "#")', "4572054341706527700"),
    ("whole_2_61_up", '_pf_tv_pattern(4572054341706528768.0, "#.####################")',
     "4572054341706528800"),
    ("whole_2_63", '_pf_tv_pattern(9870088943345180672.0, "#")', "9870088943345180000"),
    ("whole_twenty_six_digits", '_pf_tv_pattern(12345678901234567000000000.0, "#")',
     "12345678901234566000000000"),
    # The shortest spelling that reads back, 2e23 and 3.52730930014912e19, lies exactly half-way.
    ("whole_half_way", '_pf_tv_pattern(200000000000000000000000.0, "#")',
     "199999999999999980000000"),
    ("whole_half_way_one_digit_more",
     '_pf_tv_pattern(35273093001491202048.0, "#.####################")',
     "35273093001491202000"),
    ("whole_2_61_default", "pine_str_tostring_tv(4572054341706527744.0)",
     "4572054341706527700"),
    ("whole_2_61_format", 'pine_str_format_tv("{0}", {4572054341706527744.0})',
     "4,572,054,341,706,527,700"),
    # Without a pattern a number of 10^21 and more is written with an exponent, and with up
    # to ten places in front of it, and so is one of 10^-21 and less that isn't zero. With a
    # pattern and in str.format the number is written out. Recorded on TradingView
    # (2026-12-23), from numbers of a running script.
    ("exponent_not_yet", "pine_str_tostring_tv(9.9e20)", "990000000000000000000"),
    ("exponent_first", "pine_str_tostring_tv(1e21)", "1E21"),
    ("exponent_first_format", 'pine_str_format_tv("{0}", {1e21})',
     "1,000,000,000,000,000,000,000"),
    ("exponent_negative", "pine_str_tostring_tv(-1e21)", "-1E21"),
    ("exponent_one_place", "pine_str_tostring_tv(9.9e22)", "9.9E22"),
    ("exponent_ten_places", "pine_str_tostring_tv(-1234567890123456700000.0)",
     "-1.2345678901E21"),
    ("exponent_half_way", "pine_str_tostring_tv(200000000000000000000000.0)", "2E23"),
    ("small_exponent_not_yet", "pine_str_tostring_tv(1.1e-21)", "0"),
    ("small_exponent_first", "pine_str_tostring_tv(1e-21)", "1E-21"),
    ("small_exponent_ten_places", "pine_str_tostring_tv(-1.23456789012345e-300)",
     "-1.2345678901E-300"),
    ("small_exponent_pattern", 'pine_str_tostring_tv(1e-300, "#.##########")', "0"),
    ("small_exponent_format", 'pine_str_format_tv("{0}", {-1e-300})', "-0"),
    ("tostring_percent", 'pine_str_tostring_tv(1.005, "percent")', "1.01%"),
    # "percent" always writes two places, and its sign behind a missing number too.
    # Recorded on TradingView (2026-12-23), from numbers of a running script.
    ("percent_whole", 'pine_str_tostring_tv(50.0, "percent")', "50.00%"),
    ("percent_one_place", 'pine_str_tostring_tv(50.5, "percent")', "50.50%"),
    ("percent_negative_half", 'pine_str_tostring_tv(-0.005, "percent")', "-0.01%"),
    ("percent_negative_zero", 'pine_str_tostring_tv(-0.004, "percent")', "0.00%"),
    ("percent_missing", 'pine_str_tostring_tv(na<double>(), "percent")', "NaN%"),
    ("pattern_percent_below",
     '_pf_tv_pattern(std::nextafter(0.01005, 0.0), "#.##%")', "1%"),
    # Recorded on TradingView (2026-12-23), from a number of a running script.
    # expectation corrected: 1.01% -> 1%, because the number times 100 is rounded, and the
    # double 1.005 is less than the half.
    ("pattern_percent_tie", '_pf_tv_pattern(0.01005, "#.##%")', "1%"),
    ("pattern_percent_above",
     '_pf_tv_pattern(std::nextafter(0.01005, 1.0), "#.##%")', "1.01%"),
    ("preset_percent_below",
     '_pf_tv_number_style(std::nextafter(0.125, 0.0), "percent")', "12%"),
    # The styles of str.format round a half to the even digit. Recorded on
    # TradingView for a pattern (format_half_even); here derived from it.
    ("preset_percent_tie", '_pf_tv_number_style(0.125, "percent")', "12%"),
    ("currency_below",
     '_pf_tv_number_style(std::nextafter(1.005, 0.0), "currency")', "$1.00"),
    # The double 1.005 is 1.00499999999999989..., so it is no half at all.
    ("currency_tie", '_pf_tv_number_style(1.005, "currency")', "$1.00"),
    ("currency_negative", '_pf_tv_number_style(-1234.567, "currency")',
     "-$1,234.57"),
    # expectation corrected: 1K, 1.01K, 1.01K -> 1.005K, because "volume" writes three places.
    # Recorded on TradingView for 1005 (2026-12-23); its two neighbours follow from the rule.
    ("volume_below", 'pine_str_tostring_tv(std::nextafter(1005.0, 0.0), "volume")',
     "1.005K"),
    ("volume_tie", 'pine_str_tostring_tv(1005.0, "volume")', "1.005K"),
    ("volume_above", 'pine_str_tostring_tv(std::nextafter(1005.0, 2000.0), "volume")',
     "1.005K"),
    ("volume_small", 'pine_str_tostring_tv(12.34, "volume")', "12"),
    ("volume_trillion", 'pine_str_tostring_tv(1e12, "volume")', "1T"),
    # "volume" writes up to three places of the thousands, millions, billions or trillions. A
    # 5 behind the last place goes up. The number itself chooses the unit, not its rounded
    # text. Recorded on TradingView (2026-12-23), from numbers of a running script.
    ("volume_three_places", 'pine_str_tostring_tv(12345.0, "volume")', "12.345K"),
    ("volume_rounded_up", 'pine_str_tostring_tv(1000.5, "volume")', "1.001K"),
    ("volume_negative", 'pine_str_tostring_tv(-1234567.0, "volume")', "-1.235M"),
    ("volume_next_unit_not_yet", 'pine_str_tostring_tv(999999.9, "volume")', "1000K"),
    ("volume_no_unit_yet", 'pine_str_tostring_tv(999.9, "volume")', "1000"),
    ("volume_negative_zero", 'pine_str_tostring_tv(-0.0004, "volume")', "0"),
    # A pattern is a text, the places for the digits and a text again, as Java's
    # DecimalFormat reads it. Every row from here to message_negative_zero_currency is
    # recorded on TradingView (2026-12-23), from numbers of a running script.
    ("places_two_zeros", 'pine_str_tostring_tv(5.0, "00")', "05"),
    ("places_two_zeros_negative", 'pine_str_tostring_tv(-5.0, "00")', "-05"),
    ("places_zeros_in_groups", 'pine_str_tostring_tv(5.0, "0,000")', "0,005"),
    ("places_group_of_four", 'pine_str_tostring_tv(1234567.891, "#,####")', "123,4568"),
    # Without a 0 in front of the point a number below one has no digit there. A pattern
    # without any 0 writes one all the same, and a point without a place behind it stays.
    ("places_no_leading_zero", 'pine_str_tostring_tv(0.5, "#.00")', ".50"),
    ("places_no_leading_zero_of_zero", 'pine_str_tostring_tv(0.0, "#.00")', ".00"),
    ("places_leading_digit", 'pine_str_tostring_tv(0.5, "#.##")', "0.5"),
    ("places_none_in_front", 'pine_str_tostring_tv(0.5, ".##")', ".5"),
    ("places_none_behind", 'pine_str_tostring_tv(12.34, "#.1")', "12.1"),
    # An empty pattern groups by three, has every place behind the point and no 0 in
    # front of it.
    ("empty_groups", '_pf_tv_pattern(1234.56789012345, "")', "1,234.56789012345"),
    ("empty_below_one", '_pf_tv_pattern(-0.5, "")', "-.5"),
    ("empty_seventeen_digits", '_pf_tv_pattern(1.0 / 7.0, "")', ".14285714285714285"),
    ("empty_zero", '_pf_tv_pattern(0.0, "")', "0"),
    # The text around the digits. Quotes hide a sign, and two of them are one.
    ("text_dollar", 'pine_str_tostring_tv(1234567.891, "$#,##0.00")', "$1,234,567.89"),
    ("text_dollar_negative", 'pine_str_tostring_tv(-1234567.891, "$#,##0.00")',
     "-$1,234,567.89"),
    ("text_unit", 'pine_str_tostring_tv(0.5, "#.## USD")', "0.5 USD"),
    ("text_blanks", 'pine_str_tostring_tv(0.5, " #.## ")', " 0.5 "),
    ("text_quoted_percent", "pine_str_tostring_tv(0.5, \"#.##'%'\")", "0.5%"),
    ("text_quoted_place", "pine_str_tostring_tv(0.5, \"'#'#.##\")", "#0.5"),
    ("text_two_quotes", "pine_str_tostring_tv(0.5, \"#.## o''clock\")", "0.5 o'clock"),
    # Behind a ; stand the two texts of a number below zero. Its places don't count.
    ("halves_above", 'pine_str_tostring_tv(0.5, "+#.##;-#.##")', "+0.5"),
    ("halves_below", 'pine_str_tostring_tv(-0.5, "#.##;(#.##)")', "(0.5)"),
    ("halves_rounded_zero", 'pine_str_tostring_tv(-0.004, "+#.##;-#.##")', "+0"),
    ("halves_places", 'pine_str_tostring_tv(-0.5, "up 0.00;down 0.0")', "down 0.50"),
    ("halves_empty", 'pine_str_tostring_tv(-0.5, "x#.##;")', "-x0.5"),
    # An exponent. The number is rounded to the places of the pattern first, by its
    # written digits, then to the digits that count, by its exact value.
    ("exponent_pattern", 'pine_str_tostring_tv(1234567.891, "0.###E0")', "1.235E6"),
    ("exponent_pattern_rounded_first", 'pine_str_tostring_tv(0.00012, "0.###E0")', "0E0"),
    ("exponent_pattern_exact_value", 'pine_str_tostring_tv(10.35, "0.##E0")', "1.03E1"),
    ("exponent_pattern_of_three", 'pine_str_tostring_tv(1234567.891, "##0.##E0")', "1.2346E6"),
    ("exponent_pattern_two_digits", 'pine_str_tostring_tv(12345.0, "00.#E00")', "12.3E03"),
    ("exponent_pattern_negative", 'pine_str_format_tv("{0,number,##0.###E0}", {0.00012345})',
     "123.45E-6"),
    # Without a point nothing is rounded first (recorded on TradingView): 0.7 keeps its digit
    # and doesn't become 1.
    ("exponent_pattern_without_a_point", 'pine_str_tostring_tv(0.7, "#E0")', ".7E0"),
    # The same without an exponent: 0.0678 is 67.8 per mille before it is rounded, and a
    # number below zero that is written as zero keeps its sign beside a text. Nothing but a
    # zero has none.
    ("per_mille_without_a_point", 'pine_str_tostring_tv(0.0678, "#‰")', "68‰"),
    ("sign_beside_a_text", 'pine_str_tostring_tv(-0.3, "0 lots")', "-0 lots"),
    ("zero_by_itself", 'pine_str_tostring_tv(-0.3, "#")', "0"),
    ("zero_by_itself_three_places", 'pine_str_tostring_tv(-0.3, "000")', "000"),
    ("zero_by_itself_volume", 'pine_str_tostring_tv(-0.3, "volume")', "0"),
    # With an exponent, without a point and without any 0 a zero has no digit (recorded).
    ("exponent_pattern_of_a_zero", 'pine_str_tostring_tv(0.0, "#E00")', "E00"),
    # With a percent sign the number times 100 is rounded, by its exact value; a half goes
    # up. A number below zero then keeps its sign when it is written as zero.
    ("percent_times_hundred", 'pine_str_tostring_tv(0.07, "#.####################%")',
     "7.000000000000001%"),
    ("percent_below_half", 'pine_str_tostring_tv(0.50545, "#.##%")', "50.54%"),
    ("percent_exact_half", 'pine_str_tostring_tv(0.00125, "#.##%")', "0.13%"),
    ("percent_in_front", 'pine_str_tostring_tv(0.5, "%#.##")', "%50"),
    ("percent_rounded_zero", 'pine_str_tostring_tv(-0.00004, "0.00%")', "-0.00%"),
    ("percent_zero", 'pine_str_tostring_tv(-0.0, "0.00%")', "0.00%"),
    # The same without any place. format.price is such a word.
    ("word_half", 'pine_str_tostring_tv(1234.5, "x")', "x1235"),
    ("word_price", 'pine_str_tostring_tv(50.5, "price")', "price51"),
    ("word_price_rounded_zero", 'pine_str_tostring_tv(-0.004, "price")', "-price0"),
    ("word_per_mille", 'pine_str_tostring_tv(0.12345, "‰")', "‰123"),
    # With a per mille sign the number is rounded to the places of the pattern first, then
    # multiplied by 1000.
    ("per_mille", 'pine_str_tostring_tv(0.5, "#.##‰")', "500‰"),
    ("per_mille_rounded_first", 'pine_str_tostring_tv(0.12345, "#.##‰")', "120‰"),
    ("per_mille_rounded_half", 'pine_str_tostring_tv(0.0005, "#.##‰")', "0‰"),
    ("per_mille_rounded_zero", 'pine_str_tostring_tv(-0.00001, "#.##‰")', "0‰"),
    ("text_missing", 'pine_str_tostring_tv(na<double>(), "$#.##")', "NaN"),
    # In str.format a half goes to the even digit, and a number below zero keeps its sign
    # when it is written as zero, under every pattern.
    ("message_zeros", 'pine_str_format_tv("{0,number,000.0}", {5.25})', "005.2"),
    ("message_no_leading_zero", 'pine_str_format_tv("{0,number,#.00}", {0.5})', ".50"),
    ("message_dollar", 'pine_str_format_tv("{0,number,$#,##0.00}", {1234567.891})',
     "$1,234,567.89"),
    ("message_currency_sign", 'pine_str_format_tv("{0,number,¤#.##}", {0.5})', "$0.5"),
    ("message_halves", 'pine_str_format_tv("{0,number,#.##;(#.##)}", {-0.5})', "(0.5)"),
    ("message_per_mille", 'pine_str_format_tv("{0,number,#.##‰}", {0.12345})', "123.45‰"),
    ("message_negative_zero", 'pine_str_format_tv("{0}", {-0.0004})', "-0"),
    ("message_negative_zero_places", 'pine_str_format_tv("{0,number,0.00}", {-0.004})',
     "-0.00"),
    ("message_negative_zero_integer", 'pine_str_format_tv("{0,number,integer}", {-0.4})',
     "-0"),
    ("message_negative_zero_percent", 'pine_str_format_tv("{0,number,percent}", {-0.004})',
     "-0%"),
    ("message_negative_zero_currency", 'pine_str_format_tv("{0,number,currency}", {-0.004})',
     "-$0.00"),
    # Places behind a text go on counting, and all of the text stands at the end. The first
    # row is recorded on TradingView (2026-12-24), the others follow from Java's DecimalFormat.
    ("places_behind_a_text", 'pine_str_tostring_tv(1.5, "0 0")', "02 "),
    ("places_behind_a_blank", 'pine_str_tostring_tv(1234.5, "# ##0.00")', "1234.50 "),
    ("places_between_texts", 'pine_str_tostring_tv(1234.5, "# ##0.00 USD")', "1234.50  USD"),
    ("places_behind_a_text_below_zero", 'pine_str_tostring_tv(-1.5, "0.0;(0 0)")', "(1.5 )"),
    ("message_places_behind_a_text", 'pine_str_format_tv("{0,number,# ##0.0}", {1234.25})',
     "1234.2 "),
    ("format_grouped", 'pine_str_format_tv("{0}", {1234.56789})',
     "1,234.568"),
    # Recorded on TradingView: the half goes to the even digit, and the blank in
    # front of the pattern is printed.
    ("format_half_even", 'pine_str_format_tv("{0, number, #.#}", {1.25})', " 1.2"),
    # Derived from Java's DecimalFormat, whose rule that is.
    ("format_half_odd", 'pine_str_format_tv("{0,number,#.##}", {0.375})', "0.38"),
    ("format_half_integer", 'pine_str_format_tv("{0,number,integer}", {2.5})', "2"),
    ("format_below_half", 'pine_str_format_tv("{0,number,#.##}", {1.005})', "1"),
    ("format_negative_blank", 'pine_str_format_tv("{0, number, #.#}", {-1.25})', "- 1.2"),
    # Recorded on TradingView for str.format("{0}", 1e300 * 1e300).
    ("format_inf",
     'pine_str_format_tv("{0}", {std::numeric_limits<double>::infinity()})', "∞"),
    # Derived: an infinity keeps its sign and what a style puts around a number.
    ("format_negative_inf",
     'pine_str_format_tv("{0}", {-std::numeric_limits<double>::infinity()})', "-∞"),
    ("format_inf_percent",
     'pine_str_format_tv("{0,number,percent}", '
     "{std::numeric_limits<double>::infinity()})", "∞%"),
    ("format_nan",
     'pine_str_format_tv("{0}", {std::numeric_limits<double>::quiet_NaN()})', "NaN"),
    ("nan", '_pf_tv_pattern(std::numeric_limits<double>::quiet_NaN(), "#.##")',
     "NaN"),
    # TradingView reading 2026-12-09 (#607): a division by zero prints NaN
    ("positive_inf",
     '_pf_tv_pattern(std::numeric_limits<double>::infinity(), "#.##")',
     "NaN"),
    ("negative_inf",
     '_pf_tv_pattern(-std::numeric_limits<double>::infinity(), "#.##")',
     "NaN"),
    ("tostring_positive_inf",
     "pine_str_tostring_tv(std::numeric_limits<double>::infinity())", "NaN"),
    # An infinity prints as a missing number. "percent" puts its sign behind one, and
    # "volume" the unit of the largest numbers. Recorded on TradingView (2026-12-23).
    # expectation corrected: NaN -> NaN%, because the old text wasn't recorded.
    ("tostring_negative_inf",
     'pine_str_tostring_tv(-std::numeric_limits<double>::infinity(), "percent")', "NaN%"),
    ("tostring_negative_inf_volume",
     'pine_str_tostring_tv(-std::numeric_limits<double>::infinity(), "volume")', "NaNT"),
    ("nan_percent_pattern",
     '_pf_tv_pattern(std::numeric_limits<double>::quiet_NaN(), "#.##%")', "NaN"),
)


def render_driver_source() -> str:
    prelude = r"""
#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <limits>
#include <locale>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <type_traits>
#include <vector>

template <class T> bool is_na(T value) {
    if constexpr (std::is_floating_point_v<T>) return std::isnan(value);
    return value == std::numeric_limits<T>::min();
}
template <class T> T na() { return std::numeric_limits<T>::quiet_NaN(); }
std::string pine_str_tostring(double, const std::string&, double, double) {
    return "unused mintick stub";
}
std::string pine_str_format_time(long long, const std::string&, const std::string&) {
    return "unused time stub";
}
[[noreturn]] void pine_runtime_error(const std::string& english) {
    throw std::runtime_error(english);
}
namespace pineforge {
[[noreturn]] void pine_engine_invariant(const char* english) {
    throw std::logic_error(english);
}
[[noreturn]] void pine_string_stop(const char*, const char* english) {
    throw std::runtime_error(english);
}
}
"""
    lines = ["int main() {"]
    for name, expression, _ in CASES:
        lines.append(f'    std::cout << "{name}\\t" << ({expression}) << "\\n";')
    lines.append("}")
    # The standalone formatter now needs the same legacy stop shim as a TU.
    return prelude + RUN_STOP_SHIMS_CPP + TV_NUMBER_FORMAT_CPP + "\n" + "\n".join(lines) + "\n"


def test_shortest_decimal_half_up_edge_battery(tmp_path: Path) -> None:
    compile_env.skip_if_no_compile_env()
    source = tmp_path / "tv_number_format_rounding.cpp"
    binary = tmp_path / "tv_number_format_rounding"
    source.write_text(render_driver_source())
    build = subprocess.run(
        [compile_env._COMPILER, "-std=c++17", "-O2",
         *compile_env.STRATEGY_FP_FLAGS, str(source), "-o", str(binary)],
        capture_output=True, text=True,
    )
    assert build.returncode == 0, build.stderr[:4000]
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    actual = dict(line.split("\t", 1) for line in run.stdout.splitlines())
    expected = {name: value for name, _, value in CASES}
    assert actual == expected, [
        (name, expected[name], actual.get(name))
        for name in expected if actual.get(name) != expected[name]
    ]
