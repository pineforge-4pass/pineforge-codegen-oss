"""C++ that counts and cuts Pine text in UTF-16 code units.

TradingView measures a Pine string in UTF-16 code units: a character outside
the Basic Multilingual Plane (an emoji) is two units, every other character is
one. The generated code keeps text as UTF-8, whose byte counts differ from the
unit counts for every character that is not plain ASCII (an accent is two
bytes, a CJK character three, an emoji four). ``str.length``, ``str.pos`` and
``str.substring`` count and cut through these translation-unit-local helpers;
the engine is not involved.

A cut between the two units of an emoji leaves a lone surrogate. UTF-8 has no
form for it, so each half is kept as its own three-byte sequence, the form
``str.split`` gives its parts: the length of such a half is one unit.

The units are ``uint16_t`` in a ``std::vector``. A pattern of ``str.match``
reads whole characters instead: the two units of an emoji are one there
(recorded on TradingView). Regex search can widen each character to one regex
element, without emitting wide literals.

What only reads a text takes it as a view: the name of a trade
(``lent_texts.py``) needs no string of its own for that.

The block is emitted only when the body emits a call of one of the helpers
(a call that is only a plot argument emits nothing). The emitter holds the
block's place with ``TV_STRING_UNITS_MARKER`` until the body is generated.
"""

TV_STRING_UNITS_MARKER = "/* __PINEFORGE_TV_STRING_UNITS__ */"

TV_STRING_UNITS_CPP = r"""
#include <stdexcept>
#include <type_traits>

// One unit for each character, two for one of four bytes. Eight bytes at a time: a script may ask
// for the length of a long text in every turn of a loop.
inline int _pf_u16_length(std::string_view text) {
    constexpr std::uint64_t ones = 0x0101010101010101u;
    const char* at = text.data();
    const char* const end = at + text.size();
    std::size_t units = text.size();
    for (; end - at >= 8; at += 8) {
        // Spelled byte by byte; a compiler makes one read of the eight.
        const auto byte = [at](int i) {
            return static_cast<std::uint64_t>(static_cast<unsigned char>(at[i])) << (8 * i);
        };
        const std::uint64_t word = byte(0) | byte(1) | byte(2) | byte(3)
                                 | byte(4) | byte(5) | byte(6) | byte(7);
        if ((word & (ones << 7)) == 0) continue;
        const std::uint64_t inside = (word >> 7) & ~(word >> 6) & ones;
        const std::uint64_t four = (word >> 7) & (word >> 6) & (word >> 5) & (word >> 4) & ones;
        units += static_cast<std::size_t>((four * ones >> 56) - (inside * ones >> 56));
    }
    for (; at != end; ++at) {
        const unsigned char byte = static_cast<unsigned char>(*at);
        if ((byte & 0xC0u) == 0x80u) --units;
        if (byte >= 0xF0u) ++units;
    }
    return static_cast<int>(units);
}

inline std::vector<uint16_t> _pf_u16_decode(std::string_view text) {
    std::vector<uint16_t> units;
    units.reserve(text.size());
    std::size_t i = 0;
    while (i < text.size()) {
        const unsigned char lead = static_cast<unsigned char>(text[i]);
        std::size_t width = lead >= 0xF0u ? 4 : lead >= 0xE0u ? 3 : lead >= 0xC0u ? 2 : 1;
        uint32_t code = lead;
        if (width > text.size() - i) {
            width = 1;
        } else if (width > 1) {
            code = lead & (0xFFu >> (width + 1));
            for (std::size_t k = 1; k < width; ++k)
                code = (code << 6) | (static_cast<unsigned char>(text[i + k]) & 0x3Fu);
        }
        i += width;
        if (code >= 0x10000u) {
            code -= 0x10000u;
            units.push_back(static_cast<uint16_t>(0xD800u + (code >> 10)));
            units.push_back(static_cast<uint16_t>(0xDC00u + (code & 0x3FFu)));
        } else {
            units.push_back(static_cast<uint16_t>(code));
        }
    }
    return units;
}

// The units from begin to end, as UTF-8. A high surrogate that the cut leaves
// without its low one (or the reverse) is a lone half, kept as three bytes.
inline std::string _pf_u16_encode(const std::vector<uint16_t>& units, std::size_t begin,
                                  std::size_t end) {
    std::string text;
    text.reserve((end - begin) * 3);
    for (std::size_t i = begin; i < end; ++i) {
        uint32_t code = units[i];
        if (code >= 0xD800u && code < 0xDC00u && i + 1 < end) {
            const uint32_t next = units[i + 1];
            if (next >= 0xDC00u && next < 0xE000u) {
                code = 0x10000u + ((code - 0xD800u) << 10) + (next - 0xDC00u);
                ++i;
            }
        }
        if (code < 0x80u) {
            text.push_back(static_cast<char>(code));
        } else if (code < 0x800u) {
            text.push_back(static_cast<char>(0xC0u | (code >> 6)));
            text.push_back(static_cast<char>(0x80u | (code & 0x3Fu)));
        } else if (code < 0x10000u) {
            text.push_back(static_cast<char>(0xE0u | (code >> 12)));
            text.push_back(static_cast<char>(0x80u | ((code >> 6) & 0x3Fu)));
            text.push_back(static_cast<char>(0x80u | (code & 0x3Fu)));
        } else {
            text.push_back(static_cast<char>(0xF0u | (code >> 18)));
            text.push_back(static_cast<char>(0x80u | ((code >> 12) & 0x3Fu)));
            text.push_back(static_cast<char>(0x80u | ((code >> 6) & 0x3Fu)));
            text.push_back(static_cast<char>(0x80u | (code & 0x3Fu)));
        }
    }
    return text;
}

inline bool _pf_u16_half_at(std::string_view text, std::size_t at) {
    return at < text.size() && text.size() - at >= 3
        && static_cast<unsigned char>(text[at]) == 0xEDu
        && (static_cast<unsigned char>(text[at + 1]) & 0xE0u) == 0xA0u
        && (static_cast<unsigned char>(text[at + 2]) & 0xC0u) == 0x80u;
}

inline bool _pf_u16_has_half(std::string_view text) {
    for (auto i = text.find('\355'); i != std::string::npos; i = text.find('\355', i + 1))
        if (_pf_u16_half_at(text, i)) return true;
    return false;
}

inline int _pf_u16_pos(std::string_view text, std::string_view needle) {
    if (needle.empty()) return 0;
    if (!_pf_u16_has_half(needle) && !_pf_u16_has_half(text)) {
        const auto at = text.find(needle);
        return at == std::string::npos ? na<int>() : _pf_u16_length(text.substr(0, at));
    }
    const auto units = _pf_u16_decode(text);
    const auto part = _pf_u16_decode(needle);
    const auto at = std::search(units.begin(), units.end(), part.begin(), part.end());
    return at == units.end() ? na<int>() : static_cast<int>(at - units.begin());
}

inline bool _pf_u16_contains(std::string_view text, std::string_view part) {
    return !is_na(_pf_u16_pos(text, part));
}

inline bool _pf_u16_affix(std::string_view text, std::string_view part, bool at_end) {
    if (!_pf_u16_has_half(part) && !_pf_u16_has_half(text)) {
        return part.size() <= text.size()
            && text.compare(at_end ? text.size() - part.size() : 0, part.size(), part) == 0;
    }
    const auto units = _pf_u16_decode(text);
    const auto affix = _pf_u16_decode(part);
    return affix.size() <= units.size() && std::equal(
        affix.begin(), affix.end(), at_end ? units.end() - affix.size() : units.begin());
}

inline std::string _pf_u16_rejoin(std::string text) {
    std::string joined;
    std::size_t copied = 0;
    for (auto i = text.find('\355'); i != std::string::npos; i = text.find('\355', i + 1)) {
        if (text.size() - i < 6) break;
        if (!_pf_u16_half_at(text, i) || !_pf_u16_half_at(text, i + 3)
                || (static_cast<unsigned char>(text[i + 1]) & 0x10u) != 0
                || (static_cast<unsigned char>(text[i + 4]) & 0x10u) == 0)
            continue;
        const auto payload = [&](std::size_t at) {
            return ((static_cast<unsigned char>(text[at + 1]) & 0x0Fu) << 6)
                | (static_cast<unsigned char>(text[at + 2]) & 0x3Fu);
        };
        const uint32_t code = 0x10000u + (payload(i) << 10) + payload(i + 3);
        if (copied == 0) joined.reserve(text.size());
        joined.append(text, copied, i - copied);
        joined.push_back(static_cast<char>(0xF0u | (code >> 18)));
        joined.push_back(static_cast<char>(0x80u | ((code >> 12) & 0x3Fu)));
        joined.push_back(static_cast<char>(0x80u | ((code >> 6) & 0x3Fu)));
        joined.push_back(static_cast<char>(0x80u | (code & 0x3Fu)));
        copied = i + 6;
        i = copied - 1;
    }
    if (copied == 0) return text;
    joined.append(text, copied, std::string::npos);
    return joined;
}

// The matcher reads one byte per atom, and an atom is a whole character: the two
// halves of an emoji are one, and a half by itself is one, too. Map each distinct
// non-ASCII character in order so ranges keep their ordering and ASCII regex syntax
// stays intact.
inline std::string _pf_u8_match(const std::string& source, const std::string& pattern) {
    const auto non_ascii = [](const std::string& text) {
        return std::any_of(text.begin(), text.end(),
                           [](unsigned char byte) { return byte >= 0x80u; });
    };
    if (!non_ascii(source) && !non_ascii(pattern)) return pine_str_match(source, pattern);
    const auto characters = [](const std::string& text) {
        std::vector<uint32_t> found;
        for (const uint32_t unit : _pf_u16_decode(text)) {
            const uint32_t before = found.empty() ? 0u : found.back();
            if (unit >= 0xDC00u && unit < 0xE000u && before >= 0xD800u && before < 0xDC00u)
                found.back() = 0x10000u + ((before - 0xD800u) << 10) + (unit - 0xDC00u);
            else
                found.push_back(unit);
        }
        return found;
    };
    const auto written = [](const std::vector<uint32_t>& text, std::size_t begin, std::size_t end) {
        std::vector<uint16_t> units;
        units.reserve((end - begin) * 2);
        for (std::size_t i = begin; i < end; ++i) {
            if (text[i] >= 0x10000u) {
                units.push_back(static_cast<uint16_t>(0xD800u + ((text[i] - 0x10000u) >> 10)));
                units.push_back(static_cast<uint16_t>(0xDC00u + ((text[i] - 0x10000u) & 0x3FFu)));
            } else {
                units.push_back(static_cast<uint16_t>(text[i]));
            }
        }
        return _pf_u16_encode(units, 0, units.size());
    };
    const auto source_text = characters(source);
    const auto pattern_text = characters(pattern);
    std::vector<uint32_t> wide;
    for (const auto letter : source_text) if (letter >= 0x80u) wide.push_back(letter);
    for (const auto letter : pattern_text) if (letter >= 0x80u) wide.push_back(letter);
    std::sort(wide.begin(), wide.end());
    wide.erase(std::unique(wide.begin(), wide.end()), wide.end());
    if (wide.size() > 0x80u) {
        // The alphabet no longer fits in the free bytes. Give each character
        // one regex element.
        const std::wstring text(source_text.begin(), source_text.end());
        try {
            const std::wregex expression(pattern_text.begin(), pattern_text.end());
            std::wsmatch match;
            if (!std::regex_search(text, match, expression)) return {};
            const auto& part = match[0];
            return written(source_text, part.first - text.cbegin(), part.second - text.cbegin());
        } catch (const std::regex_error&) {
            return {};
        }
    }
    const auto narrow = [&](const std::vector<uint32_t>& text) {
        std::string mapped;
        mapped.reserve(text.size());
        for (const auto letter : text) {
            const auto byte = letter < 0x80u ? letter
                : 0x80u + (std::lower_bound(wide.begin(), wide.end(), letter) - wide.begin());
            mapped.push_back(static_cast<char>(byte));
        }
        return mapped;
    };
    const std::string mapped = pine_str_match(narrow(source_text), narrow(pattern_text));
    std::vector<uint32_t> matched;
    matched.reserve(mapped.size());
    for (const unsigned char byte : mapped)
        matched.push_back(byte < 0x80u ? byte : wide[byte - 0x80u]);
    return written(matched, 0, matched.size());
}

// std::string::substr in units: past the end it throws std::out_of_range with
// the text substr gives (the units are counted), and a count beyond the end is
// cut to the end.
inline std::string _pf_u16_substr(const std::string& text, std::size_t begin,
                                  std::size_t count = std::string::npos) {
    bool ascii = true;
    for (const char c : text) {
        if (static_cast<unsigned char>(c) >= 0x80u) { ascii = false; break; }
    }
    if (ascii) return text.substr(begin, count);
    const std::vector<uint16_t> units = _pf_u16_decode(text);
    if (begin > units.size())
        throw std::out_of_range("basic_string::substr: __pos (which is " + std::to_string(begin)
                                + ") > this->size() (which is " + std::to_string(units.size()) + ")");
    const std::size_t end = count > units.size() - begin ? units.size() : begin + count;
    return _pf_u16_encode(units, begin, end);
}

template <typename T>
inline std::size_t _pf_u16_substr_position(T value, std::size_t length,
                                           bool clamp_to_length) {
    if constexpr (!std::is_same_v<std::decay_t<T>, bool>) {
        if (is_na(value)) return 0;
    }
    if constexpr (std::is_signed_v<T> || std::is_floating_point_v<T>) {
        if (value < 0) {
            if constexpr (std::is_integral_v<T>) {
                throw std::out_of_range(
                    "basic_string::substr: __pos (which is "
                    + std::to_string(static_cast<std::size_t>(value))
                    + ") > this->size() (which is "
                    + std::to_string(length) + ")");
            }
            throw std::out_of_range("substring position is negative");
        }
    }
    if (value > length) {
        if (clamp_to_length) return length;
        if constexpr (std::is_integral_v<T>) {
            throw std::out_of_range(
                "basic_string::substr: __pos (which is "
                + std::to_string(static_cast<std::size_t>(value))
                + ") > this->size() (which is " + std::to_string(length) + ")");
        }
        throw std::out_of_range("substring position is past the source length");
    }
    return static_cast<std::size_t>(value);
}

template <typename BeginT>
inline std::string _pf_u16_substr_checked(const std::string& text, BeginT begin) {
    const std::size_t length = static_cast<std::size_t>(_pf_u16_length(text));
    const std::size_t begin_pos = _pf_u16_substr_position(begin, length, false);
    return _pf_u16_substr(text, begin_pos, length - begin_pos);
}

template <typename BeginT, typename EndT>
inline std::string _pf_u16_substr_checked(const std::string& text, BeginT begin,
                                          EndT end) {
    const std::size_t length = static_cast<std::size_t>(_pf_u16_length(text));
    const std::size_t begin_pos = _pf_u16_substr_position(begin, length, false);
    const std::size_t end_pos = _pf_u16_substr_position(end, length, true);
    if (begin_pos > end_pos) {
        throw std::out_of_range("substring begin position is after end position");
    }
    return _pf_u16_substr(text, begin_pos, end_pos - begin_pos);
}
"""
