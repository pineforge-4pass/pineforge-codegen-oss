"""Renaming an authored binding must preserve the consumer and its diagnostics."""

import re

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import CompileError


HEADER = '//@version=6\nstrategy("Bindings")\n'
METHOD = """type Sample
    float price
method {method}(Sample self) => self.price
{name} = Sample.new(close)
float observed = {name}.{method}()
"""


def _pair(body, collision, *, check_support=True, **fields):
    return {
        name: transpile_full(
            HEADER + body.format(name=name, **fields), check_support=check_support,
        )
        for name in ("ordinary", collision)
    }


def _compare(units, expected):
    # Compare the actual RHS, ignoring only the chosen name. A dropped
    # assignment or two identical visual placeholders cannot satisfy this.
    reads = {}
    diagnostics = {}
    for name, unit in units.items():
        reads[name] = [
            re.sub(rf"\b{name}\b", "ordinary", rhs)
            for rhs in re.findall(r"^\s*observed = (.+);$", unit["cpp"], re.M)
        ]
        diagnostics[name] = [(d.level, d.code, d.message, d.hint) for d in unit["diagnostics"]]
    assert all(len(rows) == 1 for rows in reads.values()), (
        f"NOT COMPARED: expected one observed assignment per script, got {reads}"
    )
    assert all(ds == diagnostics["ordinary"] for ds in diagnostics.values()), diagnostics
    assert all(rows == reads["ordinary"] for rows in reads.values()), reads
    assert expected in reads["ordinary"][0], reads


def _field(owner, field):
    units = _pair("""type Sample
    float {field}
{name} = Sample.new(close)
float observed = {name}.{field}
""", owner, field=field)
    _compare(units, f".read(ordinary).{field}")


def test_hard_reject_function_resolves_method_receiver():
    _compare(_pair(METHOD, "ticker", method="renko"), "renko")


def test_divergent_variable_resolves_parameter():
    units = _pair("""readValue(int {name}) => {name}
int observed = readValue(7)
int {name} = timenow
""", "timenow")
    _compare(units, "readValue(")
    for unit in units.values():
        assert [d.location.line for d in unit["diagnostics"] if "timenow" in d.message] == [5]


def test_barstate_approximation_resolves_field():
    _field("barstate", "islast")


def test_unsupported_namespace_resolves_field():
    _field("volume_row", "price")


def test_cosmetic_member_resolves_field():
    _field("chart", "bg_color")


def test_constant_namespace_resolves_unregistered_field():
    _field("shape", "price")


def test_unavailable_namespace_variable_resolves_field():
    _field("earnings", "price")


@pytest.mark.parametrize("name", ["plot", "max_bars_back"])
def test_analyzer_skip_resolves_user_function(name):
    _compare(_pair("""{name}(float x) => x + 1.0
float observed = {name}(close)
""", name), "ordinary(")


def test_visual_namespace_skip_resolves_method_receiver():
    _compare(_pair(METHOD, "display", method="readPrice"), "readPrice")


def test_table_skip_resolves_parameter_in_its_own_scope():
    body = 'paint(table panel) => panel.cell(0, 0, "text")\n' + METHOD
    _compare(_pair(body, "panel", method="readPrice"), "readPrice")


@pytest.mark.parametrize("check_support", [True, False])
def test_bare_barssince_resolves_single_user_function(check_support):
    _compare(_pair("""{name}(float x) => x + 1.0
float observed = {name}(close)
""", "barssince", check_support=check_support), "ordinary(")


def _same_refusal(body, collision, *, check_support=True, **fields):
    errors = {}
    for name in ("ordinary", collision):
        try:
            transpile_full(HEADER + body.format(name=name, **fields), check_support=check_support)
        except CompileError as error:
            errors[name] = [(d.code, d.message, d.hint, d.location.line, d.location.col)
                            for d in error.diagnostics]
        else:
            errors[name] = []
    assert all(len(ds) == 1 for ds in errors.values()), (
        f"NOT COMPARED: expected one refusal per script, got {errors}"
    )
    assert errors["ordinary"] == errors[collision]
    return errors["ordinary"][0]


@pytest.mark.parametrize("member", ["abs", "max", "min"])
@pytest.mark.parametrize("check_support", [True, False])
def test_math_property_requires_value_binding(member, check_support):
    # The same member is a valid record field and an invalid bare function
    # read outside the parameter's scope.
    code, message, _, line, _ = _same_refusal("""type Sample
    float {member}
readValue(Sample {name}) => {name}.{member}
float observed = readValue(Sample.new(close)) + math.{member}
""", "math", member=member, check_support=check_support)
    assert (code, line) == ("PF-E5036", 6)
    assert f"math.{member}" in message


def test_point_history_resolves_field_writes_by_declaration():
    _compare(_pair("""var {name} = chart.point.from_index(0, 0)
if close > open
    stable = chart.point.from_index(1, 0)
    stable.price := high
float observed = ({name}[1]).price
""", "stable"), ".price")


@pytest.mark.parametrize("write", [
    "alias = stable\n{name} = alias\n{name}.price := close",
    "{name} = chart.point.from_index(1, 0)\n{name} := stable\n{name}.price := close",
    "update(chart.point {name}) =>\n    {name}.price := close\nupdate(stable)",
])
def test_point_history_follows_alias_writes(write):
    _, message, _, line, _ = _same_refusal(
        "var stable = chart.point.from_index(0, 0)\n" + write
        + "\nfloat observed = (stable[1]).price\n", "ticker",
    )
    assert "History of the chart.point stable" in message
    assert line == 7
