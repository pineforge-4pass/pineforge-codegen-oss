"""Integer fields, comparison operands and collection storage."""

import pytest

from pineforge_codegen import CompileError, transpile


def _cpp(body):
    return transpile('//@version=6\nstrategy("Integer source")\n' + body)


@pytest.mark.parametrize("formal, local, actual", [
    ("int vMaybe", "", "1"),
    ("", "    int vMaybe = 1\n", ""),
])
def test_field_missingness_uses_the_write_scope(formal, local, actual):
    # A missing integer must remain missing in the local that takes it.
    # Only the declaration that supplied the field can determine that.
    cpp = _cpp("type Reading\n    int amount\n"
               "int vMaybe = close > open ? na : 3\n"
               "vItem = Reading.new(vMaybe)\n"
               f"readAmount({formal}) =>\n{local}"
               "    int vLocal = vItem.amount\n"
               "    vLocal + vMaybe\n"
               f"vResult = readAmount({actual})\nplot(vResult)\n")
    # expectation corrected: an int that asks for na -> a double, because the field can be
    # missing (docs/reference/known-codegen-quirks.md, 9).
    line, = [line for line in cpp.splitlines() if "double vLocal = " in line]
    assert "na<int>()" not in line


def _comparison_cpp(extra):
    return _cpp("vZero = close - close\n"
                "vShares = math.floor(100 / vZero)\n"
                "if vShares > 0\n"
                '    strategy.entry("vEntry", strategy.long, qty = vShares)\n'
                + extra)


@pytest.mark.parametrize("extra", [
    "vNegative = -vShares\n",
    "vReplacement = nz(int(na), vShares)\n",
    'strategy.close("vEntry", qty = vShares)\n',
    "if close > open\n    int vShares = 3\n    vShares := 4\n",
    "float vSum = 0.0\nfor vShares = 0 to 1\n    vSum += vShares\n",
])
def test_comparison_reads_the_integer_operand_directly(extra):
    cpp = _comparison_cpp(extra)
    assert "auto _pna_l = (vShares);" in cpp


# TradingView refuses the second of two declarations in one scope (CE10095).
# One in a block has a value of its own.
def test_persistent_shadow_reports_the_conflicting_declaration():
    with pytest.raises(CompileError) as error:
        _comparison_cpp("var int vShares = 3\nvShares += 1\n")
    diagnostic, = error.value.diagnostics
    assert (diagnostic.location.line, diagnostic.location.col) == (7, 1)
    assert diagnostic.message == (
        '"vShares" is already defined in this scope. Use another name, '
        "or write := to change the value of an existing variable.")


def test_parameter_comparison_keeps_the_other_global_integral():
    cpp = _cpp("vOrdered = math.floor(100 / (close - close))\n"
               "vOther = math.floor(1e20 + close)\n"
               "positive(float vOrdered, float vOther) => vOrdered > 0 and vOther > 0\n"
               "plot(vOrdered > 0 and positive(close, close) ? (na(vOther) ? 1 : 0) : 2)\n")
    assert "int64_t vOther = 0;" in cpp


# An integer cast of a known floating source widens the array seed.
# expectation corrected: int64_t -> double for ta.change, because it can be missing
# (docs/reference/known-codegen-quirks.md, 9).
CAST_ELEMENTS = {"math.abs(number = close)": "int64_t", "ta.change(close)": "double"}


@pytest.mark.parametrize("source", CAST_ELEMENTS)
def test_cast_seed_keeps_the_array_element_type(source):
    cpp = _cpp(f"vSeed = int({source})\n"
               "vData = array.new_int(1, vSeed)\n"
               "vData.push(3000000000)\n"
               "plot(vSeed + vData.last())\n")
    assert f"std::vector<{CAST_ELEMENTS[source]}> vData" in cpp


# Both writes must preserve the floating result for ordered comparisons.
def test_rounding_emits_both_the_initializer_and_reassignment():
    cpp = _cpp("vRounded = math.floor(1e20 + close)\n"
               "positive(float vRounded) => vRounded > 0\n"
               "plot(positive(close) ? (na(vRounded) ? 1 : 0) : 2)\n"
               "plot(vRounded > 0 ? 1 : 0)\n"
               "vRounded := math.ceil(1e20 + open)\n"
               "plot(na(vRounded) ? 1 : 0)\n")
    writes = [line.strip() for line in cpp.splitlines()
              if line.strip().startswith("vRounded = ")]
    assert writes == [
        "vRounded = std::floor((1e+20 + current_bar_.close));",
        "vRounded = std::ceil((1e+20 + current_bar_.open));",
    ]


# A field has one width across all records, even those initialized to zero.
@pytest.mark.parametrize("source", CAST_ELEMENTS)
def test_cast_field_keeps_both_array_element_types(source):
    cpp = _cpp("type Packet\n    int amount\n"
               f"vSeed = int({source})\n"
               f"vPacket = Packet.new(int({source}))\n"
               "vControl = Packet.new(0)\n"
               "vData = array.new_int(1, vPacket.amount)\n"
               "vOther = array.new_int(1, vControl.amount)\n"
               "vData.push(3000000000)\n"
               "vOther.push(3000000000)\n"
               "plot(vSeed + vData.last() + vOther.last())\n")
    assert f"std::vector<{CAST_ELEMENTS[source]}> vData" in cpp
    assert f"std::vector<{CAST_ELEMENTS[source]}> vOther" in cpp
