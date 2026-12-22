"""C++ number formatting emitted for Pine string calls.

The engine's str_tostring(..., "mintick") already performs tick rounding and
keeps trailing zeros, so the generated helper delegates that mode. Its default
str_tostring uses std::to_string, its percent multiplies by 100, and its
volume keeps two decimals; the TradingView tapes refute all three. The engine
str_format only replaces plain {i} and cannot parse MessageFormat styles.
These gaps are handled here in one TU-local formatter shared by str.tostring,
str.format and log.*. No runtime ABI or Python dependency is added.
"""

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

// `message`: the number stands in a pattern of str.format. There a half goes
// to the even digit, by the number's exact value, and an infinity prints as
// U+221E.
static std::string _pf_tv_decimal(double value, int min_fraction,
                                  int max_fraction, bool grouping,
                                  int decimal_shift = 0, bool message = false) {
    if (message) {
        value *= std::pow(10.0, decimal_shift);
        decimal_shift = 0;
        if (std::isinf(value)) return value < 0 ? "-\342\210\236" : "\342\210\236";
    }
    if (!std::isfinite(value)) return "NaN";
    max_fraction = std::max(0, max_fraction);
    min_fraction = std::max(0, std::min(min_fraction, max_fraction));

    // The shortest round-trip spelling gives the decimal point and the
    // digits for half-up rounding at the pattern's last place.
    char buffer[128];
    const auto converted = std::to_chars(buffer, buffer + sizeof buffer, value);
    if (converted.ec != std::errc{})
        _PF_ENGINE_INVARIANT("shortest-decimal conversion failed", std::runtime_error);
    std::string spelling(buffer, converted.ptr);
    const bool negative = !spelling.empty() && spelling[0] == '-';
    if (negative) spelling.erase(0, 1);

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
    int decimal_point = 0;
    bool after_point = false;
    for (char ch : mantissa) {
        if (ch == '.') {
            after_point = true;
        } else {
            digits += ch;
            if (!after_point) ++decimal_point;
        }
    }
    decimal_point += exponent + decimal_shift;
    const size_t leading_zeroes = digits.find_first_not_of('0');
    if (leading_zeroes == std::string::npos) {
        digits = "0";
        decimal_point = 1;
    } else {
        digits.erase(0, leading_zeroes);
        decimal_point -= static_cast<int>(leading_zeroes);
    }

    // The retained digits form an integer in units of 10^-max_fraction.
    std::string units;
    if (digits == "0") {
        units = "0";
    } else {
        int keep = decimal_point + max_fraction;
        // Wide patterns round the exact binary value to nearest at this
        // many significant digits, leaving larger integer parts in full.
        constexpr int significant_digits = 16;
        if (keep > significant_digits && decimal_point < significant_digits) {
            const auto rounded = std::to_chars(
                buffer, buffer + sizeof buffer, value, std::chars_format::scientific,
                significant_digits - 1);
            if (rounded.ec != std::errc{})
                _PF_ENGINE_INVARIANT("scientific conversion failed", std::runtime_error);
            const auto e = std::find(buffer, rounded.ptr, 'e');
            digits.assign(buffer + (negative ? 1 : 0), e);
            digits.erase(1, 1);  // Scientific notation has one digit before the point.
            const char* power = e + 1;
            if (*power == '+') ++power;
            int rounded_exponent = 0;
            std::from_chars(power, rounded.ptr, rounded_exponent);
            keep = 1 + rounded_exponent + decimal_shift + max_fraction;
        }
        if (message && keep < static_cast<int>(digits.size())) {
            std::string fixed(static_cast<size_t>(max_fraction) + 32, '0');
            const auto rounded = std::to_chars(
                fixed.data(), fixed.data() + fixed.size(), std::fabs(value),
                std::chars_format::fixed, max_fraction);
            if (rounded.ec != std::errc{})
                _PF_ENGINE_INVARIANT("fixed conversion failed", std::runtime_error);
            fixed.resize(static_cast<size_t>(rounded.ptr - fixed.data()));
            for (char ch : fixed) if (ch != '.') units += ch;
        } else if (keep < 0) {
            units = "0";
        } else if (keep == 0) {
            units = digits[0] >= '5' ? "1" : "0";
        } else if (keep >= static_cast<int>(digits.size())) {
            units = digits;
            units.append(static_cast<size_t>(keep) - digits.size(), '0');
        } else {
            units = digits.substr(0, static_cast<size_t>(keep));
            if (digits[static_cast<size_t>(keep)] >= '5')
                _pf_tv_increment_digits(units);
        }
    }
    const bool nonzero = units.find_first_not_of('0') != std::string::npos;
    if (!nonzero) units = "0";
    if (units.size() <= static_cast<size_t>(max_fraction))
        units.insert(0, static_cast<size_t>(max_fraction) + 1 - units.size(), '0');
    const size_t integer_size = units.size() - static_cast<size_t>(max_fraction);
    std::string integer = units.substr(0, integer_size);
    std::string fraction = units.substr(integer_size);
    while (fraction.size() > static_cast<size_t>(min_fraction)
           && fraction.back() == '0') fraction.pop_back();
    if (grouping) {
        std::string grouped;
        for (size_t i = 0; i < integer_size; ++i) {
            if (i && (integer_size - i) % 3 == 0) grouped += ',';
            grouped += integer[i];
        }
        integer = grouped;
    }
    return (negative && nonzero ? "-" : "") + integer
        + (fraction.empty() ? "" : "." + fraction);
}

static std::string _pf_tv_pattern(double value, const std::string& pattern,
                                  bool message = false) {
    if (!message && !std::isfinite(value)) return _pf_tv_decimal(value, 0, 0, false);
    const std::string fmt = _pf_tv_trim(pattern);
    const size_t dot = fmt.find('.');
    const std::string integer = fmt.substr(0, dot);
    const std::string fraction = dot == std::string::npos ? "" : fmt.substr(dot + 1);
    const int max_fraction = static_cast<int>(std::count_if(
        fraction.begin(), fraction.end(), [](char c) { return c == '0' || c == '#'; }));
    const int min_fraction = static_cast<int>(std::count(fraction.begin(), fraction.end(), '0'));
    const bool grouping = integer.find(',') != std::string::npos;
    const bool percent = fmt.find('%') != std::string::npos;
    return _pf_tv_decimal(value, min_fraction, max_fraction, grouping,
                          percent ? 2 : 0, message)
        + (percent ? "%" : "");
}

static std::string pine_str_tostring_tv(double value,
                                        const std::string& format_mode = "",
                                        double mintick = 0.0) {
    if (!std::isfinite(value)) return "NaN";
    if (format_mode == "mintick")
        return pine_str_tostring(value, format_mode, mintick);
    if (format_mode == "percent")
        return _pf_tv_pattern(value, "#.##") + "%";
    if (format_mode == "volume") {
        const double magnitude = std::fabs(value);
        int decimal_shift = 0;
        const char* unit = "";
        if (magnitude >= 1.0e12) { decimal_shift = -12; unit = "T"; }
        else if (magnitude >= 1.0e9) { decimal_shift = -9; unit = "B"; }
        else if (magnitude >= 1.0e6) { decimal_shift = -6; unit = "M"; }
        else if (magnitude >= 1.0e3) { decimal_shift = -3; unit = "K"; }
        return _pf_tv_decimal(value, 0, decimal_shift ? 2 : 0, false,
                              decimal_shift) + unit;
    }
    return _pf_tv_pattern(value, format_mode.empty() ? "#.##########" : format_mode);
}

template <class T, std::enable_if_t<std::is_integral_v<T> &&
                                    !std::is_same_v<T, bool>, int> = 0>
static std::string pine_str_tostring_tv(T value,
                                        const std::string& format_mode = "",
                                        double mintick = 0.0) {
    return pine_str_tostring_tv(
        is_na(value) ? na<double>() : static_cast<double>(value),
        format_mode, mintick);
}

static std::string _pf_tv_number_style(double value, const std::string& style) {
    if (std::isnan(value)) return "NaN";
    const std::string fmt = _pf_tv_keyword(style);
    if (fmt.empty()) return _pf_tv_pattern(value, "#,###.###", true);
    if (fmt == "integer") return _pf_tv_pattern(value, "#,###", true);
    if (fmt == "percent") return _pf_tv_decimal(value, 0, 0, true, 2, true) + "%";
    // The dollar sign, and the blanks in front of a pattern, stand between the
    // minus sign and the digits.
    const bool currency = fmt == "currency";
    const std::string front = currency ? "$" : style.substr(0, style.find_first_not_of(" \t"));
    const std::string digits = currency ? _pf_tv_decimal(value, 2, 2, true, 0, true)
                                        : _pf_tv_pattern(value, style, true);
    return digits[0] == '-' ? "-" + front + digits.substr(1) : front + digits;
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
    if (form.empty() || form == "medium") pattern = date ? "MMM d, yyyy" : "h:mm:ss a";
    else if (form == "short") pattern = date ? "M/d/yy" : "h:mm a";
    else if (form == "long") pattern = date ? "MMMM d, yyyy" : "h:mm:ss a z";
    else if (form == "full") pattern = date ? "EEEE, MMMM d, yyyy" : "h:mm:ss a zzzz";
    // By this name the zone is called UTC, by the name "UTC" it is called GMT.
    return pine_str_format_time(static_cast<long long>(value), pattern, "Etc/UTC");
}

static std::string pine_str_format_tv(
    const std::string& format_string,
    const std::vector<_PFTvFormatValue>& args) {
    // Why the run stops: the pattern can't be read, or an argument isn't of
    // the type its placeholder asks for.
    const auto pattern_stop = [](const std::string& words) {
        _PF_STRING_STOP("format_index_overflow", words.c_str());
    };
    const auto argument_stop = [](const std::string& words) {
        _PF_STRING_STOP("format_index_overflow", words.c_str());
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
