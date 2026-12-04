#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RTL="$ROOT/rtl"
SH="$RTL/icg_cell.sv $RTL/dfe_tap_precomp.sv $RTL/ffe_bank.sv $RTL/pwl_quad_bm.sv $RTL/decisor_9tap.sv $RTL/arbiter_min_margin.sv"

for T in sb_dfe_base sb_dfe_cure_ref mlsd_sova_ref sb_dfe_soft_proposed; do
    echo "=== LINT $T ==="
    verilator --lint-only -Wno-WIDTH -Wno-UNUSED -Wno-UNOPTFLAT --top-module "$T" $SH "$RTL/${T}.sv"
    echo "[PASS] $T"
done
echo "=== ALL 4 RTL TOP MODULES PASSED VERILATOR LINT ==="
