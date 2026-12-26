"""A Pine v6 name without a type cannot start as na: na has no type to give it."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase


HEADER = (
    '//@version=6\n'
    'strategy("Missing value declaration", pyramiding = 0, calc_on_every_tick = false, '
    'calc_on_order_fills = false, process_orders_on_close = false, '
    'default_qty_type = strategy.fixed, default_qty_value = 1, initial_capital = 1000000)\n'
)
TAIL = """float quantity = 1.0 + math.abs(nz(signal, -0.75)) % 7.0
var string active = ""
var string value = ""
if bar_index % 20 == 5 and strategy.position_size == 0
    value := str.tostring(signal)
    active := "order-" + value
    strategy.entry(active, strategy.long, qty = quantity)
if bar_index % 20 == 15 and strategy.position_size != 0
    strategy.close(active, comment = value)
"""


@pytest.mark.parametrize(
    "body,line,col",
    [
        pytest.param(
            "x = na\nfloat leaf = nz(x + open, -1.0)\n"
            "float signal = float(leaf) + (0.22)\n",
            3, 1,  # The untyped declaration starts at column 1 of the first body line.
            id="open-source",
        ),
        pytest.param(
            "x = na\nfloat leaf = nz(x + hl2, -1.0)\n"
            "float signal = float(leaf) + (0.55)\n",
            3, 1,  # Changing the later source to hl2 leaves the declaration at 3:1.
            id="midpoint-source",
        ),
        pytest.param(
            "x = na\nfloat leaf = nz(x + low, -1.0)\n"
            "float signal = float(leaf) + (0.44)\n",
            3, 1,  # Changing the later source to low leaves the declaration at 3:1.
            id="low-source",
        ),
        # TradingView refuses each of these with the same words (recorded on
        # 23 December 2026). It names the start of the declaration.
        # expectation corrected: var, varip, (na) and a part of a tuple taken -> refused,
        # because na gives a name no type, however it is written. The other rows are new.
        pytest.param("var x = na\nfloat signal = nz(x)\n", 3, 1, id="persistent"),
        pytest.param("varip x = na\nfloat signal = nz(x)\n", 3, 1, id="intrabar"),
        pytest.param("x = (na)\nfloat signal = nz(x)\n", 3, 1, id="parenthesized-value"),
        # The line with c moves the declaration to line 4.
        pytest.param("c = close > open\nx = if c\n    na\nelse\n    na\nfloat signal = nz(x)\n",
                     4, 1, id="if"),
        pytest.param("c = close > open\nx = if c\n    na\nfloat signal = nz(x)\n",
                     4, 1, id="if-without-else"),
        pytest.param("c = close > open\nx = switch\n    c => na\n    => na\nfloat signal = nz(x)\n",
                     4, 1, id="switch"),
        # Here it names the tuple that has the na: it begins behind "pair() => ".
        pytest.param("pair() => [na, 1.0]\n[x, y] = pair()\nfloat signal = nz(x) + y\n",
                     3, 11, id="tuple-binding"),
    ],
)
def test_plain_na_declaration_is_located(body: str, line: int, col: int) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body + TAIL, filename="missing_value.pine")
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.level == Level.ERROR
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.code == "PF-E2061"
    assert diagnostic.args == {}
    assert diagnostic.message == (
        "Value with NA type cannot be assigned to a variable that was "
        "defined without type keyword."
    )
    assert diagnostic.location.file == "missing_value.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)


def test_a_parameter_without_a_type_takes_no_na() -> None:
    # It would get its type from the value. The words and the place, the start
    # of the call, are TradingView's (recorded on 23 December 2026).
    body = "same(v) => v\nx = same(na)\nfloat signal = nz(x)\n"
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body + TAIL, filename="missing_value.pine")
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.code == "PF-E2112"
    assert diagnostic.args == {"name": "same", "parameter": "v"}
    assert diagnostic.message == (
        'Cannot call "same" with "na" as a value for a non-typified argument. '
        'The argument "v" should be explicitly typified.'
    )
    assert (diagnostic.location.line, diagnostic.location.col) == (4, 5)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "float x = na\nplot(nz(x))\n",
            id="typed-float",  # An explicit float type gives na its type.
        ),
        pytest.param(
            "int x = na\nplot(nz(x))\n",
            id="typed-int",  # An explicit int type gives na its type.
        ),
        pytest.param(
            "string s = na\nplot(na(s) ? 0 : str.length(s))\n",
            id="typed-string",  # An explicit string type retains its nullable value.
        ),
        pytest.param(
            "var float x = na\nplot(nz(x))\n",
            id="persistent-float",  # A typed persistent initializer is unchanged.
        ),
        pytest.param(
            "varip float x = na\nplot(nz(x))\n",
            id="intrabar-float",  # A typed intrabar initializer is unchanged.
        ),
        pytest.param(
            "float x = close\nx := na\nplot(nz(x))\n",
            id="reassignment",  # Reassignment uses an existing float binding.
        ),
        pytest.param(
            # TradingView takes it as an int (recorded on 23 December 2026).
            "c = close > open\nx = c ? na : na\nplot(nz(x))\n",
            id="choice-between-two-missing-values",
        ),
        pytest.param(
            "x = 1.0\nplot(x)\n",
            id="inferred-float",  # A float literal supplies its own inferred type.
        ),
        pytest.param(
            "x = float(na)\nplot(nz(x))\n",
            id="explicit-cast",  # A cast is an expression rather than a bare na initializer.
        ),
        pytest.param(
            "pair() => [float(na), 1.0]\n[x, y] = pair()\nplot(nz(x) + y)\n",
            id="tuple-binding-with-a-cast",  # The cast gives the member its type.
        ),
        pytest.param(
            "const x = na\nplot(nz(x + open, -1.0))\n",
            id="qualified-binding",  # A qualified declaration keeps its existing lowering.
        ),
    ],
)
def test_other_declaration_shapes_stay_accepted(body: str) -> None:
    assert transpile(HEADER + body)


def test_imported_v5_na_declaration_stays_accepted() -> None:
    source = (
        HEADER + "import examples/MissingValues/1 as values\n"
        "plot(values.choose(open))\n"
    )
    library = (
        '//@version=5\nlibrary("MissingValues")\n'
        "export choose(float price) =>\n"
        "    x = na\n"
        "    nz(x + price, -1.0)\n"
    )
    # The imported definition keeps v5 rules inside the v6 caller.
    assert transpile(source, libraries={"examples/MissingValues/1": library})
