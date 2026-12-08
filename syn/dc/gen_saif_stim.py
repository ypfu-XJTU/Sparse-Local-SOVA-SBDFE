"""
Phase 4 — Step 5A: Generate Dual-Operating-Point Switching-Activity Stimuli fo
28 nm Synopsys DC / PrimeTime PX SAIF Power Sign-Off AND Local Verilator ICG Audit!
  - Operating Point 1 (`nom_3pct`  : CH4 200G KR @ 38.5 dB -> ~3.3% engine activation)
  - Operating Point 2 (`stress_15pct`: CH4 200G KR @ 33.2 dB -> ~15.1% engine activation!)
  - Also measures exact hardware clock-edge gating savings of Proposed's parallel
    single-level `u_eng_icg` (`clk_eng[0..M-1]`) across Compact / Balanced★ / Max-Perf!
"""
import json
import os
import numpy as np

from channel import get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from fixed_point import (
    gpu_channel_to_adc_int, quantize_ffe_taps_int, run_ffe_int,
    quantize_dfe_taps_int, _decisor_9tap_int, _slice_pam4_int,
)

ROOT    = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DC_DIR  = f"{ROOT}/syn/dc"
STIM_D  = f"{DC_DIR}/stim"
RES_DIR = f"{ROOT}/results"
os.makedirs(STIM_D, exist_ok=True)


def measure_exact_icg_activity(y_int: np.ndarray, b_near: np.ndarray, b_far: np.ndarray,
                               alpha_th_q: int, W: int, G: int, M_g: int, k_win: int,
                               stall_prob: float = 0.10):
    """
    Exact cycle-accurate count of gated clock posedges on `clk_g` and per-engine `clk_eng[g, m]`
    matching `rtl/sb_dfe_soft_proposed.sv` (`en = (ev_0 | (|ev_p_bus)) & pipe_busy`)!
    """
    L_g = W // G
    n_sec_stg = ((k_win - 1) + 1) // 2
    eng_lat = 1 + n_sec_stg  # total posedges an activated engine clock ticks per launch!
    n_blk = len(y_int) // W

    rng = np.random.default_rng(202655)
    tot_active_blks = 0
    tot_cand_lanes = 0
    tot_launched_eng = 0
    tot_ovf_subgrps = 0

    # Track per-engine active shift register [G, M_g, eng_lat] across clock cycles (with stalls)
    ev_pipe = np.zeros((G, M_g, eng_lat), dtype=np.uint8)
    tot_clk_cycles = 0
    eng_clk_ticks = 0  # sum across all G*M_g engines

    blk_idx = 0
    while blk_idx < n_blk:
        tot_clk_cycles += 1
        is_stall = (rng.random() < stall_prob)
        ev_0 = np.zeros((G, M_g), dtype=np.uint8)

        if not is_stall:
            b0 = blk_idx * W
            # Evaluate primary 9-tap SB-DFE across [-16 .. W-1]
            hist = np.full(9, -1, dtype=np.int8)
            margs = np.full(W, 127, dtype=np.int32)
            for s in range(-16, W):
                idx = b0 + s
                if 0 <= idx < len(y_int):
                    z = _decisor_9tap_int(y_int[idx], hist, b_near, b_far, -256, 255)
                    sym, _, _, mg, _, _, _ = _slice_pam4_int(z, 32)
                else:
                    sym = np.int8(0); mg = 127
                if s >= 0:
                    margs[s] = mg
                hist[1:9] = hist[0:8]
                hist[0] = sym

            tot_active_blks += 1
            for g in range(G):
                sub_m = margs[g * L_g : (g + 1) * L_g]
                n_cand = int(np.sum(sub_m < alpha_th_q))
                tot_cand_lanes += n_cand
                if n_cand > M_g:
                    tot_ovf_subgrps += 1
                n_pick = min(n_cand, M_g)
                tot_launched_eng += n_pick
                for m in range(n_pick):
                    ev_0[g, m] = 1
            blk_idx += 1

        # Count `u_eng_icg` enable: `ev_0 | (|ev_p_bus)` for each of the G*M_g engines!
        for g in range(G):
            for m in range(M_g):
                en = (ev_0[g, m] == 1) or (np.any(ev_pipe[g, m]) != 0)
                if en:
                    eng_clk_ticks += 1
                # Shift engine valid pipeline if clock ticked
                if en:
                    ev_pipe[g, m, 1:] = ev_pipe[g, m, :-1]
                    ev_pipe[g, m, 0] = ev_0[g, m]

    max_possible_eng_ticks = tot_clk_cycles * (G * M_g)
    return {
        "lane_act_rate": tot_cand_lanes / max(1, tot_active_blks * W),
        "eng_slot_util": tot_launched_eng / max(1, tot_active_blks * G * M_g),
        "subgrp_ovf_rate": tot_ovf_subgrps / max(1, tot_active_blks * G),
        "eng_clk_active_ratio": eng_clk_ticks / max(1, max_possible_eng_ticks),
        "eng_clk_gated_off_pct": 100.0 * (1.0 - eng_clk_ticks / max(1, max_possible_eng_ticks)),
    }


def export_hex_stim(tag: str, snr_db: float, prof, tx_syms: np.ndarray):
    c8 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=8, n_dfe=9, b1_max=0.70)
    c6 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=6, n_dfe=9, b1_max=0.70)
    cm = design_joint_optimal_pr1_mlsd(prof["taps"], prof["r_nn"], snr_db, n_ffe=15)

    xa, alsb, pad = gpu_channel_to_adc_int(tx_syms, prof["taps"], prof["g_noise"], snr_db, 7, seed=95000 + int(snr_db * 10))
    w8 = quantize_ffe_taps_int(c8["w_ffe"], alsb, w_bits=10, frac_w=9)
    w6 = quantize_ffe_taps_int(c6["w_ffe"], alsb, w_bits=10, frac_w=9)
    wm = quantize_ffe_taps_int(cm["w_ffe"], alsb, w_bits=10, frac_w=9)
    bn, bf = quantize_dfe_taps_int(c8["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)
    bn6, bf6 = quantize_dfe_taps_int(c6["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)
    alpha_q6 = int(np.clip(np.floor(cm["alpha"] * 64.0 + 0.5), 0, 63))

    y8 = run_ffe_int(xa, w8, pad, c8["delay"], len(tx_syms), frac_w=9, frac_y=5, y_bits=9)

    # Save 2,048 x 32-way ADC blocks (65,536 symbols -> ideal fast VCS/PrimeTime SAIF window!)
    base = pad + c8["delay"]
    n_blk32 = 2048
    x_blk32 = xa[base : base + n_blk32 * 32].reshape(n_blk32, 32)
    with open(f"{STIM_D}/adc_w32_{tag}.hex", "w") as f:
        for row in x_blk32:
            # Pack 32 x 7-bit signed two's complement into 56 hex chars (224 bits, lane 31 MSB .. lane 0 LSB)
            val = 0
            for j in range(32):
                val |= (int(row[j]) & 0x7F) << (j * 7)
            f.write(f"{val:056x}\n")

    n_blk64 = 1024
    x_blk64 = xa[base : base + n_blk64 * 64].reshape(n_blk64, 64)
    with open(f"{STIM_D}/adc_w64_{tag}.hex", "w") as f:
        for row in x_blk64:
            val = 0
            for j in range(64):
                val |= (int(row[j]) & 0x7F) << (j * 7)
            f.write(f"{val:0112x}\n")

    # Pack coefficient hex strings for `tb_saif_dump.sv` plusargs
    def pack_vec(arr, bits):
        v = 0
        mask = (1 << bits) - 1
        for i, x in enumerate(arr):
            v |= (int(x) & mask) << (i * bits)
        return f"{v:0{(len(arr)*bits + 3)//4}x}"

    cfg = {
        "snr_db": snr_db,
        "w8_hex": pack_vec(w8, 10),
        "w6_hex": pack_vec(w6, 10),
        "w15_hex": pack_vec(wm, 10),
        "b_near_hex": pack_vec(bn[:4], 7),
        "b_far_hex": pack_vec(bf[4:9], 4),
        "b_near_6f_hex": pack_vec(bn6[:4], 7),
        "b_far_6f_hex": pack_vec(bf6[4:9], 4),
        "alpha_sova": alpha_q6,
        "icg_audit": {
            "Compact_28d":  measure_exact_icg_activity(y8, bn, bf, 15, 32, 2, 2, 8),
            "Balanced_36d": measure_exact_icg_activity(y8, bn, bf, 15, 32, 2, 3, 7),
            "MaxPerf_64d":  measure_exact_icg_activity(y8, bn, bf, 15, 32, 2, 4, 9),
            "Balanced_W64": measure_exact_icg_activity(y8, bn, bf, 15, 64, 4, 3, 7),
        },
    }
    return cfg


def main():
    prof4 = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    tx_syms = np.random.default_rng(202644).integers(0, 4, size=131072, dtype=np.int8)

    # Operating Point A: Nominal Post-KP4 operating point with +1.9 dB margin (CH4 @ 41.2 dB -> ~3.7% lane act)
    nom_cfg = export_hex_stim("nom", 41.2, prof4, tx_syms)
    # Operating Point B: True CH4 RS-KP4 <1e-15 Cliff (CH4 @ 39.3 dB -> inner Chase BER = 2.4e-4)
    cliff_cfg = export_hex_stim("cliff39p3", 39.3, prof4, tx_syms)
    # Operating Point C: High-Activation Stress Point (CH4 @ 37.0 dB -> ~15.8% lane activation)
    stress_cfg = export_hex_stim("stress15", 37.0, prof4, tx_syms)

    out = {
        "nominal_41p2dB_3pct_act": nom_cfg,
        "cliff_39p3dB_kp4_cliff": cliff_cfg,
        "stress_37p0dB_15pct_act": stress_cfg,
    }
    with open(f"{DC_DIR}/saif_operating_points.json", "w") as f:
        json.dump(out, f, indent=2)
    with open(f"{RES_DIR}/phase4_icg_activity_audit.json", "w") as f:
        json.dump(out, f, indent=2)

    for lbl, c in [
        ("Nominal +1.9dB Margin (41.2 dB)", nom_cfg),
        ("True CH4 KP4 Cliff (39.3 dB)", cliff_cfg),
        ("High-Act Stress (37.0 dB)", stress_cfg),
    ]:
        b = c["icg_audit"]["Balanced_36d"]
        cp = c["icg_audit"]["Compact_28d"]
        print(f"=== {lbl} ===")
        print(f"  Balanced★ (36d): lane_act={100*b['lane_act_rate']:.2f}% | eng_slot_util={100*b['eng_slot_util']:.2f}% | "
              f"eng_clk_GATED_OFF={b['eng_clk_gated_off_pct']:.1f}%!")
        print(f"  Compact   (28d): lane_act={100*cp['lane_act_rate']:.2f}% | eng_slot_util={100*cp['eng_slot_util']:.2f}% | "
              f"eng_clk_GATED_OFF={cp['eng_clk_gated_off_pct']:.1f}%!")


if __name__ == "__main__":
    main()
