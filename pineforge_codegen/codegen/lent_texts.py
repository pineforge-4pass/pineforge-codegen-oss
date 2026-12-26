"""The names and comments of trades, which the engine lends.

``strategy.closedtrades.entry_id`` and its like, those of the open trades and
``strategy.position_entry_name`` give a text that the engine keeps. The C++
reads it where it lies (``pineforge/lent_text.hpp``), so a script that compares
or searches the names of all its trades on every bar makes no text anew.

Whoever keeps a text has a ``std::string``: a variable that is written again or
read with ``[n]``, a field, an array, a function's parameter or result. A lent
text turns into one by itself there. Two places need more:

* A join. The program's own ``+`` checks the length of the joined text
  (``run_stops.TEXT_END_CPP``) and takes ``std::string``.
* A tuple. ``std::make_tuple`` would keep the lent text as it is.

A name inside a block or a function that gets such a text once and is only read
after that holds the lent text itself.

Inside the expression of a request the getters give strings. Its C++ keeps what
it works out in names that take the type of their value.
"""

from __future__ import annotations

from ..ast_nodes import FuncCall, Identifier, MemberAccess, Ternary, VarDecl
from ..limits import iter_ast_nodes
from ..pine_spelling import member_path
from .constant_values import ConstantResolver


_ANNOTATION = "pf_lent_text"
_POSITION_NAME = "strategy.position_entry_name"
_TRADE_TEXTS = frozenset(
    [f"strategy.closedtrades.{text}"
     for text in ("entry_id", "entry_comment", "exit_id", "exit_comment")]
    + [f"strategy.opentrades.{text}" for text in ("entry_id", "entry_comment")]
)
# These give a text on as it comes: the function and its parameter for the text.
_PASS_ON = {"string": "x", "str.tostring": "value"}


def lends_text(owner, node) -> bool:
    """Whether the C++ of a text is a lent one; for a declaration, whether its
    name holds one."""
    return (not owner._security_payload_depth
            and _ANNOTATION in (getattr(node, "annotations", None) or {}))


def kept_text(owner, node, cpp: str) -> str:
    """The C++ of a text for a place that keeps it and doesn't say so by its type."""
    return f"std::string({cpp})" if lends_text(owner, node) else cpp


def _reads_trade_text(node) -> bool:
    if isinstance(node, FuncCall):
        return isinstance(node.callee, MemberAccess) and member_path(node.callee) in _TRADE_TEXTS
    return isinstance(node, MemberAccess) and member_path(node) == _POSITION_NAME


def settle_lent_texts(owner, program) -> None:
    """Note what ``lends_text`` answers at the expressions and the declarations
    of the program."""
    nodes = [node for node, _ in iter_ast_nodes(program)
             if isinstance(node, (FuncCall, MemberAccess, Ternary, Identifier, VarDecl))]
    if not any(map(_reads_trade_text, nodes)):
        return
    resolver = ConstantResolver.for_program(owner, program)
    index = resolver.index
    holders = set()
    answers: dict[int, bool] = {}

    def lends(node) -> bool:
        if id(node) not in answers:
            answers[id(node)] = _lends(node)
        return answers[id(node)]

    def _lends(node) -> bool:
        if isinstance(node, Identifier):
            return index.refs.get(id(node)) in holders
        if isinstance(node, Ternary):
            arms = []
            while isinstance(node, Ternary):
                arms.append(node.true_val)
                node = node.false_val
            return all(map(lends, (*arms, node)))
        parameter = _PASS_ON.get(member_path(node.callee)) if isinstance(node, FuncCall) else None
        if parameter is not None:
            return lends(node.args[0] if node.args else node.kwargs.get(parameter))
        return _reads_trade_text(node)

    # A name is read only after its declaration, so each one that a declaration
    # reads has its answer by then.
    var_decls = [node for node in nodes if isinstance(node, VarDecl)]
    for declaration in sorted(var_decls, key=lambda node: resolver.order[id(node)]):
        binding = index.decl_binding.get((id(declaration), declaration.name))
        if (binding is not None and binding[0] == "local" and binding not in index.unstable
                and resolver.declaration_counts[binding] == 1 and lends(declaration.value)):
            holders.add(binding)
            _note(declaration)
    for node in nodes:
        if not isinstance(node, VarDecl) and lends(node):
            _note(node)


def _note(node) -> None:
    node.annotations = {**(node.annotations or {}), _ANNOTATION: True}
