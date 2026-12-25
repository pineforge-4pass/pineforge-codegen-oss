"""Ask how far a script grows before the analyzer copies or follows it.

A part is one node of the syntax tree, and ``TimeBudget.expand`` refuses a
script that grows past its limit. The state of an indicator is copied for each
further call of the function that holds it, and a request holds the value of a
global name once for each read of the name: both multiply along a chain.
"""

from __future__ import annotations

from ..ast_nodes import ASTNode, FuncCall, Identifier
from ..errors import Phase
from ..limits import iter_ast_nodes
from ..security_contexts import GLOBAL_ANNOTATION


def clone_owned_by(analyzer, states: list, name: str, owner: str | None) -> int | None:
    """The place in ``states`` of the first one called ``name``, if it is
    ``owner``'s.

    The places are kept, as the lists only ever get longer: a search through
    all states for each copy takes the square of their number."""
    if owner is None:
        return None
    kept = analyzer.__dict__.setdefault("_clone_places", {})
    seen, places = kept.get(id(states), (0, {}))
    for index in range(seen, len(states)):
        places.setdefault(states[index].member_name, index)
    kept[id(states)] = (len(states), places)
    index = places.get(name)
    return index if index is not None and states[index].owner_func == owner else None


def count_state_copies(analyzer, func_name: str, func_def, states: list, indices: list[int],
                       cs_idx: int, owner: str | None, *made: dict | None) -> None:
    """Ask for the copies of ``indices`` that one more call of a function takes,
    before the first is made. ``made`` and ``owner`` may hold some already."""
    budget = analyzer._budget
    if budget is None:
        return
    budget.expand(sum(
        budget.size(states[i].node) for i in indices
        if all(not known or known.get(i) is None for known in made)
        and clone_owned_by(analyzer, states, f"{states[i].member_name}_cs{cs_idx}", owner) is None
    ), func_def.loc, Phase.ANALYZER, func_name)


def ask_request_growth(analyzer, payload: ASTNode) -> None:
    """Refuse a request whose expression is too large to follow.

    Names built from each other multiply with every step. Each name is looked
    at once here, before a walk follows every read of it. The generator counts
    the values where it writes them, so nothing is counted yet."""
    budget = analyzer._budget
    if budget is not None:
        counted = budget.expanded
        budget.expand(_request_parts(analyzer, payload), payload.loc, Phase.ANALYZER)
        budget.expanded = counted


def _request_parts(analyzer, payload: ASTNode) -> int:
    """The parts the names read in ``payload`` bring into a request."""
    brings: dict[str, int] = {}
    bodies: set[str] = set()
    once = 0

    def below(part: ASTNode) -> int:
        nonlocal once
        total = 0
        for node, _ in iter_ast_nodes(part):
            if isinstance(node, FuncCall):
                # The names of a body are followed once for all its calls.
                called = list(analyzer._bound_method_defs.get(id(node)) or ())
                if isinstance(node.callee, Identifier) and node.callee.name in analyzer._func_defs:
                    called.append((node.callee.name, analyzer._func_defs[node.callee.name]))
                for key, definition in called:
                    if key not in bodies:
                        bodies.add(key)
                        held = sum(below(stmt) for stmt in definition.body)
                        once += held
            elif isinstance(node, Identifier) and is_global(node):
                if node.name not in brings:
                    follow(node.name)
                total += brings[node.name]
        return total

    def is_global(node: Identifier) -> bool:
        scope = analyzer._identifier_binding_scopes.get(id(node))
        return scope == "global" or bool(
            scope is None and (node.annotations or {}).get(GLOBAL_ANNOTATION))

    def follow(name: str) -> None:
        nonlocal once
        brings[name] = 0
        info = analyzer._global_binding_infos.get(name)
        if info is not None and (
            info.is_var or name in analyzer._global_reassigned_names
            or (name in analyzer._selection_store_results and info.is_plain_scalar)
        ):
            # A request runs the stores of a name once for all its reads.
            held = sum(below(stmt) for stmt in info.source_stmts)
            once += held
            return
        value = analyzer._security_global_initializer(name)
        if value is not None:
            brings[name] = analyzer._budget.size(value) + below(value)

    total = below(payload)
    return total + once
