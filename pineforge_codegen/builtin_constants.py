"""Pine's builtin constants: one table of every constant's type and value.

A constant is a value like any other. It may stand wherever a value of its
type may stand: in a variable, an array, a field, a parameter, a comparison,
the options of an input. Every pass reads its type and its value here.

Colors and the numbers of ``math`` have tables of their own
(``color_constants.py``, ``signatures.MATH_CONSTANTS``). The sizing constants
of a strategy stand with the numbers that the host takes for them
(``signatures.STRATEGY_SIZING_CONSTANTS``).
"""

from dataclasses import dataclass

from .symbols import PineType, TypeSpec


@dataclass(frozen=True)
class BuiltinConstant:
    type_spec: TypeSpec
    value: str | int

    @property
    def storage_type(self) -> PineType:
        """The type that carries the value in the program. It converts nothing:
        a constant of a type of its own does not fit where a text is asked."""
        return PineType.STRING if isinstance(self.value, str) else PineType.INT


_TEXT = TypeSpec.primitive("string")
_NUMBER = TypeSpec.primitive("int")


def _own_type(name: str) -> TypeSpec:
    """A type that builtin constants alone have. Its values can be held, passed
    and compared with each other, and with nothing else, so a script never sees
    what stands for one. The blank in the name keeps the type apart from an
    enum that the script declares."""
    return TypeSpec("enum", name=f"const {name}")


def _named(*members: str) -> dict[str, str]:
    """Members whose value is their own name."""
    return {member: member for member in members}


SCALE_TYPE = _own_type("scale_type")
_ON_OFF_INHERIT = {"on": 1, "off": 0, "inherit": 2}
# Each display destination occupies one bit. Adding distinct destinations
# forms their union, so subtracting a member of the set clears only its bit.
_DISPLAY = {"none": 0, "data_window": 1, "pane": 2, "status_line": 4,
            "price_scale": 8, "pine_screener": 16}

# The name before the last dot, the type, and the value of each member.
_GROUPS = (
    ("adjustment", _TEXT, _named("none", "splits", "dividends")),
    # A TradingView tape spells the three as order comments.
    ("alert", _TEXT, {
        "freq_all": "all", "freq_once_per_bar": "once_per_bar",
        "freq_once_per_bar_close": "once_per_bar_close",
    }),
    ("currency", _TEXT, _named(
        "AED", "ARS", "AUD", "BDT", "BHD", "BRL", "BTC", "CAD", "CHF", "CLP",
        "CNY", "COP", "CZK", "DKK", "EGP", "ETH", "EUR", "GBP", "HKD", "HUF",
        "IDR", "ILS", "INR", "ISK", "JPY", "KES", "KRW", "KWD", "LKR", "MAD",
        "MXN", "MYR", "NGN", "NOK", "NONE", "NZD", "PEN", "PHP", "PKR", "PLN",
        "QAR", "RON", "RSD", "RUB", "SAR", "SEK", "SGD", "THB", "TND", "TRY",
        "TWD", "USD", "USDT", "VES", "VND", "ZAR",
    )),
    ("format", _TEXT, _named("inherit", "price", "volume", "percent", "mintick")),
    ("session", _TEXT, _named("regular", "extended")),
    # The texts TradingView names when it refuses another one (CE10036).
    ("strategy.commission", _TEXT, _named(
        "percent", "cash_per_contract", "cash_per_order")),
    ("strategy.direction", _TEXT, _named("all", "long", "short")),
    ("strategy.oca", _TEXT, {
        "none": "NONE", "cancel": "ONE_CANCEL_OTHERS", "reduce": "REDUCE_SIZE",
    }),
    # Drawing options travel as strings until the arena call, including
    # through aliases, function parameters and conditional expressions.
    ("xloc", _TEXT, {"bar_index": "bi", "bar_time": "bt"}),
    ("yloc", _TEXT, {"price": "pr", "abovebar": "ab", "belowbar": "bl"}),
    ("extend", _TEXT, {"none": "n", "left": "l", "right": "r", "both": "b"}),
    ("size", _TEXT, _named("auto", "tiny", "small", "normal", "large", "huge")),
    ("position", _TEXT, _named(*(
        f"{vertical}_{horizontal}"
        for vertical in ("top", "middle", "bottom")
        for horizontal in ("left", "center", "right")
    ))),
    ("line", _TEXT, {
        "style_solid": "sol", "style_dotted": "dot", "style_dashed": "dsh",
        "style_arrow_left": "al", "style_arrow_right": "ar", "style_arrow_both": "ab",
    }),
    ("label", _TEXT, {
        "style_none": "n", "style_xcross": "xcr", "style_cross": "cr",
        "style_triangleup": "tup", "style_triangledown": "tdn", "style_flag": "flg",
        "style_circle": "cir", "style_arrowup": "aup", "style_arrowdown": "adn",
        "style_label_up": "lup", "style_label_down": "ldn",
        "style_label_left": "llf", "style_label_right": "lrg",
        "style_label_lower_left": "llwlf", "style_label_lower_right": "llwrg",
        "style_label_upper_left": "luplf", "style_label_upper_right": "luprg",
        "style_label_center": "lcn", "style_square": "sq",
        "style_diamond": "dia", "style_text_outline": "to",
    }),
    ("shape", _TEXT, {
        "arrowdown": "shape_arrow_down", "arrowup": "shape_arrow_up",
        "circle": "shape_circle", "cross": "shape_cross", "diamond": "shape_diamond",
        "flag": "shape_flag", "labeldown": "shape_label_down", "labelup": "shape_label_up",
        "square": "shape_square", "triangledown": "shape_triangle_down",
        "triangleup": "shape_triangle_up", "xcross": "shape_xcross",
    }),
    ("font", _TEXT, {"family_default": "default", "family_monospace": "monospace"}),
    ("text", _TEXT, {
        "align_left": "left", "align_center": "center", "align_right": "right",
        "align_top": "top", "align_bottom": "bottom",
        "wrap_none": "none", "wrap_auto": "auto",
    }),
    ("text", _own_type("text_format"), _named(
        "format_none", "format_bold", "format_italic")),
    ("location", _TEXT, {
        "abovebar": "AboveBar", "belowbar": "BelowBar",
        "top": "Top", "bottom": "Bottom", "absolute": "Absolute",
    }),
    ("dividends", _TEXT, {"gross": "dividends_gross", "net": "dividends_net"}),
    ("earnings", _TEXT, {
        "actual": "earnings_actual", "estimate": "earnings_estimate",
        "standardized": "earnings_standardized",
    }),
    ("splits", _TEXT, {
        "denominator": "splits_denominator", "numerator": "splits_numerator",
    }),
    ("hline", _own_type("hline_style"), _named(
        "style_solid", "style_dotted", "style_dashed")),
    ("order", TypeSpec("enum", name="sort_order"), _named("ascending", "descending")),
    ("plot", _own_type("plot_style"), _named(
        "style_line", "style_linebr", "style_stepline", "style_steplinebr",
        "style_stepline_diamond", "style_histogram", "style_cross", "style_area",
        "style_areabr", "style_columns", "style_circles",
    )),
    ("plot", _own_type("plot_line_style"), _named(
        "linestyle_solid", "linestyle_dotted", "linestyle_dashed")),
    ("scale", SCALE_TYPE, _named("left", "right", "none")),
    ("backadjustment", _NUMBER, _ON_OFF_INHERIT),
    ("barmerge", _NUMBER, {
        "gaps_on": 1, "gaps_off": 0, "lookahead_on": 1, "lookahead_off": 0,
    }),
    # Sunday is the first day.
    ("dayofweek", _NUMBER, {
        "sunday": 1, "monday": 2, "tuesday": 3, "wednesday": 4,
        "thursday": 5, "friday": 6, "saturday": 7,
    }),
    ("display", _NUMBER, {**_DISPLAY, "all": sum(_DISPLAY.values())}),
    ("settlement_as_close", _NUMBER, _ON_OFF_INHERIT),
)

# "size.small" -> its type and its value.
CONSTANTS = {
    f"{group}.{member}": BuiltinConstant(type_spec, value)
    for group, type_spec, members in _GROUPS
    for member, value in members.items()
}
# "size" -> the values of its members.
CONSTANT_GROUPS: dict[str, dict[str, str | int]] = {}
for _group, _type_spec, _members in _GROUPS:
    CONSTANT_GROUPS.setdefault(_group, {}).update(_members)

# How the program carries a type that builtin constants alone have.
BUILTIN_ENUM_STORAGE = {
    constant.type_spec.name: constant.storage_type
    for constant in CONSTANTS.values() if constant.type_spec.kind == "enum"
}


def constant_value(group: str, member: str) -> BuiltinConstant | None:
    """The constant ``group.member``, None where the group has no such member."""
    return CONSTANTS.get(f"{group}.{member}")


def is_builtin_enum(spec: TypeSpec | None) -> bool:
    return (spec is not None and spec.kind == "enum"
            and spec.name in BUILTIN_ENUM_STORAGE)


def contains_builtin_enum(spec: TypeSpec | None) -> bool:
    if spec is None:
        return False
    return is_builtin_enum(spec) or any(
        contains_builtin_enum(child) for child in (spec.element, spec.key, spec.value)
    )


# Indicators read as variables, without a call.
TA_PROPERTY_INDICATORS = frozenset({
    "obv", "accdist", "nvi", "pvi", "pvt", "wad", "wvad", "iii", "vwap",
})


def is_constant(namespace: str, member: str) -> bool:
    """Is this name a constant, whichever table holds it?"""
    from .codegen.strategy_declaration import _NAMED_CONSTANTS
    from .color_constants import COLOR_CONSTANT_VALUES

    return (f"{namespace}.{member}" in _NAMED_CONSTANTS
            or namespace == "color" and member in COLOR_CONSTANT_VALUES)


def is_namespace_value(namespace: str, member: str) -> bool:
    """Does the namespace declare this name as a constant or a variable, or
    as a namespace below it, as ``chart.point``?"""
    from . import signatures as sigs
    from .drawing_all import DRAWING_ALL_KINDS
    from .support_checker import COSMETIC_MEMBERS

    return (
        is_constant(namespace, member)
        or sigs.get_variable_type(namespace, member) != PineType.UNKNOWN
        or (namespace, member) == ("chart", "point")
        or (namespace, member) in COSMETIC_MEMBERS  # chart.bg_color
        or namespace == "ta" and member in TA_PROPERTY_INDICATORS
        or member == "all" and (namespace in DRAWING_ALL_KINDS or namespace == "table")
    )
