#include <pineforge/source/timeframe_detection.hpp>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <vector>

namespace pineforge {

// Source: engine-main/src/timeframe.cpp:26-77
std::string detect_timeframe(const Bar* bars, int n, int max_samples) {
    if (n < 2) return "1";

    int count = std::min(n - 1, max_samples);
    std::vector<uint64_t> deltas;
    deltas.reserve(count);

    for (int i = 0; i < count; ++i) {
        const int64_t earlier = bars[i].timestamp;
        const int64_t later = bars[i + 1].timestamp;
        if (later <= earlier) continue;
        // Unsigned subtraction gives the exact positive gap even across zero.
        deltas.push_back(static_cast<uint64_t>(later) - static_cast<uint64_t>(earlier));
    }

    if (deltas.empty()) return "1";

    // The upper median in whole seconds fits in int64_t even for the widest gap.
    std::sort(deltas.begin(), deltas.end());
    const int64_t secs = static_cast<int64_t>(deltas[deltas.size() / 2] / 1000);

    // Map to nearest standard TF (TradingView format)
    // Standard TFs in seconds: 1m=60, 3m=180, 5m=300, 15m=900, 30m=1800,
    //   1h=3600, 2h=7200, 4h=14400, 1D=86400, 1W=604800
    struct TFEntry { int64_t seconds; const char* label; };
    static const TFEntry standard_tfs[] = {
        {60,     "1"},
        {180,    "3"},
        {300,    "5"},
        {900,    "15"},
        {1800,   "30"},
        {3600,   "60"},
        {7200,   "120"},
        {14400,  "240"},
        {86400,  "D"},
        {604800, "W"},
    };

    // Find the closest standard TF
    int64_t best_diff = std::abs(secs - standard_tfs[0].seconds);
    const char* best_label = standard_tfs[0].label;

    for (const auto& tf : standard_tfs) {
        int64_t diff = std::abs(secs - tf.seconds);
        if (diff < best_diff) {
            best_diff = diff;
            best_label = tf.label;
        }
    }

    return std::string(best_label);
}

} // namespace pineforge
