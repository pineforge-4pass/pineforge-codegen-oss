"""The ``session.*`` flag reads at a history offset that generated C++ holds.

``session.ismarket[1]`` and the other ``session.<flag>[k]`` reads need state:
a Series per flag at the top level, one per call site inside a function
(codegen). A read the codegen never emits needs none: it sits in a call the
codegen skips with all its arguments (codegen/tables.py ``SKIP_NAMESPACES``
and ``max_bars_back``), or it is an argument without an effect of a table's
method, of a ``table.*`` function or of a ``strategy.*`` parameter the
lowering has no slot for (support_checker.py ``STRATEGY_UNSUPPORTED_PARAMS``,
e.g. an entry's ``alert_message``).
The analyzer (which functions may be emitted once per call site) and the
codegen (which reads get a Series) ask this module the same question. The
C++ decides which of those functions get clones: ``pineforge_codegen._generate``
clones only the functions whose reads a pass's C++ holds, so a read it
counts that the codegen leaves out some other way (for instance, in an
unread local gradient) costs nothing, or an
unused Series in a function cloned for another read. One it leaves out that
the codegen does emit finds no Series and is refused, never given shared
state.
The same walk finds the calls of ``timeframe.change``: each place keeps the
bar it saw last, so a function that holds one is emitted once per call site.
It finds the past of every other built-in variable with a dot too
(``ta.tr[1]``): the script's own scope has one Series for each such name.
"""

from __future__ import annotations

from .ast_nodes import FuncCall, Identifier, MemberAccess, NaLiteral, Subscript
from .builtin_constants import is_constant
from .limits import iter_ast_nodes, syntax_children
from .pine_spelling import member_path
from .signatures import (
    SESSION_FLAG_MEMBERS, STRATEGY_EXIT_ALERT_TEXTS, get_param_names,
    get_sizing_constant, get_variable_type_spec,
)


def _namespace_member(node) -> tuple[str, str] | None:
    """The namespace and the name in it that ``node`` reads (``ta.tr``), None
    where the first word is a name of the script."""
    from .analyzer.value_bindings import ValueBindings

    if not isinstance(node, MemberAccess):
        return None
    root = node.object
    while isinstance(root, MemberAccess):
        root = root.object
    if ValueBindings.namespace_name(root) is None:
        return None
    namespace, _, member = member_path(node).rpartition(".")
    return namespace, member


def builtin_variable(node) -> str | None:
    """The built-in variable with a dot that ``node`` reads (``ta.tr``,
    ``strategy.equity``), else None. A name of ``ta`` that stands without a
    call is always one; a constant such as ``strategy.long`` is none."""
    read = _namespace_member(node)
    if read is None:
        return None
    namespace, member = read
    if namespace != "ta" and (
            get_variable_type_spec(namespace, member) is None
            or get_sizing_constant(namespace, member) is not None):
        return None
    return f"{namespace}.{member}"


def builtin_constant(node) -> str | None:
    """The built-in constant that ``node`` reads (``strategy.long``,
    ``color.red``), else None."""
    read = _namespace_member(node)
    return ".".join(read) if read is not None and is_constant(*read) else None


def is_builtin_history(node) -> bool:
    """Whether ``node`` reads the past of such a variable (``ta.tr[1]``)."""
    return isinstance(node, Subscript) and builtin_variable(node.object) is not None


def is_session_history(node) -> bool:
    """Whether ``node`` is a ``session.*`` flag read at an offset
    (``session.ismarket[1]``)."""
    return (isinstance(node, Subscript)
            and isinstance(node.object, MemberAccess)
            and isinstance(node.object.object, Identifier)
            and node.object.object.name == "session"
            and node.object.member in SESSION_FLAG_MEMBERS)


def ignored_order_arguments(call: FuncCall) -> list:
    """The arguments a ``strategy.*`` call gives to parameters its lowering
    has no slot for (``STRATEGY_UNSUPPORTED_PARAMS``)."""
    from .analyzer.value_bindings import ValueBindings
    from .support_checker import STRATEGY_UNSUPPORTED_PARAMS

    callee = call.callee
    if (not isinstance(callee, MemberAccess)
            or callee.member not in STRATEGY_UNSUPPORTED_PARAMS
            or ValueBindings.namespace_name(callee.object) != "strategy"):
        return []
    ignored = STRATEGY_UNSUPPORTED_PARAMS[callee.member]
    params = get_param_names("strategy", callee.member) or []
    return ([value for key, value in call.kwargs.items() if key in ignored]
            + [arg for index, arg in enumerate(call.args)
               if index < len(params) and params[index] in ignored])


def exit_alert_texts(call: FuncCall) -> dict:
    """The alert texts a ``strategy.exit`` call gives, by parameter in the
    order of ``STRATEGY_EXIT_ALERT_TEXTS``. A written ``na`` gives none."""
    given = {**dict(zip(get_param_names("strategy", "exit") or [], call.args)),
             **call.kwargs}
    return {name: given[name] for name in STRATEGY_EXIT_ALERT_TEXTS
            if name in given and not isinstance(given[name], NaLiteral)}


def _may_have_an_effect(node) -> bool:
    """Whether ``node`` holds a call that could change something. The history
    planning asks this before the emitter knows what a script's own function
    does, so a call of one counts."""
    from .analyzer.value_bindings import ValueBindings
    from .codegen.visit_expr import _ORDER_FREE_CALL_NAMESPACES, _ORDER_FREE_CALLS

    for part, _depth in iter_ast_nodes(node):
        if not isinstance(part, FuncCall):
            continue
        callee = part.callee
        if (isinstance(callee, Identifier) and callee.name in _ORDER_FREE_CALLS
                and "bound_user_function" not in (part.annotations or {})):
            continue
        if ValueBindings.call_namespace(part) not in _ORDER_FREE_CALL_NAMESPACES:
            return True
    return False


def _dropped_arguments(call: FuncCall) -> list:
    """The arguments of ``call`` the codegen never visits: those of a skipped
    call or of a ``strategy.*`` call's unsupported parameters that hold
    nothing with an effect."""
    # Imported here: the codegen package imports the analyzer, which imports
    # this module.
    from .analyzer.value_bindings import ValueBindings
    from .codegen.tables import SKIP_FUNC_NAMES, SKIP_NAMESPACES

    callee = call.callee
    everything = [*call.args, *call.kwargs.values()]
    if isinstance(callee, Identifier):
        if callee.name == "max_bars_back":
            return everything
        if callee.name in SKIP_FUNC_NAMES and "bound_user_function" not in (call.annotations or {}):
            # History planning precedes the emitter's callable effect analysis.
            # Keep possible calls, including their conditions and arguments.
            return [arg for arg in everything
                    if not any(isinstance(part, FuncCall) for part, _ in iter_ast_nodes(arg))]
        return []
    if not isinstance(callee, MemberAccess):
        return []
    if ValueBindings.is_table_receiver(callee.object):
        unread = everything
    elif ValueBindings.namespace_name(callee.object) in SKIP_NAMESPACES:
        return everything
    else:
        unread = ignored_order_arguments(call)
    return [arg for arg in unread if not _may_have_an_effect(arg)]


def emitted_nodes(root, skip: frozenset[int] | set[int] = frozenset()):
    """Every node under ``root`` the codegen emits, leaving out the subtrees
    whose node id is in ``skip`` (a request.security expression, whose reads
    keep the requested clock's history)."""
    stack = [root]
    while stack:
        node = stack.pop()
        if node is None or id(node) in skip:
            continue
        yield node
        children = list(syntax_children(node))
        if isinstance(node, FuncCall):
            dropped = {id(arg) for arg in _dropped_arguments(node)}
            if dropped:
                children = [child for child in children if id(child) not in dropped]
        stack.extend(children)


def emitted_session_reads(root, skip: frozenset[int] | set[int] = frozenset()) -> list[Subscript]:
    """Every ``session.<flag>[k]`` among those nodes."""
    return [node for node in emitted_nodes(root, skip) if is_session_history(node)]


def emitted_builtin_histories(root, skip: frozenset[int] | set[int] = frozenset()) -> list[Subscript]:
    """Every read of a built-in variable's past among those nodes."""
    return [node for node in emitted_nodes(root, skip) if is_builtin_history(node)]


def is_timeframe_change(node) -> bool:
    """Whether ``node`` calls ``timeframe.change``, which compares a bar with
    the one that this same place saw last."""
    from .analyzer.value_bindings import ValueBindings

    return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
            and node.callee.member == "change"
            and ValueBindings.call_namespace(node) == "timeframe")
