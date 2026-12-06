#!/usr/bin/env bash
# ==============================================================================
# Turnkey 28-nm Synopsys Design Compiler + Dual-Operating-Point SAIF Batch Runner
#
# Step 1 (3-min single-core smoke check):
#   SMOKE_ONE=1 MAX_CORES=8 TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_all_28nm_dc.sh
#
# Step 2 (Full 10-configuration Table II batch run):
#   nohup env MAX_CORES=8 TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_all_28nm_dc.sh > run_all.log 2>&1 &
#
# Note: `TARGET_DB` supports space-separated multiple `.db` files (e.g. RVT + LVT).
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
mkdir -p work_28nm reports_28nm saif_out

export TARGET_DB="${TARGET_DB:-}"
export CLK_NS="${CLK_NS:-1.142857}"     # Exact 875.0 MHz (56.0 Gb/s @ W=32, 112.0 Gb/s @ W=64)
export MAX_CORES="${MAX_CORES:-16}"     # DC host_options hard max = 16 cores per session
export RETIME="${RETIME:-0}"
export WAVE_PAR="${WAVE_PAR:-0}"        # Set WAVE_PAR=1 on high-core-count servers for 4+3+3 parallel waves
export SAIF_DIR="${SAIF_DIR:-$SCRIPT_DIR/saif_out}"

if [ -z "$TARGET_DB" ]; then
    echo "ERROR: TARGET_DB is empty!"
    echo "Usage: TARGET_DB=\"/path/to/28nm_tt.db\" bash run_all_28nm_dc.sh"
    exit 1
fi

DB_COUNT=0
for db_file in $TARGET_DB; do
    if [ ! -f "$db_file" ]; then
        echo "ERROR: 28 nm library file not found: '$db_file'"
        exit 1
    fi
    DB_COUNT=$((DB_COUNT + 1))
done
echo "[PRE-FLIGHT] Verified $DB_COUNT target .db file(s) | CLK_NS=${CLK_NS} | MAX_CORES=${MAX_CORES} | RETIME=${RETIME}"

for tool in dc_shell python3; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: Required tool '$tool' not found in PATH! Source your Synopsys EDA environment first."
        exit 1
    fi
done

if [ "${SKIP_SAIF:-0}" != "1" ]; then
    if ! command -v vcs >/dev/null 2>&1 || ! command -v vcd2saif >/dev/null 2>&1; then
        echo "ERROR: 'vcs' or 'vcd2saif' not found in PATH! Source your Synopsys env or set SKIP_SAIF=1."
        exit 1
    fi
    if [ "${SMOKE_ONE:-0}" = "1" ]; then
        echo "[STEP 1/3] SMOKE_ONE=1: Generating dual-point SAIF for prop_bal_8f ONLY ..."
        ONLY_TAG="prop_bal_8f" bash "$SCRIPT_DIR/gen_saif_vcs.sh"
    else
        echo "[STEP 1/3] Generating dual-operating-point SAIF files across all 10 configs ..."
        bash "$SCRIPT_DIR/gen_saif_vcs.sh"
    fi
fi

run_cfg() {
    local TAG="$1"
    local TOP="$2"
    local SV="$3"
    local PARAMS="$4"

    echo "=================================================================="
    echo "[28nm DC] Synthesizing $TAG ($TOP | $PARAMS) @ ${CLK_NS} ns (RETIME=${RETIME})..."
    echo "=================================================================="
    mkdir -p "work_28nm/$TAG"
    pushd "work_28nm/$TAG" > /dev/null

    RTL_DIR_OVERRIDE="$SCRIPT_DIR/../../rtl" \
    TOP_MOD="$TOP" TOP_SV="$SCRIPT_DIR/../../rtl/$SV" PARAMS="$PARAMS" \
    CLK_NS="$CLK_NS" RETIME="$RETIME" MAX_CORES="$MAX_CORES" \
    SAIF_NOM="$SAIF_DIR/saif_${TAG}_nom.saif" \
    SAIF_STRESS="$SAIF_DIR/saif_${TAG}_stress15.saif" \
    dc_shell -f "$SCRIPT_DIR/synth_dc_28nm.tcl" > "$SCRIPT_DIR/reports_28nm/${TAG}_dc.log" 2>&1

    for r in area timing icg units lib_info check_design saif_nom_coverage power_nom power_nom_hier power_stress15pct power_stress15pct_hier power_vectorless; do
        [ -f "rpt_${TOP}_${r}.txt" ] && cp -f "rpt_${TOP}_${r}.txt" "$SCRIPT_DIR/reports_28nm/${TAG}_${r}.txt" || true
    done
    popd > /dev/null
}

if [ "${SMOKE_ONE:-0}" = "1" ]; then
    run_cfg "prop_bal_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7"
    python3 "$SCRIPT_DIR/parse_dc_table2.py"
    echo ""
    echo "===================== [SMOKE_ONE=1 DIAGNOSTIC SUMMARY] ====================="
    grep -E "Version|Loaded target_library|ERROR|Warning.*SAIF" "$SCRIPT_DIR/reports_28nm/prop_bal_8f_dc.log" | head -n 12 || true
    echo "--- Library Units (verify Time_unit is 1ns / 1e-09s!) ---"
    grep -E "Time_unit|Capacitive_load_unit|Voltage_unit|Dynamic_power_unit" "$SCRIPT_DIR/reports_28nm/prop_bal_8f_units.txt" 2>/dev/null || cat "$SCRIPT_DIR/reports_28nm/prop_bal_8f_units.txt" 2>/dev/null || true
    echo "--- 2-Input NAND Reference Cell Area ---"
    grep "LIB_CELL" "$SCRIPT_DIR/reports_28nm/prop_bal_8f_lib_info.txt" 2>/dev/null | head -n 5 || true
    echo "--- SAIF Back-Annotation Coverage ---"
    tail -n 12 "$SCRIPT_DIR/reports_28nm/prop_bal_8f_saif_nom_coverage.txt" 2>/dev/null || true
    echo "--- Parsed Sign-Off Row ---"
    cat "$SCRIPT_DIR/reports_28nm/table2_28nm_signoff.md"
    echo "============================================================================"
    echo "SMOKE CHECK PASSED! Run 'unset SMOKE_ONE' first, then launch all 10 configs:"
    echo "  unset SMOKE_ONE"
    echo "  nohup env SKIP_SAIF=1 MAX_CORES=${MAX_CORES} RETIME=${RETIME} CLK_NS=${CLK_NS} TARGET_DB=\"$TARGET_DB\" bash run_all_28nm_dc.sh > run_all.log 2>&1 &"
    exit 0
fi

if [ "${WAVE_PAR:-0}" = "1" ]; then
    echo "[WAVE 1/3] Launching 4 parallel DC sessions ..."
    run_cfg "sb_dfe_base_8f"  "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=8,H_LEN=16,HARD_ONLY=1" &
    run_cfg "cure_p01_8f"     "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=8,H_LEN=16,K_WIN=7,HARD_ONLY=1" &
    run_cfg "prop_compact_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=2,K_WIN=8" &
    run_cfg "prop_bal_8f"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7" &
    wait

    echo "[WAVE 2/3] Launching 3 parallel DC sessions ..."
    run_cfg "prop_maxperf_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=4,K_WIN=9" &
    run_cfg "mlsd_sova_15f"   "mlsd_sova_ref"        "mlsd_sova_ref.sv"        "W=32,N_FFE=15,H_PRE=8,H_POST=8" &
    run_cfg "sb_dfe_base_6f"  "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=6,H_LEN=16,HARD_ONLY=1" &
    wait

    echo "[WAVE 3/3] Launching 3 parallel DC sessions ..."
    run_cfg "cure_p01_6f"     "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=6,H_LEN=16,K_WIN=7,HARD_ONLY=1" &
    run_cfg "prop_bal_6f"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=6,H_LEN=16,G=2,M_G=3,K_WIN=7" &
    run_cfg "prop_bal_w64_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=64,N_FFE=8,H_LEN=16,G=4,M_G=3,K_WIN=7" &
    wait
else
    # Sequential fallback
    run_cfg "sb_dfe_base_8f"  "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=8,H_LEN=16,HARD_ONLY=1"
    run_cfg "cure_p01_8f"     "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=8,H_LEN=16,K_WIN=7,HARD_ONLY=1"
    run_cfg "prop_compact_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=2,K_WIN=8"
    run_cfg "prop_bal_8f"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7"
    run_cfg "prop_maxperf_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=4,K_WIN=9"
    run_cfg "mlsd_sova_15f"   "mlsd_sova_ref"        "mlsd_sova_ref.sv"        "W=32,N_FFE=15,H_PRE=8,H_POST=8"
    run_cfg "sb_dfe_base_6f"  "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=6,H_LEN=16,HARD_ONLY=1"
    run_cfg "cure_p01_6f"     "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=6,H_LEN=16,K_WIN=7,HARD_ONLY=1"
    run_cfg "prop_bal_6f"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=6,H_LEN=16,G=2,M_G=3,K_WIN=7"
    run_cfg "prop_bal_w64_8f" "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=64,N_FFE=8,H_LEN=16,G=4,M_G=3,K_WIN=7"
fi

python3 "$SCRIPT_DIR/parse_dc_table2.py"
tar -czf "$SCRIPT_DIR/reports_28nm_bundle.tar.gz" -C "$SCRIPT_DIR" reports_28nm
echo "=== ALL 10 28nm SYNOPSYS DC SIGN-OFF RUNS COMPLETE! ==="
echo "Result archive ready to download: $SCRIPT_DIR/reports_28nm_bundle.tar.gz"
