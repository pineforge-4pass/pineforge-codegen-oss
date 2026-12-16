"""A namespace read must name a declared constant, even in a switch arm."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase

PRELUDE = '//@version=6\nstrategy("T")\n'


@pytest.mark.parametrize("read, expected", [
    ("color.missing_tint", None),
    ("color.blue", "pine_color::blue"),
])
def test_constant_member_read(read, expected):
    source = PRELUDE + (
        "x = switch\n"
        f"    close > open => {read}\n"
        "    => color.new(color.red, 0)\n"
    )
    if expected is not None:
        assert expected in transpile(source)
        return

    for check_support, phase, code in (
        (True, Phase.ANALYZER, "PF-E5036"),
        (False, Phase.CODEGEN, "PF-E5105"),
    ):
        with pytest.raises(CompileError) as caught:
            transpile(source, check_support=check_support)
        diagnostic, = caught.value.diagnostics
        assert diagnostic.level is Level.ERROR
        assert diagnostic.phase is phase
        assert diagnostic.code == code
        assert diagnostic.args == {"name": read}
        assert (diagnostic.location.line, diagnostic.location.col) == (4, 21)
