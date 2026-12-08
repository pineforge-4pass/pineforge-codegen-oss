"""Constant lengths in conditional blocks use the adapter's call window."""

import re

import pytest

from pineforge_codegen import transpile


@pytest.mark.parametrize(("name", "call", "native", "fixed"), [
    ("range", "ta.range(close, length)", "Range", "PineFixedRange"),
    ("stoch", "ta.stoch(close, high, low, length)", "Stoch", "PineFixedStoch"),
    ("wpr", "ta.wpr(length)", "WPR", "PineFixedWpr"),
])
def test_constant_length_in_a_conditional_uses_the_call_window(name, call, native, fixed):
    cpp = transpile(f"""//@version=6
strategy("Test")
const int length = 3
dense = {call}
float sparse = na
if bar_index % 3 == 0
    sparse := {call}
plot(dense)
plot(sparse)
""")
    # Before the fix both declarations use the native chart window.
    types = re.findall(rf"^    ([\w:]+) _ta_{name}_\d+;$", cpp, re.MULTILINE)
    assert types == [f"ta::{native}", f"pineforge::source::{fixed}"]
