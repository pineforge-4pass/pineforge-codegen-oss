"""The types that one Pine value can have, and how the C++ holds each.

An array, a matrix, a map, a tuple and a request read this one table, so a
type that one of them holds the others hold too. The script's own types are
objects of their own C++ types (``_udt_handle_cpp_type``), and an enum of the
script lies in a collection as ``ENUM_ELEMENT``.
"""

from typing import NamedTuple

from ..symbols import PineType
from .tables import DRAWING_TYPE_TO_CPP


class ValueType(NamedTuple):
    """The C++ type of a value, the text of a missing one, and the number that
    a map writes a key of this type as (map_keys.py). Without a number a type
    is no key: a text is one as it is, and two objects do not compare."""

    cpp: str
    missing: str
    key: str | None = None


VALUE_TYPES: dict[str, ValueType] = {
    "float": ValueType("double", "na<double>()", "double"),
    # A place that holds times widens it (``int64`` of a ``TypeSpec``).
    "int": ValueType("int", "na<int>()", "int64_t"),
    "bool": ValueType("bool", "false", "bool"),
    "string": ValueType("std::string", "na<std::string>()"),
    "color": ValueType("int64_t", "na<int64_t>()", "int64_t"),
    **{name: ValueType(cpp, f"{cpp}{{}}") for name, cpp in DRAWING_TYPE_TO_CPP.items()},
    # The C++ has no table. A collection holds a number in its place, and with
    # it keeps its size and its order.
    "table": ValueType("double", "na<double>()"),
}
# The place of a member in its enum, in a number that can be na.
ENUM_ELEMENT = ValueType("double", "na<double>()", "double")

# The engine asks of an object that a map holds whether its bytes are all that
# is to be put back with the map (MapReferenceValue in pineforge/map.hpp). They
# are for a drawing, which is a number of one in its own store, and for a point.
MAP_DRAWING_VALUE_CPP = (
    "template <> struct pineforge::detail::MapReferenceValue<@VALUE@> : std::true_type {};")

_HELD_AS_ITSELF = frozenset({PineType.BOOL, PineType.STRING, PineType.COLOR})


def requested_value(kind: PineType) -> ValueType:
    """How a request holds a value of this kind. A number is a float there,
    and so is a value whose kind is not known."""
    return VALUE_TYPES[kind.value if kind in _HELD_AS_ITSELF else "float"]
