"""Mixed indentation preserves nested block structure and accepted wraps."""

import pytest

from pineforge_codegen.ast_nodes import Assignment, BinOp, IfStmt, VarDecl
from pineforge_codegen.lexer import Lexer, TokenType
from pineforge_codegen.parser import Parser


@pytest.mark.parametrize(
    "outer,inner",
    [("\t", "\t    "), ("    ", "    \t"), ("\t", "\t\t"), ("    ", "        ")],
)
def test_mixed_complete_levels_keep_nested_ast_and_dedent(outer, inner):
    source = (
        "if close > open\n" + outer + "if high > close\n"
        + inner + "observed = close\n"
        + "after = open\n"
    )
    tokens = Lexer(source).tokenize()
    assert [token.line for token in tokens if token.type == TokenType.INDENT] == [2, 3]
    assert [token.line for token in tokens if token.type == TokenType.DEDENT] == [4, 4]
    program = Parser(tokens, source=source).parse()
    outer_node, after = program.body
    assert isinstance(outer_node, IfStmt)
    (inner_node,) = outer_node.body
    assert isinstance(inner_node, IfStmt)
    (observed,) = inner_node.body
    assert isinstance(observed, VarDecl)
    assert observed.name == "observed"
    assert isinstance(after, VarDecl)
    assert after.name == "after"


@pytest.mark.parametrize("extra_spaces", [1, 2, 3])
def test_previously_accepted_tab_first_incomplete_widths_keep_their_block(extra_spaces):
    source = "if close > open\n\t" + " " * extra_spaces + "observed = close\n"
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    (declaration,) = program.body[0].body
    assert declaration.name == "observed"


def _body(source):
    return Parser(Lexer(source).tokenize(), source=source).parse().body


# Four columns for a tab and one for a space: 6, 5, 7, 10 and, without a tab, 6.
@pytest.mark.parametrize("indentation", ["\t  ", "\t ", "\t   ", "\t\t  ", "      "],
                         ids=["6", "5", "7", "10", "6-spaces"])
@pytest.mark.parametrize("above, inside", [
    pytest.param("if close > open\n\tn := 10\n", True, id="in-a-block"),
    pytest.param("n := 10\n", False, id="at-the-top"),
])
def test_a_minus_below_a_line_goes_on_from_it_behind_a_tab_too(above, inside, indentation):
    # It stood as a statement of its own, and n was 10 without a word.
    first, after = _body(above + indentation + "- 3\nafter = open\n")
    statement = first.body[0] if inside else first
    assert isinstance(statement, Assignment)
    assert not inside or len(first.body) == 1
    assert isinstance(statement.value, BinOp)
    assert (statement.value.op, statement.value.left.value, statement.value.right.value) == (
        "-", 10, 3)
    assert after.name == "after"


@pytest.mark.parametrize("head, line", [
    pytest.param("f(x) =>\n", "\t  - x", id="function"),
    pytest.param("y = if close > open\n", "\t  - 3", id="value-of-an-if"),
    pytest.param("if close > open\n\tn := 1\nelse\n", "\t  - 3", id="else"),
    pytest.param("for i = 0 to 1\n", "\t  - 3", id="loop"),
    pytest.param("switch\n\tclose > open =>\n", "\t\t  - 3", id="arm"),
    pytest.param("type Cell\n", "\t  float level", id="type"),
])
def test_the_first_line_of_a_block_still_opens_it_behind_a_tab_and_spaces(head, line):
    # What TradingView makes of such a block is not recorded.
    source = head + line + "\nafter = open\n"
    tokens = Lexer(source).tokenize()
    opened = [token.line for token in tokens if token.type == TokenType.INDENT]
    assert opened[-1] == head.count("\n") + 1
    assert Parser(tokens, source=source).parse().body[-1].name == "after"


@pytest.mark.parametrize("extra_spaces", [1, 2, 3])
def test_the_lines_of_a_block_behind_a_tab_and_spaces_stay_apart(extra_spaces):
    # The same block: every line at its width is a statement, also below an inner block.
    place = "\t" + " " * extra_spaces
    outer, after = _body(
        "if close > open\n" + place + "first = close\n" + place + "if high > close\n"
        + "\t" + place + "second = open\n" + place + "third = low\nafter = open\n")
    first, inner, third = outer.body
    (second,) = inner.body
    assert [first.name, second.name, third.name, after.name] == [
        "first", "second", "third", "after"]
