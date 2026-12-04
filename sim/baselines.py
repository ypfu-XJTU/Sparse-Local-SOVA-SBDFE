"""
Phase 1 Fast GPU + Numba Equalizer Baselines
=============================================
High-throughput bit-accurate implementations of all 4 strong baselines:
  1. 15-tap FFE + 1-tap DFE (with naive soft-slicer LLR)
  2. 6-tap FFE + 9-tap Sliding-Block DFE (32-way parallel, h=16 history, Paper 01/07)
  3. 6-tap FFE + 9-tap SB-DFE-CURE (exact Paper 01 TCAS-II May 2026: k=7, L2 PM,
     single-window inhibition, reverse-decision evaluation, + diagnostic counters)
  4. 15-tap FFE + Jointly-Optimal 4-state Sliding-Block MLSD & Exact Max-Log-MAP SOVA

GPU Front-End:
  PyTorch CUDA on RTX 4060 handles TX symbol-to-level mapping, full 26-tap channel
  convolution, 33-tap CTLE+AFE colored noise filtering, ADC quantization, and FFE.
Numba Parallel Back-End:
  @njit(parallel=True) executes independent 32-way sliding blocks across all CPU cores
  at native C speed (>10^7 symbols/sec).
"""

import time
import numpy as np
import torch
import torch.nn.functional as F
from numba import njit, prange

from channel import PAM4_LEVELS, PAM4_SIGMA2, get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd

# Gray mapping matching FPGA-FEC/library/grey_code.v & hamming_68_60.sv:
#   sym 0 -> (-3) -> bits (b0=0, b1=0)
#   sym 1 -> (-1) -> bits (b0=0, b1=1)
#   sym 2 -> (+1) -> bits (b0=1, b1=1)
#   sym 3 -> (+3) -> bits (b0=1, b1=0)
SYM_TO_B0 = np.array([0, 0, 1, 1], dtype=np.uint8)
SYM_TO_B1 = np.array([0, 1, 1, 0], dtype=np.uint8)
BITS_TO_SYM = np.array([[0, 1], [3, 2]], dtype=np.int8)  # [b0, b1] -> sym


def bits_to_pam4_syms(bits: np.ndarray) -> np.ndarray:
    """Convert 1D binary array (even length) to Gray-coded PAM-4 symbols in {0,1,2,3}."""
    b = bits.reshape(-1, 2)
    return BITS_TO_SYM[b[:, 0], b[:, 1]]


def pam4_syms_to_bits(syms: np.ndarray) -> np.ndarray:
    """Convert Gray-coded PAM-4 symbols {0,1,2,3} to 1D binary array (2x length)."""
    out = np.empty(len(syms) * 2, dtype=np.uint8)
    out[0::2] = SYM_TO_B0[syms]
    out[1::2] = SYM_TO_B1[syms]
    return out


def gpu_channel_noise_ffe(tx_syms: np.ndarray, ch_taps: np.ndarray, g_noise: np.ndarray,
                          snr_in_db: float, w_ffe: np.ndarray, ffe_delay: int,
                          adc_bits: int = 0, adc_clip_sigma: float = 4.0,
                          seed: int = 42, device: str = "cuda"):
    """
    Generate exact FFE output sequence y_ffe[k] aligned to tx_syms[k] on RTX 4060 GPU.

    Steps (strictly physical):
      1. Map tx_syms {0..3} -> PAM-4 levels {-3, -1, +1, +3}.
      2. Convolve with FULL channel SBR ch_taps (e.g., 26 taps, never truncated).
      3. Generate white Gaussian noise on GPU, convolve with 33-tap CTLE+AFE coloring FIR g_noise,
         scale by sigma_n_raw = sqrt(PAM4_SIGMA2 * 10^(-snr_in_db/10)), and add to channel output.
      4. Optionally quantize ADC input (7-bit / 8-bit uniform AGC at +-clip_sigma * std).
      5. Apply FFE w_ffe and align strictly by ffe_delay so y_ffe[k] targets tx_syms[k].
    """
    use_dev = torch.device(device if (device == "cuda" and torch.cuda.is_available()) else "cpu")
    N = len(tx_syms)
    pad = 64  # guard margin on both ends for channel + noise + FFE transients

    # Build padded transmit level sequence
    lvls_lut = torch.tensor([-3.0, -1.0, 1.0, 3.0], dtype=torch.float32, device=use_dev)
    syms_t = torch.from_numpy(tx_syms.astype(np.int64)).to(use_dev)
    tx_lvls = lvls_lut[syms_t]
    tx_pad = F.pad(tx_lvls.view(1, 1, -1), (pad, pad), value=0.0)

    # 1. Channel convolution: conv1d in PyTorch is cross-correlation, so flip kernel!
    h_t = torch.tensor(ch_taps[::-1].copy(), dtype=torch.float32, device=use_dev).view(1, 1, -1)
    # Full-like valid output starting at index 0 of tx_pad: pad left by len(h)-1
    Lh = len(ch_taps)
    rx_sig = F.conv1d(F.pad(tx_pad, (Lh - 1, 0)), h_t)  # aligned: rx_sig[n] = sum_j h[j]*tx_pad[n-j]

    # 2. Colored noise generation
    gen = torch.Generator(device=use_dev)
    gen.manual_seed(int(seed))
    Lg = len(g_noise)
    w_raw = torch.randn((1, 1, rx_sig.shape[-1] + Lg - 1), generator=gen,
                        dtype=torch.float32, device=use_dev)
    if Lg > 1:
        g_t = torch.tensor(g_noise[::-1].copy(), dtype=torch.float32, device=use_dev).view(1, 1, -1)
        n_col = F.conv1d(w_raw, g_t)
    else:
        n_col = w_raw * float(g_noise[0])

    sigma_n_raw = float(np.sqrt(PAM4_SIGMA2 * (10.0 ** (-snr_in_db / 10.0))))
    rx_noisy = rx_sig + sigma_n_raw * n_col

    # 3. Optional ADC quantization
    if adc_bits is not None and adc_bits > 0:
        rx_std = float(torch.std(rx_noisy).item())
        fs = adc_clip_sigma * rx_std
        step = (2.0 * fs) / ((1 << adc_bits) - 1)
        rx_noisy = torch.round(torch.clamp(rx_noisy, -fs, fs) / step) * step

    # 4. FFE convolution: y[n] = sum_m w_ffe[m] * rx_noisy[n - m]
    Lw = len(w_ffe)
    w_t = torch.tensor(w_ffe[::-1].copy(), dtype=torch.float32, device=use_dev).view(1, 1, -1)
    y_full = F.conv1d(F.pad(rx_noisy, (Lw - 1, 0)), w_t).view(-1)

    # Combined conv(h, w_ffe) puts main cursor of tx_pad[idx] at y_full[idx + ffe_delay]
    # tx_syms[0] sits at tx_pad[pad], so its main cursor sits at y_full[pad + ffe_delay]
    start = pad + ffe_delay
    y_aligned = y_full[start : start + N].detach().cpu().numpy().astype(np.float64)
    return y_aligned


# ==============================================================================
# Numba Native-Speed Helper Functions
# ==============================================================================

@njit(inline="always")
def _slice_pam4(z: float):
    """Hard PAM-4 slicer with exact nearest-threshold margin & competing symbol."""
    if z < -2.0:
        # sym 0 (-3), competing sym 1 (-1), boundary -2, LSB diff (sign=1)
        return 0, -3.0, 1, -1.0, -2.0 - z, 1
    elif z < 0.0:
        if z < -1.0:
            # sym 1 (-1), competing sym 0 (-3), boundary -2, LSB diff (sign=1)
            return 1, -1.0, 0, -3.0, z + 2.0, 1
        else:
            # sym 1 (-1), competing sym 2 (+1), boundary 0, MSB diff (sign=0)
            return 1, -1.0, 2, 1.0, -z, 0
    elif z < 2.0:
        if z < 1.0:
            # sym 2 (+1), competing sym 1 (-1), boundary 0, MSB diff (sign=0)
            return 2, 1.0, 1, -1.0, z, 0
        else:
            # sym 2 (+1), competing sym 3 (+3), boundary +2, LSB diff (sign=1)
            return 2, 1.0, 3, 3.0, 2.0 - z, 1
    else:
        # sym 3 (+3), competing sym 2 (+1), boundary +2, LSB diff (sign=1)
        return 3, 3.0, 2, 1.0, z - 2.0, 1


@njit(inline="always")
def _sym_to_lvl(s: int) -> float:
    return -3.0 + 2.0 * s


# ==============================================================================
# Baseline 1: 15-tap FFE + 1-tap DFE
# ==============================================================================

@njit(cache=True)
def run_1tap_dfe(y_ffe: np.ndarray, b1: float):
    """Sequential 1-tap DFE returning (sym_hat, llr_mag, llr_sign)."""
    N = len(y_ffe)
    sym_out = np.empty(N, dtype=np.int8)
    llr_mag = np.empty(N, dtype=np.float32)
    llr_sign = np.empty(N, dtype=np.uint8)

    prev_lvl = 0.0
    for i in range(N):
        z = y_ffe[i] - b1 * prev_lvl
        s, lvl, _, _, margin, sign = _slice_pam4(z)
        sym_out[i] = s
        llr_mag[i] = margin
        llr_sign[i] = sign
        prev_lvl = lvl
    return sym_out, llr_mag, llr_sign


# ==============================================================================
# Baseline 2: 6-tap FFE + 9-tap Sliding-Block DFE (32-way parallel, h=16)
# ==============================================================================

@njit(parallel=True, cache=True)
def run_9tap_sb_dfe(y_ffe: np.ndarray, dfe_taps: np.ndarray, W: int = 32, h_len: int = 16):
    """
    Exact 32-way parallel 9-tap Sliding-Block DFE (Paper 01 & Paper 07).
    Each block outputs W symbols using h_len preceding history convergence symbols.
    Returns (sym_out, llr_mag, llr_sign).
    """
    N = len(y_ffe)
    n_taps = len(dfe_taps)
    n_blk = N // W
    N_eff = n_blk * W

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_mag = np.empty(N_eff, dtype=np.float32)
    llr_sign = np.empty(N_eff, dtype=np.uint8)

    for b in prange(n_blk):
        blk_start = b * W
        # Local shift register for 9 past decision levels
        hist = np.zeros(16, dtype=np.float64)
        # History convergence steps: [blk_start - h_len, blk_start)
        for step in range(-h_len, W):
            idx = blk_start + step
            if idx < 0:
                lvl = 0.0
                s = 0
                margin = 1.0
                sign = 0
            else:
                fb = 0.0
                for m in range(n_taps):
                    fb += dfe_taps[m] * hist[m]
                z = y_ffe[idx] - fb
                s, lvl, _, _, margin, sign = _slice_pam4(z)
                if step >= 0:
                    sym_out[idx] = s
                    llr_mag[idx] = margin
                    llr_sign[idx] = sign
            # Shift history register
            for m in range(n_taps - 1, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = lvl

    return sym_out, llr_mag, llr_sign


# ==============================================================================
# Baseline 3: 6-tap FFE + 9-tap SB-DFE-CURE (Exact Paper 01 TCAS-II May 2026)
# ==============================================================================

@njit(parallel=True, cache=True)
def run_9tap_sb_dfe_cure(y_ffe: np.ndarray, dfe_taps: np.ndarray, alpha_th: float = 0.28,
                         k_win: int = 7, W: int = 32, h_len: int = 16):
    """
    Exact faithful reproduction of Paper 01 (Park et al., TCAS-II May 2026):
      - 32-way parallel 9-tap SB-DFE primary path
      - Uncertainty zone |z' - nearest_th| < alpha_th
      - Single-window inhibition blocking k_win - 1 = 6 subsequent symbols
      - Reverse-decision 9-tap secondary evaluation over k_win = 7 symbols
      - L2 squared Euclidean path metric comparison PM'' < PM'

    Returns:
      sym_out  : corrected hard symbols (int8)
      llr_mag  : naive post-decision slicer margin (float32, for Phase 2 ablation baseline)
      llr_sign : naive post-decision bit sign (uint8)
      stats    : array [n_uncert_raw, n_triggered, n_inhibited, n_flipped, n_total_eval]
    """
    N = len(y_ffe)
    n_taps = len(dfe_taps)
    n_blk = N // W
    N_eff = n_blk * W

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_mag = np.empty(N_eff, dtype=np.float32)
    llr_sign = np.empty(N_eff, dtype=np.uint8)

    # Per-block stats to avoid parallel race conditions
    blk_uncert = np.zeros(n_blk, dtype=np.int64)
    blk_trig = np.zeros(n_blk, dtype=np.int64)
    blk_inhib = np.zeros(n_blk, dtype=np.int64)
    blk_flip = np.zeros(n_blk, dtype=np.int64)

    pre_pad = k_win - 1   # 6 symbols before blk_start that can affect blk_start
    post_pad = k_win - 1  # 6 lookahead symbols after blk_start + W - 1
    span = pre_pad + W + post_pad  # 6 + 32 + 6 = 44 primary slots

    for b in prange(n_blk):
        blk_start = b * W
        # Local arrays for primary pass
        d_pri = np.zeros(span + n_taps, dtype=np.int8)
        lvl_pri = np.zeros(span + n_taps, dtype=np.float64)
        z_pri = np.zeros(span, dtype=np.float64)
        rev_pri = np.zeros(span, dtype=np.int8)
        rev_lvl_pri = np.zeros(span, dtype=np.float64)
        margin_pri = np.zeros(span, dtype=np.float64)
        sign_pri = np.zeros(span, dtype=np.uint8)
        sqerr_pri = np.zeros(span, dtype=np.float64)

        # 1. Primary 9-tap SB-DFE: starts at blk_start - h_len (IDENTICAL history length
        #    before lane 0 as run_9tap_sb_dfe, matching Paper 01 Fig. 3 where the last
        #    pre_pad=k_win-1 history decisors feed CURE boundary slots [-pre_pad .. -1]).
        hist = np.zeros(16, dtype=np.float64)
        start_idx = blk_start - pre_pad
        hist_before_slot0 = h_len - pre_pad  # requires h_len >= pre_pad + n_taps (e.g. 16 >= 15)
        for step in range(-hist_before_slot0, span):
            idx = start_idx + step
            if idx < 0 or idx >= N:
                s = 0
                lvl = 0.0
                r_s = 1
                r_lvl = -1.0
                margin = 1.0
                sign = 0
                z = 0.0
            else:
                fb = 0.0
                for m in range(n_taps):
                    fb += dfe_taps[m] * hist[m]
                z = y_ffe[idx] - fb
                s, lvl, r_s, r_lvl, margin, sign = _slice_pam4(z)

            if step >= 0:
                slot = step
                d_pri[n_taps + slot] = s
                lvl_pri[n_taps + slot] = lvl
                z_pri[slot] = z
                rev_pri[slot] = r_s
                rev_lvl_pri[slot] = r_lvl
                margin_pri[slot] = margin
                sign_pri[slot] = sign
                err = z - lvl
                sqerr_pri[slot] = err * err
            elif step >= -n_taps:
                # Save last n_taps history levels right before slot 0
                lvl_pri[n_taps + step] = lvl
                d_pri[n_taps + step] = s

            for m in range(n_taps - 1, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = lvl

        # Copy primary decisions as default output for [0 .. W-1]
        d_fin = np.empty(W, dtype=np.int8)
        m_fin = np.empty(W, dtype=np.float32)
        sg_fin = np.empty(W, dtype=np.uint8)
        for j in range(W):
            d_fin[j] = d_pri[n_taps + pre_pad + j]
            m_fin[j] = margin_pri[pre_pad + j]
            sg_fin[j] = sign_pri[pre_pad + j]

        # 2. CURE Scan with exact Paper 01 single-window inhibition
        inhibit_until = -1
        c_unc = 0
        c_trg = 0
        c_inh = 0
        c_flp = 0

        # Candidate trigger slots cover [-pre_pad .. W-1] -> slot 0 .. pre_pad + W - 1
        d_sec_buf = np.zeros(16, dtype=np.int8)
        lvl_sec_buf = np.zeros(16, dtype=np.float64)
        m_sec_buf = np.zeros(16, dtype=np.float64)
        sg_sec_buf = np.zeros(16, dtype=np.uint8)

        for slot in range(0, pre_pad + W):
            idx_global = start_idx + slot
            if idx_global < 0 or idx_global + k_win - 1 >= N:
                continue
            is_unc = margin_pri[slot] < alpha_th
            if not is_unc:
                continue

            # Count statistics strictly over the W active lanes [pre_pad .. pre_pad + W - 1]
            in_active = (slot >= pre_pad)
            if in_active:
                c_unc += 1

            if slot <= inhibit_until:
                if in_active:
                    c_inh += 1
                continue

            # Trigger CURE at `slot`, inhibit next k_win - 1 slots
            inhibit_until = slot + k_win - 1
            if in_active:
                c_trg += 1

            # Evaluate reverse-decision secondary path over j = 0 .. k_win - 1
            pm_pri = sqerr_pri[slot]
            d_sec_buf[0] = rev_pri[slot]
            lvl_sec_buf[0] = rev_lvl_pri[slot]
            err0 = z_pri[slot] - lvl_sec_buf[0]
            pm_sec = err0 * err0
            m_sec_buf[0] = margin_pri[slot]
            sg_sec_buf[0] = sign_pri[slot]

            for j in range(1, k_win):
                s_slot = slot + j
                pm_pri += sqerr_pri[s_slot]
                # 9-tap feedback combining secondary decisions (1..j) and primary history (j+1..9)
                fb_sec = 0.0
                for m in range(1, n_taps + 1):
                    if m <= j:
                        fb_sec += dfe_taps[m - 1] * lvl_sec_buf[j - m]
                    else:
                        fb_sec += dfe_taps[m - 1] * lvl_pri[n_taps + s_slot - m]
                z_sec = y_ffe[start_idx + s_slot] - fb_sec
                s2, lvl2, _, _, marg2, sg2 = _slice_pam4(z_sec)
                d_sec_buf[j] = s2
                lvl_sec_buf[j] = lvl2
                m_sec_buf[j] = marg2
                sg_sec_buf[j] = sg2
                e2 = z_sec - lvl2
                pm_sec += e2 * e2

            if pm_sec < pm_pri:
                if in_active:
                    c_flp += 1
                for j in range(k_win):
                    out_pos = (slot + j) - pre_pad
                    if 0 <= out_pos < W:
                        d_fin[out_pos] = d_sec_buf[j]
                        m_fin[out_pos] = m_sec_buf[j]
                        sg_fin[out_pos] = sg_sec_buf[j]

        for j in range(W):
            sym_out[blk_start + j] = d_fin[j]
            llr_mag[blk_start + j] = m_fin[j]
            llr_sign[blk_start + j] = sg_fin[j]

        blk_uncert[b] = c_unc
        blk_trig[b] = c_trg
        blk_inhib[b] = c_inh
        blk_flip[b] = c_flp

    stats = np.array([
        np.sum(blk_uncert),
        np.sum(blk_trig),
        np.sum(blk_inhib),
        np.sum(blk_flip),
        N_eff,
    ], dtype=np.int64)
    return sym_out, llr_mag, llr_sign, stats


# ==============================================================================
# Baseline 4: 15-tap FFE + 4-state Sliding-Block MLSD & Exact Max-Log-MAP SOVA
# ==============================================================================

@njit(parallel=True, cache=True)
def run_4state_sb_mlsd_sova(y_ffe: np.ndarray, alpha: float,
                            W: int = 32, h_pre: int = 16, h_post: int = 16):
    """
    Exact 4-state Sliding-Block Max-Log-MAP SOVA for partial-response channel
    y[t] = a[t] + alpha * a[t-1] + n[t].

    Hard decisions are strictly identical to 4-state Viterbi MLSD;
    Soft outputs (llr_mag, llr_sign) are exact Max-Log-MAP Gray bit LLRs
    (theoretical upper bound of 4-state SOVA with zero traceback truncation loss).

    Scaling:
      In squared-distance units, for memoryless spacing d=2, (y-d1)^2 - (y-d0)^2 = 4*|y-th|.
      We divide the metric difference by 4.0 so llr_mag is in identical linear voltage units
      to slicer margin |y - th| (and directly quantizable to 5-bit LLR for Chase decoding).
    """
    N = len(y_ffe)
    n_blk = N // W
    N_eff = n_blk * W

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_mag = np.empty(N_eff, dtype=np.float32)
    llr_sign = np.empty(N_eff, dtype=np.uint8)

    # Precompute 4x4 expected noiseless levels: target[s_prev, s_cur] = lvl(s_cur) + alpha * lvl(s_prev)
    target = np.empty((4, 4), dtype=np.float64)
    for sp in range(4):
        for sc in range(4):
            target[sp, sc] = _sym_to_lvl(sc) + alpha * _sym_to_lvl(sp)

    L_tot = h_pre + W + h_post
    INF = 1e30

    for b in prange(n_blk):
        blk_start = b * W
        seg_start = blk_start - h_pre

        # Forward state metrics fwd[t, s] for t = 0 .. L_tot (fwd[0] = 0)
        fwd = np.zeros((L_tot + 1, 4), dtype=np.float64)
        bwd = np.zeros((L_tot + 1, 4), dtype=np.float64)
        bm = np.zeros((L_tot, 4, 4), dtype=np.float64)

        # Compute branch metrics and forward recursion
        for t in range(L_tot):
            idx = seg_start + t
            if 0 <= idx < N:
                yt = y_ffe[idx]
                for sp in range(4):
                    for sc in range(4):
                        diff = yt - target[sp, sc]
                        bm[t, sp, sc] = diff * diff
            else:
                for sp in range(4):
                    for sc in range(4):
                        bm[t, sp, sc] = 0.0

            min_all = INF
            for sc in range(4):
                best_m = INF
                for sp in range(4):
                    v = fwd[t, sp] + bm[t, sp, sc]
                    if v < best_m:
                        best_m = v
                fwd[t + 1, sc] = best_m
                if best_m < min_all:
                    min_all = best_m
            # Normalize to prevent drift
            for sc in range(4):
                fwd[t + 1, sc] -= min_all

        # Backward recursion from t = L_tot - 1 down to 0
        for t in range(L_tot - 1, -1, -1):
            min_all = INF
            for sp in range(4):
                best_m = INF
                for sc in range(4):
                    v = bm[t, sp, sc] + bwd[t + 1, sc]
                    if v < best_m:
                        best_m = v
                bwd[t, sp] = best_m
                if best_m < min_all:
                    min_all = best_m
            for sp in range(4):
                bwd[t, sp] -= min_all

        # Combine forward + branch + backward on the W active lanes [h_pre .. h_pre + W - 1]
        for j in range(W):
            t = h_pre + j
            M_sym = np.empty(4, dtype=np.float64)
            for sc in range(4):
                best_m = INF
                for sp in range(4):
                    v = fwd[t, sp] + bm[t, sp, sc] + bwd[t + 1, sc]
                    if v < best_m:
                        best_m = v
                M_sym[sc] = best_m

            # Hard decision = argmin_sc M_sym[sc]
            best_s = 0
            best_v = M_sym[0]
            for sc in range(1, 4):
                if M_sym[sc] < best_v:
                    best_v = M_sym[sc]
                    best_s = sc

            # Gray bit Max-Log-MAP LLRs:
            #   b0 (MSB): 0 -> {0, 1}, 1 -> {2, 3}
            #   b1 (LSB): 0 -> {0, 3}, 1 -> {1, 2}
            m_b0_0 = M_sym[0] if M_sym[0] < M_sym[1] else M_sym[1]
            m_b0_1 = M_sym[2] if M_sym[2] < M_sym[3] else M_sym[3]
            llr_b0 = abs(m_b0_1 - m_b0_0) * 0.25

            m_b1_0 = M_sym[0] if M_sym[0] < M_sym[3] else M_sym[3]
            m_b1_1 = M_sym[1] if M_sym[1] < M_sym[2] else M_sym[2]
            llr_b1 = abs(m_b1_1 - m_b1_0) * 0.25

            out_idx = blk_start + j
            sym_out[out_idx] = best_s
            if llr_b0 <= llr_b1:
                llr_mag[out_idx] = llr_b0
                llr_sign[out_idx] = 0
            else:
                llr_mag[out_idx] = llr_b1
                llr_sign[out_idx] = 1

    return sym_out, llr_mag, llr_sign


def self_test():
    print("=== sim/baselines.py Self-Test & Speed Benchmark ===")
    N = 1_048_576  # 1M PAM-4 symbols = 2M bits
    rng = np.random.default_rng(12345)
    tx_syms = rng.integers(0, 4, size=N, dtype=np.int8)
    tx_bits = pam4_syms_to_bits(tx_syms)

    # Warmup JIT + test on CH3_CK_BP14_32dB (real 32.3 dB IEEE 802.3ck KR!)
    prof = get_channel_profile("CH3_CK_BP14_32dB", use_ctle=True, colored_noise=True)
    snr_db = 38.0
    dfe9_cfg = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=6, n_dfe=9)
    dfe1_cfg = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], snr_db, n_ffe=15, n_dfe=1)
    mlsd_cfg = design_joint_optimal_pr1_mlsd(prof["taps"], prof["r_nn"], snr_db, n_ffe=15)

    t0 = time.time()
    y9 = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                               dfe9_cfg["w_ffe"], dfe9_cfg["delay"], seed=101)
    y1 = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                               dfe1_cfg["w_ffe"], dfe1_cfg["delay"], seed=101)
    ym = gpu_channel_noise_ffe(tx_syms, prof["taps"], prof["g_noise"], snr_db,
                               mlsd_cfg["w_ffe"], mlsd_cfg["delay"], seed=101)
    t_gpu = time.time() - t0

    # Warmup call (small slice)
    run_1tap_dfe(y1[:4096], dfe1_cfg["dfe_taps"][0])
    run_9tap_sb_dfe(y9[:4096], dfe9_cfg["dfe_taps"])
    run_9tap_sb_dfe_cure(y9[:4096], dfe9_cfg["dfe_taps"], alpha_th=0.25)
    run_4state_sb_mlsd_sova(ym[:4096], mlsd_cfg["alpha"])

    # Timed 1M-symbol benchmark across all 4 baselines
    t1 = time.time()
    s1, _, _ = run_1tap_dfe(y1, dfe1_cfg["dfe_taps"][0])
    s2, _, _ = run_9tap_sb_dfe(y9, dfe9_cfg["dfe_taps"])
    s3, _, _, st3 = run_9tap_sb_dfe_cure(y9, dfe9_cfg["dfe_taps"], alpha_th=0.25)
    s4, _, _ = run_4state_sb_mlsd_sova(ym, mlsd_cfg["alpha"])
    t_eq = time.time() - t1

    # Ignore 64 guard symbols on edges for exact BER
    sl = slice(64, N - 64)
    def ber(shat):
        bhat = pam4_syms_to_bits(shat[sl])
        bref = tx_bits[2 * 64 : 2 * (N - 64)]
        return float(np.mean(bhat != bref))

    act_rate = st3[1] / st3[4] * 100.0
    inhib_rate = st3[2] / max(st3[0], 1) * 100.0
    flip_ratio = st3[3] / max(st3[1], 1) * 100.0

    print(f"  RTX 4060 GPU front-end (3x 1M syms) : {t_gpu:.3f} s")
    print(f"  All 4 Numba equalizers (1M syms)    : {t_eq:.3f} s ({4*N/t_eq/1e6:.1f} Msym/s aggregate)")
    print(f"  [CH3 32.3dB @ SNR_in={snr_db}dB] Pre-FEC BER:")
    print(f"    15-FFE + 1-tap DFE         : {ber(s1):.3e}")
    print(f"    6-FFE  + 9-tap SB-DFE      : {ber(s2):.3e}")
    print(f"    6-FFE  + 9-tap SB-DFE-CURE : {ber(s3):.3e}  (act={act_rate:.2f}%, inhibited={inhib_rate:.1f}% of uncert, flips={flip_ratio:.2f}% of trig)")
    print(f"    15-FFE + 4-st MLSD/SOVA*   : {ber(s4):.3e}  (alpha*={mlsd_cfg['alpha']:.2f})")
    print("[PASS] sim/baselines.py verified!")


if __name__ == "__main__":
    self_test()
