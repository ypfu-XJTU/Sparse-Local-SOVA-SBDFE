"""
Phase 2.5 — Architecture Overflow Theory (i.i.d. Lower Bound + 2-State Markov Cluster Model),
True Secondary-Decisor Count Pareto (vs Paper 01's 44 Decisors + 88 Squarers),
W=32/W=64 O(1) Scaling Invariance, 112G Track 1 (CH3), and Circuit Details Study
=============================================================================================
Generates:
  - results/phase2_arch_pareto_and_112g.json
  - results/phase2_arch_pareto_and_112g.png
"""

import json
import math
import os
import time
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from channel import get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from baselines import (
    gpu_channel_noise_ffe, run_9tap_sb_dfe, run_9tap_sb_dfe_cure,
    run_4state_sb_mlsd_sova, pam4_syms_to_bits,
)
from fec_eval import (
    compute_pre_fec_metrics, eval_kp4_rs_fec,
    encode_200g_cfec_tx, decode_200g_cfec_rx,
)
from proposed_soft_sbdfe import run_proposed_soft_sbdfe, quantize_far_taps

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESULTS_DIR = os.path.join(REPO_ROOT, "results")
os.makedirs(RESULTS_DIR, exist_ok=True)


def binomial_lower_bound(L_g: int, M_g: int, p: float):
    """Exact i.i.d. binomial expected event overflow fraction (lower bound under DFE burst clustering)."""
    if p <= 0.0:
        return 0.0, 0.0
    p_grp = 0.0
    e_drop = 0.0
    for j in range(M_g + 1, L_g + 1):
        prob = math.comb(L_g, j) * (p ** j) * ((1.0 - p) ** (L_g - j))
        p_grp += prob
        e_drop += (j - M_g) * prob
    return float(p_grp), float(e_drop / (L_g * p))


def markov2_overflow_exact(L_g: int, M_g: int, p_act: float, p11: float) -> float:
    """
    Exact 2-state Markov (Gilbert-Elliott) correlated event overflow fraction with
    ZERO free fitting parameters, parameterized purely by (p_act, p11 = P(unc[t]|unc[t-1])).
    """
    if p_act <= 0.0 or p_act >= 1.0:
        return 0.0
    p01 = min(max(p_act * (1.0 - p11) / (1.0 - p_act), 0.0), 1.0)
    p00 = 1.0 - p01
    p10 = 1.0 - p11
    dp = np.zeros((2, L_g + 1), dtype=np.float64)
    dp[0, 0] = 1.0 - p_act
    dp[1, 1] = p_act
    for _ in range(1, L_g):
        ndp = np.zeros((2, L_g + 1), dtype=np.float64)
        ndp[0, :] = dp[0, :] * p00 + dp[1, :] * p10
        ndp[1, 1:] = dp[0, :-1] * p01 + dp[1, :-1] * p11
        dp = ndp
    tot_prob = dp[0, :] + dp[1, :]
    e_drop = sum((j - M_g) * tot_prob[j] for j in range(M_g + 1, L_g + 1))
    return float(e_drop / (L_g * p_act))


def quantize_llr_bits(llr_mag: np.ndarray, n_bits: int, full_scale: float = 1.5) -> np.ndarray:
    if n_bits <= 0:
        return llr_mag
    levels = (1 << n_bits) - 1
    q = np.clip(np.round(llr_mag / full_scale * levels), 0, levels)
    return (q / levels * full_scale).astype(np.float32)


def main():
    t_start = time.time()
    print("=== Phase 2.5 Architecture Study: Markov Overflow, True Decisor Pareto, 112G & Circuit Details ===")

    prof4 = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    tx_b = encode_200g_cfec_tx(n_inner_cw=65536, inner_il=2, ci_en=True, seed=202640)
    tx4 = tx_b["tx_wire_syms"]  # 4,194,304 symbols

    c8_38 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], 38.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    q8_38 = quantize_far_taps(c8_38["dfe_taps"], 4, 4)
    y8_38 = gpu_channel_noise_ffe(tx4, prof4["taps"], prof4["g_noise"], 38.0,
                                  c8_38["w_ffe"], c8_38["delay"], 7, seed=60380)

    c8_39 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], 39.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    q8_39 = quantize_far_taps(c8_39["dfe_taps"], 4, 4)
    y8_39 = gpu_channel_noise_ffe(tx4, prof4["taps"], prof4["g_noise"], 39.0,
                                  c8_39["w_ffe"], c8_39["delay"], 7, seed=60390)

    # ------------------------------------------------------------------
    # Part 1A: True Secondary-Decisor Count Pareto (vs Paper 01's 44 Decisors + 88 Squarers!)
    # ------------------------------------------------------------------
    print("\n--- Part 1A: True Secondary-Decisor Pareto (CH4 @ 38.0 dB, O(1) LocalGroupSort + Unified SOVA) ---")
    configs = [
        # (W, G, M_g, k_win, arb_mode, label)
        (32, 2, 2, 7, 0, "G2M2 k=7 (4e, 24d, MinM)"),
        (32, 2, 2, 8, 0, "G2M2 k=8 (4e, 28d, MinM) [COMPACT]"),
        (32, 2, 2, 8, 1, "G2M2 k=8 (4e, 28d, FirstHot)"),
        (32, 2, 3, 7, 0, "G2M3 k=7 (6e, 36d, MinM) [BALANCED]"),
        (32, 2, 3, 7, 1, "G2M3 k=7 (6e, 36d, FirstHot)"),
        (32, 2, 3, 8, 0, "G2M3 k=8 (6e, 42d, MinM)"),
        (32, 2, 3, 9, 0, "G2M3 k=9 (6e, 48d, MinM)"),
        (32, 2, 4, 7, 0, "G2M4 k=7 (8e, 48d, MinM)"),
        (32, 2, 4, 8, 0, "G2M4 k=8 (8e, 56d, MinM)"),
        (32, 2, 4, 9, 0, "G2M4 k=9 (8e, 64d, MinM) [MAXPERF]"),
        (32, 2, 4, 9, 1, "G2M4 k=9 (8e, 64d, FirstHot)"),
        # W=64 O(1) Scaling Invariance Proof for Primary Balanced (L_g=16, M_g=3, k=7)!
        (64, 4, 3, 7, 0, "W64-G4M3 k=7 (12e, L_g=16)"),
    ]
    pareto_res = []
    for W_c, G_c, Mg_c, kw_c, arb_c, lbl in configs:
        sp, mp, sgp, st = run_proposed_soft_sbdfe(
            y8_38, c8_38["dfe_taps"], alpha_th=0.45, k_win=kw_c, W=W_c, h_len=16,
            G=G_c, M_g=Mg_c, metric_mode=4, soft_mode=4, arb_mode=arb_c, sec_taps_opt=q8_38
        )
        pre = compute_pre_fec_metrics(tx4, sp)["ber"]
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        p_act = float(st[0] / max(st[5], 1))
        sim_ovf = float(st[2] / max(st[0], 1)) * 100.0
        p11 = float(st[7] / max(st[8], 1))
        L_g = W_c // G_c
        _, iid_lb = binomial_lower_bound(L_g, Mg_c, p_act)
        mk2 = markov2_overflow_exact(L_g, Mg_c, p_act, p11)
        n_dec = G_c * Mg_c * (kw_c - 1)
        p01_dec = W_c + 2 * (7 - 1)  # 44 for W=32, 76 for W=64
        rec = {
            "label": lbl, "W": W_c, "G": G_c, "L_g": L_g, "M_g": Mg_c, "k_win": kw_c,
            "n_engines": G_c * Mg_c, "n_sec_decisors": n_dec,
            "vs_p01_dec_pct": (n_dec - p01_dec) / p01_dec * 100.0,
            "arb_mode": arb_c, "p_act": p_act, "p11": p11,
            "sim_ovf_pct": sim_ovf, "iid_lb_pct": iid_lb * 100.0, "markov2_pct": mk2 * 100.0,
            "pre_ber": pre, "inner_ber": cf["post_inner_ber"], "cer": cf["cer"],
        }
        pareto_res.append(rec)
        print(
            f"  {lbl:36s}: SecDec={n_dec:2d} ({rec['vs_p01_dec_pct']:+5.1f}%) | "
            f"ovf sim={sim_ovf:5.2f}% (i.i.d.={iid_lb*100:4.1f}%, Mk2={mk2*100:4.1f}%) | "
            f"Pre={pre:.2e} | In={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e}"
        )

    # ------------------------------------------------------------------
    # Part 1B: Overflow Theory (i.i.d. Lower Bound vs 2-State Markov vs MC) across p_act
    # ------------------------------------------------------------------
    print("\n--- Part 1B: i.i.d. Lower Bound & 2-State Markov Cluster Model vs MC (G=2, L_g=16, M_g=2,3,4) ---")
    ovf_curve_pts = []
    for snr_tag, y_cur, c_cur, q_cur in [(38.0, y8_38, c8_38, q8_38), (39.0, y8_39, c8_39, q8_39)]:
        for ath in [0.25, 0.35, 0.45, 0.55]:
            for Mg_c in [2, 3, 4]:
                _, _, _, st = run_proposed_soft_sbdfe(
                    y_cur, c_cur["dfe_taps"], alpha_th=ath, k_win=7, W=32, h_len=16,
                    G=2, M_g=Mg_c, metric_mode=4, soft_mode=4, arb_mode=0, sec_taps_opt=q_cur
                )
                p_act = float(st[0] / max(st[5], 1))
                p11 = float(st[7] / max(st[8], 1))
                sim_ovf = float(st[2] / max(st[0], 1)) * 100.0
                _, iid_lb = binomial_lower_bound(16, Mg_c, p_act)
                mk2 = markov2_overflow_exact(16, Mg_c, p_act, p11)
                ovf_curve_pts.append({
                    "snr": snr_tag, "alpha_th": ath, "G": 2, "L_g": 16, "M_g": Mg_c,
                    "p_act": p_act, "p11": p11,
                    "sim_ovf_pct": sim_ovf, "iid_lb_pct": iid_lb * 100.0, "markov2_pct": mk2 * 100.0,
                })
    print(f"  Collected {len(ovf_curve_pts)} i.i.d. + Markov-2 verification points.")

    # ------------------------------------------------------------------
    # Part 2: Track 1 (112G IEEE 802.3ck KR, CH3_CK_BP14_32dB, 32.3 dB, 4M syms/pt)
    # ------------------------------------------------------------------
    print("\n--- Part 2: Track 1 CH3_CK_BP14_32dB (112G KR, Precoding OFF, RS-KP4 2x IL, 4M syms/pt) ---")
    prof3 = get_channel_profile("CH3_CK_BP14_32dB", use_ctle=True, colored_noise=True)
    tx3 = np.random.default_rng(202633).integers(0, 4, size=4_000_000, dtype=np.int8)
    tx3_bits = pam4_syms_to_bits(tx3[64:-64])
    snrs_ch3 = [36.0, 37.0, 37.5, 38.0, 38.5, 39.0, 39.5, 40.0, 41.0]
    track1_methods = ["SB_DFE_NoCURE", "P01_CURE_44dec", "MLSD_4st_15F", "Prop_Compact_28dec", "Prop_Balanced_36dec", "Prop_MaxPerf_64dec"]
    res_ch3 = {m: {"snr": [], "pre_ber": [], "kp4_cer": [], "epf": [], "ovf_pct": []} for m in track1_methods}

    for snr in snrs_ch3:
        seed = 61000 + int(round(snr * 10))
        c8 = design_mmse_ffe_dfe(prof3["taps"], prof3["r_nn"], snr, n_ffe=8, n_dfe=9, b1_max=0.70)
        cm = design_joint_optimal_pr1_mlsd(prof3["taps"], prof3["r_nn"], snr, n_ffe=15)
        q8 = quantize_far_taps(c8["dfe_taps"], 4, 4)

        y8 = gpu_channel_noise_ffe(tx3, prof3["taps"], prof3["g_noise"], snr, c8["w_ffe"], c8["delay"], 7, seed=seed)
        ym = gpu_channel_noise_ffe(tx3, prof3["taps"], prof3["g_noise"], snr, cm["w_ffe"], cm["delay"], 7, seed=seed)

        s_noc, _, _ = run_9tap_sb_dfe(y8, c8["dfe_taps"], W=32, h_len=16)
        s_p01, _, _, _ = run_9tap_sb_dfe_cure(y8, c8["dfe_taps"], alpha_th=0.25)
        s_mls, _, _ = run_4state_sb_mlsd_sova(ym, cm["alpha"])
        s_cpt, _, _, st_c = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=8, G=2, M_g=2, metric_mode=4, soft_mode=4, sec_taps_opt=q8)
        s_bal, _, _, st_b = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=7, G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8)
        s_max, _, _, st_m = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=9, G=2, M_g=4, metric_mode=4, soft_mode=4, sec_taps_opt=q8)

        for m, sx, ov in [
            ("SB_DFE_NoCURE",       s_noc, 0.0),
            ("P01_CURE_44dec",      s_p01, 0.0),
            ("MLSD_4st_15F",        s_mls, 0.0),
            ("Prop_Compact_28dec",  s_cpt, float(st_c[2] / max(st_c[0], 1) * 100.0)),
            ("Prop_Balanced_36dec", s_bal, float(st_b[2] / max(st_b[0], 1) * 100.0)),
            ("Prop_MaxPerf_64dec",  s_max, float(st_m[2] / max(st_m[0], 1) * 100.0)),
        ]:
            pm = compute_pre_fec_metrics(tx3, sx)
            kp = eval_kp4_rs_fec(tx3_bits, pam4_syms_to_bits(sx[64:-64]), n_interleave=2)
            res_ch3[m]["snr"].append(snr)
            res_ch3[m]["pre_ber"].append(pm["ber"])
            res_ch3[m]["kp4_cer"].append(kp["cer"])
            res_ch3[m]["epf"].append(pm["epf"])
            res_ch3[m]["ovf_pct"].append(ov)

        print(
            f"  CH3 {snr:4.1f}dB | P01(44d): {res_ch3['P01_CURE_44dec']['pre_ber'][-1]:.2e} (KP4={res_ch3['P01_CURE_44dec']['kp4_cer'][-1]:.2e}) | "
            f"MLSD*: {res_ch3['MLSD_4st_15F']['pre_ber'][-1]:.2e} | "
            f"Cpt(28d): {res_ch3['Prop_Compact_28dec']['pre_ber'][-1]:.2e} (KP4={res_ch3['Prop_Compact_28dec']['kp4_cer'][-1]:.2e}) | "
            f"Bal(36d): {res_ch3['Prop_Balanced_36dec']['pre_ber'][-1]:.2e} (KP4={res_ch3['Prop_Balanced_36dec']['kp4_cer'][-1]:.2e})"
        )

    # ------------------------------------------------------------------
    # Part 3: Circuit Implementation Details Sensitivity (Primary Balanced 36d, CH4 @ 38 dB)
    # ------------------------------------------------------------------
    print("\n--- Part 3: Circuit Details Sensitivity (Primary Balanced G=2, M_g=3, k=7 = 36 dec, CH4 @ 38 dB) ---")
    far_tap_res = []
    for n_b, lbl in [(0, "Float (64b)"), (6, "6-bit"), (5, "5-bit"), (4, "4-bit [FRZ]"), (3, "3-bit"), (-1, "Trunc (5-tap)")]:
        qt = c8_38["dfe_taps"].copy() if n_b == -1 else quantize_far_taps(c8_38["dfe_taps"], 4, n_b)
        if n_b == -1:
            qt[4:] = 0.0
        sp, mp, sgp, _ = run_proposed_soft_sbdfe(
            y8_38, c8_38["dfe_taps"], alpha_th=0.45, k_win=7, W=32, h_len=16,
            G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=qt
        )
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        far_tap_res.append({"label": lbl, "bits": n_b, "pre_ber": compute_pre_fec_metrics(tx4, sp)["ber"], "inner_ber": cf["post_inner_ber"], "cer": cf["cer"]})
        print(f"  Far-taps {lbl:16s}: Pre={far_tap_res[-1]['pre_ber']:.2e} | In={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e}")

    hlen_res = []
    for hl in [4, 6, 8, 10, 12, 16, 20]:
        s_hl, _, _ = run_9tap_sb_dfe(y8_38, c8_38["dfe_taps"], W=32, h_len=hl)
        pre_hl = compute_pre_fec_metrics(tx4, s_hl)["ber"]
        hlen_res.append({"h_len": hl, "primary_pre_ber": pre_hl})

    kwin_res = []
    for kw in [5, 6, 7, 8, 9]:
        sp, mp, sgp, _ = run_proposed_soft_sbdfe(
            y8_38, c8_38["dfe_taps"], alpha_th=0.45, k_win=kw, W=32, h_len=16,
            G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8_38
        )
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        kwin_res.append({"k_win": kw, "n_sec_dec": 6 * (kw - 1), "pre_ber": compute_pre_fec_metrics(tx4, sp)["ber"], "inner_ber": cf["post_inner_ber"], "cer": cf["cer"]})

    sp_base, mp_base, sgp_base, _ = run_proposed_soft_sbdfe(
        y8_38, c8_38["dfe_taps"], alpha_th=0.45, k_win=7, W=32, h_len=16,
        G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8_38
    )
    llr_q_res = []
    for nb in [0, 6, 5, 4, 3]:
        mp_q = quantize_llr_bits(mp_base, nb, full_scale=1.5)
        cf = decode_200g_cfec_rx(tx_b, sp_base, mp_q, sgp_base, kp4_il=2)
        llr_q_res.append({"label": ("Float" if nb == 0 else f"{nb}-bit"), "bits": nb, "inner_ber": cf["post_inner_ber"], "cer": cf["cer"]})
        print(f"  Soft LLR {llr_q_res[-1]['label']:10s}: In={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e}")

    out_json = {
        "architecture_version": "Phase2.5_O1_LocalGroupSort_UnifiedSOVA",
        "paper01_true_sec_decisors_W32": 44,
        "paper01_true_squarers_W32": 88,
        "pareto_ch4_38dB": pareto_res,
        "overflow_theory_vs_sim": ovf_curve_pts,
        "track1_ch3_112g": res_ch3,
        "circuit_details_ch4_38dB": {
            "far_taps": far_tap_res,
            "h_len": hlen_res,
            "k_win": kwin_res,
            "llr_bits": llr_q_res,
        },
    }
    json_path = os.path.join(RESULTS_DIR, "phase2_arch_pareto_and_112g.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(out_json, f, indent=2)
    print(f"\nSaved JSON: {json_path}")

    # ------------------------------------------------------------------
    # Plot 4-Panel Publication-Quality Architecture & Track 1 Figure
    # ------------------------------------------------------------------
    fig, axes = plt.subplots(2, 2, figsize=(14.6, 10.2), dpi=160)
    plt.rcParams["font.size"] = 9.5

    # Panel (a): i.i.d. Lower Bound vs 2-State Markov Cluster Model vs Monte Carlo (G=2, L_g=16)
    ax = axes[0, 0]
    p_grid = np.linspace(0.01, 0.21, 60)
    for Mg_c, col, mk, lbl in [
        (2, "#ef4444", "^", "M_g=2 (4e, 28d Compact)"),
        (3, "#059669", "o", "M_g=3 (6e, 36d Balanced ★)"),
        (4, "#2563eb", "s", "M_g=4 (8e, 64d Max-Perf)"),
    ]:
        iid_y = [binomial_lower_bound(16, Mg_c, p)[1] * 100.0 for p in p_grid]
        ax.plot(p_grid * 100.0, iid_y, color=col, linestyle="--", linewidth=1.4, alpha=0.75,
                label=f"i.i.d. Lower Bound: {lbl}")
        pts = sorted([r for r in ovf_curve_pts if r["M_g"] == Mg_c], key=lambda x: x["p_act"])
        # Plot 2-State Markov correlated analytical curve through the exact measured (p_act, p11) points!
        ax.plot([r["p_act"] * 100.0 for r in pts], [r["markov2_pct"] for r in pts],
                color=col, linestyle="-", linewidth=2.2, label=f"2-State Markov (0-param): M_g={Mg_c}")
        ax.scatter([r["p_act"] * 100.0 for r in pts], [r["sim_ovf_pct"] for r in pts],
                   color=col, marker=mk, s=55, edgecolor="white", linewidth=0.7, zorder=6)
    w64_pt = [r for r in pareto_res if r["W"] == 64][0]
    ax.scatter([w64_pt["p_act"] * 100.0], [w64_pt["sim_ovf_pct"]],
               color="#111827", marker="*", s=155, zorder=7,
               label=f"W=64 (G=4,M_g=3,L_g=16): {w64_pt['sim_ovf_pct']:.1f}% (O(1)!)")
    ax.set_title("(a) Overflow Theory: i.i.d. Lower Bound & Markov-2 vs MC (L_g=16)", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Per-Lane Uncertainty Activation Rate p_act (%)")
    ax.set_ylabel("Event Overflow Fraction P_ovf (%)")
    ax.set_xlim(0, 21)
    ax.set_ylim(0, 44)
    ax.grid(True, alpha=0.28)
    ax.legend(fontsize=7.0, loc="upper left", ncol=1, framealpha=0.94)

    # Panel (b): True Secondary 9-Tap Decisor Count vs 200G Chase BER (vs Paper 01 = 44 Decisors!)
    ax = axes[0, 1]
    for kw_c, col, mk, lbl in [
        (7, "#059669", "o", "k_win=7 (Min-Margin, 0 sq)"),
        (8, "#2563eb", "s", "k_win=8 (Min-Margin, 0 sq)"),
        (9, "#7c3aed", "D", "k_win=9 (Min-Margin, 0 sq)"),
    ]:
        sub = sorted([r for r in pareto_res if r["W"] == 32 and r["k_win"] == kw_c and r["arb_mode"] == 0],
                     key=lambda x: x["n_sec_decisors"])
        ax.plot([r["n_sec_decisors"] for r in sub], [r["inner_ber"] * 1e3 for r in sub],
                color=col, marker=mk, linewidth=2.1, markersize=6.5, label=lbl)
    fh = [r for r in pareto_res if r["W"] == 32 and r["arb_mode"] == 1]
    ax.scatter([r["n_sec_decisors"] for r in fh], [r["inner_ber"] * 1e3 for r in fh],
               color="#d97706", marker="x", s=85, linewidths=2.2, zorder=7, label="First-Hot Arbitration (ablation)")
    # Paper 01 TRUE hardware reference vertical line: 44 secondary decisors (+ 88 squarers!)
    ax.axvline(44, color="#dc2626", linestyle="--", linewidth=1.8, label="Paper 01 Static Chain (44 dec + 88 sq)")
    ax.axvspan(20, 44, color="#ecfdf5", alpha=0.45, zorder=0)
    ax.text(22.5, 1.66, "Strictly fewer secondary\ndecisors than Paper 01\n(+ 0 vs 88 squarers!)",
            fontsize=7.8, fontweight="bold", color="#047857")
    bal = [r for r in pareto_res if "BALANCED" in r["label"]][0]
    cpt = [r for r in pareto_res if "COMPACT" in r["label"]][0]
    ax.scatter([bal["n_sec_decisors"]], [bal["inner_ber"] * 1e3], color="#059669", s=165, facecolors="none", linewidths=2.3, zorder=8)
    ax.scatter([cpt["n_sec_decisors"]], [cpt["inner_ber"] * 1e3], color="#2563eb", s=145, facecolors="none", linewidths=2.0, zorder=8)
    ax.annotate("Primary Balanced: 6e, k=7\n36 dec (-18.2% vs P01, 0 sq)",
                xy=(bal["n_sec_decisors"], bal["inner_ber"] * 1e3),
                xytext=(46.0, 2.38), fontsize=7.9, fontweight="bold", color="#047857",
                arrowprops=dict(arrowstyle="->", color="#047857", lw=1.3),
                bbox=dict(boxstyle="round,pad=0.25", fc="#ecfdf5", ec="#059669"))
    ax.annotate("Compact: 4e, k=8\n28 dec (-36.4%)",
                xy=(cpt["n_sec_decisors"], cpt["inner_ber"] * 1e3),
                xytext=(31.5, 2.86), fontsize=7.8, fontweight="bold", color="#1d4ed8",
                arrowprops=dict(arrowstyle="->", color="#1d4ed8", lw=1.2),
                bbox=dict(boxstyle="round,pad=0.2", fc="#eff6ff", ec="#2563eb"))
    ax.set_title("(b) True Secondary 9-Tap Decisor Count vs 200G Chase BER", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Total Secondary 9-Tap Decisors N_sec = G·M_g·(k−1)  [W=32]")
    ax.set_ylabel("Post-Inner Hamming(68,60) Chase BER (×10⁻³)")
    ax.set_xlim(21, 68)
    ax.set_ylim(1.58, 3.10)
    ax.grid(True, alpha=0.28)
    ax.legend(fontsize=7.3, loc="upper right", framealpha=0.94)

    # Panel (c): Track 1 — CH3 112G KR (32.3 dB) Pre-FEC & RS-KP4 CER
    ax = axes[1, 0]
    for key, lbl, col, ls, mk, lw in [
        ("SB_DFE_NoCURE",       "8-FFE + 9-SB-DFE (No CURE)",             "#9ca3af", ":",  "x", 1.5),
        ("P01_CURE_44dec",      "8-FFE + Paper 01 (44 dec, 88 sq)",       "#6b7280", "--", "s", 1.9),
        ("MLSD_4st_15F",        "15-FFE + 4-state MLSD* (full trellis)",  "#dc2626", "-.", "*", 1.9),
        ("Prop_Compact_28dec",  "Proposed Compact (28 dec, -36.4%, 0sq)", "#2563eb", ":",  "P", 1.9),
        ("Prop_Balanced_36dec", "Proposed Balanced (36 dec, -18.2%, 0sq)","#059669", "-",  "o", 2.5),
        ("Prop_MaxPerf_64dec",  "Proposed Max-Perf (64 dec, 0sq)",        "#0f766e", "--", "D", 1.6),
    ]:
        ax.semilogy(res_ch3[key]["snr"], np.maximum(res_ch3[key]["pre_ber"], 1e-6),
                    color=col, linestyle=ls, marker=mk, linewidth=lw, markersize=5.2, label=f"Pre: {lbl}")
    for key, col, mk in [("P01_CURE_44dec", "#6b7280", "s"), ("MLSD_4st_15F", "#dc2626", "*"), ("Prop_Balanced_36dec", "#059669", "o")]:
        c_arr = np.array(res_ch3[key]["kp4_cer"])
        s_arr = np.array(res_ch3[key]["snr"])
        pos = c_arr > 0
        ax.semilogy(s_arr[pos], c_arr[pos], color=col, linestyle=":", marker=mk, markerfacecolor="white",
                    linewidth=1.3, markersize=5.8)
    cer_b38 = res_ch3["Prop_Balanced_36dec"]["kp4_cer"][3]
    cer_p38 = res_ch3["P01_CURE_44dec"]["kp4_cer"][3]
    cer_m38 = res_ch3["MLSD_4st_15F"]["kp4_cer"][3]
    ax.annotate(
        f"38 dB Balanced (36d, -18.2%):\nKP4 CER={cer_b38:.1e} vs P01 {cer_p38:.1e}\n"
        f"({cer_p38/max(cer_b38,1e-9):.1f}× vs P01, {cer_m38/max(cer_b38,1e-9):.1f}× vs MLSD*!)",
        xy=(38.0, cer_b38), xytext=(38.48, 4.5e-2), fontsize=7.6, fontweight="bold", color="#047857",
        arrowprops=dict(arrowstyle="->", color="#047857", lw=1.2),
        bbox=dict(boxstyle="round,pad=0.25", fc="#ecfdf5", ec="#059669"),
    )
    ax.set_title("(c) Track 1 — CH3 112G KR (32.3 dB): Pre-FEC & RS-KP4 CER", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Channel SNR (dB)")
    ax.set_ylabel("Pre-FEC BER (solid) / RS-KP4 CER (dotted)")
    ax.set_ylim(2e-5, 1.5)
    ax.grid(True, which="both", alpha=0.28)
    ax.legend(fontsize=7.2, loc="lower left", framealpha=0.94)

    # Panel (d): Circuit Implementation Details Sensitivity (Primary Balanced 36 dec)
    ax = axes[1, 1]
    base_in = far_tap_res[0]["inner_ber"] * 1e3
    labels_d = [
        "Ref: Float\n(taps+LLR)",
        "Far-taps\n4b [FRZ]",
        "Far-taps\nTrunc (5t)",
        "k=5\n(24d)",
        "k=6\n(30d)",
        "k=7 [FRZ]\n(36d)",
        "k=9\n(48d)",
        "LLR 5b\n[FRZ]",
        "LLR 4b",
    ]
    vals_d = [
        far_tap_res[0]["inner_ber"] * 1e3,
        [r for r in far_tap_res if r["bits"] == 4][0]["inner_ber"] * 1e3,
        [r for r in far_tap_res if r["bits"] == -1][0]["inner_ber"] * 1e3,
        [r for r in kwin_res if r["k_win"] == 5][0]["inner_ber"] * 1e3,
        [r for r in kwin_res if r["k_win"] == 6][0]["inner_ber"] * 1e3,
        [r for r in kwin_res if r["k_win"] == 7][0]["inner_ber"] * 1e3,
        [r for r in kwin_res if r["k_win"] == 9][0]["inner_ber"] * 1e3,
        [r for r in llr_q_res if r["bits"] == 5][0]["inner_ber"] * 1e3,
        [r for r in llr_q_res if r["bits"] == 4][0]["inner_ber"] * 1e3,
    ]
    colors_d = ["#4b5563", "#059669", "#f59e0b", "#dc2626", "#f59e0b", "#059669", "#0f766e", "#059669", "#60a5fa"]
    bars = ax.bar(range(len(labels_d)), vals_d, color=colors_d, alpha=0.88, edgecolor="#1f2937", linewidth=0.7)
    ax.axhline(base_in, color="#111827", linestyle="--", linewidth=1.2, alpha=0.7)
    for b, v in zip(bars, vals_d):
        ax.text(b.get_x() + b.get_width() / 2.0, v + 0.04, f"{v:.2f}", ha="center", va="bottom", fontsize=7.6, fontweight="bold")
    ax.set_xticks(range(len(labels_d)))
    ax.set_xticklabels(labels_d, fontsize=7.5)
    hl_8 = [r["primary_pre_ber"] for r in hlen_res if r["h_len"] == 8][0]
    hl_12 = [r["primary_pre_ber"] for r in hlen_res if r["h_len"] == 12][0]
    hl_16 = [r["primary_pre_ber"] for r in hlen_res if r["h_len"] == 16][0]
    ax.text(0.50, 0.87, f"Stateless SB-DFE h_len convergence:\nh=8: {hl_8:.2e} → h=12: {hl_12:.2e} → h=16: {hl_16:.2e}",
            transform=ax.transAxes, fontsize=7.5, color="#1f2937",
            bbox=dict(boxstyle="round,pad=0.25", fc="#f3f4f6", ec="#9ca3af"))
    ax.set_title("(d) Circuit Details Sensitivity (Balanced 36d, CH4 @ 38 dB)", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_ylabel("Post-Inner Hamming(68,60) Chase BER (×10⁻³)")
    ax.set_ylim(0, max(vals_d) * 1.24)
    ax.grid(True, axis="y", alpha=0.28)

    plt.tight_layout(w_pad=2.4, h_pad=2.2)
    fig_path = os.path.join(RESULTS_DIR, "phase2_arch_pareto_and_112g.png")
    plt.savefig(fig_path, dpi=160, bbox_inches="tight")
    plt.close()
    print(f"Saved Figure: {fig_path}")
    print(f"Total Phase 2.5 Architecture runtime: {time.time() - t_start:.1f}s")


if __name__ == "__main__":
    main()
