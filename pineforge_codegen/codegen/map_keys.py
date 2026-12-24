"""Carry scalar Pine keys through the runtime's string-keyed maps."""

from ..symbols import TypeSpec
from .value_types import ENUM_ELEMENT, VALUE_TYPES


KEY_ARGUMENT = frozenset({"put", "get", "remove", "contains"})


def encoded_key_type(spec: TypeSpec | None) -> str | None:
    if spec is None or spec.kind != "map" or spec.key is None:
        return None
    if spec.key.kind != "primitive":
        # Of the types a script declares, an enum alone can be a key.
        return ENUM_ELEMENT.key
    held = VALUE_TYPES.get("int" if spec.key.name == "int64" else spec.key.name)
    return held.key if held is not None else None


def codec(gen, key_type: str) -> str:
    if gen._map_key_cpp_name is None:
        enum_constants = {f"{gen._safe_name(name)}_{gen._safe_name(member)}"
                          for name, members in gen._enum_defs.items() for member in members}
        gen._map_key_cpp_name = gen._allocate_generated_cpp_name(
            "_PFMapKey", gen._safe_name_occupied | enum_constants,
        )
    return f"::{gen._map_key_cpp_name}<{key_type}>"


# Measured on TradingView with owned scripts (2026-12-03): two puts with na keep only the last value.
# Measured on TradingView with owned scripts (2026-12-03): 0.0 and -0.0 share one entry.
MAP_KEY_CPP = r"""
#include <charconv>
#include <cmath>
#include <iomanip>
#include <limits>
#include <locale>
#include <sstream>
#include <stdexcept>
#include <system_error>

template <typename K>
struct @MAP_KEY@ {
    using Number = std::conditional_t<std::is_same_v<K, bool>, int, K>;

    static std::string encode(K _pf_key) {
        if constexpr (std::is_same_v<K, double>) {
            if (std::isnan(_pf_key)) return "nan";
            if (_pf_key == 0.0) return "0";
            if (std::isinf(_pf_key)) return _pf_key < 0.0 ? "-inf" : "inf";
            std::ostringstream _pf_out;
            _pf_out.imbue(std::locale::classic());
            _pf_out << std::setprecision(std::numeric_limits<double>::max_digits10) << _pf_key;
            if (!_pf_out) throw std::logic_error("Cannot encode map key");
            return _pf_out.str();
        } else {
            char _pf_digits[64];
            const auto _pf_end = std::to_chars(_pf_digits, _pf_digits + sizeof _pf_digits,
                                               static_cast<Number>(_pf_key));
            if (_pf_end.ec != std::errc{}) throw std::logic_error("Cannot encode map key");
            return std::string(_pf_digits, _pf_end.ptr);
        }
    }

    static K decode(const std::string& _pf_text) {
        if constexpr (std::is_same_v<K, double>) {
            if (_pf_text == "nan") return std::numeric_limits<double>::quiet_NaN();
            if (_pf_text == "inf") return std::numeric_limits<double>::infinity();
            if (_pf_text == "-inf") return -std::numeric_limits<double>::infinity();
            std::istringstream _pf_in(_pf_text);
            _pf_in.imbue(std::locale::classic());
            double _pf_value{};
            _pf_in >> std::noskipws >> _pf_value;
            // Some libraries set failbit when a valid decimal gives a subnormal.
            if (!_pf_in.eof() || _pf_in.bad()
                || (_pf_in.fail() && (std::fpclassify(_pf_value) != FP_SUBNORMAL
                                      || encode(_pf_value) != _pf_text)))
                throw std::logic_error("Invalid stored map key");
            return _pf_value;
        } else {
            Number _pf_value{};
            const auto* _pf_end = _pf_text.data() + _pf_text.size();
            const auto _pf_read = std::from_chars(_pf_text.data(), _pf_end, _pf_value);
            if (_pf_read.ec != std::errc{} || _pf_read.ptr != _pf_end)
                throw std::logic_error("Invalid stored map key");
            return static_cast<K>(_pf_value);
        }
    }

    template <typename Stored>
    static std::vector<K> keys(const Stored& _pf_stored) {
        std::vector<K> _pf_keys;
        _pf_keys.reserve(_pf_stored.size());
        for (const auto& _pf_text : _pf_stored) _pf_keys.push_back(decode(_pf_text));
        return _pf_keys;
    }
};
"""
