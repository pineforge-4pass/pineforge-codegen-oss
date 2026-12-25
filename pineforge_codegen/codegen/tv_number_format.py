"""C++ number formatting emitted for Pine string calls.

A generated program holds one formatter that str.tostring, str.format, log.* and
array.join share. The rules, with the tests that pin them, stand in item 3 of
docs/reference/known-codegen-quirks.md. Only format.mintick, dates and times go to
the engine: its str_tostring(..., "mintick") rounds to the tick and keeps trailing
zeros. The engine's own str_tostring and str_format_values follow the same rules for
programs written in C++.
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
            } else if (c == ';') {
                break;
            } else {
                if (whole + places > 0 && pattern.compare(at, 2, "E0") == 0)
                    while (pattern[++at] == '0') ++power;
                // The places behind this text go on counting: all of the text stands at the end.
                back += text(pattern, at, "#0,.;", factor);
                --at;
            }
        }
        // Without any 0 the place in front of the point is written all the same, or
        // else the first one behind it.
        if (point && zeros + required == 0) {
            zeros = std::min(whole, 1);
            required = std::min(places, 1 - zeros);
        }
        below_front = "-" + front;
        below_back = back;
        if (at + 1 >= pattern.size()) return;
        double ignored = 1.0;
        const std::string other_front = text(pattern, ++at, "#0,.", ignored);
        std::string other_back;
        while (at < pattern.size()) {
            at = std::min(pattern.find_first_not_of("#0,.E", at), pattern.size());
            other_back += text(pattern, at, "#0,.", ignored);
        }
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

// Java's words for a pattern that its DecimalFormat refuses, empty for any other. Of the places in
// front of the point those that may stay empty (#) come first, of those behind it last. The half
// behind a ; is only asked for its two texts.
static std::string _pf_tv_pattern_fault(const std::string& pattern) {
    const std::string name = " pattern \"" + pattern + "\"";
    size_t at = 0;
    for (int half = 0; half < 2; ++half) {
        int empty = 0, fixed = 0, behind = 0;  // The # in front of the first 0, the 0, the # after it.
        int point = -1, group = -1, factors = 0;
        bool quoted = false, placed = false, power = false;
        for (; at < pattern.size(); ++at) {
            const char c = pattern[at];
            if (c == '\'') {
                if (pattern[at + 1] == c) ++at;  // Two quotes are one.
                else quoted = !quoted;
            } else if (quoted) {
                continue;
            } else if (c == ';') {
                if (half == 1 || !placed) return "Unquoted special character ';' in" + name;
                break;
            } else if (c == '%' || pattern.compare(at, 3, "\342\200\260") == 0) {
                if (++factors > 1) return "Too many percent/per mille characters in" + name;
            } else if (c == '#' || c == '0' || c == ',' || c == '.') {
                placed = true;
                for (; half == 0 && at < pattern.size(); ++at) {
                    const char place = pattern[at];
                    if (place == '.') {
                        if (point >= 0) return "Multiple decimal separators in" + name;
                        point = empty + fixed + behind;
                    } else if (place == ',') {
                        group = 0;
                    } else if (place == '#' || place == '0') {
                        if (place == '0' && behind > 0) return "Unexpected '0' in" + name;
                        ++(place == '0' ? fixed : fixed > 0 ? behind : empty);
                        if (group >= 0 && point < 0) ++group;
                    } else {
                        break;
                    }
                }
                if (half == 1) at = std::min(pattern.find_first_not_of("#0,.E", at), pattern.size());
                if (pattern[at] == 'E') {
                    if (power) return "Multiple exponential symbols in" + name;
                    power = true;
                    const size_t sign = at;
                    while (pattern[++at] == '0') {}
                    if (empty + fixed < 1 || at == sign + 1) return "Malformed exponential" + name;
                }
                --at;
            }
        }
        if (fixed == 0 && empty > 0 && point >= 0) {
            // One place is written all the same: the last in front of the point or the first behind it.
            const int front = std::max(point, 1);
            behind = empty - front;
            empty = front - 1;
            fixed = 1;
        }
        if (quoted || group == 0
            || (point < 0 ? behind > 0 : point < empty || point > empty + fixed))
            return "Malformed" + name;
        if (++at >= pattern.size()) break;
    }
    return "";
}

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
    if (!_pf_tv_pattern_fault(format_mode).empty()) {
        _PF_STRING_STOP("format_pattern_invalid",
                        ("Incorrect `format` used in `str.tostring()`: \"" + format_mode + "\".").c_str());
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

// The number in front of a text of a choice, as Java's Double.parseDouble reads it.
static bool _pf_tv_limit(std::string text, double& limit) {
    if (text == "\342\210\236" || text == "-\342\210\236")
        text.replace(text.size() - 3, 3, "Infinity");
    const auto blank = [](char c) { return static_cast<unsigned char>(c) <= ' '; };
    while (!text.empty() && blank(text.back())) text.pop_back();
    while (!text.empty() && blank(text.front())) text.erase(0, 1);
    const std::string name = text.substr(text.find_first_of("+-") == 0 ? 1 : 0);
    if (name != "NaN" && name != "Infinity") {
        if (!name.empty() && std::string("fFdD").find(name.back()) != std::string::npos)
            text.pop_back();
        if (text.find_first_not_of("0123456789.eE+-") != std::string::npos) return false;
    }
    char* end = nullptr;
    limit = std::strtod(text.c_str(), &end);
    return end != text.c_str() && *end == '\0';
}

// The texts of a choice, each with the least number that takes it, read as Java's
// ChoiceFormat reads `0#none|1#one|1<{0} of them`. False: it can't be read.
static bool _pf_tv_choices(const std::string& pattern,
                           std::vector<std::pair<double, std::string>>& choices) {
    double least = 0.0, before = na<double>();
    std::string limit, text;
    bool in_text = false, quoted = false;
    for (size_t i = 0; i < pattern.size(); ++i) {
        const char c = pattern[i];
        // The sign for less or equal means the same as #.
        const bool or_equal = pattern.compare(i, 3, "\342\211\244") == 0;
        if (c == '\'' && pattern.compare(i, 2, "''") != 0) {
            quoted = !quoted;
        } else if (!quoted && c == '|') {
            choices.emplace_back(least, text);
            before = least;
            text.clear();
            in_text = false;
        } else if (!quoted && (c == '#' || c == '<' || or_equal)) {
            // A sign inside a text has no number in front of it, so it needs quotes.
            if (!_pf_tv_limit(limit, least)) return false;
            if (c == '<' && std::isfinite(least)) least = std::nextafter(least, HUGE_VAL);
            if (least <= before) return false;
            limit.clear();
            in_text = true;
            if (or_equal) i += 2;
        } else {
            (in_text ? text : limit) += c;
            if (c == '\'') ++i;  // Two of them are one.
        }
    }
    if (in_text) choices.emplace_back(least, text);
    return true;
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
        std::string before;  // The text in front of it.
        size_t index;
        std::string type;
        std::string style;
        std::vector<std::pair<double, std::string>> choices;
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
        } else if (type == "number") {
            const std::string fault = _pf_tv_pattern_fault(parts[2]);
            if (!fault.empty()) pattern_stop(fault);
        } else if (type != "date" && type != "time" && type != "choice") {
            pattern_stop("unknown format type: " + parts[1]);
        }
        std::vector<std::pair<double, std::string>> choices;
        if (type == "choice" && !_pf_tv_choices(parts[2], choices))
            pattern_stop("Choice Pattern incorrect: " + parts[2]);
        placeholders.push_back({text, static_cast<size_t>(index), type, parts[2], choices});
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
            if (type == "number" || type == "choice")
                argument_stop("Cannot format given Object as a Number");
            if (type == "date" || type == "time")
                argument_stop("Cannot format given Object as a Date");
            result += arg.text;
        } else if (type.empty() || type == "number") {
            result += _pf_tv_number_style(arg.number, placeholder.style);
        } else if (type == "choice") {
            if (placeholder.choices.empty()) pattern_stop("Index 0 out of bounds for length 0");
            // The last text whose number the argument reaches. The first one is also for an
            // argument below all of them and for a missing one.
            std::string picked = placeholder.choices.front().second;
            for (const auto& [least, words] : placeholder.choices) {
                if (!(arg.number >= least)) break;
                picked = words;
            }
            // With a brace in it, it is a pattern of its own for the same arguments.
            result += picked.find('{') == std::string::npos
                ? picked : pine_str_format_tv(picked, args);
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
// `const int`: whole numbers in an array that the converter types as floats.
template <class Pine, class Value>
static std::string _pf_tv_item(const Value& value) {
    if constexpr (std::is_same_v<Pine, std::string>) {
        return value;
    } else if constexpr (std::is_same_v<Pine, bool>) {
        return value ? "true" : "false";
    } else if constexpr (std::is_integral_v<Pine>) {
        if (is_na(value)) return "NaN";
        if constexpr (std::is_integral_v<Value>) return std::to_string(value);
        if (std::is_const_v<Pine> && std::isinf(value)) return ::_pf_tv_plain(value);
        // A fraction is cut off, and nothing is left of the sign of -0.3.
        return _pf_tv_pattern(std::trunc(value) + 0.0, "0");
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

# The same for the past of an array, in a script in which an array can be na.
TV_MISSING_ARRAY_TEXT_CPP = r"""
// Where a past array isn't there yet, its text is the one of any value that is na.
template <typename T>
class _PFArrayHistoryValue;
template <class Pine, typename T, class... Format>
static std::string _pf_tv_array(const _PFArrayHistoryValue<T>& values, const Format&... format) {
    return values.is_na() ? std::string("NaN") : _pf_tv_array<Pine>(values.get(), format...);
}
"""
