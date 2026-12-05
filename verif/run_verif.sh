#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON="${PYTHON:-python3}"
RTL="$ROOT/rtl"
VERIF="$ROOT/verif"
BUILD="$VERIF/build"
mkdir -p "$BUILD"

if [ ! -f "$VERIF/vectors/vec_prop_w64.bin" ] || [ "${REGEN_VEC:-0}" = "1" ]; then
    echo "=== Step 6A: Generating 102,400-symbol Golden Fixed-Point Vectors ==="
    PYTHONPATH="$ROOT/sim" "$PYTHON" "$VERIF/gen_vectors.py"
fi

SHARED_SV="$RTL/icg_cell.sv $RTL/dfe_tap_precomp.sv $RTL/ffe_bank.sv $RTL/pwl_quad_bm.sv $RTL/decisor_9tap.sv $RTL/arbiter_min_margin.sv"

FAIL_CNT=0
run_target() {
    local NAME="$1"
    local TOP="$2"
    local TOP_SV="$3"
    local PARAMS="$4"
    local VEC="$5"
    local SHIFT="$6"
    local OBJ="$BUILD/obj_$NAME"
    echo ""
    echo "--- Building & Verifying $NAME ($TOP $PARAMS) [REAL -DSIM_ICG LATCH CLOCK GATING + 55-CYC DRAIN] ---"
    if ! verilator --cc --exe --build -j 4 -O3 -DSIM_ICG -Wno-WIDTH -Wno-UNUSED -Wno-UNOPTFLAT \
        --Mdir "$OBJ" --top-module "$TOP" $PARAMS \
        -CFLAGS "-DDUT_HEADER=\\\"V${TOP}.h\\\" -DDUT_CLASS=V${TOP}" \
        $SHARED_SV "$TOP_SV" "$VERIF/tb_equalizer.cpp" > "$BUILD/${NAME}_build.log" 2>&1; then
        echo "[BUILD FAIL] $NAME (see $BUILD/${NAME}_build.log)"
        tail -n 20 "$BUILD/${NAME}_build.log"
        FAIL_CNT=$((FAIL_CNT + 1))
        return 0
    fi
    if ! "$OBJ/V${TOP}" "$VERIF/vectors/$VEC" "$SHIFT" 1; then
        FAIL_CNT=$((FAIL_CNT + 1))
    fi
}

run_target "sb_dfe_base"     "sb_dfe_base"          "$RTL/sb_dfe_base.sv"          "-GW=32 -GN_FFE=8 -GH_LEN=16 -GHARD_ONLY=0"            "vec_sb_dfe_base.bin"     1
run_target "sb_dfe_cure_ref" "sb_dfe_cure_ref"      "$RTL/sb_dfe_cure_ref.sv"      "-GW=32 -GN_FFE=8 -GH_LEN=16 -GK_WIN=7 -GHARD_ONLY=0"  "vec_sb_dfe_cure_ref.bin" 1
run_target "mlsd_sova_ref"   "mlsd_sova_ref"        "$RTL/mlsd_sova_ref.sv"        "-GW=32 -GN_FFE=15 -GH_PRE=8 -GH_POST=8"           "vec_mlsd_sova_ref.bin"   1
run_target "prop_balanced"   "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-GW=32 -GN_FFE=8 -GH_LEN=16 -GG=2 -GM_G=3 -GK_WIN=7" "vec_prop_balanced.bin" 1
run_target "prop_compact"    "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-GW=32 -GN_FFE=8 -GH_LEN=16 -GG=2 -GM_G=2 -GK_WIN=8" "vec_prop_compact.bin"  1
run_target "prop_maxperf"    "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-GW=32 -GN_FFE=8 -GH_LEN=16 -GG=2 -GM_G=4 -GK_WIN=9" "vec_prop_maxperf.bin"  1
run_target "prop_w64"        "sb_dfe_soft_proposed" "$RTL/sb_dfe_soft_proposed.sv" "-GW=64 -GN_FFE=8 -GH_LEN=16 -GG=4 -GM_G=3 -GK_WIN=7" "vec_prop_w64.bin"      1

echo ""
if [ "$FAIL_CNT" -eq 0 ]; then
    echo "=== ALL 7 VERILATOR BIT-TRUE TARGETS PASSED WITH 0 MISMATCH! ==="
else
    echo "=== VERILATOR REGRESSION FINISHED WITH $FAIL_CNT FAILURE(S) ==="
    exit 1
fi
