"""C++ number formatting emitted for Pine string calls.

The engine's str_tostring(..., "mintick") already performs tick rounding and
keeps trailing zeros, so the generated helper delegates that mode. Its default
str_tostring uses std::to_string, its percent multiplies by 100, and its
volume keeps two decimals; the TradingView tapes refute all three. The engine
str_format only replaces plain {i} and cannot parse MessageFormat styles.
These gaps are handled here in one TU-local formatter shared by str.tostring,
str.format, log.* and array.join. No runtime ABI or Python dependency is added.
"""

# Whether a program joins an array of floats is known only after its body is
# generated. Until then this holds the formatter's place if nothing else needs it.
TV_NUMBER_FORMAT_MARKER = "/* __PINEFORGE_TV_NUMBER_FORMAT__ */"

TV_NUMBER_FORMAT_CPP = r"""
struct _PFTvFormatValue {
    enum class Kind { Number, Text } kind;
    double number = 0.0;
    std::string text;

    // A float goes in as it is: an infinity isn't a missing number here.
    template <class T, std::enable_if_t<std::is_arithmetic_v<T> &&
                                        !std::is_same_v<T, bool>, int> = 0>
    _PFTvFormatValue(T value)
        : kind(Kind::Number),
          number(std::is_integral_v<T> && is_na(value)
                     ? na<double>() : static_cast<double>(value)) {}
    _PFTvFormatValue(bool value)
        : kind(Kind::Text), text(value ? "true" : "false") {}
    _PFTvFormatValue(const std::string& value)
        : kind(Kind::Text), text(value) {}
    _PFTvFormatValue(const char* value)
        : kind(Kind::Text), text(value) {}
};

static std::string _pf_tv_trim(const std::string& value) {
    const size_t first = value.find_first_not_of(" \t");
    if (first == std::string::npos) return "";
    const size_t last = value.find_last_not_of(" \t");
    return value.substr(first, last - first + 1);
}

// The name of a type or a style: blanks around it and capitals don't count.
static std::string _pf_tv_keyword(const std::string& value) {
    std::string name = _pf_tv_trim(value);
    for (char& c : name)
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    return name;
}

static void _pf_tv_increment_digits(std::string& digits) {
    for (size_t i = digits.size(); i > 0; --i) {
        if (digits[i - 1] != '9') {
            ++digits[i - 1];
            return;
        }
        digits[i - 1] = '0';
    }
    digits.insert(digits.begin(), '1');
}

// Spells a number that isn't negative with the digits its text has. A whole
// number has all of them below 2^58. From there on its last digit is rounded to a
// zero, from 2^61 on its last two. From 2^63 on it has the fewest digits that lie
// closer to it than half the way to the next number.
static std::to_chars_result _pf_tv_spelling(char* first, char* last, double size) {
    if (size < 0x1p58) return std::to_chars(first, last, size);
    if (size < 0x1p63) {
        const unsigned long long cut = size < 0x1p61 ? 10 : 100;
        return std::to_chars(first, last,
                             (static_cast<unsigned long long>(size) + cut / 2) / cut * cut);
    }
    const auto shortest = std::to_chars(first, last, size, std::chars_format::scientific);
    // The shortest spelling reads back, but it can lie exactly half-way. Without
    // its factors of two it then has 54 bits, one more than a number holds.
    const char* const exponent = std::find(first, shortest.ptr, 'e');
    unsigned long long bits = 0;
    int places = -1;
    for (const char* at = first; at != exponent; ++at) {
        if (*at == '.') continue;
        bits = bits * 10 + static_cast<unsigned long long>(*at - '0');
        ++places;
    }
    int zeros = 0;
    std::from_chars(exponent + 2, shortest.ptr, zeros);
    zeros -= places;
    while (bits % 2 == 0) bits /= 2;
    for (; zeros > 0 && bits >> 54 == 0; --zeros) bits *= 5;
    if (zeros != 0 || bits >> 53 != 1) return shortest;
    // Add digits until the spelling moves.
    std::to_chars_result longer{};
    do longer = std::to_chars(first, last, size, std::chars_format::scientific, ++places);
    while (*(std::find(first, longer.ptr, 'e') - 1) == '0');
    return longer;
}

// The digits of a number's text, without the zeros at both ends, and the place of
// the decimal point in them. A zero has none.
static std::string _pf_tv_digits(double size, int& decimal_point) {
    char buffer[128];
    const auto converted = _pf_tv_spelling(buffer, buffer + sizeof buffer, size);
    if (converted.ec != std::errc{})
        _PF_ENGINE_INVARIANT("shortest-decimal conversion failed", std::runtime_error);
    const std::string spelling(buffer, converted.ptr);

    const size_t exponent_pos = spelling.find_first_of("eE");
    const std::string mantissa = spelling.substr(0, exponent_pos);
    int exponent = 0;
    if (exponent_pos != std::string::npos) {
        size_t i = exponent_pos + 1;
        bool exponent_negative = false;
        if (i < spelling.size() && (spelling[i] == '+' || spelling[i] == '-')) {
            exponent_negative = spelling[i] == '-';
            ++i;
        }
        for (; i < spelling.size(); ++i)
            exponent = exponent * 10 + (spelling[i] - '0');
        if (exponent_negative) exponent = -exponent;
    }

    std::string digits;
    decimal_point = 0;
    bool after_point = false;
    for (char ch : mantissa) {
        if (ch == '.') {
            after_point = true;
        } else {
            digits += ch;
            if (!after_point) ++decimal_point;
        }
    }
    decimal_point += exponent;
    const size_t leading_zeroes = digits.find_first_not_of('0');
    if (leading_zeroes == std::string::npos) {
        decimal_point = 0;
        return "";
    }
    digits.erase(digits.find_last_not_of('0') + 1);
    digits.erase(0, leading_zeroes);
    decimal_point -= static_cast<int>(leading_zeroes);
    return digits;
}

// The number nearest to its written digits up to `places` behind the point. A 5 behind
// them goes up.
static double _pf_tv_round_digits(double value, int places) {
    int decimal_point = 0;
    std::string digits = _pf_tv_digits(std::fabs(value), decimal_point);
    const int keep = decimal_point + places;
    if (keep >= static_cast<int>(digits.size())) return value;
    const bool up = keep >= 0 && digits[static_cast<size_t>(keep)] >= '5';
    digits.resize(static_cast<size_t>(std::max(keep, 0)));
    if (up) _pf_tv_increment_digits(digits);
    digits = "0" + digits + "e-" + std::to_string(places);
    return std::copysign(std::strtod(digits.c_str(), nullptr), value);
}

// A number pattern, read as Java's DecimalFormat reads it: a text, the places for
// the digits and a text again, and behind a ; the two texts of a number below zero.
struct _PFTvPattern {
    std::string front, back, below_front, below_back;
    int whole = 0, zeros = 0;      // The places in front of the point; those always written.
    int places = 0, required = 0;  // The same behind the point.
    bool point = false;
    int group = -1;                // The places behind the last comma.
    int power = 0;                 // The digits an exponent has at least.
    double factor = 1.0;

    explicit _PFTvPattern(const std::string& pattern) {
        if (pattern.empty()) {
            // Groups of three, every place behind the point, and none in front of it.
            group = 3;
            places = 340;
        }
        size_t at = 0;
        front = text(pattern, at, "#0,.;", factor);
        for (; at < pattern.size(); ++at) {
            const char c = pattern[at];
            if (c == '0' || c == '#') {
                ++(point ? places : whole);
                if (c == '0') ++(point ? required : zeros);
                if (!point && group >= 0) ++group;
            } else if (c == ',') {
                if (!point) group = 0;
            } else if (c == '.') {
                point = true;
            } else {
                break;
            }
        }
        // Without any 0 the place in front of the point is written all the same, or
        // else the first one behind it.
        if (point && zeros + required == 0) {
            zeros = std::min(whole, 1);
            required = std::min(places, 1 - zeros);
        }
        if (whole + places > 0 && pattern.compare(at, 2, "E0") == 0)
            while (pattern[++at] == '0') ++power;
        back = text(pattern, at, ";", factor);
        below_front = "-" + front;
        below_back = back;
        if (at + 1 >= pattern.size()) return;
        double ignored = 1.0;
        const std::string other_front = text(pattern, ++at, "#0,.", ignored);
        at = std::min(pattern.find_first_not_of("#0,.E", at), pattern.size());
        const std::string other_back = text(pattern, at, ";", ignored);
        if (other_front == front && other_back == back) return;
        below_front = other_front;
        below_back = other_back;
    }

    // The text from `at` to one of the signs in `end`. Quotes hide a sign, and two of
    // them are one. A percent sign multiplies the number by 100, a per mille sign by 1000.
    static std::string text(const std::string& pattern, size_t& at, const std::string& end,
                            double& factor) {
        std::string result;
        bool quoted = false;
        for (; at < pattern.size(); ++at) {
            const char c = pattern[at];
            if (c == '\'') {
                if (pattern[at + 1] != c) {
                    quoted = !quoted;
                    continue;
                }
                ++at;
            } else if (!quoted) {
                if (end.find(c) != std::string::npos) break;
                if (c == '%') factor = 100.0;
                if (pattern.compare(at, 3, "\342\200\260") == 0) factor = 1000.0;
            }
            result += c;
        }
        return result;
    }

    // The digits in the places of the pattern.
    std::string write(const std::string& digits, int decimal_point) const {
        const int count = static_cast<int>(digits.size());
        int before = std::max(decimal_point, zeros), behind = required, exponent = 0;
        if (power > 0) {
            // With more places than zeros in front of the point the exponent is a
            // multiple of the places.
            const int step = whole > std::max(zeros, 1) ? whole : 0;
            before = step ? 1 : zeros;
            if (count > 0) {
                exponent = !step ? decimal_point - zeros
                    : (decimal_point > 0 ? decimal_point - 1 : decimal_point - step) / step * step;
                before = decimal_point - exponent;
                decimal_point = before;
            }
            behind = std::max(0, zeros + required - before);
        }
        const auto digit = [&](int at) {
            return at >= 0 && at < count ? digits[static_cast<size_t>(at)] : '0';
        };
        std::string result;
        for (int left = before; left > 0; --left) {
            result += digit(decimal_point - left);
            if (power == 0 && group > 0 && left > 1 && (left - 1) % group == 0) result += ',';
        }
        const int end = std::max(count, decimal_point + behind);
        if (result.empty() && end <= decimal_point) result = "0";
        if (end > decimal_point || (point && places == 0)) result += '.';
        for (int at = decimal_point; at < end; ++at) result += digit(at);
        if (power > 0) {
            const std::string size = std::to_string(std::abs(exponent));
            result += exponent < 0 ? "E-" : "E";
            for (int filled = static_cast<int>(size.size()); filled < power; ++filled) result += '0';
            result += size;
        }
        return result;
    }
};

// A number under a pattern. `message`: the pattern stands in str.format.
static std::string _pf_tv_pattern(double value, const std::string& pattern,
                                  bool message = false) {
    if (std::isnan(value) || (!message && std::isinf(value))) return "NaN";
    const _PFTvPattern form(pattern);
    if (!message) {
        // str.tostring rounds a number to the places of its pattern before it writes it: a
        // 5 goes up by the written digits. With a percent sign or without a place it leaves
        // that out. A zero has no sign.
        if (form.whole + form.places > 0 && pattern.find('%') == std::string::npos)
            value = _pf_tv_round_digits(value, form.places);
        value += 0.0;
    }
    value *= form.factor;
    const double size = std::fabs(value);
    int decimal_point = 0;
    std::string digits, text = "\342\210\236";
    // Cuts the digits behind the first `keep` of them. The number itself decides about a
    // single 5, for it can be less than the half or more. An exact half goes up; in
    // str.format it goes to the even digit, unless the number is whole.
    const auto cut = [&](int keep) {
        const int count = static_cast<int>(digits.size());
        if (keep >= count) return;
        bool up = keep >= 0 && digits[static_cast<size_t>(keep)] >= '5';
        if (up && keep + 1 == count && digits.back() == '5') {
            char buffer[80];
            const auto converted = std::to_chars(buffer, buffer + sizeof buffer, size,
                                                 std::chars_format::scientific, 60);
            std::string all(buffer, std::find(buffer, converted.ptr, 'e'));
            all.erase(1, 1);  // The point.
            all.erase(all.find_last_not_of('0') + 1);
            const int side = all.compare(digits);
            up = side > 0 || (side == 0 && (!message || size == std::floor(size)
                || (keep > 0 && digits[static_cast<size_t>(keep) - 1] % 2 != 0)));
        }
        digits.resize(static_cast<size_t>(std::max(keep, 0)));
        const size_t kept = digits.size();
        if (up) _pf_tv_increment_digits(digits);
        if (digits.size() > kept) ++decimal_point;
        digits.erase(digits.find_last_not_of('0') + 1);
        if (digits.empty()) decimal_point = 0;
    };
    if (!std::isinf(size)) {
        digits = _pf_tv_digits(size, decimal_point);
        cut((form.power > 0 ? form.whole : decimal_point) + form.places);
        text = form.write(digits, decimal_point);
    }
    const bool below = std::signbit(value);
    return (below ? form.below_front : form.front) + text
        + (below ? form.below_back : form.back);
}

// A number as Java writes it without a pattern, and array.join a float: all its digits, at
// least one behind the point, and an exponent below 0.001 and from ten millions on.
static std::string _pf_tv_plain(double value) {
    if (std::isinf(value)) return value < 0.0 ? "-Infinity" : "Infinity";
    const double size = std::fabs(value);
    const bool in_full = size == 0.0 || (size >= 0.001 && size < 1e7);
    return _pf_tv_pattern(
        value, in_full ? "0.0####################" : "0.0################E0", true);
}

// `given`: the script has a pattern there, and an empty one isn't the same as none.
// `pricescale`: the places of a price. If the run has none, the tick gives them.
static std::string pine_str_tostring_tv(double value,
                                        const std::string& format_mode = "",
                                        double mintick = 0.0, bool given = false,
                                        double pricescale = 0.0) {
    // The sign stands behind a missing number too, and the unit behind an infinity: NaNT.
    if (format_mode == "percent") return _pf_tv_pattern(value, "0.00") + "%";
    if (format_mode == "mintick")
        return pine_str_tostring(value, format_mode, mintick, pricescale);
    if (format_mode == "volume") {
        const double magnitude = std::fabs(value);
        double scale = 1.0;
        const char* unit = "";
        if (magnitude >= 1.0e12) { scale = 1.0e12; unit = "T"; }
        else if (magnitude >= 1.0e9) { scale = 1.0e9; unit = "B"; }
        else if (magnitude >= 1.0e6) { scale = 1.0e6; unit = "M"; }
        else if (magnitude >= 1.0e3) { scale = 1.0e3; unit = "K"; }
        return _pf_tv_pattern(value / scale, *unit ? "#.###" : "#") + unit;
    }
    if (!std::isfinite(value)) return "NaN";
    if (format_mode.empty() && !given) {
        // Without a pattern: up to ten places, by the number's exact value, and an
        // exponent from 10^21 on and from 10^-21 down. A zero has no sign.
        const double size = std::fabs(value);
        const bool in_full = size == 0.0 || (size > 1e-21 && size < 1e21);
        const std::string text = _pf_tv_pattern(
            value, in_full ? "#.##########" : "0.##########E0", true);
        return text == "-0" ? "0" : text;
    }
    return _pf_tv_pattern(value, format_mode);
}

template <class T, std::enable_if_t<std::is_integral_v<T> &&
                                    !std::is_same_v<T, bool>, int> = 0>
static std::string pine_str_tostring_tv(T value,
                                        const std::string& format_mode = "",
                                        double mintick = 0.0, bool given = false,
                                        double pricescale = 0.0) {
    return pine_str_tostring_tv(
        is_na(value) ? na<double>() : static_cast<double>(value),
        format_mode, mintick, given, pricescale);
}

static std::string _pf_tv_number_style(double value, const std::string& style) {
    const std::string fmt = _pf_tv_keyword(style);
    std::string pattern = fmt.empty() ? "#,##0.###" : fmt == "integer" ? "#,##0"
        : fmt == "percent" ? "#,##0%" : fmt == "currency" ? "\302\244#,##0.00" : style;
    // The sign for a currency stands for the dollar here.
    for (size_t at; (at = pattern.find("\302\244")) != std::string::npos;)
        pattern.replace(at, 2, "$");
    return _pf_tv_pattern(value, pattern, true);
}

// A time in milliseconds, in UTC. The engine writes it: the named forms in the
// letters of str.format_time, a pattern of the script's own as it is.
static std::string _pf_tv_time_style(double value, bool date, const std::string& style) {
    // A missing time prints as the first moment of 1970.
    if (std::isnan(value)) value = 0;
    // What can't be a time prints as a number.
    if (!(std::fabs(value) < 9.2e18)) return _pf_tv_number_style(value, "");
    const std::string form = _pf_tv_keyword(style);
    std::string pattern = style;
    // TradingView puts a narrow no-break space in front of AM and PM here.
    if (form.empty() || form == "medium") pattern = date ? "MMM d, yyyy" : "h:mm:ss\u202Fa";
    else if (form == "short") pattern = date ? "M/d/yy" : "h:mm\u202Fa";
    else if (form == "long") pattern = date ? "MMMM d, yyyy" : "h:mm:ss\u202Fa z";
    else if (form == "full") pattern = date ? "EEEE, MMMM d, yyyy" : "h:mm:ss\u202Fa zzzz";
    // By this name the zone is called UTC, by the name "UTC" it is called GMT.
    return pine_str_format_time(static_cast<long long>(value), pattern, "Etc/UTC");
}

static std::string pine_str_format_tv(
    const std::string& format_string,
    const std::vector<_PFTvFormatValue>& args) {
    // Why the run stops: the pattern can't be read, or an argument isn't of
    // the type its placeholder asks for.
    const auto pattern_stop = [](const std::string& words) {
        _PF_STRING_STOP("format_pattern_invalid", words.c_str());
    };
    const auto argument_stop = [](const std::string& words) {
        _PF_STRING_STOP("format_argument_type", words.c_str());
    };
    // First the whole pattern is read. A fault in it stops the run, whatever
    // the arguments are.
    struct Placeholder {
        std::string before;   // The text in front of it.
        std::string written;  // The placeholder as the pattern has it.
        size_t index;
        std::string type;
        std::string style;
    };
    std::vector<Placeholder> placeholders;
    std::string text;
    bool quoted = false;
    for (size_t i = 0; i < format_string.size();) {
        const char c = format_string[i];
        if (c == '\'') {
            if (i + 1 < format_string.size() && format_string[i + 1] == '\'') {
                text += '\'';
                i += 2;
            } else {
                quoted = !quoted;
                ++i;
            }
            continue;
        }
        if (c != '{' || quoted) {
            text += c;
            ++i;
            continue;
        }
        // Its number, its type and its style. Quotes stay in the part they
        // stand in and hide its commas and braces; braces inside a part nest.
        const size_t begin = i;
        std::string parts[3];
        size_t part = 0;
        size_t depth = 1;
        bool hidden = false;
        for (++i; i < format_string.size() && depth > 0; ++i) {
            const char ch = format_string[i];
            if (ch == '\'') hidden = !hidden;
            if (!hidden) {
                if (ch == ',' && part < 2) { ++part; continue; }
                // Blanks in front of the type don't count.
                if (ch == ' ' && part == 1 && parts[1].empty()) continue;
                if (ch == '{') ++depth;
                if (ch == '}' && --depth == 0) continue;
            }
            parts[part] += ch;
        }
        if (depth == 1) pattern_stop("Unmatched braces in the pattern.");
        // If a brace inside it has no end either, the rest isn't printed.
        if (depth > 1) break;
        // An argument number is a 32-bit integer, without any blanks.
        const std::string& number = parts[0];
        const char* const number_end = number.data() + number.size();
        const bool plus = number.size() > 1 && number[0] == '+' && number[1] != '-';
        int index = 0;
        const auto parsed = std::from_chars(number.data() + (plus ? 1 : 0), number_end, index);
        if (parsed.ec == std::errc::invalid_argument || parsed.ptr != number_end)
            pattern_stop("can't parse argument number: " + number);
        if (parsed.ec != std::errc{}) {
            _PF_STRING_STOP("format_index_overflow",
                            ("can't parse argument number: " + number).c_str());
        }
        if (index < 0) pattern_stop("negative argument number: " + std::to_string(index));
        // Below this limit a number without its argument stays as text.
        if (index >= 10000) {
            _PF_STRING_STOP("format_index_overflow",
                            (std::to_string(index)
                             + " exceeds the ArgumentIndex implementation limit").c_str());
        }
        const std::string type = _pf_tv_keyword(parts[1]);
        if (type.empty()) {
            parts[2].clear();  // Without a type the style counts for nothing.
        } else if (type != "number" && type != "date" && type != "time" && type != "choice") {
            pattern_stop("unknown format type: " + parts[1]);
        }
        placeholders.push_back({text, format_string.substr(begin, i - begin),
                                static_cast<size_t>(index), type, parts[2]});
        text.clear();
    }
    // Then the arguments take their places, from left to right.
    std::string result;
    for (const auto& placeholder : placeholders) {
        result += placeholder.before;
        if (placeholder.index >= args.size()) {
            result += "{" + std::to_string(placeholder.index) + "}";
            continue;
        }
        const auto& arg = args[placeholder.index];
        const std::string& type = placeholder.type;
        if (arg.kind == _PFTvFormatValue::Kind::Text) {
            if (type == "number")
                argument_stop("Cannot format given Object as a Number");
            if (type == "date" || type == "time")
                argument_stop("Cannot format given Object as a Date");
            result += arg.text;
        } else if (type.empty() || type == "number") {
            result += _pf_tv_number_style(arg.number, placeholder.style);
        } else if (type == "choice") {
            result += placeholder.written;  // Not converted.
        } else {
            result += _pf_tv_time_style(arg.number, type == "date", placeholder.style);
        }
    }
    return result + text;
}
"""

# An array or a matrix written as one text. A plain placeholder writes a float as
# array.join does (``_pf_tv_plain``). The collection helpers are separate so a
# scalar call needs no extra C++.
TV_COLLECTION_TEXT_CPP = r"""
// Pine's element type is independent of the backing store. In particular,
// a requested array of integers can hold doubles or 64-bit integers.
template <class Pine, class Value>
static std::string _pf_tv_item(const Value& value) {
    if constexpr (std::is_same_v<Pine, std::string>) {
        return value;
    } else if constexpr (std::is_same_v<Pine, bool>) {
        return value ? "true" : "false";
    } else if constexpr (std::is_integral_v<Pine>) {
        if (is_na(value)) return "NaN";
        if constexpr (std::is_integral_v<Value>) return std::to_string(value);
        return _pf_tv_pattern(value, "0");
    } else {
        return ::_pf_tv_plain(value);
    }
}

// str.tostring hands each element what it hands a single number.
template <class Pine, class Value, class... Format>
static std::string _pf_tv_item(const Value& value, const std::string& pattern,
                               const Format&... format) {
    if constexpr (std::is_same_v<Pine, std::string> || std::is_same_v<Pine, bool>)
        return _pf_tv_item<Pine>(value);
    else
        return pine_str_tostring_tv(value, pattern, format...);
}

template <class Pine, class Read, class... Format>
static void _pf_tv_row(::_PFText& result, size_t count, Read read, const Format&... format) {
    result += '[';
    for (size_t i = 0; i < count; ++i) {
        if (i) result += ", ";
        result += _pf_tv_item<Pine>(read(i), format...);
    }
    result += ']';
}

// str.format passes no pattern. str.tostring passes even its default pattern.
template <class Pine, class Array, class... Format>
static std::string _pf_tv_array(const Array& values, const Format&... format) {
    // In str.format an empty array of floats or bools still shows one element.
    if constexpr (sizeof...(Format) == 0 && std::is_same_v<Pine, double>)
        if (values.size() == 0) return "[NaN]";
    if constexpr (sizeof...(Format) == 0 && std::is_same_v<Pine, bool>)
        if (values.size() == 0) return "[false]";
    ::_PFText result;
    _pf_tv_row<Pine>(result, values.size(),
        [&](size_t i) -> decltype(auto) { return values[i]; }, format...);
    return result.done();
}

template <class Pine, class Matrix, class... Format>
static std::string _pf_tv_matrix(const Matrix& values, const Format&... format) {
    ::_PFText result;
    for (int row = 0; row < values.rows(); ++row) {
        if (row) result += '\n';
        _pf_tv_row<Pine>(result, values.columns(),
            [&](int column) { return values.get(row, column); }, format...);
    }
    return result.done();
}
"""
