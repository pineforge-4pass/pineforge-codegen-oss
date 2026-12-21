#pragma once

// Member fragment for the protected section of PineStrategyHost.
// Source: engine-main/include/pineforge/engine.hpp:956-957
    int64_t last_bar_time_ = 0;
    int last_bar_index_ = 0;
// Source: engine-main/include/pineforge/engine.hpp:1612
    bool barstate_islast_ = false;

// Source: engine-main/include/pineforge/engine.hpp:1873-1875
    virtual void prepare_script_run(const Bar*, int, bool) {}

    virtual void configure_security_evaluators() {}

// Source: engine-main/include/pineforge/engine.hpp:1903-1905
    virtual void snapshot_script_state() {}
    virtual void restore_script_state() {}
    virtual void commit_script_state() {}
