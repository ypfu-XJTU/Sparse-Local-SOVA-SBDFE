#!/usr/bin/env bash
# ==============================================================================
# 28-nm Causal Stage-3 ICG Ablation + True KP4 Cliff (39.3 dB) SAIF Runner
#   - Non-destructive: writes all new work/reports into isolated directories:
#       work_28nm_icg_ablation/   &   reports_28nm_icg_ablation/
#   - Usage:
#       TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_icg_ablation_28nm.sh
#   - Synthesizes 4 configurations across 3 iso-stimulus operating points:
#       1. prop_bal_8f_icg1      (Balanced* 8F, USE_STAGE3_ICG=1)
#       2. prop_bal_8f_icg0      (Balanced* 8F, USE_STAGE3_ICG=0, clk_eng=clk_g)
#       3. cure_p01_8f_cliff     (CURE [7] 8F,  HARD_ONLY=1)
#       4. sb_dfe_base_8f_cliff  (Base [6] 8F,  HARD_ONLY=1)
#   - Operating points (in the SAME dc_shell session as compile_ultra):
#       * Nom   : CH4 @ 41.2 dB (+1.9 dB margin above cliff, ~3.7% lane act)
#       * Cliff : CH4 @ 39.3 dB (True CH4 RS-KP4 <1e-15 cliff, inner BER=2.4e-4)
#       * Stress: CH4 @ 37.0 dB (High-activation stress, ~15.8% lane act)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

RTL_DIR="$SCRIPT_DIR/../../rtl"
SAIF_DIR="$SCRIPT_DIR/saif_out_ablation"
WORK_VCD="$SCRIPT_DIR/work_saif_ablation"
WORK_DC="$SCRIPT_DIR/work_28nm_icg_ablation"
RPT_DIR="$SCRIPT_DIR/reports_28nm_icg_ablation"
mkdir -p "$SAIF_DIR" "$WORK_VCD" "$WORK_DC" "$RPT_DIR"

export TARGET_DB="${TARGET_DB:-}"
export CLK_NS="${CLK_NS:-1.142857}"
export MAX_CORES="${MAX_CORES:-16}"
export RETIME="${RETIME:-0}"
export WAVE_PAR="${WAVE_PAR:-0}"

if [ -z "$TARGET_DB" ]; then
    echo "ERROR: TARGET_DB is empty!"
    echo "Usage: TARGET_DB=\"/path/to/28nm_stdcell_tt.db\" bash run_icg_ablation_28nm.sh"
    exit 1
fi
for db_file in $TARGET_DB; do
    if [ ! -f "$db_file" ]; then
        echo "ERROR: TARGET_DB file not found: $db_file"
        exit 1
    fi
done

for f in stim/adc_w32_nom.hex stim/adc_w32_cliff39p3.hex stim/adc_w32_stress15.hex saif_operating_points.json; do
    if [ ! -f "$f" ]; then
        echo "ERROR: Required stimulus/config missing: $f"
        exit 1
    fi
done

eval "$(python3 - <<'PY'
import json
d = json.load(open("saif_operating_points.json"))
for pfx, key in [("NOM", "nominal_41p2dB_3pct_act"), ("CLF", "cliff_39p3dB_kp4_cliff"), ("STR", "stress_37p0dB_15pct_act")]:
    c = d[key]
    print(f"{pfx}_W8={c['w8_hex']} {pfx}_BN={c['b_near_hex']} {pfx}_BF={c['b_far_hex']} {pfx}_AS={c['alpha_sova']}")
PY
)"

SHARED_SV="$RTL_DIR/icg_cell.sv $RTL_DIR/dfe_tap_precomp.sv $RTL_DIR/ffe_bank.sv $RTL_DIR/pwl_quad_bm.sv $RTL_DIR/decisor_9tap.sv $RTL_DIR/arbiter_min_margin.sv"

gen_saif_3pt() {
    local TAG="$1"
    local ARCH_DEF="$2"
    local TOP_SV="$3"
    local ICG="$4"
    local HARD="$5"
    local ATH="15"
    if [ "$ARCH_DEF" = "ARCH_P01" ]; then ATH="8"; fi

    local SN="$SAIF_DIR/saif_${TAG}_nom.saif"
    local SC="$SAIF_DIR/saif_${TAG}_cliff39p3.saif"
    local SS="$SAIF_DIR/saif_${TAG}_stress15.saif"
    if [ "${FORCE_SAIF:-0}" != "1" ] && [ -s "$SN" ] && [ -s "$SC" ] && [ -s "$SS" ]; then
        echo "[SAIF 3PT] Cached 3 SAIFs found for $TAG; skipping."
        return 0
    fi

    local SIMV="$WORK_VCD/simv_${TAG}"
    local CSRC="$WORK_VCD/csrc_${TAG}"
    rm -rf "$CSRC" "$SIMV" "${SIMV}.daidir"
    echo "[SAIF 3PT] Compiling VCS for $TAG (ICG=$ICG, HARD=$HARD)..."
    vcs -sverilog -full64 -quiet -timescale=1ps/1ps \
        -Mdir="$CSRC" \
        +define+${ARCH_DEF}+SIM_ICG \
        -pvalue+tb_top.W=32 -pvalue+tb_top.N_FFE=8 -pvalue+tb_top.H_LEN=16 \
        -pvalue+tb_top.G=2 -pvalue+tb_top.M_G=3 -pvalue+tb_top.K_WIN=7 \
        -pvalue+tb_top.USE_STAGE3_ICG=${ICG} -pvalue+tb_top.HARD_ONLY=${HARD} \
        $SHARED_SV "$RTL_DIR/$TOP_SV" tb_saif_dump.sv -o "$SIMV"

    local VN="$WORK_VCD/${TAG}_nom.vcd"
    local VC="$WORK_VCD/${TAG}_cliff39p3.vcd"
    local VS="$WORK_VCD/${TAG}_stress15.vcd"

    "$SIMV" +STIM="stim/adc_w32_nom.hex"       +VCD="$VN" +WFFE="$NOM_W8" +BN="$NOM_BN" +BF="$NOM_BF" +ASOVA="$NOM_AS" +ATH="$ATH" > /dev/null
    "$SIMV" +STIM="stim/adc_w32_cliff39p3.hex" +VCD="$VC" +WFFE="$CLF_W8" +BN="$CLF_BN" +BF="$CLF_BF" +ASOVA="$CLF_AS" +ATH="$ATH" > /dev/null
    "$SIMV" +STIM="stim/adc_w32_stress15.hex"  +VCD="$VS" +WFFE="$STR_W8" +BN="$STR_BN" +BF="$STR_BF" +ASOVA="$STR_AS" +ATH="$ATH" > /dev/null

    vcd2saif -input "$VN" -output "$SN" > /dev/null
    vcd2saif -input "$VC" -output "$SC" > /dev/null
    vcd2saif -input "$VS" -output "$SS" > /dev/null
    rm -f "$VN" "$VC" "$VS"
    echo "[SAIF 3PT] DONE: $TAG (nom / cliff39p3 / stress15)"
}

echo "=== [STEP 1/3] Generating 3-point VCS SAIFs ==="
if [ "$WAVE_PAR" = "1" ]; then
    gen_saif_3pt "prop_bal_8f_icg1"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 1 1 &
    gen_saif_3pt "prop_bal_8f_icg0"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 0 1 &
    gen_saif_3pt "cure_p01_8f_cliff"    "ARCH_P01"  "sb_dfe_cure_ref.sv"      1 1 &
    gen_saif_3pt "sb_dfe_base_8f_cliff" "ARCH_BASE" "sb_dfe_base.sv"          1 1 &
    wait
else
    gen_saif_3pt "prop_bal_8f_icg1"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 1 1
    gen_saif_3pt "prop_bal_8f_icg0"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 0 1
    gen_saif_3pt "cure_p01_8f_cliff"    "ARCH_P01"  "sb_dfe_cure_ref.sv"      1 1
    gen_saif_3pt "sb_dfe_base_8f_cliff" "ARCH_BASE" "sb_dfe_base.sv"          1 1
fi
echo "=== [STEP 1/3] All 12 SAIF files generated! ==="

run_dc_3pt() {
    local TAG="$1"
    local TOP="$2"
    local SV="$3"
    local PARAMS="$4"

    echo "[28nm DC] Starting $TAG ($TOP | $PARAMS) @ ${CLK_NS} ns..."
    mkdir -p "$WORK_DC/$TAG"
    pushd "$WORK_DC/$TAG" > /dev/null

    RTL_DIR_OVERRIDE="$RTL_DIR" \
    TOP_MOD="$TOP" TOP_SV="$RTL_DIR/$SV" PARAMS="$PARAMS" \
    CLK_NS="$CLK_NS" RETIME="$RETIME" MAX_CORES="$MAX_CORES" \
    SAIF_NOM="$SAIF_DIR/saif_${TAG}_nom.saif" \
    SAIF_CLIFF="$SAIF_DIR/saif_${TAG}_cliff39p3.saif" \
    SAIF_STRESS="$SAIF_DIR/saif_${TAG}_stress15.saif" \
    dc_shell -f "$SCRIPT_DIR/synth_dc_28nm.tcl" > "$RPT_DIR/${TAG}_dc.log" 2>&1

    for r in area timing icg units lib_info check_design \
             saif_nom_coverage saif_cliff_coverage saif_stress_coverage \
             power_nom power_nom_hier power_cliff39p3 power_cliff39p3_hier \
             power_stress15pct power_stress15pct_hier power_vectorless; do
        [ -f "rpt_${TOP}_${r}.txt" ] && cp -f "rpt_${TOP}_${r}.txt" "$RPT_DIR/${TAG}_${r}.txt" || true
    done
    popd > /dev/null
    echo "[28nm DC] DONE: $TAG"
}

echo "=== [STEP 2/3] Synthesizing 4 configurations across 3 SAIF points ==="
if [ "$WAVE_PAR" = "1" ]; then
    run_dc_3pt "prop_bal_8f_icg1"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7,USE_STAGE3_ICG=1" &
    run_dc_3pt "prop_bal_8f_icg0"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7,USE_STAGE3_ICG=0" &
    run_dc_3pt "cure_p01_8f_cliff"    "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=8,H_LEN=16,K_WIN=7,HARD_ONLY=1" &
    run_dc_3pt "sb_dfe_base_8f_cliff" "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=8,H_LEN=16,HARD_ONLY=1" &
    wait
else
    run_dc_3pt "prop_bal_8f_icg1"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7,USE_STAGE3_ICG=1"
    run_dc_3pt "prop_bal_8f_icg0"     "sb_dfe_soft_proposed" "sb_dfe_soft_proposed.sv" "W=32,N_FFE=8,H_LEN=16,G=2,M_G=3,K_WIN=7,USE_STAGE3_ICG=0"
    run_dc_3pt "cure_p01_8f_cliff"    "sb_dfe_cure_ref"      "sb_dfe_cure_ref.sv"      "W=32,N_FFE=8,H_LEN=16,K_WIN=7,HARD_ONLY=1"
    run_dc_3pt "sb_dfe_base_8f_cliff" "sb_dfe_base"          "sb_dfe_base.sv"          "W=32,N_FFE=8,H_LEN=16,HARD_ONLY=1"
fi

echo "=== [STEP 3/3] Parsing ablation table ==="
python3 "$SCRIPT_DIR/parse_icg_ablation.py"
echo "=== ICG ABLATION 28nm RUN COMPLETE ==="
