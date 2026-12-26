"""A field name such as ``earnings.actual`` is a string like any other
(tests/test_constants_are_values.py). The variables that hold the data itself
are refused: PineForge has no source for them.
"""
import pytest
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError


@pytest.mark.parametrize("ref", [
    "dividends.gross", "dividends.net",
    "earnings.actual", "earnings.estimate", "earnings.standardized",
    "splits.numerator", "splits.denominator",
])
def test_request_field_names_are_strings(ref):
    # TradingView lets a variable hold the field name without making a request.
    # Its text is recorded there: earnings.actual is "earnings_actual".
    cpp = transpile(f'//@version=6\nstrategy("Fields")\nstring fieldName = {ref}\n')
    assert f'fieldName = std::string("{ref.replace(".", "_")}");' in cpp


# The support checker reports unavailable data. The splits namespace has
# only field names, so a missing one is an undeclared identifier, just as
# in test_support_checker_const_namespaces.py.
# expectation corrected: splits.unknown is refused by the support checker -> PF-E5105 after
# it, because that check names only the data that PineForge doesn't have.
@pytest.mark.parametrize("ref, code", [
    pytest.param(ref, code, id=ref) for ref, code in (
        ("dividends.future_amount", "PF-E1075"),
        ("earnings.future_eps", "PF-E1076"),
        ("earnings.eps", "PF-E1076"),
        ("earnings.revenue", "PF-E1076"),
        ("splits.unknown", "PF-E5105"),
    )
])
def test_fundamental_data_refs_rejected(ref, code):
    src = f'''//@version=6
strategy("t")
x = {ref}
'''
    with pytest.raises(CompileError) as refused:
        transpile(src)
    diagnostic, = refused.value.diagnostics
    assert diagnostic.code == code
    assert ref in diagnostic.message
