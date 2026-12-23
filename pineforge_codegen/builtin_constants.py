"""Pine builtin constants: semantic types and exact scalar values.

Visual arguments can be omitted by a renderer without changing the values of
the constants themselves. Nominal builtin enums keep their identity even when
the runtime adapter stores their payload in a primitive C++ type.
"""

from dataclasses import dataclass

from .symbols import PineType, TypeSpec


# Previously accepted drawing options used their written member as storage.
DRAWING_OPTION_SPELLING = "pf_drawing_option_spelling"

# Each request takes one of these field names and has a default field.
# Holding the name itself doesn't read any data.
RECORDED_FIELDS = {
    "earnings": (("actual", "estimate", "standardized"), "actual"),
    "dividends": (("gross", "net"), "gross"),
    "splits": (("denominator", "numerator"), "denominator"),
}

DRAWING_OPTION_VALUES = {
    "font": {"family_default": "default", "family_monospace": "monospace"},
    "location": {
        "abovebar": "abovebar", "belowbar": "belowbar", "absolute": "absolute",
        "top": "top", "bottom": "bottom",
    },
    "text": {
        "align_left": "left", "align_center": "center", "align_right": "right",
        "align_top": "top", "align_bottom": "bottom",
        "wrap_none": "none", "wrap_auto": "auto",
    },
}

STRING_CONSTANT_VALUES = {
    "adjustment": {name: name for name in ("none", "splits", "dividends")},
    **{namespace: {name: name for name in fields}
       for namespace, (fields, _) in RECORDED_FIELDS.items()},
    **DRAWING_OPTION_VALUES,
    # Drawing options travel as strings until the arena call, including
    # through aliases, function parameters and conditional expressions.
    "xloc": {name: name for name in ("bar_index", "bar_time")},
    "yloc": {name: name for name in ("price", "abovebar", "belowbar")},
    "extend": {name: name for name in ("none", "left", "right", "both")},
    "size": {name: name for name in ("auto", "tiny", "small", "normal", "large", "huge")},
    "position": {
        f"{vertical}_{horizontal}": f"{vertical}_{horizontal}"
        for vertical in ("top", "middle", "bottom")
        for horizontal in ("left", "center", "right")
    },
    "line": {
        "style_solid": "sol", "style_dotted": "dot", "style_dashed": "dsh",
        "style_arrow_left": "al", "style_arrow_right": "ar", "style_arrow_both": "ab",
    },
    "label": {
        "style_none": "n", "style_xcross": "xcr", "style_cross": "cr",
        "style_triangleup": "tup", "style_triangledown": "tdn", "style_flag": "flg",
        "style_circle": "cir", "style_arrowup": "aup", "style_arrowdown": "adn",
        "style_label_up": "lup", "style_label_down": "ldn",
        "style_label_left": "llf", "style_label_right": "lrg",
        "style_label_lower_left": "llwlf", "style_label_lower_right": "llwrg",
        "style_label_upper_left": "luplf", "style_label_upper_right": "luprg",
        "style_label_center": "lcn", "style_square": "sq",
        "style_diamond": "dia", "style_text_outline": "to",
    },
    "shape": {
        "arrowdown": "shape_arrow_down", "arrowup": "shape_arrow_up",
        "circle": "shape_circle", "cross": "shape_cross", "diamond": "shape_diamond",
        "flag": "shape_flag", "labeldown": "shape_label_down", "labelup": "shape_label_up",
        "square": "shape_square", "triangledown": "shape_triangle_down",
        "triangleup": "shape_triangle_up", "xcross": "shape_xcross",
    },
}

# The member name is the storage key. Its Pine type belongs to the member,
# not the namespace: plot has two types and text also has string members.
ENUM_CONSTANT_VALUES = {
    "order": dict.fromkeys(("ascending", "descending"), "sort_order"),
    "plot": {
        **dict.fromkeys((
            "style_line", "style_linebr", "style_stepline", "style_steplinebr",
            "style_stepline_diamond", "style_histogram", "style_cross",
            "style_area", "style_areabr", "style_columns", "style_circles",
        ), "plot_style"),
        **dict.fromkeys(("linestyle_solid", "linestyle_dashed", "linestyle_dotted"),
                        "plot_linestyle"),
    },
    "hline": dict.fromkeys(("style_solid", "style_dashed", "style_dotted"), "hline_style"),
    "scale": dict.fromkeys(("left", "right", "none"), "scale_type"),
    "text": dict.fromkeys(("format_none", "format_bold", "format_italic"), "text_format"),
}

# Storage is an adapter detail, not an implicit Pine conversion to string.
BUILTIN_ENUM_STORAGE = {
    name: PineType.STRING
    for members in ENUM_CONSTANT_VALUES.values() for name in members.values()
}


def is_builtin_enum(spec: TypeSpec | None) -> bool:
    return (spec is not None and spec.kind == "enum"
            and spec.name in BUILTIN_ENUM_STORAGE)


def contains_builtin_enum(spec: TypeSpec | None) -> bool:
    if spec is None:
        return False
    return is_builtin_enum(spec) or any(
        contains_builtin_enum(child) for child in (spec.element, spec.key, spec.value)
    )


@dataclass(frozen=True)
class BuiltinConstant:
    type_spec: TypeSpec
    value: str

    @property
    def storage_type(self) -> PineType:
        if is_builtin_enum(self.type_spec):
            return BUILTIN_ENUM_STORAGE[self.type_spec.name]
        return PineType.STRING


def builtin_constant(namespace: str, member: str) -> BuiltinConstant | None:
    values = STRING_CONSTANT_VALUES.get(namespace, {})
    if member in values:
        return BuiltinConstant(TypeSpec.primitive("string"), values[member])
    type_name = ENUM_CONSTANT_VALUES.get(namespace, {}).get(member)
    if type_name is not None:
        return BuiltinConstant(TypeSpec("enum", name=type_name), member)
    return None


# Indicators read as variables, without a call.
TA_PROPERTY_INDICATORS = frozenset({
    "obv", "accdist", "nvi", "pvi", "pvt", "wad", "wvad", "iii", "vwap",
})


def is_namespace_value(namespace: str, member: str) -> bool:
    """Does the namespace declare this name as a constant or a variable, or
    as a namespace below it, as ``chart.point``?"""
    from . import signatures as sigs
    from .codegen.constant_values import _STRING_INPUT_CONSTANT_MEMBERS
    from .codegen.strategy_declaration import _NAMED_CONSTANTS
    from .codegen.tables import NAMESPACE_CONSTANTS
    from .color_constants import COLOR_CONSTANT_VALUES
    from .drawing_all import DRAWING_ALL_KINDS
    from .support_checker import COSMETIC_MEMBERS

    # constant_value also handles open-ended spellings such as format.*.
    # Only an actual member, such as format.price, can hide an object field.
    return (
        sigs.is_intrinsic_variable(namespace, member)
        or (namespace, member) == ("chart", "point")
        or (namespace, member) in COSMETIC_MEMBERS  # chart.bg_color
        or builtin_constant(namespace, member) is not None
        or member in NAMESPACE_CONSTANTS.get(namespace, ())
        or member in _STRING_INPUT_CONSTANT_MEMBERS.get(namespace, ())
        or f"{namespace}.{member}" in _NAMED_CONSTANTS
        or namespace == "ta" and member in TA_PROPERTY_INDICATORS
        or namespace == "color" and member in COLOR_CONSTANT_VALUES
        or member == "all" and (namespace in DRAWING_ALL_KINDS or namespace == "table")
    )


def constant_value(namespace: str, member: str) -> BuiltinConstant | None:
    """Type and payload of a constant where the support checker admits it."""
    if namespace in {"currency", "format"}:
        return BuiltinConstant(TypeSpec.primitive("string"), member)
    return builtin_constant(namespace, member)
