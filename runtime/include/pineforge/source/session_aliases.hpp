#pragma once

#include <pineforge/session_time.hpp>

namespace pineforge {

// Source: engine-main/include/pineforge/session_time.hpp:76
#define PF_PINE_TIME_HAS_SYMINFO_TZ 1
// Source: engine-main/include/pineforge/session_time.hpp:124
#define PF_PINE_TIME_HAS_SESSION_DAY 1

// Source: engine-main/include/pineforge/session_time.hpp:262-332
inline int64_t pine_time(int64_t bar_ms, const std::string& tf,
                         const std::string& session, const std::string& tz,
                         const std::string& chart_tf,
                         const std::string& syminfo_tz = std::string()) {
    return timeframe_time(bar_ms, tf, session, tz, chart_tf, syminfo_tz);
}

inline int64_t pine_time(int64_t bar_ms, const std::string& tf,
                         const std::string& session, const std::string& tz,
                         const std::string& chart_tf, const std::string& sym_tz,
                         const std::string& sym_session) {
    return timeframe_time(bar_ms, tf, session, tz, chart_tf, sym_tz, sym_session);
}

inline int64_t pine_time_close(int64_t bar_ms, const std::string& tf,
                               const std::string& session, const std::string& tz,
                               const std::string& chart_tf,
                               const std::string& syminfo_tz = std::string()) {
    return timeframe_time_close(bar_ms, tf, session, tz, chart_tf, syminfo_tz);
}

inline int64_t pine_time_close(int64_t bar_ms, const std::string& tf,
                               const std::string& session, const std::string& tz,
                               const std::string& chart_tf, const std::string& sym_tz,
                               const std::string& sym_session) {
    return timeframe_time_close(bar_ms, tf, session, tz, chart_tf, sym_tz, sym_session);
}

inline int pine_hour(int64_t bar_ms, const std::string& tz) { return local_hour(bar_ms, tz); }
inline int pine_minute(int64_t bar_ms, const std::string& tz) { return local_minute(bar_ms, tz); }
inline int pine_second(int64_t bar_ms, const std::string& tz) { return local_second(bar_ms, tz); }
inline int pine_dayofmonth(int64_t bar_ms, const std::string& tz) { return local_dayofmonth(bar_ms, tz); }
inline int pine_dayofweek(int64_t bar_ms, const std::string& tz) { return local_dayofweek(bar_ms, tz); }
inline int pine_month(int64_t bar_ms, const std::string& tz) { return local_month(bar_ms, tz); }
inline int pine_year(int64_t bar_ms, const std::string& tz) { return local_year(bar_ms, tz); }
inline int pine_weekofyear(int64_t bar_ms, const std::string& tz) { return local_weekofyear(bar_ms, tz); }

inline int64_t pine_time_tradingday(int64_t bar_ms, const std::string& session,
                                    const std::string& tz) {
    return session_trading_day_open_ms(bar_ms, session, tz);
}

inline bool pine_session_ismarket(const std::string& session, const std::string& tz,
                                  int64_t bar_ms) {
    return session_in_market(session, tz, bar_ms);
}

inline bool pine_session_ispremarket(const std::string& session, const std::string& tz,
                                     int64_t bar_ms) {
    return session_in_premarket(session, tz, bar_ms);
}

inline bool pine_session_ispostmarket(const std::string& session, const std::string& tz,
                                      int64_t bar_ms) {
    return session_in_postmarket(session, tz, bar_ms);
}

inline bool pine_session_ismarket(const std::string& session, const std::string& tz,
                                  int64_t bar_ms, const std::string& chart_tf) {
    return session_in_market(session, tz, bar_ms, chart_tf);
}

inline bool pine_session_ispremarket(const std::string& session, const std::string& tz,
                                     int64_t bar_ms, const std::string& chart_tf) {
    return session_in_premarket(session, tz, bar_ms, chart_tf);
}

inline bool pine_session_ispostmarket(const std::string& session, const std::string& tz,
                                      int64_t bar_ms, const std::string& chart_tf) {
    return session_in_postmarket(session, tz, bar_ms, chart_tf);
}

} // namespace pineforge
