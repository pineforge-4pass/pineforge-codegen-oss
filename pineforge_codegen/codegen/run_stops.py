"""Coded run stops."""

from .helpers import NamingHelper


RUN_STOP_SHIMS_CPP = r"""
#define _PF_NO_DATA_STOP(function, call, line, english) ::pineforge::pine_no_data_stop(function, call, line, english)
#define _PF_OTHER_SYMBOL_STOP(function, symbol, call, line, english) ::pineforge::pine_other_symbol_stop(function, symbol, call, line, english)
#define _PF_ARRAY_STOP(reason, method, english) ::pineforge::pine_array_stop(reason, method, std::string(english).c_str())
#define _PF_COLLECTION_STOP(reason, object, english) ::pineforge::pine_collection_stop(object, reason, english)
#define _PF_NA_STOP(object, english) ::pineforge::pine_na_stop(object, english)
#define _PF_LIMIT_STOP(limit, max, english) ::pineforge::pine_limit_stop(limit, max, english)
#define _PF_UNSUPPORTED_STOP(reason, line, english) ::pineforge::pine_unsupported_stop(reason, line, english)
#define _PF_STRING_STOP(reason, english) ::pineforge::pine_string_stop(reason, english)
#define _PF_ENGINE_INVARIANT(english, legacy_type) ::pineforge::pine_engine_invariant(english)
#define _PF_INVARIANT_AT(container, index) _pf_invariant_at(container, index)
#define _PF_SETTING_FAILURE(strategy, entrypoint, message, reason) (strategy)->_pf_record_setting_failure(entrypoint, message, [] { return reason ? ::pineforge::RunFailureInfo(::pineforge::RunFailureCode::setting_rejected, {{"entrypoint", entrypoint}, {"reason", reason}}) : ::pineforge::RunFailureInfo(::pineforge::RunFailureCode::setting_rejected, {{"entrypoint", entrypoint}}); })
template <typename Container, typename Index>
decltype(auto) _pf_invariant_at(Container& container, Index index) {
    try { return container.at(index); }
    catch (const std::out_of_range& error) { ::pineforge::pine_engine_invariant(error.what()); }
}
"""


# Emitted only for scripts that call timestamp() with a calendar
# or a zone; other scripts retain the original run-stop shim.
TIMEZONE_STOP_SHIM_CPP = r"""#define _PF_TIMEZONE_STOP(function, zone, english) ::pineforge::pine_timezone_stop(function, zone, english)
"""


# The lines around everything the program says about the memory of its lists.
LIST_MEMORY_BEGIN = "// list memory: begin"
LIST_MEMORY_END = "// list memory: end"

# ``_PF_LIST_ROOM(size, more)`` stands in front of a value on its way into a
# list. An assignment works out its right side first, so the size is read after
# the value, and the check runs before the list takes memory for it.
# ``_PF_LIST_MOST`` is the most entries a list may have, a number that the run
# keeps in the strategy. A function outside the strategy takes it as an argument.
# The words of the stop are TradingView's.
LIST_ROOM_CPP = f"""{LIST_MEMORY_BEGIN}
struct _PFListRoom {{
    std::size_t size;
    std::size_t more;
    std::size_t most;
    _PFListRoom(std::size_t size_, std::size_t more_, std::size_t most_)
        : size(size_), more(more_), most(most_) {{}}
    template <typename T>
    T&& operator=(T&& value) const {{
        if (size > most || more > most - size) stop(most);
        return static_cast<T&&>(value);
    }}
    [[noreturn]] static void stop(std::size_t limit) {{
        _PF_LIMIT_STOP("array_elements", static_cast<int64_t>(limit),
                       ("Array is too large. Maximum size is " + std::to_string(limit) + ".").c_str());
    }}
}};
#define _PF_LIST_MOST this->pineforge::source::PineStrategyHost::array_elements_limit()
#define _PF_LIST_ROOM(...) ::_PFListRoom(__VA_ARGS__, _PF_LIST_MOST) =
{LIST_MEMORY_END}
"""


def list_room(size: str, more: str = "1") -> str:
    """The check in front of a value that makes a list ``more`` entries longer."""
    return f"_PF_LIST_ROOM({size}, {more})"


def define_list_room(cpp: str) -> str:
    """Define the check in a program that uses it; leave any other as it is."""
    if "_PF_LIST_ROOM(" not in cpp and "::_PFListRoom(" not in cpp:
        return cpp
    return cpp.replace(RUN_STOP_SHIMS_CPP, RUN_STOP_SHIMS_CPP + LIST_ROOM_CPP, 1)


# The most UTF-16 units a text may have, counted as ``str.length`` counts them.
TEXT_UNIT_LIMIT = 40_960

# Whatever makes a text longer asks here before the longer text takes memory. No
# text has more units than bytes, so up to that many bytes only sizes are
# compared. C++ takes these plain additions before the library's templates: no
# ``+`` of the program is written in another way. The words are TradingView's.
TEXT_END_CPP = r"""// text memory: begin
static constexpr std::size_t _pf_text_end = @END@;

static inline std::size_t _pf_text_units(const std::string& text) {
    std::size_t units = 0;
    for (const char letter : text) {
        const unsigned char byte = static_cast<unsigned char>(letter);
        if ((byte & 0xC0u) != 0x80u) units += byte >= 0xF0u ? 2 : 1;
    }
    return units;
}

static inline void _pf_text_check(std::size_t units) {
    if (units <= _pf_text_end) return;
    std::string words = "String is too long ";
    words += std::to_string(units);
    words += ", max allowed length is @END@.";
    _PF_LIMIT_STOP("string_length", @END@LL, words.c_str());
}

static inline void _pf_text_room(const std::string& left, const std::string& right) {
    if (left.size() + right.size() > _pf_text_end)
        _pf_text_check(_pf_text_units(left) + _pf_text_units(right));
}

static inline std::string operator+(const std::string& left, const std::string& right) {
    _pf_text_room(left, right);
    return std::operator+(left, right);
}

static inline std::string operator+(const std::string& left, std::string&& right) {
    _pf_text_room(left, right);
    return std::operator+(left, std::move(right));
}

// The right side may be the left one itself.
static inline std::string operator+(std::string&& left, const std::string& right) {
    _pf_text_room(left, right);
    return std::move(left.append(right));
}

static inline std::string operator+(std::string&& left, std::string&& right) {
    _pf_text_room(left, right);
    return std::operator+(std::move(left), std::move(right));
}

// A text made of many pieces. Past the end its pieces are only counted: the
// stop names the whole length, and no memory is taken for it.
struct _PFText {
    std::string text;
    std::size_t units = 0;  // 0: not counted yet
    _PFText& operator+=(const std::string& piece) {
        if (units == 0 && text.size() + piece.size() <= _pf_text_end) {
            text += piece;
            return *this;
        }
        if (units == 0) units = _pf_text_units(text);
        units += _pf_text_units(piece);
        if (units <= _pf_text_end) text += piece;
        return *this;
    }
    _PFText& operator+=(char letter) {
        if (units > 0 || text.size() >= _pf_text_end) return *this += std::string(1, letter);
        text += letter;
        return *this;
    }
    std::string done() {
        _pf_text_check(units);
        return std::move(text);
    }
};

static inline void _pf_text_repeat_room(const std::string& text, int times,
                                        const std::string& between = std::string()) {
    if (times <= 0) return;
    const std::size_t count = static_cast<std::size_t>(times);
    if (count * (text.size() + between.size()) <= _pf_text_end) return;
    if (count * _pf_text_units(text) + (count - 1) * _pf_text_units(between) <= _pf_text_end)
        return;
    std::string words = "Cannot create a single string that repeats the `";
    words += text;
    words += "` string ";
    words += std::to_string(times);
    words += " times. The resulting string exceeds the maximum allowed length of @END@ characters.";
    _PF_LIMIT_STOP("string_length", @END@LL, words.c_str());
}

// The differences may wrap below zero; the sums are right again.
static inline void _pf_text_replace_room(const std::string& text, const std::string& part,
                                         const std::string& other, std::size_t finds = 1) {
    if (text.size() + finds * (other.size() - part.size()) > _pf_text_end)
        _pf_text_check(_pf_text_units(text)
                       + finds * (_pf_text_units(other) - _pf_text_units(part)));
}

static inline void _pf_text_replace_all_room(const std::string& text, const std::string& part,
                                             const std::string& other) {
    if (part.empty()) return _pf_text_replace_room(text, part, other, _pf_text_units(text) + 1);
    const std::size_t longer = other.size() > part.size() ? other.size() - part.size() : 0;
    if (text.size() * (1 + longer) <= _pf_text_end) return;
    std::size_t finds = 0;
    for (std::size_t at = 0; (at = text.find(part, at)) != std::string::npos; at += part.size())
        ++finds;
    _pf_text_replace_room(text, part, other, finds);
}

// An empty part is found in front of every unit of a text and behind the last one, and a
// later find is that last one again. ``other`` goes in at the finds ``first`` to ``last``.
// A letter of four bytes is two units: a find between them leaves two halves of three bytes.
static inline std::string _pf_text_put(const std::string& text, const std::string& other,
                                       std::size_t first, std::size_t last) {
    if (other.empty()) return text;
    first = std::min(first, _pf_text_units(text));
    const auto asked = [&](std::size_t find) { return first <= find && find <= last; };
    std::string result;
    std::size_t find = 0;
    for (std::size_t at = 0, size; at < text.size(); at += size) {
        const auto byte = [&](std::size_t i) { return static_cast<unsigned char>(text[at + i]); };
        const unsigned lead = byte(0);
        size = std::min<std::size_t>(text.size() - at,
                                     lead < 0xC0u ? 1 : lead < 0xE0u ? 2 : lead < 0xF0u ? 3 : 4);
        if (asked(find++)) result += other;
        if (size < 4 || !asked(find++)) {
            result.append(text, at, size);
            continue;
        }
        const unsigned letter = ((lead & 0x07u) << 18 | (byte(1) & 0x3Fu) << 12
                                 | (byte(2) & 0x3Fu) << 6 | (byte(3) & 0x3Fu)) - 0x10000u;
        const auto half = [&](unsigned unit) {
            result += static_cast<char>(0xE0u | unit >> 12);
            result += static_cast<char>(0x80u | (unit >> 6 & 0x3Fu));
            result += static_cast<char>(0x80u | (unit & 0x3Fu));
        };
        half(0xD800u + (letter >> 10));
        result += other;
        half(0xDC00u + (letter & 0x3FFu));
    }
    if (asked(find)) result += other;
    return result;
}
// text memory: end
""".replace("@END@", str(TEXT_UNIT_LIMIT))

# The text of ``str.format`` grows piece by piece too. The formatter also stands
# in programs that only write numbers, so its text gets an end here, where the
# program formats one.
FORMAT_TEXT_END = (
    ("from left to right.\n    std::string result;\n",
     "from left to right.\n    _PFText result;\n"),
    ("    return result + text;\n}\n",
     "    result += text;\n    return result.done();\n}\n"),
)


def define_text_end(cpp: str, joins_texts: bool) -> str:
    """Define the end of a text in a program that makes one longer; leave any
    other as it is. An addition looks like one of numbers, so the emitter tells
    whether it wrote one; every other way is found by its name."""
    formats = cpp.count("pine_str_format_tv(") > 2  # twice where it is defined, and a call
    if not (joins_texts or formats or "::_pf_text_" in cpp or "::_PFText " in cpp):
        return cpp
    if formats:
        for without_end, with_end in FORMAT_TEXT_END:
            cpp = cpp.replace(without_end, with_end, 1)
    return cpp.replace(RUN_STOP_SHIMS_CPP, RUN_STOP_SHIMS_CPP + TEXT_END_CPP, 1)


def history_index_literal(offset: int) -> int:
    """TradingView caps the bar count at the largest signed 32-bit index."""
    return min(offset, 2**31 - 1)


def constant_history_stop(offset: int) -> str:
    """TradingView reports a constant before bar execution."""
    shown = history_index_literal(offset)
    return (
        'pine_runtime_error(std::string("The script attempts to reference historical '
        f'data that is too far from the current bar ({shown} bars back). The '
        'history-referencing length for the expression must be a value between '
        '0 and 10000."));'
    )


def history_offset_guard(offset: str, line: int) -> str:
    """Check an already evaluated numeric offset without narrowing it."""
    return (
        f"if (!is_na({offset}) && ({offset} < 0 || {offset} > 10000)) "
        f'pine_runtime_error(std::string("History reference at line {line}: offset ") '
        f'+ std::to_string({offset}) '
        '+ ". The history offset must be a value between 0 and 10000."); '
    )


def history_capacity_guard(offset: str, capacity: int) -> str:
    """Check one captured offset against an explicitly selected retention."""
    return (
        f"if (!is_na({offset}) && {offset} >= {capacity}LL) "
        f'_PF_LIMIT_STOP("max_bars_back", {capacity}LL, '
        '(std::string("The script attempts to reference historical data that is too far '
        'from the current bar (") '
        f'+ std::to_string({offset}) '
        f'+ " bars back). The historical buffer\'s limit is {capacity} bars.").c_str()); '
    )


def checked_history_offset(offset: str, line: int, capacity: int | None = None,
                           *, check_range: bool = True) -> str:
    """Check one evaluated offset before its original type is narrowed."""
    range_check = (
        "if constexpr (!std::is_same_v<std::decay_t<decltype(_pf_idx_v)>, bool>) { "
        f"{history_offset_guard('_pf_idx_v', line)}}} "
    ) if check_range else ""
    capacity_check = (
        history_capacity_guard("_pf_idx_v", capacity)
        if capacity is not None else ""
    )
    return (
        f"([&]() {{ auto _pf_idx_v = ({offset}); "
        f"{range_check}{capacity_check}"
        "return _pf_idx_v; }())"
    )


def missing_offset_as_zero(offset: str) -> str:
    """The offset of a history read. A missing one is 0: TradingView reads the
    bar itself there. An infinite one stays, and the read gives na."""
    return (
        f"([&]() {{ auto _pf_idx_v = ({offset}); "
        "return (std::is_floating_point_v<decltype(_pf_idx_v)> "
        "? std::isnan((double)_pf_idx_v) : is_na(_pf_idx_v)) ? 0 : _pf_idx_v; }())"
    )


# What a run on another listing of its ticker stops with, once the host has told that
# TradingView takes this one for a request of ``syminfo.ticker``.
TICKER_ALONE_CPP = (
    "(std::string(\"This script requests '\") + syminfo_.ticker"
    " + \"' without its exchange, and the chart isn't the market that TradingView takes for it. "
    "Write syminfo.tickerid for the chart's own market, or the full id of the other one.\").c_str()"
)


def request_stop(marker: dict, words: str | None = None) -> str:
    """Metadata comes only from the original request's compile-time spelling.
    ``words`` is C++ for a text that only the run knows."""
    escape = NamingHelper._cpp_string_escape
    function = f'"{escape(marker["function"])}"'
    call = f'"{escape(marker["call"])}"'
    english = words or f'"{escape(marker["message"])}"'
    arguments = f'{function}, {call}, {marker["line"]}, {english}'
    if marker["kind"] == "other_symbol":
        literal = marker["symbol_literal"]
        symbol = "nullptr" if literal is None else f'"{escape(literal)}"'
        arguments = f'{function}, {symbol}, {call}, {marker["line"]}, {english}'
        return f"_PF_OTHER_SYMBOL_STOP({arguments})"
    return f"_PF_NO_DATA_STOP({arguments})"
