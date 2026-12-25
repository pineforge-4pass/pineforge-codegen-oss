#include <pineforge/source/pine_strategy_host.hpp>
#include <pineforge/ta.hpp>
#include <pineforge/source/pine_ta_length.hpp>
#ifndef PINEFORGE_HAS_PINE_FIXED_LENGTH
#error "generated code requires the paired pineforge-engine fixed-length adapters (PINEFORGE_HAS_PINE_FIXED_LENGTH)"
#endif
#include <pineforge/math.hpp>
#include <pineforge/series.hpp>
#include <pineforge/na.hpp>
#include <cstdint>
#include <cmath>
#include <algorithm>
#include <cstdlib>
#include <numeric>
#include <string>
#include <vector>
#include <tuple>
#include <optional>
#include <type_traits>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <unordered_map>
#include <pineforge/color.hpp>
#include <pineforge/log.hpp>
#include <pineforge/str_utils.hpp>
#include <pineforge/session_time.hpp>
#include <pineforge/matrix.hpp>
#ifndef PINEFORGE_HAS_NATIVE_LOWERING_V1
#error "generated code requires pineforge-engine native lowering v1 (PINEFORGE_HAS_NATIVE_LOWERING_V1)"
#endif

using namespace pineforge;

// --- syminfo derivation helpers (PineForge G2) ---
// The parts of a ticker ID, as the engine reads it (pine_ticker_id.hpp).
static inline std::string _pf_derive_prefix(const std::string& tickerid) {
    return ::pineforge::source::ticker_id_prefix(tickerid);
}

static inline std::string _pf_derive_ticker(const std::string& tickerid) {
    return ::pineforge::source::ticker_id_ticker(tickerid);
}

// A symbol that is no text, such as a bare na, has neither.
template <typename _PFSymbol>
static inline std::string _pf_derive_prefix(const _PFSymbol&) { return std::string(); }

template <typename _PFSymbol>
static inline std::string _pf_derive_ticker(const _PFSymbol&) { return std::string(); }
// --- end syminfo derivation helpers ---

template <typename _PFValue>
struct _PFCheckpointTraits {
    using snapshot_type = _PFValue;
    static snapshot_type take(const _PFValue& value) { return value; }
    static void restore(_PFValue& value, const snapshot_type& snapshot) {
        value = snapshot;
    }
};

template <>
struct _PFCheckpointTraits<PineMatrix> {
    using matrix_type = PineMatrix;
    using snapshot_type = std::optional<typename matrix_type::Snapshot>;
    static snapshot_type take(const matrix_type& value) {
        if (value.is_na()) return std::nullopt;
        return value.snapshot();
    }
    static void restore(matrix_type& value, const snapshot_type& snapshot) {
        if (!snapshot) {
            value = matrix_type{};
            return;
        }
        value.restore(*snapshot);
    }
};

template <typename _PFElement, typename _PFAllocator>
struct _PFCheckpointTraits<std::vector<_PFElement, _PFAllocator>> {
    using element_traits = _PFCheckpointTraits<_PFElement>;
    using element_snapshot = typename element_traits::snapshot_type;
    using snapshot_type = std::vector<element_snapshot>;
    static snapshot_type take(
            const std::vector<_PFElement, _PFAllocator>& value) {
        snapshot_type snapshot;
        snapshot.reserve(value.size());
        for (std::size_t index = 0; index < value.size(); ++index) {
            const _PFElement element = value[index];
            snapshot.push_back(element_traits::take(element));
        }
        return snapshot;
    }
    static void restore(
            std::vector<_PFElement, _PFAllocator>& value,
            const snapshot_type& snapshot) {
        value.clear();
        value.reserve(snapshot.size());
        for (const auto& element_snapshot_value : snapshot) {
            _PFElement element{};
            element_traits::restore(element, element_snapshot_value);
            value.push_back(element);
        }
    }
};

class GeneratedStrategy : public pineforge::source::PineStrategyHost {
public:
    pineforge::source::PineFixedSma _ta_sma_1;
    pineforge::source::PineFixedSma _ta_sma_2;
    pineforge::source::PineFixedSma _ta_sma_3;
    pineforge::source::PineFixedSma _ta_sma_4;
    ta::Crossover _ta_crossover_5;
    ta::Crossunder _ta_crossunder_6;
    bool _use_precalc = false;
    PineMatrix quad;
    int avgBars = 0;
    double barBody = 0.0;
    double barSpan = 0.0;
    double bodySquare = 0.0;
    double crossPart = 0.0;
    double spanSquare = 0.0;
    bool allThere = false;
    double largest = 0.0;
    double largestMean = 0.0;
    bool _var_initialized = false;
    bool _ta_initialized_ = false;
    bool _inputs_initialized_ = false;

    struct _PFScriptState {
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_1)>::snapshot_type _pf_value_0;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_2)>::snapshot_type _pf_value_1;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_3)>::snapshot_type _pf_value_2;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_4)>::snapshot_type _pf_value_3;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossover_5)>::snapshot_type _pf_value_4;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossunder_6)>::snapshot_type _pf_value_5;
        _PFCheckpointTraits<decltype(GeneratedStrategy::quad)>::snapshot_type _pf_value_6;
        _PFCheckpointTraits<decltype(GeneratedStrategy::avgBars)>::snapshot_type _pf_value_7;
        _PFCheckpointTraits<decltype(GeneratedStrategy::barBody)>::snapshot_type _pf_value_8;
        _PFCheckpointTraits<decltype(GeneratedStrategy::barSpan)>::snapshot_type _pf_value_9;
        _PFCheckpointTraits<decltype(GeneratedStrategy::bodySquare)>::snapshot_type _pf_value_10;
        _PFCheckpointTraits<decltype(GeneratedStrategy::crossPart)>::snapshot_type _pf_value_11;
        _PFCheckpointTraits<decltype(GeneratedStrategy::spanSquare)>::snapshot_type _pf_value_12;
        _PFCheckpointTraits<decltype(GeneratedStrategy::allThere)>::snapshot_type _pf_value_13;
        _PFCheckpointTraits<decltype(GeneratedStrategy::largest)>::snapshot_type _pf_value_14;
        _PFCheckpointTraits<decltype(GeneratedStrategy::largestMean)>::snapshot_type _pf_value_15;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_var_initialized)>::snapshot_type _pf_value_16;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_initialized_)>::snapshot_type _pf_value_17;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_inputs_initialized_)>::snapshot_type _pf_value_18;
    };
    static_assert(std::is_copy_constructible_v<_PFScriptState>, "generated Pine state must be deep-copy constructible");
    static_assert(std::is_copy_assignable_v<_PFScriptState>, "generated Pine state must be deep-copy assignable");
    std::optional<_PFScriptState> _pf_script_state_checkpoint_;

    void snapshot_script_state() override {
        _pf_script_state_checkpoint_.emplace(_PFScriptState{
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_1)>::take(_ta_sma_1),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_2)>::take(_ta_sma_2),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_3)>::take(_ta_sma_3),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_4)>::take(_ta_sma_4),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossover_5)>::take(_ta_crossover_5),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossunder_6)>::take(_ta_crossunder_6),
            _PFCheckpointTraits<decltype(GeneratedStrategy::quad)>::take(quad),
            _PFCheckpointTraits<decltype(GeneratedStrategy::avgBars)>::take(avgBars),
            _PFCheckpointTraits<decltype(GeneratedStrategy::barBody)>::take(barBody),
            _PFCheckpointTraits<decltype(GeneratedStrategy::barSpan)>::take(barSpan),
            _PFCheckpointTraits<decltype(GeneratedStrategy::bodySquare)>::take(bodySquare),
            _PFCheckpointTraits<decltype(GeneratedStrategy::crossPart)>::take(crossPart),
            _PFCheckpointTraits<decltype(GeneratedStrategy::spanSquare)>::take(spanSquare),
            _PFCheckpointTraits<decltype(GeneratedStrategy::allThere)>::take(allThere),
            _PFCheckpointTraits<decltype(GeneratedStrategy::largest)>::take(largest),
            _PFCheckpointTraits<decltype(GeneratedStrategy::largestMean)>::take(largestMean),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_var_initialized)>::take(_var_initialized),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_initialized_)>::take(_ta_initialized_),
            _PFCheckpointTraits<decltype(GeneratedStrategy::_inputs_initialized_)>::take(_inputs_initialized_),
        });
    }

    void restore_script_state() override {
        if (!_pf_script_state_checkpoint_) return;
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_1)>::restore(this->_ta_sma_1, _pf_script_state_checkpoint_->_pf_value_0);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_2)>::restore(this->_ta_sma_2, _pf_script_state_checkpoint_->_pf_value_1);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_3)>::restore(this->_ta_sma_3, _pf_script_state_checkpoint_->_pf_value_2);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_sma_4)>::restore(this->_ta_sma_4, _pf_script_state_checkpoint_->_pf_value_3);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossover_5)>::restore(this->_ta_crossover_5, _pf_script_state_checkpoint_->_pf_value_4);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_crossunder_6)>::restore(this->_ta_crossunder_6, _pf_script_state_checkpoint_->_pf_value_5);
        _PFCheckpointTraits<decltype(GeneratedStrategy::quad)>::restore(this->quad, _pf_script_state_checkpoint_->_pf_value_6);
        _PFCheckpointTraits<decltype(GeneratedStrategy::avgBars)>::restore(this->avgBars, _pf_script_state_checkpoint_->_pf_value_7);
        _PFCheckpointTraits<decltype(GeneratedStrategy::barBody)>::restore(this->barBody, _pf_script_state_checkpoint_->_pf_value_8);
        _PFCheckpointTraits<decltype(GeneratedStrategy::barSpan)>::restore(this->barSpan, _pf_script_state_checkpoint_->_pf_value_9);
        _PFCheckpointTraits<decltype(GeneratedStrategy::bodySquare)>::restore(this->bodySquare, _pf_script_state_checkpoint_->_pf_value_10);
        _PFCheckpointTraits<decltype(GeneratedStrategy::crossPart)>::restore(this->crossPart, _pf_script_state_checkpoint_->_pf_value_11);
        _PFCheckpointTraits<decltype(GeneratedStrategy::spanSquare)>::restore(this->spanSquare, _pf_script_state_checkpoint_->_pf_value_12);
        _PFCheckpointTraits<decltype(GeneratedStrategy::allThere)>::restore(this->allThere, _pf_script_state_checkpoint_->_pf_value_13);
        _PFCheckpointTraits<decltype(GeneratedStrategy::largest)>::restore(this->largest, _pf_script_state_checkpoint_->_pf_value_14);
        _PFCheckpointTraits<decltype(GeneratedStrategy::largestMean)>::restore(this->largestMean, _pf_script_state_checkpoint_->_pf_value_15);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_var_initialized)>::restore(this->_var_initialized, _pf_script_state_checkpoint_->_pf_value_16);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_ta_initialized_)>::restore(this->_ta_initialized_, _pf_script_state_checkpoint_->_pf_value_17);
        _PFCheckpointTraits<decltype(GeneratedStrategy::_inputs_initialized_)>::restore(this->_inputs_initialized_, _pf_script_state_checkpoint_->_pf_value_18);
    }

    void commit_script_state() override {
        snapshot_script_state();
    }

    explicit GeneratedStrategy() : _ta_sma_1(9), _ta_sma_2(9), _ta_sma_3(9), _ta_sma_4(9) {
#if defined(PINEFORGE_HAS_EXPLICIT_PINE_EXECUTION_ADAPTER_V1)
        pineforge::source::PineStrategyHost::attach_pine_execution_adapter();
#elif defined(PINEFORGE_HAS_EXPLICIT_PINE_CAP_V1)
        pineforge::source::PineStrategyHost::enable_pine_intraday_cap();
#endif
        pineforge::source::PineStrategyConfig cfg{};
        cfg.initial_capital = 500000.0;
        cfg.default_qty_type = static_cast<int>(QtyType::FIXED);
        cfg.default_qty_value = 2.0;
        cfg.pyramiding = 1;
        cfg.commission_type = static_cast<int>(CommissionType::PERCENT);
        cfg.commission_value = 0.0;
        cfg.slippage = 0;
        configure_pine_strategy(cfg);
    }

    void set_strategy_override(const std::string& key, const std::string& value) {
        pineforge::source::StrategyOverrides overrides{};
        if (key == "initial_capital") {
            overrides.initial_capital = std::stod(value);
        } else if (key == "commission_value") {
            overrides.commission_value = std::stod(value);
        } else if (key == "default_qty_value") {
            overrides.default_qty_value = std::stod(value);
        } else if (key == "pyramiding") {
            overrides.pyramiding = std::stoi(value);
        } else if (key == "slippage") {
            overrides.slippage = std::stoi(value);
        } else if (key == "process_orders_on_close") {
            overrides.process_orders_on_close = (value == "true" || value == "1");
        } else if (key == "calc_on_order_fills") {
            overrides.calc_on_order_fills = (value == "true" || value == "1");
        } else if (key == "close_entries_rule") {
            overrides.close_entries_rule = (value == "ANY" || value == "any" || value == "1");
        } else if (key == "default_qty_type") {
            if (value == "fixed" || value == "strategy.fixed" || value == "0") overrides.default_qty_type = static_cast<int>(QtyType::FIXED);
            else if (value == "percent_of_equity" || value == "strategy.percent_of_equity" || value == "1") overrides.default_qty_type = static_cast<int>(QtyType::PERCENT_OF_EQUITY);
            else if (value == "cash" || value == "strategy.cash" || value == "2") overrides.default_qty_type = static_cast<int>(QtyType::CASH);
            else return;
        } else if (key == "commission_type") {
            if (value == "percent" || value == "strategy.commission.percent" || value == "0") overrides.commission_type = static_cast<int>(CommissionType::PERCENT);
            else if (value == "cash_per_order" || value == "strategy.commission.cash_per_order" || value == "1") overrides.commission_type = static_cast<int>(CommissionType::CASH_PER_ORDER);
            else if (value == "cash_per_contract" || value == "strategy.commission.cash_per_contract" || value == "2") overrides.commission_type = static_cast<int>(CommissionType::CASH_PER_CONTRACT);
            else return;
#ifdef PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1
        } else if (key == "max_unfilled_orders") {
            if (value.empty() || value.find_first_not_of("0123456789") != std::string::npos)
                throw std::invalid_argument("max_unfilled_orders must be a nonnegative integer");
            overrides.max_unfilled_orders = std::stoll(value);
#endif
        } else {
            return;
        }
        pineforge::source::PineStrategyHost::set_strategy_override(overrides);
    }

#ifndef PINEFORGE_HAS_SCRIPT_RUN_PREPARE_V1
#error "Generated lifecycle reset requires a matching PineForge engine; rebuild with script-run preparation support"
#endif
    void prepare_script_run(const Bar* bars, int n, bool allow_precalculation) override {
        _pf_script_state_checkpoint_.reset();
        this->_ta_sma_1 = decltype(this->_ta_sma_1)(9);
        this->_ta_sma_2 = decltype(this->_ta_sma_2)(9);
        this->_ta_sma_3 = decltype(this->_ta_sma_3)(9);
        this->_ta_sma_4 = decltype(this->_ta_sma_4)(9);
        this->_ta_crossover_5 = decltype(this->_ta_crossover_5){};
        this->_ta_crossunder_6 = decltype(this->_ta_crossunder_6){};
        this->_use_precalc = false;
        this->quad = decltype(this->quad){};
        this->avgBars = 0;
        this->barBody = 0.0;
        this->barSpan = 0.0;
        this->bodySquare = 0.0;
        this->crossPart = 0.0;
        this->spanSquare = 0.0;
        this->allThere = false;
        this->largest = 0.0;
        this->largestMean = 0.0;
        this->_var_initialized = false;
        this->_ta_initialized_ = false;
        this->_inputs_initialized_ = false;
        (void)bars; (void)n; (void)allow_precalculation;
    }

    void on_source_bar(const Bar& bar) override {
        if (!_inputs_initialized_) {
            avgBars = get_input_int("Bars", 9);
            _inputs_initialized_ = true;
        }
        if (!_var_initialized) {
            quad = PineMatrix::new_(2, 2, 0.0);
            _var_initialized = true;
        } else {
        }
        if (!_ta_initialized_) {
            _ta_sma_1 = pineforge::source::PineFixedSma(get_input_int("Bars", 9));
            _ta_sma_2 = pineforge::source::PineFixedSma(get_input_int("Bars", 9));
            _ta_sma_3 = pineforge::source::PineFixedSma(get_input_int("Bars", 9));
            _ta_sma_4 = pineforge::source::PineFixedSma(get_input_int("Bars", 9));
            _ta_initialized_ = true;
        }
        barBody = (current_bar_.close - current_bar_.open);
        barSpan = (current_bar_.high - current_bar_.low);
        bodySquare = (history_advances_new_bar() ? _ta_sma_1.compute((barBody * barBody)) : _ta_sma_1.recompute((barBody * barBody)));
        crossPart = (history_advances_new_bar() ? _ta_sma_2.compute((barBody * barSpan)) : _ta_sma_2.recompute((barBody * barSpan)));
        spanSquare = (history_advances_new_bar() ? _ta_sma_3.compute((barSpan * barSpan)) : _ta_sma_3.recompute((barSpan * barSpan)));
        quad.set((int)(0), (int)(0), bodySquare);
        quad.set((int)(0), (int)(1), crossPart);
        quad.set((int)(1), (int)(0), crossPart);
        quad.set((int)(1), (int)(1), spanSquare);
        allThere = ((!(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(bodySquare)) && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(crossPart))) && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(spanSquare)));
        largest = na<double>();
        if (allThere) {
            largest = ((([&]{ auto _pna_l = ((double)quad.eigenvalues().size()); auto _pna_r = (0); double _pfc_l = static_cast<double>(_pna_l); double _pfc_r = static_cast<double>(_pna_r); bool _pfc_eq = (_pfc_l == _pfc_r) || (std::isfinite(_pfc_l) && std::isfinite(_pfc_r) && std::fabs(_pfc_l - _pfc_r) <= 1e-10); const auto is_na = [](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return std::isnan(_pf_v); else return pineforge::is_na(_pf_v); }; return !is_na(_pna_l) && !is_na(_pna_r) && ((_pfc_l > _pfc_r) && !_pfc_eq); }())) ? ([&](auto&& __pf_array)->decltype(auto){ return [&](auto&& __pf_raw_index_value)->decltype(auto){ using __pf_raw_index_type=std::decay_t<decltype(__pf_raw_index_value)>; if([&](){ if constexpr(std::is_floating_point_v<__pf_raw_index_type>) return std::isnan(__pf_raw_index_value); else if constexpr(std::is_same_v<__pf_raw_index_type,bool>) return false; else return is_na(__pf_raw_index_value); }()) { _PF_ARRAY_STOP("index_out_of_bounds", "get", std::string("Index na is out of bounds. Array size is ")+ std::to_string((int64_t)__pf_array.size())); } if constexpr(std::is_floating_point_v<__pf_raw_index_type>) { if(std::isinf(__pf_raw_index_value)) _PF_ARRAY_STOP("index_out_of_bounds", "get", "Division by zero encountered in the 'index' parameter of the 'array.get' function."); long double __pf_raw_index_wide=(long double)__pf_raw_index_value; if(__pf_raw_index_wide<(long double)std::numeric_limits<int64_t>::min()||__pf_raw_index_wide>(long double)std::numeric_limits<int64_t>::max()) _PF_ARRAY_STOP("index_out_of_bounds", "get", std::string("In 'array.get()' function. Index ")+std::to_string((double)__pf_raw_index_value)+" is out of bounds, array size is "+std::to_string((int64_t)__pf_array.size())+"."); } int64_t __pf_raw_index=(int64_t)__pf_raw_index_value; int64_t __pf_array_size=(int64_t)__pf_array.size(); int64_t __pf_array_index=__pf_raw_index<0?__pf_raw_index+__pf_array_size:__pf_raw_index; if(__pf_array_index<0||__pf_array_index>=__pf_array_size) _PF_ARRAY_STOP("index_out_of_bounds", "get", std::string("In 'array.get()' function. Index ")+std::to_string(__pf_raw_index)+" is out of bounds, array size is "+std::to_string(__pf_array_size)+"."); if constexpr(std::is_lvalue_reference_v<decltype(__pf_array)>) return (__pf_array[(size_t)__pf_array_index]); else { using __pf_array_value_type=typename std::decay_t<decltype(__pf_array)>::value_type; return __pf_array_value_type(__pf_array[(size_t)__pf_array_index]); } }((0)); }((quad.eigenvalues()))) : (na<double>()));
        }
        largestMean = (history_advances_new_bar() ? _ta_sma_4.compute(largest) : _ta_sma_4.recompute(largest));
        if ((((allThere && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(largest))) && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(largestMean))) && (history_advances_new_bar() ? _ta_crossover_5.compute(largest, largestMean) : _ta_crossover_5.recompute(largest, largestMean)))) {
            strategy_entry(std::string("Up"), true, na<double>(), na<double>(), na<double>(), "");
        }
        if ((((allThere && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(largest))) && !(([](const auto& _pf_v) { if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) return !std::isfinite(_pf_v); else return is_na(_pf_v); })(largestMean))) && (history_advances_new_bar() ? _ta_crossunder_6.compute(largest, largestMean) : _ta_crossunder_6.recompute(largest, largestMean)))) {
            strategy_entry(std::string("Down"), false, na<double>(), na<double>(), na<double>(), "");
        }
    }


};

extern "C" {
    void* strategy_create(const char* params_json) {
        return new GeneratedStrategy();
    }
    void run_backtest(void* s, Bar* bars, int n, ReportC* out) {
        auto* strat = static_cast<GeneratedStrategy*>(s);
        strat->run(bars, n);
        strat->fill_report(out);
    }
    void run_backtest_full(void* s, Bar* bars, int n,
                           const char* input_tf, const char* script_tf,
                           int bar_magnifier, int magnifier_samples,
                           int magnifier_dist,
                           ReportC* out) {
        auto* strat = static_cast<GeneratedStrategy*>(s);
        std::string itf = input_tf ? input_tf : "";
        std::string stf = script_tf ? script_tf : "";
        bool needs_full_run = (bar_magnifier != 0)
            || !itf.empty() || !stf.empty();
        if (!needs_full_run) {
            strat->run(bars, n);
        } else {
            strat->run(bars, n, itf, stf, bar_magnifier != 0, magnifier_samples,
                       static_cast<MagnifierDistribution>(magnifier_dist));
        }
        strat->fill_report(out);
    }
    void strategy_free(void* s) {
        delete static_cast<GeneratedStrategy*>(s);
    }
    void report_free(ReportC* report) {
        BacktestEngine::free_report(report);
    }
    void strategy_set_input(void* s, const char* key, const char* value) {
        if (!s || !key || !value) return;
        static_cast<GeneratedStrategy*>(s)->set_input(key, value);
    }
    void strategy_set_override(void* s, const char* key, const char* value) {
        if (!s || !key || !value) return;
        static_cast<GeneratedStrategy*>(s)->set_strategy_override(key, value);
    }
    void strategy_set_magnifier_volume_weighted(void* s, int on) {
        if (!s) return;
        static_cast<GeneratedStrategy*>(s)->set_magnifier_volume_weighted(on != 0);
    }
}
