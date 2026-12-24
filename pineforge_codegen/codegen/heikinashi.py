"""The C++ that tells a Heikin-Ashi id from a plain one, and that forms the
candles of a ``request.security_lower_tf``.

A request whose id is ``useHA ? ticker.heikinashi(id) : id`` stands twice in
the program: once on the chart's own candles and once on its Heikin-Ashi
candles. The id carries a mark, and the read takes the request the id names.

For ``request.security`` the engine forms the candles. Its registration of a
lower timeframe hands over plain bars only, so the program forms them there.
"""

# The ids of a script that has such a request. The mark stands in front of the
# symbol, as ``ticker.new`` writes its id, so no symbol can be read as one. An id
# with data settings of its own stands in the mark with them, as an object.
HEIKINASHI_ID_CPP = r"""
static constexpr char _pf_heikinashi_mark[] = "={\"type\":\"heikinashi\",\"symbol\":";

static inline bool _pf_is_heikinashi(const std::string& _pf_id) {
    return _pf_id.compare(0, sizeof(_pf_heikinashi_mark) - 1, _pf_heikinashi_mark) == 0;
}

static inline std::string _pf_plain_id(const std::string& _pf_id) {
    if (!_pf_is_heikinashi(_pf_id)) return _pf_id;
    const std::size_t _pf_start = sizeof(_pf_heikinashi_mark) - 1;
    if (_pf_id[_pf_start] != '{') return ::pineforge::source::ticker_id_symbol(_pf_id);
    return "=" + _pf_id.substr(_pf_start, _pf_id.size() - _pf_start - 1);
}

static inline std::string _pf_heikinashi_id(const std::string& _pf_id) {
    const std::string _pf_plain = _pf_plain_id(_pf_id);
    return _pf_heikinashi_mark + (_pf_plain.compare(0, 2, "={") == 0
        ? _pf_plain.substr(1) : ::pineforge::checked_settings::quote(_pf_plain)) + "}";
}

static inline std::string _pf_inherit_id(const std::string& _pf_donor, const std::string& _pf_id) {
    return _pf_is_heikinashi(_pf_donor) ? _pf_heikinashi_id(_pf_id) : _pf_plain_id(_pf_id);
}
""".strip()

# TradingView's formula: the close is the mean of the bar's four prices, the
# open the middle of the last candle's body.
HEIKINASHI_BAR_CPP = r"""
static inline Bar _pf_heikinashi_bar(Bar _pf_bar, double& _pf_last_open, double& _pf_last_close) {
    const double _pf_close = (_pf_bar.open + _pf_bar.high + _pf_bar.low + _pf_bar.close) / 4.0;
    const double _pf_open = is_na(_pf_last_open) ? (_pf_bar.open + _pf_bar.close) / 2.0
                                                 : (_pf_last_open + _pf_last_close) / 2.0;
    _pf_bar.open = _pf_open;
    _pf_bar.high = std::max({_pf_bar.high, _pf_open, _pf_close});
    _pf_bar.low = std::min({_pf_bar.low, _pf_open, _pf_close});
    _pf_bar.close = _pf_close;
    _pf_last_open = _pf_open;
    _pf_last_close = _pf_close;
    return _pf_bar;
}
""".strip()

# The function that each ``ticker.*`` call asks for its id. The two that read or
# write the mark are asked in a script whose ids carry it.
TICKER_ID_CALLS = {"standard": "::pineforge::source::ticker_id_symbol"}
MARKED_TICKER_ID_CALLS = {**TICKER_ID_CALLS, "heikinashi": "_pf_heikinashi_id",
                          "inherit": "_pf_inherit_id"}


def program_forms_candles(item: dict) -> bool:
    """Whether the program, not the engine, forms a request's candles."""
    return bool(item.get("is_lower_tf_array") and item.get("heikinashi")
                and not item.get("dead"))
