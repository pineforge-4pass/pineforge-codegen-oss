"""A timestamp in a zone the engine refuses stops the run."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.run_stops import RUN_STOP_SHIMS_CPP
from pineforge_codegen.codegen.tables import TIMESTAMP_CALENDAR_BODY


STOP_BRANCH = (
    '} else if (!pineforge::native_calendar::timezone_accepted(_tz)) { '
    '_PF_TIMEZONE_STOP("timestamp", _tz.c_str(), '
    r'(std::string("Incorrect `timezone` value for the timestamp() function: \"") '
    r'+ _tz + "\". The value must be a string in either UTC/GMT notation '
    r'(e.g. \"UTC-5\", \"GMT+0530\") or an IANA time zone database name '
    r'(e.g. \"America/New_York\").").c_str()); } else { '
)
STOP_BRANCH_HEADER = (
    'if (_tz.empty() || _tz == "UTC" || _tz == "Etc/UTC") { '
    '_res = (int64_t)timegm(&t) * 1000; '
    + STOP_BRANCH
)
TIMEZONE_STOP_MACRO = (
    "#define _PF_TIMEZONE_STOP(function, zone, english) "
    "::pineforge::pine_timezone_stop(function, zone, english)\n"
)

HEADER = '//@version=6\nstrategy("zone switch")\n'


def test_a_refused_zone_stops_after_the_utc_shortcut():
    """Pin the exact stop text and its place before the zone's own branch."""
    assert TIMESTAMP_CALENDAR_BODY.count(STOP_BRANCH_HEADER) == 1


def test_timestamp_emits_one_stop_call_and_one_macro():
    """Pin one timestamp stop call and one definition of its macro."""
    cpp = transpile(
        HEADER + 'x = timestamp("America/New_York", 2024, 1, 15, 8, 0, 0)\n'
    )
    assert cpp.count('_PF_TIMEZONE_STOP("timestamp", _tz.c_str(),') == 1
    assert "_PF_TIMEZONE_STOP" not in RUN_STOP_SHIMS_CPP
    assert cpp.count(RUN_STOP_SHIMS_CPP) == 1
    assert cpp.count(TIMEZONE_STOP_MACRO) == 1
    assert cpp.index(RUN_STOP_SHIMS_CPP) < cpp.index(TIMEZONE_STOP_MACRO)


def test_script_without_timestamp_emits_no_timezone_macro():
    """Pin the absence of the timezone macro in scripts without timestamp."""
    cpp = transpile(HEADER + "x = close\n")
    assert "_PF_TIMEZONE_STOP" not in cpp


def test_date_string_timestamp_emits_no_timezone_macro():
    """A folded date-string timestamp needs no calendar stop macro."""
    cpp = transpile(HEADER + 'x = timestamp("01 Jan 2024 00:00 +0000")\n')
    assert "_PF_TIMEZONE_STOP" not in cpp


@pytest.mark.parametrize(
    "source",
    [
        'stamp(h) => timestamp("America/New_York", 2024, 1, 15, h, 0, 0)\n'
        "x = stamp(8)\n",
        'x = request.security(syminfo.tickerid, "60", '
        'timestamp("America/New_York", 2024, 1, 15, 8, 0, 0))\n',
        "x = timestamp(year = 2024, month = 1, day = 15)\n",
        "x = timestamp(2024, 1, 15, 8, 0, 0)\n",
    ],
    ids=["user-function", "security-payload", "keywords", "exchange-zone"],
)
def test_timestamp_in_other_positions_emits_the_macro_once(source):
    """Find calendar timestamp calls throughout syntax and both argument forms."""
    cpp = transpile(HEADER + source)
    assert cpp.count(TIMEZONE_STOP_MACRO) == 1
    assert cpp.count('_PF_TIMEZONE_STOP("timestamp", _tz.c_str(),') >= 1
