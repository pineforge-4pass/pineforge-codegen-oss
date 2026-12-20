"""Integer storage and arithmetic follow the value's binding."""

import pytest

from pineforge_codegen import transpile


def _cpp(body):
    return transpile('//@version=6\nstrategy("Integer bindings")\n' + body)


@pytest.mark.parametrize("name", ["hour", "year"])
def test_calendar_name_folds_the_emitted_constant_product(name):
    # Fold the product at its full width before assigning it to a member.
    cpp = _cpp(f"const int {name} = 7200000\n"
               f"int span = 400 * {name}\n"
               "span := span + 1\nplot(span)\n")
    assert "static_cast<int64_t>(2880000000LL)" in cpp


def test_rebinding_a_local_array_does_not_detach_the_global_field():
    # A push through a new field reaches the original array on the same bar.
    cpp = _cpp("type Holder\n    array<float> values\n"
               "var samples = array.new_float()\n"
               "countLocal() =>\n"
               "    samples = array.new_float()\n"
               "    samples := array.from(close)\n"
               "    samples.size()\n"
               "item = Holder.new(samples)\n"
               "item.values.push(close)\n"
               "plot(samples.size() + countLocal())\n")
    assert "_PFArrayField<double>::alias(samples)" in cpp


def test_integer_member_holds_its_own_later_literal():
    # The slot must hold later writes as well as the initial value.
    cpp = _cpp("var int stored = 1\nstored := 3000000000\nplot(stored)\n")
    assert "int64_t stored;" in cpp
