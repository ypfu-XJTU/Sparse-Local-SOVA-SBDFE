# ==============================================================================
# Commercial 28-nm ASIC Sign-Off Flow: Synopsys Design Compiler (T-2022.03-SP2)
# Incorporates all 6 production guardrails validated on commercial 28nm CMOS:
#   1. Multi-Vt / single `.db` `TARGET_DB` parsing + `dw_foundation.sldb` + `MAX_CORES<=16`
#   2. Parameterized `elaborate $TOP_MOD -parameters $PARAMS` WITHOUT `current_design $TOP_MOD`
#      or `-design $TOP_MOD` (`UID-109` safe)
#   3. Wildcard `*/ND2D1*` 1-GE area query WITHOUT `report_lib [get_libs *]` (`UIL-3` safe)
#   4. Pre-CTS high-fanout clock-net fix (`high_fanout_net_pin_capacitance = 0.001` +
#      two-step `set_ideal_network` on `*u_icg*` output pins — eliminates `TIM-134`
#      `875.657 mW` fake clock power & `UID-100`)
#   5. Protected `u_ffe` hierarchy + uniform integrated latch clock gating
#   6. In-session `saif_map -start` -> `compile_ultra` -> `read_saif -auto_map_names` ->
#      `report_power > ...` (exact `mW`/`uW`/`nW` units) + hierarchical breakdown
# ==============================================================================

if {![info exists ::env(TARGET_DB)] || [string trim $::env(TARGET_DB)] eq ""} {
    puts "ERROR: Environment variable TARGET_DB is not set! Point TARGET_DB to your 28nm .db file(s)."
    exit 1
}

set target_library [list]
foreach db_raw [split [string trim $::env(TARGET_DB)]] {
    if {$db_raw eq ""} { continue }
    if {![file exists $db_raw]} {
        puts "ERROR: TARGET_DB file does not exist: $db_raw"
        exit 1
    }
    lappend target_library $db_raw
}
if {[llength $target_library] == 0} {
    puts "ERROR: No valid .db files parsed from TARGET_DB='$::env(TARGET_DB)'"
    exit 1
}
puts "INFO: Loaded target_library = $target_library"

set dw_lib "dw_foundation.sldb"
if {[info exists ::env(DW_LIB)] && $::env(DW_LIB) ne ""} {
    set dw_lib $::env(DW_LIB)
}
if {$dw_lib ne "none"} {
    set synthetic_library [list $dw_lib]
    set link_library [concat "*" $target_library $synthetic_library]
} else {
    set link_library [concat "*" $target_library]
}

set MAX_CORES 16
if {[info exists ::env(MAX_CORES)] && $::env(MAX_CORES) ne ""} {
    set MAX_CORES $::env(MAX_CORES)
}
if {$MAX_CORES > 16} { set MAX_CORES 16 }
catch { set_host_options -max_cores $MAX_CORES }

set RTL_DIR "../../rtl"
if {[info exists ::env(RTL_DIR_OVERRIDE)] && $::env(RTL_DIR_OVERRIDE) ne ""} {
    set RTL_DIR $::env(RTL_DIR_OVERRIDE)
}

set SHARED_SV [list \
    "$RTL_DIR/icg_cell.sv" \
    "$RTL_DIR/dfe_tap_precomp.sv" \
    "$RTL_DIR/ffe_bank.sv" \
    "$RTL_DIR/pwl_quad_bm.sv" \
    "$RTL_DIR/decisor_9tap.sv" \
    "$RTL_DIR/arbiter_min_margin.sv" \
]

if {![info exists ::env(TOP_MOD)]} { set TOP_MOD "sb_dfe_soft_proposed" } else { set TOP_MOD $::env(TOP_MOD) }
if {![info exists ::env(TOP_SV)]}  { set TOP_SV  "$RTL_DIR/sb_dfe_soft_proposed.sv" } else { set TOP_SV $::env(TOP_SV) }
if {![info exists ::env(PARAMS)]}  { set PARAMS  "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7" } else { set PARAMS $::env(PARAMS) }
if {![info exists ::env(CLK_NS)]}  { set CLK_NS  1.1428 } else { set CLK_NS $::env(CLK_NS) }
if {![info exists ::env(RETIME)]}  { set RETIME  0 } else { set RETIME $::env(RETIME) }

define_design_lib WORK -path ./WORK_${TOP_MOD}
saif_map -start
analyze -format sverilog -define {SYNTHESIS_28NM} [concat $SHARED_SV [list $TOP_SV]]
# NOTE: Do NOT call `current_design $TOP_MOD` after parameterized `elaborate` (`UID-109`)!
elaborate $TOP_MOD -parameters $PARAMS
if {![link]} {
    puts "ERROR: Design link failed for $TOP_MOD!"
    exit 1
}

# Dump library units & 2-input NAND2 unit-drive reference area (`*/` library prefix required; NO `report_lib [get_libs *]`!)
report_units > ./rpt_${TOP_MOD}_units.txt
redirect ./rpt_${TOP_MOD}_lib_info.txt {
    puts "=== TARGET LIBRARY FILES ==="
    puts "target_library = $target_library"
    puts "=== 2-INPUT NAND CANDIDATES (FOR 1-GE AREA REFERENCE) ==="
    foreach pat {"*/ND2D1*" "*/ND2*X1*" "*/NAND2*X1*" "*/NAND2*D1*" "*/nand2*1*"} {
        set cands [get_lib_cells -quiet $pat]
        if {[sizeof_collection $cands] > 0} {
            foreach_in_collection c $cands {
                puts [format "LIB_CELL %-42s AREA = %s" [get_object_name $c] [get_attribute -quiet $c area]]
            }
            break
        }
    }
}

check_design > ./rpt_${TOP_MOD}_check_design.txt

# Preserve `u_ffe` hierarchy so FFE vs. Core area breakdown is always exact
if {[sizeof_collection [get_cells -quiet u_ffe]] > 0} {
    set_ungroup [get_cells -quiet u_ffe] false
}

# 875 MHz clock constraint (28 GBaud/s @ W=32 = 56 Gbps; 56 GBaud/s @ W=64 = 112 Gbps)
create_clock -name clk -period $CLK_NS [get_ports clk]

# Prevent Pre-CTS `875.657 mW` fake high-fanout clock power (`TIM-134`)
set high_fanout_net_pin_capacitance 0.001
set_ideal_network [get_ports clk]
set ci [get_cells -quiet -hierarchical *u_icg*]
set pi [get_pins -quiet -of_objects $ci -filter "direction==out"]
if {[sizeof_collection $pi] > 0} { set_ideal_network $pi }

set_clock_uncertainty 0.05 [get_clocks clk]
set_input_delay  0.15 -clock clk [remove_from_collection [all_inputs] [get_ports {clk rst_n}]]
set_output_delay 0.15 -clock clk [all_outputs]
set_false_path -from [get_ports rst_n]

# Uniform clock-gating & ultra compile across ALL 4 architectures
set_clock_gating_style -sequential_cell latch -positive_edge_logic {integrated} -control_point before
if {$RETIME == 1} {
    set_optimize_registers true
    compile_ultra -gate_clock -retime
} else {
    compile_ultra -gate_clock -no_autoungroup
}

# Re-assert ideal network on post-compile manual ICG outputs before Pre-CTS power reporting
set ci_post [get_cells -quiet -hierarchical *u_icg*]
set pi_post [get_pins -quiet -of_objects $ci_post -filter "direction==out"]
if {[sizeof_collection $pi_post] > 0} { set_ideal_network $pi_post }

report_area -hierarchy > ./rpt_${TOP_MOD}_area.txt
report_timing -max_paths 5 -transition_time -capacitance > ./rpt_${TOP_MOD}_timing.txt
report_clock_gating > ./rpt_${TOP_MOD}_icg.txt

# Multi-Operating-Point SAIF Power Sign-Off (Exact `tb_top/dut` instance hierarchy in SAME session!)
# CRITICAL: Call `reset_switching_activity` BEFORE every `read_saif` (incl. `SAIF_NOM`)
# to clear stale default vectorless activity left by `compile_ultra -gate_clock`!
# Call `report_saif -hier` AFTER `report_power` so post-propagation coverage is logged.
if {[info exists ::env(SAIF_NOM)] && $::env(SAIF_NOM) ne "" && [file exists $::env(SAIF_NOM)]} {
    reset_switching_activity
    set ok_nom [read_saif -auto_map_names -input $::env(SAIF_NOM) -instance tb_top/dut -verbose]
    if {!$ok_nom} {
        puts "ERROR: read_saif failed on SAIF_NOM ($::env(SAIF_NOM)) for instance tb_top/dut!"
        exit 1
    }
    report_power > ./rpt_${TOP_MOD}_power_nom.txt
    report_power -hierarchy > ./rpt_${TOP_MOD}_power_nom_hier.txt
    report_saif -hier > ./rpt_${TOP_MOD}_saif_nom_coverage.txt
} else {
    puts "WARNING: SAIF_NOM not provided or missing; writing vectorless power report."
    report_power > ./rpt_${TOP_MOD}_power_vectorless.txt
}

if {[info exists ::env(SAIF_CLIFF)] && $::env(SAIF_CLIFF) ne "" && [file exists $::env(SAIF_CLIFF)]} {
    reset_switching_activity
    set ok_clf [read_saif -auto_map_names -input $::env(SAIF_CLIFF) -instance tb_top/dut -verbose]
    if {!$ok_clf} {
        puts "ERROR: read_saif failed on SAIF_CLIFF ($::env(SAIF_CLIFF)) for instance tb_top/dut!"
        exit 1
    }
    report_power > ./rpt_${TOP_MOD}_power_cliff39p3.txt
    report_power -hierarchy > ./rpt_${TOP_MOD}_power_cliff39p3_hier.txt
    report_saif -hier > ./rpt_${TOP_MOD}_saif_cliff_coverage.txt
}

if {[info exists ::env(SAIF_STRESS)] && $::env(SAIF_STRESS) ne "" && [file exists $::env(SAIF_STRESS)]} {
    reset_switching_activity
    set ok_str [read_saif -auto_map_names -input $::env(SAIF_STRESS) -instance tb_top/dut -verbose]
    if {!$ok_str} {
        puts "ERROR: read_saif failed on SAIF_STRESS ($::env(SAIF_STRESS)) for instance tb_top/dut!"
        exit 1
    }
    report_power > ./rpt_${TOP_MOD}_power_stress15pct.txt
    report_power -hierarchy > ./rpt_${TOP_MOD}_power_stress15pct_hier.txt
    report_saif -hier > ./rpt_${TOP_MOD}_saif_stress_coverage.txt
}

write -format verilog -hierarchy -output ./net_${TOP_MOD}_28nm.v
write_sdf ./net_${TOP_MOD}_28nm.sdf
exit
