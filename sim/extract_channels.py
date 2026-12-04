"""
Phase 0 Channel Characterization & Single-Bit Response (SBR) Extraction
=======================================================================
Extracts mixed-mode differential insertion loss Sdd21(f) and baud-rate
Single-Bit Responses (SBR) from official IEEE 802.3ck (112G) and IEEE 802.3dj
(200G/224G) public Touchstone .s4p channel archives.

References:
- IEEE P802.3ck / P802.3dj COM (Channel Operating Margin) methodology
- Zou et al., IEEE TVLSI 2023 (Paper 10): Sdd21 Eqs. (4)-(5), CTLE Eq. (19)
- Park et al., IEEE TCAS-II May 2026 (Paper 01): 20 dB / 25 dB 14-tap SBR baseline
"""

import json
import os
import zipfile
import numpy as np
import skrf as rf
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RAW_DIR = os.path.join(REPO_ROOT, "channels", "raw")
SEL_DIR = os.path.join(REPO_ROOT, "channels", "selected")
SBR_DIR = os.path.join(REPO_ROOT, "channels", "sbr")
RES_DIR = os.path.join(REPO_ROOT, "results")

# Canonical benchmark suite spanning IEEE 802.3ck (112G) and IEEE 802.3dj (200G/224G)
BENCHMARK_CHANNELS = [
    {
        "id": "CH1_CK_C2C_20dB",
        "label": "IEEE 802.3ck C2C (20.0 dB @ 28 GHz)",
        "standard": "IEEE 802.3ck (112G PAM-4)",
        "zip": "ck_rabinovich_c2c.zip",
        "member": "Impaired_C2C_20dB_P1_to_P2/Impaired_C2C_20dB_P1_to_P2_thru_ExtPEC.s4p",
        "baud_ghz": 56.0,
        "nyq_ghz": 28.0,
        "ctle_dc_db": -6.0,
        "role": "Mild-loss benchmark (bridges Paper 01 20 dB FPGA setup to real 112G C2C)",
    },
    {
        "id": "CH2_CK_BP10_25dB",
        "label": "IEEE 802.3ck Ortho-BP 10in (26.6 dB @ 28 GHz)",
        "standard": "IEEE 802.3ck (112G PAM-4)",
        "zip": "ck_tracy_orthoBP.zip",
        "member": "DPO_IL_24dB/DPO_10in_Meg7_THRU.s4p",
        "baud_ghz": 56.0,
        "nyq_ghz": 28.0,
        "ctle_dc_db": -9.0,
        "role": "Medium-loss backplane (bridges Paper 01 25 dB simulation to real 112G KR)",
    },
    {
        "id": "CH3_CK_BP14_32dB",
        "label": "IEEE 802.3ck Ortho-BP 14in (32.4 dB @ 26.6 GHz)",
        "standard": "IEEE 802.3ck (112G PAM-4 KR)",
        "zip": "ck_tracy_orthoBP.zip",
        "member": "DPO_IL_32dB/DPO_14in_Meg7_THRU.s4p",
        "baud_ghz": 53.125,
        "nyq_ghz": 26.5625,
        "ctle_dc_db": -12.0,
        "role": "High-loss 112G KR backplane (exact same .s4p channel as Paper 10 TVLSI'23)",
    },
    {
        "id": "CH4_DJ_KR200G_31dB",
        "label": "IEEE 802.3dj 200G KR 1m-BP (31.4 dB @ 53.1 GHz)",
        "standard": "IEEE 802.3dj (200G/224G PAM-4 KR)",
        "zip": "dj_shanbhag_kr.zip",
        "member": "KR_1mCabledBP_TP0TP5_31p4dB_PCBHost_9p8dB_THRU.s4p",
        "baud_ghz": 106.25,
        "nyq_ghz": 53.125,
        "ctle_dc_db": -12.0,
        "role": "Next-gen 200G/lane KR backplane (for 200G Soft-Output Chase + KP4 FEC)",
    },
    {
        "id": "CH5_DJ_KR224G_34dB",
        "label": "IEEE 802.3dj 224G KR 1m-BP (33.6 dB @ 56 GHz)",
        "standard": "IEEE 802.3dj (224G PAM-4 Stress)",
        "zip": "dj_shanbhag_kr.zip",
        "member": "KR_1mCabledBP_TP0TP5_31p4dB_PCBHost_9p8dB_THRU.s4p",
        "baud_ghz": 112.0,
        "nyq_ghz": 56.0,
        "ctle_dc_db": -13.0,
        "role": "Severe 224G stress test (33.6 dB TP0-TP5 + AFE BW roll-off -> >36 dB effective)",
    },
    {
        "id": "CH0_CK_BP12_28dB",
        "label": "IEEE 802.3ck Ortho-BP 12in (28.3 dB @ 26.6 GHz)",
        "standard": "IEEE 802.3ck (112G PAM-4 KR)",
        "zip": "ck_tracy_orthoBP.zip",
        "member": "DPO_IL_28dB/DPO_12in_Meg7_THRU.s4p",
        "baud_ghz": 53.125,
        "nyq_ghz": 26.5625,
        "ctle_dc_db": -10.0,
        "role": "Intermediate 28 dB KR loss sweep point",
    },
]


def compute_sdd21(ntwk: rf.Network):
    """Auto-detect port mapping and compute differential transmission Sdd21."""
    s = ntwk.s
    f = ntwk.f
    idx = 1 if (len(f) > 1 and f[0] == 0.0) else 0
    s21 = abs(s[idx, 1, 0])
    s31 = abs(s[idx, 2, 0])
    s43 = abs(s[idx, 3, 2])
    s42 = abs(s[idx, 3, 1])

    if s21 > s31 and s21 > 0.3 and s43 > 0.3:
        sdd21 = 0.5 * (s[:, 1, 0] - s[:, 1, 2] - s[:, 3, 0] + s[:, 3, 2])
        order = "1->2,3->4"
    elif s31 >= s21 and s31 > 0.3 and s42 > 0.3:
        sdd21 = 0.5 * (s[:, 2, 0] - s[:, 2, 1] - s[:, 3, 0] + s[:, 3, 1])
        order = "1->3,2->4"
    else:
        raise ValueError(f"Unexpected port ordering: |S21|={s21:.3f}, |S31|={s31:.3f}")

    if abs(sdd21[idx]) < 0.3:
        raise ValueError(f"Sdd21 cancelled at low freq ({abs(sdd21[idx]):.3f}) for {order}")
    return f, sdd21, order


def butterworth_4th(f_hz: np.ndarray, f3db_hz: float) -> np.ndarray:
    """Causal 4th-order Butterworth low-pass transfer function H(j*2*pi*f)."""
    jw_norm = 1j * (f_hz / f3db_hz)
    # 4 left-half-plane poles on unit circle
    k = np.arange(4)
    poles = np.exp(1j * (np.pi / 2.0 + (2 * k + 1) * np.pi / 8.0))
    H = np.ones_like(jw_norm, dtype=np.complex128)
    for p in poles:
        H = H / (jw_norm - p)
    # Normalize DC gain strictly to +1
    H = H * np.prod(-poles)
    return H


def ieee_ctle(f_hz: np.ndarray, fb_hz: float, g_dc_db: float) -> np.ndarray:
    """IEEE 802.3ck/dj COM single-stage CTLE (Paper 10 Eq. 19)."""
    if abs(g_dc_db) < 1e-6:
        return np.ones_like(f_hz, dtype=np.complex128)
    g_dc = 10.0 ** (g_dc_db / 20.0)
    fz = fb_hz / 2.5
    fp1 = fb_hz / 2.5
    fp2 = fb_hz
    return (g_dc + 1j * f_hz / fz) / ((1.0 + 1j * f_hz / fp1) * (1.0 + 1j * f_hz / fp2))


def extract_sbr(f_hz: np.ndarray, sdd21: np.ndarray, baud_ghz: float,
                ctle_dc_db: float = 0.0, n_os: int = 32, n_fft: int = 1 << 18,
                n_pre: int = 5, n_post: int = 20):
    """
    Compute causal baud-rate Single-Bit Response (SBR) via magnitude/unwrapped-phase
    interpolation, causal 4th-order Butterworth AFE filter (f3dB = 0.75 * fb),
    rectangular UI pulse shaping, and optional IEEE CTLE.
    """
    fb_hz = baud_ghz * 1e9
    fs_hz = n_os * fb_hz
    f_grid = np.fft.rfftfreq(n_fft, d=1.0 / fs_hz)

    # Unwrap phase & align DC phase causally
    mag = np.abs(sdd21)
    phase = np.unwrap(np.angle(sdd21))
    if f_hz[0] > 0.0:
        # Estimate initial group delay from lowest frequency segment
        df0 = f_hz[1] - f_hz[0]
        tau0 = -(phase[1] - phase[0]) / (2.0 * np.pi * df0)
        expected_p0 = -2.0 * np.pi * f_hz[0] * tau0
        k_wrap = np.round((expected_p0 - phase[0]) / (2.0 * np.pi))
        phase = phase + 2.0 * np.pi * k_wrap
        mag0 = min(1.0, max(0.0, mag[0] + (mag[0] - mag[1]) * (f_hz[0] / df0)))
        f_ext = np.concatenate([[0.0], f_hz])
        mag_ext = np.concatenate([[mag0], mag])
        phase_ext = np.concatenate([[0.0], phase])
    else:
        # Ensure phase[0] is 0 (or pi if inverted; take modulo 2pi near 0)
        k_wrap = np.round(-phase[0] / (2.0 * np.pi))
        phase_ext = phase + 2.0 * np.pi * k_wrap
        f_ext = f_hz
        mag_ext = mag

    fmax = f_ext[-1]
    mag_g = np.interp(f_grid, f_ext, mag_ext, left=mag_ext[0], right=0.0)
    phase_g = np.interp(f_grid, f_ext, phase_ext, left=0.0, right=phase_ext[-1])

    # Smooth raised-cosine roll-off between 0.94*fmax and fmax to avoid Gibbs ringing
    taper = np.ones_like(f_grid)
    f_t0 = 0.94 * fmax
    mask_t = (f_grid >= f_t0) & (f_grid <= fmax)
    taper[mask_t] = 0.5 * (1.0 + np.cos(np.pi * (f_grid[mask_t] - f_t0) / (fmax - f_t0)))
    taper[f_grid > fmax] = 0.0

    H_ch = (mag_g * taper) * np.exp(1j * phase_g)
    H_pulse = np.sinc(f_grid / fb_hz)  # sin(pi*f/fb)/(pi*f/fb)
    H_afe = butterworth_4th(f_grid, f3db_hz=0.75 * fb_hz)
    H_ctle = ieee_ctle(f_grid, fb_hz=fb_hz, g_dc_db=ctle_dc_db)

    H_total = H_ch * H_pulse * H_afe * H_ctle
    # Exact continuous-time SBR scaling: Delta_f * T_b = n_os / n_fft
    sbr_os = np.fft.irfft(H_total, n=n_fft) * n_os

    # Locate main cursor peak (allow polarity check)
    idx_absmax = int(np.argmax(np.abs(sbr_os)))
    polarity = 1.0 if sbr_os[idx_absmax] >= 0 else -1.0
    sbr_os = polarity * sbr_os

    # Fine-tune sampling phase within [-n_os//2, +n_os//2] to maximize main cursor
    idx_peak = int(np.argmax(sbr_os))

    # Extract baud-rate cursors k = -n_pre .. +n_post
    taps = np.array([sbr_os[(idx_peak + k * n_os) % n_fft] for k in range(-n_pre, n_post + 1)])

    # Extract dense waveform around peak for plotting ([-4, +12] UI)
    w_start = idx_peak - 4 * n_os
    w_end = idx_peak + 12 * n_os + 1
    ui_axis = np.arange(-4 * n_os, 12 * n_os + 1) / float(n_os)
    wave_os = np.array([sbr_os[i % n_fft] for i in range(w_start, w_end)])

    # Also compute CTLE+AFE noise enhancement factor (integrated noise power ratio)
    H_rx_noise = H_afe * H_ctle
    df = f_grid[1] - f_grid[0]
    noise_pow_ctle = np.sum(np.abs(H_rx_noise) ** 2) * df
    noise_pow_raw = np.sum(np.abs(H_afe) ** 2) * df
    noise_amp_ratio = float(noise_pow_ctle / max(noise_pow_raw, 1e-30))

    return {
        "taps": taps,
        "n_pre": n_pre,
        "n_post": n_post,
        "h0": float(taps[n_pre]),
        "h1_over_h0": float(taps[n_pre + 1] / taps[n_pre]),
        "post_isi_ratio": float(np.sum(np.abs(taps[n_pre + 1:n_pre + 10])) / abs(taps[n_pre])),
        "pre_isi_ratio": float(np.sum(np.abs(taps[:n_pre])) / abs(taps[n_pre])),
        "peak_delay_ns": float(idx_peak / fs_hz * 1e9),
        "noise_pow_ratio_vs_raw_afe": noise_amp_ratio,
        "ui_axis": ui_axis,
        "wave_os": wave_os,
    }


def self_test_unity_channel():
    """Verify exact amplitude calibration: ideal flat channel area == 1.0 UI and smooth AFE response."""
    n_os = 32
    n_fft = 1 << 16
    fb = 56e9
    f_grid = np.fft.rfftfreq(n_fft, d=1.0 / (n_os * fb))
    sbr = np.fft.irfft(np.sinc(f_grid / fb), n=n_fft) * n_os
    area_ui = float(np.sum(sbr) / n_os)
    sbr_afe = np.fft.irfft(np.sinc(f_grid / fb) * butterworth_4th(f_grid, 0.75 * fb), n=n_fft) * n_os
    area_afe = float(np.sum(sbr_afe) / n_os)
    assert abs(area_ui - 1.0) < 1e-6, f"Self-test failed: area={area_ui}"
    assert abs(area_afe - 1.0) < 1e-6, f"Self-test failed: area_afe={area_afe}"
    print(f"[Self-Test PASS] Unity-channel UI pulse: area={area_ui:.6f} UI, AFE-filtered peak={np.max(sbr_afe):.4f}, AFE area={area_afe:.6f} UI")


def main():
    os.makedirs(SEL_DIR, exist_ok=True)
    os.makedirs(SBR_DIR, exist_ok=True)
    os.makedirs(RES_DIR, exist_ok=True)

    self_test_unity_channel()

    catalog = []
    npz_payload = {}

    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.8), dpi=160)
    ax_il, ax_raw, ax_ctle, ax_taps = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]

    colors = ["#1f77b4", "#2ca02c", "#d62728", "#9467bd", "#ff7f0e", "#17becf"]
    plot_ids = ["CH1_CK_C2C_20dB", "CH2_CK_BP10_25dB", "CH3_CK_BP14_32dB", "CH4_DJ_KR200G_31dB", "CH5_DJ_KR224G_34dB"]

    print("\n=== Extracting Selected IEEE 802.3ck & 802.3dj Benchmark Channels ===")
    for idx_ch, cfg in enumerate(BENCHMARK_CHANNELS):
        zpath = os.path.join(RAW_DIR, cfg["zip"])
        out_s4p = os.path.join(SEL_DIR, f"{cfg['id']}.s4p")
        with zipfile.ZipFile(zpath) as zf:
            with zf.open(cfg["member"]) as src, open(out_s4p, "wb") as dst:
                dst.write(src.read())

        ntwk = rf.Network(out_s4p)
        f_hz, sdd21, order = compute_sdd21(ntwk)
        f_ghz = f_hz / 1e9
        il_db = -20.0 * np.log10(np.maximum(np.abs(sdd21), 1e-12))
        il_nyq = float(np.interp(cfg["nyq_ghz"], f_ghz, il_db))

        res_raw = extract_sbr(f_hz, sdd21, baud_ghz=cfg["baud_ghz"], ctle_dc_db=0.0)
        res_ctle = extract_sbr(f_hz, sdd21, baud_ghz=cfg["baud_ghz"], ctle_dc_db=cfg["ctle_dc_db"])

        entry = {
            "id": cfg["id"],
            "label": cfg["label"],
            "standard": cfg["standard"],
            "source_zip": cfg["zip"],
            "source_member": cfg["member"],
            "s4p_path": out_s4p,
            "port_order": order,
            "baud_ghz": cfg["baud_ghz"],
            "nyq_ghz": cfg["nyq_ghz"],
            "fmax_ghz": float(f_ghz[-1]),
            "il_nyq_db": round(il_nyq, 2),
            "ctle_dc_db": cfg["ctle_dc_db"],
            "role": cfg["role"],
            "raw_sbr": {
                "n_pre": res_raw["n_pre"],
                "n_post": res_raw["n_post"],
                "h0": round(res_raw["h0"], 5),
                "h1_over_h0": round(res_raw["h1_over_h0"], 4),
                "post9_isi_over_h0": round(res_raw["post_isi_ratio"], 4),
                "pre5_isi_over_h0": round(res_raw["pre_isi_ratio"], 4),
                "peak_delay_ns": round(res_raw["peak_delay_ns"], 3),
                "taps": [round(float(x), 6) for x in res_raw["taps"]],
            },
            "ctle_sbr": {
                "n_pre": res_ctle["n_pre"],
                "n_post": res_ctle["n_post"],
                "h0": round(res_ctle["h0"], 5),
                "h1_over_h0": round(res_ctle["h1_over_h0"], 4),
                "post9_isi_over_h0": round(res_ctle["post_isi_ratio"], 4),
                "pre5_isi_over_h0": round(res_ctle["pre_isi_ratio"], 4),
                "noise_pow_ratio": round(res_ctle["noise_pow_ratio_vs_raw_afe"], 3),
                "taps": [round(float(x), 6) for x in res_ctle["taps"]],
            },
        }
        catalog.append(entry)

        npz_payload[f"{cfg['id']}_f_ghz"] = f_ghz
        npz_payload[f"{cfg['id']}_il_db"] = il_db
        npz_payload[f"{cfg['id']}_raw_taps"] = res_raw["taps"]
        npz_payload[f"{cfg['id']}_ctle_taps"] = res_ctle["taps"]

        print(
            f"  {cfg['id']:20s} | IL@{cfg['nyq_ghz']:6.2f}G = {il_nyq:5.2f} dB | "
            f"Raw h0={res_raw['h0']:.3f}, h1/h0={res_raw['h1_over_h0']:.3f}, post9/h0={res_raw['post_isi_ratio']:.2f} | "
            f"CTLE({cfg['ctle_dc_db']:+.0f}dB) h0={res_ctle['h0']:.3f}, h1/h0={res_ctle['h1_over_h0']:.3f}, post9/h0={res_ctle['post_isi_ratio']:.2f}"
        )

        if cfg["id"] in plot_ids:
            c = colors[plot_ids.index(cfg["id"])]
            # Avoid duplicate IL curve for CH4/CH5 (same physical s4p, different Nyquist marker)
            if cfg["id"] != "CH5_DJ_KR224G_34dB":
                ax_il.plot(f_ghz, -il_db, label=cfg["id"], color=c, lw=1.8)
            ax_il.scatter([cfg["nyq_ghz"]], [-il_nyq], color=c, s=42, zorder=5, edgecolors="k", linewidths=0.6)

            ax_raw.plot(res_raw["ui_axis"], res_raw["wave_os"] / res_raw["h0"], label=f"{cfg['id']} (h0={res_raw['h0']:.2f})", color=c, lw=1.5)
            ax_ctle.plot(res_ctle["ui_axis"], res_ctle["wave_os"] / res_ctle["h0"], label=f"{cfg['id']} ({cfg['ctle_dc_db']:+.0f}dB, h1/h0={res_ctle['h1_over_h0']:.2f})", color=c, lw=1.5)

            k_axis = np.arange(-3, 11)
            taps_norm = res_ctle["taps"][res_ctle["n_pre"] - 3 : res_ctle["n_pre"] + 11] / res_ctle["h0"]
            ax_taps.plot(k_axis, taps_norm, marker="o", ms=4, lw=1.4, color=c, label=cfg["id"])

    # Style plots
    ax_il.set_title("(a) Differential Insertion Loss Sdd21 (Dots = Nyquist)", fontsize=11, fontweight="bold")
    ax_il.set_xlabel("Frequency (GHz)")
    ax_il.set_ylabel("Insertion Loss (dB)")
    ax_il.set_xlim(0, 65)
    ax_il.set_ylim(-50, 2)
    ax_il.grid(True, ls="--", alpha=0.45)
    ax_il.legend(fontsize=8.5, loc="lower left")

    ax_raw.set_title("(b) Normalized Raw Channel SBR (No CTLE, TX Pulse + 0.75*fb AFE)", fontsize=11, fontweight="bold")
    ax_raw.set_xlabel("Time (UI)")
    ax_raw.set_ylabel("Normalized Amplitude (h(t) / h0)")
    ax_raw.set_xlim(-3, 10)
    ax_raw.grid(True, ls="--", alpha=0.45)
    ax_raw.legend(fontsize=8.0, loc="upper right")

    ax_ctle.set_title("(c) Normalized Post-CTLE SBR (IEEE 802.3ck/dj COM CTLE)", fontsize=11, fontweight="bold")
    ax_ctle.set_xlabel("Time (UI)")
    ax_ctle.set_ylabel("Normalized Amplitude (h(t) / h0)")
    ax_ctle.set_xlim(-3, 10)
    ax_ctle.grid(True, ls="--", alpha=0.45)
    ax_ctle.legend(fontsize=8.0, loc="upper right")

    ax_taps.set_title("(d) Baud-Rate Post-CTLE Cursors (Pre-3 to Post-10, SB-DFE Window)", fontsize=11, fontweight="bold")
    ax_taps.set_xlabel("Cursor Index k (UI)")
    ax_taps.set_ylabel("Normalized Cursor h_k / h_0")
    ax_taps.axvspan(0.5, 9.5, color="#ffe8cc", alpha=0.45, label="9-tap SB-DFE span")
    ax_taps.axhline(0, color="k", lw=0.7)
    ax_taps.set_xticks(range(-3, 11))
    ax_taps.grid(True, ls="--", alpha=0.45)
    ax_taps.legend(fontsize=8.0, loc="upper right")

    fig.suptitle("Phase 0 Benchmark Channels: IEEE 802.3ck (112G) & IEEE 802.3dj (200G/224G) S-Parameters & SBR", fontsize=12.5, fontweight="bold")
    fig.tight_layout(rect=[0, 0, 1, 0.96])

    fig_path = os.path.join(RES_DIR, "phase0_channels_sbr.png")
    fig.savefig(fig_path)
    plt.close(fig)

    json_path = os.path.join(SBR_DIR, "channels_catalog.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=2)

    npz_path = os.path.join(SBR_DIR, "channels_sbr.npz")
    np.savez(npz_path, **npz_payload)

    print(f"\nSaved catalog : {json_path}")
    print(f"Saved arrays  : {npz_path}")
    print(f"Saved figure  : {fig_path}")


if __name__ == "__main__":
    main()
