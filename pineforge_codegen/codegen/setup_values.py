"""Shared parts of an expression evaluated before the first bar."""

from dataclasses import replace

from ..ast_nodes import ASTNode, Identifier
from ..limits import child_field_names, syntax_children
from .constant_fold import fold_constant_binding
from .run_stops import TEXT_UNIT_LIMIT


def _parts(gen, root):
    """Name repeated subexpressions of a large expansion, children first.

    The expander shares the value of a declaration, never two separate
    calls that happen to look alike. Keep small expansions inline so the
    ordinary visitor can still see literals and fold them as before.
    """
    counts = {}
    sizes = {}

    def size(node):
        key = id(node)
        counts[key] = counts.get(key, 0) + 1
        if key not in sizes:
            sizes[key] = 1 + sum(size(child) for child in syntax_children(node))
        return sizes[key]

    if size(root) <= 256 or not any(count > 1 for count in counts.values()):
        return {}, root

    names = {}
    values = {}

    def split(node):
        if isinstance(node, (list, tuple)):
            items = type(node)(split(item) for item in node)
            return node if all(a is b for a, b in zip(items, node)) else items
        if isinstance(node, dict):
            items = {key: split(item) for key, item in node.items()}
            return node if all(items[key] is item for key, item in node.items()) else items
        if not isinstance(node, ASTNode) or sizes[id(node)] == 1:
            return node
        key = id(node)
        if key in names:
            return names[key]
        changes = {}
        for field in child_field_names(type(node)):
            if field != "callee":
                child = getattr(node, field)
                value = split(child)
                if value is not child:
                    changes[field] = value
        value = replace(node, **changes) if changes else node
        if counts[key] == 1:
            return value
        name = f"_pf_len_{len(values)}"
        while name in gen._safe_name_bound or name in gen._length_constants:
            name += "_"
        values[name] = value
        names[key] = Identifier(name=name, loc=node.loc)
        return names[key]

    result = split(root)
    return values, result


def setup_cpp(gen, root):
    """Render the same scalar once for all the reads of its declaration."""
    constants, result = _parts(gen, root)
    if not constants:
        return gen._visit_expr(result)
    previous = gen._length_constants
    gen._length_constants = dict(previous)
    lines = []
    try:
        for name, expr in constants.items():
            kind = gen._infer_type(expr)
            text = gen._coerce_int_slot(gen._visit_expr(expr), expr, kind)
            lines.append(f"const {kind} {name} = {text};")
            gen._length_constants[name] = kind
        return f"([&]() {{ {' '.join(lines)} return {gen._visit_expr(result)}; }}())"
    finally:
        gen._length_constants = previous


def setup_text(gen, root):
    """Prove a fixed timeframe without spelling out the paths to its names."""
    constants, result = _parts(gen, root)
    resolver = gen._visual_constants()
    if not constants:
        return resolver.held_text(result)
    known = {}
    for name, expr in constants.items():
        folded = fold_constant_binding(expr, known, resolver.constants)
        if folded is None:
            return None
        # An overlong string stops at the join in the run. It never reaches
        # registration as a resolution to parse.
        if isinstance(folded.value, str) and len(folded.value) > TEXT_UNIT_LIMIT:
            return None
        known[name] = folded
    folded = fold_constant_binding(result, known, resolver.constants)
    if (folded is not None and isinstance(folded.value, str)
            and len(folded.value) <= TEXT_UNIT_LIMIT):
        return folded.value
    return None
