"""Constant history offsets are checked before the first bar, others at the read."""

from decimal import Decimal
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.collection_history import NA_ARRAY_MESSAGE, NA_MATRIX_MESSAGE
from tests.test_bool_string_inference import _messages, _run_native, native_env
from tests.test_negative_history_offset_native import (
    HEADER, NEGATIVE_READS, OFFSET_MESSAGE, _assert_logs_match,
)
from tests.test_script_run_prepare import _preparation


def _inputs(offset):
    return f'a = input.int({offset}, "a")\nb = input.int(0, "b")\n'


def _reader_source(shape, offset):
    body = NEGATIVE_READS[shape]
    if "observed" in body:
        body += 'log.info("value {0}", observed)\n'
    return HEADER + _inputs(offset) + body


def _offset_line(source):
    # A composed argument can contain both src[lag] and close[a - b].
    # The latter is the authored offset that exceeds the limit in that row.
    marker = "[a - b]" if "[a - b]" in source else "[lag]"
    return next(
        line for line, text in enumerate(source.splitlines(), 1)
        if marker in text
    )


def _assert_upper_stop(tmp_path, native_env, source, offset):
    # _run_native raises here only after translation and compilation succeed.
    with pytest.raises(RuntimeError, match="run_strategy failed") as failure:
        _run_native(tmp_path, native_env, source)
    message = str(failure.value)
    assert OFFSET_MESSAGE in message
    located = re.search(
        r"History reference at line (\d+): offset (-?\d+(?:\.\d+)?)\.", message,
    )
    assert located is not None, message
    assert Decimal(located[2]) == Decimal(str(offset))
    line = _offset_line(source)
    assert int(located[1]) == line, message
    assert (
        f"History reference at line {line}: offset {located[2]}. {OFFSET_MESSAGE}"
    ) in message


@pytest.mark.parametrize("shape", tuple(NEGATIVE_READS))
def test_each_evaluated_history_reader_stops_above_the_limit(tmp_path, native_env, shape):
    _assert_upper_stop(tmp_path, native_env, _reader_source(shape, 10001), 10001)


# These consumers already stop on missing history in the short native feed.
# Their boundary rows must reach that existing error, rather than an offset stop.
MISSING_REFERENCE_ERRORS = {
    "array_read": NA_ARRAY_MESSAGE,
    "array_change": NA_ARRAY_MESSAGE,
    "matrix_read": NA_MATRIX_MESSAGE,
    "object_reference": "UDT access on na",
    "field_reference": "UDT access on na",
}


@pytest.mark.parametrize(
    "shape", tuple(shape for shape in NEGATIVE_READS if shape not in MISSING_REFERENCE_ERRORS),
)
def test_each_history_reader_keeps_running_at_the_limit(tmp_path, native_env, shape):
    source = _reader_source(shape, 10000) + 'log.info("completed {0} ok", bar_index)\n'
    stderr = _run_native(tmp_path, native_env, source)
    assert _messages(stderr, "completed", native_env[2]) == {
        bar: "ok" for bar in range(native_env[2])
    }


@pytest.mark.parametrize("shape", tuple(MISSING_REFERENCE_ERRORS))
def test_boundary_reference_reads_keep_their_existing_missing_error(tmp_path, native_env, shape):
    with pytest.raises(RuntimeError, match="run_strategy failed") as failure:
        _run_native(tmp_path, native_env, _reader_source(shape, 10000))
    message = str(failure.value)
    assert MISSING_REFERENCE_ERRORS[shape] in message
    assert OFFSET_MESSAGE not in message


@pytest.mark.parametrize("body", [
    "values = array.from(close)\nobserved = na(values[a - b])\n",
    (
        "values = array.from(close)\nprevious = values[a - b]\n"
        "observed = na(previous)\n"
    ),
    "values = matrix.new<float>(1, 1, close)\nobserved = na(values[a - b])\n",
    "type Cell\n    float value\ncell = Cell.new(close)\nobserved = na(cell[a - b])\n",
    (
        "type Cell\n    float value\ntype Holder\n    Cell child\n"
        "holder = Holder.new(Cell.new(close))\nobserved = na(holder.child[a - b])\n"
    ),
])
def test_boundary_reference_ids_keep_running_as_missing(tmp_path, native_env, body):
    _assert_logs_match(
        tmp_path, native_env, _inputs(10000) + body + "reference = true\n",
    )


@pytest.mark.parametrize("shape", ["requested_close", "requested_ta", "requested_source"])
@pytest.mark.parametrize("offset", [10001, 10000])
def test_requested_input_getters_check_the_limit(tmp_path, native_env, shape, offset):
    body = (
        f'lag = input.int({offset}, "Lag")\n'
        + NEGATIVE_READS[shape].replace("[a - b]", "[lag]")
    )
    if offset == 10001:
        source = HEADER + body + 'log.info("value {0}", observed)\n'
        _assert_upper_stop(tmp_path, native_env, source, offset)
    else:
        _assert_logs_match(tmp_path, native_env, body + "reference = float(na)\n")


@pytest.mark.parametrize("offset", [4294967296, 1099511627776])
def test_wide_offsets_are_checked_before_narrowing(tmp_path, native_env, offset):
    source = HEADER + (
        f"var int lag = time_close\nlag := {offset}\n"
        "observed = close[lag]\n"
        'log.info("value {0}", observed)\n'
    )
    _assert_upper_stop(tmp_path, native_env, source, offset)


def test_fraction_above_the_limit_is_checked_before_truncation(tmp_path, native_env):
    source = HEADER + (
        'lag = input.float(10000.5, "Lag")\n'
        "observed = close[lag]\n"
        'log.info("value {0}", observed)\n'
    )
    _assert_upper_stop(tmp_path, native_env, source, 10000.5)


def test_integral_float_at_the_limit_keeps_missing_history(tmp_path, native_env):
    _assert_logs_match(tmp_path, native_env, (
        'lag = input.float(10000.0, "Lag")\n'
        "reference = float(na)\nobserved = close[lag]\n"
    ))


@pytest.mark.parametrize("offset, reference", [
    (0, "close"),
    (9999, "float(na)"),
    (10000, "float(na)"),
])
def test_in_range_offsets_keep_their_values(tmp_path, native_env, offset, reference):
    _assert_logs_match(tmp_path, native_env, (
        f'lag = input.int({offset}, "Lag")\n'
        f"reference = {reference}\nobserved = close[lag]\n"
    ))


def test_offset_that_becomes_too_large_stops_at_its_read(tmp_path, native_env):
    source = HEADER + (
        "lag = bar_index == 10 ? 10001 : 10000\nobserved = close[lag]\n"
        'log.info("value {0}", observed)\n'
    )
    _assert_upper_stop(tmp_path, native_env, source, 10001)


# TradingView reports this before the first bar, without a line or bar number.
CONSTANT_STOP = (
    "The script attempts to reference historical data that is too far from the "
    "current bar ({offset} bars back). The history-referencing length for the "
    "expression must be a value between 0 and 10000."
)


@pytest.mark.parametrize("body, reported", [
    ("observed = close[10001]\n", 10001),
    ("n = 10001\nobserved = close[n]\n", 10001),
    ("observed = close[5000 * 3]\n", 15000),
    ("value = close + open\nobserved = value[10001]\n", 10001),
    ("observed = high[10001] + low\n", 10001),
    ("observed = ta.sma(close, 5)[10001]\n", 10001),
    ("[basis, upper, lower] = ta.bb(close, 5, 2)\nobserved = basis[10001]\n", 10001),
    (NEGATIVE_READS["field_reference"].replace("a - b", "10001"), 10001),
    ("values = array.from(close)\nobserved = na(values[10001])\n", 10001),
    ("read() => close[10001]\nobserved = read()\n", 10001),
    # A switch takes the arm: the two numbers are equal as in ==.
    ("observed = switch 0.3\n    0.30000000001 => close[10001]\n    => close\n", 10001),
])
def test_constant_offset_above_the_limit_stops_in_preparation(body, reported):
    cpp = transpile(HEADER + body + 'log.info("value {0}", observed)\n')
    assert CONSTANT_STOP.format(offset=reported) in _preparation(cpp)


def test_wide_literal_history_reads_do_not_narrow_to_a_different_bar():
    # Both native indices are signed 32-bit ints. The reported offset, not
    # the low 32 bits of the literal, must reach the generated code.
    source = HEADER + (
        "values = array.from(close)\n"
        "observed = close[4294967301]\n"
        'log.info("value {0} {1}", observed, na(values[4294967301]))\n'
    )
    cpp = transpile(source)
    assert CONSTANT_STOP.format(offset=2147483647) in _preparation(cpp)
    assert "_s_close[4294967301]" not in cpp
    assert ".is_na(4294967301)" not in cpp


@pytest.mark.parametrize("offset, reported", [
    (10001, 10001),
    # TradingView caps the displayed offset at the largest signed 32-bit int.
    (2147483653, 2147483647),
    (4294967301, 2147483647),
])
def test_constant_offset_above_the_limit_stops_before_the_first_bar(
    tmp_path, native_env, offset, reported,
):
    source = HEADER + (
        'log.info("started {0}", bar_index)\n'
        'strategy.entry("Long", strategy.long)\n'
        f'observed = close[{offset}]\n'
        'log.info("value {0}", observed)\n'
    )
    with pytest.raises(RuntimeError, match="run_strategy failed") as failure:
        _run_native(tmp_path, native_env, source)
    message = str(failure.value)
    assert CONSTANT_STOP.format(offset=reported) in message
    assert "Error on bar" not in message
    assert "[INFO] started " not in message


def test_constant_offset_in_a_later_block_stops_before_the_first_order():
    # Recorded on TradingView with a condition that no bar meets: the run
    # stops all the same.
    source = HEADER + (
        'strategy.entry("Long", strategy.long)\n'
        "if bar_index == 10\n"
        '    log.info("value {0}", close[10001])\n'
    )
    assert CONSTANT_STOP.format(offset=10001) in _preparation(transpile(source))


def test_wide_collection_offset_reaches_the_stop_without_sizing_a_huge_buffer(
    tmp_path, native_env,
):
    # An array's snapshot buffer is constructed before the run starts. It
    # must fit the native int even when the reported offset saturates.
    source = HEADER + (
        "values = array.from(close)\n"
        'log.info("missing {0}", na(values[4294967301]))\n'
    )
    with pytest.raises(RuntimeError, match="run_strategy failed") as failure:
        _run_native(tmp_path, native_env, source)
    assert CONSTANT_STOP.format(offset=2147483647) in str(failure.value)


@pytest.mark.parametrize("body", [
    # Recorded on TradingView: a script trades when the read stands in a
    # function that nobody calls, and when it stands under `if false`.
    "read() => close[10001]\nobserved = close\n",
    'if false\n    log.info("value {0}", close[10001])\nobserved = close\n',
    "enabled = false\nobserved = enabled ? close[10001] : close\n",
    "observed = false and close[10001] > 0\n",
    "observed = switch\n    false => close[10001]\n    => close\n",
    "lag = input.int(10001)\nobserved = close[lag]\n",
    "lag = bar_index + 10001\nobserved = close[lag]\n",
])
def test_unreached_and_runtime_offsets_do_not_stop_in_preparation(body):
    cpp = transpile(HEADER + body + 'log.info("value {0}", observed)\n')
    assert "The history-referencing length" not in _preparation(cpp)


def test_constant_offset_at_the_limit_keeps_missing_history(tmp_path, native_env):
    # TradingView accepts 10000. The short feed has no bar that far back.
    _assert_logs_match(
        tmp_path, native_env, "reference = float(na)\nobserved = close[10000]\n",
    )
