#!/usr/bin/env bash
# ==============================================================================
# Automated Dual-Operating-Point VCD -> SAIF Generator (`tb_top/dut`)
#   - Generates 20 switching-activity files (`saif_out/saif_<tag>_{nom,stress15}.saif`)
#     at Nominal (`41.2 dB`, ~3.7% lane act) and Stress (`37.0 dB`, ~15.8% lane act)
#     under 100% continuous full-rate SerDes streaming (`valid_in = 1'b1`).
#   - Isolated `-Mdir` per target prevents VCS `./csrc` cross-config cache clashes.
#   - Supports `ONLY_TAG=prop_bal_8f` for fast 3-minute single-core smoke testing!
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
RTL_DIR="../../rtl"
OUT_DIR="${SAIF_DIR:-$SCRIPT_DIR/saif_out}"
WORK_VCD="$SCRIPT_DIR/work_saif"
mkdir -p "$OUT_DIR" "$WORK_VCD"

eval "$(python3 - <<'PY'
import json
d = json.load(open("saif_operating_points.json"))
n, s = d["nominal_41p2dB_3pct_act"], d["stress_37p0dB_15pct_act"]
print(f"NOM_W8={n['w8_hex']} NOM_W6={n['w6_hex']} NOM_W15={n['w15_hex']} NOM_BN={n['b_near_hex']} NOM_BF={n['b_far_hex']} NOM_BN6={n.get('b_near_6f_hex', n['b_near_hex'])} NOM_BF6={n.get('b_far_6f_hex', n['b_far_hex'])} NOM_AS={n['alpha_sova']}")
print(f"STR_W8={s['w8_hex']} STR_W6={s['w6_hex']} STR_W15={s['w15_hex']} STR_BN={s['b_near_hex']} STR_BF={s['b_far_hex']} STR_BN6={s.get('b_near_6f_hex', s['b_near_hex'])} STR_BF6={s.get('b_far_6f_hex', s['b_far_hex'])} STR_AS={s['alpha_sova']}")
PY
)"

SHARED_SV="$RTL_DIR/icg_cell.sv $RTL_DIR/dfe_tap_precomp.sv $RTL_DIR/ffe_bank.sv $RTL_DIR/pwl_quad_bm.sv $RTL_DIR/decisor_9tap.sv $RTL_DIR/arbiter_min_margin.sv"

dump_cfg() {
    local TAG="$1"
    local ARCH_DEF="$2"
    local TOP_SV="$3"
    local W="$4"
    local NFFE="$5"
    local G="$6"
    local MG="$7"
    local KWIN="$8"

    if [ -n "${ONLY_TAG:-}" ] && [ "$TAG" != "$ONLY_TAG" ]; then
        return 0
    fi

    local SAIF_N="$OUT_DIR/saif_${TAG}_nom.saif"
    local SAIF_S="$OUT_DIR/saif_${TAG}_stress15.saif"
    if [ "${FORCE_SAIF:-0}" != "1" ] && [ -s "$SAIF_N" ] && [ -s "$SAIF_S" ]; then
        echo "[SAIF GEN] Skipping $TAG (cached $SAIF_N & $SAIF_S found)"
        return 0
    fi

    local STIM_N="stim/adc_w${W}_nom.hex"
    local STIM_S="stim/adc_w${W}_stress15.hex"
    local W_NOM="$NOM_W8"; local W_STR="$STR_W8"
    local BN_NOM="$NOM_BN"; local BF_NOM="$NOM_BF"
    local BN_STR="$STR_BN"; local BF_STR="$STR_BF"
    if [ "$NFFE" = "6" ];  then W_NOM="$NOM_W6"; W_STR="$STR_W6"; BN_NOM="$NOM_BN6"; BF_NOM="$NOM_BF6"; BN_STR="$STR_BN6"; BF_STR="$STR_BF6"; fi
    if [ "$NFFE" = "15" ]; then W_NOM="$NOM_W15"; W_STR="$STR_W15"; fi
    local ATH="15"
    if [ "$ARCH_DEF" = "ARCH_P01" ]; then ATH="8"; fi

    local VCD_N="$WORK_VCD/${TAG}_nom.vcd"
    local VCD_S="$WORK_VCD/${TAG}_stress15.vcd"

    echo "[SAIF GEN] Simulating $TAG ($ARCH_DEF, W=$W, N_FFE=$NFFE) ..."
    if command -v vcs >/dev/null 2>&1; then
        local SIMV="$WORK_VCD/simv_${TAG}"
        local CSRC="$WORK_VCD/csrc_${TAG}"
        rm -rf "$CSRC" "$SIMV" "${SIMV}.daidir"
        vcs -sverilog -full64 -quiet -timescale=1ps/1ps \
            -Mdir="$CSRC" \
            +define+${ARCH_DEF}+SIM_ICG \
            -pvalue+tb_top.W=${W} -pvalue+tb_top.N_FFE=${NFFE} \
            -pvalue+tb_top.G=${G} -pvalue+tb_top.M_G=${MG} -pvalue+tb_top.K_WIN=${KWIN} \
            $SHARED_SV "$RTL_DIR/$TOP_SV" tb_saif_dump.sv -o "$SIMV"
        "$SIMV" +STIM="$STIM_N" +VCD="$VCD_N" +WFFE="$W_NOM" +BN="$BN_NOM" +BF="$BF_NOM" +ASOVA="$NOM_AS" +ATH="$ATH" > /dev/null
        "$SIMV" +STIM="$STIM_S" +VCD="$VCD_S" +WFFE="$W_STR" +BN="$BN_STR" +BF="$BF_STR" +ASOVA="$STR_AS" +ATH="$ATH" > /dev/null
    else
        local VCMD="${VLTR_CMD:-verilator}"
        local MDIR="$WORK_VCD/obj_${TAG}"
        "$VCMD" --binary --trace --timescale 1ps/1ps -j 4 \
            -Wno-WIDTH -Wno-UNUSED -Wno-UNOPTFLAT -Wno-TIMESCALEMOD \
            +define+${ARCH_DEF}+SIM_ICG \
            -GW=${W} -GN_FFE=${NFFE} -GG=${G} -GM_G=${MG} -GK_WIN=${KWIN} \
            --Mdir "$MDIR" --top-module tb_top \
            $SHARED_SV "$RTL_DIR/$TOP_SV" tb_saif_dump.sv > /dev/null
        "$MDIR/Vtb_top" +STIM="$STIM_N" +VCD="$VCD_N" +WFFE="$W_NOM" +BN="$BN_NOM" +BF="$BF_NOM" +ASOVA="$NOM_AS" +ATH="$ATH"
        if [ "${SMOKE_VCD_ONLY:-0}" != "1" ]; then
            "$MDIR/Vtb_top" +STIM="$STIM_S" +VCD="$VCD_S" +WFFE="$W_STR" +BN="$BN_STR" +BF="$BF_STR" +ASOVA="$STR_AS" +ATH="$ATH"
        fi
    fi

    if command -v vcd2saif >/dev/null 2>&1; then
        vcd2saif -input "$VCD_N" -output "$SAIF_N" > /dev/null
        vcd2saif -input "$VCD_S" -output "$SAIF_S" > /dev/null
        rm -f "$VCD_N" "$VCD_S"
        echo "  -> Generated $SAIF_N & $SAIF_S"
    else
        echo "  -> Generated VCD $VCD_N (vcd2saif will run on Synopsys server)"
    fi
}

if [ "${SMOKE_ONLY:-0}" = "1" ]; then
    ONLY_TAG="prop_bal_8f"
fi

dump_cfg "sb_dfe_base_8f"  "ARCH_BASE" "sb_dfe_base.sv"          32 8  2 3 7
dump_cfg "cure_p01_8f"     "ARCH_P01"  "sb_dfe_cure_ref.sv"      32 8  2 3 7
dump_cfg "prop_compact_8f" "ARCH_PROP" "sb_dfe_soft_proposed.sv" 32 8  2 2 8
dump_cfg "prop_bal_8f"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 32 8  2 3 7
dump_cfg "prop_maxperf_8f" "ARCH_PROP" "sb_dfe_soft_proposed.sv" 32 8  2 4 9
dump_cfg "mlsd_sova_15f"   "ARCH_SOVA" "mlsd_sova_ref.sv"        32 15 2 3 7
dump_cfg "sb_dfe_base_6f"  "ARCH_BASE" "sb_dfe_base.sv"          32 6  2 3 7
dump_cfg "cure_p01_6f"     "ARCH_P01"  "sb_dfe_cure_ref.sv"      32 6  2 3 7
dump_cfg "prop_bal_6f"     "ARCH_PROP" "sb_dfe_soft_proposed.sv" 32 6  2 3 7
dump_cfg "prop_bal_w64_8f" "ARCH_PROP" "sb_dfe_soft_proposed.sv" 64 8  4 3 7
echo "=== SAIF GENERATION STEP COMPLETE! ==="
