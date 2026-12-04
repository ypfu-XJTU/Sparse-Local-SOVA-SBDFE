# ==============================================================================
# Phase 4 — Step 1: Xilinx Vivado 2024.2 Post-Implementation (Place & Route)
# Sign-Off for Standalone 32-Way & 64-Way Equalizer Cores on ZCU104
# Target Device : xczu7ev-ffvc1156-2-e (Zynq UltraScale+ MPSoC on ZCU104)
# Mode          : Out-Of-Context (-mode out_of_context, HD.CLK_SRC BUFGCE_X0Y0)
#                 Identical to IEEE TCAS-II Paper 01 Table I methodology!
# ==============================================================================
set_param general.maxThreads 8

set ROOT_DIR [file normalize [file join [file dirname [info script]] .. ..]]
set RTL_DIR  "$ROOT_DIR/rtl"
set RPT_DIR  "$ROOT_DIR/fpga/reports_cores"
file mkdir $RPT_DIR

set SHARED_SV [list \
    "$RTL_DIR/icg_cell.sv" \
    "$RTL_DIR/dfe_tap_precomp.sv" \
    "$RTL_DIR/ffe_bank.sv" \
    "$RTL_DIR/pwl_quad_bm.sv" \
    "$RTL_DIR/decisor_9tap.sv" \
    "$RTL_DIR/arbiter_min_margin.sv" \
]

set CSV_PATH "$RPT_DIR/summary_cores_zcu104.csv"
set csv_fp [open $CSV_PATH "w"]
puts $csv_fp "tag,top,clk_target_ns,reg2reg_wns_ns,routed_tmin_ns,routed_fmax_mhz,clb_luts,clb_regs,carry8,f7_muxes,f8_muxes,dsps,bram,tot_pwr_w,dyn_pwr_w"
flush $csv_fp

proc extract_num {txt pattern} {
    if {[regexp $pattern $txt -> val]} {
        return [string trim $val]
    }
    return "0"
}

proc run_core_pnr {tag top top_sv clk_ns generic_list csv_fp SHARED_SV RPT_DIR} {
    puts "\n================================================================================"
    puts ">>> \[VIVADO 2024.2 ZCU104 P&R\] Starting $tag ($top | target=${clk_ns}ns | $generic_list)"
    puts "================================================================================"

    create_project -in_memory -part xczu7ev-ffvc1156-2-e

    read_verilog -sv $SHARED_SV
    read_verilog -sv $top_sv

    set g_args [list]
    foreach g $generic_list {
        lappend g_args -generic $g
    }

    synth_design -top $top -part xczu7ev-ffvc1156-2-e -mode out_of_context -flatten_hierarchy rebuilt {*}$g_args

    # Standard Xilinx UG903/UG949 Out-Of-Context (OOC) P&R Clock Constraint:
    # `HD.CLK_SRC` models real ZCU104 BUFGCE clock tree skew across internal registers;
    # do NOT set external package I/O delays on unplaced virtual OOC ports (avoids fake BUFG hold detours!)
    create_clock -period $clk_ns -name clk [get_ports clk]
    set bufg_site [lindex [get_sites BUFGCE*] 0]
    set_property HD.CLK_SRC $bufg_site [get_ports clk]
    set_false_path -from [get_ports -quiet [list rst_n valid_in x_adc_in* w_ffe_in* b_near_in* b_far_in* alpha_sova_in* alpha_th_in*]]
    set_false_path -to   [get_ports -quiet [list valid_out sym_out* llr_out* sign_out*]]

    opt_design
    place_design
    route_design

    # Write full Vivado Post-Route reports
    set u_txt [report_utilization -return_string]
    set fp [open "$RPT_DIR/${tag}_util.rpt" "w"]; puts $fp $u_txt; close $fp

    report_utilization -hierarchical -hierarchical_depth 2 -file "$RPT_DIR/${tag}_util_hier.rpt"
    report_timing_summary -delay_type min_max -max_paths 5 -file "$RPT_DIR/${tag}_timing.rpt"
    report_timing -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 5 -file "$RPT_DIR/${tag}_reg2reg.rpt"
    report_design_analysis -congestion -timing -complexity -max_paths 3 -file "$RPT_DIR/${tag}_design_analysis.rpt"

    set p_txt [report_power -return_string]
    set fp2 [open "$RPT_DIR/${tag}_power.rpt" "w"]; puts $fp2 $p_txt; close $fp2

    # Extract exact routed Reg-to-Reg WNS
    set r2r_paths [get_timing_paths -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 1 -quiet]
    if {[llength $r2r_paths] > 0} {
        set wns [get_property SLACK $r2r_paths]
    } else {
        set wns 0.0
    }
    set tmin [expr {$clk_ns - $wns}]
    if {$tmin < 0.2} { set tmin 0.2 }
    set fmax [expr {1000.0 / $tmin}]

    set luts   [extract_num $u_txt {\|\s*CLB LUTs\s*\|\s*([0-9]+)\s*\|}]
    set regs   [extract_num $u_txt {\|\s*CLB Registers\s*\|\s*([0-9]+)\s*\|}]
    set carry8 [extract_num $u_txt {\|\s*CARRY8\s*\|\s*([0-9]+)\s*\|}]
    set f7mux  [extract_num $u_txt {\|\s*F7 Muxes\s*\|\s*([0-9]+)\s*\|}]
    set f8mux  [extract_num $u_txt {\|\s*F8 Muxes\s*\|\s*([0-9]+)\s*\|}]
    set dsps   [extract_num $u_txt {\|\s*DSPs\s*\|\s*([0-9]+)\s*\|}]
    set bram   [extract_num $u_txt {\|\s*Block RAM Tile\s*\|\s*([0-9.]+)\s*\|}]
    set tpwr   [extract_num $p_txt {\|\s*Total On-Chip Power \(W\)\s*\|\s*([0-9.]+)\s*\|}]
    set dpwr   [extract_num $p_txt {\|\s*Dynamic \(W\)\s*\|\s*([0-9.]+)\s*\|}]

    puts [format ">>> \[DONE %s\] LUT=%s | FF=%s | DSP=%s | CARRY8=%s | WNS=%.3fns | Tmin=%.3fns | Fmax=%.1f MHz | DynPwr=%sW" \
          $tag $luts $regs $dsps $carry8 $wns $tmin $fmax $dpwr]

    puts $csv_fp [format "%s,%s,%.4f,%.4f,%.4f,%.2f,%s,%s,%s,%s,%s,%s,%s,%s,%s" \
                  $tag $top $clk_ns $wns $tmin $fmax $luts $regs $carry8 $f7mux $f8mux $dsps $bram $tpwr $dpwr]
    flush $csv_fp

    close_project
}

# Target 5.500 ns (181.8 MHz) realistic tight UltraScale+ timing constraint across all ZCU104 configurations!
set T_CLK 5.500

# 1. Primary 8-FFE 32-Way Comparison Suite (Table I Main Rows)
run_core_pnr "sb_dfe_base_8f"  "sb_dfe_base"          "$RTL_DIR/sb_dfe_base.sv"          $T_CLK {W=32 N_FFE=8 H_LEN=16}                 $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "cure_p01_8f"     "sb_dfe_cure_ref"      "$RTL_DIR/sb_dfe_cure_ref.sv"      $T_CLK {W=32 N_FFE=8 H_LEN=16 K_WIN=7}         $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "prop_compact_8f" "sb_dfe_soft_proposed" "$RTL_DIR/sb_dfe_soft_proposed.sv" $T_CLK {W=32 N_FFE=8 H_LEN=16 G=2 M_G=2 K_WIN=8} $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "prop_bal_8f"     "sb_dfe_soft_proposed" "$RTL_DIR/sb_dfe_soft_proposed.sv" $T_CLK {W=32 N_FFE=8 H_LEN=16 G=2 M_G=3 K_WIN=7} $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "prop_maxperf_8f" "sb_dfe_soft_proposed" "$RTL_DIR/sb_dfe_soft_proposed.sv" $T_CLK {W=32 N_FFE=8 H_LEN=16 G=2 M_G=4 K_WIN=9} $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "mlsd_sova_15f"   "mlsd_sova_ref"        "$RTL_DIR/mlsd_sova_ref.sv"        $T_CLK {W=32 N_FFE=15 H_PRE=8 H_POST=8}        $csv_fp $SHARED_SV $RPT_DIR

# 2. 6-FFE 1-to-1 Calibration Rows vs Paper 01 Table I + W=64 O(1) Routed Scaling Proof
run_core_pnr "sb_dfe_base_6f"  "sb_dfe_base"          "$RTL_DIR/sb_dfe_base.sv"          $T_CLK {W=32 N_FFE=6 H_LEN=16}                 $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "cure_p01_6f"     "sb_dfe_cure_ref"      "$RTL_DIR/sb_dfe_cure_ref.sv"      $T_CLK {W=32 N_FFE=6 H_LEN=16 K_WIN=7}         $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "prop_bal_6f"     "sb_dfe_soft_proposed" "$RTL_DIR/sb_dfe_soft_proposed.sv" $T_CLK {W=32 N_FFE=6 H_LEN=16 G=2 M_G=3 K_WIN=7} $csv_fp $SHARED_SV $RPT_DIR
run_core_pnr "prop_bal_w64_8f" "sb_dfe_soft_proposed" "$RTL_DIR/sb_dfe_soft_proposed.sv" $T_CLK {W=64 N_FFE=8 H_LEN=16 G=4 M_G=3 K_WIN=7} $csv_fp $SHARED_SV $RPT_DIR

close $csv_fp
puts "\n=== ALL 10 ZCU104 POST-IMPLEMENTATION P&R CORES COMPLETED CLEANLY! ==="
exit
