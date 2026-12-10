"""Byte-identical golden harness for matrix corpus probes (Task 2.17).

Goldens compare legacy_cpp-normalised lowering, excluding the additive settings
scaffold and exception wrappers. test_checked_settings exercises actual output.
"""
import os
from pathlib import Path
import pytest
from tests._emitted_member_assertions import assert_int_member, assert_member_type
from tests._legacy_cpp import legacy_cpp
from pineforge_codegen import transpile

# Resolve the engine corpus from the sibling checkout (../pineforge-engine)
# or PINEFORGE_ENGINE_CORPUS.  The golden itself uses a checked-in fixture so
# codegen-only CI cannot silently skip it; the optional corpus assertion keeps
# that fixture byte-identical to its authoritative engine-corpus source.
CORPUS_ROOT = Path(
    os.environ.get(
        "PINEFORGE_ENGINE_CORPUS",
        Path(__file__).resolve().parents[2] / "pineforge-engine" / "corpus" / "validation",
    )
)
GOLDEN_ROOT = Path(__file__).parent / "golden"
FIXTURE_ROOT = Path(__file__).parent / "fixtures"
MATRIX_EIGEN_FIXTURE = FIXTURE_ROOT / "matrix_eigen_pca.pine"
_MATRIX_EIGEN_CORPUS_CANDIDATES = (
    CORPUS_ROOT / "matrix-covariance-eigen-pca-01" / "strategy.pine",
    CORPUS_ROOT
    / "validation"
    / "matrix-covariance-eigen-pca-01"
    / "strategy.pine",
)
MATRIX_EIGEN_CORPUS_SOURCE = next(
    (path for path in _MATRIX_EIGEN_CORPUS_CANDIDATES if path.exists()),
    _MATRIX_EIGEN_CORPUS_CANDIDATES[0],
)


def test_matrix_eigen_pca_byte_identical():
    # The golden keeps coded call sites, excluding additive run-failure scaffolds.
    src = MATRIX_EIGEN_FIXTURE.read_text()
    expected = (GOLDEN_ROOT / "matrix_eigen_pca.cpp").read_text()
    assert legacy_cpp(transpile(src)) == expected


@pytest.mark.skipif(
    not MATRIX_EIGEN_CORPUS_SOURCE.exists(),
    reason="authoritative engine-corpus source not available",
)
def test_matrix_eigen_pca_fixture_matches_engine_corpus():
    assert MATRIX_EIGEN_FIXTURE.read_bytes() == MATRIX_EIGEN_CORPUS_SOURCE.read_bytes()


# ---------------------------------------------------------------------------
# G2 sprint: codegen output spot-checks (not byte-identical, but semantic)
# ---------------------------------------------------------------------------

def _gen(body: str) -> str:
    return transpile(f'//@version=6\nstrategy("T")\n{body}\n')


def test_g2_syminfo_main_tickerid_in_output():
    """syminfo.main_tickerid should emit derivation function call in C++."""
    cpp = _gen("x = syminfo.main_tickerid\n")
    assert "_pf_derive_main_tickerid(syminfo_.tickerid)" in cpp
    assert "std::string x" in cpp  # correctly typed as string


def test_g2_syminfo_country_in_output():
    """syminfo.country should emit derivation function call in C++."""
    cpp = _gen("x = syminfo.country\n")
    assert "_pf_derive_country(syminfo_.tickerid)" in cpp
    assert "std::string x" in cpp


def test_g2_syminfo_prefix_emits_derived():
    """syminfo.prefix should emit _pf_derive_prefix(syminfo_.tickerid)."""
    cpp = _gen("x = syminfo.prefix\n")
    assert "_pf_derive_prefix(syminfo_.tickerid)" in cpp
    assert "std::string x" in cpp


def test_g2_syminfo_root_emits_na_string():
    cpp = _gen("x = syminfo.root\n")
    assert 'na<std::string>()' in cpp


def test_g2_syminfo_pricescale_emits_na_double():
    """syminfo.pricescale should emit na<double>() after G2 critical fix."""
    cpp = _gen("x = syminfo.pricescale\n")
    assert 'na<double>()' in cpp


def test_g2_syminfo_minmove_emits_na_double():
    cpp = _gen("x = syminfo.minmove\n")
    assert 'na<double>()' in cpp


def test_g2_derivation_helpers_always_emitted():
    """Derivation helpers must appear in every generated file (even unused)."""
    cpp = _gen("x = close\n")
    assert "_pf_derive_main_tickerid" in cpp
    assert "_pf_derive_country" in cpp
    # Helper should appear before class definition
    helper_pos = cpp.find("_pf_derive_main_tickerid")
    class_pos = cpp.find("class GeneratedStrategy")
    assert helper_pos < class_pos, "Derivation helpers must appear before class"


def test_g2_backadjustment_on_emits_int():
    """backadjustment.on uses the analyzer's INT member-storage contract."""
    cpp = _gen("x = backadjustment.on\n")
    assert_int_member(cpp, "x")


def test_g2_backadjustment_on_wrong_decl_type_control():
    cpp = _gen("other = 7\nx = backadjustment.on\n")
    assert_int_member(cpp, "other")
    declaration = assert_int_member(cpp, "x")
    assert cpp.count(declaration) == 1
    wrong_declaration = declaration.replace("    int ", "    double ", 1)
    mutated = cpp.replace(declaration, wrong_declaration, 1)
    assert mutated != cpp
    assert mutated.count(wrong_declaration) == 1
    with pytest.raises(AssertionError, match="Expected int x, got double x"):
        assert_int_member(mutated, "x")


@pytest.mark.parametrize(
    "name",
    ["backadjustment", "settlement_as_close", "adjustment", "timeframe"])
def test_g2_authored_instance_named_like_an_adjustment_namespace(name):
    """A record instance bound to a name that spells a data-adjustment namespace
    is an authored receiver, not the namespace: reading its float field keeps
    floating storage instead of the namespace constants' integer storage.
    A record bound to the name timeframe, a namespace whose unknown members
    the emitter refuses, is read the same way."""
    cpp = _gen(
        "type Holder\n"
        "    float factor = 0.0\n"
        "pair() =>\n"
        "    [Holder.new(1.5), 1]\n"
        f"[{name}, k] = pair()\n"
        f"v = {name}.factor\n"
    )
    assert_member_type(cpp, "v", "double")


def test_g2_adjustment_dividends_no_string():
    """adjustment.dividends should emit integer constant, not a string."""
    cpp = _gen("x = adjustment.dividends\n")
    assert '"dividends"' not in cpp  # should NOT emit string literal
