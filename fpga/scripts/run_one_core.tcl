# ==============================================================================
# Single-Core Isolated Vivado 2024.2 ZCU104 Post-Implementation Runner
# Running one `vivado.bat` process per core guarantees zero C++ heap accumulation
# across multiple large UltraScale+ Place & Route runs!
# Args via `-tclargs <tag> <top> <top_sv> <clk_ns> <g1> [g2 ...]`
# ==============================================================================
set_param general.maxThreads 4

set tag     [lindex $argv 0]
set top     [lindex $argv 1]
set top_sv  [lindex $argv 2]
set clk_ns  [lindex $argv 3]
set generics [lrange $argv 4 end]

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

proc extract_num {txt pattern} {
    if {[regexp $pattern $txt -> val]} {
        return [string trim $val]
    }
    return "0"
}

create_project -in_memory -part xczu7ev-ffvc1156-2-e
read_verilog -sv $SHARED_SV
read_verilog -sv "$RTL_DIR/$top_sv"

set g_args [list]
foreach g $generics {
    lappend g_args -generic $g
}

synth_design -top $top -part xczu7ev-ffvc1156-2-e -mode out_of_context -flatten_hierarchy rebuilt {*}$g_args

create_clock -period $clk_ns -name clk [get_ports clk]
set bufg_site [lindex [get_sites BUFGCE*] 0]
set_property HD.CLK_SRC $bufg_site [get_ports clk]
set_false_path -from [get_ports -quiet [list rst_n valid_in x_adc_in* w_ffe_in* b_near_in* b_far_in* alpha_sova_in* alpha_th_in*]]
set_false_path -to   [get_ports -quiet [list valid_out sym_out* llr_out* sign_out*]]

opt_design
place_design
# Disable in-router Physopt (`-no_psir` / RuntimeOptimized) ONLY if needed? Wait:
# With `T_CLK = 8.000 ns (125 MHz)`, WNS is >= -1.1 ns (near 0!), so standard `route_design`
# finishes cleanly in ~2 mins without triggering deep-negative-slack Physopt crashes!
route_design

set u_txt [report_utilization -return_string]
set fp [open "$RPT_DIR/${tag}_util.rpt" "w"]; puts $fp $u_txt; close $fp

report_utilization -hierarchical -hierarchical_depth 2 -file "$RPT_DIR/${tag}_util_hier.rpt"
report_timing_summary -delay_type min_max -max_paths 5 -file "$RPT_DIR/${tag}_timing.rpt"
report_timing -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 5 -file "$RPT_DIR/${tag}_reg2reg.rpt"
report_design_analysis -congestion -timing -complexity -max_paths 3 -file "$RPT_DIR/${tag}_design_analysis.rpt"

set p_txt [report_power -return_string]
set fp2 [open "$RPT_DIR/${tag}_power.rpt" "w"]; puts $fp2 $p_txt; close $fp2

set r2r_paths [get_timing_paths -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 1 -quiet]
set wns [expr {[llength $r2r_paths] > 0 ? [get_property SLACK $r2r_paths] : 0.0}]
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

set row_fp [open "$RPT_DIR/${tag}_row.csv" "w"]
puts $row_fp [format "%s,%s,%.4f,%.4f,%.4f,%.2f,%s,%s,%s,%s,%s,%s,%s,%s,%s" \
              $tag $top $clk_ns $wns $tmin $fmax $luts $regs $carry8 $f7mux $f8mux $dsps $bram $tpwr $dpwr]
close $row_fp

puts [format ">>> \[DONE %s\] LUT=%s | FF=%s | DSP=%s | WNS=%.3fns | Tmin=%.3fns | Fmax=%.1f MHz | DynPwr=%sW" \
      $tag $luts $regs $dsps $wns $tmin $fmax $dpwr]
close_project
exit
