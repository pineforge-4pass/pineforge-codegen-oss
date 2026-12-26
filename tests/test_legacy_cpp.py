"""Keep rename reversal from masking literal or identifier drift."""

import json
from pathlib import Path

import pytest

from pineforge_codegen.codegen.helpers_syminfo import _PREFIX_CPP
from pineforge_codegen.codegen.tv_string_units import TV_STRING_UNITS_CPP
from tests._legacy_cpp import without_source_rename


def test_legacy_tickerid_preserves_other_bytes() -> None:
    from tests._legacy_cpp import legacy_tickerid_cpp, without_text_views

    fixture = Path(__file__).parent / "fixtures/diagnostic_notes/product.before.json"
    frozen = json.loads(json.loads(fixture.read_text())["wire"]["chart_ema"])["cpp"]
    start = frozen.index("static inline std::string _pf_derive_prefix(")
    stop = frozen.index("\n// --- end syminfo derivation helpers ---", start)
    other = "#include <regex>\nint n = 1;\n"
    current = other + _PREFIX_CPP + "\n#include <regex>\n" + TV_STRING_UNITS_CPP
    # The helpers that only read a text took it by reference then.
    expected = other + frozen[start:stop] + "\n" + without_text_views(TV_STRING_UNITS_CPP)
    assert legacy_tickerid_cpp(current) == expected
    assert legacy_tickerid_cpp(current.replace("n = 1", "n = 2")) != expected
    partial = other + _PREFIX_CPP[:-1] + "\n#include <regex>\n"
    assert legacy_tickerid_cpp(partial) == partial
    assert legacy_tickerid_cpp(expected) == expected


@pytest.mark.parametrize(
    ("cpp", "expected"),
    (
        ("pf_safe_source", "source"),
        (
            "pf_safe_source_2 prefix_pf_safe_source pf_safe_source_suffix "
            "pf_safe_source2 2pf_safe_source source pf_safe_native_calendar",
            "pf_safe_source_2 prefix_pf_safe_source pf_safe_source_suffix "
            "pf_safe_source2 2pf_safe_source source pf_safe_native_calendar",
        ),
        (
            'f(pf_safe_source); std::string("pf_safe_source source");',
            'f(source); std::string("pf_safe_source source");',
        ),
        (
            r'f("pf_safe_source \"pf_safe_source\"", pf_safe_source);',
            r'f("pf_safe_source \"pf_safe_source\"", source);',
        ),
        (
            'u8R"tag("pf_safe_source"\npf_safe_source)tag"; pf_safe_source;',
            'u8R"tag("pf_safe_source"\npf_safe_source)tag"; source;',
        ),
        (
            "char quote = '\"'; char c = 'p'; f(pf_safe_source);",
            "char quote = '\"'; char c = 'p'; f(source);",
        ),
        (
            "// pf_safe_source\n/* pf_safe_source */ f(pf_safe_source);",
            "// pf_safe_source\n/* pf_safe_source */ f(source);",
        ),
    ),
)
def test_without_source_rename_changes_only_complete_code_identifiers(
    cpp: str, expected: str,
) -> None:
    assert without_source_rename(cpp) == expected


@pytest.mark.parametrize(
    "use",
    (
        "result = source;",
        "f(obj.source);",
        "f(ptr->source);",
        "f(other::source::value);",
        "pineforge::source::PineStrategyHost source;",
        "f(pineforge::source::unknown_member);",
    ),
    ids=("bare", "member", "pointer-member", "other-namespace",
         "engine-type-user-name", "unknown-engine-member"),
)
def test_without_source_rename_rejects_partial_rename(use: str) -> None:
    cpp = "double pf_safe_source = 1.0;\n" + use
    with pytest.raises(AssertionError, match="partial source rename"):
        without_source_rename(cpp)


def test_without_source_rename_reverses_complete_rename() -> None:
    cpp = 'double pf_safe_source = 1.0;\nf(pf_safe_source, "source"); // source\n'
    assert without_source_rename(cpp) == (
        'double source = 1.0;\nf(source, "source"); // source\n'
    )


@pytest.mark.parametrize(
    "cpp",
    (
        "double source = 1.0;\nf(source);\n",
        'double source = 1.0;\nf(source, "pf_safe_source"); // pf_safe_source\n',
    ),
    ids=("no-escaped-spelling", "inert-escaped-spellings"),
)
def test_without_source_rename_leaves_unrenamed_text_unchanged(cpp: str) -> None:
    assert without_source_rename(cpp) == cpp


@pytest.mark.parametrize(
    "spelling",
    (
        "#include <pineforge/source/pine_strategy_host.hpp>",
        "#include <pineforge/source/pine_ta_length.hpp>",
        "#include <pineforge/source/pine_ta_flat_range.hpp>",
        "#include <pineforge/source/pine_ta_cci.hpp>",
        "#include <pineforge/source/pine_ta_series_ma.hpp>",
        "#include <pineforge/source/pine_ta_series_stats.hpp>",
        "#include <pineforge/source/pine_ta_series_osc.hpp>",
        "pineforge::source::PineStrategyHost",
        "pineforge::source::ExitAlertTexts",
        "pineforge::source::PineStrategyConfig",
        "pineforge::source::StrategyOverrides",
        "pineforge::source::SeriesHighest",
        "pineforge::source::SeriesLowest",
        "pineforge::source::SeriesHighestBars",
        "pineforge::source::SeriesLowestBars",
        "pineforge::source::PineSupertrend",
        "pineforge::source::PineFixedSupertrend",
        "pineforge::source::PineEma",
        "pineforge::source::PineTsi",
        "pineforge::source::PineKc",
        "pineforge::source::PineKcw",
        "pineforge::source::PineMacd",
        "pineforge::source::PineMom",
        "pineforge::source::PineRoc",
        "pineforge::source::PineIii",
        "pineforge::source::PineWvad",
        "pineforge::source::PineSar",
        "pineforge::source::PineRci",
        "pineforge::source::PineCci",
        "pineforge::source::PineFixedRma",
        "pineforge::source::PineFixedSma",
        "pineforge::source::PineFixedRsi",
        "pineforge::source::PineFixedAtr",
        "pineforge::source::PineFixedHma",
        "pineforge::source::PineFixedVwma",
        "pineforge::source::PineFixedMfi",
        "pineforge::source::PineFixedHighest",
        "pineforge::source::PineFixedLowest",
        "pineforge::source::PineFixedHighestBars",
        "pineforge::source::PineFixedLowestBars",
        "pineforge::source::PineFixedDmi",
        "pineforge::source::PineFixedRange",
        "pineforge::source::PineFixedStoch",
        "pineforge::source::PineFixedWpr",
        "pineforge::source::PineFixedLinreg",
        "pineforge::source::PineFixedPercentrank",
        "pineforge::source::PineFixedMathSum",
        "pineforge::source::PineFixedAlma",
        "pineforge::source::PineFixedStdev",
        "pineforge::source::PineFixedVariance",
        "pineforge::source::PineFixedPercentileNearest",
        "pineforge::source::PineFixedPercentileLinear",
        "pineforge::source::SeriesWma",
        "pineforge::source::SeriesVwma",
        "pineforge::source::SeriesAlma",
        "pineforge::source::SeriesLinreg",
        "pineforge::source::SeriesBb",
        "pineforge::source::SeriesBbw",
        "pineforge::source::SeriesVwapBands",
        "pineforge::source::SeriesStdev",
        "pineforge::source::SeriesVariance",
        "pineforge::source::SeriesDev",
        "pineforge::source::SeriesRange",
        "pineforge::source::SeriesMedian",
        "pineforge::source::SeriesMode",
        "pineforge::source::SeriesPercentrank",
        "pineforge::source::SeriesPercentileNearest",
        "pineforge::source::SeriesPercentileLinear",
        "pineforge::source::SeriesCorrelation",
        "pineforge::source::SeriesMathSum",
        "pineforge::source::SeriesStoch",
        "pineforge::source::SeriesCci",
        "pineforge::source::SeriesMfi",
        "pineforge::source::SeriesMom",
        "pineforge::source::SeriesChange",
        "pineforge::source::SeriesRoc",
        "pineforge::source::SeriesCmo",
        "pineforge::source::SeriesWpr",
        "pineforge::source::SeriesCog",
        "pineforge::source::SeriesRising",
        "pineforge::source::SeriesFalling",
        "pineforge::source::SeriesPivotHigh",
        "pineforge::source::SeriesPivotLow",
        "pineforge::source::FirstCallBound",
        "pineforge::source::ta_number",
        "pineforge::source::simple_ta_length",
    ),
)
def test_without_source_rename_preserves_emitter_source_spelling(spelling: str) -> None:
    cpp = spelling + "\ndouble pf_safe_source = 1.0;\nf(pf_safe_source);\n"
    expected = spelling + "\ndouble source = 1.0;\nf(source);\n"
    assert without_source_rename(cpp) == expected


def test_without_source_rename_engine_spelling_cannot_hide_partial_rename() -> None:
    cpp = (
        "#include <pineforge/source/pine_strategy_host.hpp>\n"
        "pineforge::source::PineStrategyConfig cfg;\n"
        "double pf_safe_source = 1.0;\n"
        "f(source);\n"
    )
    with pytest.raises(AssertionError, match="partial source rename"):
        without_source_rename(cpp)
