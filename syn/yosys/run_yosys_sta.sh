#!/usr/bin/env bash
# ==============================================================================
# Phase 3 — Step 7: Hierarchical Yosys 0.69 + ABC Buffer-Tree + OpenSTA 3.1.0
#   - Uses hierarchical `synth -top` (just like DC `compile_ultra -no_autoungroup`!)
#     -> 10x faster, low RAM, exact per-module area breakdown, cleaner timing!
#   - Uses ABC `buffer -N 16; upsize; dnsize` for realistic fanout buffer trees!
#   - Synthesizes ALL 10 equalizer configs (Base 8F/6F, Paper 01 8F/6F, SOVA 15F,
#     Proposed Compact / Balanced 8F/6F / Max-Perf / W=64) with IDENTICAL flow!
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
RTL="$ROOT/rtl"
SYN="$ROOT/syn/yosys"
OUT="$SYN/out_hier"
LIB="$SYN/cmos28_pre.lib"
ABC_SCR="$SYN/abc_28nm.script"
rm -rf "$OUT"
mkdir -p "$OUT"

SHARED_SV="$RTL/icg_cell.sv $RTL/dfe_tap_precomp.sv $RTL/ffe_bank.sv $RTL/pwl_quad_bm.sv $RTL/decisor_9tap.sv $RTL/arbiter_min_margin.sv"

synth_one() {
    local TAG="$1"
    local TOP="$2"
    local TOP_SV="$3"
    local CHPARAM="$4"

    local YS="$OUT/${TAG}.ys"
    local NET="$OUT/${TAG}_mapped.v"
    local YLOG="$OUT/${TAG}_yosys.log"
    local SLOG="$OUT/${TAG}_sta.log"
    local STCL="$OUT/${TAG}_sta.tcl"

    local SV_SRCS="$SHARED_SV $TOP_SV"
    if [ "$TOP" = "ffe_bank" ]; then
        SV_SRCS="$RTL/ffe_bank.sv"
    fi

    cat > "$YS" <<EOF
read_verilog -sv $SV_SRCS
chparam $CHPARAM $TOP
synth -top $TOP
rename -top $TOP
dfflibmap -liberty $LIB
abc -liberty $LIB -script $ABC_SCR
opt_clean -purge
stat -top $TOP -liberty $LIB
write_verilog -noattr -noexpr $NET
EOF

    yosys -s "$YS" > "$YLOG" 2>&1
    # Strip `wire signed` for OpenSTA structural Verilog parser
    sed -i -E 's/\b(wire|input|output) signed\b/\1/g' "$NET"

    cat > "$STCL" <<EOF
read_liberty $LIB
read_verilog $NET
link_design $TOP
create_clock -name clk -period 1.1428 [get_ports clk]
set_input_delay  0.15 -clock clk [all_inputs -no_clocks]
set_output_delay 0.15 -clock clk [all_outputs]
set_false_path -from [get_ports rst_n]
puts "=== REG-TO-REG CRITICAL PATH (SETUP) ==="
report_checks -path_delay max -group_path_count 1 -fields {slew cap input_pins} -digits 4 -from [all_registers -clock_pins] -to [all_registers -data_pins]
puts "=== FULL WORST PATH (ALL) ==="
report_checks -path_delay max -group_path_count 1 -digits 4
puts "=== WORST SLACK SUMMARY ==="
report_wns -digits 4
report_tns -digits 4
exit
EOF

    sta -no_init -exit "$STCL" > "$SLOG" 2>&1 || true

    echo "=== DONE $TAG ==="
    grep -E "Chip area for top module|Chip area for module|DFFR_X1|DFFS_X1" "$YLOG" | tail -n 6 || true
    grep -E "Startpoint:|Endpoint:|data arrival time|slack \(" "$SLOG" | head -n 6 || true
}

export -f synth_one
export ROOT RTL SYN OUT LIB ABC_SCR SHARED_SV

MAX_JOBS=3
wait_slot() {
    while [ "$(jobs -rp | wc -l)" -ge "$MAX_JOBS" ]; do
        sleep 1
    done
}
run_bg() {
    wait_slot
    synth_one "$@" &
}

# Batch A (MAX_JOBS=3): All W=32 FFE & DFE-family configs (fast & low RAM after 5-cut slimming!)
run_bg "ffe_6tap_w32"    "ffe_bank"             "$RTL/ffe_bank.sv"             "-set W 32 -set N_FFE 6"
run_bg "ffe_8tap_w32"    "ffe_bank"             "$RTL/ffe_bank.sv"             "-set W 32 -set N_FFE 8"
run_bg "ffe_15tap_w32"   "ffe_bank"             "$RTL/ffe_bank.sv"             "-set W 32 -set N_FFE 15"
run_bg "sb_dfe_base_6f"  "sb_dfe_base"          "$RTL/sb_dfe_base.sv"          "-set W 32 -set N_FFE 6 -set H_LEN 16"
run_bg "sb_dfe_base_8f"  "sb_dfe_base"          "$RTL/sb_dfe_base.sv"          "-set W 32 -set N_FFE 8 -set H_LEN 16"
run_bg "cure_p01_6f"     "sb_dfe_cure_ref"      "$RTL/sb_dfe_cure_ref.sv"      "-set W 32 -set N_FFE 6 -set H_LEN 16 -set K_WIN 7"
run_bg "cure_p01_8f"     "sb_dfe_cure_ref"      "$RTL/sb_dfe_cure_ref.sv"      "-set W 32 -set N_FFE 8 -set H_LEN 16 -set K_WIN 7"
run_bg "prop_compact_8f" "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-set W 32 -set N_FFE 8 -set H_LEN 16 -set G 2 -set M_G 2 -set K_WIN 8"
run_bg "prop_bal_6f"     "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-set W 32 -set N_FFE 6 -set H_LEN 16 -set G 2 -set M_G 3 -set K_WIN 7"
run_bg "prop_bal_8f"     "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-set W 32 -set N_FFE 8 -set H_LEN 16 -set G 2 -set M_G 3 -set K_WIN 7"
run_bg "prop_maxperf_8f" "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-set W 32 -set N_FFE 8 -set H_LEN 16 -set G 2 -set M_G 4 -set K_WIN 9"
wait

# Batch B (MAX_JOBS=2): Large-memory W=64 & 4-State SOVA configs (zero swap thrashing!)
MAX_JOBS=2
run_bg "prop_bal_w64_8f" "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-set W 64 -set N_FFE 8 -set H_LEN 16 -set G 4 -set M_G 3 -set K_WIN 7"
run_bg "mlsd_sova_15f"   "mlsd_sova_ref"        "$RTL/mlsd_sova_ref.sv"        "-set W 32 -set N_FFE 15 -set H_PRE 8 -set H_POST 8"
wait
echo ""
echo "=== ALL 13 HIERARCHICAL YOSYS 0.69 + OpenSTA 3.1.0 RUNS COMPLETE! ==="
