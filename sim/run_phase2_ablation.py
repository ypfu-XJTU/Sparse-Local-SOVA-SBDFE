"""
Phase 2.5 — Comprehensive 5-Level Algorithmic Ablation, Metric Study,
LLR Calibration Proof, and 200G/224G IEEE 802.3dj KR Waterfall Verification
(Refactored to O(1) LocalGroupSort + Unified Single-Formula Max-Log-MAP SOVA,
with Primary Balanced 6-eng / 36-dec [-18.2% vs Paper 01's 44 dec] + Compact 28-dec + Max-Perf 64-dec)
====================================================================================================
Generates:
  - results/phase2_ablation_200g.json
  - results/phase2_ablation_200g.png
"""

import json
import os
import time
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from channel import get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from baselines import gpu_channel_noise_ffe, run_9tap_sb_dfe_cure, run_4state_sb_mlsd_sova
from fec_eval import compute_pre_fec_metrics, encode_200g_cfec_tx, decode_200g_cfec_rx
from proposed_soft_sbdfe import run_proposed_soft_sbdfe, quantize_far_taps

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESULTS_DIR = os.path.join(REPO_ROOT, "results")
os.makedirs(RESULTS_DIR, exist_ok=True)


def _prop_llr_stats(tx_wire, rx_syms, llr_mag, guard=128):
    sl = slice(guard, len(tx_wire) - guard)
    err = (rx_syms[sl] != tx_wire[sl])
    prop = err & np.roll(err, 1)
    prop[0] = False
    if not np.any(prop):
        return {"n_prop": 0, "mean": 0.0, "pct_gt05": 0.0, "samples": np.array([], dtype=np.float32)}
    vals = llr_mag[sl][prop]
    return {
        "n_prop": int(len(vals)),
        "mean": float(np.mean(vals)),
        "pct_gt05": float(np.mean(vals > 0.5) * 100.0),
        "samples": vals,
    }


def _interp_snr_at_target(snrs, vals, target):
    snrs = np.asarray(snrs, dtype=float)
    vals = np.asarray(vals, dtype=float)
    for i in range(len(snrs) - 1):
        v0, v1 = vals[i], vals[i + 1]
        if v0 >= target >= v1 and v0 > 0 and v1 > 0:
            l0, l1, lt = np.log10(v0), np.log10(v1), np.log10(target)
            if abs(l0 - l1) < 1e-12:
                return float(snrs[i])
            return float(snrs[i] + (l0 - lt) / (l0 - l1) * (snrs[i + 1] - snrs[i]))
    return None


def main():
    t_start = time.time()
    N_INNER_CW = 65536  # 4,194,304 PAM-4 symbols = 8.39M bits / pt
    tx_b = encode_200g_cfec_tx(n_inner_cw=N_INNER_CW, inner_il=2, ci_en=True, seed=202620)
    tx_wire = tx_b["tx_wire_syms"]
    print(f"=== Phase 2.5 Ablation Suite ({len(tx_wire):,} PAM-4 syms = {2*len(tx_wire)/1e6:.2f}M bits / pt) ===")

    # ------------------------------------------------------------------
    # Part A: 5-Level Ablation Ladder on CH4_DJ_KR200G_31dB (36.5 .. 39.5 dB)
    # Primary Balanced Config: G=2, M_g=3, k=7 (6 eng = 36 sec dec, -18.2% vs Paper 01's 44!)
    # Plus Compact (G=2, M_g=2, k=8 = 28 dec, -36.4%) & Max-Perf (G=2, M_g=4, k=9 = 64 dec)
    # ------------------------------------------------------------------
    prof4 = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    snrs_ch4 = [36.5, 37.0, 37.5, 38.0, 38.5, 39.0, 39.5]
    methods_ch4 = [
        "P01_CURE_44dec_Naive",
        "Prop_L1_HardOnly",
        "Prop_L2_NaiveSlicer",
        "Prop_L3_RootJ0Only",
        "Prop_L4a_FullMagOnly",
        "Prop_Compact_28dec",
        "Prop_Balanced_36dec",
        "Prop_MaxPerf_64dec",
        "Prop_Balanced_15F",
        "SOVA_4st_15F",
    ]
    res_ch4 = {m: {"snr": [], "pre_ber": [], "inner_ber": [], "cer": [], "prop_gt05": [], "ovf_pct": []}
               for m in methods_ch4}
    hist_llr_38 = {}

    print("\n--- Part A: CH4_DJ_KR200G_31dB (31.4 dB @ 53.1 GHz) 5-Level Ablation & Hardware Family ---")
    for snr in snrs_ch4:
        seed = 51000 + int(round(snr * 10))
        c8 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], snr, n_ffe=8, n_dfe=9, b1_max=0.70)
        c15 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], snr, n_ffe=15, n_dfe=9, b1_max=0.70)
        cm = design_joint_optimal_pr1_mlsd(prof4["taps"], prof4["r_nn"], snr, n_ffe=15)
        q8 = quantize_far_taps(c8["dfe_taps"], 4, 4)
        q15 = quantize_far_taps(c15["dfe_taps"], 4, 4)

        y8 = gpu_channel_noise_ffe(tx_wire, prof4["taps"], prof4["g_noise"], snr, c8["w_ffe"], c8["delay"], 7, seed=seed)
        y15 = gpu_channel_noise_ffe(tx_wire, prof4["taps"], prof4["g_noise"], snr, c15["w_ffe"], c15["delay"], 7, seed=seed)
        ym = gpu_channel_noise_ffe(tx_wire, prof4["taps"], prof4["g_noise"], snr, cm["w_ffe"], cm["delay"], 7, seed=seed)

        sp1, mp1, sgp1, _ = run_9tap_sb_dfe_cure(y8, c8["dfe_taps"], alpha_th=0.25)
        sso, mso, sgso = run_4state_sb_mlsd_sova(ym, cm["alpha"])

        runs = {
            "P01_CURE_44dec_Naive": (sp1, mp1, sgp1, 0.0),
            "SOVA_4st_15F": (sso, mso, sgso, 0.0),
        }
        # 5-level ablation on Primary Balanced (G=2, M_g=3, k=7 = 36 sec dec)
        for key, smode in [
            ("Prop_L1_HardOnly", 0),
            ("Prop_L2_NaiveSlicer", 1),
            ("Prop_L3_RootJ0Only", 2),
            ("Prop_L4a_FullMagOnly", 3),
            ("Prop_Balanced_36dec", 4),
        ]:
            sp, mp, sgp, st = run_proposed_soft_sbdfe(
                y8, c8["dfe_taps"], alpha_th=0.45, k_win=7, W=32, h_len=16,
                G=2, M_g=3, metric_mode=4, soft_mode=smode, arb_mode=0, sec_taps_opt=q8
            )
            runs[key] = (sp, mp, sgp, float(st[2] / max(st[0], 1) * 100.0))

        # Compact (28 dec = -36.4%) & Max-Perf (64 dec) & 15-FFE Balanced
        for key, y_in, taps_in, q_in, Mg_c, kw_c in [
            ("Prop_Compact_28dec", y8, c8["dfe_taps"], q8, 2, 8),
            ("Prop_MaxPerf_64dec", y8, c8["dfe_taps"], q8, 4, 9),
            ("Prop_Balanced_15F",  y15, c15["dfe_taps"], q15, 3, 7),
        ]:
            sp, mp, sgp, st = run_proposed_soft_sbdfe(
                y_in, taps_in, alpha_th=0.45, k_win=kw_c, W=32, h_len=16,
                G=2, M_g=Mg_c, metric_mode=4, soft_mode=4, arb_mode=0, sec_taps_opt=q_in
            )
            runs[key] = (sp, mp, sgp, float(st[2] / max(st[0], 1) * 100.0))

        for m in methods_ch4:
            sp, mp, sgp, ovf = runs[m]
            pre = compute_pre_fec_metrics(tx_wire, sp)["ber"]
            cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
            pstat = _prop_llr_stats(tx_wire, sp, mp)
            res_ch4[m]["snr"].append(snr)
            res_ch4[m]["pre_ber"].append(pre)
            res_ch4[m]["inner_ber"].append(cf["post_inner_ber"])
            res_ch4[m]["cer"].append(cf["cer"])
            res_ch4[m]["prop_gt05"].append(pstat["pct_gt05"])
            res_ch4[m]["ovf_pct"].append(ovf)

            if abs(snr - 38.0) < 1e-6 and m in ("P01_CURE_44dec_Naive", "Prop_L3_RootJ0Only", "Prop_Balanced_36dec", "SOVA_4st_15F"):
                hist_llr_38[m] = {
                    "samples": pstat["samples"],
                    "mean": pstat["mean"],
                    "pct_gt05": pstat["pct_gt05"],
                    "n_prop": pstat["n_prop"],
                }

        print(
            f"  CH4 {snr:4.1f}dB | P01(44d): {res_ch4['P01_CURE_44dec_Naive']['inner_ber'][-1]:.2e} | "
            f"Cpt(28d): {res_ch4['Prop_Compact_28dec']['inner_ber'][-1]:.2e} | "
            f"Bal(36d): {res_ch4['Prop_Balanced_36dec']['inner_ber'][-1]:.2e} (CER={res_ch4['Prop_Balanced_36dec']['cer'][-1]:.2e}) | "
            f"Max(64d): {res_ch4['Prop_MaxPerf_64dec']['inner_ber'][-1]:.2e} (CER={res_ch4['Prop_MaxPerf_64dec']['cer'][-1]:.2e}) | "
            f"SOVA*: {res_ch4['SOVA_4st_15F']['inner_ber'][-1]:.2e}"
        )

    # ------------------------------------------------------------------
    # Part B: Hardest 224G KR Verification on CH5_DJ_KR224G_34dB (38.5 .. 42.0 dB)
    # ------------------------------------------------------------------
    prof5 = get_channel_profile("CH5_DJ_KR224G_34dB", use_ctle=True, colored_noise=True)
    snrs_ch5 = [38.5, 39.0, 39.5, 40.0, 40.5, 41.0, 41.5, 42.0]
    methods_ch5 = ["P01_CURE_44dec_Naive", "Prop_Compact_28dec", "Prop_Balanced_36dec", "Prop_MaxPerf_64dec", "SOVA_4st_15F"]
    res_ch5 = {m: {"snr": [], "pre_ber": [], "inner_ber": [], "cer": [], "prop_gt05": []} for m in methods_ch5}

    print("\n--- Part B: CH5_DJ_KR224G_34dB (33.6 dB @ 56 GHz) End-to-End 224G CFEC ---")
    for snr in snrs_ch5:
        seed = 52000 + int(round(snr * 10))
        c8 = design_mmse_ffe_dfe(prof5["taps"], prof5["r_nn"], snr, n_ffe=8, n_dfe=9, b1_max=0.70)
        cm = design_joint_optimal_pr1_mlsd(prof5["taps"], prof5["r_nn"], snr, n_ffe=15)
        q8 = quantize_far_taps(c8["dfe_taps"], 4, 4)

        y8 = gpu_channel_noise_ffe(tx_wire, prof5["taps"], prof5["g_noise"], snr, c8["w_ffe"], c8["delay"], 7, seed=seed)
        ym = gpu_channel_noise_ffe(tx_wire, prof5["taps"], prof5["g_noise"], snr, cm["w_ffe"], cm["delay"], 7, seed=seed)

        sp1, mp1, sgp1, _ = run_9tap_sb_dfe_cure(y8, c8["dfe_taps"], alpha_th=0.25)
        sp_c, mp_c, sgp_c, _ = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=8, G=2, M_g=2, metric_mode=4, soft_mode=4, sec_taps_opt=q8)
        sp_b, mp_b, sgp_b, _ = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=7, G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8)
        sp_m, mp_m, sgp_m, _ = run_proposed_soft_sbdfe(y8, c8["dfe_taps"], alpha_th=0.45, k_win=9, G=2, M_g=4, metric_mode=4, soft_mode=4, sec_taps_opt=q8)
        sso, mso, sgso = run_4state_sb_mlsd_sova(ym, cm["alpha"])

        for m, (sp, mp, sgp) in [
            ("P01_CURE_44dec_Naive", (sp1, mp1, sgp1)),
            ("Prop_Compact_28dec",   (sp_c, mp_c, sgp_c)),
            ("Prop_Balanced_36dec",  (sp_b, mp_b, sgp_b)),
            ("Prop_MaxPerf_64dec",   (sp_m, mp_m, sgp_m)),
            ("SOVA_4st_15F",         (sso, mso, sgso)),
        ]:
            pre = compute_pre_fec_metrics(tx_wire, sp)["ber"]
            cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
            pstat = _prop_llr_stats(tx_wire, sp, mp)
            res_ch5[m]["snr"].append(snr)
            res_ch5[m]["pre_ber"].append(pre)
            res_ch5[m]["inner_ber"].append(cf["post_inner_ber"])
            res_ch5[m]["cer"].append(cf["cer"])
            res_ch5[m]["prop_gt05"].append(pstat["pct_gt05"])

        print(
            f"  CH5 {snr:4.1f}dB | P01(44d): {res_ch5['P01_CURE_44dec_Naive']['inner_ber'][-1]:.2e} | "
            f"Cpt(28d): {res_ch5['Prop_Compact_28dec']['inner_ber'][-1]:.2e} | "
            f"Bal(36d): {res_ch5['Prop_Balanced_36dec']['inner_ber'][-1]:.2e} (CER={res_ch5['Prop_Balanced_36dec']['cer'][-1]:.2e}) | "
            f"Max(64d): {res_ch5['Prop_MaxPerf_64dec']['inner_ber'][-1]:.2e} | "
            f"SOVA*: {res_ch5['SOVA_4st_15F']['inner_ber'][-1]:.2e}"
        )

    # ------------------------------------------------------------------
    # Part D: Metric Comparison & alpha_th Sweep on Primary Balanced (36 dec, CH4 @ 38.0 dB)
    # ------------------------------------------------------------------
    print("\n--- Part D: Metric & alpha_th Sensitivity (Primary Balanced 6 eng / 36 dec, CH4 @ 38.0 dB) ---")
    c8_38 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], 38.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    q8_38 = quantize_far_taps(c8_38["dfe_taps"], 4, 4)
    y8_38 = gpu_channel_noise_ffe(tx_wire, prof4["taps"], prof4["g_noise"], 38.0, c8_38["w_ffe"], c8_38["delay"], 7, seed=51380)

    metric_study = []
    for label, mm, gam, use_q in [
        ("Exact L2 (float mult)", 0, 0.50, False),
        ("Shift-Add PWL-Quad (0 mult, 0 ROM)", 4, 0.50, False),
        ("Shift-Add PWL-Quad + 4b far-taps", 4, 0.50, True),
        ("6-bit e^2 LUT (64x8b, 0 mult)", 3, 0.50, True),
        ("5-bit e^2 LUT (32x8b, 0 mult)", 2, 0.50, True),
        ("Pure L1 (gamma=0.35)", 1, 0.35, True),
        ("Pure L1 (gamma=0.50)", 1, 0.50, True),
        ("Pure L1 (gamma=0.65)", 1, 0.65, True),
    ]:
        sp, mp, sgp, _ = run_proposed_soft_sbdfe(
            y8_38, c8_38["dfe_taps"], alpha_th=0.45, k_win=7, W=32, h_len=16,
            G=2, M_g=3, metric_mode=mm, gamma=gam, soft_mode=4,
            sec_taps_opt=(q8_38 if use_q else np.empty(0, dtype=np.float64))
        )
        pre = compute_pre_fec_metrics(tx_wire, sp)["ber"]
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        pstat = _prop_llr_stats(tx_wire, sp, mp)
        rec = {
            "label": label, "metric_mode": mm, "gamma": gam, "far_4b": use_q,
            "pre_ber": pre, "inner_ber": cf["post_inner_ber"], "cer": cf["cer"],
            "prop_gt05": pstat["pct_gt05"],
        }
        metric_study.append(rec)
        print(f"  {label:38s}: Pre={pre:.2e} | Inner={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e} | prop>0.5={pstat['pct_gt05']:4.1f}%")

    ath_sweep = []
    for ath in [0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55]:
        sp, mp, sgp, st = run_proposed_soft_sbdfe(
            y8_38, c8_38["dfe_taps"], alpha_th=ath, k_win=7, W=32, h_len=16,
            G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8_38
        )
        pre = compute_pre_fec_metrics(tx_wire, sp)["ber"]
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        ovf = float(st[2] / max(st[0], 1) * 100.0)
        act_pct = float(st[0] / max(st[5], 1) * 100.0)
        ath_sweep.append({
            "alpha_th": ath, "pre_ber": pre, "inner_ber": cf["post_inner_ber"],
            "cer": cf["cer"], "ovf_pct": ovf, "act_pct": act_pct,
        })
        print(f"  alpha_th={ath:.2f}: act={act_pct:4.1f}% | ovf={ovf:4.1f}% | Pre={pre:.2e} | Inner={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e}")

    # Compute exact SNR crossings at Inner BER = 1e-3
    summary_gains = {}
    for ch_name, d in [("CH4", res_ch4), ("CH5", res_ch5)]:
        s_p01 = _interp_snr_at_target(d["P01_CURE_44dec_Naive"]["snr"], d["P01_CURE_44dec_Naive"]["inner_ber"], 1e-3)
        s_cpt = _interp_snr_at_target(d["Prop_Compact_28dec"]["snr"], d["Prop_Compact_28dec"]["inner_ber"], 1e-3)
        s_bal = _interp_snr_at_target(d["Prop_Balanced_36dec"]["snr"], d["Prop_Balanced_36dec"]["inner_ber"], 1e-3)
        s_max = _interp_snr_at_target(d["Prop_MaxPerf_64dec"]["snr"], d["Prop_MaxPerf_64dec"]["inner_ber"], 1e-3)
        s_so = _interp_snr_at_target(d["SOVA_4st_15F"]["snr"], d["SOVA_4st_15F"]["inner_ber"], 1e-3)
        summary_gains[ch_name] = {
            "snr_1e3_P01_44dec": s_p01,
            "snr_1e3_Compact_28dec": s_cpt,
            "snr_1e3_Balanced_36dec": s_bal,
            "snr_1e3_MaxPerf_64dec": s_max,
            "snr_1e3_SOVA_15F": s_so,
            "gain_Compact_vs_P01_dB": (s_p01 - s_cpt) if (s_p01 and s_cpt) else None,
            "gain_Balanced_vs_P01_dB": (s_p01 - s_bal) if (s_p01 and s_bal) else None,
            "gain_MaxPerf_vs_P01_dB": (s_p01 - s_max) if (s_p01 and s_max) else None,
            "gap_Balanced_to_SOVA_dB": (s_bal - s_so) if (s_bal and s_so) else None,
            "gap_MaxPerf_to_SOVA_dB": (s_max - s_so) if (s_max and s_so) else None,
        }
        print(f"\n  [{ch_name} @ Inner Chase BER = 1e-3]")
        print(f"    Paper 01 (44 dec, 88 sq)       : {s_p01:.3f} dB")
        print(f"    Compact  (28 dec [-36.4%], 0sq): {s_cpt:.3f} dB (+{s_p01 - s_cpt:.2f} dB vs P01)")
        print(f"    Balanced (36 dec [-18.2%], 0sq): {s_bal:.3f} dB (+{s_p01 - s_bal:.2f} dB vs P01, gap to SOVA*={s_bal - s_so:.2f} dB)")
        print(f"    Max-Perf (64 dec [+45.5%], 0sq): {s_max:.3f} dB (+{s_p01 - s_max:.2f} dB vs P01, gap to SOVA*={s_max - s_so:.2f} dB)")
        print(f"    4-st SOVA* (15F)               : {s_so:.3f} dB")

    out_json = {
        "n_symbols_per_pt": int(len(tx_wire)),
        "architecture_version": "Phase2.5_O1_LocalGroupSort_UnifiedSOVA",
        "primary_balanced": {"G": 2, "M_g": 3, "k_win": 7, "n_engines": 6, "n_sec_decisors": 36, "vs_paper01_decisors_pct": -18.2},
        "compact_option":   {"G": 2, "M_g": 2, "k_win": 8, "n_engines": 4, "n_sec_decisors": 28, "vs_paper01_decisors_pct": -36.4},
        "maxperf_option":   {"G": 2, "M_g": 4, "k_win": 9, "n_engines": 8, "n_sec_decisors": 64, "vs_paper01_decisors_pct": +45.5},
        "ch4_ablation": res_ch4,
        "ch5_224g": res_ch5,
        "metric_study_ch4_38dB": metric_study,
        "alpha_th_sweep_ch4_38dB": ath_sweep,
        "llr_before_after_ch4_38dB": {
            k: {"mean": v["mean"], "pct_gt05": v["pct_gt05"], "n_prop": v["n_prop"]}
            for k, v in hist_llr_38.items()
        },
        "snr_summary_inner_1e-3": summary_gains,
    }
    json_path = os.path.join(RESULTS_DIR, "phase2_ablation_200g.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(out_json, f, indent=2)
    print(f"\nSaved JSON: {json_path}")

    # ------------------------------------------------------------------
    # Plot 4-Panel Publication-Quality Phase 2.5 Ablation Figure
    # ------------------------------------------------------------------
    fig, axes = plt.subplots(2, 2, figsize=(14.6, 10.2), dpi=160)
    plt.rcParams["font.size"] = 9.5

    # Panel (a): CH4 200G KR — 5-Level Soft-Output Ablation & Parameterized Hardware Family
    ax = axes[0, 0]
    styles_a = [
        ("P01_CURE_44dec_Naive", "Paper 01 CURE (44 dec, 88 sq, Naive)", "#6b7280", "--", "s", 1.8),
        ("Prop_L1_HardOnly",     "L1: Balanced (36 dec) Hard-Only",       "#9ca3af", ":",  "x", 1.5),
        ("Prop_L2_NaiveSlicer",  "L2: Balanced (36 dec) Naive Slicer",    "#d97706", "-.", "^", 1.6),
        ("Prop_L3_RootJ0Only",   "L3: Balanced (36 dec) Root j=0 Only",   "#ea580c", "--", "v", 1.6),
        ("Prop_L4a_FullMagOnly", "L4a: Balanced (36 dec) Mag-Only",       "#2563eb", "-.", "d", 1.7),
        ("Prop_Compact_28dec",   "Proposed Compact (28 dec, -36.4%)",     "#10b981", ":",  "P", 1.9),
        ("Prop_Balanced_36dec",  "Proposed Balanced (36 dec, -18.2%) ★",  "#059669", "-",  "o", 2.6),
        ("Prop_MaxPerf_64dec",   "Proposed Max-Perf (64 dec, +45.5%)",    "#0f766e", "--", "D", 1.8),
        ("SOVA_4st_15F",         "L5: 15-FFE + 4-st SOVA* (Ceiling)",     "#dc2626", "-",  "*", 2.2),
    ]
    for key, lbl, col, ls, mk, lw in styles_a:
        y = np.maximum(np.array(res_ch4[key]["inner_ber"]), 1e-6)
        ax.semilogy(res_ch4[key]["snr"], y, color=col, linestyle=ls, marker=mk, linewidth=lw, markersize=5.2, label=lbl)
    ax.axhline(1e-3, color="#111827", linestyle=":", linewidth=1.1, alpha=0.7)
    ax.text(36.55, 1.18e-3, "KP4-free cliff (~1e-3)", fontsize=8.0, color="#111827")
    gb4 = summary_gains["CH4"]["gain_Balanced_vs_P01_dB"]
    gm4 = summary_gains["CH4"]["gain_MaxPerf_vs_P01_dB"]
    if gb4 is not None:
        ax.annotate(f"Balanced (36 dec, -18.2%): +{gb4:.2f} dB\nMax-Perf (64 dec): +{gm4:.2f} dB vs P01",
                    xy=(summary_gains["CH4"]["snr_1e3_Balanced_36dec"], 1e-3),
                    xytext=(38.05, 3.6e-3), fontsize=8.0, fontweight="bold", color="#047857",
                    arrowprops=dict(arrowstyle="->", color="#047857", lw=1.4),
                    bbox=dict(boxstyle="round,pad=0.3", fc="#ecfdf5", ec="#059669", lw=1.0))
    ax.set_title("(a) CH4 200G KR (31.4 dB): 5-Level Unified SOVA Ablation", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Channel SNR (dB)")
    ax.set_ylabel("Post-Inner Hamming(68,60) Chase BER")
    ax.set_ylim(2e-5, 3.5e-2)
    ax.grid(True, which="both", alpha=0.28)
    ax.legend(fontsize=7.3, loc="lower left", framealpha=0.94)

    # Panel (b): CH4 (200G) & CH5 (224G) End-to-End Post-KP4 CER Waterfall
    ax = axes[0, 1]
    cer_floor = 2e-4
    for ch_lbl, d, m_off in [("CH4 200G", res_ch4, 0), ("CH5 224G", res_ch5, 1)]:
        ls_ch = "-" if m_off == 0 else "--"
        for key, name_s, col, mk in [
            ("P01_CURE_44dec_Naive", "Paper 01 (44d, 88sq)", "#6b7280", "s"),
            ("Prop_Balanced_36dec",  "Balanced (36d, 0sq)",  "#059669", "o"),
            ("Prop_MaxPerf_64dec",   "Max-Perf (64d, 0sq)",  "#0d9488", "D"),
            ("SOVA_4st_15F",         "4-st SOVA* (15F)",     "#dc2626", "*"),
        ]:
            vals = np.array(d[key]["cer"])
            pos = vals > 0
            snrs = np.array(d[key]["snr"])
            ax.semilogy(snrs[pos], vals[pos], color=col, linestyle=ls_ch, marker=mk,
                        linewidth=2.1 if "Balanced" in key else 1.5, markersize=5.2,
                        label=f"{ch_lbl}: {name_s}")
            z_idx = np.where(~pos)[0]
            if len(z_idx) > 0:
                ax.semilogy([snrs[z_idx[0]]], [cer_floor], color=col, marker=mk,
                            markerfacecolor="white", markersize=6.5, linestyle="none")
    ax.axhline(cer_floor, color="#9ca3af", linestyle=":", linewidth=1.0)
    ax.text(40.45, cer_floor * 1.18, "0 errors observed\n(open markers)", fontsize=7.5, color="#4b5563")
    gb5 = summary_gains["CH5"]["gain_Balanced_vs_P01_dB"]
    if gb5 is not None:
        ax.annotate(f"CH5 Balanced (36d):\n+{gb5:.2f} dB vs Paper 01",
                    xy=(40.5, res_ch5["Prop_Balanced_36dec"]["cer"][4]),
                    xytext=(40.85, 3.0e-2), fontsize=7.9, fontweight="bold", color="#047857",
                    arrowprops=dict(arrowstyle="->", color="#047857", lw=1.3),
                    bbox=dict(boxstyle="round,pad=0.25", fc="#ecfdf5", ec="#059669"))
    ax.set_title("(b) End-to-End 200G (CH4) & 224G (CH5) Post-KP4 CER", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Channel SNR (dB)")
    ax.set_ylabel("Outer RS-KP4(544,514) Codeword Error Rate (CER)")
    ax.set_ylim(1.2e-4, 1.8)
    ax.grid(True, which="both", alpha=0.28)
    ax.legend(fontsize=7.1, loc="lower left", ncol=2, framealpha=0.94)

    # Panel (c): Before vs After Over-Confident Wrong LLR Distribution (CH4 @ 38 dB)
    ax = axes[1, 0]
    bins = np.linspace(0.0, 1.5, 31)
    for key, lbl, col, alpha_f, lw in [
        ("P01_CURE_44dec_Naive", "Before: Paper 01 Naive (44 dec)",    "#ef4444", 0.30, 1.8),
        ("Prop_L3_RootJ0Only",   "Ablation: Root j=0 Only (36 dec)",   "#f59e0b", 0.22, 1.6),
        ("Prop_Balanced_36dec",  "After: Balanced Unified SOVA (36d)", "#059669", 0.42, 2.3),
        ("SOVA_4st_15F",         "Ceiling: 15-FFE + 4-st SOVA*",       "#2563eb", 0.22, 1.8),
    ]:
        info = hist_llr_38[key]
        s_clip = np.clip(info["samples"], 0.0, 1.499)
        ax.hist(s_clip, bins=bins, density=True, color=col, alpha=alpha_f, edgecolor=col, linewidth=lw,
                label=f"{lbl} ({info['pct_gt05']:.1f}% > 0.5)")
    ax.axvline(0.5, color="#111827", linestyle="--", linewidth=1.4)
    ax.text(0.54, ax.get_ylim()[1] * 0.48, "Over-Confident\nWrong LLR Zone\n(|LLR| > 0.5)", fontsize=8.4,
            fontweight="bold", color="#b91c1c",
            bbox=dict(boxstyle="round,pad=0.25", fc="#fef2f2", ec="#ef4444", alpha=0.88))
    ax.set_title("(c) Burst-Propagated Error LLR: Before vs After (CH4 @ 38 dB)", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Output Soft LLR Magnitude |L| of Burst-Propagated Error Symbols")
    ax.set_ylabel("Probability Density")
    ax.set_xlim(0.0, 1.5)
    ax.grid(True, alpha=0.28)
    ax.legend(fontsize=7.6, loc="upper right", framealpha=0.94)

    # Panel (d): Branch Metric Comparison & alpha_th Robustness (Balanced 36 dec)
    ax = axes[1, 1]
    aths = [r["alpha_th"] for r in ath_sweep]
    in_bers = [r["inner_ber"] * 1e3 for r in ath_sweep]
    pre_bers = [r["pre_ber"] * 1e3 for r in ath_sweep]
    ovfs = [r["ovf_pct"] for r in ath_sweep]

    ax.plot(aths, in_bers, "o-", color="#059669", linewidth=2.3, markersize=6, label="Inner Chase BER (×1e-3, PWL-Quad)")
    ax.plot(aths, pre_bers, "s--", color="#2563eb", linewidth=1.8, markersize=5, label="Pre-FEC BER (×1e-3, PWL-Quad)")
    m_l2 = [r for r in metric_study if r["metric_mode"] == 0][0]["inner_ber"] * 1e3
    m_lut5 = [r for r in metric_study if r["metric_mode"] == 2][0]["inner_ber"] * 1e3
    m_l1 = [r for r in metric_study if r["metric_mode"] == 1 and abs(r["gamma"] - 0.5) < 1e-6][0]["inner_ber"] * 1e3
    ax.scatter([0.45], [m_l2], color="#111827", marker="*", s=110, zorder=6, label=f"Exact L2 ceiling ({m_l2:.2f}e-3)")
    ax.scatter([0.45], [m_lut5], color="#7c3aed", marker="D", s=55, zorder=6, label=f"5-bit e² LUT ({m_lut5:.2f}e-3)")
    ax.scatter([0.45], [m_l1], color="#dc2626", marker="X", s=85, zorder=6, label=f"Pure L1 γ=0.5 ({m_l1:.2f}e-3)")
    ax.axvline(0.45, color="#059669", linestyle=":", linewidth=1.3, alpha=0.8)

    ax2 = ax.twinx()
    ax2.plot(aths, ovfs, "^:", color="#d97706", linewidth=1.6, markersize=5.5, label="Pool Overflow % (G=2, M_g=3)")
    ax2.set_ylabel("Engine Pool Overflow Rate (%)", color="#b45309")
    ax2.tick_params(axis="y", labelcolor="#b45309")
    ax2.set_ylim(0, 26)

    ax.set_title("(d) Zero-Mult PWL-Quad vs L2/LUT/L1 & α_th (Balanced 36d)", fontsize=10.5, fontweight="bold", pad=8)
    ax.set_xlabel("Uncertainty Trigger Threshold α_th")
    ax.set_ylabel("BER (×10⁻³)")
    ax.set_ylim(1.5, 5.5)
    ax.grid(True, alpha=0.28)
    h1, lb1 = ax.get_legend_handles_labels()
    h2, lb2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, lb1 + lb2, fontsize=7.3, loc="upper left", framealpha=0.94)

    plt.tight_layout(w_pad=2.4, h_pad=2.2)
    fig_path = os.path.join(RESULTS_DIR, "phase2_ablation_200g.png")
    plt.savefig(fig_path, dpi=160, bbox_inches="tight")
    plt.close()
    print(f"Saved Figure: {fig_path}")
    print(f"Total Phase 2.5 Ablation runtime: {time.time() - t_start:.1f}s")


if __name__ == "__main__":
    main()
