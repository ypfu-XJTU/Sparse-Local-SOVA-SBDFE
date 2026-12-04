"""
Phase 1 Gate 1 Calibration: Alignment with Paper 01 (TCAS-II May 2026) & Paper 02 (TCAS-II Aug 2025)
=====================================================================================================
Calibration A (Paper 01):
  - PAPER01_20dB_WHITE (14-tap SBR, 20 dB IL, white noise, 7-bit ADC)
  - PAPER01_25dB_WHITE (14-tap SBR, 26.6 dB IL, white noise, 7-bit ADC)
  - Verifies SB-DFE vs SB-DFE-CURE vs 1-tap DFE vs 4-state MLSD Pre-FEC BER,
    SNR gain (~1.5-2.0 dB), Burst Error Length suppression (Fig. 5b), and
    CURE activation rate (<13%, Fig. 9b).

Calibration B (Paper 02 / FPGA-FEC):
  - PAPER02_PR1_0p5 (1 + 0.5*D + AWGN, exact sys6/sys7/sys8 reference)
  - Verifies 1-tap DFE (Hard KP4 vs Naive Soft-Slicer + Hamming(68,60) Chase + CI + KP4)
    vs 4-state Max-Log-MAP SOVA + Hamming(68,60) Chase + CI + KP4.
"""

import json
import os
import time
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from channel import (
    PAM4_SIGMA2,
    get_channel_profile,
    design_mmse_ffe_dfe,
    design_joint_optimal_pr1_mlsd,
)
from baselines import (
    gpu_channel_noise_ffe,
    run_1tap_dfe,
    run_9tap_sb_dfe,
    run_9tap_sb_dfe_cure,
    run_4state_sb_mlsd_sova,
    pam4_syms_to_bits,
)
from fec_eval import (
    compute_pre_fec_metrics,
    eval_kp4_rs_fec,
    encode_200g_cfec_tx,
    decode_200g_cfec_rx,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RES_DIR = os.path.join(REPO_ROOT, "results")


def run_paper01_channel_sweep(channel_id: str, snr_list: list, alpha_th: float = 0.25,
                              adc_bits: int = 7, chunk_syms: int = 2_097_152,
                              min_bit_errs: int = 200, max_chunks: int = 8):
    """
    Adaptive Monte Carlo sweep on a Paper 01 calibration channel until either
    the best equalizer accumulates >= min_bit_errs or max_chunks chunks are simulated.
    """
    prof = get_channel_profile(channel_id, use_ctle=False, colored_noise=False)
    print(f"\n=== Calibration A: {channel_id} (IL={prof['il_nyq_db']} dB, ADC={adc_bits}-bit, alpha_th={alpha_th}) ===")

    out = {"channel_id": channel_id, "il_nyq_db": prof["il_nyq_db"], "snr_db": snr_list,
           "ber_1dfe": [], "ber_sbdfe": [], "ber_cure": [], "ber_mlsd": [],
           "cure_act_pct": [], "cure_inhib_pct": [], "cure_flip_pct": [],
           "burst_hist_mid": None}

    mid_idx = len(snr_list) // 2

    for s_idx, snr_db in enumerate(snr_list):
        # Standard IEEE COM DFE stability cap b1_max=0.70 prevents h_len=16 history non-convergence floor
        dfe9_cfg = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=6, n_dfe=9, b1_max=0.70)
        dfe1_cfg = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=15, n_dfe=1, b1_max=0.70)
        mlsd_cfg = design_joint_optimal_pr1_mlsd(prof["taps"], prof["r_nn"], snr_db, n_ffe=15)

        tot_bits = 0
        e_1dfe = e_sbdfe = e_cure = e_mlsd = 0
        st_cure = np.zeros(5, dtype=np.int64)
        bh_sbdfe = np.zeros(17, dtype=np.int64)
        bh_cure = np.zeros(17, dtype=np.int64)
        bh_mlsd = np.zeros(17, dtype=np.int64)

        for ch_i in range(max_chunks):
            seed = 10000 + s_idx * 100 + ch_i
            rng = np.random.default_rng(seed)
            tx_syms = rng.integers(0, 4, size=chunk_syms, dtype=np.int8)

            # Use SAME noise realization (same seed) across all 4 equalizers for zero variance bias!
            y9 = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                                       dfe9_cfg["w_ffe"], dfe9_cfg["delay"], adc_bits=adc_bits, seed=seed)
            y1 = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                                       dfe1_cfg["w_ffe"], dfe1_cfg["delay"], adc_bits=adc_bits, seed=seed)
            ym = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                                       mlsd_cfg["w_ffe"], mlsd_cfg["delay"], adc_bits=adc_bits, seed=seed)

            s1, _, _ = run_1tap_dfe(y1, dfe1_cfg["dfe_taps"][0])
            s2, _, _ = run_9tap_sb_dfe(y9, dfe9_cfg["dfe_taps"])
            s3, _, _, st3 = run_9tap_sb_dfe_cure(y9, dfe9_cfg["dfe_taps"], alpha_th=alpha_th)
            s4, _, _ = run_4state_sb_mlsd_sova(ym, mlsd_cfg["alpha"])

            m1 = compute_pre_fec_metrics(tx_syms, s1)
            m2 = compute_pre_fec_metrics(tx_syms, s2)
            m3 = compute_pre_fec_metrics(tx_syms, s3)
            m4 = compute_pre_fec_metrics(tx_syms, s4)

            tot_bits += m2["n_bits"]
            e_1dfe += m1["bit_errs"]
            e_sbdfe += m2["bit_errs"]
            e_cure += m3["bit_errs"]
            e_mlsd += m4["bit_errs"]
            st_cure += st3

            if s_idx == mid_idx:
                bh_sbdfe += m2["burst_hist"]
                bh_cure += m3["burst_hist"]
                bh_mlsd += m4["burst_hist"]

            if min(e_cure, e_mlsd) >= min_bit_errs:
                break

        b1 = e_1dfe / tot_bits
        b2 = e_sbdfe / tot_bits
        b3 = e_cure / tot_bits
        b4 = e_mlsd / tot_bits
        act = float(st_cure[1] / max(st_cure[4], 1) * 100.0)
        inh = float(st_cure[2] / max(st_cure[0], 1) * 100.0)
        flp = float(st_cure[3] / max(st_cure[1], 1) * 100.0)

        out["ber_1dfe"].append(b1)
        out["ber_sbdfe"].append(b2)
        out["ber_cure"].append(b3)
        out["ber_mlsd"].append(b4)
        out["cure_act_pct"].append(act)
        out["cure_inhib_pct"].append(inh)
        out["cure_flip_pct"].append(flp)

        if s_idx == mid_idx:
            out["burst_hist_mid"] = {
                "snr_db": snr_db,
                "n_syms": tot_bits // 2,
                "sbdfe": bh_sbdfe.tolist(),
                "cure": bh_cure.tolist(),
                "mlsd": bh_mlsd.tolist(),
            }

        print(
            f"  SNR={snr_db:4.1f}dB ({tot_bits/1e6:5.1f}Mb) | "
            f"1-DFE={b1:.2e} | SB-DFE={b2:.2e} | CURE={b3:.2e} | MLSD*(a={mlsd_cfg['alpha']:.2f})={b4:.2e} | "
            f"act={act:4.2f}%, inhib={inh:4.1f}%"
        )

    # Interpolate SNR gain of CURE over SB-DFE at BER = 1e-4 and 1e-5
    for target in (1e-4, 1e-5):
        snrs = np.array(snr_list, dtype=np.float64)
        l_sb = np.log10(np.maximum(out["ber_sbdfe"], 1e-12))
        l_cu = np.log10(np.maximum(out["ber_cure"], 1e-12))
        lt = np.log10(target)
        if l_sb.min() <= lt <= l_sb.max() and l_cu.min() <= lt <= l_cu.max():
            s_sb = float(np.interp(lt, l_sb[::-1], snrs[::-1]))
            s_cu = float(np.interp(lt, l_cu[::-1], snrs[::-1]))
            print(f"  --> [Paper 01 Check] SNR gain (CURE vs SB-DFE) @ BER={target:.0e}: {s_sb - s_cu:+.2f} dB ({s_sb:.2f} -> {s_cu:.2f} dB)")
    return out


def run_paper02_calibration(snr_list: list, n_inner_cw: int = 32768):
    """
    Calibration B: Exact 1 + 0.5*D + AWGN channel feeding IEEE 802.3dj 200G CFEC
    (Hamming(68,60) Soft Chase Q=6, N_TP=42 + ConvInterleaver P=4,D=2 + RS-KP4 2x IL).
    Compares:
      1. 1-tap DFE -> Hard KP4 only
      2. 1-tap DFE -> Naive Soft Slicer -> 200G Chase + CI + KP4
      3. 4-state Max-Log-MAP SOVA -> 200G Chase + CI + KP4
    """
    print(f"\n=== Calibration B: PAPER02_PR1_0p5 (1 + 0.5*D, {n_inner_cw} inner CWs = {n_inner_cw*120/1e6:.2f} Mb/pt) ===")
    prof = get_channel_profile("PAPER02_PR1_0p5", use_ctle=False, colored_noise=False)
    alpha = 0.5
    w_id = np.array([1.0], dtype=np.float64)

    out = {"snr_db": snr_list,
           "pre_dfe": [], "post_kp4_dfe": [],
           "post_inner_dfe_naive": [], "post_cfec_dfe_naive": [], "cer_dfe_naive": [],
           "pre_sova": [], "post_inner_sova": [], "post_cfec_sova": [], "cer_sova": []}

    tx_b = encode_200g_cfec_tx(n_inner_cw=n_inner_cw, inner_il=2, ci_en=True, seed=2025)
    tx_syms = tx_b["tx_wire_syms"]
    tx_wire_bits = pam4_syms_to_bits(tx_syms)

    for s_idx, snr_db in enumerate(snr_list):
        y = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                                  w_id, ffe_delay=0, adc_bits=0, seed=5000 + s_idx)

        s_dfe, m_dfe, sg_dfe = run_1tap_dfe(y, alpha)
        s_sova, m_sova, sg_sova = run_4state_sb_mlsd_sova(y, alpha)

        pre_dfe = compute_pre_fec_metrics(tx_syms, s_dfe)["ber"]
        pre_sova = compute_pre_fec_metrics(tx_syms, s_sova)["ber"]

        # Hard KP4 only on 1-tap DFE (same wire bits)
        kp4_hard = eval_kp4_rs_fec(tx_wire_bits[128:-128], pam4_syms_to_bits(s_dfe)[128:-128], n_interleave=2)

        # 200G Soft-Chase + CI + KP4
        cfec_dfe = decode_200g_cfec_rx(tx_b, s_dfe, m_dfe, sg_dfe, kp4_il=2, llr_bits=5, llr_clip=2.0)
        cfec_sova = decode_200g_cfec_rx(tx_b, s_sova, m_sova, sg_sova, kp4_il=2, llr_bits=5, llr_clip=2.0)

        out["pre_dfe"].append(pre_dfe)
        out["post_kp4_dfe"].append(kp4_hard["post_ber"])
        out["post_inner_dfe_naive"].append(cfec_dfe["post_inner_ber"])
        out["post_cfec_dfe_naive"].append(cfec_dfe["post_ber"])
        out["cer_dfe_naive"].append(cfec_dfe["cer"])
        out["pre_sova"].append(pre_sova)
        out["post_inner_sova"].append(cfec_sova["post_inner_ber"])
        out["post_cfec_sova"].append(cfec_sova["post_ber"])
        out["cer_sova"].append(cfec_sova["cer"])

        print(
            f"  SNR={snr_db:4.1f}dB | "
            f"DFE Pre={pre_dfe:.2e}, HardKP4={kp4_hard['post_ber']:.2e}, NaiveChaseInner={cfec_dfe['post_inner_ber']:.2e}, CFEC_BER={cfec_dfe['post_ber']:.2e} | "
            f"SOVA Pre={pre_sova:.2e}, ChaseInner={cfec_sova['post_inner_ber']:.2e}, CFEC_BER={cfec_sova['post_ber']:.2e}"
        )
    return out


def plot_calibration(cal20: dict, cal25: dict, cal_p2: dict):
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 9.0), dpi=160)
    ax1, ax2, ax3, ax4 = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]

    # (a) Paper 01 Calibration: 20 dB & 25 dB Pre-FEC BER
    for cal, ls, tag in [(cal20, "-", "20dB"), (cal25, "--", "25dB")]:
        x = cal["snr_db"]
        ax1.semilogy(x, np.maximum(cal["ber_sbdfe"], 1e-8), marker="o", ls=ls, color="#1f77b4", lw=1.6, ms=4.5, label=f"SB-DFE ({tag})")
        ax1.semilogy(x, np.maximum(cal["ber_cure"], 1e-8), marker="s", ls=ls, color="#d62728", lw=1.8, ms=4.5, label=f"SB-DFE-CURE ({tag})")
        ax1.semilogy(x, np.maximum(cal["ber_mlsd"], 1e-8), marker="^", ls=ls, color="#2ca02c", lw=1.5, ms=4.5, label=f"4-st MLSD* ({tag})")
    ax1.set_title("(a) Paper 01 Calibration: Pre-FEC BER (20 dB & 25 dB, 7-bit ADC)", fontsize=10.5, fontweight="bold")
    ax1.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax1.set_ylabel("Pre-FEC BER")
    ax1.set_ylim(1e-7, 2e-1)
    ax1.grid(True, which="both", ls="--", alpha=0.4)
    ax1.legend(fontsize=7.8, ncol=2, loc="lower left")

    # (b) Paper 01 Fig. 5b Check: Burst Error Length Distribution (25 dB mid-SNR)
    bh = cal25["burst_hist_mid"]
    L_axis = np.arange(1, 11)
    n_s = bh["n_syms"]
    for key, label, col, off in [
        ("sbdfe", "9-tap SB-DFE", "#1f77b4", -0.25),
        ("cure", "SB-DFE-CURE (Paper 01)", "#d62728", 0.0),
        ("mlsd", "4-state MLSD*", "#2ca02c", 0.25),
    ]:
        rates = np.array(bh[key][1:11], dtype=np.float64) / n_s
        ax2.bar(L_axis + off, np.maximum(rates, 1e-9), width=0.25, color=col, alpha=0.85, label=label)
    ax2.set_yscale("log")
    ax2.set_ylim(1e-7, 1e-1)
    ax2.set_xticks(L_axis)
    ax2.set_title(f"(b) Burst Error Length Distribution (25 dB @ SNR={bh['snr_db']:.1f} dB)", fontsize=10.5, fontweight="bold")
    ax2.set_xlabel("Consecutive Symbol Error Burst Length (UI)")
    ax2.set_ylabel("Burst Occurrence Rate (per symbol)")
    ax2.grid(True, which="both", ls="--", alpha=0.4)
    ax2.legend(fontsize=8.5)

    # (c) Paper 01 Fig. 9b Check: CURE Activation Rate & Single-Window Inhibition Blind Spot
    ax3.plot(cal20["snr_db"], cal20["cure_act_pct"], "o-", color="#1f77b4", lw=1.8, label="CURE Activation % (20 dB)")
    ax3.plot(cal25["snr_db"], cal25["cure_act_pct"], "s-", color="#d62728", lw=1.8, label="CURE Activation % (25 dB)")
    ax3_r = ax3.twinx()
    ax3_r.plot(cal20["snr_db"], cal20["cure_inhib_pct"], "o--", color="#1f77b4", alpha=0.6, label="Inhibited Uncert % (20 dB)")
    ax3_r.plot(cal25["snr_db"], cal25["cure_inhib_pct"], "s--", color="#d62728", alpha=0.6, label="Inhibited Uncert % (25 dB)")
    ax3.set_title("(c) CURE Activation Rate (<13%) & Inhibition Blind Spot", fontsize=10.5, fontweight="bold")
    ax3.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax3.set_ylabel("CURE Trigger Activation Rate (%)")
    ax3_r.set_ylabel("Uncertain Events Blocked by Inhibition (%)")
    ax3.grid(True, ls="--", alpha=0.4)
    l1, lb1 = ax3.get_legend_handles_labels()
    l2, lb2 = ax3_r.get_legend_handles_labels()
    ax3.legend(l1 + l2, lb1 + lb2, fontsize=7.8, loc="upper right")

    # (d) Paper 02 Calibration: 1 + 0.5*D with 200G Hamming(68,60) Soft Chase + CI + KP4
    xp = cal_p2["snr_db"]
    ax4.semilogy(xp, np.maximum(cal_p2["pre_dfe"], 1e-7), "o--", color="#1f77b4", lw=1.4, label="1-DFE Pre-FEC")
    ax4.semilogy(xp, np.maximum(cal_p2["post_kp4_dfe"], 1e-7), "v-", color="#1f77b4", lw=1.6, label="1-DFE + Hard KP4")
    ax4.semilogy(xp, np.maximum(cal_p2["post_inner_dfe_naive"], 1e-7), "s--", color="#ff7f0e", lw=1.4, label="1-DFE + Naive Soft Chase (Inner)")
    ax4.semilogy(xp, np.maximum(cal_p2["post_cfec_dfe_naive"], 1e-7), "s-", color="#ff7f0e", lw=1.8, label="1-DFE + Naive Soft CFEC (Post-KP4)")
    ax4.semilogy(xp, np.maximum(cal_p2["post_inner_sova"], 1e-7), "^--", color="#2ca02c", lw=1.4, label="4-st SOVA + Chase (Inner)")
    ax4.semilogy(xp, np.maximum(cal_p2["post_cfec_sova"], 1e-7), "^-", color="#2ca02c", lw=2.0, label="4-st SOVA + 200G CFEC (Post-KP4)")
    ax4.set_title("(d) Paper 02 Calibration: 1+0.5D + 200G Soft-Chase (Q=6) + CI + KP4", fontsize=10.5, fontweight="bold")
    ax4.set_xlabel("Channel SNR_in (dB)")
    ax4.set_ylabel("BER (Pre / Post-Inner / Post-KP4)")
    ax4.set_ylim(5e-7, 2e-1)
    ax4.grid(True, which="both", ls="--", alpha=0.4)
    ax4.legend(fontsize=7.6, loc="lower left")

    fig.suptitle("Phase 1 Gate 1 Calibration: Verification Against Paper 01 (TCAS-II'26) & Paper 02 (TCAS-II'25)", fontsize=12.5, fontweight="bold")
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig_path = os.path.join(RES_DIR, "phase1_gate1_calibration.png")
    fig.savefig(fig_path)
    plt.close(fig)
    print(f"\nSaved calibration figure: {fig_path}")


def main():
    t_start = time.time()
    os.makedirs(RES_DIR, exist_ok=True)

    cal20 = run_paper01_channel_sweep(
        "PAPER01_20dB_WHITE", snr_list=[24.0, 26.0, 28.0, 29.0, 30.0, 31.0, 32.0],
        alpha_th=0.25, adc_bits=7, chunk_syms=2_097_152, min_bit_errs=200, max_chunks=8
    )
    cal25 = run_paper01_channel_sweep(
        "PAPER01_25dB_WHITE", snr_list=[28.0, 30.0, 32.0, 34.0, 35.0, 36.0, 37.0],
        alpha_th=0.25, adc_bits=7, chunk_syms=2_097_152, min_bit_errs=200, max_chunks=8
    )
    cal_p2 = run_paper02_calibration(
        snr_list=[13.0, 14.0, 15.0, 16.0, 16.5, 17.0, 17.5, 18.0, 19.0],
        n_inner_cw=32768
    )

    plot_calibration(cal20, cal25, cal_p2)

    json_path = os.path.join(RES_DIR, "phase1_calibration.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"paper01_20dB": cal20, "paper01_25dB": cal25, "paper02_pr1_0p5": cal_p2}, f, indent=2)
    print(f"Saved calibration JSON  : {json_path}")
    print(f"Total Gate 1 calibration runtime: {time.time() - t_start:.1f} s")


if __name__ == "__main__":
    main()
