"""A user type may bear the name of a built-in namespace: ``type line``."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


# Recorded on TradingView: a strategy that declares a type of the name and
# builds an object of it runs, one strategy for each name.
NAMES = (
    "adjustment", "alert", "array", "backadjustment", "barmerge", "barstate",
    "box", "chart", "currency", "dayofweek", "display", "dividends",
    "earnings", "extend", "font", "footprint", "format", "input", "label",
    "line", "linefill", "location", "log", "map", "math", "matrix", "order",
    "polyline", "position", "request", "runtime", "scale", "session",
    "settlement_as_close", "shape", "size", "splits", "str", "strategy",
    "syminfo", "ta", "table", "ticker", "time", "timeframe", "timenow",
    "volume_row", "xloc", "yloc",
)


def rows(source, *members):
    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(members),
        opt="-O0", label="types named like namespaces",
    )
    return oracle.per_bar_rows(output, len(members))


def test_each_name_makes_the_scripts_own_type():
    """Every type has its own place in the list and a half as its default, so
    an object of another type or a lost field changes the sum."""
    source = (
        '//@version=6\nstrategy("types named like namespaces")\n'
        + "".join(f"type {name}\n    float price = {place}.5\n"
                  for place, name in enumerate(NAMES, 1))
        + "float total = 0.0\n"
        + "".join(f"given{place} = {name}.new(close)\n"
                  f"left{place} = {name}.new()\n"
                  f"total += given{place}.price + left{place}.price\n"
                  for place, name in enumerate(NAMES, 1))
    )

    added = sum(place + 0.5 for place in range(1, len(NAMES) + 1))
    assert oracle.column(rows(source, "total")) == [
        close * len(NAMES) + added for close in oracle.CLOSES
    ]


def test_the_type_is_meant_wherever_a_type_is_written():
    """Recorded on TradingView: a parameter, a method, a kept variable, a list
    and a copy of the script's own ``line``."""
    source = """//@version=6
strategy("a type named line")
type line
    float price
twice(line item) => item.price * 2
method half(line item) => item.price / 2
made = line.new(close)
var line last = na
last := made
kept = array.new<line>()
kept.push(made)
other = line.copy(made)
other.price := 7.0
float doubled = twice(made)
float halved = made.half()
float held = last.price
float listed = kept.get(0).price
float copied = other.price
float untouched = made.price
"""

    assert rows(source, "doubled", "halved", "held", "listed", "copied", "untouched") == [
        (close * 2, close / 2, close, close, 7, close) for close in oracle.CLOSES
    ]


def test_the_type_is_meant_inside_other_types():
    """Recorded on TradingView: the script's own ``line`` in a field, in a list
    and in a map."""
    source = """//@version=6
strategy("a type named line inside other types")
type line
    float price
type holder
    line held
    array<line> more
sum(array<line> items) =>
    float added = 0.0
    for one in items
        added += one.price
    added
made = line.new(close)
array<line> kept = array.from(made, made)
keeper = holder.new(made, kept)
map<string, line> named = map.new<string, line>()
named.put("a", made)
float field = keeper.held.price
float listed = keeper.more.get(1).price
float mapped = named.get("a").price
float total = sum(kept)
"""

    assert rows(source, "field", "listed", "mapped", "total") == [
        (close, close, close, close * 2) for close in oracle.CLOSES
    ]


def test_the_namespace_keeps_its_own_functions():
    """Recorded on TradingView: a calculation beside ``type math``, a list
    beside ``type array`` and an order beside ``type strategy``."""
    source = """//@version=6
strategy("types beside their namespaces", default_qty_type = strategy.fixed, default_qty_value = 1)
type math
    float price
type array
    float price
type strategy
    float price
made = math.new(close)
item = array.new(open)
other = strategy.new(high)
array<float> kept = array.new<float>(2, 1.5)
kept.push(close)
if bar_index == 10
    strategy.entry("r", strategy.long)
float total = made.price + item.price + other.price + math.abs(-2.0) + math.max(1, 3)
float listed = kept.size() * 100 + kept.get(0)
float held = strategy.position_size
"""

    assert rows(source, "total", "listed", "held") == [
        (close + open_ + max(open_, close) + 5, 301.5, 1 if bar > 10 else 0)
        for bar, (open_, close) in enumerate(zip(oracle.OPENS, oracle.CLOSES))
    ]


def test_a_refusal_shows_the_name_the_script_wrote():
    source = """//@version=6
strategy("a type named line that holds a map")
type line
    map<string, float> prices
grid = matrix.new<line>(1, 1)
"""
    with pytest.raises(CompileError) as refused:
        transpile(source)

    assert refused.value.diagnostics[0].message == (
        "matrix<line> is not supported when the UDT contains a map field; "
        "rollback would retain live map aliases."
    )
