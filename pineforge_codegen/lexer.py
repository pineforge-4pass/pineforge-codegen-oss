"""Lexer for PineScript v6 source code.

Points to know:
- Token carries end_col for span tracking
- Scientific notation support (1.5e-3)
- Leading-dot float support (.5 -> 0.5)
- PERCENT_EQUALS operator (%=)
- IMPORT keyword (``method`` is a name; the parser reads a method declaration)
- Uses Diagnostic/CompileError for malformed tokens instead of silent skips
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from pineforge_codegen.dialects import source_version
from pineforge_codegen.errors import (
    CompileError,
    Diagnostic,
    Level,
    Phase,
    SourceLocation,
)
from pineforge_codegen.limits import (
    MAX_NESTING_DEPTH, TimeBudget, check_source_size, limit_error,
)
from pineforge_codegen.source_dialect import SourceDialect


class TokenType(Enum):
    # Literals
    NUMBER = auto()
    STRING = auto()
    IDENT = auto()

    # Structure
    NEWLINE = auto()
    INDENT = auto()
    DEDENT = auto()
    EOF_TOKEN = auto()

    # Delimiters
    LPAREN = auto()
    RPAREN = auto()
    LBRACKET = auto()
    RBRACKET = auto()
    COMMA = auto()
    DOT = auto()

    # Assignment
    EQUALS = auto()
    COLON_EQUALS = auto()
    PLUS_EQUALS = auto()
    MINUS_EQUALS = auto()
    STAR_EQUALS = auto()
    SLASH_EQUALS = auto()
    PERCENT_EQUALS = auto()

    # Arithmetic
    PLUS = auto()
    MINUS = auto()
    STAR = auto()
    SLASH = auto()
    PERCENT = auto()

    # Comparison
    EQEQ = auto()       # ==
    NOTEQ = auto()      # !=
    GT = auto()         # >
    LT = auto()         # <
    GE = auto()         # >=
    LE = auto()         # <=

    # Logical (keywords)
    AND = auto()
    OR = auto()
    NOT = auto()

    # Ternary
    QUESTION = auto()
    COLON = auto()

    # Arrow
    FAT_ARROW = auto()  # =>

    # Keywords
    IF = auto()
    ELSE = auto()
    FOR = auto()
    WHILE = auto()
    SWITCH = auto()
    BREAK = auto()
    CONTINUE = auto()
    VAR = auto()
    VARIP = auto()
    TO = auto()
    BY = auto()
    TRUE = auto()
    FALSE = auto()
    NA = auto()
    IMPORT = auto()
    IN = auto()

    # Color literal (#rrggbb / #rrggbbaa)
    COLOR = auto()

    # Type keywords
    TYPE_INT = auto()
    TYPE_FLOAT = auto()
    TYPE_BOOL = auto()
    TYPE_STRING = auto()


@dataclass
class Token:
    type: TokenType
    value: str
    line: int
    col: int
    end_col: int = 0
    starts_indent_continuation: bool = False

    def __post_init__(self) -> None:
        # Default end_col to col + len(value) if not explicitly set
        if self.end_col == 0:
            self.end_col = self.col + len(self.value)

    def __repr__(self) -> str:
        return f"Token({self.type.name}, {self.value!r}, L{self.line}:{self.col}-{self.end_col})"


KEYWORDS: dict[str, TokenType] = {
    "if": TokenType.IF,
    "else": TokenType.ELSE,
    "for": TokenType.FOR,
    "while": TokenType.WHILE,
    "switch": TokenType.SWITCH,
    "break": TokenType.BREAK,
    "continue": TokenType.CONTINUE,
    "var": TokenType.VAR,
    "varip": TokenType.VARIP,
    "to": TokenType.TO,
    "by": TokenType.BY,
    "not": TokenType.NOT,
    "and": TokenType.AND,
    "or": TokenType.OR,
    "true": TokenType.TRUE,
    "false": TokenType.FALSE,
    "na": TokenType.NA,
    "import": TokenType.IMPORT,
    "in": TokenType.IN,
    "int": TokenType.TYPE_INT,
    "float": TokenType.TYPE_FLOAT,
    "bool": TokenType.TYPE_BOOL,
    "string": TokenType.TYPE_STRING,
}

# The words above that Pine does not keep for itself: a script may give one to
# anything it names, but not to a type or an enum.
NAME_KEYWORDS = frozenset({"int", "float", "bool", "string", "na"})


def _normalize_line_endings(source: str) -> str:
    """Fold CRLF everywhere and lone CR only outside string literals."""
    if "\r" not in source:
        return source
    parts: list[str] = []
    start = pos = 0
    delimiter = ""
    while pos < len(source):
        ch = source[pos]
        if delimiter:
            if ch == "\r" and source.startswith("\r\n", pos):
                parts.extend((source[start:pos], "\n"))
                pos += 2
                start = pos
                if len(delimiter) == 1:
                    # Same recovery as _read_quoted at an unwrapped line end.
                    nxt = indent = pos
                    while indent < len(source) and source[indent] in " \t":
                        indent += 1
                    if indent == nxt or indent >= len(source) or source[indent] in "\r\n":
                        delimiter = ""
                continue
            if ch == "\\":
                if source.startswith("\\\r\n", pos):
                    parts.extend((source[start:pos + 1], "\n"))
                    pos += 3
                    start = pos
                    continue
                pos += 2
                continue
            if source.startswith(delimiter, pos):
                pos += len(delimiter)
                delimiter = ""
                continue
            if len(delimiter) == 1 and ch == "\n":
                # Match _read_quoted's recovery at an unwrapped line end.
                nxt = indent = pos + 1
                while indent < len(source) and source[indent] in " \t":
                    indent += 1
                if indent == nxt or indent >= len(source) or source[indent] in "\r\n":
                    delimiter = ""
        elif source.startswith("//", pos):
            # Quotes in a comment never open a string on a following line.
            while pos < len(source) and source[pos] not in "\r\n":
                pos += 1
            continue
        elif ch in "\"'":
            delimiter = ch * 3 if source.startswith(ch * 3, pos) else ch
            pos += len(delimiter)
            continue
        elif ch == "\r":
            parts.extend((source[start:pos], "\n"))
            pos += 2 if source.startswith("\r\n", pos) else 1
            start = pos
            continue
        pos += 1
    parts.append(source[start:])
    return "".join(parts)


class Tokens(list[Token]):
    """A token stream carries its grammar even without the source text."""

    def __init__(self, version: int | None):
        super().__init__()
        self.version = version
        self.dialect = SourceDialect.bind(version)


class Lexer:
    """Converts PineScript v6 source string into a list of tokens."""

    # These trailing tokens require another operand on the logical line.
    # Outside parentheses/brackets these suppress the logical line boundary.
    CONTINUATION_TOKENS = {
        TokenType.AND, TokenType.OR,
        TokenType.PLUS, TokenType.MINUS, TokenType.STAR, TokenType.SLASH,
        TokenType.PERCENT,
        TokenType.GT, TokenType.LT, TokenType.GE, TokenType.LE,
        TokenType.EQEQ, TokenType.NOTEQ,
        TokenType.QUESTION, TokenType.COLON,
        TokenType.COMMA, TokenType.DOT,
        TokenType.EQUALS, TokenType.COLON_EQUALS,
        TokenType.PLUS_EQUALS, TokenType.MINUS_EQUALS,
        TokenType.STAR_EQUALS, TokenType.SLASH_EQUALS,
        TokenType.PERCENT_EQUALS,
    }
    # What a logical line begins behind, and the words that have a block below them.
    _LINE_BOUNDS = frozenset({TokenType.NEWLINE, TokenType.INDENT, TokenType.DEDENT})
    _BLOCK_WORDS = frozenset({
        TokenType.IF, TokenType.ELSE, TokenType.FOR, TokenType.WHILE, TokenType.SWITCH,
    })

    def __init__(self, source: str, filename: str = "<input>",
                 budget: TimeBudget | None = None) -> None:
        check_source_size(source, filename)
        self.source = _normalize_line_endings(source)
        self.tokens = Tokens(source_version(self.source))
        grammar = self.tokens.dialect.grammar
        self._is_digit = grammar.digit
        self._is_ident_char = grammar.ident_char
        self._is_ident_start = grammar.ident_start
        self._color_width = grammar.color_width
        self.filename = filename
        self.pos = 0
        self.line = 1
        self.col = 1
        self.indent_stack: list[int] = [0]
        # The width in columns of the first line of each open block.
        self._block_widths: list[int] = [0]
        self.paren_depth = 0  # Track () and [] nesting to suppress NEWLINE/INDENT/DEDENT
        self._in_continuation = False  # True when current line is a continuation
        self._logical_line_has_arrow = False
        self._comma_line_start = 0
        self._diagnostics: list[Diagnostic] = []
        self._budget = budget

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        return self.source[idx] if idx < len(self.source) else "\0"

    def _advance(self) -> str:
        ch = self.source[self.pos]
        self.pos += 1
        if ch == "\n":
            self.line += 1
            self.col = 1
        else:
            self.col += 1
        if self._budget is not None and self.pos % 1024 == 0:
            self._budget.check(
                SourceLocation(self.filename, self.line, self.col, self.col + 1),
                Phase.LEXER,
            )
        return ch

    def _at_end(self) -> bool:
        return self.pos >= len(self.source)

    def _emit(self, tt: TokenType, value: str, line: int, col: int, end_col: int | None = None) -> None:
        if end_col is None:
            end_col = col + len(value)
        self.tokens.append(Token(tt, value, line, col, end_col))
        if tt == TokenType.FAT_ARROW:
            self._logical_line_has_arrow = True
        elif tt == TokenType.COMMA and self.paren_depth == 0:
            self._comma_line_start = self.pos - self.col + 1

    def _emit_diagnostic(self, message: str, line: int, col: int, end_col: int, hint: str | None = None) -> None:
        loc = SourceLocation(file=self.filename, line=line, col=col, end_col=end_col)
        diag = Diagnostic(level=Level.ERROR, phase=Phase.LEXER, location=loc, message=message, hint=hint)
        self._diagnostics.append(diag)

    def _skip_line(self) -> None:
        while not self._at_end() and self.source[self.pos] != "\n":
            self._advance()
        if not self._at_end():
            self._advance()

    def _skip_comment(self) -> None:
        while not self._at_end() and self.source[self.pos] != "\n":
            self._advance()

    def tokenize(self) -> Tokens:
        while not self._at_end():
            self._tokenize_line()

        while len(self.indent_stack) > 1:
            self.indent_stack.pop()
            self._emit(TokenType.DEDENT, "", self.line, self.col)

        self._emit(TokenType.EOF_TOKEN, "", self.line, self.col)

        if self._diagnostics:
            raise CompileError(self._diagnostics)

        return self.tokens

    def _tokenize_line(self) -> None:
        if self._at_end():
            return

        line_start = self.pos

        # Peek at line content to detect blank/comment-only lines
        temp = self.pos
        while temp < len(self.source) and self.source[temp] in (" ", "\t"):
            temp += 1
        if temp >= len(self.source) or self.source[temp] == "\n":
            self._advance_to(min(temp + 1, len(self.source)))
            return
        if self.source[temp: temp + 3] == "//@":
            self._skip_line()
            return
        if self.source[temp: temp + 2] == "//":
            self._skip_line()
            return

        # Inside parens/brackets: skip indentation handling, treat as continuation
        if self.paren_depth > 0:
            while not self._at_end() and self.source[self.pos] in (" ", "\t"):
                self._advance()
            emitted_in_parens = False
            last_token = None
            while not self._at_end() and self.source[self.pos] != "\n":
                self._skip_whitespace_inline()
                if self._at_end() or self.source[self.pos] == "\n":
                    break
                if self.source[self.pos: self.pos + 2] == "//":
                    self._skip_comment()
                    break
                emitted_in_parens = True
                token_count = len(self.tokens)
                self._read_token()
                last_token = self.tokens[-1] if len(self.tokens) > token_count else None
            if not self._at_end() and self.source[self.pos] == "\n":
                self._advance()
            # If parens closed on this line, end the statement UNLESS the line
            # ends with a continuation token (e.g. trailing operator), in which
            # case the next line continues the same logical line.
            if self.paren_depth == 0 and emitted_in_parens:
                if last_token and last_token.type in self.CONTINUATION_TOKENS:
                    self._in_continuation = True
                else:
                    self._in_continuation = False
                    self._emit(TokenType.NEWLINE, "\\n", self.line - 1, self.col)
            return

        # Indentation handling
        indent_level = 0
        while not self._at_end() and self.source[self.pos] in (" ", "\t"):
            ch = self._advance()
            indent_level += 1

        raw = self.source[line_start: self.pos]
        columns = raw.count("\t") * 4 + raw.count(" ")
        mixed = "\t" in raw and " " in raw
        aligned_block = (
            columns % 4 == 0
            and columns // 4 <= self.indent_stack[-1] + 1
        )
        if " \t" in raw and not aligned_block:
            self._emit_diagnostic(
                "Indentation cannot contain spaces followed by a tab.",
                self.line, self.col, self.col + 1,
            )
        if mixed and aligned_block and not self._in_continuation:
            indent_level = columns // 4
        elif "\t" in raw:
            # Keep the established treatment of incomplete mixed prefixes
            # and first-body skipped widths, including pending logical-line
            # continuations. Their TV grammar is not established by the
            # nested, complete-level layouts.
            indent_level = raw.count("\t")
        else:
            indent_level = len(raw) // 4

        # A width that is no multiple of four continues the previous logical line,
        # whether it is deeper or shallower than the current block. The stack
        # stays unchanged until a line with structural indentation arrives. What
        # TradingView makes of a block that a tab and one to three spaces open is
        # not recorded: its first line and those at the same width stay in it.
        continues_by_indent = columns % 4 != 0 and not (
            "\t" in raw
            and (columns in self._block_widths or self._line_above_opens_a_block())
        )
        if (self._in_continuation
                and self.tokens[-1].type == TokenType.COMMA
                and not self._logical_line_has_arrow):
            comma = self.tokens[-1]
            end = self._comma_line_start
            while self.source[end] in (" ", "\t"):
                end += 1
            comma_raw = self.source[self._comma_line_start:end]
            if columns <= comma_raw.count("\t") * 4 + comma_raw.count(" "):
                # Restore the boundary exactly as without the comma, including
                # dedents and operator-first joins. Arrow bodies keep their wraps.
                self.tokens.pop()
                self._emit(TokenType.NEWLINE, "\\n", comma.line, 1)
                self._in_continuation = False
        if (self._in_continuation
                and self.tokens[-1].type != TokenType.COMMA
                and "\t" not in raw
                and not continues_by_indent):
            # Multiples of four are structural indentation at every block
            # depth; only a nonmultiple can continue an unfinished expression.
            last_token = self.tokens[-1]
            self._emit_diagnostic(
                "Line continuation outside parentheses or brackets requires "
                "space indentation that is not a multiple of four.",
                last_token.line, last_token.end_col, last_token.end_col + 1,
            )

        # Operator-first line continuation: when a line *begins* with a binary
        # / ternary operator that cannot start a statement (e.g. ``? x``,
        # ``: y``, ``+ z``, ``and w``), it continues the previous logical line
        # even though that line did not *end* with an operator (the break was
        # placed before the operator instead of after it). Suppress this line's
        # INDENT/DEDENT and drop the NEWLINE that ended the prior line so the
        # parser sees one contiguous expression. Only applies outside parens
        # and when not already in an end-of-line continuation.
        starts_with_cont_op = (
            not self._in_continuation
            and self._line_starts_with_continuation_op()
        )
        indent_join = False
        if ((starts_with_cont_op or continues_by_indent)
                and self.tokens and self.tokens[-1].type == TokenType.NEWLINE):
            self.tokens.pop()
            indent_join = (
                continues_by_indent
                and not starts_with_cont_op
                and not self._in_continuation
            )

        # Continuation indentation is cosmetic, not structural.
        if not self._in_continuation and not starts_with_cont_op and not continues_by_indent:
            self._logical_line_has_arrow = False
            current_indent = self.indent_stack[-1]
            if indent_level > current_indent:
                if indent_level != current_indent + 1:
                    self._emit_diagnostic(
                        "A block must begin exactly one indentation level "
                        "deeper than its header.",
                        self.line, self.col, self.col + 1,
                    )
                self.indent_stack.append(indent_level)
                self._block_widths.append(columns)
                if len(self.indent_stack) - 1 > MAX_NESTING_DEPTH:
                    raise limit_error(
                        f"Block nesting depth exceeds {MAX_NESTING_DEPTH} levels.",
                        SourceLocation(self.filename, self.line, 1, 2), Phase.LEXER,
                    )
                self._emit(TokenType.INDENT, "", self.line, 1)
            elif indent_level < current_indent:
                while len(self.indent_stack) > 1 and self.indent_stack[-1] > indent_level:
                    self.indent_stack.pop()
                    self._block_widths.pop()
                    self._emit(TokenType.DEDENT, "", self.line, 1)

        # Tokens on this line
        first_token = len(self.tokens)
        emitted_something = False
        last_token = None
        while not self._at_end() and self.source[self.pos] != "\n":
            self._skip_whitespace_inline()
            if self._at_end() or self.source[self.pos] == "\n":
                break
            if self.source[self.pos: self.pos + 2] == "//":
                self._skip_comment()
                break
            emitted_something = True
            token_count = len(self.tokens)
            self._read_token()
            # Error recovery can consume a lexeme without emitting a token.
            # Only the final lexeme can leave an operand pending at line end.
            last_token = self.tokens[-1] if len(self.tokens) > token_count else None

        if indent_join and len(self.tokens) > first_token:
            self.tokens[first_token].starts_indent_continuation = True

        if not self._at_end() and self.source[self.pos] == "\n":
            self._advance()

        # Check if this line ends with a continuation token
        if emitted_something and self.paren_depth == 0:
            if last_token and last_token.type in self.CONTINUATION_TOKENS:
                # Next line is a continuation — don't emit NEWLINE
                self._in_continuation = True
            else:
                self._in_continuation = False
                self._emit(TokenType.NEWLINE, "\\n", self.line - 1, self.col)
        else:
            self._in_continuation = False

    def _line_above_opens_a_block(self) -> bool:
        """Whether the logical line that has just ended is the head of a block: it
        ends in ``=>``, holds an ``if``, an ``else``, a ``switch`` or a loop, or
        names a type or an enum."""
        end = len(self.tokens) - 1
        if end < 1 or self.tokens[end].type != TokenType.NEWLINE:
            return False
        begin = end
        while begin and self.tokens[begin - 1].type not in self._LINE_BOUNDS:
            begin -= 1
        line = self.tokens[begin:end]
        return bool(line) and (
            line[-1].type == TokenType.FAT_ARROW
            or any(token.type in self._BLOCK_WORDS for token in line)
            or (len(line) > 1 and line[-2].value in ("type", "enum")
                and line[-2].type == line[-1].type == TokenType.IDENT))

    def _line_starts_with_continuation_op(self) -> bool:
        """True when the upcoming line content begins with a binary/ternary
        operator that can never begin a statement, so the line is a
        continuation of the previous logical line.

        Called with ``self.pos`` positioned at the first non-whitespace
        character of the line. Deliberately conservative: ``-`` is excluded
        (ambiguous leading unary minus) and ``.`` is excluded (``.5`` is a
        leading-dot number, not member access). The included operators
        (``? : + * / % == != > < >= <= and or``) cannot legally start a Pine
        statement, so suppressing the line break for them never merges two
        independent statements that previously parsed."""
        src = self.source
        p = self.pos
        n = len(src)
        if p >= n:
            return False
        c = src[p]
        c2 = src[p + 1] if p + 1 < n else ""
        # Two-character comparison operators.
        if c2 == "=" and c in ("=", "!", ">", "<"):
            return True
        # ':' ternary-else continuation, but not ':=' (reassignment).
        if c == ":" and c2 != "=":
            return True
        # Single-character operators that cannot start a statement.
        if c in "?+*%><":
            return True
        # '/' division continuation, but never '//' (comment).
        if c == "/" and c2 != "/":
            return True
        # 'and' / 'or' keyword continuation (require a word boundary so names
        # like ``android`` / ``organic`` are not misread).
        def _kw(word: str) -> bool:
            end = p + len(word)
            if src[p:end] != word:
                return False
            nxt = src[end] if end < n else ""
            return not self._is_ident_char(nxt)
        if _kw("and") or _kw("or"):
            return True
        return False

    def _advance_to(self, target: int) -> None:
        while self.pos < target and self.pos < len(self.source):
            self._advance()

    def _skip_whitespace_inline(self) -> None:
        while not self._at_end() and self.source[self.pos] in (" ", "\t"):
            self._advance()

    def _read_token(self) -> None:
        ch = self.source[self.pos]
        start_line = self.line
        start_col = self.col

        # Numbers: digit-starting
        if self._is_digit(ch):
            self._read_number(start_line, start_col)
            return

        # Leading-dot float: .5, .123
        if (ch == "." and self.pos + 1 < len(self.source)
                and self._is_digit(self.source[self.pos + 1])):
            self._read_leading_dot_number(start_line, start_col)
            return

        # Strings: three quotes of one kind open a multiline string.
        if ch in "\"'":
            if self.source.startswith(ch * 3, self.pos):
                self._read_multiline(ch, start_line, start_col)
            else:
                self._read_quoted(ch, start_line, start_col)
            return

        # Color literals (#rrggbb or #rrggbbaa)
        if ch == "#":
            self._advance()  # consume #
            buf = []
            while not self._at_end() and self.source[self.pos] in "0123456789abcdefABCDEF":
                buf.append(self._advance())
            if not buf:
                self._emit_diagnostic(
                    "Invalid color literal: expected hex digits after '#'",
                    start_line, start_col, start_col + 1,
                    hint="Color literals must be #RRGGBB or #RRGGBBAA",
                )
            else:
                value = "#" + "".join(buf)
                if not self._color_width(len(buf)):
                    self._emit_diagnostic(
                        f"Syntax error at input {value!r}",
                        start_line, start_col, start_col + len(value),
                    )
                self._emit(
                    TokenType.COLOR, value, start_line, start_col,
                    start_col + len(value),
                )
            return

        # Identifiers / keywords
        if self._is_ident_start(ch):
            self._read_ident(start_line, start_col)
            return

        # Two-character operators (check before single-char)
        two = self.source[self.pos: self.pos + 2] if self.pos + 1 < len(self.source) else ""
        two_char_ops: dict[str, TokenType] = {
            ":=": TokenType.COLON_EQUALS,
            "==": TokenType.EQEQ,
            "!=": TokenType.NOTEQ,
            ">=": TokenType.GE,
            "<=": TokenType.LE,
            "=>": TokenType.FAT_ARROW,
            "+=": TokenType.PLUS_EQUALS,
            "-=": TokenType.MINUS_EQUALS,
            "*=": TokenType.STAR_EQUALS,
            "/=": TokenType.SLASH_EQUALS,
            "%=": TokenType.PERCENT_EQUALS,
        }
        if two in two_char_ops:
            self._advance()
            self._advance()
            self._emit(two_char_ops[two], two, start_line, start_col, start_col + 2)
            return

        # Single-character operators
        singles: dict[str, TokenType] = {
            "(": TokenType.LPAREN,
            ")": TokenType.RPAREN,
            "[": TokenType.LBRACKET,
            "]": TokenType.RBRACKET,
            ",": TokenType.COMMA,
            ".": TokenType.DOT,
            "=": TokenType.EQUALS,
            "+": TokenType.PLUS,
            "-": TokenType.MINUS,
            "*": TokenType.STAR,
            "/": TokenType.SLASH,
            "%": TokenType.PERCENT,
            ">": TokenType.GT,
            "<": TokenType.LT,
            "?": TokenType.QUESTION,
            ":": TokenType.COLON,
        }
        if ch in singles:
            self._advance()
            tt = singles[ch]
            if tt in (TokenType.LPAREN, TokenType.LBRACKET):
                self.paren_depth += 1
                if self.paren_depth > MAX_NESTING_DEPTH:
                    raise limit_error(
                        f"Delimiter nesting depth exceeds {MAX_NESTING_DEPTH} levels.",
                        SourceLocation(self.filename, start_line, start_col,
                                       start_col + 1), Phase.LEXER,
                    )
            elif tt in (TokenType.RPAREN, TokenType.RBRACKET):
                self.paren_depth = max(0, self.paren_depth - 1)
            self._emit(tt, ch, start_line, start_col, start_col + 1)
            return

        # Unknown character — emit diagnostic instead of silently skipping
        self._emit_diagnostic(
            (f"no viable alternative at character {ch!r}"
             if self.tokens.dialect.grammar.excludes_start(ch)
             else f"Unexpected character: {ch!r}"),
            start_line, start_col, start_col + 1,
        )
        self._advance()

    def _read_number(self, start_line: int, start_col: int) -> None:
        """Read an integer or float, including optional scientific notation (e/E)."""
        buf: list[str] = []

        # Integer part
        while not self._at_end() and self._is_digit(self.source[self.pos]):
            buf.append(self._advance())

        # Optional fractional part
        if not self._at_end() and self.source[self.pos] == ".":
            # Consume dot if followed by digit OR if followed by non-identifier char
            # (e.g., 0. is a valid float, but 0.member should not consume the dot)
            next_char = self.source[self.pos + 1] if self.pos + 1 < len(self.source) else ""
            if not self._is_ident_start(next_char):
                buf.append(self._advance())  # consume '.'
                while not self._at_end() and self._is_digit(self.source[self.pos]):
                    buf.append(self._advance())

        # Optional exponent
        if not self._at_end() and self.source[self.pos] in ("e", "E"):
            buf.append(self._advance())  # consume 'e'/'E'
            if not self._at_end() and self.source[self.pos] in ("+", "-"):
                buf.append(self._advance())  # consume sign
            if not self._at_end() and self._is_digit(self.source[self.pos]):
                while not self._at_end() and self._is_digit(self.source[self.pos]):
                    buf.append(self._advance())
            else:
                # Malformed exponent — emit diagnostic
                self._emit_diagnostic(
                    "Malformed scientific notation: expected digits after exponent",
                    start_line, start_col, self.col,
                    hint="Example: 1.5e-3 or 2E10",
                )

        value = "".join(buf)
        self._emit(TokenType.NUMBER, value, start_line, start_col, start_col + len(value))

    def _read_leading_dot_number(self, start_line: int, start_col: int) -> None:
        """Read a leading-dot float like .5, normalising to '0.5'."""
        self._advance()  # consume '.'
        buf: list[str] = []
        while not self._at_end() and self._is_digit(self.source[self.pos]):
            buf.append(self._advance())

        # Optional exponent
        if not self._at_end() and self.source[self.pos] in ("e", "E"):
            buf2: list[str] = [self._advance()]  # 'e'/'E'
            if not self._at_end() and self.source[self.pos] in ("+", "-"):
                buf2.append(self._advance())
            if not self._at_end() and self._is_digit(self.source[self.pos]):
                while not self._at_end() and self._is_digit(self.source[self.pos]):
                    buf2.append(self._advance())
                buf.extend(buf2)
            # If malformed exponent after leading-dot, just ignore the e part

        frac = "".join(buf)
        value = "0." + frac
        self._emit(TokenType.NUMBER, value, start_line, start_col, start_col + len(value))

    # Pine v6 User Manual, Strings, "Escape sequences": a backslash makes a
    # quotation mark or a backslash literal, "The \\n sequence represents the
    # newline character (U+000A)", "The \\t sequence represents the horizontal
    # tab character (U+0009)", and "If a backslash applied to a character does
    # not form a supported escape sequence, the character's meaning does not
    # change" -- the backslash is dropped and the character kept.
    _STRING_ESCAPES = {"n": "\n", "t": "\t"}

    def _read_escape(self, buf: list[str]) -> None:
        self._advance()  # skip backslash
        ch = self._advance()
        buf.append(self._STRING_ESCAPES.get(ch, ch))

    def _emit_string(self, value: str, start_line: int, start_col: int,
                     delimiter_width: int) -> None:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            # A location spans one line. For a wrapped literal mark its
            # opening delimiter, as for an unterminated string.
            self._emit_diagnostic(
                "String literal text is not valid Unicode.",
                start_line, start_col,
                self.col if self.line == start_line else start_col + delimiter_width,
            )
        self._emit(TokenType.STRING, value, start_line, start_col, self.col)

    # Pine v6 User Manual, Strings: "In Pine v6, programmers can use line
    # wrapping to define single-line literal strings across multiple code
    # lines, where each wrapped line has an indentation of one or more spaces.
    # However, the resulting character sequence adds only one space to the
    # start of the wrapped lines, and it does not automatically add line
    # terminators." A line break inside a single-line string therefore reads
    # as one space when the next line is indented; otherwise the string is
    # unterminated.
    def _read_quoted(self, quote: str, start_line: int, start_col: int) -> None:
        self._advance()  # consume the opening quote
        buf: list[str] = []
        while not self._at_end() and self.source[self.pos] != quote:
            ch = self.source[self.pos]
            if ch == "\\" and self.pos + 1 < len(self.source):
                self._read_escape(buf)
                continue
            if ch == "\n":
                nxt = self.pos + 1
                indent = nxt
                while indent < len(self.source) and self.source[indent] in " \t":
                    indent += 1
                if indent == nxt or indent >= len(self.source) or self.source[indent] == "\n":
                    break  # not a wrapped line: the literal is unterminated
                self._advance_to(indent)
                buf.append(" ")
                continue
            buf.append(self._advance())
        if self._at_end() or self.source[self.pos] != quote:
            self._emit_diagnostic(
                "Unterminated string literal: the line ends before its closing quote "
                "and the next line is not indented as a wrapped line.",
                start_line, start_col, start_col + 1,
                hint=('Close the string on its line, indent the line it wraps onto, '
                      'or use a multiline string (\"\"\"...\"\"\").'),
            )
        else:
            self._advance()  # consume the closing quote
        value = "".join(buf)
        self._emit_string(value, start_line, start_col, len(quote))

    # Pine v6 User Manual, Strings, "Multiline strings": "A multiline string
    # is a literal character sequence enclosed by three pairs of ASCII
    # quotation marks (e.g. \"\"\"...\"\"\") or apostrophes (e.g.,
    # '''...''')." Everything between the delimiters is literal text -- line
    # breaks become U+000A, "including any space characters used for
    # indentation" -- and a quote needs no backslash unless three in a row
    # would end the string; escapes read as in any Pine string. The string
    # ends at the first run of three unescaped delimiter quotes.
    def _read_multiline(self, quote: str, start_line: int, start_col: int) -> None:
        delimiter = quote * 3
        self._advance_to(self.pos + 3)  # consume the opening delimiter
        buf: list[str] = []
        while not self._at_end():
            if self.source.startswith(delimiter, self.pos):
                self._advance_to(self.pos + 3)
                self._emit_string("".join(buf), start_line, start_col, len(delimiter))
                return
            if self.source[self.pos] == "\\" and self.pos + 1 < len(self.source):
                self._read_escape(buf)
                continue
            buf.append(self._advance())
        self._emit_diagnostic(
            f"Unterminated multiline string literal: no closing {delimiter} before "
            "the end of the script.",
            start_line, start_col, start_col + 3,
            hint=(f"A multiline string ends at the next {chr(34) * 3} (or {chr(39) * 3} "
                  f"for one opened with {chr(39) * 3}); escape a quote that would end "
                  "it early."),
        )
        self._emit_string("".join(buf), start_line, start_col, len(delimiter))

    def _read_ident(self, start_line: int, start_col: int) -> None:
        buf: list[str] = []
        while not self._at_end() and self._is_ident_char(self.source[self.pos]):
            buf.append(self._advance())
        word = "".join(buf)
        tt = KEYWORDS.get(word, TokenType.IDENT)
        self._emit(tt, word, start_line, start_col, start_col + len(word))
