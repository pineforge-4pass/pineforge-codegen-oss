"""Recursive-descent parser for PineScript v6 tokens.

Rewritten parser (Tasks 5 & 6) that:
- Uses the new Lexer (pineforge_codegen.lexer) with TokenType enum and Token dataclass
- Produces AST nodes from pineforge_codegen.ast_nodes with ASTNode base class
- Sets SourceLocation (loc) on every node
- Handles all PineScript v6 constructs: expressions, declarations, control flow,
  function definitions, strategy/indicator declarations
- Implements proper operator precedence climbing
"""

from __future__ import annotations

import math
import re
from contextlib import contextmanager

from .diagnostic_codes import render_diagnostic
from .dialects import source_version
from .lexer import KEYWORDS, NAME_KEYWORDS, Token, Tokens, TokenType
from .errors import (
    CompileError, Diagnostic, Level, Phase, SourceLocation, _reduce_exception,
)
from .limits import MAX_NESTING_DEPTH, MAX_TREE_DEPTH, TimeBudget, limit_error, syntax_children
from .method_binding import method_receiver_is_used
from .operator_chains import chain_tree, nesting_cost
from .ast_nodes import (
    ELSE_IF_ANNOTATION, HISTORY_MEMBER_ANNOTATION, LOOP_VALUE_ANNOTATION,
    SECOND_BRACKET_ANNOTATION,
    ASTNode, ArgOrder,
    Program, StrategyDecl, ImportStmt,
    VarDecl, Assignment, TupleAssign,
    IfStmt, ForStmt, ForInStmt, WhileStmt, SwitchStmt, BreakStmt, ContinueStmt,
    FuncDef, ExprStmt,
    BinOp, UnaryOp, Ternary, FuncCall, Subscript,
    Identifier, MemberAccess,
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral,
    TupleLiteral,
    TypeField, TypeDecl, EnumDecl, MethodDef,
)
from .symbols import TYPE_WORDS, UNDECLARED_TYPES


class ParseError(Exception):
    __reduce__ = _reduce_exception

    def __init__(self, message: str, token: Token) -> None:
        super().__init__(message)
        self.token = token


# Type annotation keywords
TYPE_KEYWORDS = {
    TokenType.TYPE_INT, TokenType.TYPE_FLOAT,
    TokenType.TYPE_BOOL, TokenType.TYPE_STRING,
}

# The tokens that can be a name; a type or an enum takes only the first
NAME_TOKENS = {TokenType.IDENT} | {KEYWORDS[word] for word in NAME_KEYWORDS}

# Each name in a written type: ``string`` and ``chart.point`` in ``map<string,chart.point>``.
_NAME_IN_TYPE = re.compile(r"[\w.]+")

# Compound assignment token types and their corresponding operator strings
COMPOUND_ASSIGN_OPS = {
    TokenType.COLON_EQUALS: ":=",
    TokenType.PLUS_EQUALS: "+=",
    TokenType.MINUS_EQUALS: "-=",
    TokenType.STAR_EQUALS: "*=",
    TokenType.SLASH_EQUALS: "/=",
    TokenType.PERCENT_EQUALS: "%=",
}


def short_circuits(node: BinOp) -> bool:
    """Only a short-circuit operation introduces a conditional right operand."""
    return (node.op in ("and", "or")
            and (node.annotations or {}).get("logical_evaluation") != "eager")


class Parser:
    def __init__(self, tokens: list[Token], *, source: str = "", filename: str = "<input>",
                 budget: TimeBudget | None = None, library: bool = False) -> None:
        self.tokens = tokens
        self.pos = 0
        entry = tokens if isinstance(tokens, Tokens) else Tokens(source_version(source))
        self._version, self._dialect = entry.version, entry.dialect
        self._filename = filename
        self._budget = budget
        # A Pine library module (``library_modules``): its ``library()``
        # declaration and ``export`` declarations parse instead of being
        # refused, and a ``const`` qualifier is recorded on its declaration.
        self._library = library
        # Syntax levels around the parse position, and the depth of each
        # operator/postfix chain subtree measured so far (held by id; the
        # parser never discards a node it built, so ids stay unique).
        self._depth = 0
        self._subtree_depths: dict[int, tuple[ASTNode, int, int]] = {}
        # These parent productions admit expressions, not local blocks.
        # Keep the role active through a simple statement's initializer too.
        self._expression_slots: list[str] = []
        # A bare na is the missing value until a visible declaration binds it.
        self._na_is_declared = False
        # The functions defined so far: ``strategy(...)`` calls the script's
        # own function of that name, if it has one.
        self._functions: set[str] = set()
        self._declared_types: set[str] = set()
        # The types written so far, each with the token it starts at and the
        # first one between its angle brackets.
        self._written_types: list[tuple[str, Token, Token | None]] = []

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _current(self) -> Token:
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return Token(TokenType.EOF_TOKEN, "", 0, 0)

    def _peek(self, offset: int = 1) -> Token:
        idx = self.pos + offset
        if idx < len(self.tokens):
            return self.tokens[idx]
        return Token(TokenType.EOF_TOKEN, "", 0, 0)

    def _at_end(self) -> bool:
        return self._current().type == TokenType.EOF_TOKEN

    def _check(self, tt: TokenType) -> bool:
        return self._current().type == tt

    def _match(self, *types: TokenType) -> Token | None:
        if self._current().type in types:
            return self._advance()
        return None

    def _advance(self) -> Token:
        tok = self._current()
        self.pos += 1
        if self._budget is not None and self.pos % 128 == 0:
            self._budget.check(self._loc(tok), Phase.PARSER)
        return tok

    def _consume(self, tt: TokenType, msg: str = "") -> Token:
        if self._current().type == tt:
            return self._advance()
        cur = self._current()
        raise ParseError(
            f"Expected {tt.name}, got {cur.type.name}({cur.value!r}). {msg}".strip(),
            cur,
        )

    def _consume_name(self, msg: str = "") -> Token:
        if self._current().type in NAME_TOKENS:
            return self._advance()
        return self._consume(TokenType.IDENT, msg)

    def _skip_newlines(self) -> None:
        while self._check(TokenType.NEWLINE):
            self._advance()

    def _loc(self, tok: Token) -> SourceLocation:
        """Build a SourceLocation from a token."""
        return SourceLocation(file=self._filename, line=tok.line, col=tok.col, end_col=tok.end_col)

    def _set_loc(self, node: ASTNode, tok: Token) -> ASTNode:
        """Set loc on a node from a token and return the node."""
        node.loc = self._loc(tok)
        return node

    def _retain_declaration_names(self, node: ASTNode, *tokens: Token) -> None:
        """Keep authored declaration names and spans through later renaming."""
        node.annotations = {
            **(node.annotations or {}),
            "declaration_names": tuple((tok.value, self._loc(tok)) for tok in tokens),
        }
        # The initializer has already been parsed in the enclosing scope.
        if (isinstance(node, (VarDecl, TupleAssign))
                and any(tok.type == TokenType.NA for tok in tokens)):
            self._na_is_declared = True

    @contextmanager
    def _name_scope(self, *names: str):
        """Keep a block's declarations, including its header, local to it."""
        outside = self._na_is_declared
        self._na_is_declared = outside or "na" in names
        try:
            yield
        finally:
            self._na_is_declared = outside

    @contextmanager
    def _expression_slot(self, role: str):
        """Parse authored values under their parent's expression grammar."""
        self._expression_slots.append(role)
        try:
            yield
        finally:
            self._expression_slots.pop()

    def _parse_expression_in_slot(self, role: str):
        with self._expression_slot(role):
            return self._parse_expression()

    # Nesting budget.  Recursive descent spends Python frames per level, and
    # the tree it builds must stay shallow: freeing a tree some 4,000 levels
    # deep overflows Pyodide's stack, fatally.

    def _enter(self, tok: Token) -> None:
        """Count one syntax level (a block, an ``else if``, a prefix operator
        or a nested expression) before recursing into it. The statement's own
        expression is counted, too, but is no nesting."""
        if self._depth > MAX_NESTING_DEPTH:
            raise limit_error(
                f"Nesting depth exceeds {MAX_NESTING_DEPTH} levels.",
                self._loc(tok), Phase.PARSER,
            )
        self._depth += 1

    def _chain(self, operands, tok: Token, annotations: dict | None = None) -> ASTNode:
        """The tree of ``operands``, each with the operator before it.

        However long the chain is, it counts as one level (``chain_tree``)."""
        def join(left, op, right):
            return self._set_loc(BinOp(
                left=left, op=op, right=right,
                annotations=dict(annotations) if annotations else None), tok)

        if len(operands) == 1:
            return operands[0][1]
        return self._check_chain(chain_tree(operands, join), tok)

    def _check_chain(self, node: ASTNode, tok: Token) -> ASTNode:
        """Bound an operator or postfix chain, which grows without recursing."""
        if self._subtree_depth(node) > MAX_NESTING_DEPTH:
            raise limit_error(
                f"AST nesting depth exceeds {MAX_NESTING_DEPTH} nodes.",
                self._loc(tok), Phase.PARSER,
            )
        return node

    def _subtree_depth(self, root: ASTNode) -> int:
        """Count written levels while bounding the tree the passes recurse over."""
        known = self._subtree_depths
        stack: list[tuple[ASTNode, bool]] = [(root, False)]
        while stack:
            node, expanded = stack.pop()
            if id(node) in known:
                continue
            children = [
                child for child in syntax_children(node)
                if id(child) not in known
            ]
            if expanded or not children:
                depth = height = 0
                for child in syntax_children(node):
                    _, levels, nodes = known[id(child)]
                    depth = max(depth, levels)
                    height = max(height, nodes)
                height += 1
                if height > MAX_TREE_DEPTH:
                    return height
                known[id(node)] = (node, depth + nesting_cost(node), height)
            else:
                stack.append((node, True))
                stack.extend((child, False) for child in children)
        return known[id(root)][1]

    # ------------------------------------------------------------------
    # Top-level
    # ------------------------------------------------------------------

    def parse(self) -> Program:
        """Parse the full program, returning a Program node."""
        prog = Program(version=self._version, dialect=self._dialect)
        self._skip_newlines()

        while not self._at_end():
            try:
                stmt = self._parse_statement()
                if stmt is not None:
                    if isinstance(stmt, list):
                        prog.body.extend(stmt)
                    else:
                        prog.body.append(stmt)
                self._expect_statement_end()
            except ParseError as error:
                self._raise_syntax_error(error)
            self._skip_newlines()

        self._note_undeclared_types(prog)
        return prog

    def _note_undeclared_types(self, program: Program) -> None:
        """Refuse an array of a type that neither Pine nor the script has, as
        TradingView does, and note such a type written anywhere else. The
        library linker looks for one of an imported library, ``alias.Type``."""
        imported = {node.alias or node.name for node in program.body
                    if isinstance(node, ImportStmt)}
        undeclared = []
        for written, token, element in self._written_types:
            for name in dict.fromkeys(_NAME_IN_TYPE.findall(written)):
                if (name in TYPE_WORDS or name in self._declared_types
                        or name.partition(".")[0] in imported):
                    continue
                if (element is not None and written == f"array<{element.value}>"
                        and not self._library):
                    self._raise_syntax_error(ParseError(
                        render_diagnostic("PF-E0050", {"name": name})[0], element))
                undeclared.append((name, self._loc(token)))
        if undeclared:
            program.annotations = {**(program.annotations or {}), UNDECLARED_TYPES: undeclared}

    def _raise_syntax_error(self, error: ParseError) -> None:
        raise CompileError([Diagnostic(
            level=Level.ERROR, phase=Phase.PARSER,
            location=self._loc(error.token), message=str(error),
        )]) from error

    def _expect_statement_end(self, *, allow_physical_line_break: bool = True) -> None:
        """A second expression on the same Pine line is a syntax error."""
        cur = self._current()
        if cur.type in (TokenType.NEWLINE, TokenType.DEDENT, TokenType.EOF_TOKEN):
            return
        previous = self.tokens[self.pos - 1]
        if previous.type == TokenType.DEDENT or (
            allow_physical_line_break and cur.line > previous.line
        ):
            return
        raise ParseError(
            f"Unexpected token {cur.type.name}({cur.value!r}) after statement; "
            "expected a line break or comma", cur,
        )

    # ------------------------------------------------------------------
    # Statement parsing
    # ------------------------------------------------------------------

    def _check_statement_comma(
        self, comma: Token, following: Token, *, allow_comma_continuation: bool,
    ) -> None:
        # The lexer restores same-indent and dedented statement boundaries;
        # only a deeper line can still follow a statement comma directly.
        if (not allow_comma_continuation
                and following.line > comma.line
                and following.type not in (
                    TokenType.NEWLINE, TokenType.DEDENT, TokenType.EOF_TOKEN,
                )):
            raise ParseError(
                "A statement cannot end with a trailing comma.", following,
            )

    def _parse_statement(self, *, allow_comma_continuation: bool = False):
        stmt = self._parse_single_statement(
            allow_comma_continuation=allow_comma_continuation,
        )
        if not self._check(TokenType.COMMA):
            return stmt

        stmts: list = []
        self._extend_statement_list(stmts, stmt)
        while comma := self._match(TokenType.COMMA):
            self._check_statement_comma(
                comma, self._current(), allow_comma_continuation=allow_comma_continuation,
            )
            if self._check(TokenType.NEWLINE) or self._check(TokenType.DEDENT) or self._at_end():
                break
            self._extend_statement_list(stmts, self._parse_single_statement(
                allow_comma_continuation=allow_comma_continuation,
            ))
        return stmts

    @staticmethod
    def _extend_statement_list(stmts: list, stmt) -> None:
        if stmt is None:
            return
        if isinstance(stmt, list):
            stmts.extend(stmt)
        else:
            stmts.append(stmt)

    def _parse_single_statement(self, *, allow_comma_continuation: bool = False):
        cur = self._current()

        # Control flow keywords
        if cur.type == TokenType.IF:
            return self._parse_if_stmt()
        if cur.type == TokenType.FOR:
            return self._parse_for_stmt()
        if cur.type == TokenType.WHILE:
            return self._parse_while_stmt()
        if cur.type == TokenType.SWITCH:
            return self._parse_switch_stmt()
        if cur.type == TokenType.BREAK:
            tok = self._advance()
            return self._set_loc(BreakStmt(), tok)
        if cur.type == TokenType.CONTINUE:
            tok = self._advance()
            return self._set_loc(ContinueStmt(), tok)

        # ``export`` starts a declaration in Pine libraries, but no strategy
        # may export a function. Refuse it at the authored keyword instead of
        # parsing it as a standalone expression and reporting its function
        # name as an unrelated trailing token.
        if cur.type == TokenType.IDENT and cur.value == "export":
            if self._library:
                return self._parse_export_decl()
            raise ParseError(
                "'export' declarations belong to Pine libraries; "
                "PineForge transpiles strategies only", cur,
            )

        # import statement
        if cur.type == TokenType.IMPORT:
            return self._parse_import_stmt()

        # var / varip declaration
        if cur.type in (TokenType.VAR, TokenType.VARIP):
            return self._parse_var_keyword_decl()

        # Type-qualifier prefix on a top-level declaration. Pine v6 allows
        # ``const`` / ``simple`` / ``series`` to qualify a typed variable
        # declaration (``const int DEFAULT = 1``). The qualifier carries no
        # C++-side meaning (the engine infers mutability from ``var``/
        # ``varip``), so consume it and parse the underlying declaration.
        # Without this the qualifier is parsed as a bare identifier and the
        # subsequent typed decl leaks the stray ``ExprStmt(const)`` that
        # produces "Unknown variable 'const'" at codegen.
        if (cur.type == TokenType.IDENT
                and cur.value in ("const", "series", "simple")):
            nxt = self._peek()
            # ``const int NAME = ...`` / ``const float[] x = ...``
            typed_after_qual = (
                nxt.type in TYPE_KEYWORDS
                or (nxt.type == TokenType.IDENT and self._is_ident_typed_var_decl(offset=1))
            )
            # ``const NAME = ...`` (qualifier on an untyped decl — rare but
            # legal; ``const`` here is just dropped).
            bare_after_qual = (
                nxt.type in NAME_TOKENS
                and self._peek(2).type == TokenType.EQUALS
                and self._peek(3).type != TokenType.EQUALS
            )
            if typed_after_qual or bare_after_qual:
                qualifier = cur.value
                self._advance()  # consume the qualifier prefix
                stmt = self._parse_single_statement(
                    allow_comma_continuation=allow_comma_continuation,
                )
                if isinstance(stmt, VarDecl):
                    # Kept for the ta.* length lowering: an explicit
                    # ``series`` makes TradingView re-window the call.
                    stmt.annotations = {**(stmt.annotations or {}),
                                        "qualifier": qualifier,
                                        "qualifier_loc": self._loc(cur)}
                if self._library and qualifier == "const" and isinstance(stmt, VarDecl):
                    # A library's ``const`` declaration: the only globals an
                    # exported function may read, and a v5 const operand.
                    stmt.annotations = {**(stmt.annotations or {}),
                                        "declared_const": True}
                return stmt

        # Type-annotated declaration: float x = ..., int x = ...
        if cur.type in TYPE_KEYWORDS and self._peek().type in NAME_TOKENS:
            # Check that the name is followed by = (not == ) to confirm declaration
            if self._peek(2).type == TokenType.EQUALS:
                return self._parse_typed_decl()
        # Postfix-array type-annotated declaration: float[] x = ..., int[] x = ...
        if (cur.type in TYPE_KEYWORDS
                and self._peek().type == TokenType.LBRACKET
                and self._peek(2).type == TokenType.RBRACKET
                and self._peek(3).type in NAME_TOKENS
                and self._peek(4).type == TokenType.EQUALS):
            return self._parse_typed_decl()

        # IDENT-prefixed type-annotated declaration: ``Sample s = ...``,
        # ``array<Sample> arr = ...``, ``matrix<float> m = ...`` — when the
        # user does not prefix with ``var`` / ``varip``. Without this branch
        # the parser splits ``Sample s = ...`` into an orphan
        # ``ExprStmt(Sample)`` plus a bare ``s = ...`` VarDecl that drops the
        # UDT type annotation, so codegen ends up with ``double s = 0.0`` and
        # ``s.score()`` (``s`` from ``arr.get(0)``, for one) lowers to
        # namespace dispatch on a primitive.
        if cur.type == TokenType.IDENT and self._is_ident_typed_var_decl():
            return self._parse_typed_decl()

        # Tuple assignment: [a, b] = expr  vs  tuple literal: [a, b]
        if cur.type == TokenType.LBRACKET:
            # Look ahead past matching bracket to see if '=' follows
            if self._is_tuple_assign():
                return self._parse_tuple_assign()
            # Otherwise it's an expression statement (e.g., [a, b] as return value)
            return self._parse_expr_or_assign_stmt()

        # method declaration: method name(TypeName self, ...) =>
        if self._is_method_def():
            return self._parse_method_def()

        if cur.type in NAME_TOKENS:
            # type/enum block declarations
            if cur.value in ("enum", "type") and self._peek().type == TokenType.IDENT:
                # Check if this is followed by a NEWLINE + INDENT block
                if self._peek(2).type == TokenType.NEWLINE:
                    return self._parse_type_or_enum_decl()

            # Check for function definition: name(params) =>
            if self._is_func_def():
                return self._parse_func_def()

            # strategy() / indicator() declaration
            if (cur.value in ("strategy", "indicator") and cur.value not in self._functions
                    and self._peek().type == TokenType.LPAREN):
                return self._parse_strategy_decl()
            if (self._library and cur.value == "library"
                    and self._peek().type == TokenType.LPAREN):
                return self._parse_strategy_decl()

            # Variable declaration: IDENT = expr (but not IDENT == expr)
            if self._peek().type == TokenType.EQUALS and self._peek(2).type != TokenType.EQUALS:
                return self._parse_var_decl(
                    allow_comma_continuation=allow_comma_continuation,
                )

            # Reassignment / compound assignment: IDENT :=  +=  -=  *=  /=  %=
            if cur.type == TokenType.IDENT and self._peek().type in COMPOUND_ASSIGN_OPS:
                return self._parse_assignment()

            # Check for member.member := or member.member += etc., or a type
            # word or na that is written to.
            # We need to parse an expression first, then check if it's followed by an assignment op
            return self._parse_expr_or_assign_stmt()

        # Fallback: expression statement
        return self._parse_expr_or_assign_stmt()

    def _parse_expr_or_assign_stmt(self):
        """Parse an expression, then check if it's actually the target of an assignment."""
        start_tok = self._current()
        expr = self._parse_expression()

        # After parsing the expression, check if we have an assignment op
        if self._current().type in COMPOUND_ASSIGN_OPS:
            op = COMPOUND_ASSIGN_OPS[self._current().type]
            self._advance()
            value = self._parse_value()
            node = Assignment(target=expr, op=op, value=value)
            return self._set_loc(node, start_tok)

        return self._set_loc(ExprStmt(expr=expr), start_tok)

    def _is_ident_typed_var_decl(self, offset: int = 0) -> bool:
        """Look ahead for ``IDENT [<...>] IDENT '='`` (UDT-typed declaration).

        Triggered by ``Sample s = expr`` / ``array<Sample> w = expr`` /
        ``matrix<float> m = expr`` at statement start. Excludes ``IDENT '='``
        (a plain assignment / VarDecl), ``IDENT '=='`` (comparison), keyword
        names (``enum``, ``type``, ``strategy``, ``indicator``, ``na``,
        ``true``, ``false``), and function-definition shapes
        (``IDENT '(' ... ')' '=>'``).

        ``offset`` shifts the starting position (used to look ahead past a
        consumed type-qualifier prefix like ``const``).
        """
        base = self.pos + offset
        if base >= len(self.tokens):
            return False
        cur = self.tokens[base]
        if cur.type != TokenType.IDENT:
            return False
        if cur.value in ("enum", "type", "strategy", "indicator", "na", "true", "false"):
            return False
        i = base + 1
        # A library type is qualified by its import alias: ``lib.Type x = ...``.
        while (i + 1 < len(self.tokens)
               and self.tokens[i].type == TokenType.DOT
               and self.tokens[i + 1].type == TokenType.IDENT):
            i += 2
        # Skip past optional generic args after the type ident: IDENT [< ... >]
        if i < len(self.tokens) and self.tokens[i].type == TokenType.LT:
            depth = 1
            i += 1
            while i < len(self.tokens) and depth > 0:
                tt = self.tokens[i].type
                if tt == TokenType.LT:
                    depth += 1
                elif tt == TokenType.GT:
                    depth -= 1
                elif tt in (TokenType.NEWLINE, TokenType.EOF_TOKEN):
                    return False
                i += 1
        # Postfix-array shorthand of a non-keyword type: ``color[] c = ...``,
        # ``line[] ls = ...``. An empty ``[]`` cannot be a history subscript.
        while (i + 1 < len(self.tokens)
               and self.tokens[i].type == TokenType.LBRACKET
               and self.tokens[i + 1].type == TokenType.RBRACKET):
            i += 2
        # Now expect the variable's name.
        if i >= len(self.tokens) or self.tokens[i].type not in NAME_TOKENS:
            return False
        # Followed by '=' (and not '==').
        if i + 1 >= len(self.tokens) or self.tokens[i + 1].type != TokenType.EQUALS:
            return False
        if i + 2 < len(self.tokens) and self.tokens[i + 2].type == TokenType.EQUALS:
            return False
        return True

    def _is_method_def(self) -> bool:
        """``method`` declares a method only before a name and an opening
        bracket, at the start of a statement; anywhere else it is a name."""
        cur = self._current()
        return (cur.type == TokenType.IDENT and cur.value == "method"
                and self._peek().type in NAME_TOKENS
                and self._peek(2).type == TokenType.LPAREN)

    def _is_func_def(self) -> bool:
        """Look ahead to check if this is a function definition: name(args) =>"""
        if self._current().type not in NAME_TOKENS or self._peek().type != TokenType.LPAREN:
            return False
        # Scan forward past matching parens to see if => follows
        depth = 0
        i = self.pos + 1
        while i < len(self.tokens):
            tt = self.tokens[i].type
            if tt == TokenType.LPAREN:
                depth += 1
            elif tt == TokenType.RPAREN:
                depth -= 1
                if depth == 0:
                    # Check if next non-newline token is =>
                    j = i + 1
                    while j < len(self.tokens) and self.tokens[j].type == TokenType.NEWLINE:
                        j += 1
                    return j < len(self.tokens) and self.tokens[j].type == TokenType.FAT_ARROW
            elif tt in (TokenType.EOF_TOKEN, TokenType.NEWLINE):
                if depth == 0:
                    return False
            i += 1
        return False

    # -- Declarations --

    def _parse_strategy_decl(self) -> StrategyDecl:
        start_tok = self._advance()  # consume 'strategy' or 'indicator'
        # Parse arguments as a function call, then convert to StrategyDecl
        self._consume(TokenType.LPAREN)
        args, kwargs, call_arg_order = self._parse_call_args()
        self._consume(TokenType.RPAREN)
        node = StrategyDecl(args=args, kwargs=kwargs)
        node.annotations = {
            "decl_kind": start_tok.value,
            "call_arg_order": call_arg_order,
        }
        return self._set_loc(node, start_tok)

    def _parse_export_decl(self):
        """Parse a library's ``export`` declaration: a function, a method, a
        type, an enum or a ``const`` variable, annotated ``exported``."""
        export_tok = self._advance()  # consume 'export'
        cur = self._current()
        node = None
        if self._is_method_def():
            node = self._parse_method_def()
        elif cur.type == TokenType.IDENT:
            if (cur.value in ("type", "enum")
                    and self._peek().type == TokenType.IDENT
                    and self._peek(2).type == TokenType.NEWLINE):
                node = self._parse_type_or_enum_decl()
            elif cur.value == "const":
                node = self._parse_single_statement()
                if not isinstance(node, VarDecl):
                    node = None
            elif self._is_func_def():
                node = self._parse_func_def()
        if node is None:
            raise ParseError(
                "'export' must precede a function, method, type, enum or "
                "const declaration", export_tok,
            )
        node.annotations = {**(node.annotations or {}), "exported": True}
        return node

    def _parse_import_stmt(self) -> ImportStmt:
        """Parse: import <user>/<name>/<version> [as <alias>]"""
        start_tok = self._current()
        self._consume(TokenType.IMPORT)
        # Consume the rest of the line; any other spelling keeps it as
        # written in ``path`` for the refusal.
        tokens = []
        while (not self._at_end()
               and not self._check(TokenType.NEWLINE)
               and not self._check(TokenType.EOF_TOKEN)):
            tokens.append(self._advance())
        values = [tok.value for tok in tokens]
        node = ImportStmt(path="".join(values))

        def word(index: int) -> bool:
            return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", values[index]))

        if (len(tokens) in (5, 7) and word(0) and word(2)
                and values[1] == values[3] == "/"
                and tokens[4].type == TokenType.NUMBER
                and values[4].isascii() and values[4].isdecimal()
                and (len(tokens) == 5 or (values[5] == "as" and word(6)))):
            try:
                version = int(values[4])
            except ValueError:
                return self._set_loc(node, start_tok)
            node.user, node.name, node.version = values[0], values[2], version
            node.path = f"{node.user}/{node.name}/{node.version}"
            if len(tokens) == 7:
                node.alias = values[6]
        return self._set_loc(node, start_tok)

    def _parse_var_decl(
        self, *, allow_comma_continuation: bool = False,
    ) -> VarDecl | list:
        """Parse var declaration(s). Returns a single VarDecl or a list for comma-separated."""
        start_tok = self._current()
        name_tok = self._consume_name()
        self._consume(TokenType.EQUALS)
        value = self._parse_value()
        first = VarDecl(name=name_tok.value, value=value)
        self._retain_declaration_names(first, name_tok)
        self._set_loc(first, start_tok)

        # Check for comma-separated additional declarations: x=1, y=2, z=3.
        # Other comma-separated simple statements (``a := 1, b := 2`` or
        # ``array.fill(a, na), array.set(a, 0, 1)``) are handled by the
        # statement wrapper above, so do not greedily consume their comma.
        if not (
            self._check(TokenType.COMMA)
            and self._peek().type == TokenType.IDENT
            and self._peek(2).type == TokenType.EQUALS
        ):
            return first

        decls = [first]
        while (
            self._check(TokenType.COMMA)
            and self._peek().type == TokenType.IDENT
            and self._peek(2).type == TokenType.EQUALS
        ):
            self._check_statement_comma(
                self._current(), self._peek(),
                allow_comma_continuation=allow_comma_continuation,
            )
            self._advance()
            st = self._current()
            n = self._consume(TokenType.IDENT)
            self._consume(TokenType.EQUALS)
            v = self._parse_value()
            d = VarDecl(name=n.value, value=v)
            self._retain_declaration_names(d, n)
            decls.append(self._set_loc(d, st))
        return decls

    def _parse_assignment(self) -> Assignment:
        start_tok = self._current()
        name_tok = self._consume(TokenType.IDENT)
        op_tok = self._advance()  # consume :=, +=, -=, etc.
        op = COMPOUND_ASSIGN_OPS[op_tok.type]
        value = self._parse_value()
        target = Identifier(name=name_tok.value)
        self._set_loc(target, name_tok)
        node = Assignment(target=target, op=op, value=value)
        return self._set_loc(node, start_tok)

    def _parse_type_hint_string(self) -> str:
        """Parse primitive, UDT, array<T>, map<K,V>, or postfix-array (``T[]``) hints."""
        # A type hint is a type grammar, never an arbitrary token's value: a
        # string or number here would reach the emitted C++ type position.
        if (self._current().type not in TYPE_KEYWORDS
                and self._current().type != TokenType.IDENT):
            self._consume(TokenType.IDENT)  # raises a located ParseError
        first = self._advance()
        base = first.value
        # Library type qualified by its import alias: ``lib.Type``.
        while self._check(TokenType.DOT) and self._peek().type == TokenType.IDENT:
            self._advance()  # .
            base = f"{base}.{self._advance().value}"
        element = None
        if self._check(TokenType.LT):
            parts: list[str] = []
            depth = 0
            self._advance()  # <
            element = self._current()
            while not self._at_end():
                tok = self._current()
                if tok.type == TokenType.LT:
                    depth += 1
                    parts.append("<")
                    self._advance()
                    continue
                if tok.type == TokenType.GT:
                    if depth == 0:
                        self._advance()
                        break
                    depth -= 1
                    parts.append(">")
                    self._advance()
                    continue
                if tok.type == TokenType.COMMA:
                    parts.append(",")
                elif (tok.type in TYPE_KEYWORDS
                      or tok.type in (TokenType.IDENT, TokenType.DOT)):
                    parts.append(str(tok.value))
                else:
                    # A string/number/operator inside <...> is not a type.
                    self._consume(TokenType.IDENT)
                self._advance()
            base = f"{base}<{''.join(parts)}>"

        # Pine postfix-array shorthand: `float[]` == `array<float>`, `T[]` == `array<T>`.
        # Without this the trailing `[ ]` is left unconsumed, the following name
        # fails to parse, and the whole declaration is silently dropped.
        while self._check(TokenType.LBRACKET) and self._peek().type == TokenType.RBRACKET:
            self._advance()  # [
            self._advance()  # ]
            base = f"array<{base}>"
        self._written_types.append((base, first, element))
        return base

    def _parse_template_args(self) -> list[str]:
        """Parse and return generic args after a member name, e.g. new<K,V>()."""
        args: list[str] = []
        if not self._check(TokenType.LT):
            return args
        self._advance()  # <
        current: list[str] = []
        depth = 0
        while not self._at_end():
            tok = self._current()
            if tok.type == TokenType.LT:
                depth += 1
                current.append("<")
            elif tok.type == TokenType.GT:
                if depth == 0:
                    arg = "".join(current).strip()
                    if arg:
                        args.append(arg)
                    self._advance()
                    break
                depth -= 1
                current.append(">")
            elif tok.type == TokenType.COMMA:
                # A comma at depth 0 separates arguments; inside a nested
                # <...> it belongs to that type (map<string, float>).
                if depth == 0:
                    args.append("".join(current).strip())
                    current = []
                else:
                    current.append(",")
            elif (tok.type in TYPE_KEYWORDS
                  or tok.type in (TokenType.IDENT, TokenType.DOT)):
                current.append(str(tok.value))
            else:
                # Template arguments are type names, not literal text.
                self._consume(TokenType.IDENT)
            self._advance()
        return args

    def _looks_like_call_template_args(self) -> bool:
        """True when current '<' starts generic args immediately followed by '('."""
        if not self._check(TokenType.LT):
            return False
        depth = 0
        i = self.pos
        while i < len(self.tokens):
            # One look-ahead per ``.name<`` scans to the end of the line, so a
            # long line of comparisons costs its length squared.
            if self._budget is not None and (i - self.pos) % 1024 == 1023:
                self._budget.check(self._loc(self.tokens[self.pos]), Phase.PARSER)
            tt = self.tokens[i].type
            if tt == TokenType.LT:
                depth += 1
            elif tt == TokenType.GT:
                depth -= 1
                if depth == 0:
                    return i + 1 < len(self.tokens) and self.tokens[i + 1].type == TokenType.LPAREN
            elif tt in (TokenType.NEWLINE, TokenType.EOF_TOKEN) and depth > 0:
                return False
            elif tt not in TYPE_KEYWORDS and tt not in (
                TokenType.IDENT, TokenType.DOT, TokenType.COMMA,
            ):
                # Not the type grammar: this '<' is an ordinary comparison,
                # not the opening of template arguments.
                return False
            i += 1
        return False

    def _parse_var_keyword_decl(self) -> VarDecl:
        """Parse: (var | varip) [[qualifier] type] name = expr."""
        start_tok = self._current()
        is_var = self._current().type == TokenType.VAR
        is_varip = self._current().type == TokenType.VARIP
        self._advance()

        qualifier = None
        if (self._check(TokenType.IDENT)
                and self._current().value in ("const", "series", "simple")
                and (self._peek().type in TYPE_KEYWORDS
                     or self._is_ident_typed_var_decl(offset=1))):
            qualifier = self._advance().value

        type_hint = None
        if (self._current().type in TYPE_KEYWORDS
                and self._peek().type != TokenType.EQUALS):
            type_hint = self._parse_type_hint_string()
        elif (self._current().type == TokenType.IDENT
              and self._peek().type in NAME_TOKENS | {TokenType.LT}):
            # Complex type: array<float>, table, etc.
            type_hint = self._parse_type_hint_string()
        elif (self._current().type == TokenType.IDENT
              and self._peek().type == TokenType.LBRACKET
              and self._peek(2).type == TokenType.RBRACKET):
            # Postfix-array of a non-primitive / UDT element type, e.g.
            # ``var line[] lines = ...`` or ``var store[] xs = ...``. The
            # empty ``[]`` can only form a type here (a subscript index would
            # be non-empty), so this is unambiguously ``array<T>``. Without
            # this branch the ``[]`` is left unconsumed, the name fails to
            # parse, and the whole declaration is silently dropped.
            type_hint = self._parse_type_hint_string()
        elif (self._current().type == TokenType.IDENT
              and self._peek().type == TokenType.DOT
              and self._is_ident_typed_var_decl()):
            # Library type qualified by its import alias:
            # ``var lib.Type name = ...``.
            type_hint = self._parse_type_hint_string()

        name_tok = self._consume_name()
        self._consume(TokenType.EQUALS)
        value = self._parse_value()
        node = VarDecl(
            name=name_tok.value, value=value,
            is_var=is_var, is_varip=is_varip, type_hint=type_hint,
        )
        if qualifier is not None:
            node.annotations = {"qualifier": qualifier}
            if self._library and qualifier == "const":
                node.annotations["declared_const"] = True
        self._retain_declaration_names(node, name_tok)
        return self._set_loc(node, start_tok)

    def _parse_typed_decl(self) -> VarDecl:
        """Parse: float x = expr"""
        start_tok = self._current()
        type_hint = self._parse_type_hint_string()
        name_tok = self._consume_name()
        self._consume(TokenType.EQUALS)
        value = self._parse_value()
        node = VarDecl(name=name_tok.value, value=value, type_hint=type_hint)
        self._retain_declaration_names(node, name_tok)
        return self._set_loc(node, start_tok)

    def _is_tuple_assign(self) -> bool:
        """Look ahead to check if [a, b, ...] is followed by '=' (tuple assignment)."""
        depth = 0
        i = self.pos
        while i < len(self.tokens):
            tt = self.tokens[i].type
            if tt == TokenType.LBRACKET:
                depth += 1
            elif tt == TokenType.RBRACKET:
                depth -= 1
                if depth == 0:
                    # Check if next token is '=' (but not '==')
                    j = i + 1
                    if j < len(self.tokens) and self.tokens[j].type == TokenType.EQUALS:
                        # Make sure it's not ==
                        k = j + 1
                        if k >= len(self.tokens) or self.tokens[k].type != TokenType.EQUALS:
                            return True
                    return False
            elif tt in (TokenType.EOF_TOKEN,):
                return False
            i += 1
        return False

    def _parse_tuple_assign(self) -> TupleAssign:
        """Parse: [a, b, c] = expr"""
        start_tok = self._current()
        self._consume(TokenType.LBRACKET)
        names = []
        name_tokens = []
        while not self._check(TokenType.RBRACKET):
            # Allow underscore as discard placeholder
            if self._check(TokenType.IDENT):
                name_tok = self._consume(TokenType.IDENT)
            else:
                # Handle _ for tuple discard — lexer produces IDENT for _
                name_tok = self._advance()
            names.append(name_tok.value)
            name_tokens.append(name_tok)
            self._match(TokenType.COMMA)
        self._consume(TokenType.RBRACKET)
        self._consume(TokenType.EQUALS)
        value = self._parse_value()
        node = TupleAssign(names=names, value=value)
        self._retain_declaration_names(node, *name_tokens)
        return self._set_loc(node, start_tok)

    # -- Function definition --

    def _parse_param_type_annotation(self) -> str | None:
        """Consume an optional function-parameter type annotation and return it
        as a canonical hint string ('float', 'string', 'array<line>', 'pivot',
        'chart.point', ...), or ``None`` for a bare untyped param.

        Leaves the parser positioned at the parameter name. Supports the Pine
        qualifier prefixes (``series`` / ``simple`` / ``const`` — consumed but
        not part of the C++ type), builtin types, user-defined / drawing type
        names, and the ``T[]`` postfix-array shorthand (normalised to
        ``array<T>`` by ``_parse_type_hint_string``).
        """
        TYPE_TOKENS = {TokenType.TYPE_INT, TokenType.TYPE_FLOAT,
                       TokenType.TYPE_BOOL, TokenType.TYPE_STRING}
        # Optional qualifiers — they do not affect the C++ param type. A
        # qualifier word followed by ``,`` ``)`` or ``=`` is the parameter's
        # own name.
        while (self._check(TokenType.IDENT)
               and self._current().value in ("series", "simple", "const")
               and self._peek().type not in (
                   TokenType.COMMA, TokenType.RPAREN, TokenType.EQUALS)):
            self._advance()
        # Is there a type annotation before the parameter name? A word, also a
        # builtin type's, is a type only if followed by a name
        # (``line ln``), by ``[`` (``line[] arr``), or by ``<`` (the generic
        # collection syntax ``array<float> xs`` / ``matrix<float> m`` /
        # ``map<string,float> mp``). Without the ``<`` case the generic type is
        # mis-consumed as the parameter name and the whole function definition
        # silently fails to parse (its body leaks to top-level scope).
        has_type = False
        after_type = NAME_TOKENS | {TokenType.LBRACKET, TokenType.LT}
        if self._current().type in TYPE_TOKENS:
            has_type = self._peek().type in after_type
        elif self._check(TokenType.IDENT):
            nxt = self._peek().type
            if nxt in after_type:
                has_type = True
            elif nxt == TokenType.DOT:
                # A library type qualified by its import alias:
                # ``lib.Type name`` / ``lib.Type[] names``.
                i = self.pos + 1
                while (i + 1 < len(self.tokens)
                       and self.tokens[i].type == TokenType.DOT
                       and self.tokens[i + 1].type == TokenType.IDENT):
                    i += 2
                has_type = (
                    i < len(self.tokens)
                    and self.tokens[i].type in after_type
                )
        if not has_type:
            return None
        return self._parse_type_hint_string()

    def _parse_func_def(self) -> FuncDef:
        """Parse: name(param1, param2) => expr_or_block"""
        start_tok = self._current()
        name_tok = self._consume_name()
        name = name_tok.value
        self._functions.add(name)
        self._consume(TokenType.LPAREN)
        param_tokens = []
        param_type_hints: list = []
        param_defaults: list = []
        param_qualifiers: list = []
        while not self._check(TokenType.RPAREN):
            param_qualifiers.append(self._param_qualifier_ahead())
            # Consume the optional type annotation (builtin / user / drawing /
            # ``T[]``), returning the canonical hint string. Handles ``float[] arr``,
            # ``line[] ln``, ``color c``, ``SDZone z``, ``string tf``, as well as
            # the untyped bare-name case.
            hint = self._parse_param_type_annotation()
            param = self._consume_name()
            pdefault = None
            if self._check(TokenType.EQUALS):
                self._advance()  # consume '='
                pdefault = self._parse_expression()  # default value
            param_tokens.append(param)
            param_type_hints.append(hint)
            param_defaults.append(pdefault)
            self._match(TokenType.COMMA)
        self._consume(TokenType.RPAREN)
        self._skip_newlines()
        self._consume(TokenType.FAT_ARROW)

        params = [param.value for param in param_tokens]
        # Single expression or indented block
        if self._check(TokenType.NEWLINE):
            self._advance()
            self._consume(TokenType.INDENT)
            body = self._parse_block(*params)
            self._consume(TokenType.DEDENT)
            node = FuncDef(name=name, params=params, body=body, is_single_expr=False)
        else:
            body, is_single_expr = self._parse_inline_func_body(*params)
            node = FuncDef(
                name=name,
                params=params,
                body=body,
                is_single_expr=is_single_expr,
            )

        # Record per-param type hints + defaults (mirrors _parse_method_def) so
        # the analyzer can type UDT/string/array params and the codegen can emit
        # them with the correct C++ type (``pivot hi``, ``std::string s``).
        node.annotations = {
            "param_type_hints": param_type_hints,
            "param_defaults": param_defaults,
        }
        if self._library or any(param_qualifiers):
            # A library may overload a function by its parameters' qualifiers
            # alone (``simple string`` and ``series string``);
            # ``library_inline`` picks the overload by them. Script
            # definitions also retain qualifiers for signature comparisons.
            node.annotations["param_qualifiers"] = param_qualifiers
        self._retain_parameter_names(node, name_tok, param_tokens)
        return self._set_loc(node, start_tok)

    def _retain_parameter_names(
        self, node: FuncDef | MethodDef, name_tok: Token, params: list[Token],
    ) -> None:
        self._retain_declaration_names(node, name_tok)
        for index, param in enumerate(params):
            if param.type == TokenType.NA:
                # Keyword binding may give the parameter a private spelling.
                node.annotations["na_parameter"] = index, self._loc(param)

    def _param_qualifier_ahead(self) -> str | None:
        """The ``series`` / ``simple`` / ``const`` word a parameter's
        annotation starts with (``_parse_param_type_annotation`` consumes
        it), or None."""
        cur = self._current()
        if (cur.type == TokenType.IDENT and cur.value in ("series", "simple", "const")
                and self._peek().type not in (
                    TokenType.COMMA, TokenType.RPAREN, TokenType.EQUALS)):
            return cur.value
        return None

    def _parse_type_or_enum_decl(self):
        """Parse type or enum block declarations."""
        start_tok = self._current()
        kind = self._advance().value  # 'type' or 'enum'
        node = (self._parse_enum_decl(start_tok) if kind == "enum"
                else self._parse_type_decl(start_tok))
        self._declared_types.add(node.name)
        return node

    def _parse_type_decl(self, start_tok):
        """Parse: type Name\\n    float field = default"""
        name = self._consume(TokenType.IDENT).value
        self._skip_newlines()
        fields = []
        if self._check(TokenType.INDENT):
            self._advance()  # INDENT
            self._skip_newlines()
            while not self._check(TokenType.DEDENT) and not self._at_end():
                # Parse field: [varip] type_name field_name [= default]
                is_varip = self._match(TokenType.VARIP) is not None
                type_name = self._parse_type_hint_string()

                field_name = self._consume_name().value
                default = None
                if self._check(TokenType.EQUALS) and self._peek().type != TokenType.EQUALS:
                    self._advance()  # =
                    default = self._parse_expression_in_slot("type field default")
                fields.append(TypeField(type_name=type_name, name=field_name,
                                        default=default, is_varip=is_varip))
                self._skip_newlines()
            self._consume(TokenType.DEDENT)
        node = TypeDecl(name=name, fields=fields)
        return self._set_loc(node, start_tok)

    def _parse_enum_decl(self, start_tok):
        """Parse: enum Name\\n    Member1 [= expr]\\n    Member2"""
        name = self._consume(TokenType.IDENT).value
        self._skip_newlines()
        members = []
        member_values: dict = {}
        if self._check(TokenType.INDENT):
            self._advance()  # INDENT
            self._skip_newlines()
            while not self._check(TokenType.DEDENT) and not self._at_end():
                if self._current().type in NAME_TOKENS:
                    mname = self._advance().value
                    members.append(mname)
                    if (self._check(TokenType.EQUALS)
                            and self._peek().type != TokenType.EQUALS):
                        self._advance()  # =
                        member_values[mname] = self._parse_expression_in_slot("enum title")
                else:
                    self._advance()  # skip unexpected tokens
                self._skip_newlines()
            self._consume(TokenType.DEDENT)
        node = EnumDecl(name=name, members=members, member_values=member_values)
        return self._set_loc(node, start_tok)

    def _parse_method_def(self):
        """Parse: method name(TypeName self, params...) => body"""
        start_tok = self._advance()  # consume 'method'
        name_tok = self._consume_name()
        name = name_tok.value
        self._consume(TokenType.LPAREN)
        receiver_loc = self._loc(self._current())
        # The receiver always needs a type. In ``series this`` the word
        # can only be a declared type; in ``series T this`` it qualifies T.
        # A suffix such as ``[]`` belongs to the type it follows.
        qualifier = self._param_qualifier_ahead()
        if (qualifier is not None and self._peek().type in NAME_TOKENS
                and (qualifier not in self._declared_types
                     or self._peek(2).type not in (TokenType.COMMA, TokenType.RPAREN))):
            self._advance()
        else:
            qualifier = None
        type_name = self._parse_type_hint_string()
        param_tokens = [self._consume_name()]  # 'self' or user's name
        param_type_hints = [type_name]
        # Preserve per-param default expressions so codegen can substitute
        # them at the UDT-method call site when a caller omits trailing
        # args.
        param_defaults: list = [None]
        param_qualifiers: list = [qualifier]
        while self._match(TokenType.COMMA):
            # Optional ``series``/``simple``/``const`` qualifiers and type
            # annotation: ``line ln`` / ``float[] arr`` / ``array<float> xs``
            # / ``series float x`` / ``lib.Type t``.
            param_qualifiers.append(self._param_qualifier_ahead())
            param_type = self._parse_param_type_annotation()
            param = self._consume_name()
            pdefault = None
            if self._check(TokenType.EQUALS):
                self._advance()
                pdefault = self._parse_expression()
            param_tokens.append(param)
            param_type_hints.append(param_type)
            param_defaults.append(pdefault)
        self._consume(TokenType.RPAREN)
        self._skip_newlines()
        self._consume(TokenType.FAT_ARROW)

        params = [param.value for param in param_tokens]
        if self._check(TokenType.NEWLINE):
            self._advance()
            self._consume(TokenType.INDENT)
            body = self._parse_block(*params)
            self._consume(TokenType.DEDENT)
            node = MethodDef(name=name, type_name=type_name, params=params, body=body)
        else:
            body, is_single_expr = self._parse_inline_func_body(*params)
            node = MethodDef(
                name=name,
                type_name=type_name,
                params=params,
                body=body,
                is_single_expr=is_single_expr,
            )
        node.annotations = {
            "param_type_hints": param_type_hints,
            "param_defaults": param_defaults,
            "receiver_loc": receiver_loc,
            # Preserve authored use even if request lowering replaces the
            # only expression that reads the receiver with na.
            "receiver_used": method_receiver_is_used(node),
        }
        if any(param_qualifiers):
            # Keep method contracts separate from the library linker's
            # established qualifier-only overload-selection metadata.
            node.annotations["method_param_qualifiers"] = param_qualifiers
        self._retain_parameter_names(node, name_tok, param_tokens)
        return self._set_loc(node, start_tok)

    # -- Control flow --

    def _parse_if_stmt(self) -> IfStmt:
        start_tok = self._current()
        self._consume(TokenType.IF)
        condition = self._parse_expression()

        self._consume(TokenType.NEWLINE)
        self._consume(TokenType.INDENT)
        body = self._parse_block()
        self._consume(TokenType.DEDENT)

        else_body: list = []
        if self._check(TokenType.ELSE):
            self._advance()
            if self._check(TokenType.IF):
                # else if -> nested IfStmt in else_body.  The ladder recurses
                # once per branch at one indentation.
                self._enter(self._current())
                try:
                    chained = self._parse_if_stmt()
                finally:
                    self._depth -= 1
                chained.annotations = {**(chained.annotations or {}),
                                       ELSE_IF_ANNOTATION: True}
                else_body = [chained]
            else:
                self._consume(TokenType.NEWLINE)
                self._consume(TokenType.INDENT)
                else_body = self._parse_block()
                self._consume(TokenType.DEDENT)

        node = IfStmt(condition=condition, body=body, else_body=else_body)
        return self._set_loc(node, start_tok)

    def _parse_for_stmt(self):
        start_tok = self._current()
        self._consume(TokenType.FOR)

        # Check for for...in: for [a, b] in arr (destructured)
        if self._check(TokenType.LBRACKET):
            self._advance()  # [
            name_tokens = []
            while not self._check(TokenType.RBRACKET):
                name_tokens.append(self._consume_name())
                self._match(TokenType.COMMA)
            vars_list = [token.value for token in name_tokens]
            self._consume(TokenType.RBRACKET)
            self._consume(TokenType.IN)
            iterable = self._parse_expression()
            self._consume(TokenType.NEWLINE)
            self._consume(TokenType.INDENT)
            body = self._parse_block(*vars_list)
            self._consume(TokenType.DEDENT)
            node = ForInStmt(vars=vars_list, iterable=iterable, body=body)
            self._retain_declaration_names(node, *name_tokens)
            return self._set_loc(node, start_tok)

        var_token = self._consume_name()
        var_name = var_token.value

        # for x in arr
        if self._check(TokenType.IN):
            self._advance()  # consume 'in'
            iterable = self._parse_expression()
            self._consume(TokenType.NEWLINE)
            self._consume(TokenType.INDENT)
            body = self._parse_block(var_name)
            self._consume(TokenType.DEDENT)
            node = ForInStmt(var=var_name, iterable=iterable, body=body)
            self._retain_declaration_names(node, var_token)
            return self._set_loc(node, start_tok)

        # Traditional: for var = start to end [by step]
        self._consume(TokenType.EQUALS)
        start = self._parse_expression_in_slot("for start")
        self._consume(TokenType.TO)
        step = None
        step_location = None
        with self._name_scope(var_name):
            end = self._parse_expression_in_slot("for end")
            if self._match(TokenType.BY):
                step_location = self._loc(self._current())
                step = self._parse_expression()
                last_token = self.tokens[self.pos - 1]
                if last_token.line == step_location.line:
                    step_location.end_col = last_token.end_col
            self._consume(TokenType.NEWLINE)
            self._consume(TokenType.INDENT)
            body = self._parse_block()
        self._consume(TokenType.DEDENT)
        node = ForStmt(var=var_name, start=start, end=end, step=step, body=body,
                       rules=self._dialect.loops)
        if step_location is not None:
            node.annotations = {"for_step_location": step_location}
        return self._set_loc(node, start_tok)

    def _parse_while_stmt(self) -> WhileStmt:
        start_tok = self._current()
        self._consume(TokenType.WHILE)
        condition = self._parse_expression()
        self._consume(TokenType.NEWLINE)
        self._consume(TokenType.INDENT)
        body = self._parse_block()
        self._consume(TokenType.DEDENT)
        node = WhileStmt(condition=condition, body=body)
        return self._set_loc(node, start_tok)

    def _parse_switch_stmt(self) -> SwitchStmt:
        start_tok = self._current()
        self._consume(TokenType.SWITCH)

        # Optional expression after switch
        expr = None
        if not self._check(TokenType.NEWLINE):
            expr = self._parse_expression()

        self._consume(TokenType.NEWLINE)
        self._consume(TokenType.INDENT)

        cases = []
        default_body = []
        default_token = None
        self._skip_newlines()
        while not self._check(TokenType.DEDENT) and not self._at_end():
            # Default case: => body
            if self._check(TokenType.FAT_ARROW):
                if default_token is None:
                    default_token = self._current()
                self._advance()
                if self._check(TokenType.NEWLINE):
                    self._advance()
                    self._consume(TokenType.INDENT)
                    default_body = self._parse_block()
                    self._consume(TokenType.DEDENT)
                else:
                    default_body = self._parse_arm_line()
            else:
                if default_token is not None and not self._dialect.grammar.case_after_default(cases):
                    raise ParseError(
                        "Mismatched input '=>' expecting set 'a case expression'.",
                        default_token,
                    )
                # case_expr => body
                case_expr = self._parse_expression()
                self._consume(TokenType.FAT_ARROW)
                if self._check(TokenType.NEWLINE):
                    self._advance()
                    self._consume(TokenType.INDENT)
                    case_body = self._parse_block()
                    self._consume(TokenType.DEDENT)
                else:
                    case_body = self._parse_arm_line()
                cases.append((case_expr, case_body))
            self._skip_newlines()

        self._consume(TokenType.DEDENT)
        node = SwitchStmt(expr=expr, cases=cases, default_body=default_body)
        return self._set_loc(node, start_tok)

    def _parse_arm_line(self) -> list:
        """The block of a ``switch`` arm written on its ``=>`` line.

        Pine joins one-line statements with commas, and an arm's line is such
        a block: an arm may be ``=> runtime.error(...), ""``, the stop and then
        a value of the arm's type. TradingView runs the statements left
        to right and the arm's value is the last one's, as for a block written
        below the arrow; a declaration or an assignment may be one of them
        (``tests/fixtures/tail_f_tv``). A lone expression is the node an arm
        always held.
        """
        with self._expression_slot("inline switch arm"), self._name_scope():
            return self._parse_arm_simple_statements()

    def _parse_arm_simple_statements(self) -> list:
        first_token = self._current()
        body: list = []
        while True:
            if self._arm_line_statement_ahead():
                self._extend_statement_list(body, self._parse_single_statement(
                    allow_comma_continuation=True,
                ))
            else:
                body.append(self._parse_line_expr_or_assignment())
            if not self._match(TokenType.COMMA):
                if first_token.starts_indent_continuation:
                    self._expect_statement_end(allow_physical_line_break=False)
                return body
            if self._check(TokenType.NEWLINE) or self._check(TokenType.DEDENT) or self._at_end():
                return body

    def _parse_line_expr_or_assignment(self):
        """Parse one expression or compound assignment in a switch arm."""
        start_tok = self._current()
        expr = self._parse_expression()
        if self._current().type in COMPOUND_ASSIGN_OPS:
            op = COMPOUND_ASSIGN_OPS[self._advance().type]
            node = Assignment(target=expr, op=op, value=self._parse_expression())
            return self._set_loc(node, start_tok)
        return ExprStmt(expr=expr)

    def _parse_inline_func_body(self, *params: str) -> tuple[list, bool]:
        """Parse a function or method body written after ``=>``.

        Use the block's statement parser and flattening so commas never move
        a statement outside the callable's scope. A lone expression keeps its
        historical ``is_single_expr=True`` representation. An ``if`` or
        ``switch`` opened after the arrow stays a bare statement as in an
        indented function body, including its branch types and implicit na.
        """
        first_token = self._current()
        body: list = []
        with self._name_scope(*params):
            self._extend_statement_list(
                body, self._parse_statement(allow_comma_continuation=True),
            )
        if first_token.starts_indent_continuation and not self._check(TokenType.COMMA):
            # A wrapped arrow body ends at a real statement boundary; physical
            # line numbers cannot split adjacent expressions on its logical line.
            self._expect_statement_end(allow_physical_line_break=False)
        return body, len(body) == 1 and isinstance(body[0], ExprStmt)

    def _arm_line_statement_ahead(self) -> bool:
        """Whether an arm line's next statement is one no expression starts:
        a declaration, an assignment to a name, ``break`` or ``continue``.
        (A call is never a function definition here, so ``f(a)`` before the
        next arm's ``=>`` stays a call.)"""
        cur, nxt = self._current(), self._peek()
        if cur.type in (TokenType.VAR, TokenType.VARIP,
                        TokenType.BREAK, TokenType.CONTINUE):
            return True
        if cur.type in TYPE_KEYWORDS and (
                (nxt.type in NAME_TOKENS
                 and self._peek(2).type == TokenType.EQUALS)
                or (nxt.type == TokenType.LBRACKET
                    and self._peek(2).type == TokenType.RBRACKET)):
            return True
        if cur.type == TokenType.LBRACKET:
            return self._is_tuple_assign()
        if cur.type not in NAME_TOKENS:
            return False
        if cur.value in ("const", "series", "simple") and (
                nxt.type in TYPE_KEYWORDS
                or (nxt.type == TokenType.IDENT
                    and self._is_ident_typed_var_decl(offset=1))):
            return True
        return (self._is_ident_typed_var_decl()
                or (nxt.type == TokenType.EQUALS
                    and self._peek(2).type != TokenType.EQUALS)
                or nxt.type in COMPOUND_ASSIGN_OPS)

    # -- Block parsing --

    def _parse_block(self, *names: str) -> list:
        self._enter(self._current())
        try:
            with self._name_scope(*names):
                return self._parse_block_statements()
        finally:
            self._depth -= 1

    def _parse_block_statements(self) -> list:
        stmts: list = []
        self._skip_newlines()
        while not self._check(TokenType.DEDENT) and not self._at_end():
            try:
                self._extend_statement_list(stmts, self._parse_statement())
                self._expect_statement_end()
            except ParseError as error:
                self._raise_syntax_error(error)
            self._skip_newlines()
        return stmts

    # ------------------------------------------------------------------
    # Expression parsing (precedence climbing)
    # ------------------------------------------------------------------
    #
    # Precedence (lowest to highest):
    #   1. Ternary: ? :
    #   2. Logical OR: or
    #   3. Logical AND: and
    #   4. Comparison equality: == !=
    #   5. Comparison relation: > < >= <=
    #   6. Addition: + -
    #   7. Multiplication: * / %
    #   8. Unary: not - +
    #   9. Postfix: [n] .member (args)
    #  10. Primary: literals, identifiers, (expr)

    def _parse_expression(self):
        self._enter(self._current())
        try:
            if (self._expression_slots
                    and self._current().type in (TokenType.IF, TokenType.SWITCH)):
                cur = self._current()
                raise ParseError(
                    f"Unexpected token {cur.type.name}({cur.value!r})", cur,
                )
            # if/switch can be used as expressions (RHS of assignments)
            if self._check(TokenType.IF):
                return self._parse_if_expr()
            if self._check(TokenType.SWITCH):
                return self._parse_switch_expr()
            return self._parse_ternary()
        finally:
            self._depth -= 1

    def _parse_value(self):
        """The right side of a declaration or an assignment, where a loop can
        stand, too: ``x = for i = 0 to 3``.

        It gives what the last line of its body left on its last pass, as a
        loop at the end of an ``if`` does. So it is read as the value of an
        ``if`` that always runs, and has no rules of its own.
        """
        start_tok = self._current()
        parse_loop = {
            TokenType.FOR: self._parse_for_stmt, TokenType.WHILE: self._parse_while_stmt,
        }.get(start_tok.type)
        if parse_loop is None or self._expression_slots:
            return self._parse_expression()
        always = self._set_loc(BoolLiteral(value=True), start_tok)
        loop = parse_loop()
        loop.annotations = {**(loop.annotations or {}), LOOP_VALUE_ANNOTATION: None}
        return self._set_loc(IfStmt(condition=always, body=[loop]), start_tok)

    def _parse_if_expr(self):
        """Parse if/else as an expression (returns IfStmt, codegen handles it)."""
        return self._parse_if_stmt()

    def _parse_switch_expr(self):
        """Parse switch as an expression (returns SwitchStmt, codegen handles it)."""
        return self._parse_switch_stmt()

    def _parse_ternary(self):
        start_tok = self._current()
        expr = self._parse_or()
        if self._match(TokenType.QUESTION):
            self._skip_newlines()
            true_val = self._parse_expression_in_slot("ternary operand")
            self._skip_newlines()
            self._consume(TokenType.COLON, "Expected ':' in ternary")
            self._skip_newlines()
            false_val = self._parse_expression_in_slot("ternary operand")
            node = Ternary(condition=expr, true_val=true_val, false_val=false_val)
            return self._set_loc(node, start_tok)
        return expr

    def _parse_or(self):
        return self._parse_logical(TokenType.OR, self._parse_and)

    def _parse_and(self):
        return self._parse_logical(TokenType.AND, self._parse_comparison)

    def _parse_logical(self, operator: TokenType, parse_operand):
        # A library expression can be emitted in its caller (e.g. a default
        # argument). Its control flow belongs to the source that wrote it.
        evaluation = self._dialect.grammar.operations.logical
        return self._parse_chain(
            parse_operand, operator, annotations={"logical_evaluation": evaluation})

    def _parse_not(self):
        return self._parse_unary()

    def _parse_comparison(self):
        return self._parse_chain(self._parse_relational, TokenType.EQEQ, TokenType.NOTEQ)

    def _parse_relational(self):
        return self._parse_chain(
            self._parse_addition, TokenType.GT, TokenType.LT, TokenType.GE, TokenType.LE)

    def _parse_chain(self, parse_operand, *operators: TokenType, annotations=None):
        """Collect the operands at one precedence level before building the tree."""
        start_tok = self._current()
        operands = [(None, parse_operand())]
        while (op := self._match(*operators)) is not None:
            operands.append((op.value, parse_operand()))
        return self._chain(operands, start_tok, annotations)

    def _parse_addition(self):
        return self._parse_chain(
            self._parse_multiplication, TokenType.PLUS, TokenType.MINUS)

    def _parse_multiplication(self):
        return self._parse_chain(
            self._parse_not, TokenType.STAR, TokenType.SLASH, TokenType.PERCENT)

    def _parse_unary(self):
        if self._check(TokenType.NOT):
            start_tok = self._current()
            self._enter(start_tok)
            self._advance()
            consecutive_not = self._check(TokenType.NOT)
            try:
                operand = self._parse_unary()
            finally:
                self._depth -= 1
            node = UnaryOp(op="not", operand=operand)
            # Parentheses disappear from the AST; retain adjacent keyword provenance.
            if consecutive_not:
                node.annotations = {"consecutive_not": True}
            return self._set_loc(node, start_tok)
        if self._check(TokenType.MINUS):
            start_tok = self._current()
            self._enter(start_tok)
            self._advance()
            try:
                operand = self._parse_unary()
            finally:
                self._depth -= 1
            node = UnaryOp(op="-", operand=operand)
            return self._set_loc(node, start_tok)
        if self._check(TokenType.PLUS):
            start_tok = self._current()
            self._enter(start_tok)
            self._advance()
            try:
                operand = self._parse_unary()
            finally:
                self._depth -= 1
            node = UnaryOp(op="+", operand=operand)
            return self._set_loc(node, start_tok)
        return self._parse_postfix()

    def _parse_postfix(self):
        chain_tok = self._current()
        expr = self._parse_primary()
        # Whether ``expr`` is a history reference this chain wrote, not one in
        # parentheses: TradingView refuses a member straight after it
        # (``c[1].v``, CE10011; ``b[1].get_top()``, CE10010), which the
        # support checker reports (HISTORY_MEMBER_ANNOTATION), and a second
        # bracket (``a[1][0]``, CE10156; SECOND_BRACKET_ANNOTATION).
        after_subscript = False
        while True:
            # Subscript: expr[index]
            if self._check(TokenType.LBRACKET):
                start_tok = self._current()
                self._advance()
                index = self._parse_expression()
                self._consume(TokenType.RBRACKET)
                expr = Subscript(object=expr, index=index)
                self._set_loc(expr, start_tok)
                if after_subscript:
                    expr.annotations = {SECOND_BRACKET_ANNOTATION: True}
                after_subscript = True
                self._check_chain(expr, chain_tok)
                continue

            # Member access: expr.member  or  expr.member(args)
            elif self._check(TokenType.DOT):
                self._advance()
                member_tok = self._consume_member_name()

                template_args = []
                if self._looks_like_call_template_args():
                    template_args = self._parse_template_args()

                annotations = {}
                if template_args:
                    annotations["template_args"] = template_args
                if after_subscript:
                    annotations[HISTORY_MEMBER_ANNOTATION] = True
                if self._check(TokenType.LPAREN):
                    # Build callee as MemberAccess, then parse call
                    callee = MemberAccess(object=expr, member=member_tok.value)
                    self._set_loc(callee, member_tok)
                    if annotations:
                        callee.annotations = annotations
                    expr = self._parse_call_with_callee(callee)
                else:
                    expr = MemberAccess(object=expr, member=member_tok.value)
                    self._set_loc(expr, member_tok)
                    if annotations:
                        expr.annotations = annotations

            # Direct call: expr(args) — needed for identifiers followed by (
            elif self._check(TokenType.LPAREN) and self._is_call_position(expr):
                expr = self._parse_call_with_callee(expr)
            else:
                break
            after_subscript = False
            self._check_chain(expr, chain_tok)
        return expr

    def _is_call_position(self, expr) -> bool:
        """Check if the current LPAREN should be treated as a function call."""
        return isinstance(expr, (Identifier, MemberAccess))

    def _consume_member_name(self) -> Token:
        """Consume the name written after a dot."""
        return self._consume_name("Expected member name")

    def _parse_call_with_callee(self, callee) -> FuncCall:
        """Parse (args, kwargs) after callee expression."""
        start_tok = self._current()
        self._consume(TokenType.LPAREN)
        args, kwargs, call_arg_order = self._parse_call_args()
        self._consume(TokenType.RPAREN)
        node = FuncCall(callee=callee, args=args, kwargs=kwargs)
        node.annotations = {"call_arg_order": call_arg_order}
        return self._set_loc(node, start_tok)

    def _parse_call_args(self) -> tuple[list, dict, ArgOrder]:
        """Parse function call arguments and keyword arguments."""
        args: list = []
        kwargs: dict = {}
        call_arg_order: list = []

        while not self._check(TokenType.RPAREN) and not self._at_end():
            # A call label is a name before =. A keyword there can be nothing
            # else (``request.currency_rate(to = ...)``).
            current = self._current()
            if ((current.type in NAME_TOKENS or current.type == KEYWORDS.get(current.value))
                    and self._peek().type == TokenType.EQUALS
                    and self._peek(2).type != TokenType.EQUALS):
                key_tok = self._advance()
                repeated = key_tok.value in kwargs
                if (repeated and
                        self._dialect.grammar.operations.repeated_argument == "refused"):
                    raise CompileError(
                        [
                            Diagnostic(
                                level=Level.ERROR,
                                phase=Phase.PARSER,
                                location=self._loc(key_tok),
                                message=(
                                    "duplicate keyword argument "
                                    f"'{key_tok.value}'"
                                ),
                                hint=(
                                    f"Remove one '{key_tok.value}=' binding; "
                                    "a keyword argument may be specified only once."
                                ),
                            )
                        ]
                    )
                self._advance()  # consume =
                val = self._parse_expression()
                val.annotations = {
                    **(val.annotations or {}), "keyword_location": self._loc(key_tok),
                }
                if not repeated:  # The first one counts.
                    kwargs[key_tok.value] = val
                    call_arg_order.append(val)
            else:
                val = self._parse_expression()
                args.append(val)
                call_arg_order.append(val)

            if self._match(TokenType.COMMA) and self._check(TokenType.RPAREN):
                raise ParseError(
                    "A function call cannot end with a trailing comma.", self._current(),
                )

        return args, kwargs, ArgOrder(call_arg_order)

    # -- Primary expressions --

    def _parse_primary(self):
        cur = self._current()

        # Array/tuple literal: [expr, expr, ...]
        # Produces a TupleLiteral node with all elements preserved.
        if cur.type == TokenType.LBRACKET:
            self._advance()
            elements = []
            while not self._check(TokenType.RBRACKET) and not self._at_end():
                elements.append(self._parse_expression())
                self._match(TokenType.COMMA)
            self._consume(TokenType.RBRACKET)
            node = TupleLiteral(elements=elements)
            return self._set_loc(node, cur)

        # Parenthesized expression
        if cur.type == TokenType.LPAREN:
            self._advance()
            expr = self._parse_expression()
            self._consume(TokenType.RPAREN)
            return expr

        # Number literal
        if cur.type == TokenType.NUMBER:
            self._advance()
            try:
                if "." in cur.value or "e" in cur.value or "E" in cur.value:
                    val = float(cur.value)
                    out_of_range = not math.isfinite(val)
                else:
                    val = int(cur.value)
                    # Recorded on TradingView: a whole number that no 64 bits hold is a float.
                    if val > (1 << 64) - 1:
                        val = float(val)
                    out_of_range = False
            except (ValueError, OverflowError):
                out_of_range = True
            if out_of_range:
                raise limit_error(
                    "Numeric literal exceeds the generated C++ range.",
                    self._loc(cur), Phase.PARSER,
                )
            node = NumberLiteral(value=val)
            return self._set_loc(node, cur)

        # String literal
        if cur.type == TokenType.STRING:
            self._advance()
            node = StringLiteral(value=cur.value)
            return self._set_loc(node, cur)

        # Boolean literals
        if cur.type == TokenType.TRUE:
            self._advance()
            node = BoolLiteral(value=True)
            return self._set_loc(node, cur)
        if cur.type == TokenType.FALSE:
            self._advance()
            node = BoolLiteral(value=False)
            return self._set_loc(node, cur)

        # Color literal
        if cur.type == TokenType.COLOR:
            self._advance()
            node = ColorLiteral(value=cur.value)
            return self._set_loc(node, cur)

        # A call still names a function when a variable is named na.
        if cur.type == TokenType.NA:
            self._advance()
            if self._check(TokenType.LPAREN):
                # na used as function call
                callee = Identifier(name="na")
                self._set_loc(callee, cur)
                return self._parse_call_with_callee(callee)
            node = Identifier(name=cur.value) if self._na_is_declared else NaLiteral()
            return self._set_loc(node, cur)

        # Type keywords used as values (e.g., type=float in input kwargs)
        if cur.type in TYPE_KEYWORDS:
            self._advance()
            node = Identifier(name=cur.value)
            return self._set_loc(node, cur)

        # Identifier (may be followed by function call via postfix)
        if cur.type == TokenType.IDENT:
            self._advance()
            node = Identifier(name=cur.value)
            return self._set_loc(node, cur)

        raise ParseError(f"Unexpected token {cur.type.name}({cur.value!r})", cur)
