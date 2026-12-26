"""The C++ of Heikin-Ashi: the text of an id, and the candles of a
``request.security_lower_tf``.

``ticker.heikinashi`` gives the text that TradingView gives, so it is not the
symbol's own. Every reader of an id takes the symbol back out of it.

A request whose id is ``useHA ? ticker.heikinashi(id) : id`` stands twice in
the program: once on the chart's own candles and once on its Heikin-Ashi
candles. The read takes the request the id names.

For ``request.security`` the engine forms the candles. Its registration of a
lower timeframe hands over plain bars only, so the program forms them there.
"""

# The ids of a script that calls ``ticker.heikinashi``. The type's name ends in
# the version of TradingView's studies of December 2026. An id with data settings
# of its own stands inside with them, as an object.
HEIKINASHI_ID_CPP = r"""
static constexpr char _pf_heikinashi_head[] = "={\"inputs\":{},\"symbol\":";
static constexpr char _pf_heikinashi_tail[] = ",\"type\":\"BarSetHeikenAshi@tv-basicstudies-60!\"}";

static inline bool _pf_is_heikinashi(const std::string& _pf_id) {
    const std::size_t _pf_head = sizeof(_pf_heikinashi_head) - 1;
    const std::size_t _pf_tail = sizeof(_pf_heikinashi_tail) - 1;
    return _pf_id.size() > _pf_head + _pf_tail
        && _pf_id.compare(0, _pf_head, _pf_heikinashi_head) == 0
        && _pf_id.compare(_pf_id.size() - _pf_tail, _pf_tail, _pf_heikinashi_tail) == 0;
}

static inline std::string _pf_plain_id(const std::string& _pf_id) {
    if (!_pf_is_heikinashi(_pf_id)) return _pf_id;
    const std::size_t _pf_head = sizeof(_pf_heikinashi_head) - 1;
    const std::string _pf_symbol = _pf_id.substr(
        _pf_head, _pf_id.size() - _pf_head - (sizeof(_pf_heikinashi_tail) - 1));
    if (_pf_symbol[0] == '{') return "=" + _pf_symbol;
    return ::pineforge::source::ticker_id_symbol("={\"symbol\":" + _pf_symbol + "}");
}

static inline std::string _pf_heikinashi_id(const std::string& _pf_id) {
    const std::string _pf_plain = _pf_plain_id(_pf_id);
    return _pf_heikinashi_head + (_pf_plain.compare(0, 2, "={") == 0
        ? _pf_plain.substr(1) : ::pineforge::checked_settings::quote(_pf_plain))
        + _pf_heikinashi_tail;
}

static inline std::string _pf_inherit_id(const std::string& _pf_donor, const std::string& _pf_id) {
    return _pf_is_heikinashi(_pf_donor) ? _pf_heikinashi_id(_pf_id) : _pf_plain_id(_pf_id);
}

static inline std::string _pf_standard_id(const std::string& _pf_id) {
    return ::pineforge::source::ticker_id_symbol(_pf_plain_id(_pf_id));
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

# The function that each ``ticker.*`` call asks for its id. A script that calls
# ``ticker.heikinashi`` asks the ones that read or write its text.
TICKER_ID_CALLS = {"standard": "::pineforge::source::ticker_id_symbol"}
HEIKINASHI_TICKER_ID_CALLS = {"standard": "_pf_standard_id",
                              "heikinashi": "_pf_heikinashi_id",
                              "inherit": "_pf_inherit_id"}


def program_forms_candles(item: dict) -> bool:
    """Whether the program, not the engine, forms a request's candles."""
    return bool(item.get("is_lower_tf_array") and item.get("heikinashi")
                and not item.get("dead"))
