#pragma once

#include <pineforge/bar.hpp>
#include <string>

namespace pineforge {

// Source: engine-main/include/pineforge/timeframe.hpp:133
std::string detect_timeframe(const Bar* bars, int n, int max_samples = 100);

} // namespace pineforge
