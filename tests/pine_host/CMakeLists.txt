cmake_minimum_required(VERSION 3.16)
project(PineHostTests LANGUAGES C CXX)
enable_testing()
find_package(Threads REQUIRED)
get_filename_component(engine "$ENV{PINEFORGE_ENGINE_INCLUDE}" DIRECTORY)
get_filename_component(pine "$ENV{PINEFORGE_HOST_INCLUDE}" DIRECTORY)
if(EXISTS "${engine}/include/pineforge/source/pine_strategy_host.hpp")
    # The build with the source layer already contains the host.
    add_library(PineForge::pineforge STATIC IMPORTED)
    set_target_properties(PineForge::pineforge PROPERTIES
        IMPORTED_LOCATION "$ENV{PINEFORGE_ENGINE_LIB}"
        INTERFACE_INCLUDE_DIRECTORIES "$ENV{PINEFORGE_GENERATED_INCLUDE};$ENV{PINEFORGE_EIGEN_INCLUDE}")
else()
    find_package(PineForge CONFIG REQUIRED)
    find_library(pine_archive NAMES pineforge_pine PATHS ENV CMAKE_LIBRARY_PATH NO_DEFAULT_PATH)
endif()

# A quoted ../src/source include must resolve beside the selected host.
function(host_program name)
    add_executable(${name} "${engine}/tests/${name}.cpp")
    target_compile_features(${name} PRIVATE cxx_std_17)
    target_compile_options(${name} PRIVATE -ffp-contract=off -UNDEBUG)
    target_include_directories(${name} BEFORE PRIVATE "${pine}/include" "${engine}/tests")
    target_link_libraries(${name} PRIVATE "${pine_archive}" PineForge::pineforge Threads::Threads)
endfunction()

function(pineforge_add_unit_test name)
    host_program(${name})
    add_test(NAME ${name} COMMAND ${name})
endfunction()

pineforge_add_unit_test(test_risk_session_break)
pineforge_add_unit_test(test_exit_distance_overflow)
pineforge_add_unit_test(test_order_link_hash_prefix)
pineforge_add_unit_test(test_trail_fractional_start)
pineforge_add_unit_test(test_split_exit_fifo_view)
pineforge_add_unit_test(test_order_exit_no_price)
pineforge_add_unit_test(test_exit_all_na_beside_bracket)

get_target_property(definitions PineForge::pineforge INTERFACE_COMPILE_DEFINITIONS)
if("PINEFORGE_PLACEMENT_AUDIT=1" IN_LIST definitions)
    pineforge_add_unit_test(test_placement_audit_concurrency)
endif()

add_executable(test_c_pending_exit "${engine}/tests/test_c_pending_exit.c"
    "${engine}/tests/pending_exit_strategy.cpp")
target_compile_features(test_c_pending_exit PRIVATE cxx_std_17)
target_compile_options(test_c_pending_exit PRIVATE -ffp-contract=off -UNDEBUG)
target_include_directories(test_c_pending_exit BEFORE PRIVATE "${pine}/include" "${engine}/tests")
target_link_libraries(test_c_pending_exit PRIVATE "${pine_archive}" PineForge::pineforge Threads::Threads)
add_test(NAME test_c_pending_exit COMMAND test_c_pending_exit)

host_program(test_security_lower_tf_symbol_feed)
add_test(NAME test_security_lower_tf_chart_feed COMMAND test_security_lower_tf_symbol_feed chart_feed)

host_program(test_empty_id_refusal)
add_test(NAME test_empty_id_refusal_entry COMMAND test_empty_id_refusal entry)
add_test(NAME test_empty_id_refusal_order COMMAND test_empty_id_refusal order)
add_test(NAME test_empty_id_refusal_exit_flat COMMAND test_empty_id_refusal exit_flat)
add_test(NAME test_empty_id_refusal_exit_long COMMAND test_empty_id_refusal exit_long)
add_test(NAME test_empty_id_refusal_exit_short COMMAND test_empty_id_refusal exit_short)

host_program(test_history_tick_adapter)
add_test(NAME test_history_tick_tail COMMAND test_history_tick_adapter tail)
add_test(NAME test_history_tick_daily_slots COMMAND test_history_tick_adapter daily_slots)
add_test(NAME test_history_tick_supplied_labels COMMAND test_history_tick_adapter supplied_labels)
add_test(NAME test_history_tick_opening_rate COMMAND test_history_tick_adapter opening_rate)
