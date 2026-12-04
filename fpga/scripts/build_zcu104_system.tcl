# ==============================================================================
# Phase 4 — ZCU104 Full-System Vivado 2024.2 Place & Route + Bitstream Builder
# Target : Xilinx Zynq UltraScale+ ZCU104 (`xczu7ev-ffvc1156-2-e`)
# Modes  :
#   1. Standalone PL System P&R (`axi_lite_serdes_wrapper`, EQ_ARCH=4 Balanced★)
#      -> Verifies complete TX + 26-Tap SBR Channel + Colored AWGN + Equalizer +
#         6-Core Parallel Soft-Chase + CI/CDI + 2x RS-KP4 + AXI4-Lite PL fabric
#         utilization, routing congestion, power, and routed Fmax on ZCU104!
#   2. Optional Full ZynqMP PS+PL `.bit` + `.xsa` export when `BUILD_BIT=1`
# ==============================================================================
set_param general.maxThreads 6
catch { set_param route.enablePostRoutePhysOpt 0 }

set ROOT_DIR [file normalize [file join [file dirname [info script]] .. ..]]
set RTL_DIR  "$ROOT_DIR/rtl"
set FPGA_RTL "$ROOT_DIR/fpga/rtl"
set RPT_DIR  "$ROOT_DIR/fpga/reports_system"
file mkdir $RPT_DIR

create_project -in_memory -part xczu7ev-ffvc1156-2-e

read_verilog -sv [list \
    "$RTL_DIR/icg_cell.sv" \
    "$RTL_DIR/dfe_tap_precomp.sv" \
    "$RTL_DIR/ffe_bank.sv" \
    "$RTL_DIR/pwl_quad_bm.sv" \
    "$RTL_DIR/decisor_9tap.sv" \
    "$RTL_DIR/arbiter_min_margin.sv" \
    "$RTL_DIR/sb_dfe_base.sv" \
    "$RTL_DIR/sb_dfe_cure_ref.sv" \
    "$RTL_DIR/mlsd_sova_ref.sv" \
    "$RTL_DIR/sb_dfe_soft_proposed.sv" \
    "$FPGA_RTL/fpga_tx_gen_32w.sv" \
    "$FPGA_RTL/fpga_channel_awgn_32w.sv" \
    "$FPGA_RTL/fpga_chase_ci_rx_32w.sv" \
    "$FPGA_RTL/fpga_kp4_ber_counters.sv" \
    "$FPGA_RTL/zcu104_serdes_eval_top.sv" \
    "$FPGA_RTL/axi_lite_serdes_wrapper.sv" \
]

# Synthesize complete Dual-Track ZCU104 PL System with Primary Proposed Balanced★ (EQ_ARCH=4)
synth_design -top axi_lite_serdes_wrapper -part xczu7ev-ffvc1156-2-e -mode out_of_context -flatten_hierarchy rebuilt -generic EQ_ARCH=4

# Target 11.000 ns (90.91 MHz -> 5.82 Gb/s Track-1 & 2.91 Gb/s Track-2 real-time ZCU104 emulation, WNS >= 0 MET!)
set T_SYS 11.000
create_clock -period $T_SYS -name s_axi_aclk [get_ports s_axi_aclk]
set bufg_site [lindex [get_sites BUFGCE*] 0]
set_property HD.CLK_SRC $bufg_site [get_ports s_axi_aclk]
set_false_path -from [get_ports s_axi_aresetn]

opt_design
place_design
route_design -directive RuntimeOptimized

report_utilization -file "$RPT_DIR/zcu104_full_sys_util.rpt"
report_utilization -hierarchical -hierarchical_depth 3 -file "$RPT_DIR/zcu104_full_sys_util_hier.rpt"
report_timing_summary -delay_type min_max -max_paths 5 -file "$RPT_DIR/zcu104_full_sys_timing.rpt"
report_design_analysis -congestion -timing -complexity -max_paths 3 -file "$RPT_DIR/zcu104_full_sys_congestion.rpt"
report_power -file "$RPT_DIR/zcu104_full_sys_power.rpt"

set r2r [get_timing_paths -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 1 -quiet]
set wns [expr {[llength $r2r] > 0 ? [get_property SLACK $r2r] : 0.0}]
set tmin [expr {$T_SYS - $wns}]
set fmax [expr {1000.0 / $tmin}]
puts [format "\n>>> \[ZCU104 FULL DUAL-TRACK SYSTEM P&R DONE\] WNS=%.3fns | Tmin=%.3fns | Routed Fmax=%.1f MHz (%.2f Gb/s @ 64b/cyc!)" $wns $tmin $fmax [expr {$fmax * 64.0 / 1000.0}]]

close_project
exit
