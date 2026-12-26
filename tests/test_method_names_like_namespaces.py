"""A method may bear the name of a built-in namespace: ``close.strategy()``."""

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


# Recorded on TradingView: a strategy that defines and calls a method of the
# name runs, one strategy for each name. The one word of this kind it refuses,
# "text", is in test_lexical_and_switch_refusals.py.
NAMES = (
    "adjustment", "alert", "array", "backadjustment", "barmerge", "barstate",
    "box", "chart", "color", "currency", "dayofweek", "display", "dividends",
    "earnings", "extend", "font", "footprint", "format", "hline", "input",
    "label", "line", "linefill", "location", "log", "map", "math", "matrix",
    "order", "polyline", "position", "request", "runtime", "scale", "session",
    "settlement_as_close", "shape", "size", "splits", "str", "strategy",
    "syminfo", "ta", "table", "ticker", "time", "timeframe", "timenow",
    "volume_row", "xloc", "yloc",
)


def test_each_name_calls_the_scripts_own_method():
    """Every method adds its own place in the list and a half, so a call that
    is left out, taken for a built-in or cut to a whole number changes the sum."""
    source = (
        '//@version=6\nstrategy("methods named like namespaces")\n'
        + "".join(f"method {name}(float price) => price + {place}.5\n"
                  for place, name in enumerate(NAMES, 1))
        + "float total = 0.0\n"
        + "".join(f"total += close.{name}()\n" for name in NAMES)
    )

    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(("total",)),
        opt="-O0", label="methods named like namespaces",
    )

    added = sum(place + 0.5 for place in range(1, len(NAMES) + 1))
    assert oracle.column(oracle.per_bar_rows(output, 1)) == [
        close * len(NAMES) + added for close in oracle.CLOSES
    ]
