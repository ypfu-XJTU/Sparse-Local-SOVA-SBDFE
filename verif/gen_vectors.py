"""
Phase 3 — Step 6: Generate 102,400-Symbol Real IEEE CH3/CH4 Golden Vectors
for Verilator Bit-True 0-Mismatch Verification across ALL 4 RTLs + Parameterized Family!
"""
import os
import struct
import numpy as np

from channel import get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from fixed_point import (
    gpu_channel_to_adc_int, quantize_ffe_taps_int, run_ffe_int, quantize_dfe_taps_int,
    run_sb_dfe_base_fx, run_sb_dfe_cure_ref_fx, run_4state_sova_ref_fx, run_proposed_soft_sbdfe_fx,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
VEC_DIR = os.path.join(REPO_ROOT, "verif", "vectors")
os.makedirs(VEC_DIR, exist_ok=True)


def write_vec_bin(path, W, N_FFE, x_blocks, w_ffe, b_near, b_far, alpha_sova, alpha_th,
                  sym_g, llr_g, sign_g, skip_head, skip_tail):
    """
    Binary format read directly by verif/tb_equalizer.cpp:
      Header (8 x int32): [W, N_FFE, n_in_blks, n_gold_blks, alpha_sova, alpha_th, skip_head, skip_tail]
      w_ffe  : N_FFE x int32
      b_near : 4 x int32
      b_far  : 5 x int32
      x_adc  : (n_in_blks * W) x int8   (includes 1 priming block b=-1 at the front!)
      sym_g  : (n_gold_blks * W) x uint8
      llr_g  : (n_gold_blks * W) x uint8
      sign_g : (n_gold_blks * W) x uint8
    """
    n_in_blks = len(x_blocks) // W
    n_gold_blks = len(sym_g) // W
    with open(path, "wb") as f:
        f.write(struct.pack("<8i", W, N_FFE, n_in_blks, n_gold_blks,
                            int(alpha_sova), int(alpha_th), int(skip_head), int(skip_tail)))
        f.write(np.asarray(w_ffe, dtype=np.int32).tobytes())
        f.write(np.asarray(b_near[:4], dtype=np.int32).tobytes())
        f.write(np.asarray(b_far[4:9], dtype=np.int32).tobytes())
        f.write(np.asarray(x_blocks, dtype=np.int8).tobytes())
        f.write(np.asarray(sym_g, dtype=np.uint8).tobytes())
        f.write(np.asarray(llr_g, dtype=np.uint8).tobytes())
        f.write(np.asarray(sign_g, dtype=np.uint8).tobytes())
    print(f"  Wrote {path} ({n_gold_blks * W:,} golden syms, check range [{skip_head}..{n_gold_blks - skip_tail - 1}])")


def main():
    N_SYMS = 102400  # 3,200 x 32-way blocks = 1,600 x 64-way blocks (>100,000 symbols!)
    rng = np.random.default_rng(202636)
    tx_syms = rng.integers(0, 4, size=N_SYMS, dtype=np.int8)

    # 1. CH3 (112G KR @ 38.0 dB) for sb_dfe_base
    prof3 = get_channel_profile("CH3_CK_BP14_32dB", use_ctle=True, colored_noise=True)
    c3 = design_mmse_ffe_dfe(prof3["taps"], prof3["r_nn"], 38.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    xa3, alsb3, pad3 = gpu_channel_to_adc_int(tx_syms, prof3["taps"], prof3["g_noise"], 38.0, 7, seed=93001)
    w3 = quantize_ffe_taps_int(c3["w_ffe"], alsb3, w_bits=10, frac_w=9)
    y3 = run_ffe_int(xa3, w3, pad3, c3["delay"], N_SYMS, frac_w=9, frac_y=5, y_bits=9)
    bn3, bf3 = quantize_dfe_taps_int(c3["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)
    # Stream starts 1 priming block (-W) before pad3 + delay so ffe_bank prev_x loads exact pre-samples!
    base3 = pad3 + c3["delay"]
    x3_stream = xa3[base3 - 32 : base3 + N_SYMS]
    sb, lb, sgb = run_sb_dfe_base_fx(y3, bn3, bf3, W=32, h_len=16, frac_y=5, y_bits=9)
    write_vec_bin(os.path.join(VEC_DIR, "vec_sb_dfe_base.bin"),
                  32, 8, x3_stream, w3, bn3, bf3, 0, 15, sb, lb, sgb, skip_head=3, skip_tail=3)

    # 2. CH4 (200G KR @ 38.0 dB) for Paper 01 CURE, 4-state SOVA, and ALL Proposed variants!
    prof4 = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    c4_8 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], 38.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    c4_m = design_joint_optimal_pr1_mlsd(prof4["taps"], prof4["r_nn"], 38.0, n_ffe=15)
    xa4, alsb4, pad4 = gpu_channel_to_adc_int(tx_syms, prof4["taps"], prof4["g_noise"], 38.0, 7, seed=94001)

    w4_8 = quantize_ffe_taps_int(c4_8["w_ffe"], alsb4, w_bits=10, frac_w=9)
    y4_8 = run_ffe_int(xa4, w4_8, pad4, c4_8["delay"], N_SYMS, frac_w=9, frac_y=5, y_bits=9)
    bn4, bf4 = quantize_dfe_taps_int(c4_8["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)
    base4_8 = pad4 + c4_8["delay"]
    x4_8_w32 = xa4[base4_8 - 32 : base4_8 + N_SYMS]
    x4_8_w64 = xa4[base4_8 - 64 : base4_8 + N_SYMS]

    # 2a. Paper 01 SB-DFE-CURE (W=32, N_FFE=8, K=7, ath=8)
    sp1, lp1, sgp1 = run_sb_dfe_cure_ref_fx(y4_8, bn4, bf4, alpha_th_q=8, k_win=7, W=32, h_len=16, frac_y=5, y_bits=9)
    write_vec_bin(os.path.join(VEC_DIR, "vec_sb_dfe_cure_ref.bin"),
                  32, 8, x4_8_w32, w4_8, bn4, bf4, 0, 8, sp1, lp1, sgp1, skip_head=3, skip_tail=3)

    # 2b. 4-state Sliding-Block Max-Log-MAP SOVA (W=32, N_FFE=15)
    w4_m = quantize_ffe_taps_int(c4_m["w_ffe"], alsb4, w_bits=10, frac_w=9)
    y4_m = run_ffe_int(xa4, w4_m, pad4, c4_m["delay"], N_SYMS, frac_w=9, frac_y=5, y_bits=9)
    alpha_q6 = int(np.floor(c4_m["alpha"] * 64.0 + 0.5))
    base4_m = pad4 + c4_m["delay"]
    x4_m_w32 = xa4[base4_m - 32 : base4_m + N_SYMS]
    sso, lso, sgso = run_4state_sova_ref_fx(y4_m, alpha_q6, W=32, h_pre=8, h_post=8, frac_y=5)
    write_vec_bin(os.path.join(VEC_DIR, "vec_mlsd_sova_ref.bin"),
                  32, 15, x4_m_w32, w4_m, bn4, bf4, alpha_q6, 15, sso, lso, sgso, skip_head=3, skip_tail=3)

    # 2c. Proposed Balanced (W=32, G=2, M_G=3, K=7 -> 36 dec) ★
    s_bal, l_bal, sg_bal = run_proposed_soft_sbdfe_fx(y4_8, bn4, bf4, 15, 7, 32, 16, 2, 3, 5, 9, 3)
    write_vec_bin(os.path.join(VEC_DIR, "vec_prop_balanced.bin"),
                  32, 8, x4_8_w32, w4_8, bn4, bf4, 0, 15, s_bal, l_bal, sg_bal, skip_head=3, skip_tail=3)

    # 2d. Proposed Compact (W=32, G=2, M_G=2, K=8 -> 28 dec)
    s_cpt, l_cpt, sg_cpt = run_proposed_soft_sbdfe_fx(y4_8, bn4, bf4, 15, 8, 32, 16, 2, 2, 5, 9, 3)
    write_vec_bin(os.path.join(VEC_DIR, "vec_prop_compact.bin"),
                  32, 8, x4_8_w32, w4_8, bn4, bf4, 0, 15, s_cpt, l_cpt, sg_cpt, skip_head=3, skip_tail=3)

    # 2e. Proposed Max-Perf (W=32, G=2, M_G=4, K=9 -> 64 dec)
    s_max, l_max, sg_max = run_proposed_soft_sbdfe_fx(y4_8, bn4, bf4, 15, 9, 32, 16, 2, 4, 5, 9, 3)
    write_vec_bin(os.path.join(VEC_DIR, "vec_prop_maxperf.bin"),
                  32, 8, x4_8_w32, w4_8, bn4, bf4, 0, 15, s_max, l_max, sg_max, skip_head=3, skip_tail=3)

    # 2f. Proposed W=64 Scaling Check (W=64, G=4, M_G=3, K=7 -> 72 dec)
    s_w64, l_w64, sg_w64 = run_proposed_soft_sbdfe_fx(y4_8, bn4, bf4, 15, 7, 64, 16, 4, 3, 5, 9, 3)
    write_vec_bin(os.path.join(VEC_DIR, "vec_prop_w64.bin"),
                  64, 8, x4_8_w64, w4_8, bn4, bf4, 0, 15, s_w64, l_w64, sg_w64, skip_head=3, skip_tail=3)

    print("All 7 golden Verilator test vector files generated cleanly!")


if __name__ == "__main__":
    main()
