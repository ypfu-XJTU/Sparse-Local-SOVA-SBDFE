"""
Phase 1 Full IEEE 802.3ck (112G) & IEEE 802.3dj (200G/224G) Strong-Baseline Benchmark Suite
============================================================================================
Evaluates ALL 4 strong baselines under strict IEEE 802.3ck/dj COM physical modeling:
  - Full 26-tap IEEE .s4p SBR (NEVER truncated to 9 taps -> exposes real residual long-tail ISI)
  - IEEE COM CTLE + exact 33-tap CTLE+AFE colored noise filtering + 7-bit ADC quantization
  - Jointly optimal MMSE (w_FFE*, alpha*) for 4-state MLSD/SOVA (zero strawman weakening)
  - Strict dual-track FEC separation:
      Track 1 (112G 802.3ck KR): RS-KP4(544,514) 2x IL, testing BOTH Precoding OFF & ON
      Track 2 (200G/224G 802.3dj KR): Hamming(68,60) Soft Chase (Q=6, N_TP=42) + 2x inner IL
              + ConvInterleaver(P=4,D=2) + RS-KP4(544,514) 2x IL, strictly Precoding OFF
"""

import json
import os
import time
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from channel import (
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
    precode_tx_syms,
    precode_rx_syms,
    eval_kp4_rs_fec,
    encode_200g_cfec_tx,
    decode_200g_cfec_rx,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RES_DIR = os.path.join(REPO_ROOT, "results")


def run_track1_112g(channel_id: str, snr_list: list, n_ffe_sbdfe: int = 8,
                    b1_max: float = 0.70, alpha_th: float = 0.25,
                    adc_bits: int = 7, h_len: int = 16, n_syms: int = 4_194_304):
    """
    Track 1 (112G IEEE 802.3ck KR): Full 26-tap SBR + CTLE + Colored Noise + 7-bit ADC.
    Uses standard IEEE COM DFE stability cap b1_max=0.70 and n_ffe_sbdfe taps (8-tap FFE,
    still 47% fewer FFE taps than 15-tap MLSD/SOVA).
    Evaluates Pre-FEC BER, Burst stats, and RS-KP4 (2x IL) for BOTH Precoding OFF and ON.
    """
    prof = get_channel_profile(channel_id, use_ctle=True, colored_noise=True)
    print(f"\n=== Track 1 (112G 802.3ck): {channel_id} (IL={prof['il_nyq_db']}dB, CTLE={prof['ctle_dc_db']}dB, FFE={n_ffe_sbdfe}t, b1<={b1_max}) ===")

    res = {
        "channel_id": channel_id,
        "il_nyq_db": prof["il_nyq_db"],
        "ctle_dc_db": prof["ctle_dc_db"],
        "n_ffe_sbdfe": n_ffe_sbdfe,
        "b1_max": b1_max,
        "snr_db": snr_list,
        "pre_ber": {"1dfe": [], "sbdfe": [], "cure": [], "mlsd": []},
        "kp4_off_ber": {"1dfe": [], "sbdfe": [], "cure": [], "mlsd": []},
        "kp4_off_cer": {"1dfe": [], "sbdfe": [], "cure": [], "mlsd": []},
        "kp4_on_ber": {"1dfe": [], "sbdfe": [], "cure": [], "mlsd": []},
        "kp4_on_cer": {"1dfe": [], "sbdfe": [], "cure": [], "mlsd": []},
        "epf": {"sbdfe": [], "cure": [], "mlsd": []},
        "cure_act_pct": [],
        "cure_inhib_pct": [],
        "cure_false_alarm_pct": [],
        "alpha_mlsd": [],
        "burst_mid": None,
    }

    mid_idx = len(snr_list) // 2
    rng = np.random.default_rng(202601)
    tx_info_syms = rng.integers(0, 4, size=n_syms, dtype=np.int8)
    tx_info_bits = pam4_syms_to_bits(tx_info_syms)
    tx_prec_wire = precode_tx_syms(tx_info_syms)
    tx_wire_bits = pam4_syms_to_bits(tx_prec_wire)
    sl_b = slice(128, 2 * (n_syms - 64))

    for s_idx, snr_db in enumerate(snr_list):
        c9 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=n_ffe_sbdfe, n_dfe=9, b1_max=b1_max)
        c1 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=15, n_dfe=1, b1_max=b1_max)
        cm = design_joint_optimal_pr1_mlsd(prof["taps"], prof["r_nn"], snr_db, n_ffe=15)

        seed = 30000 + s_idx
        y9 = gpu_channel_noise_ffe(tx_prec_wire, prof["taps"], prof["g_noise"], snr_db,
                                   c9["w_ffe"], c9["delay"], adc_bits=adc_bits, seed=seed)
        y1 = gpu_channel_noise_ffe(tx_prec_wire, prof["taps"], prof["g_noise"], snr_db,
                                   c1["w_ffe"], c1["delay"], adc_bits=adc_bits, seed=seed)
        ym = gpu_channel_noise_ffe(tx_prec_wire, prof["taps"], prof["g_noise"], snr_db,
                                   cm["w_ffe"], cm["delay"], adc_bits=adc_bits, seed=seed)

        s1, _, _ = run_1tap_dfe(y1, c1["dfe_taps"][0])
        s2, _, _ = run_9tap_sb_dfe(y9, c9["dfe_taps"], h_len=h_len)
        s3, _, _, st3 = run_9tap_sb_dfe_cure(y9, c9["dfe_taps"], alpha_th=alpha_th, h_len=h_len)
        s4, _, _ = run_4state_sb_mlsd_sova(ym, cm["alpha"])

        eq_map = {"1dfe": s1, "sbdfe": s2, "cure": s3, "mlsd": s4}
        b_hist_store = {}

        for name, shat in eq_map.items():
            m_pre = compute_pre_fec_metrics(tx_prec_wire, shat)
            res["pre_ber"][name].append(m_pre["ber"])
            if name in res["epf"]:
                res["epf"][name].append(m_pre["epf"])
            if s_idx == mid_idx and name in ("sbdfe", "cure", "mlsd"):
                b_hist_store[name] = m_pre["burst_hist"].tolist()

            # KP4 Precoding OFF
            rx_off_bits = pam4_syms_to_bits(shat)[sl_b]
            k_off = eval_kp4_rs_fec(tx_wire_bits[sl_b], rx_off_bits, n_interleave=2)
            res["kp4_off_ber"][name].append(k_off["post_ber"])
            res["kp4_off_cer"][name].append(k_off["cer"])

            # KP4 Precoding ON (1+D mod-4 decode)
            rx_on_syms = precode_rx_syms(shat)
            rx_on_bits = pam4_syms_to_bits(rx_on_syms)[sl_b]
            k_on = eval_kp4_rs_fec(tx_info_bits[sl_b], rx_on_bits, n_interleave=2)
            res["kp4_on_ber"][name].append(k_on["post_ber"])
            res["kp4_on_cer"][name].append(k_on["cer"])

        act = float(st3[1] / max(st3[4], 1) * 100.0)
        inh = float(st3[2] / max(st3[0], 1) * 100.0)
        fa = float((1.0 - st3[3] / max(st3[1], 1)) * 100.0)
        res["cure_act_pct"].append(act)
        res["cure_inhib_pct"].append(inh)
        res["cure_false_alarm_pct"].append(fa)
        res["alpha_mlsd"].append(cm["alpha"])

        if s_idx == mid_idx:
            res["burst_mid"] = {"snr_db": snr_db, "n_syms": n_syms - 128, **b_hist_store}

        print(
            f"  SNR={snr_db:4.1f}dB | Pre: SB={res['pre_ber']['sbdfe'][-1]:.2e}, CURE={res['pre_ber']['cure'][-1]:.2e}, MLSD*(a={cm['alpha']:.2f})={res['pre_ber']['mlsd'][-1]:.2e} | "
            f"KP4-OFF CER: SB={res['kp4_off_cer']['sbdfe'][-1]:.2e}, CURE={res['kp4_off_cer']['cure'][-1]:.2e}, MLSD={res['kp4_off_cer']['mlsd'][-1]:.2e} | "
            f"KP4-ON CER: SB={res['kp4_on_cer']['sbdfe'][-1]:.2e}, CURE={res['kp4_on_cer']['cure'][-1]:.2e} | "
            f"act={act:4.2f}%, inhib={inh:4.1f}%, FA={fa:4.1f}%"
        )

    return res


def run_track2_200g(channel_id: str, snr_list: list, n_ffe_sbdfe: int = 8,
                    b1_max: float = 0.70, alpha_th: float = 0.25,
                    adc_bits: int = 7, h_len: int = 16, n_inner_cw: int = 65536):
    """
    Track 2 (200G/224G IEEE 802.3dj KR, strictly Precoding OFF):
    Full 26-tap SBR + CTLE + Colored Noise + 7-bit ADC ->
    Hamming(68,60) Soft Chase (Q=6, N_TP=42) + 2x inner IL + CI(P=4,D=2) + RS-KP4(2x IL).
    """
    prof = get_channel_profile(channel_id, use_ctle=True, colored_noise=True)
    n_syms = n_inner_cw * 64  # 4,194,304 symbols = 8.39M bits
    print(f"\n=== Track 2 (200G 802.3dj CFEC): {channel_id} (IL={prof['il_nyq_db']}dB, CTLE={prof['ctle_dc_db']}dB, FFE={n_ffe_sbdfe}t, b1<={b1_max}) ===")

    tx_b = encode_200g_cfec_tx(n_inner_cw=n_inner_cw, inner_il=2, ci_en=True, seed=202602)
    tx_wire = tx_b["tx_wire_syms"]

    res = {
        "channel_id": channel_id,
        "il_nyq_db": prof["il_nyq_db"],
        "ctle_dc_db": prof["ctle_dc_db"],
        "n_ffe_sbdfe": n_ffe_sbdfe,
        "b1_max": b1_max,
        "snr_db": snr_list,
        "pre_ber": {"1dfe": [], "sbdfe": [], "cure": [], "sova": []},
        "inner_ber": {"1dfe": [], "sbdfe": [], "cure": [], "sova": []},
        "cfec_ber": {"1dfe": [], "sbdfe": [], "cure": [], "sova": []},
        "cfec_cer": {"1dfe": [], "sbdfe": [], "cure": [], "sova": []},
        "cure_act_pct": [],
        "cure_inhib_pct": [],
        "alpha_sova": [],
        "overconf_diag": None,
    }

    mid_idx = len(snr_list) // 2

    for s_idx, snr_db in enumerate(snr_list):
        c9 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=n_ffe_sbdfe, n_dfe=9, b1_max=b1_max)
        c1 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=15, n_dfe=1, b1_max=b1_max)
        cm = design_joint_optimal_pr1_mlsd(prof["taps"], prof["r_nn"], snr_db, n_ffe=15)

        seed = 40000 + s_idx
        y9 = gpu_channel_noise_ffe(tx_wire, prof["taps"], prof["g_noise"], snr_db,
                                   c9["w_ffe"], c9["delay"], adc_bits=adc_bits, seed=seed)
        y1 = gpu_channel_noise_ffe(tx_wire, prof["taps"], prof["g_noise"], snr_db,
                                   c1["w_ffe"], c1["delay"], adc_bits=adc_bits, seed=seed)
        ym = gpu_channel_noise_ffe(tx_wire, prof["taps"], prof["g_noise"], snr_db,
                                   cm["w_ffe"], cm["delay"], adc_bits=adc_bits, seed=seed)

        s1, m1, sg1 = run_1tap_dfe(y1, c1["dfe_taps"][0])
        s2, m2, sg2 = run_9tap_sb_dfe(y9, c9["dfe_taps"], h_len=h_len)
        s3, m3, sg3, st3 = run_9tap_sb_dfe_cure(y9, c9["dfe_taps"], alpha_th=alpha_th, h_len=h_len)
        s4, m4, sg4 = run_4state_sb_mlsd_sova(ym, cm["alpha"])

        eq_items = [
            ("1dfe", s1, m1, sg1),
            ("sbdfe", s2, m2, sg2),
            ("cure", s3, m3, sg3),
            ("sova", s4, m4, sg4),
        ]

        for name, shat, lmag, lsign in eq_items:
            m_pre = compute_pre_fec_metrics(tx_wire, shat)
            cf = decode_200g_cfec_rx(tx_b, shat, lmag, lsign, kp4_il=2, llr_bits=5, llr_clip=2.0)
            res["pre_ber"][name].append(m_pre["ber"])
            res["inner_ber"][name].append(cf["post_inner_ber"])
            res["cfec_ber"][name].append(cf["post_ber"])
            res["cfec_cer"][name].append(cf["cer"])

        act = float(st3[1] / max(st3[4], 1) * 100.0)
        inh = float(st3[2] / max(st3[0], 1) * 100.0)
        res["cure_act_pct"].append(act)
        res["cure_inhib_pct"].append(inh)
        res["alpha_sova"].append(cm["alpha"])

        # Phase-2-prep Over-Confident Wrong LLR diagnostic at mid SNR
        if s_idx == mid_idx:
            sl = slice(128, n_syms - 128)
            err_sb = (s2[sl] != tx_wire[sl])
            err_cu = (s3[sl] != tx_wire[sl])
            err_so = (s4[sl] != tx_wire[sl])

            # Propagated errors = error immediately following a previous error
            prop_sb = err_sb & np.roll(err_sb, 1)
            iso_sb = err_sb & (~np.roll(err_sb, 1)) & (~np.roll(err_sb, -1))
            prop_cu = err_cu & np.roll(err_cu, 1)
            iso_cu = err_cu & (~np.roll(err_cu, 1)) & (~np.roll(err_cu, -1))

            m_sb_sl = m2[sl]
            m_cu_sl = m3[sl]
            m_so_sl = m4[sl]

            # Histograms of LLR magnitude (0..2.0) for plotting
            bins = np.linspace(0.0, 1.5, 31)
            h_corr, _ = np.histogram(m_cu_sl[~err_cu], bins=bins, density=True)
            h_iso, _ = np.histogram(m_cu_sl[iso_cu], bins=bins, density=True)
            h_prop, _ = np.histogram(m_cu_sl[prop_cu], bins=bins, density=True)
            h_sova_err, _ = np.histogram(m_so_sl[err_so], bins=bins, density=True)

            res["overconf_diag"] = {
                "snr_db": snr_db,
                "sbdfe_mean_llr_correct": float(np.mean(m_sb_sl[~err_sb])),
                "sbdfe_mean_llr_iso_err": float(np.mean(m_sb_sl[iso_sb])) if np.any(iso_sb) else 0.0,
                "sbdfe_mean_llr_prop_err": float(np.mean(m_sb_sl[prop_sb])) if np.any(prop_sb) else 0.0,
                "cure_mean_llr_iso_err": float(np.mean(m_cu_sl[iso_cu])) if np.any(iso_cu) else 0.0,
                "cure_mean_llr_prop_err": float(np.mean(m_cu_sl[prop_cu])) if np.any(prop_cu) else 0.0,
                "cure_frac_prop_err_gt_0p5": float(np.mean(m_cu_sl[prop_cu] > 0.5)) if np.any(prop_cu) else 0.0,
                "sova_mean_llr_all_err": float(np.mean(m_so_sl[err_so])) if np.any(err_so) else 0.0,
                "sova_frac_err_gt_0p5": float(np.mean(m_so_sl[err_so] > 0.5)) if np.any(err_so) else 0.0,
                "bins": bins.tolist(),
                "hist_correct": h_corr.tolist(),
                "hist_cure_iso_err": h_iso.tolist(),
                "hist_cure_prop_err": h_prop.tolist(),
                "hist_sova_err": h_sova_err.tolist(),
            }

        print(
            f"  SNR={snr_db:4.1f}dB | Pre: SB={res['pre_ber']['sbdfe'][-1]:.2e}, CURE={res['pre_ber']['cure'][-1]:.2e}, SOVA*={res['pre_ber']['sova'][-1]:.2e} | "
            f"InnerChase: SB={res['inner_ber']['sbdfe'][-1]:.2e}, CURE={res['inner_ber']['cure'][-1]:.2e}, SOVA*={res['inner_ber']['sova'][-1]:.2e} | "
            f"CFEC CER: CURE={res['cfec_cer']['cure'][-1]:.2e}, SOVA*={res['cfec_cer']['sova'][-1]:.2e} | act={act:4.2f}%, inhib={inh:4.1f}%"
        )

    if res["overconf_diag"]:
        od = res["overconf_diag"]
        print(
            f"  --> [Over-Confident Wrong LLR Proof @ {od['snr_db']}dB]: "
            f"CURE iso-err mean LLR={od['cure_mean_llr_iso_err']:.3f} vs prop-err mean LLR={od['cure_mean_llr_prop_err']:.3f} "
            f"({od['cure_frac_prop_err_gt_0p5']*100:.1f}% of burst errors have LLR>0.5!) vs 4-st SOVA err mean LLR={od['sova_mean_llr_all_err']:.3f} "
            f"(only {od['sova_frac_err_gt_0p5']*100:.1f}% > 0.5)!"
        )
    return res


def plot_track1(t1_ch1: dict, t1_ch2: dict, t1_ch3: dict):
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 9.0), dpi=160)
    ax1, ax2, ax3, ax4 = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]

    # (a) Pre-FEC BER across CH1 (20dB), CH2 (26.6dB), CH3 (32.3dB)
    for d, ls, tag in [(t1_ch1, "-", "CH1 20dB"), (t1_ch2, "--", "CH2 26.6dB"), (t1_ch3, "-.", "CH3 32.3dB")]:
        x = d["snr_db"]
        ax1.semilogy(x, np.maximum(d["pre_ber"]["sbdfe"], 1e-7), "o", ls=ls, color="#1f77b4", lw=1.5, ms=4, label=f"SB-DFE ({tag})")
        ax1.semilogy(x, np.maximum(d["pre_ber"]["cure"], 1e-7), "s", ls=ls, color="#d62728", lw=1.7, ms=4, label=f"CURE ({tag})")
        ax1.semilogy(x, np.maximum(d["pre_ber"]["mlsd"], 1e-7), "^", ls=ls, color="#2ca02c", lw=1.5, ms=4, label=f"MLSD* ({tag})")
    ax1.set_title("(a) Track 1 (112G 802.3ck): Pre-FEC BER (26-tap SBR + CTLE Colored Noise)", fontsize=10.2, fontweight="bold")
    ax1.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax1.set_ylabel("Pre-FEC BER")
    ax1.set_ylim(1e-6, 1e-1)
    ax1.grid(True, which="both", ls="--", alpha=0.4)
    ax1.legend(fontsize=7.2, ncol=3, loc="lower left")

    # (b) CH3 (32.3 dB Paper 10 Channel): RS-KP4 (2x IL) Precoding OFF vs ON
    x3 = t1_ch3["snr_db"]
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_off_cer"]["sbdfe"], 1e-4), "o-", color="#1f77b4", lw=1.7, label="SB-DFE (Precoding OFF)")
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_on_cer"]["sbdfe"], 1e-4), "o--", color="#1f77b4", lw=1.5, alpha=0.75, label="SB-DFE (Precoding ON)")
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_off_cer"]["cure"], 1e-4), "s-", color="#d62728", lw=1.8, label="SB-DFE-CURE (Precoding OFF)")
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_on_cer"]["cure"], 1e-4), "s--", color="#d62728", lw=1.6, alpha=0.75, label="SB-DFE-CURE (Precoding ON)")
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_off_cer"]["mlsd"], 1e-4), "^-", color="#2ca02c", lw=1.8, label="4-st MLSD* (Precoding OFF)")
    ax2.semilogy(x3, np.maximum(t1_ch3["kp4_on_cer"]["mlsd"], 1e-4), "^--", color="#2ca02c", lw=1.5, alpha=0.75, label="4-st MLSD* (Precoding ON)")
    ax2.set_title("(b) CH3 (32.3 dB KR): RS-KP4(544,514) 2x-IL CER — Precoding OFF vs ON", fontsize=10.2, fontweight="bold")
    ax2.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax2.set_ylabel("RS-KP4 Codeword Error Rate (CER)")
    ax2.set_ylim(2e-4, 1.5)
    ax2.grid(True, which="both", ls="--", alpha=0.4)
    ax2.legend(fontsize=7.8, loc="lower left")

    # (c) Burst Error Distribution on CH3 (32.3 dB)
    bh = t1_ch3["burst_mid"]
    L_axis = np.arange(1, 13)
    n_s = bh["n_syms"]
    for key, label, col, off in [
        ("sbdfe", "9-tap SB-DFE", "#1f77b4", -0.25),
        ("cure", "SB-DFE-CURE (Paper 01)", "#d62728", 0.0),
        ("mlsd", "4-state MLSD*", "#2ca02c", 0.25),
    ]:
        rates = np.array(bh[key][1:13], dtype=np.float64) / n_s
        ax3.bar(L_axis + off, np.maximum(rates, 1e-8), width=0.25, color=col, alpha=0.85, label=label)
    ax3.set_yscale("log")
    ax3.set_ylim(1e-7, 1e-2)
    ax3.set_xticks(L_axis)
    ax3.set_title(f"(c) CH3 (32.3 dB KR) Burst Length Distribution @ SNR={bh['snr_db']:.1f} dB", fontsize=10.2, fontweight="bold")
    ax3.set_xlabel("Consecutive Symbol Error Burst Length (UI)")
    ax3.set_ylabel("Burst Rate (per symbol)")
    ax3.grid(True, which="both", ls="--", alpha=0.4)
    ax3.legend(fontsize=8.2)

    # (d) Paper 01 Hardware Waste & Inhibition Blind Spot on CH3 (32.3 dB)
    ax4.plot(x3, t1_ch3["cure_act_pct"], "s-", color="#d62728", lw=2.0, label="CURE Activation Rate (%)")
    ax4_r = ax4.twinx()
    ax4_r.plot(x3, t1_ch3["cure_inhib_pct"], "o--", color="#1f77b4", lw=1.7, label="Uncert Events Blocked by Inhibition (%)")
    ax4_r.plot(x3, t1_ch3["cure_false_alarm_pct"], "^:", color="#ff7f0e", lw=1.7, label="False-Alarm Triggers (No Flip) (%)")
    ax4.set_title("(d) CH3 (32.3 dB KR): Paper 01 Hardware Idle Waste & Inhibition Blind Spot", fontsize=10.2, fontweight="bold")
    ax4.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax4.set_ylabel("CURE Trigger Activation Rate (%)", color="#d62728")
    ax4_r.set_ylabel("Inhibited / False-Alarm Percentage (%)")
    ax4.grid(True, ls="--", alpha=0.4)
    l1, lb1 = ax4.get_legend_handles_labels()
    l2, lb2 = ax4_r.get_legend_handles_labels()
    ax4.legend(l1 + l2, lb1 + lb2, fontsize=7.8, loc="center right")

    fig.suptitle("Phase 1 Track 1 Baselines: IEEE 802.3ck 112G (8-FFE+9-SB-DFE b1<=0.70 vs 15-FFE+4-st MLSD*, 26-Tap SBR + Colored Noise)", fontsize=11.3, fontweight="bold")
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    out_p = os.path.join(RES_DIR, "phase1_track1_112g_kp4.png")
    fig.savefig(out_p)
    plt.close(fig)
    print(f"Saved Track 1 figure: {out_p}")


def plot_track2(t2_ch4: dict, t2_ch5: dict):
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 9.0), dpi=160)
    ax1, ax2, ax3, ax4 = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]

    # (a) CH4 (200G KR, 31.4 dB @ 53.1 GHz): Pre-FEC vs Post-Inner Chase BER
    x4 = t2_ch4["snr_db"]
    ax1.semilogy(x4, np.maximum(t2_ch4["pre_ber"]["sbdfe"], 1e-7), "o--", color="#1f77b4", lw=1.3, label="SB-DFE Pre-FEC")
    ax1.semilogy(x4, np.maximum(t2_ch4["inner_ber"]["sbdfe"], 1e-7), "o-", color="#1f77b4", lw=1.7, label="SB-DFE + Naive Soft Chase")
    ax1.semilogy(x4, np.maximum(t2_ch4["pre_ber"]["cure"], 1e-7), "s--", color="#d62728", lw=1.3, label="SB-DFE-CURE Pre-FEC")
    ax1.semilogy(x4, np.maximum(t2_ch4["inner_ber"]["cure"], 1e-7), "s-", color="#d62728", lw=1.8, label="SB-DFE-CURE + Naive Soft Chase")
    ax1.semilogy(x4, np.maximum(t2_ch4["pre_ber"]["sova"], 1e-7), "^--", color="#2ca02c", lw=1.3, label="4-st SOVA* Pre-FEC")
    ax1.semilogy(x4, np.maximum(t2_ch4["inner_ber"]["sova"], 1e-7), "^-", color="#2ca02c", lw=2.0, label="4-st SOVA* + Soft Chase")
    ax1.set_title("(a) CH4 (IEEE 802.3dj 200G KR, 31.4 dB): Pre-FEC & Post-Inner Chase BER", fontsize=10.2, fontweight="bold")
    ax1.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax1.set_ylabel("BER")
    ax1.set_ylim(1e-6, 1e-1)
    ax1.grid(True, which="both", ls="--", alpha=0.4)
    ax1.legend(fontsize=7.6, loc="lower left")

    # (b) CH4 & CH5: End-to-End 200G CFEC (Post-KP4 CER)
    ax2.semilogy(x4, np.maximum(t2_ch4["cfec_cer"]["sbdfe"], 2e-4), "o-", color="#1f77b4", lw=1.7, label="SB-DFE + Naive (CH4 31.4dB)")
    ax2.semilogy(x4, np.maximum(t2_ch4["cfec_cer"]["cure"], 2e-4), "s-", color="#d62728", lw=1.9, label="CURE + Naive (CH4 31.4dB)")
    ax2.semilogy(x4, np.maximum(t2_ch4["cfec_cer"]["sova"], 2e-4), "^-", color="#2ca02c", lw=2.0, label="4-st SOVA* (CH4 31.4dB)")
    x5 = t2_ch5["snr_db"]
    ax2.semilogy(x5, np.maximum(t2_ch5["cfec_cer"]["cure"], 2e-4), "s--", color="#d62728", lw=1.6, alpha=0.75, label="CURE + Naive (CH5 33.6dB)")
    ax2.semilogy(x5, np.maximum(t2_ch5["cfec_cer"]["sova"], 2e-4), "^--", color="#2ca02c", lw=1.7, alpha=0.75, label="4-st SOVA* (CH5 33.6dB)")
    ax2.set_title("(b) End-to-End 200G/224G CFEC (Chase + CI + KP4) Post-FEC CER", fontsize=10.2, fontweight="bold")
    ax2.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax2.set_ylabel("Outer RS-KP4 CER (2x IL)")
    ax2.set_ylim(2e-4, 1.5)
    ax2.grid(True, which="both", ls="--", alpha=0.4)
    ax2.legend(fontsize=7.8, loc="lower left")

    # (c) CH5 (224G KR Stress, 33.6 dB @ 56 GHz): Pre-FEC & Post-Inner Chase BER
    ax3.semilogy(x5, np.maximum(t2_ch5["pre_ber"]["1dfe"], 1e-7), "v:", color="#7f7f7f", lw=1.4, label="15-FFE + 1-DFE Pre-FEC")
    ax3.semilogy(x5, np.maximum(t2_ch5["inner_ber"]["sbdfe"], 1e-7), "o-", color="#1f77b4", lw=1.7, label="SB-DFE + Naive Soft Chase")
    ax3.semilogy(x5, np.maximum(t2_ch5["inner_ber"]["cure"], 1e-7), "s-", color="#d62728", lw=1.9, label="SB-DFE-CURE + Naive Soft Chase")
    ax3.semilogy(x5, np.maximum(t2_ch5["inner_ber"]["sova"], 1e-7), "^-", color="#2ca02c", lw=2.0, label="4-st SOVA* + Soft Chase")
    ax3.set_title("(c) CH5 (IEEE 802.3dj 224G Stress, 33.6 dB): Post-Inner Chase BER", fontsize=10.2, fontweight="bold")
    ax3.set_xlabel("RX Input-Referred SNR_in (dB)")
    ax3.set_ylabel("BER")
    ax3.set_ylim(1e-6, 1e-1)
    ax3.grid(True, which="both", ls="--", alpha=0.4)
    ax3.legend(fontsize=8.0, loc="lower left")

    # (d) SMOKING-GUN PHASE 2 PREVIEW: Over-Confident Wrong LLR Distribution on CH4!
    od = t2_ch4["overconf_diag"]
    bins = np.array(od["bins"])
    centers = 0.5 * (bins[:-1] + bins[1:])
    ax4.plot(centers, od["hist_correct"], "-", color="#7f7f7f", lw=1.5, label="Correct Symbols (CURE Naive)")
    ax4.plot(centers, od["hist_cure_iso_err"], "o-", color="#1f77b4", lw=1.7, ms=3.5, label=f"Isolated Errors (mean={od['cure_mean_llr_iso_err']:.2f})")
    ax4.plot(centers, od["hist_cure_prop_err"], "s-", color="#d62728", lw=2.0, ms=4.0, label=f"Burst-Propagated Errors (mean={od['cure_mean_llr_prop_err']:.2f}, {od['cure_frac_prop_err_gt_0p5']*100:.0f}% > 0.5!)")
    ax4.plot(centers, od["hist_sova_err"], "^--", color="#2ca02c", lw=1.8, ms=3.5, label=f"4-st SOVA* All Errors (mean={od['sova_mean_llr_all_err']:.2f})")
    ax4.axvline(0.5, color="#d62728", ls=":", lw=1.2)
    ax4.set_title(f"(d) Over-Confident Wrong LLR Poisoning Proof (CH4 @ SNR={od['snr_db']:.1f} dB)", fontsize=10.2, fontweight="bold")
    ax4.set_xlabel("Naive Slicer / SOVA LLR Magnitude (Linear Voltage Margin)")
    ax4.set_ylabel("Probability Density")
    ax4.set_xlim(0, 1.45)
    ax4.grid(True, ls="--", alpha=0.4)
    ax4.legend(fontsize=7.6, loc="upper right")

    fig.suptitle("Phase 1 Track 2 Baselines: IEEE 802.3dj 200G/224G KR (8-FFE+9-SB-DFE b1<=0.70 vs 15-FFE+4-st SOVA*, Soft-Chase+CI+KP4)", fontsize=11.3, fontweight="bold")
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    out_p = os.path.join(RES_DIR, "phase1_track2_200g_cfec.png")
    fig.savefig(out_p)
    plt.close(fig)
    print(f"Saved Track 2 figure: {out_p}")


def main():
    t0 = time.time()
    os.makedirs(RES_DIR, exist_ok=True)

    # Track 1: 112G IEEE 802.3ck KR (Precoding OFF & ON, 8-tap FFE + b1 <= 0.70)
    t1_ch1 = run_track1_112g("CH1_CK_C2C_20dB", [24.0, 26.0, 27.0, 28.0, 29.0, 30.0], n_ffe_sbdfe=8, b1_max=0.70)
    t1_ch2 = run_track1_112g("CH2_CK_BP10_25dB", [30.0, 32.0, 33.0, 34.0, 35.0, 36.0], n_ffe_sbdfe=8, b1_max=0.70)
    t1_ch3 = run_track1_112g("CH3_CK_BP14_32dB", [35.0, 37.0, 38.0, 39.0, 40.0, 41.0, 42.0], n_ffe_sbdfe=8, b1_max=0.70)

    # Track 2: 200G/224G IEEE 802.3dj KR (200G Soft-Chase + CI + KP4, Precoding OFF, 8-tap FFE + b1 <= 0.70)
    t2_ch4 = run_track2_200g("CH4_DJ_KR200G_31dB", [34.0, 35.0, 36.0, 37.0, 37.5, 38.0, 39.0, 40.0], n_ffe_sbdfe=8, b1_max=0.70)
    t2_ch5 = run_track2_200g("CH5_DJ_KR224G_34dB", [36.0, 37.0, 38.0, 39.0, 39.5, 40.0, 41.0, 42.0], n_ffe_sbdfe=8, b1_max=0.70)

    plot_track1(t1_ch1, t1_ch2, t1_ch3)
    plot_track2(t2_ch4, t2_ch5)

    json_path = os.path.join(RES_DIR, "phase1_baselines_ieee.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({
            "track1_CH1": t1_ch1,
            "track1_CH2": t1_ch2,
            "track1_CH3": t1_ch3,
            "track2_CH4": t2_ch4,
            "track2_CH5": t2_ch5,
        }, f, indent=2)

    print(f"\nSaved full baseline JSON: {json_path}")
    print(f"Total Phase 1 IEEE dual-track sweep runtime: {time.time() - t0:.1f} s")


if __name__ == "__main__":
    main()
