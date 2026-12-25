"""Complete PineScript v6 intrinsic function signatures.

Single source of truth for all TradingView built-in function signatures.
Used by both analyzer (type inference, kwargs resolution) and codegen
(correct C++ emission).

Each signature specifies:
- params: ordered list of (name, type, default_value_or_None)
- return_type: PineType
- overloads: list of alternative param lists (if function is overloaded)
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .builtin_constants import CONSTANTS, SCALE_TYPE
from .symbols import PineType, TypeSpec


# What a result can be beside a type of its own. The collection whose method is
# called tells the first three.
ELEMENT = TypeSpec("element")  # One of its elements; of a map, one of its values.
KEY = TypeSpec("key")          # One of a map's keys.
SAME = TypeSpec("same")        # The type of the collection itself.
# A number, an int where all that it is made from are ints.
NUMBER = TypeSpec.primitive("number")
# The same to the type check, though it can lie between two whole numbers.
MEAN = TypeSpec("mean")


@dataclass(frozen=True)
class NumberRange:
    """The numbers TradingView takes for a parameter, both ends included."""
    minimum: float
    maximum: float | None = None
    code: str | None = None      # the refusal's own code, None = the general one


@dataclass
class Param:
    """One function parameter."""
    name: str
    pine_type: PineType = PineType.FLOAT
    # None = required; NA = may be left out, with no value to stand for it.
    default: Any = None
    # How fixed TradingView wants the value: const, input, simple or series.
    # None = not known, so nothing is refused by it.
    qualifier: str | None = None
    type_spec: TypeSpec | None = None  # nominal identity beyond primitive storage
    kind_known: bool = False     # TradingView specifies the kind and refuses others
    number_range: NumberRange | None = None


@dataclass
class FuncSig:
    """One function signature (one overload)."""
    params: list[Param] = field(default_factory=list)
    return_type: PineType = PineType.FLOAT
    returns_tuple: bool = False
    tuple_count: int = 0         # number of tuple elements
    # The parameters whose own type the result has.
    type_of: tuple[str, ...] = ()
    # The result where ``return_type`` tells only what holds it; beside
    # ``type_of``, what is certain before the types of those arguments are.
    result: TypeSpec | None = None

    @property
    def value_type(self) -> TypeSpec | None:
        """The type of the result, of one item where there are several.

        None where nothing comes out and where the arguments decide it."""
        if (self.result is not None or self.type_of
                or self.return_type in (PineType.VOID, PineType.UNKNOWN, PineType.NA)):
            return self.result
        return TypeSpec.primitive(self.return_type.value)


@dataclass(frozen=True)
class InputDefaultContract:
    """The Pine base type and qualifier required of an input default."""
    pine_type: PineType
    qualifier: str = "const"


@dataclass
class IntrinsicFunc:
    """Complete intrinsic function definition with all overloads."""
    name: str                    # e.g. "ta.sma" or "math.abs"
    signatures: list[FuncSig] = field(default_factory=list)
    # Declared parameter names are the complete, verified keyword set.
    # False preserves the record's existing keyword policy.
    keyword_names_verified: bool = False
    default_contract: InputDefaultContract | None = None
    # Pine variadic callables forbid every keyword. This does not constrain
    # their positional arity to the overload examples recorded below.
    variadic: bool = False
    # Any number of values may stand behind the declared places.
    open_ended: bool = False
    keyword_migrations: dict[str, str] = field(default_factory=dict)

    @property
    def primary(self) -> FuncSig:
        return self.signatures[0]

    @property
    def param_names(self) -> list[str]:
        """Param names from the widest overload (for kwargs resolution).

        Uses the overload with the most params so all possible kwargs
        can be resolved to positional positions.
        """
        widest = max(self.signatures, key=lambda s: len(s.params))
        return [p.name for p in widest.params]


# ---------------------------------------------------------------------------
# Helper constructors
# ---------------------------------------------------------------------------

# TradingView gives strategy.long and strategy.short their own kind. We store
# them as bools. The space keeps the name distinct from a script's own enums.
DIRECTION_KIND = TypeSpec("enum", name="const strategy_direction")
_OWN_KINDS = {"strategy_direction": DIRECTION_KIND}


def _sig(params: list[tuple], ret: PineType = PineType.FLOAT,
         returns_tuple: bool = False, tuple_count: int = 0, *,
         type_of: tuple[str, ...] = (), result: TypeSpec | None = None) -> FuncSig:
    """Shorthand to build a FuncSig from tuples of (name, type, default, range).

    A type in TradingView's own words (``"simple int"``) gives the qualifier too, and is checked.
    """
    plist = []
    for p in params:
        name = p[0]
        ptype = p[1] if len(p) > 1 else PineType.FLOAT
        qualifier, spec = None, None
        known = isinstance(ptype, str)
        if known:
            qualifier, kind = ptype.split()
            spec = _OWN_KINDS.get(kind)
            ptype = PineType.BOOL if spec is not None else PineType(kind)
        default = p[2] if len(p) > 2 else None
        plist.append(Param(name=name, pine_type=ptype, default=default, qualifier=qualifier,
                           type_spec=spec, kind_known=known,
                           number_range=p[3] if len(p) > 3 else None))
    return FuncSig(params=plist, return_type=ret,
                   returns_tuple=returns_tuple, tuple_count=tuple_count,
                   type_of=type_of, result=result)


def _func(name: str, *sigs: FuncSig,
          keyword_names_verified: bool = False,
          variadic: bool = False) -> IntrinsicFunc:
    return IntrinsicFunc(name=name, signatures=list(sigs),
                         keyword_names_verified=keyword_names_verified,
                         variadic=variadic)


# Shortcuts for common param types
F = PineType.FLOAT
I = PineType.INT  # noqa: E741 - signature table uses single-letter type aliases
B = PineType.BOOL
S = PineType.STRING
NA = PineType.NA
VOID = PineType.VOID


def _how_fixed(sigs: tuple[FuncSig, ...], simple: tuple[str, ...] = ()) -> None:
    """Write how fixed TradingView wants a value into the arguments. Those named
    in ``simple`` hold one value for the whole run, every other one may change
    from bar to bar."""
    for signature in sigs:
        for parameter in signature.params:
            parameter.qualifier = "simple" if parameter.name in simple else "series"


# ============================================================================
# ta.* functions
# ============================================================================

TA_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _ta(short_name: str, *sigs: FuncSig, simple: tuple[str, ...] = ()) -> None:
    _how_fixed(sigs, simple)
    TA_FUNCTIONS[short_name] = _func(f"ta.{short_name}", *sigs)

# Parameter names, order and the required/optional split are TradingView's
# (Pine v6 reference): the support checker binds every ta.* call to one of
# these signatures and refuses an argument that binds to no parameter
# (``_check_ta_arguments``). A default marks an optional parameter; None, a
# required one.

# --- Moving Averages ---
_ta("sma",     _sig([("source", F), ("length", I)]))
_ta("ema",     _sig([("source", F), ("length", I)]), simple=("length",))
_ta("rma",     _sig([("source", F), ("length", I)]), simple=("length",))
_ta("wma",     _sig([("source", F), ("length", I)]))
_ta("hma",     _sig([("source", F), ("length", I)]), simple=("length",))
_ta("vwma",    _sig([("source", F), ("length", I)]))
_ta("alma",    _sig([("series", F), ("length", I), ("offset", F), ("sigma", F),
                     ("floor", B, False)]), simple=("offset", "sigma", "floor"))
_ta("swma",    _sig([("source", F)]))
_ta("linreg",  _sig([("source", F), ("length", I), ("offset", I)]), simple=("offset",))

# --- Oscillators ---
_ta("rsi",     _sig([("source", F), ("length", I)]), simple=("length",))
_ta("stoch",   _sig([("source", F), ("high", F), ("low", F), ("length", I)]))
_ta("cci",     _sig([("source", F), ("length", I)]))
_ta("mfi",     _sig([("series", F), ("length", I)]))
_ta("mom",     _sig([("source", F), ("length", I)]))
_ta("roc",     _sig([("source", F), ("length", I)]))
_ta("cmo",     _sig([("series", F), ("length", I)]))
_ta("tsi",     _sig([("source", F), ("short_length", I), ("long_length", I)]),
               simple=("short_length", "long_length"))
_ta("wpr",     _sig([("length", I)]))
_ta("cog",     _sig([("source", F), ("length", I)]))

# --- MACD ---
_ta("macd",    _sig([("source", F), ("fastlen", I), ("slowlen", I), ("siglen", I)],
                    returns_tuple=True, tuple_count=3), simple=("fastlen", "slowlen", "siglen"))

# --- Bollinger Bands / Keltner ---
_ta("bb",      _sig([("series", F), ("length", I), ("mult", F)],
                    returns_tuple=True, tuple_count=3), simple=("mult",))
_ta("kc",      _sig([("series", F), ("length", I), ("mult", F), ("useTrueRange", B, True)],
                    returns_tuple=True, tuple_count=3), simple=("length", "mult", "useTrueRange"))
_ta("bbw",     _sig([("series", F), ("length", I), ("mult", F)]), simple=("mult",))
_ta("kcw",     _sig([("series", F), ("length", I), ("mult", F), ("useTrueRange", B, True)]),
               simple=("length", "mult", "useTrueRange"))

# --- Volatility & Range ---
_ta("atr",     _sig([("length", I)]), simple=("length",))
_ta("tr",      _sig([("handle_na", B, False)]), simple=("handle_na",))
_ta("stdev",   _sig([("source", F), ("length", I), ("biased", B, True)]))
_ta("variance",_sig([("source", F), ("length", I), ("biased", B, True)]))

# --- Trend ---
_ta("supertrend", _sig([("factor", F), ("atrPeriod", I)],
                       returns_tuple=True, tuple_count=2), simple=("atrPeriod",))
_ta("dmi",     _sig([("diLength", I), ("adxSmoothing", I)],
                    returns_tuple=True, tuple_count=3), simple=("diLength", "adxSmoothing"))
_ta("sar",     _sig([("start", F), ("inc", F), ("max", F)]), simple=("start", "inc", "max"))

# --- Crossover / State ---
_ta("crossover",  _sig([("source1", F), ("source2", F)], ret=B))
_ta("crossunder", _sig([("source1", F), ("source2", F)], ret=B))
_ta("cross",      _sig([("source1", F), ("source2", F)], ret=B))
_ta("rising",     _sig([("source", F), ("length", I)], ret=B))
_ta("falling",    _sig([("source", F), ("length", I)], ret=B))
_ta("change",     _sig([("source", F), ("length", I, 1)], type_of=("source",)),
                  _sig([("source", B), ("length", I, 1)], ret=B, type_of=("source",)))

# --- Extremes & Lookback ---
# ta.highest / ta.lowest have TWO overloads:
#   ta.highest(source, length)  — full form
#   ta.highest(length)          — source defaults to high/low
_ta("highest",
    _sig([("source", F), ("length", I)]),
    _sig([("length", I)]))
_ta("lowest",
    _sig([("source", F), ("length", I)]),
    _sig([("length", I)]))
# ta.highestbars / ta.lowestbars: "One arg version: length is the number of
# bars back. Algorithm uses high [low] as a source series."
_ta("highestbars",
    _sig([("source", F), ("length", I)], ret=I),
    _sig([("length", I)], ret=I))
_ta("lowestbars",
    _sig([("source", F), ("length", I)], ret=I),
    _sig([("length", I)], ret=I))
_ta("median",      _sig([("source", F), ("length", I)], type_of=("source",), result=MEAN))
_ta("percentrank", _sig([("source", F), ("length", I)]))
_ta("percentile_nearest_rank", _sig([("source", F), ("length", I), ("percentage", F)]),
    simple=("percentage",))
_ta("percentile_linear_interpolation", _sig([("source", F), ("length", I), ("percentage", F)]),
    simple=("percentage",))

# --- Pivots ---
# ta.pivothigh/pivotlow have TWO overloads:
#   ta.pivothigh(source, leftbars, rightbars)
#   ta.pivothigh(leftbars, rightbars)           — source defaults to high/low
_ta("pivothigh",
    _sig([("source", F), ("leftbars", I), ("rightbars", I)]),
    _sig([("leftbars", I), ("rightbars", I)]))
_ta("pivotlow",
    _sig([("source", F), ("leftbars", I), ("rightbars", I)]),
    _sig([("leftbars", I), ("rightbars", I)]))

# --- Volume indicators ---
# ta.vwap has TWO overloads (TradingView):
#   ta.vwap(source, anchor, stdev_mult)      — bands form (primary), returns [vwap, upper, lower]
#   ta.vwap(source, anchor)                  — scalar form
# ``anchor`` is optional in both ("The default is equivalent to passing
# timeframe.change() with "1D" as its argument"). The primary is the widest
# form so param_names covers every keyword; the analyzer remaps the bands
# form to the internal "vwap_bands" dispatch key.
_VWAP_DAILY_ANCHOR = 'timeframe.change("1D")'
_ta("vwap",    _sig([("source", F), ("anchor", B, _VWAP_DAILY_ANCHOR), ("stdev_mult", F)],
                    returns_tuple=True, tuple_count=3),
               _sig([("source", F), ("anchor", B, _VWAP_DAILY_ANCHOR)]))

# --- Statistical (additional) ---
_ta("mode",    _sig([("source", F), ("length", I)], type_of=("source",), result=NUMBER))
_ta("range",   _sig([("source", F), ("length", I)], type_of=("source",), result=NUMBER))
_ta("dev",     _sig([("source", F), ("length", I)]))

# --- Cumulative & Historical ---
_ta("cum",        _sig([("source", F)]))
_ta("barssince",  _sig([("condition", B)], ret=I))
_ta("valuewhen",  _sig([("condition", B), ("source", F), ("occurrence", I)],
                       type_of=("source",)),
                  _sig([("condition", B), ("source", B), ("occurrence", I)], ret=B,
                       type_of=("source",)),
                  simple=("occurrence",))
_ta("correlation", _sig([("source1", F), ("source2", F), ("length", I)]))

# --- Chart all-time extremes (single series) ---
_ta("max",        _sig([("source", F)]))
_ta("min",        _sig([("source", F)]))

# --- Rank Correlation Index ---
_ta("rci",        _sig([("source", F), ("length", I)]), simple=("length",))

# --- Pivot levels ---
_ta("pivot_point_levels",
    _sig([("type", S), ("anchor", B), ("developing", B, False)],
         result=TypeSpec.array(TypeSpec.primitive("float"))))


# ============================================================================
# math.* functions
# ============================================================================

MATH_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _math(short_name: str, *sigs: FuncSig,
          keyword_names_verified: bool = False,
          variadic: bool = False) -> None:
    _how_fixed(sigs)
    MATH_FUNCTIONS[short_name] = _func(
        f"math.{short_name}", *sigs, keyword_names_verified=keyword_names_verified,
        variadic=variadic,
    )

# Arithmetic
_math("abs",    _sig([("number", F)], type_of=("number",), result=NUMBER),
      keyword_names_verified=True)
_math("ceil",   _sig([("number", F)], ret=I), keyword_names_verified=True)
_math("floor",  _sig([("number", F)], ret=I), keyword_names_verified=True)
_math("round",
      _sig([("number", F)], ret=I),                       # round(number) → int
      _sig([("number", F), ("precision", I)]),             # round(number, n) → float
      keyword_names_verified=True)
_math("round_to_mintick", _sig([("number", F)]), keyword_names_verified=True)
_math("sign",   _sig([("number", F)], ret=F), keyword_names_verified=True)
# Of a variadic function every argument counts for the type, however many.
for _name in ("max", "min"):
    _math(_name, *(_sig([(_place, F) for _place in _places], type_of=_places, result=NUMBER)
                   for _places in (("x", "y"), ("x", "y", "z"), ("x", "y", "z", "w"))),
          variadic=True)
_math("avg",
      _sig([("x", F), ("y", F)]),
      _sig([("x", F), ("y", F), ("z", F)]),
      _sig([("x", F), ("y", F), ("z", F), ("w", F)]),
      _sig([("x", F), ("y", F), ("z", F), ("w", F), ("u", F)]),
      _sig([("x", F), ("y", F), ("z", F), ("w", F), ("u", F), ("v", F)]),
      variadic=True)
_math("sum",    _sig([("source", F), ("length", I)]))  # rolling sum → math::Sum in runtime
_math("pow", _sig([("base", F), ("exponent", F)]), keyword_names_verified=True)
_math("sqrt",   _sig([("number", F)]), keyword_names_verified=True)
_math("exp",    _sig([("number", F)]), keyword_names_verified=True)
_math("log",    _sig([("number", F)]), keyword_names_verified=True)
_math("log10",  _sig([("number", F)]), keyword_names_verified=True)
_math("random", _sig([("min", F, 0.0), ("max", F, 1.0), ("seed", I, NA)]),
      keyword_names_verified=True)

# Trigonometry
_math("sin",    _sig([("angle", F)]), keyword_names_verified=True)
_math("cos",    _sig([("angle", F)]), keyword_names_verified=True)
_math("tan",    _sig([("angle", F)]), keyword_names_verified=True)
_math("asin",   _sig([("angle", F)]), keyword_names_verified=True)
_math("acos",   _sig([("angle", F)]), keyword_names_verified=True)
_math("atan",   _sig([("angle", F)]), keyword_names_verified=True)
_math("todegrees", _sig([("radians", F)]), keyword_names_verified=True)
_math("toradians", _sig([("degrees", F)]), keyword_names_verified=True)


# ============================================================================
# strategy.* functions
# ============================================================================

_NOT_NEGATIVE = NumberRange(0)
_PERCENT = NumberRange(0, 100)
_TO_A_MILLION = NumberRange(0, 1_000_000)


class InheritedDefault(Enum):
    """A strategy setting whose value comes from the script or the chart."""
    TITLE = "title"
    PRECISION = "chart precision"


CURRENCY_NONE = "currency.NONE"

# Pine v6 defaults in TradingView's parameter order. The title is required.
# Keep named constants in Pine spelling, just as for an explicit argument.
STRATEGY_DECLARATION = _func("strategy", _sig([
    ("title", S), ("shorttitle", S, InheritedDefault.TITLE),
    ("overlay", B, False), ("format", S, "format.inherit"),
    ("precision", I, InheritedDefault.PRECISION), ("scale", PineType.UNKNOWN, "scale.right"),
    ("pyramiding", I, 1, _TO_A_MILLION),
    ("calc_on_order_fills", B, False), ("calc_on_every_tick", B, False),
    ("max_bars_back", I, 0),  # Automatic history size.
    ("backtest_fill_limits_assumption", I, 0, _TO_A_MILLION),
    ("default_qty_type", S, "strategy.percent_of_equity"),
    ("default_qty_value", F, 100.0, _NOT_NEGATIVE),
    ("initial_capital", F, 100000.0, _NOT_NEGATIVE), ("currency", S, CURRENCY_NONE),
    ("slippage", I, 0, NumberRange(0, 1_000_000, "PF-E5103")),
    ("commission_type", S, "strategy.commission.percent"),
    ("commission_value", F, 0.0, _NOT_NEGATIVE),
    ("process_orders_on_close", B, False), ("close_entries_rule", S, "FIFO"),
    ("margin_long", F, 100.0, NumberRange(0, code="PF-E5104")),
    ("margin_short", F, 100.0, NumberRange(0, code="PF-E5104")),
    ("explicit_plot_zorder", B, False), ("max_lines_count", I, 50),
    ("max_labels_count", I, 50), ("max_boxes_count", I, 50),
    ("calc_bars_count", I, 0), ("risk_free_rate", F, 2.0),
    ("use_bar_magnifier", B, False), ("fill_orders_on_standard_ohlc", B, False),
    ("max_polylines_count", I, 50), ("dynamic_requests", B, True),
    ("behind_chart", B, True), ("calc_on_every_history_tick", B, False),
], ret=VOID), keyword_names_verified=True)
STRATEGY_PARAMS_BY_NAME = {p.name: p for p in STRATEGY_DECLARATION.primary.params}
STRATEGY_PARAMETERS = tuple(STRATEGY_PARAMS_BY_NAME)

# PineStrategyConfig still starts with the values from before TradingView's
# September 2026 change. The constructor supplies these even when omitted.
# The quantity value applies to every sizing type (tests/fixtures/strategy_defaults).
STRATEGY_HOST_OVERRIDES = frozenset({"initial_capital", "default_qty_type", "default_qty_value"})
STRATEGY_PARAMS_BY_NAME["scale"].type_spec = SCALE_TYPE

STRATEGY_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _strat(short_name: str, *sigs: FuncSig) -> None:
    STRATEGY_FUNCTIONS[short_name] = _func(f"strategy.{short_name}", *sigs)


def _order(short_name: str, signature: FuncSig) -> None:
    STRATEGY_FUNCTIONS[short_name] = IntrinsicFunc(
        name=f"strategy.{short_name}", signatures=[signature],
        keyword_names_verified=True, keyword_migrations={"when": "PF-E2081"},
    )

# Order calls validate names against their own signature before lowering.
_order("entry", _sig([
    ("id", "series string"), ("direction", "series strategy_direction"),
    ("qty", "series float", NA, NumberRange(0, code="PF-E2098")),
    ("limit", "series float", NA), ("stop", "series float", NA),
    ("oca_name", "series string", NA), ("oca_type", "input string", NA),
    ("comment", "series string", NA), ("alert_message", "series string", NA),
    ("disable_alert", "series bool", NA),
], ret=VOID))

_order("order", _sig([
    ("id", "series string"), ("direction", "series strategy_direction"),
    ("qty", "series float", NA, _NOT_NEGATIVE),
    ("limit", "series float", NA), ("stop", "series float", NA),
    ("oca_name", "series string", NA), ("oca_type", "input string", NA),
    ("comment", "series string", NA), ("alert_message", "series string", NA),
    ("disable_alert", "series bool", NA),
], ret=VOID))

# Only these arguments are exit levels.
STRATEGY_EXIT_FIXED_PARAMS = frozenset({"profit", "loss", "limit", "stop"})
STRATEGY_EXIT_TRAILING_PARAMS = frozenset({"trail_price", "trail_points", "trail_offset"})
# In the order in which the engine's exit call takes them.
STRATEGY_EXIT_ALERT_TEXTS = ("alert_message", "alert_profit", "alert_loss", "alert_trailing")

# TradingView takes a negative qty here and drops its sign.
_order("exit", _sig([
    ("id", "series string"), ("from_entry", "series string", ""),
    ("qty", "series float", NA), ("qty_percent", "series float", NA, _PERCENT),
    ("profit", "series float", NA), ("limit", "series float", NA),
    ("loss", "series float", NA), ("stop", "series float", NA),
    ("trail_price", "series float", NA), ("trail_points", "series float", NA),
    ("trail_offset", "series float", NA),
    ("oca_name", "series string", NA),
    ("comment", "series string", NA), ("comment_profit", "series string", NA),
    ("comment_loss", "series string", NA), ("comment_trailing", "series string", NA),
    ("alert_message", "series string", NA),
    ("alert_profit", "series string", NA), ("alert_loss", "series string", NA),
    ("alert_trailing", "series string", NA), ("disable_alert", "series bool", NA),
], ret=VOID))

_order("close", _sig([
    ("id", "series string"), ("comment", "series string", NA),
    ("qty", "series float", NA, _NOT_NEGATIVE), ("qty_percent", "series float", NA, _PERCENT),
    ("alert_message", "series string", NA), ("immediately", "series bool", False),
    ("disable_alert", "series bool", NA),
], ret=VOID))

_order("close_all", _sig([
    ("comment", "series string", NA), ("alert_message", "series string", NA),
    ("immediately", "series bool", False), ("disable_alert", "series bool", NA),
], ret=VOID))

_order("cancel", _sig([("id", "series string")], ret=VOID))
_order("cancel_all", _sig([], ret=VOID))

ARRAY_NEW_PARAMETERS = ("size", "initial_value")

_strat("convert_to_account", _sig([("value", "series float")], ret=F))
_strat("convert_to_symbol", _sig([("value", "series float")], ret=F))
_strat("default_entry_qty", _sig([("fill_price", "series float")], ret=F))

# The risk rules, called through a three-part name (strategy.risk.max_drawdown).
_RISK_ALERT = ("alert_message", "simple string", NA)
STRATEGY_RISK_FUNCTIONS: dict[str, IntrinsicFunc] = {
    name: _func(f"strategy.risk.{name}", _sig(params, ret=VOID))
    for name, params in {
        "allow_entry_in": [("value", "simple string")],
        "max_cons_loss_days": [("count", "simple int"), _RISK_ALERT],
        "max_drawdown": [("value", "simple float"), ("type", "simple string"), _RISK_ALERT],
        "max_intraday_filled_orders": [("count", "simple int"), _RISK_ALERT],
        "max_intraday_loss": [("value", "simple float"), ("type", "simple string"), _RISK_ALERT],
        "max_position_size": [
            ("contracts", "simple float", None, NumberRange(0, code="PF-E2099"))],
    }.items()
}

# strategy.closedtrades / strategy.opentrades accessor surfaces are NOT
# symmetric in Pine v6. opentrades has no exit_* fields (a trade has not
# closed yet). Both lack ``direction`` (Pine has ``size`` whose sign carries
# the direction). Splitting the whitelist makes the support checker reject
# typos like ``strategy.opentrades.exit_price(0)`` that previously slipped
# through into codegen and produced trade-accessor calls the runtime does
# not implement on the open-trades side.
CLOSED_TRADE_ACCESSOR_METHODS: frozenset[str] = frozenset({
    "profit", "profit_percent", "commission",
    "entry_bar_index", "exit_bar_index", "entry_comment", "exit_comment",
    "entry_id", "exit_id", "entry_price", "exit_price", "entry_time",
    "exit_time", "size", "max_runup", "max_runup_percent",
    "max_drawdown", "max_drawdown_percent",
})
OPEN_TRADE_ACCESSOR_METHODS: frozenset[str] = frozenset({
    "profit", "profit_percent", "commission",
    "entry_bar_index", "entry_comment", "entry_id",
    "entry_price", "entry_time",
    "size", "max_runup", "max_runup_percent",
    "max_drawdown", "max_drawdown_percent",
})

def trade_accessor_type(member: str) -> PineType:
    """Pine result type shared by member analysis and row reductions."""
    if member in ("entry_bar_index", "exit_bar_index", "first_index",
                  "entry_time", "exit_time"):
        return I
    if member in ("entry_id", "exit_id", "entry_comment", "exit_comment"):
        return S
    return F


# Every accessor takes the one parameter ``trade_num``. A call that names
# it is bound to its position like the positional spelling.
TRADE_ACCESSOR_FUNCTIONS: dict[str, IntrinsicFunc] = {
    f"strategy.{side}.{method}": _func(
        f"strategy.{side}.{method}",
        _sig([("trade_num", "series int")], ret=trade_accessor_type(method)),
        keyword_names_verified=True,
    )
    for side, methods in (("closedtrades", CLOSED_TRADE_ACCESSOR_METHODS),
                          ("opentrades", OPEN_TRADE_ACCESSOR_METHODS))
    for method in sorted(methods)
}


# ============================================================================
# str.* functions
# ============================================================================

STR_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _str(short_name: str, *sigs: FuncSig,
         keyword_names_verified: bool = False) -> None:
    STR_FUNCTIONS[short_name] = _func(
        f"str.{short_name}", *sigs, keyword_names_verified=keyword_names_verified,
    )

_str("tostring",
     _sig([("value", F)], ret=S),
     _sig([("value", F), ("format", S)], ret=S))
_str("tonumber",    _sig([("string", S)], ret=F))
_str("format",      _sig([("formatString", S)], ret=S))
STR_FUNCTIONS["format"].open_ended = True  # the values that its text shows
_str("format_time", _sig([("time", I), ("format", S, NA), ("timezone", S, "")], ret=S),
     keyword_names_verified=True)
_str("length",      _sig([("string", S)], ret=I))
_str("contains",    _sig([("source", S), ("str", S)], ret=B))
_str("startswith",  _sig([("source", S), ("str", S)], ret=B))
_str("endswith",    _sig([("source", S), ("str", S)], ret=B))
_str("pos",         _sig([("source", S), ("str", S)], ret=I))
_str("substring",
     _sig([("source", S), ("begin_pos", I)], ret=S),
     _sig([("source", S), ("begin_pos", I), ("end_pos", I)], ret=S))
_str("replace",     _sig([("source", S), ("target", S), ("replacement", S), ("occurrence", I, 0)], ret=S))
_str("replace_all", _sig([("source", S), ("target", S), ("replacement", S)], ret=S))
_str("lower",       _sig([("source", S)], ret=S))
_str("upper",       _sig([("source", S)], ret=S))
_str("trim",        _sig([("source", S)], ret=S))
_str("repeat",      _sig([("source", S), ("repeat", I), ("separator", S, "")], ret=S))
_str("match",       _sig([("source", S), ("regex", S)], ret=S))
_str("split",       _sig([("string", S), ("separator", S)], ret=S,
                         result=TypeSpec.array(TypeSpec.primitive("string"))))


# ============================================================================
# map.* functions
# ============================================================================

MAP_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _map(short_name: str, *sigs: FuncSig) -> None:
    MAP_FUNCTIONS[short_name] = _func(f"map.{short_name}", *sigs)

_map("new",      _sig([], ret=F, result=TypeSpec("map")))  # Of the written types.
_map("put",      _sig([("id", F), ("key", S), ("value", F)], ret=F, result=ELEMENT))
_map("get",      _sig([("id", F), ("key", S)], ret=F, result=ELEMENT))
_map("remove",   _sig([("id", F), ("key", S)], ret=F, result=ELEMENT))
_map("contains", _sig([("id", F), ("key", S)], ret=B))
_map("size",     _sig([("id", F)], ret=I))
_map("clear",    _sig([("id", F)], ret=VOID))
_map("keys",     _sig([("id", F)], ret=F, result=TypeSpec.array(KEY)))
_map("values",   _sig([("id", F)], ret=F, result=TypeSpec.array(ELEMENT)))
_map("copy",     _sig([("id", F)], ret=F, result=SAME))
_map("put_all",  _sig([("id", F), ("id2", F)], ret=VOID))


# Scalar collection predicates. Collection storage and argument validation
# retain their TypeSpec-aware dispatch; these signatures describe Pine values
# independently of the historical C++ storage family.
ARRAY_FUNCTIONS: dict[str, IntrinsicFunc] = {
    "join": _func("array.join", _sig([("id", F), ("separator", S, "")], ret=S)),
    "includes": _func("array.includes", _sig([("id", F), ("value", F)], ret=B)),
    "every": _func("array.every", _sig([("id", F)], ret=B)),
    "some": _func("array.some", _sig([("id", F)], ret=B)),
    "sort": _func("array.sort", FuncSig(params=[
        Param("id", F),
        Param("order", S, "ascending", type_spec=TypeSpec("enum", name="sort_order")),
    ], return_type=VOID)),
    "sort_indices": _func("array.sort_indices", FuncSig(params=[
        Param("id", F),
        Param("order", S, "ascending", type_spec=TypeSpec("enum", name="sort_order")),
    ], return_type=F, result=TypeSpec.array(TypeSpec.primitive("int")))),
}

# Argument slots after the receiver for the methods with checked keywords.
CHECKED_ARRAY_METHOD_KWARGS: dict[str, list[str]] = {
    "concat": ["id2"],
    "get": ["index"],
    "set": ["index", "value"],
    "remove": ["index"],
    "percentrank": ["index"],
    "insert": ["index", "value"],
    "fill": ["value", "index_from", "index_to"],
    "slice": ["index_from", "index_to"],
    "first": [],
    "last": [],
    "pop": [],
    "shift": [],
    "sort": ["order"],
    "sort_indices": ["order"],
    "indexof": ["value"],
    "unshift": ["value"],
}
ARRAY_OPTIONAL_PARAMS: dict[str, dict[str, int | str | None]] = {
    "fill": {"index_from": 0, "index_to": None},
    "sort": {"order": None},
    "stdev": {"biased": True},
    "variance": {"biased": True},
    "covariance": {"biased": True},
    "max": {"nth": 0},
    "min": {"nth": 0},
    "join": {"separator": ""},
    # The field to search by, for an array of objects.
    **dict.fromkeys(("binary_search", "binary_search_leftmost", "binary_search_rightmost"),
                    {"sort_field": None}),
}

# Parameter order from the Pine Script v6 Reference Manual's array functions.
ARRAY_METHOD_PARAMETERS = {
    **dict.fromkeys(("abs", "avg", "clear", "copy", "median", "mode", "range",
                     "reverse", "size", "standardize", "sum"), ("id",)),
    **{name: ("id", *slots) for name, slots in CHECKED_ARRAY_METHOD_KWARGS.items()},
    **{name: tuple(func.param_names) for name, func in ARRAY_FUNCTIONS.items()},
    **dict.fromkeys(("push", "lastindexof"), ("id", "value")),
    **dict.fromkeys(("binary_search", "binary_search_leftmost", "binary_search_rightmost"),
                    ("id", "val", "sort_field")),
    **dict.fromkeys(("percentile_linear_interpolation", "percentile_nearest_rank"),
                    ("id", "percentage")),
    **dict.fromkeys(("stdev", "variance"), ("id", "biased")),
    **dict.fromkeys(("max", "min"), ("id", "nth")),
    "concat": ("id1", "id2"),
    "covariance": ("id1", "id2", "biased"),
}

MATRIX_FUNCTIONS: dict[str, IntrinsicFunc] = {
    name: _func(f"matrix.{name}", _sig([("id", F)], ret=B))
    for name in (
        "is_square", "is_identity", "is_diagonal", "is_antidiagonal",
        "is_symmetric", "is_antisymmetric", "is_triangular",
        "is_stochastic", "is_binary", "is_zero",
    )
}
MATRIX_FUNCTIONS["sort"] = _func("matrix.sort", FuncSig(params=[
    Param("id", F), Param("column", I, 0),
    Param("order", S, "ascending", type_spec=TypeSpec("enum", name="sort_order")),
], return_type=VOID))

# The results of the methods without a record above. ``matrix_overloads`` has
# those of the arithmetic, which take the second operand to tell.
_INT, _FLOAT = TypeSpec.primitive("int"), TypeSpec.primitive("float")
MATRIX_REMOVALS = {"remove_row": "row", "remove_col": "col"}
COLLECTION_RESULTS: dict[str, dict[str, TypeSpec]] = {
    "array": {
        **dict.fromkeys(("get", "first", "last", "pop", "shift", "remove"), ELEMENT),
        **dict.fromkeys(("copy", "slice", "concat"), SAME),
        **dict.fromkeys(("abs", "standardize"), TypeSpec.array(_FLOAT)),
        **dict.fromkeys(("size", "indexof", "lastindexof", "binary_search",
                         "binary_search_leftmost", "binary_search_rightmost"), _INT),
        **dict.fromkeys(("max", "min", "sum", "mode", "range", "percentile_nearest_rank"),
                        NUMBER),
        **dict.fromkeys(("avg", "median", "stdev", "variance",
                         "percentile_linear_interpolation"), MEAN),
        **dict.fromkeys(("covariance", "percentrank"), _FLOAT),
    },
    "map": {},
    "matrix": {
        "get": ELEMENT,
        **dict.fromkeys((*MATRIX_REMOVALS.values(), *MATRIX_REMOVALS), TypeSpec.array(ELEMENT)),
        **dict.fromkeys(("copy", "submatrix", "transpose", "concat"), SAME),
        **dict.fromkeys(("inv", "pinv", "eigenvectors"), TypeSpec.matrix(_FLOAT)),
        "eigenvalues": TypeSpec.array(_FLOAT),
        **dict.fromkeys(("rows", "columns", "elements_count", "rank"), _INT),
        **dict.fromkeys(("max", "min", "mode", "trace"), NUMBER),
        **dict.fromkeys(("avg", "median"), MEAN),
        "det": _FLOAT,
    },
}

# matrix.new<type>(rows, columns, initial_value): the row and column counts
# default to 0. The record exists for keyword binding only (its element type
# is the call's template argument): ``rows = 2, columns = 3`` is bound to its
# positions, a skipped count takes its default, any other keyword is refused.
MATRIX_NEW = _func(
    "matrix.new",
    _sig([("rows", I, 0), ("columns", I, 0), ("initial_value", F, NA)], ret=F),
    keyword_names_verified=True,
)


# ============================================================================
# syminfo.* functions
# ============================================================================

SYMINFO_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _syminfo_fn(short_name: str, *sigs: FuncSig) -> None:
    SYMINFO_FUNCTIONS[short_name] = _func(f"syminfo.{short_name}", *sigs)

_syminfo_fn("prefix", _sig([("symbol", S)], ret=S))
_syminfo_fn("ticker", _sig([("symbol", S)], ret=S))


# ============================================================================
# request.* calls using ordinary signature binding (security has custom rules)
# ============================================================================

REQUEST_FUNCTIONS: dict[str, IntrinsicFunc] = {
    "currency_rate": _func(
        "request.currency_rate",
        _sig([("from", S), ("to", S), ("ignore_invalid_currency", B, False)]),
    ),
}

# Requests with payload-dependent returns keep their custom registration, which
# reads the arguments in these places. The bool overload describes the value,
# without changing the numeric storage chosen by that registration.
_REQUEST_TAIL = [("gaps", PineType.UNKNOWN, NA), ("lookahead", PineType.UNKNOWN, NA),
                 ("ignore_invalid_symbol", B, False), ("currency", S, NA),
                 ("calc_bars_count", "simple int", NA)]
REQUEST_VALUE_FUNCTIONS: dict[str, IntrinsicFunc] = {
    "security": _func(
        "request.security",
        _sig([("symbol", S), ("timeframe", S), ("expression", F)] + _REQUEST_TAIL),
        _sig([("symbol", S), ("timeframe", S), ("expression", B)] + _REQUEST_TAIL, ret=B),
    ),
}
# Its value is an array, which the return type of a record can't say: a record
# of its own, for the places of its arguments only.
SECURITY_LOWER_TF = _func(
    "request.security_lower_tf",
    _sig([("symbol", S), ("timeframe", S), ("expression", F),
          ("ignore_invalid_symbol", B, False), ("currency", S, NA),
          ("ignore_invalid_timeframe", B, False), ("calc_bars_count", "simple int", NA)],
         ret=PineType.UNKNOWN),
)
# The requests that PineForge never has data for. They give na, so they are in
# no registry of values: only their arguments are held to these places.
UNSERVED_REQUESTS: dict[str, IntrinsicFunc] = {
    "economic": _func(
        "request.economic",
        _sig([("country_code", "simple string"), ("field", "simple string"),
              ("gaps", PineType.UNKNOWN, NA), ("ignore_invalid_symbol", B, False)]),
    ),
    "quandl": _func(
        "request.quandl",
        _sig([("ticker", "simple string"), ("gaps", PineType.UNKNOWN, NA),
              ("index", "simple int", 0), ("ignore_invalid_symbol", B, False)]),
    ),
    "seed": _func(
        "request.seed",
        _sig([("source", "simple string"), ("symbol", "simple string"), ("expression", F),
              ("ignore_invalid_symbol", B, False), ("calc_bars_count", "simple int", NA)]),
    ),
}


# ============================================================================
# Standalone built-in functions (no namespace)
# ============================================================================

BUILTIN_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _builtin(name: str, *sigs: FuncSig, keyword_names_verified: bool = False) -> None:
    BUILTIN_FUNCTIONS[name] = _func(
        name, *sigs, keyword_names_verified=keyword_names_verified,
    )

_builtin("na",       _sig([("x", F)], ret=B))
_builtin("nz",
         _sig([("source", F)], ret=F, type_of=("source",)),
         _sig([("source", F), ("replacement", F)], ret=F, type_of=("source", "replacement")))
_builtin("fixnan",   _sig([("source", F)], ret=F, type_of=("source",)))
# The three overloads of Pine v6 (the numeric one first: it stays the primary
# record); their parameter names are the complete keyword set.
_builtin("timestamp",
         _sig([("year", I), ("month", I), ("day", I),
               ("hour", I, 0), ("minute", I, 0), ("second", I, 0)], ret=I),
         _sig([("timezone", S), ("year", I), ("month", I), ("day", I),
               ("hour", I, 0), ("minute", I, 0), ("second", I, 0)], ret=I),
         _sig([("dateString", S)], ret=I),
         keyword_names_verified=True)
# The two offsets of time() and time_close() stand behind the timezone, behind
# the session or behind the timeframe (``time("60", -1)``). A keyword that none
# of the three names is refused. A timezone by name may leave the session out.
_BAR_OFFSETS = [("bars_back", I, 0), ("timeframe_bars_back", I, 0)]
TIME_OVERLOADS = (
    _sig([("timeframe", S), ("session", S, ""), ("timezone", S)] + _BAR_OFFSETS, ret=I),
    _sig([("timeframe", S), ("session", S)] + _BAR_OFFSETS, ret=I),
    _sig([("timeframe", S)] + _BAR_OFFSETS, ret=I),
)
_builtin("time", *TIME_OVERLOADS, keyword_names_verified=True)
_builtin("time_close", *TIME_OVERLOADS, keyword_names_verified=True)
# A call that leaves the time out takes the bar's own, as every release before 2.0.0 did.
_builtin("year",     _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("month",    _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("dayofmonth", _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("dayofweek", _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("hour",     _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("minute",   _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("second",   _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("weekofyear", _sig([("time", I, NA), ("timezone", S, "")], ret=I))
_builtin("max_bars_back", _sig([("var", F), ("num", I)], ret=VOID))
_builtin("runtime.error", _sig([("message", S)], ret=VOID), keyword_names_verified=True)

# Type casts
_builtin("int",      _sig([("x", F)], ret=I))
_builtin("float",    _sig([("x", I)], ret=F))
_builtin("bool",     _sig([("x", F)], ret=B))
_builtin("string",   _sig([("x", F)], ret=S))

# Timeframe. Without one, change and in_seconds take the chart's own.
_builtin("timeframe.change", _sig([("timeframe", "series string", NA)], ret=B),
         keyword_names_verified=True)
_builtin("timeframe.in_seconds",
         _sig([("timeframe", "series string", NA)], ret=F, result=_INT),
         keyword_names_verified=True)
_builtin("timeframe.from_seconds", _sig([("seconds", "series int")], ret=S),
         keyword_names_verified=True)

# Plain input() — overloaded on type of defval (PineScript v6)
_PLAIN = [("title", S, ""), ("tooltip", S, NA), ("inline", S, NA), ("group", S, NA),
          ("display", I, NA), ("active", B, NA)]
_builtin("input", *(_sig([("defval", _type)] + _PLAIN, ret=_type, type_of=("defval",))
                    for _type in (F, I, B, S)))


# Fixed results for namespace calls whose arguments are handled separately.
# Every ticker function gives a string, even when no bars are available for
# that kind of chart. Namespace resolution uses the same names.
TICKER_FUNCTIONS = frozenset({
    "heikinashi", "inherit", "kagi", "linebreak", "modify", "new", "pointfigure",
    "renko", "standard",
})
NAMESPACE_RESULTS = {
    **{("ticker", name): S for name in TICKER_FUNCTIONS},
    ("timeframe", "from_seconds"): BUILTIN_FUNCTIONS["timeframe.from_seconds"].primary.return_type,
}


# ============================================================================
# input.* functions
# ============================================================================

INPUT_FUNCTIONS: dict[str, IntrinsicFunc] = {}

def _input(short_name: str, *sigs: FuncSig,
           default_type: PineType | None = None, default_qualifier: str = "const") -> None:
    intrinsic = _func(f"input.{short_name}", *sigs)
    intrinsic.default_contract = InputDefaultContract(
        default_type if default_type is not None else sigs[0].params[0].pine_type,
        default_qualifier,
    )
    INPUT_FUNCTIONS[short_name] = intrinsic

# What every input ends in, in TradingView's order. input.source has ``confirm``
# last, and input.text_area has no ``inline``.
_C = [("tooltip", S, NA), ("inline", S, NA), ("group", S, NA),
      ("confirm", B, NA), ("display", I, NA), ("active", B, NA)]

for _name, _type, _step in (("int", I, 1), ("float", F, NA)):
    _head = [("defval", _type), ("title", S, "")]
    _input(_name,
           _sig(_head + [("minval", _type, NA), ("maxval", _type, NA),
                         ("step", _type, _step)] + _C, ret=_type),
           _sig(_head + [("options", _type)] + _C, ret=_type))
    INPUT_FUNCTIONS[_name].signatures[1].params[2].type_spec = TypeSpec.array(
        TypeSpec.primitive(_type.value)
    )
_input("bool",   _sig([("defval", B), ("title", S, "")] + _C, ret=B))
_input("string", _sig([("defval", S), ("title", S, ""), ("options", S, NA)] + _C, ret=S))
_input("source", _sig([("defval", F), ("title", S, "")] + _C[:3]
                      + [("display", I, NA), ("active", B, NA), ("confirm", B, NA)], ret=F),
       default_qualifier="series")
_input("color",  _sig([("defval", I), ("title", S, "")] + _C, ret=I,
                      result=TypeSpec.primitive("color")),
       default_type=PineType.COLOR)
_input("timeframe", _sig([("defval", S), ("title", S, ""), ("options", S, NA)] + _C, ret=S))
_input("session", _sig([("defval", S), ("title", S, ""), ("options", S, NA)] + _C, ret=S))
for _name in ("string", "timeframe", "session"):
    INPUT_FUNCTIONS[_name].primary.params[2].type_spec = TypeSpec.array(
        TypeSpec.primitive("string")
    )
_input("symbol", _sig([("defval", S), ("title", S, "")] + _C, ret=S))
_input("price",  _sig([("defval", F), ("title", S, "")] + _C, ret=F))
_input("time",   _sig([("defval", I), ("title", S, "")] + _C, ret=I))
_input("text_area", _sig([("defval", S), ("title", S, "")] + _C[:1] + _C[2:], ret=S))
# The erased signature uses float; the default must carry a declared enum
# identity, which the existing enum resolver checks, not a primitive proof.
_input("enum",   _sig([("defval", F), ("title", S, ""), ("options", PineType.UNKNOWN, NA)] + _C,
                      ret=I, type_of=("defval",)),
       default_type=PineType.UNKNOWN)


# ============================================================================
# The functions that only show something
# ============================================================================

# Each form in the words of Pine's own signature: its arguments in their places,
# a "?" behind one that may be left out, "..." for any number of further ones.
# The kind of a value isn't written here, so a call is asked for the names, the
# places and the needed arguments alone.
_DISPLAY_FORMS = """
alert(message, freq?)
alertcondition(condition, title?, message?)
barcolor(color, offset?, editable?, show_last?, title?, display?)
bgcolor(color, offset?, editable?, show_last?, title?, display?, force_overlay?)
box.copy(id)
box.delete(id)
box.get_bottom(id)
box.get_left(id)
box.get_right(id)
box.get_top(id)
box.new(left, top, right, bottom, border_color?, border_width?, border_style?, extend?, xloc?,
    bgcolor?, text?, text_size?, text_color?, text_halign?, text_valign?, text_wrap?,
    text_font_family?, force_overlay?, text_formatting?)
box.new(top_left, bottom_right, border_color?, border_width?, border_style?, extend?, xloc?,
    bgcolor?, text?, text_size?, text_color?, text_halign?, text_valign?, text_wrap?,
    text_font_family?, force_overlay?, text_formatting?)
box.set_bgcolor(id, color)
box.set_border_color(id, color)
box.set_border_style(id, style)
box.set_border_width(id, width)
box.set_bottom(id, bottom)
box.set_bottom_right_point(id, point)
box.set_extend(id, extend)
box.set_left(id, left)
box.set_lefttop(id, left, top)
box.set_right(id, right)
box.set_rightbottom(id, right, bottom)
box.set_text(id, text)
box.set_text_color(id, text_color)
box.set_text_font_family(id, text_font_family)
box.set_text_formatting(id, text_formatting)
box.set_text_halign(id, text_halign)
box.set_text_size(id, text_size)
box.set_text_valign(id, text_valign)
box.set_text_wrap(id, text_wrap)
box.set_top(id, top)
box.set_top_left_point(id, point)
box.set_xloc(id, left, right, xloc)
chart.point.copy(id)
chart.point.from_index(index, price)
chart.point.from_time(time, price)
chart.point.new(time, index, price)
chart.point.now(price?)
color.b(color)
color.from_gradient(value, bottom_value, top_value, bottom_color, top_color)
color.g(color)
color.new(color, transp)
color.r(color)
color.rgb(red, green, blue, transp?)
color.t(color)
fill(hline1, hline2, color?, title?, editable?, fillgaps?, display?)
fill(plot1, plot2, color?, title?, editable?, show_last?, fillgaps?, display?)
fill(plot1, plot2, top_value, bottom_value, top_color, bottom_color, title?, display?, fillgaps?,
    editable?)
hline(price, title?, color?, linestyle?, linewidth?, editable?, display?)
label.copy(id)
label.delete(id)
label.get_text(id)
label.get_x(id)
label.get_y(id)
label.new(x, y, text?, xloc?, yloc?, color?, style?, textcolor?, size?, textalign?, tooltip?,
    text_font_family?, force_overlay?, text_formatting?)
label.new(point, text?, xloc?, yloc?, color?, style?, textcolor?, size?, textalign?, tooltip?,
    text_font_family?, force_overlay?, text_formatting?)
label.set_color(id, color)
label.set_point(id, point)
label.set_size(id, size)
label.set_style(id, style)
label.set_text(id, text)
label.set_text_font_family(id, text_font_family)
label.set_text_formatting(id, text_formatting)
label.set_textalign(id, textalign)
label.set_textcolor(id, textcolor)
label.set_tooltip(id, tooltip)
label.set_x(id, x)
label.set_xloc(id, x, xloc)
label.set_xy(id, x, y)
label.set_y(id, y)
label.set_yloc(id, yloc)
line.copy(id)
line.delete(id)
line.get_price(id, x)
line.get_x1(id)
line.get_x2(id)
line.get_y1(id)
line.get_y2(id)
line.new(x1, y1, x2, y2, xloc?, extend?, color?, style?, width?, force_overlay?)
line.new(first_point, second_point, xloc?, extend?, color?, style?, width?, force_overlay?)
line.set_color(id, color)
line.set_extend(id, extend)
line.set_first_point(id, point)
line.set_second_point(id, point)
line.set_style(id, style)
line.set_width(id, width)
line.set_x1(id, x)
line.set_x2(id, x)
line.set_xloc(id, x1, x2, xloc)
line.set_xy1(id, x, y)
line.set_xy2(id, x, y)
line.set_y1(id, y)
line.set_y2(id, y)
linefill.delete(id)
linefill.get_line1(id)
linefill.get_line2(id)
linefill.new(line1, line2, color)
linefill.set_color(id, color)
log.error(message)
log.error(formatString, arg0, arg1?, ...)
log.info(message)
log.info(formatString, arg0, arg1?, ...)
log.warning(message)
log.warning(formatString, arg0, arg1?, ...)
plot(series, title?, color?, linewidth?, style?, trackprice?, histbase?, offset?, join?,
    editable?, show_last?, display?, format?, precision?, force_overlay?, linestyle?)
plotarrow(series, title?, colorup?, colordown?, offset?, minheight?, maxheight?, editable?,
    show_last?, display?, format?, precision?, force_overlay?)
plotbar(open, high, low, close, title?, color?, editable?, show_last?, display?, format?,
    precision?, force_overlay?)
plotcandle(open, high, low, close, title?, color?, wickcolor?, editable?, show_last?,
    bordercolor?, display?, format?, precision?, force_overlay?)
plotchar(series, title?, char?, location?, color?, offset?, text?, textcolor?, editable?, size?,
    show_last?, display?, format?, precision?, force_overlay?)
plotshape(series, title?, style?, location?, color?, offset?, text?, textcolor?, editable?, size?,
    show_last?, display?, format?, precision?, force_overlay?)
polyline.delete(id)
polyline.new(points, curved?, closed?, xloc?, line_color?, fill_color?, line_style?, line_width?,
    force_overlay?)
table.cell(table_id, column, row, text?, width?, height?, text_color?, text_halign?, text_valign?,
    text_size?, bgcolor?, tooltip?, text_font_family?, text_formatting?)
table.cell_set_bgcolor(table_id, column, row, bgcolor?)
table.cell_set_height(table_id, column, row, height?)
table.cell_set_text(table_id, column, row, text?)
table.cell_set_text_color(table_id, column, row, text_color?)
table.cell_set_text_font_family(table_id, column, row, text_font_family)
table.cell_set_text_formatting(table_id, column, row, text_formatting)
table.cell_set_text_halign(table_id, column, row, text_halign?)
table.cell_set_text_size(table_id, column, row, text_size?)
table.cell_set_text_valign(table_id, column, row, text_valign?)
table.cell_set_tooltip(table_id, column, row, tooltip?)
table.cell_set_width(table_id, column, row, width?)
table.clear(table_id, start_column, start_row, end_column?, end_row?)
table.delete(table_id)
table.merge_cells(table_id, start_column, start_row, end_column, end_row)
table.new(position, columns, rows, bgcolor?, frame_color?, frame_width?, border_color?,
    border_width?, force_overlay?)
table.set_bgcolor(table_id, bgcolor?)
table.set_border_color(table_id, border_color?)
table.set_border_width(table_id, border_width?)
table.set_frame_color(table_id, frame_color?)
table.set_frame_width(table_id, frame_width?)
table.set_position(table_id, position)
"""
# Of these only plot() is known to refuse a number that the script writes.
_DISPLAY_RANGES = {("plot", "linewidth"): NumberRange(1, code="PF-E2091")}


def _display_functions(forms: str) -> dict[str, IntrinsicFunc]:
    functions: dict[str, IntrinsicFunc] = {}
    # A line that begins with blanks goes on with the one before it.
    for form in forms.strip().replace("\n    ", " ").splitlines():
        name, _, arguments = form.rstrip(")").partition("(")
        written = arguments.split(", ")
        function = functions.setdefault(name, IntrinsicFunc(name=name))
        function.open_ended |= "..." in written
        function.signatures.append(FuncSig(
            params=[Param(argument.rstrip("?"), PineType.UNKNOWN,
                          NA if argument.endswith("?") else None,
                          number_range=_DISPLAY_RANGES.get((name, argument.rstrip("?"))))
                    for argument in written if argument != "..."],
            return_type=VOID))
    return functions


DISPLAY_FUNCTIONS = _display_functions(_DISPLAY_FORMS)


# Value-level inventory, including namespaces whose storage/binding has a
# dedicated implementation. The legacy arity-only lookup below deliberately
# remains separate: it cannot select a payload- or source-dependent overload.
FUNCTION_REGISTRIES = (
    TA_FUNCTIONS, MATH_FUNCTIONS, STRATEGY_FUNCTIONS, STRATEGY_RISK_FUNCTIONS,
    TRADE_ACCESSOR_FUNCTIONS, STR_FUNCTIONS, MAP_FUNCTIONS, ARRAY_FUNCTIONS,
    MATRIX_FUNCTIONS, SYMINFO_FUNCTIONS, REQUEST_FUNCTIONS, REQUEST_VALUE_FUNCTIONS,
    {"security_lower_tf": SECURITY_LOWER_TF}, BUILTIN_FUNCTIONS, INPUT_FUNCTIONS,
)


def get_value_function(name: str) -> IntrinsicFunc | None:
    """Find a builtin's declared overloads by its full Pine name."""
    short_name = name.rsplit(".", 1)[-1]
    for registry in FUNCTION_REGISTRIES:
        function = registry.get(short_name) or registry.get(name)
        if function is not None and function.name == name:
            return function
    return None


# ============================================================================
# Math constants
# ============================================================================

MATH_CONSTANTS = {
    "pi":   3.141592653589793,
    "e":    2.718281828459045,
    "phi":  1.618033988749895,
    # TradingView's number, one step below the nearest one.
    "rphi": 0.6180339887498948,
}


# ============================================================================
# Built-in variables (not functions)
# ============================================================================

@dataclass(frozen=True)
class _StorageOnlyType:
    """Legacy host representation without a proven scalar Pine type."""

    storage_type: PineType


@dataclass(frozen=True)
class SizingConstant:
    """A Pine string value and its conversion at a host sizing boundary."""

    value: str
    host_value: int
    host_name: str


# The complete strategy sizing constant class. Its numeric codes belong only
# to the host API; an ordinary expression reads the string value. TradingView
# names the three texts when it refuses another one (CE10036): the text of
# strategy.cash is not the constant's name.
STRATEGY_SIZING_CONSTANTS = {
    "strategy.fixed": SizingConstant("fixed", 0, "FIXED"),
    "strategy.percent_of_equity": SizingConstant("percent_of_equity", 1, "PERCENT_OF_EQUITY"),
    "strategy.cash": SizingConstant("cash_per_order", 2, "CASH"),
}


def _variable_storage_type(value: PineType | _StorageOnlyType | SizingConstant) -> PineType:
    if isinstance(value, _StorageOnlyType):
        return value.storage_type
    if isinstance(value, SizingConstant):
        return PineType.STRING
    return value


def _constant_declarations(namespace: str) -> dict[str, _StorageOnlyType]:
    """The rows of the constants whose name starts with ``namespace``."""
    return {
        name: _StorageOnlyType(constant.storage_type)
        for name, constant in CONSTANTS.items() if name.startswith(f"{namespace}.")
    }


BUILTIN_VARIABLES: dict[str, PineType] = {
    # Price series
    "open": F, "high": F, "low": F, "close": F, "volume": F,
    # Derived price
    "hl2": F, "hlc3": F, "hlcc4": F, "ohlc4": F,
    # Quote
    "ask": F, "bid": F,
    # Bar info
    "bar_index": I, "time": I, "time_close": I,
    "last_bar_index": I, "last_bar_time": I, "timenow": I, "time_tradingday": I,
    # Time/date (when used as variables, NOT function calls)
    "hour": I, "minute": I, "second": I,
    "dayofmonth": I, "dayofweek": I,
    "month": I, "year": I, "weekofyear": I,
    # Special
    "na": NA,
    # ta.tr as a variable
    "ta.tr": F,
    # Official no-call ta.* series variables.
    "ta.obv": F, "ta.accdist": F, "ta.nvi": F, "ta.pvi": F,
    "ta.pvt": F, "ta.wad": F, "ta.wvad": F, "ta.iii": F,
    # chart.is_* chart-type predicates (batch engine is always standard chart)
    "chart.is_standard": B,
    "chart.is_heikinashi": B,
    "chart.is_kagi": B,
    "chart.is_linebreak": B,
    "chart.is_pnf": B,
    "chart.is_range": B,
    "chart.is_renko": B,
    # Session predicates (Pine v6 HIGH — backed by pine_session_is* engine fns)
    "session.ismarket": B, "session.ispremarket": B, "session.ispostmarket": B,
    "session.isfirstbar": B, "session.isfirstbar_regular": B,
    "session.islastbar": B, "session.islastbar_regular": B,
}

# The session.* booleans (session.ismarket ... session.islastbar_regular): the
# flags a script can read at a history offset, ``session.ismarket[1]``.
SESSION_FLAG_MEMBERS = frozenset(
    name.split(".", 1)[1] for name, ptype in BUILTIN_VARIABLES.items()
    if name.startswith("session.") and ptype == B
)

# Strategy variables (read-only properties, not function calls)
_STRATEGY_VARIABLE_DECLARATIONS: dict[str, PineType | _StorageOnlyType | SizingConstant] = {
    "strategy.position_size": F,
    "strategy.position_avg_price": F,
    "strategy.position_entry_name": S,
    "strategy.equity": F,
    "strategy.initial_capital": F,
    "strategy.netprofit": F,
    "strategy.netprofit_percent": F,
    "strategy.openprofit": F,
    "strategy.openprofit_percent": F,
    "strategy.grossprofit": F,
    "strategy.grossloss": F,
    "strategy.closedtrades": I,
    "strategy.opentrades": I,
    "strategy.wintrades": I,
    "strategy.losstrades": I,
    "strategy.eventrades": I,
    "strategy.max_contracts_held_all": F,
    "strategy.max_contracts_held_long": F,
    "strategy.max_contracts_held_short": F,
    "strategy.max_drawdown": F,
    "strategy.max_drawdown_percent": F,
    "strategy.max_runup": F,
    "strategy.max_runup_percent": F,
    "strategy.avg_trade": F,
    "strategy.avg_trade_percent": F,
    "strategy.avg_winning_trade": F,
    "strategy.avg_losing_trade": F,
    "strategy.avg_winning_trade_percent": F,
    "strategy.avg_losing_trade_percent": F,
    "strategy.margin_liquidation_price": F,
    "strategy.grossprofit_percent": F,
    "strategy.grossloss_percent": F,
    "strategy.account_currency": S,
    "strategy.opentrades.capital_held": F,
    # Direction constants
    "strategy.long": _StorageOnlyType(B),
    "strategy.short": _StorageOnlyType(B),
    # Qty type constants
    **STRATEGY_SIZING_CONSTANTS,
    # strategy.commission.*, strategy.direction.*, strategy.oca.*
    **_constant_declarations("strategy"),
}
STRATEGY_VARIABLES: dict[str, PineType] = {
    name: _variable_storage_type(value)
    for name, value in _STRATEGY_VARIABLE_DECLARATIONS.items()
}

# Barstate variables
BARSTATE_VARIABLES: dict[str, PineType] = {
    "barstate.isfirst": B,
    "barstate.islast": B,
    "barstate.ishistory": B,
    "barstate.isrealtime": B,
    "barstate.isnew": B,
    "barstate.isconfirmed": B,
    "barstate.islastconfirmedhistory": B,
}

# Syminfo variables
SYMINFO_VARIABLES: dict[str, PineType] = {
    "syminfo.ticker": S,
    "syminfo.tickerid": S,
    "syminfo.basecurrency": S,
    "syminfo.currency": S,
    "syminfo.description": S,
    "syminfo.mintick": F,
    "syminfo.pointvalue": F,
    "syminfo.type": S,
    "syminfo.timezone": S,
    "syminfo.session": S,
    "syminfo.volumetype": S,
    # --- Critical fix: were silently emitting 0; now na-accept ---
    "syminfo.prefix": S,
    "syminfo.root": S,
    "syminfo.pricescale": F,
    "syminfo.minmove": F,
    # --- Read from the run's record of the symbol ---
    "syminfo.mincontract": F,
    "syminfo.current_contract": S,
    "syminfo.expiration_date": I,
    "syminfo.isin": S,
    "syminfo.sector": S,
    "syminfo.industry": S,
    # --- LOW-tier na-accepts: financial/fundamental data ---
    "syminfo.employees": F,
    "syminfo.shareholders": F,
    "syminfo.shares_outstanding_float": F,
    "syminfo.shares_outstanding_total": F,
    "syminfo.recommendations_buy": F,
    "syminfo.recommendations_buy_strong": F,
    "syminfo.recommendations_hold": F,
    "syminfo.recommendations_sell": F,
    "syminfo.recommendations_sell_strong": F,
    "syminfo.recommendations_total": F,
    "syminfo.recommendations_date": F,
    "syminfo.target_price_average": F,
    "syminfo.target_price_high": F,
    "syminfo.target_price_low": F,
    "syminfo.target_price_median": F,
    "syminfo.target_price_date": F,
    "syminfo.target_price_estimates": F,
    # --- Syminfo derivations ---
    "syminfo.main_tickerid": S,
    "syminfo.country": S,
}

# Whole numbers in Pine that the run's record of the symbol keeps as floats.
SYMINFO_WHOLE_NUMBERS = frozenset(f"syminfo.{name}" for name in (
    "employees", "shareholders", "shares_outstanding_total", "pricescale", "minmove",
    "recommendations_buy", "recommendations_buy_strong", "recommendations_hold",
    "recommendations_sell", "recommendations_sell_strong", "recommendations_total",
    "recommendations_date", "target_price_date",
))

# Timeframe variables
TIMEFRAME_VARIABLES: dict[str, PineType] = {
    "timeframe.period": S,
    "timeframe.multiplier": I,
    "timeframe.isintraday": B,
    "timeframe.isminutes": B,
    "timeframe.isseconds": B,
    "timeframe.isdaily": B,
    "timeframe.isweekly": B,
    "timeframe.ismonthly": B,
    "timeframe.isdwm": B,
    "timeframe.main_period": S,
    "timeframe.isticks": B,
}

# The built-ins whose number is never na, a function with ``()`` behind its name:
# the variable ``time`` always has a value, ``time("60", "0930-1600")`` can be na.
# Every other one that gives a whole number can answer na (``time_close``,
# ``box.get_left()``), and a read of it is a float in C++. A name left out here
# costs that conversion, one too many gives wrong numbers. What ``int``, ``nz``,
# ``math.max`` and their like give goes by their arguments, what an input gives
# by its default (``TypeInferer._whole_number_parts``). ``timestamp()`` counts a
# missing part of the date as 0. That of a text can be na and is no part of this.
NEVER_NA = frozenset({
    "bar_index", "last_bar_index", "time", "last_bar_time", "timenow",
    "year", "month", "dayofmonth", "dayofweek", "hour", "minute", "second", "weekofyear",
    "open", "high", "low", "close", "hl2", "hlc3", "hlcc4", "ohlc4",
    "timeframe.multiplier", "timeframe.in_seconds()", "timestamp()",
    "strategy.closedtrades", "strategy.opentrades",
    "strategy.wintrades", "strategy.losstrades", "strategy.eventrades",
    "str.length()",
    "array.size()", "array.indexof()", "array.lastindexof()", "array.binary_search()",
    "array.binary_search_leftmost()", "array.binary_search_rightmost()",
    "map.size()", "matrix.rows()", "matrix.columns()", "matrix.elements_count()",
})

# display.* plot_display constants
_DISPLAY_VARIABLE_DECLARATIONS = _constant_declarations("display")
DISPLAY_VARIABLES: dict[str, PineType] = {
    name: value.storage_type
    for name, value in _DISPLAY_VARIABLE_DECLARATIONS.items()
}




# ============================================================================
# TA functions that have implicit default source (1-arg overload)
# When called with fewer args than the primary signature, the source
# is implicitly `high` (for highest/pivothigh) or `low` (for lowest/pivotlow).
# ============================================================================

TA_DEFAULT_SOURCE = {
    "highest": "high",
    "lowest": "low",
    "highestbars": "high",
    "lowestbars": "low",
    "pivothigh": "high",
    "pivotlow": "low",
}


# ============================================================================
# Lookup helpers
# ============================================================================

def resolve_overload(func: IntrinsicFunc, num_args: int) -> FuncSig:
    """Pick the best matching overload for a given argument count."""
    # Try exact match first
    for sig in func.signatures:
        required = sum(1 for p in sig.params if p.default is None)
        total = len(sig.params)
        if required <= num_args <= total:
            return sig
    # Fallback to primary
    return func.primary


def merge_kwargs_to_positional(
    sig: FuncSig,
    args: list,
    kwargs: dict,
) -> list:
    """Merge positional args and kwargs into a unified positional arg list
    using the function signature's parameter names.

    Returns a list of AST nodes in positional order.
    """
    merged = list(args)
    for i, param in enumerate(sig.params):
        if param.name in kwargs:
            while len(merged) <= i:
                merged.append(None)
            if i >= len(args) or merged[i] is None:
                merged[i] = kwargs[param.name]
    # Trim trailing Nones
    while merged and merged[-1] is None:
        merged.pop()
    return merged


def get_intrinsic(namespace: str | None, func_name: str) -> IntrinsicFunc | None:
    """Look up a registry record and its keyword-name validation policy."""
    registry = {
        "ta": TA_FUNCTIONS,
        "math": MATH_FUNCTIONS,
        "strategy": STRATEGY_FUNCTIONS,
        "strategy.risk": STRATEGY_RISK_FUNCTIONS,
        "str": STR_FUNCTIONS,
        "input": INPUT_FUNCTIONS,
        "map": MAP_FUNCTIONS,
        "syminfo": SYMINFO_FUNCTIONS,
        "request": REQUEST_FUNCTIONS,
        "array": ARRAY_FUNCTIONS,
        "matrix": MATRIX_FUNCTIONS,
        None: BUILTIN_FUNCTIONS,
    }.get(namespace)
    record = registry.get(func_name) if registry is not None else None
    if record is None and namespace is None:
        # The trade accessors are called through a three-part name
        # (strategy.closedtrades.profit), so no namespace holds them: their
        # records are keyed by the whole dotted name and found here.
        record = TRADE_ACCESSOR_FUNCTIONS.get(func_name)
    if record is None and namespace == "request":
        # request.security keeps its custom binder; its value-level record is
        # reachable here too. These records declare no verified keyword names,
        # so every keyword check treats them as it treated an unknown call.
        record = REQUEST_VALUE_FUNCTIONS.get(func_name)
    return record


def method_result(kind: str, method: str) -> TypeSpec | None:
    """What a method of an array, a map or a matrix gives, whatever the
    collection holds: ``ELEMENT``, ``KEY`` and the like stand for the rest."""
    if kind not in COLLECTION_RESULTS:
        return None
    record = get_intrinsic(kind, method)
    return COLLECTION_RESULTS[kind].get(method) if record is None else record.primary.value_type


def pine_collection_result(kind: str, method: str, element: TypeSpec) -> TypeSpec | None:
    """Results that Pine types by the element even though we keep floats.

    A rank can have a fraction even when it selects an int parameter. Other
    methods, including covariance, follow the ordinary result rules.
    """
    if kind == "array":
        if method == "percentrank":
            return element
        if method in ("abs", "standardize"):
            return TypeSpec.array(element)
    elif kind == "matrix":
        if method == "det":
            return element
        if method == "eigenvalues":
            return TypeSpec.array(element)
        if method in ("inv", "pinv", "eigenvectors"):
            return TypeSpec.matrix(element)
    return None


def collection_result(collection: TypeSpec | None, method: str) -> TypeSpec | None:
    """What a method gives for one collection, None for a number that is
    worked out of its elements."""
    def told(result: TypeSpec | None) -> TypeSpec | None:
        if result is None or result in (NUMBER, MEAN):
            return None
        if result == SAME:
            return collection
        if result == ELEMENT:
            return collection.element or collection.value
        if result == KEY:
            return collection.key
        if result.kind != "array":
            return result
        element = told(result.element)
        return None if element is None else TypeSpec.array(element)

    return None if collection is None else told(method_result(collection.kind, method))


def get_param_names(namespace: str | None, func_name: str) -> list[str] | None:
    """Get parameter names for a function (for kwargs resolution).

    Returns None if the function is not a known intrinsic.
    """
    if namespace == "ta" and func_name in TA_FUNCTIONS:
        return TA_FUNCTIONS[func_name].param_names
    if namespace == "math" and func_name in MATH_FUNCTIONS:
        return MATH_FUNCTIONS[func_name].param_names
    if namespace == "strategy" and func_name in STRATEGY_FUNCTIONS:
        return STRATEGY_FUNCTIONS[func_name].param_names
    if namespace == "str" and func_name in STR_FUNCTIONS:
        return STR_FUNCTIONS[func_name].param_names
    if namespace == "input" and func_name in INPUT_FUNCTIONS:
        return INPUT_FUNCTIONS[func_name].param_names
    if namespace == "map" and func_name in MAP_FUNCTIONS:
        return MAP_FUNCTIONS[func_name].param_names
    if namespace == "syminfo" and func_name in SYMINFO_FUNCTIONS:
        return SYMINFO_FUNCTIONS[func_name].param_names
    if namespace == "request" and func_name in REQUEST_FUNCTIONS:
        return REQUEST_FUNCTIONS[func_name].param_names
    if namespace is None and func_name in BUILTIN_FUNCTIONS:
        return BUILTIN_FUNCTIONS[func_name].param_names
    return None


def get_return_type(namespace: str | None, func_name: str,
                    num_args: int = 0) -> PineType:
    """Get return type for a function call."""
    func = None
    if namespace == "ta":
        func = TA_FUNCTIONS.get(func_name)
    elif namespace == "math":
        func = MATH_FUNCTIONS.get(func_name)
    elif namespace == "strategy":
        func = STRATEGY_FUNCTIONS.get(func_name)
    elif namespace == "str":
        func = STR_FUNCTIONS.get(func_name)
    elif namespace == "input":
        func = INPUT_FUNCTIONS.get(func_name)
    elif namespace == "map":
        func = MAP_FUNCTIONS.get(func_name)
    elif namespace == "syminfo":
        func = SYMINFO_FUNCTIONS.get(func_name)
    elif namespace == "request":
        func = REQUEST_FUNCTIONS.get(func_name)
    elif namespace is None:
        func = BUILTIN_FUNCTIONS.get(func_name)

    if func is None:
        return NAMESPACE_RESULTS.get((namespace, func_name), PineType.UNKNOWN)
    sig = resolve_overload(func, num_args)
    return sig.return_type


def is_intrinsic_function(namespace: str | None, func_name: str) -> bool:
    """Check if a function is a known TradingView intrinsic."""
    if namespace == "ta":
        return func_name in TA_FUNCTIONS
    if namespace == "math":
        return func_name in MATH_FUNCTIONS
    if namespace == "strategy":
        return func_name in STRATEGY_FUNCTIONS
    if namespace == "str":
        return func_name in STR_FUNCTIONS
    if namespace == "input":
        return func_name in INPUT_FUNCTIONS
    if namespace == "map":
        return func_name in MAP_FUNCTIONS
    if namespace == "syminfo":
        return func_name in SYMINFO_FUNCTIONS
    if namespace == "request":
        return func_name in REQUEST_FUNCTIONS
    if namespace is None:
        return func_name in BUILTIN_FUNCTIONS
    return False


def _variable_declaration(
    namespace: str | None, name: str,
) -> PineType | _StorageOnlyType | SizingConstant:
    if namespace is None:
        return BUILTIN_VARIABLES.get(name, PineType.UNKNOWN)
    full = f"{namespace}.{name}"
    for table in (
        _STRATEGY_VARIABLE_DECLARATIONS, BARSTATE_VARIABLES, SYMINFO_VARIABLES,
        TIMEFRAME_VARIABLES, BUILTIN_VARIABLES, _DISPLAY_VARIABLE_DECLARATIONS,
    ):
        if full in table:
            return table[full]
    return PineType.UNKNOWN


def get_variable_type(namespace: str | None, name: str) -> PineType:
    """Return a builtin's legacy storage type, not an operator-domain proof."""
    return _variable_storage_type(_variable_declaration(namespace, name))


def get_sizing_constant(namespace: str | None, name: str) -> SizingConstant | None:
    """Return a sizing constant's Pine value and host conversion together."""
    return STRATEGY_SIZING_CONSTANTS.get(f"{namespace}.{name}")


def get_variable_type_spec(
    namespace: str | None, name: str,
) -> TypeSpec | None:
    """Return a builtin variable's semantic Pine type specification.

    The variable tables also serve storage and lowering consumers, so this
    lookup carries only the semantic facts that are safe for operator proofs.
    """
    declaration = _variable_declaration(namespace, name)
    if isinstance(declaration, _StorageOnlyType):
        return None
    primitive = _variable_storage_type(declaration)
    if primitive in (PineType.UNKNOWN, PineType.VOID):
        return None
    return TypeSpec.primitive(primitive.value)
