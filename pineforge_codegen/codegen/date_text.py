"""Dates written as text: ``timestamp("1 Feb 2024 12:00")``.

TradingView has two readers for such a text. One takes every text that the
script alone decides, before the first bar. It knows nearly every way to write
a date, and 31 April is 1 May to it. The other takes a text that can change
while the script runs. It knows a few strict forms, and to everything else its
answer is na. Both sets of rules come from recordings on TradingView; which
text goes to which reader stands in ``settled_texts.py``.
"""

from __future__ import annotations

import re
from typing import NamedTuple


_MONTHS = ("january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december")

# -- the reader of a settled text --------------------------------------------

# A month may be written out, cut short or go on: its first three letters
# decide. Any other word has to stand here as it is.
_WORDS = {
    **{name[:3]: ("month", number) for number, name in enumerate(_MONTHS, 1)},
    "am": ("half", 0), "pm": ("half", 12),
    "z": ("zone", 0), "ut": ("zone", 0), "utc": ("zone", 0), "gmt": ("zone", 0),
    "est": ("zone", -5), "edt": ("zone", -4), "cst": ("zone", -6), "cdt": ("zone", -5),
    "mst": ("zone", -7), "mdt": ("zone", -6), "pst": ("zone", -8), "pdt": ("zone", -7),
}
_BLANKS = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_TOKENS = re.compile(
    rf"(?P<number>[0-9]+)|(?P<blank>[{_BLANKS}])|(?P<word>[^\x00-@{_BLANKS}]+)|.", re.S)
# A text that begins with a year of four digits: what of ``2024-02-01`` is
# there, up to a dash with nothing fitting behind it.
_YEAR_FIRST = re.compile(
    r"([0-9]{4})(?![0-9])(?:-(?:(0[1-9]|1[0-2])(?![0-9])"
    r"(?:-(?:(0[1-9]|[12][0-9]|3[01])(?![0-9]))?)?)?)?")
_CLOCK_BEHIND_T = re.compile(
    r"[Tt]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]+))?)?"
    r"(?:[Zz]|([+-])([01][0-9]|2[0-3]):?([0-5][0-9]))?")
_LAST_MOMENT = 8_640_000_000_000_000


class _Unreadable(ValueError):
    """The text names no date."""


class _Token(NamedTuple):
    kind: str  # "number", "blank", "word", "month", "half", "zone", "end" or one character
    value: int = 0
    text: str = ""


def _tokens(text: str) -> list[_Token]:
    found = []
    for piece in _TOKENS.finditer(_without_notes(text)):
        kind, written, value = piece.lastgroup or piece.group(), piece.group(), 0
        if kind == "number":
            value = int(written.lstrip("0")[:9] or 0)
        elif kind == "word":
            known, number = _WORDS.get(written[:3].lower(), (kind, 0))
            if known == "month" or len(written) <= 3:
                kind, value = known, number
        found.append(_Token(kind, value, written))
    return [*found, _Token("end")]


def _without_notes(text: str) -> str:
    """A note in round brackets counts as one mark without a meaning."""
    kept, depth = [], 0
    for char in text:
        if char == "(":
            if depth == 0:
                kept.append(",")
            depth += 1
        elif depth:
            depth -= char == ")"
        else:
            kept.append(char)
    return "".join(kept)


def _thousandths(digits: str) -> int:
    return int((digits + "00")[:3])


def _days_since_1970(year: int, month: int, day: int) -> int:
    """A day behind the end of its month runs on into the next one."""
    year -= month <= 2
    return (365 * year + year // 4 - year // 100 + year // 400
            + (153 * ((month + 9) % 12) + 2) // 5 + day - 719469)


class _SettledDate:
    """What the reader has taken from a text so far."""

    def __init__(self, text: str) -> None:
        self.numbers: list[int] = []   # of the day, in the order they are written
        self.year_first = False        # nothing but 2024-02-01, or a T behind it
        self.month: int | None = None  # one that is given by its name
        self.clock: list[int] = []     # hour, minute, second, thousandth
        self.half: int | None = None   # 0 behind am, 12 behind pm
        # Sign, hours and minutes, None while the minutes are still to come.
        self.zone: list[int | None] | None = None
        self.zone_is_glued = False     # to the number in front of it
        start = _YEAR_FIRST.match(text)
        if start is not None:
            self.numbers = [int(part) for part in start.groups() if part]
            text = text[start.end():]
            self.year_first = text[:1] in ("", "T", "t")
        self.begun = bool(self.numbers)
        if self.year_first and text:
            self._read_clock_behind_t(text)
            return
        self.tokens = _tokens(text)
        self.at = 0
        while (token := self._take()).kind != "end":
            self._read(token)

    def _read_clock_behind_t(self, text: str) -> None:
        found = _CLOCK_BEHIND_T.fullmatch(text)
        if found is None:
            raise _Unreadable
        hour, minute, second, fraction, sign, hours, minutes = found.groups()
        self.clock = [int(hour), int(minute), int(second or 0), _thousandths(fraction or "0")]
        if sign:
            self.zone = [-1 if sign == "-" else 1, int(hours), int(minutes)]

    def _take(self) -> _Token:
        token = self.tokens[self.at]
        self.at += token.kind != "end"
        return token

    def _next(self) -> _Token:
        return self.tokens[self.at]

    def _skip(self, kind: str) -> bool:
        found = self._next().kind == kind
        self.at += found
        return found

    def _behind_a_number(self) -> bool:
        """Whether the token taken last stands directly behind a number."""
        return self.at > 1 and self.tokens[self.at - 2].kind == "number"

    def _read(self, token: _Token) -> None:
        kind = token.kind
        if kind == "number":
            self.begun = True
            self._read_number(token.value)
        elif kind == "half" and self.clock:
            self.half = token.value
        elif kind == "month":
            self.month = token.value
            self._skip("-")
        elif kind == "zone" and self.begun:
            self.zone_is_glued = self._behind_a_number()
            self.zone = [-1 if token.value < 0 else 1, abs(token.value), 0]
        elif kind in ("word", "half", "zone"):
            # A word without a meaning may only stand in front of the date.
            if self.begun or self._next().kind == "number":
                raise _Unreadable
        elif kind in ("+", "-") and (self.clock or (self.zone and self.zone[1:] == [0, 0])):
            self._read_offset(-1 if kind == "-" else 1)
        elif kind in ("+", "-", ")") and self.begun:
            raise _Unreadable

    def _read_number(self, number: int) -> None:
        if self._skip(":"):
            if self._skip(":"):
                if self.clock:
                    raise _Unreadable
                self.clock = [number, 0]
                return
            if len(self.clock) == 4:
                raise _Unreadable
            self.clock.append(number)
            self._skip(".")
            return
        clock_takes_it = (0 < len(self.clock) < 4
                          and number <= (59, 59, 999)[len(self.clock) - 1])
        if self._skip(".") and clock_takes_it:
            fraction = self._take()
            if fraction.kind != "number":
                raise _Unreadable
            self._close_clock(number, _thousandths(fraction.text))
        elif self.zone and self.zone[2] is None and number <= 59:
            self.zone[2] = number
        elif clock_takes_it:
            self._close_clock(number)
            behind = self._next()
            if behind.kind not in ("end", "blank", "+", "-") and behind.text not in ("Z", "z"):
                raise _Unreadable
        else:
            if len(self.numbers) == 3:
                raise _Unreadable
            self.numbers.append(number)
            self._skip("-")

    def _close_clock(self, *numbers: int) -> None:
        self.clock = [*self.clock, *numbers, 0, 0, 0][:4]

    def _read_offset(self, sign: int) -> None:
        self.zone_is_glued = self._behind_a_number()
        self.begun = True
        token = self._take() if self._next().kind == "number" else _Token("number")
        if self._next().kind == ":":
            self.zone = [sign, token.value, None]
        elif len(token.text) in (1, 2):
            self.zone = [sign, token.value, 0]
        elif len(token.text) in (3, 4):
            self.zone = [sign, *divmod(token.value, 100)]
        else:
            raise _Unreadable

    def milliseconds(self) -> int:
        if not self.numbers:
            raise _Unreadable
        year, month, day = [*self.numbers, 1, 1][:3]
        if self.month is not None:
            first, second, month = year, month, self.month
            year, day = (second, first) if 1 <= first <= 31 else (first, second)
        elif not self.year_first and 1 <= year <= 31:
            month, day, year = year, month, day
        if not self.year_first and year < 100:
            year += 2000 if year < 50 else 1900
        hour, minute, second, thousandth = [*self.clock, 0, 0, 0, 0][:4]
        if self.half is not None:
            if hour > 12:
                raise _Unreadable
            hour = hour % 12 + self.half
        midnight = (hour, minute, second, thousandth) == (24, 0, 0, 0)
        if not (1 <= month <= 12 and 1 <= day <= 31 and (midnight or (
                hour <= 23 and minute <= 59 and second <= 59 and thousandth <= 999))):
            raise _Unreadable
        minute += (_days_since_1970(year, month, day) * 24 + hour) * 60
        # TradingView leaves out a zone that is glued to the clock of a date
        # with a month's name: "01 Feb 2024 00:00+02:00" is midnight in UTC,
        # and "2024-02-01 00:00+02:00" is two hours before it.
        if self.zone and not (self.zone_is_glued and self.month is not None):
            sign, hours, minutes = self.zone
            minute -= sign * (hours * 60 + (minutes or 0))
        moment = (minute * 60 + second) * 1000 + thousandth
        if abs(moment) > _LAST_MOMENT:
            raise _Unreadable
        return moment


def settled_date_ms(text: str) -> int | None:
    """Unix milliseconds of a text that is known before the first bar."""
    try:
        return _SettledDate(text.partition("\0")[0]).milliseconds()
    except _Unreadable:
        return None


# -- the reader of a text that can change ------------------------------------

DATE_TEXT_NAME = "_pf_date_text"
DATE_TEXT_MARKER = "/* __PINEFORGE_DATE_TEXT__ */"

# ``_pf_settled`` holds the settled texts that reach the same call, each with
# the moment the other reader found.
_DATE_TEXT_CPP = """\
static inline int64_t @name@(
        const std::string& _pf_text,
        std::initializer_list<std::pair<const char*, int64_t>> _pf_settled = {}) {
    for (const auto& _pf_pair : _pf_settled) {
        if (_pf_text == _pf_pair.first) return _pf_pair.second;
    }
    const int64_t _pf_missing = na<int64_t>();
    const size_t _pf_end = _pf_text.size();
    size_t _pf_at = 0;
    auto _pf_take = [&](char _pf_char) {
        if (_pf_at == _pf_end || _pf_text[_pf_at] != _pf_char) return false;
        ++_pf_at;
        return true;
    };
    auto _pf_digit = [&]() {
        return _pf_at < _pf_end && _pf_text[_pf_at] >= '0' && _pf_text[_pf_at] <= '9';
    };
    // Reads at most _pf_most digits and answers how many there were.
    auto _pf_number = [&](int _pf_most, int64_t& _pf_value) {
        int _pf_count = 0;
        for (_pf_value = 0; _pf_count < _pf_most && _pf_digit(); ++_pf_count, ++_pf_at)
            _pf_value = _pf_value * 10 + (_pf_text[_pf_at] - '0');
        return _pf_count;
    };
    auto _pf_signed_year = [&](int64_t& _pf_value) {
        const bool _pf_minus = _pf_take('-');
        if (!_pf_minus) _pf_take('+');
        if (_pf_number(9, _pf_value) == 0) return false;
        if (_pf_minus) _pf_value = -_pf_value;
        return true;
    };
    // Z, +05, +0530, +05:30 and the like, in seconds.
    auto _pf_offset = [&](int64_t& _pf_value) {
        if (_pf_take('Z') || _pf_take('z')) return true;
        const bool _pf_minus = _pf_take('-');
        if (!_pf_minus && !_pf_take('+')) return false;
        int64_t _pf_part = 0;
        if (_pf_number(2, _pf_part) != 2 || _pf_part > 23) return false;
        _pf_value = _pf_part * 3600;
        const bool _pf_colons = _pf_at < _pf_end && _pf_text[_pf_at] == ':';
        for (int64_t _pf_unit = 60; _pf_unit > 0 && _pf_at < _pf_end; _pf_unit /= 60) {
            if (_pf_colons && !_pf_take(':')) return false;
            if (_pf_number(2, _pf_part) != 2 || _pf_part > 59) return false;
            _pf_value += _pf_part * _pf_unit;
        }
        if (_pf_minus) _pf_value = -_pf_value;
        return true;
    };
    // Days since 1 January 1970.
    auto _pf_days = [](int64_t _pf_y, int64_t _pf_m, int64_t _pf_d) {
        _pf_y -= _pf_m <= 2;
        const int64_t _pf_ages = (_pf_y >= 0 ? _pf_y : _pf_y - 399) / 400;
        const int64_t _pf_rest = _pf_y - _pf_ages * 400;
        return _pf_ages * 146097 + _pf_rest * 365 + _pf_rest / 4 - _pf_rest / 100
            + (153 * ((_pf_m + 9) % 12) + 2) / 5 + _pf_d - 719469;
    };
    // The Monday of the week that holds 4 January.
    auto _pf_first_week = [&](int64_t _pf_y) {
        const int64_t _pf_fourth = _pf_days(_pf_y, 1, 4);
        return _pf_fourth - ((_pf_fourth + 3) % 7 + 7) % 7;
    };

    int64_t _pf_year = 1970, _pf_month = 1, _pf_day = 1, _pf_week = -1, _pf_day_of_year = -1;
    int64_t _pf_clock[3] = {0, 0, 0};
    int64_t _pf_fraction = 0, _pf_east = 0;
    std::string _pf_zone;
    if (_pf_text.find(' ') == std::string::npos) {
        // 2024, 2024-02-01, 2024-032, 2024-W05-4, T12:30, 2024-02-01T12:30Z
        bool _pf_dated = false;
        if (!_pf_take('T') && !_pf_take('t')) {
            _pf_dated = true;
            if (!_pf_signed_year(_pf_year)) return _pf_missing;
            if (_pf_take('-')) {
                if (_pf_take('W') || _pf_take('w')) {
                    if (_pf_number(2, _pf_week) == 0) return _pf_missing;
                    if (_pf_take('-') && _pf_number(1, _pf_day) == 0) return _pf_missing;
                } else {
                    const int _pf_count = _pf_number(3, _pf_month);
                    if (_pf_count == 0) return _pf_missing;
                    if (_pf_count == 3) {
                        _pf_day_of_year = _pf_month;
                    } else if (_pf_take('-') && _pf_number(2, _pf_day) == 0) {
                        return _pf_missing;
                    }
                }
            }
            if (_pf_at < _pf_end && !_pf_take('T') && !_pf_take('t')) return _pf_missing;
        }
        if (_pf_digit()) {
            int64_t _pf_unit = 3600000;
            for (int _pf_part = 0; _pf_part < 3; ++_pf_part, _pf_unit /= 60) {
                if (_pf_number(2, _pf_clock[_pf_part]) == 0) return _pf_missing;
                if (_pf_take('.') || _pf_take(',')) {
                    // Of the hour, the minute or the second in front of it.
                    if (!_pf_digit()) return _pf_missing;
                    for (int _pf_count = 0; _pf_count < 9 && _pf_digit(); ++_pf_count, ++_pf_at) {
                        _pf_fraction += (_pf_text[_pf_at] - '0') * _pf_unit;
                        _pf_unit /= 10;
                    }
                    _pf_fraction /= 10;
                    break;
                }
                if (_pf_part == 2 || !_pf_take(':')) break;
            }
        } else if (!_pf_dated) {
            return _pf_missing;
        }
        if (_pf_at < _pf_end && !_pf_offset(_pf_east)) return _pf_missing;
    } else {
        // 1 Feb 2024, 01 February 2024 12:30 +0200, Feb 1 2024 00:00:30 UTC+2
        const bool _pf_day_first = _pf_digit();
        if (_pf_day_first && (_pf_number(2, _pf_day) == 0 || !_pf_take(' '))) return _pf_missing;
        std::string _pf_word = _pf_text.substr(_pf_at, _pf_text.find(' ', _pf_at) - _pf_at);
        _pf_at += _pf_word.size();
        // A name is written Feb, feb or FEB, and in full only behind the day.
        size_t _pf_capitals = 0;
        const bool _pf_first = !_pf_word.empty() && _pf_word[0] >= 'A' && _pf_word[0] <= 'Z';
        for (char& _pf_letter : _pf_word) {
            if (_pf_letter < 'A' || _pf_letter > 'Z') continue;
            _pf_letter = static_cast<char>(_pf_letter - 'A' + 'a');
            ++_pf_capitals;
        }
        if (_pf_capitals > (_pf_first ? 1u : 0u) && _pf_capitals != _pf_word.size()) return _pf_missing;
        int64_t _pf_place = 0;
        _pf_month = 0;
        for (const char* _pf_name : {@months@}) {
            ++_pf_place;
            const std::string _pf_long = _pf_name;
            if (_pf_word == _pf_long.substr(0, 3) || (_pf_day_first && _pf_word == _pf_long))
                _pf_month = _pf_place;
        }
        if (_pf_month == 0 || !_pf_take(' ')) return _pf_missing;
        if (!_pf_day_first && (_pf_number(2, _pf_day) == 0 || !_pf_take(' '))) return _pf_missing;
        if (!_pf_signed_year(_pf_year)) return _pf_missing;
        if (_pf_at < _pf_end) {
            if (!_pf_take(' ') || _pf_number(2, _pf_clock[0]) == 0 || !_pf_take(':')
                    || _pf_number(2, _pf_clock[1]) == 0) return _pf_missing;
            if (_pf_take(':') && _pf_number(2, _pf_clock[2]) == 0) return _pf_missing;
        }
        if (_pf_at < _pf_end) {
            if (!_pf_take(' ')) return _pf_missing;
            const std::string _pf_rest = _pf_text.substr(_pf_at);
            if (_pf_rest.size() > 3 && _pf_rest.find(' ') == std::string::npos
                    && (_pf_rest.compare(0, 3, "UTC") == 0 || _pf_rest.compare(0, 3, "GMT") == 0)) {
                _pf_zone = _pf_rest;
                _pf_at = _pf_end;
            } else if (!_pf_offset(_pf_east)) {
                return _pf_missing;
            }
        }
    }
    if (_pf_at < _pf_end || _pf_year > 292000000 || _pf_year < -292000000) return _pf_missing;
    if (_pf_clock[0] > 23 || _pf_clock[1] > 59 || _pf_clock[2] > 59) return _pf_missing;
    int64_t _pf_date = 0;
    if (_pf_week >= 0) {
        const int64_t _pf_monday = _pf_first_week(_pf_year) + (_pf_week - 1) * 7;
        if (_pf_week == 0 || _pf_monday >= _pf_first_week(_pf_year + 1)
                || _pf_day < 1 || _pf_day > 7) return _pf_missing;
        _pf_date = _pf_monday + _pf_day - 1;
    } else if (_pf_day_of_year >= 0) {
        _pf_date = _pf_days(_pf_year, 1, 1) + _pf_day_of_year - 1;
        if (_pf_day_of_year == 0 || _pf_date >= _pf_days(_pf_year + 1, 1, 1)) return _pf_missing;
    } else {
        if (_pf_month < 1 || _pf_month > 12 || _pf_day < 1) return _pf_missing;
        _pf_date = _pf_days(_pf_year, _pf_month, _pf_day);
        if (_pf_date >= _pf_days(_pf_year + _pf_month / 12, _pf_month % 12 + 1, 1)) return _pf_missing;
    }
    // Behind UTC and GMT anything is a zone, and a wrong one stops the run.
    if (!_pf_zone.empty()) return @zoned@;
    return (((_pf_date * 24 + _pf_clock[0]) * 60 + _pf_clock[1]) * 60 + _pf_clock[2] - _pf_east) * 1000
        + _pf_fraction;
}"""


def date_text_cpp(name: str) -> str:
    """The second reader, for a text that is only known on the bar."""
    from .visit_call import _timestamp_calendar_lambda

    zoned = _timestamp_calendar_lambda("_pf_zone", *(
        f"static_cast<int>({field})" for field in (
            "_pf_year", "_pf_month", "_pf_day", "_pf_clock[0]", "_pf_clock[1]", "_pf_clock[2]")))
    months = ", ".join(f'"{month}"' for month in _MONTHS)
    return (_DATE_TEXT_CPP.replace("@name@", name).replace("@months@", months)
            .replace("@zoned@", zoned))
