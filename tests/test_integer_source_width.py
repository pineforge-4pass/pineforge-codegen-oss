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
    # A missing integer must remain missing when its storage width changes.
    # Only the declaration that supplied the field can determine that.
    cpp = _cpp("type Reading\n    int amount\n"
               "int vMaybe = close > open ? na : 3\n"
               "vItem = Reading.new(vMaybe)\n"
               f"readAmount({formal}) =>\n{local}"
               "    int vLocal = vItem.amount\n"
               "    vLocal + vMaybe\n"
               f"vResult = readAmount({actual})\nplot(vResult)\n")
    line, = [line for line in cpp.splitlines() if "int vLocal = " in line]
    assert "na<int>()" in line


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


# Main analyzer/base.py:1685–1713 counts the ordinary global and reports
# "Persistent bindings named" at the conflicting declaration.
def test_persistent_shadow_reports_the_conflicting_declaration():
    with pytest.raises(CompileError) as error:
        _comparison_cpp("if close > open\n    var int vShares = 3\n    vShares += 1\n")
    diagnostic, = error.value.diagnostics
    assert (diagnostic.location.line, diagnostic.location.col) == (8, 5)
    assert diagnostic.message == (
        "Persistent bindings named 'vShares' still share generated storage across "
        "distinct lexical declarations; this declaration shape is not supported yet."
    )


def test_parameter_comparison_keeps_the_other_global_integral():
    cpp = _cpp("vOrdered = math.floor(100 / (close - close))\n"
               "vOther = math.floor(1e20 + close)\n"
               "positive(float vOrdered, float vOther) => vOrdered > 0 and vOther > 0\n"
               "plot(vOrdered > 0 and positive(close, close) ? (na(vOther) ? 1 : 0) : 2)\n")
    assert "int64_t vOther = 0;" in cpp


# Main intrinsic_binding.py:145–162 binds number to the positional slot.
# codegen/types.py:5107–5109 and :4563–4569 give "std::vector<int64_t>"
# for a floating source. The TA list at :5019–5023 omits change.
@pytest.mark.parametrize("source, element", [
    ("math.abs(number = close)", "int64_t"),
    ("ta.change(close)", "int"),
])
def test_cast_seed_keeps_the_array_element_type(source, element):
    cpp = _cpp(f"vSeed = int({source})\n"
               "vData = array.new_int(1, vSeed)\n"
               "vData.push(3000000000)\n"
               "plot(vSeed + vData.last())\n")
    assert f"std::vector<{element}> vData" in cpp


# Main analyzer/base.py:823–825 excludes mutable initializers.
# codegen/types.py:5446–5449 and :5853–5857 keep the declared double
# slot; codegen/tables.py:1564 maps the writes to std::floor and std::ceil.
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


# Main codegen/types.py:2301–2309 and :4526–4530 share width by
# "(type_name, expr.member)". The wide cast at :4563–4569 therefore
# affects both arrays, including the one seeded from the zero record.
@pytest.mark.parametrize("source, element", [
    ("math.abs(number = close)", "int64_t"),
    ("ta.change(close)", "int"),
])
def test_cast_field_keeps_both_array_element_types(source, element):
    cpp = _cpp("type Packet\n    int amount\n"
               f"vSeed = int({source})\n"
               f"vPacket = Packet.new(int({source}))\n"
               "vControl = Packet.new(0)\n"
               "vData = array.new_int(1, vPacket.amount)\n"
               "vOther = array.new_int(1, vControl.amount)\n"
               "vData.push(3000000000)\n"
               "vOther.push(3000000000)\n"
               "plot(vSeed + vData.last() + vOther.last())\n")
    assert f"std::vector<{element}> vData" in cpp
    assert f"std::vector<{element}> vOther" in cpp
