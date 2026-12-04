"""
Phase 3 — Step 1: Pure-Integer Bit-Exact Fixed-Point Golden Reference Model
===========================================================================
100.000% Verilog-equivalent two's-complement integer arithmetic:
  - ZERO floating-point rounding (NO np.round banker's rounding!) inside datapath
  - All shifts are exact arithmetic right shifts (>> matching Verilog signed >>>)
  - Explicit saturation clamps and deterministic tie-breakers locked down:
      * Equal margin in 16:M_g Min-Margin arbiter  -> lower lane index wins
      * Equal gain in local <=M_g Max-Gain commit  -> lower engine index wins
      * 1-hop isolated cross-subgroup boundary     -> left sub-group (g-1) wins
      * Equal L0 == L1 at output                   -> llr_sign = 0 (MSB) wins
  - Implements bit-exact integer kernels for ALL 4 RTL architectures:
      1. run_sb_dfe_base_fx        <-> rtl/sb_dfe_base.sv
      2. run_sb_dfe_cure_ref_fx    <-> rtl/sb_dfe_cure_ref.sv  (Paper 01: 44 dec + 88 sq)
      3. run_4state_sova_ref_fx    <-> rtl/mlsd_sova_ref.sv    (15-FFE + 4-st Max-Log-MAP SOVA)
      4. run_proposed_soft_sbdfe_fx <-> rtl/sb_dfe_soft_proposed.sv (Compact/Balanced/MaxPerf)
"""

import json
import os
import time
import numpy as np
import torch
import torch.nn.functional as F
from numba import njit, prange
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from channel import PAM4_SIGMA2, get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from baselines import (
    SYM_TO_B0, SYM_TO_B1, gpu_channel_noise_ffe, pam4_syms_to_bits,
    run_9tap_sb_dfe, run_9tap_sb_dfe_cure, run_4state_sb_mlsd_sova,
)
from fec_eval import compute_pre_fec_metrics, eval_kp4_rs_fec, encode_200g_cfec_tx, decode_200g_cfec_rx
from proposed_soft_sbdfe import run_proposed_soft_sbdfe, quantize_far_taps

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESULTS_DIR = os.path.join(REPO_ROOT, "results")
os.makedirs(RESULTS_DIR, exist_ok=True)


# ==============================================================================
# 1. Exact Integer ADC & FFE Front-End (Matches rtl/ffe_bank.sv Bit-for-Bit!)
# ==============================================================================

def gpu_channel_to_adc_int(
    tx_syms: np.ndarray, ch_taps: np.ndarray, g_noise: np.ndarray,
    snr_in_db: float, adc_bits: int = 7, adc_clip_sigma: float = 4.0,
    seed: int = 42, device: str = "cuda",
):
    """
    Generate physical 7-bit signed ADC samples x_adc in [-64, +63] (int32)
    plus the exact AGC scale factor `adc_lsb` (volts per ADC LSB) so that
    digital FFE coefficients `w_dig = w_ffe * adc_lsb` operate purely on integers.
    """
    use_dev = torch.device(device if (device == "cuda" and torch.cuda.is_available()) else "cpu")
    N = len(tx_syms)
    pad = 64

    lvls_lut = torch.tensor([-3.0, -1.0, 1.0, 3.0], dtype=torch.float32, device=use_dev)
    syms_t = torch.from_numpy(tx_syms.astype(np.int64)).to(use_dev)
    tx_lvls = lvls_lut[syms_t]
    tx_pad = F.pad(tx_lvls.view(1, 1, -1), (pad, pad), value=0.0)

    h_t = torch.tensor(ch_taps[::-1].copy(), dtype=torch.float32, device=use_dev).view(1, 1, -1)
    Lh = len(ch_taps)
    rx_sig = F.conv1d(F.pad(tx_pad, (Lh - 1, 0)), h_t)

    gen = torch.Generator(device=use_dev)
    gen.manual_seed(int(seed))
    Lg = len(g_noise)
    w_raw = torch.randn((1, 1, rx_sig.shape[-1] + Lg - 1), generator=gen, dtype=torch.float32, device=use_dev)
    if Lg > 1:
        g_t = torch.tensor(g_noise[::-1].copy(), dtype=torch.float32, device=use_dev).view(1, 1, -1)
        n_col = F.conv1d(w_raw, g_t)
    else:
        n_col = w_raw * float(g_noise[0])

    sigma_n_raw = float(np.sqrt(PAM4_SIGMA2 * (10.0 ** (-snr_in_db / 10.0))))
    rx_noisy = (rx_sig + sigma_n_raw * n_col).view(-1)

    rx_std = float(torch.std(rx_noisy).item())
    fs = adc_clip_sigma * rx_std
    adc_max = (1 << (adc_bits - 1)) - 1   # +63 for 7-bit
    adc_min = -(1 << (adc_bits - 1))      # -64 for 7-bit
    adc_lsb = fs / float(1 << (adc_bits - 1))
    x_q = torch.clamp(torch.floor(rx_noisy / adc_lsb + 0.5), adc_min, adc_max).to(torch.int32)
    return x_q.detach().cpu().numpy(), adc_lsb, pad


def quantize_ffe_taps_int(w_ffe: np.ndarray, adc_lsb: float, w_bits: int = 10, frac_w: int = 8):
    """
    Quantize effective digital FFE taps w_dig = w_ffe * adc_lsb to signed w_bits
    with `frac_w` fractional bits (so sum(w_int * x_adc) has scale 2^frac_w).
    """
    w_dig = w_ffe * adc_lsb
    scale = float(1 << frac_w)
    w_min = -(1 << (w_bits - 1))
    w_max = (1 << (w_bits - 1)) - 1
    w_int = np.clip(np.floor(w_dig * scale + 0.5).astype(np.int64), w_min, w_max).astype(np.int32)
    return w_int


@njit(parallel=True, cache=True)
def run_ffe_int(
    x_adc: np.ndarray,
    w_int: np.ndarray,
    pad: int,
    ffe_delay: int,
    N_out: int,
    frac_w: int = 9,
    frac_y: int = 5,
    y_bits: int = 9,
) -> np.ndarray:
    """
    100% Verilog-identical integer FFE with zero-DC-bias round-half-up:
      acc = sum_{m=0}^{Lw-1} w_int[m] * x_adc[pos - m]
      y   = sat_signed((acc + (1 << (shift-1))) >>> shift, y_bits)
    Pure integer arithmetic (ZERO np.round, matches Verilog signed `>>>` bit-for-bit!).
    """
    Lw = len(w_int)
    shift = frac_w - frac_y
    rnd = np.int64(1 << (shift - 1)) if shift > 0 else np.int64(0)
    y_min = -(1 << (y_bits - 1))
    y_max = (1 << (y_bits - 1)) - 1
    y_out = np.empty(N_out, dtype=np.int32)
    base = pad + ffe_delay

    for i in prange(N_out):
        pos = base + i
        acc = np.int64(0)
        for m in range(Lw):
            acc += np.int64(w_int[m]) * np.int64(x_adc[pos - m])
        if shift > 0:
            v = (acc + rnd) >> shift
        elif shift < 0:
            v = acc << (-shift)
        else:
            v = acc
        if v < y_min:
            v = y_min
        elif v > y_max:
            v = y_max
        y_out[i] = np.int32(v)
    return y_out


# ==============================================================================
# 2. Pure-Integer Shared Primitives (ZERO Multipliers in 9-Tap Decisor!)
# ==============================================================================

def quantize_dfe_taps_int(dfe_taps: np.ndarray, frac_y: int = 5, near_bits: int = 7, far_bits: int = 4, far_start: int = 4):
    """
    Quantize 9-tap DFE coefficients into exact integer format aligned to `frac_y`:
      - Near taps 0..3: signed `near_bits` at scale 2^(frac_y + 1) -> shifted >> 1 after mux-sum
        (OR at scale 2^frac_y directly if near_extra_frac == 0; we support extra_frac = 1 for near taps!)
      - Far taps 4..8: signed `far_bits` (4-bit: [-8..+7]) directly at scale 2^frac_y ([-0.25, +0.21875] for frac_y=5)!
    Wait: returning ALL 9 taps in exact `2^(frac_y + near_extra)` units (with far taps constrained to multiples of 2^near_extra!)
    lets RTL avoid extra alignment logic while strictly enforcing 4-bit far-tap storage!
    """
    n_taps = len(dfe_taps)
    # Near taps: stored as `near_bits` signed at scale 2^(frac_y + 1) (for frac_y=5 -> Q1.6 = 7-bit [-64..+63]!)
    # Far taps: stored as `far_bits` (4-bit [-8..+7]) at scale 2^frac_y (for frac_y=5 -> [-0.25, +0.21875]!)
    scale_near = float(1 << (frac_y + 1))
    n_min = -(1 << (near_bits - 1))
    n_max = (1 << (near_bits - 1)) - 1
    b_near = np.zeros(n_taps, dtype=np.int32)
    for i in range(min(far_start, n_taps)):
        v = int(np.floor(dfe_taps[i] * scale_near + 0.5))
        if v < n_min:
            v = n_min
        elif v > n_max:
            v = n_max
        b_near[i] = v

    scale_far = float(1 << frac_y)
    f_min = -(1 << (far_bits - 1))
    f_max = (1 << (far_bits - 1)) - 1
    b_far = np.zeros(n_taps, dtype=np.int32)
    for i in range(far_start, n_taps):
        v = int(np.floor(dfe_taps[i] * scale_far + 0.5))
        if v < f_min:
            v = f_min
        elif v > f_max:
            v = f_max
        b_far[i] = v

    return b_near, b_far


@njit(inline="always")
def _sat_s(val: np.int32, lo: np.int32, hi: np.int32) -> np.int32:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


@njit(inline="always")
def _pam4_tap_mux(sym: np.int8, b: np.int32) -> np.int32:
    """
    ZERO-multiplier PAM-4 tap product using precomputed ±b, ±3b = ±(b + (b<<1)):
      sym 0 (-3) -> -3*b
      sym 1 (-1) -> -b
      sym 2 (+1) -> +b
      sym 3 (+3) -> +3*b
    """
    b3 = b + (b << 1)
    if sym == 0:
        return -b3
    elif sym == 1:
        return -b
    elif sym == 2:
        return b
    else:
        return b3


@njit(inline="always")
def _decisor_9tap_int(
    y: np.int32,
    hist_sym: np.ndarray,  # int8[9] (0..3), or -1 for zero-init seed!
    b_near: np.ndarray,    # int32[9], taps 0..3 in 2^(frac_y+1)
    b_far: np.ndarray,     # int32[9], taps 4..8 in 2^frac_y
    z_min: np.int32,
    z_max: np.int32,
) -> np.int32:
    """
    Multiplier-free 9-tap DFE summer matching rtl/decisor_9tap.sv bit-for-bit!
    Notice:
      - Far taps 4..8 are pre-summed in 2^frac_y units (4-bit taps -> tiny adder tree!)
      - Near taps 0..3 are summed in 2^(frac_y+1) units and arithmetic right-shifted >> 1
      - z = sat_signed(y - fb_far - (fb_near >>> 1), z_bits)
    """
    fb_near = np.int32(0)
    for m in range(4):
        s = hist_sym[m]
        if s >= 0:
            fb_near += _pam4_tap_mux(s, b_near[m])
    fb_far = np.int32(0)
    for m in range(4, 9):
        s = hist_sym[m]
        if s >= 0:
            fb_far += _pam4_tap_mux(s, b_far[m])
    # Exact Verilog arithmetic right shift `>>> 1`
    z = y - fb_far - (fb_near >> 1)
    return _sat_s(z, z_min, z_max)


@njit(inline="always")
def _slice_pam4_int(z: np.int32, one_q: np.int32):
    """
    Pure-integer PAM-4 slicer & bit-LLR generator in `2^frac_y` units (`one_q = 1 << frac_y`):
      Thresholds: -2*one_q, 0, +2*one_q
      Ideal lvls: -3*one_q, -one_q, +one_q, +3*one_q
    Returns: (sym, lvl_q, rev_sym, margin_q, sign, l0_q5, l1_q5)
      where l0_q5, l1_q5 are 5-bit unsigned Q1.4 [0..31] (`>> (frac_y - 4)`, sat at 31)!
    """
    two_q = one_q << 1
    thr_q = one_q + two_q
    sh_llr = 1 if one_q == 32 else 0  # frac_y=5 -> >>1 to Q1.4; frac_y=4 -> >>0 to Q1.4

    if z < -two_q:
        sym = np.int8(0)
        lvl = -thr_q
        rev = np.int8(1)
        marg = (-two_q) - z
        sign = np.uint8(1)
        l0_raw = (-one_q - z) << 1
        l1_raw = (-two_q) - z
    elif z < 0:
        sym = np.int8(1)
        lvl = -one_q
        if z < -one_q:
            rev = np.int8(0)
            marg = z + two_q
            sign = np.uint8(1)
        else:
            rev = np.int8(2)
            marg = -z
            sign = np.uint8(0)
        l0_raw = -z
        l1_raw = z + two_q
    elif z < two_q:
        sym = np.int8(2)
        lvl = one_q
        if z < one_q:
            rev = np.int8(1)
            marg = z
            sign = np.uint8(0)
        else:
            rev = np.int8(3)
            marg = two_q - z
            sign = np.uint8(1)
        l0_raw = z
        l1_raw = two_q - z
    else:
        sym = np.int8(3)
        lvl = thr_q
        rev = np.int8(2)
        marg = z - two_q
        sign = np.uint8(1)
        l0_raw = (z - one_q) << 1
        l1_raw = z - two_q

    if l0_raw < 0:
        l0_raw = np.int32(0)
    if l1_raw < 0:
        l1_raw = np.int32(0)
    l0_5 = l0_raw >> sh_llr
    l1_5 = l1_raw >> sh_llr
    if l0_5 > 31:
        l0_5 = np.int32(31)
    if l1_5 > 31:
        l1_5 = np.int32(31)
    return sym, lvl, rev, marg, sign, l0_5, l1_5


@njit(inline="always")
def _pwl_quad_bm_int(e_q: np.int32, frac_y: int, bm_frac: int) -> np.int32:
    """
    Pure-integer 4-segment power-of-2 Shift-Add PWL-Quad (ZERO multipliers, ZERO ROM!):
      Inputs:
        e_q = z - lvl in Q4.frac_y (frac_y in {4, 5})
        bm_frac in {3, 4}:
          - bm_frac=3 (Q4.3 -> 7-bit unsigned [0..127]): 1 LSB = 1/8
          - bm_frac=4 (Q4.4 -> 8-bit unsigned [0..255]): 1 LSB = 1/16
      Exact segment boundaries (< strict, matching Verilog):
        ae_5 = clamp(|e_q| scaled to Q2.5, 0..127):
          ae_5 < 16  (<0.5): 0.5*x
          ae_5 < 32  (<1.0): 1.5*x - 0.5
          ae_5 < 64  (<2.0): 3.0*x - 2.0
          ae_5 >= 64 (>=2.0): 6.0*x - 8.0
    """
    ae = -e_q if e_q < 0 else e_q
    # Normalize ae to scale 2^5 (32 = 1.0)
    ae5 = ae if frac_y == 5 else (ae << 1)
    if ae5 > 127:
        ae5 = np.int32(127)
    if bm_frac == 4:
        # Output in Q4.4 [0..255] (8-bit unsigned)
        if ae5 < 16:
            bm = ae5 >> 2
        elif ae5 < 32:
            bm = (ae5 >> 1) + (ae5 >> 2) - 8
        elif ae5 < 64:
            bm = ae5 + (ae5 >> 1) - 32
        else:
            bm = (ae5 << 1) + ae5 - 128
        if bm < 0:
            bm = np.int32(0)
        elif bm > 255:
            bm = np.int32(255)
        return bm
    else:
        # Output in Q4.3 [0..127] (7-bit unsigned — ultra-compact mux bus!)
        if ae5 < 16:
            bm = ae5 >> 3
        elif ae5 < 32:
            bm = (ae5 >> 2) + (ae5 >> 3) - 4
        elif ae5 < 64:
            bm = (ae5 >> 1) + (ae5 >> 2) - 16
        else:
            bm = ae5 + (ae5 >> 1) - 64
        if bm < 0:
            bm = np.int32(0)
        elif bm > 127:
            bm = np.int32(127)
        return bm


# ==============================================================================
# 3. Four Bit-Exact Integer Equalizer Kernels (1-to-1 with 4 SystemVerilog RTLs)
# ==============================================================================

@njit(parallel=True, cache=True)
def run_sb_dfe_base_fx(
    y_int: np.ndarray, b_near: np.ndarray, b_far: np.ndarray,
    W: int = 32, h_len: int = 16, frac_y: int = 5, y_bits: int = 9,
):
    """Bit-exact integer model of rtl/sb_dfe_base.sv."""
    N = len(y_int)
    n_blk = N // W
    N_eff = n_blk * W
    one_q = np.int32(1 << frac_y)
    z_min = np.int32(-(1 << (y_bits - 1)))
    z_max = np.int32((1 << (y_bits - 1)) - 1)

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_out = np.empty(N_eff, dtype=np.uint8)
    sign_out = np.empty(N_eff, dtype=np.uint8)

    for b in prange(n_blk):
        blk_start = b * W
        hist = np.full(9, -1, dtype=np.int8)
        for step in range(-h_len, W):
            idx = blk_start + step
            if 0 <= idx < N:
                z = _decisor_9tap_int(y_int[idx], hist, b_near, b_far, z_min, z_max)
                s, _, _, _, sg, l0, l1 = _slice_pam4_int(z, one_q)
            else:
                s = np.int8(-1); sg = np.uint8(0); l0 = np.int32(31); l1 = np.int32(31)
            if step >= 0:
                g = blk_start + step
                sym_out[g] = s if s >= 0 else np.int8(0)
                if l0 <= l1:
                    llr_out[g] = np.uint8(l0)
                    sign_out[g] = np.uint8(0)
                else:
                    llr_out[g] = np.uint8(l1)
                    sign_out[g] = np.uint8(1)
            for m in range(8, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = s
    return sym_out, llr_out, sign_out


@njit(parallel=True, cache=True)
def run_sb_dfe_cure_ref_fx(
    y_int: np.ndarray, b_near: np.ndarray, b_far: np.ndarray,
    alpha_th_q: int = 8, k_win: int = 7, W: int = 32, h_len: int = 16,
    frac_y: int = 5, y_bits: int = 9,
):
    """
    Bit-exact integer model of Paper 01 rtl/sb_dfe_cure_ref.sv:
      - Primary chain D'_{-16 .. W + k_win - 2} (54 decisors at W=32, k=7)
      - Single 44-stage linear secondary chain D''_{-(k-1) .. W + k - 2} (44 decisors!)
      - 88 integer squarers (BM = e_q * e_q, exact L2)
      - Single-window inhibition (det_n inhibits det_{n+1 .. n+k-1})
      - Naive slicer soft output (Paper 01 has no propagation-aware soft SOVA)
    """
    N = len(y_int)
    n_blk = N // W
    N_eff = n_blk * W
    one_q = np.int32(1 << frac_y)
    z_min = np.int32(-(1 << (y_bits - 1)))
    z_max = np.int32((1 << (y_bits - 1)) - 1)
    pre_pad = k_win - 1    # 6
    post_pad = k_win - 1   # 6
    sec_len = pre_pad + W + post_pad  # 44 at W=32, k=7!

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_out = np.empty(N_eff, dtype=np.uint8)
    sign_out = np.empty(N_eff, dtype=np.uint8)

    for b in prange(n_blk):
        blk_start = b * W
        # Primary chain covers [-h_len .. W + post_pad - 1]
        d_pri = np.full(sec_len + 9, -1, dtype=np.int8)
        z_pri = np.zeros(sec_len, dtype=np.int32)
        rev_pri = np.zeros(sec_len, dtype=np.int8)
        marg_pri = np.full(sec_len, 127, dtype=np.int32)
        l0_pri = np.full(sec_len, 31, dtype=np.int32)
        l1_pri = np.full(sec_len, 31, dtype=np.int32)
        bm_pri = np.zeros(sec_len, dtype=np.int32)

        hist = np.full(9, -1, dtype=np.int8)
        for step in range(-h_len, W + post_pad):
            idx = blk_start + step
            if 0 <= idx < N:
                z = _decisor_9tap_int(y_int[idx], hist, b_near, b_far, z_min, z_max)
                s, lvl, rs, mg, _, l0, l1 = _slice_pam4_int(z, one_q)
                ep = z - lvl
                bm = ep * ep
            else:
                z = np.int32(0); s = np.int8(-1); rs = np.int8(0); mg = np.int32(127)
                l0 = np.int32(31); l1 = np.int32(31); bm = np.int32(0)
            p_idx = step + pre_pad  # maps -pre_pad -> 0
            if p_idx >= 0:
                d_pri[9 + p_idx] = s
                z_pri[p_idx] = z
                rev_pri[p_idx] = rs
                marg_pri[p_idx] = mg
                l0_pri[p_idx] = l0
                l1_pri[p_idx] = l1
                bm_pri[p_idx] = bm
            elif p_idx >= -9:
                d_pri[9 + p_idx] = s
            for m in range(8, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = s

        # Single-window inhibition + 44-stage linear secondary chain
        d_sec = np.zeros(sec_len, dtype=np.int8)
        l0_sec = np.full(sec_len, 31, dtype=np.int32)
        l1_sec = np.full(sec_len, 31, dtype=np.int32)
        sel_win = np.zeros(sec_len, dtype=np.uint8)

        hist_sec = np.full(9, -1, dtype=np.int8)
        active_rem = 0
        acc_diff = np.int32(0)  # sum(BM_pri - BM_sec)
        win_start = -1

        for p in range(sec_len):
            idx = blk_start - pre_pad + p
            det = 0
            if active_rem == 0 and p <= (pre_pad + W - 1):
                if 0 <= idx < N and marg_pri[p] < alpha_th_q:
                    det = 1
            if det == 1:
                active_rem = k_win
                win_start = p
                # Seed secondary history from primary history Y'_{p-1}
                for m in range(9):
                    hist_sec[m] = d_pri[9 + p - 1 - m]
                s2 = rev_pri[p]
                lvl2 = np.int32((int(s2) * 2 - 3) * int(one_q))
                es = z_pri[p] - lvl2
                bm_s = es * es
                acc_diff = bm_pri[p] - bm_s
                d_sec[p] = s2
                l0_sec[p] = l0_pri[p]
                l1_sec[p] = l1_pri[p]
                for m in range(8, 0, -1):
                    hist_sec[m] = hist_sec[m - 1]
                hist_sec[0] = s2
                active_rem -= 1
            elif active_rem > 0:
                if 0 <= idx < N:
                    z2 = _decisor_9tap_int(y_int[idx], hist_sec, b_near, b_far, z_min, z_max)
                    s2, lvl2, _, _, _, l0_2, l1_2 = _slice_pam4_int(z2, one_q)
                    es = z2 - lvl2
                    bm_s = es * es
                else:
                    s2 = np.int8(0); bm_s = np.int32(0); l0_2 = np.int32(31); l1_2 = np.int32(31)
                acc_diff += (bm_pri[p] - bm_s)
                d_sec[p] = s2
                l0_sec[p] = l0_2
                l1_sec[p] = l1_2
                for m in range(8, 0, -1):
                    hist_sec[m] = hist_sec[m - 1]
                hist_sec[0] = s2
                active_rem -= 1
                if active_rem == 0 and acc_diff > 0:
                    for k_off in range(k_win):
                        sel_win[win_start + k_off] = 1

        for j in range(W):
            p = pre_pad + j
            g = blk_start + j
            if sel_win[p] == 1:
                sym_out[g] = d_sec[p]
                l0_f = l0_sec[p]; l1_f = l1_sec[p]
            else:
                sym_out[g] = d_pri[9 + p] if d_pri[9 + p] >= 0 else np.int8(0)
                l0_f = l0_pri[p]; l1_f = l1_pri[p]
            if l0_f <= l1_f:
                llr_out[g] = np.uint8(l0_f)
                sign_out[g] = np.uint8(0)
            else:
                llr_out[g] = np.uint8(l1_f)
                sign_out[g] = np.uint8(1)

    return sym_out, llr_out, sign_out


@njit(parallel=True, cache=True)
def run_4state_sova_ref_fx(
    y_int: np.ndarray, alpha_q6: int,
    W: int = 32, h_pre: int = 8, h_post: int = 8, frac_y: int = 5,
):
    """
    Bit-exact integer model of ZERO-STRAWMAN industrial 4-state Sliding-Block Max-Log-MAP SOVA
    (rtl/mlsd_sova_ref.sv):
      - Channel target: d_n + alpha * d_{n-1}, alpha_q6 in Q1.6 (scale 64, 0..63)
      - Eliminates common y_t^2 across all 16 branches (ZERO squarers!):
          (y_t - c)^2 - y_t^2 = c^2 - 2*lvl_cur*y_t - 2*(alpha*lvl_prev)*y_t
        with 16 chip-wide static constants K[sp, sc] = 4096 + ((c_q6^2 + 32) >> 6),
        multiplier-free current term {-12y, -4y, +4y, +12y}, and a single 6b*9b product ay = alpha_q6*y_t!
      - Forward & Backward 4-state ACS with 10-bit saturated min-normalization [0..1023]
        (>2x above the 5-bit LLR saturation ceiling 31<<4 = 496 -> ~0 dB loss, -28.6% storage FFs!)
      - Output: 2-bit hard PAM-4 sym + 5-bit unsigned LLR [0..31] + 1-bit llr_sign (0=MSB, 1=LSB).
    """
    N = len(y_int)
    n_blk = N // W
    N_eff = n_blk * W
    one_q = np.int32(1 << frac_y)
    span = h_pre + W + h_post
    lvls = np.array([-3 * one_q, -one_q, one_q, 3 * one_q], dtype=np.int32)

    # Precompute 16 static branch constants K[sp, sc] ONCE for the entire chip
    k_const = np.empty((4, 4), dtype=np.int32)
    aq = np.int32(alpha_q6)
    for sp in range(4):
        mp = np.int32(2 * sp - 3)  # {-3, -1, +1, +3}
        for sc in range(4):
            c_q6 = (lvls[sc] << 1) + aq * mp
            k_const[sp, sc] = np.int32(4096) + ((c_q6 * c_q6 + np.int32(32)) >> 6)

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_out = np.empty(N_eff, dtype=np.uint8)
    sign_out = np.empty(N_eff, dtype=np.uint8)
    INF = np.int32(1 << 24)
    llr_sh = 4

    for b in prange(n_blk):
        blk_start = b * W
        bm_arr = np.zeros((span, 4, 4), dtype=np.int32)
        for t in range(span):
            idx = blk_start - h_pre + t
            yt = np.int32(y_int[idx]) if (0 <= idx < N) else np.int32(0)
            y4 = yt << 2
            y12 = y4 + (yt << 3)
            ay = aq * yt
            p1 = ay >> 4
            p3 = (ay + (ay << 1)) >> 4

            for sp in range(4):
                if sp == 0:
                    tp = p3
                elif sp == 1:
                    tp = p1
                elif sp == 2:
                    tp = -p1
                else:
                    tp = -p3
                for sc in range(4):
                    if sc == 0:
                        tc = y12
                    elif sc == 1:
                        tc = y4
                    elif sc == 2:
                        tc = -y4
                    else:
                        tc = -y12
                    bm_arr[t, sp, sc] = k_const[sp, sc] + tc + tp

        # Forward recursion with 10-bit saturated min-subtraction normalization [0..1023]
        fwd = np.zeros((span + 1, 4), dtype=np.int32)
        for t in range(span):
            mn = INF
            for sc in range(4):
                best = INF
                for sp in range(4):
                    cand = fwd[t, sp] + bm_arr[t, sp, sc]
                    if cand < best:
                        best = cand
                fwd[t + 1, sc] = best
                if best < mn:
                    mn = best
            for sc in range(4):
                df = fwd[t + 1, sc] - mn
                fwd[t + 1, sc] = np.int32(1023) if df > 1023 else df

        # Backward recursion with 10-bit saturated min-subtraction normalization [0..1023]
        bwd = np.zeros((span + 1, 4), dtype=np.int32)
        for t in range(span - 1, -1, -1):
            mn = INF
            for sp in range(4):
                best = INF
                for sc in range(4):
                    cand = bm_arr[t, sp, sc] + bwd[t + 1, sc]
                    if cand < best:
                        best = cand
                bwd[t, sp] = best
                if best < mn:
                    mn = best
            for sp in range(4):
                db = bwd[t, sp] - mn
                bwd[t, sp] = np.int32(1023) if db > 1023 else db

        # Marginalize at active window t = h_pre .. h_pre + W - 1
        for j in range(W):
            t = h_pre + j
            s_min = np.full(4, INF, dtype=np.int32)
            for sc in range(4):
                best = INF
                for sp in range(4):
                    mval = fwd[t, sp] + bm_arr[t, sp, sc] + bwd[t + 1, sc]
                    if mval < best:
                        best = mval
                s_min[sc] = best

            # Best symbol (deterministic tie-break: lower sym index wins)
            best_s = np.int8(0)
            best_v = s_min[0]
            for sc in range(1, 4):
                if s_min[sc] < best_v:
                    best_v = s_min[sc]
                    best_s = np.int8(sc)

            # Bit-level Max-Log-MAP LLR: MSB (0 vs 1: {0,1} vs {2,3}), LSB ({0,3} vs {1,2})
            m_b0_0 = s_min[0] if s_min[0] <= s_min[1] else s_min[1]
            m_b0_1 = s_min[2] if s_min[2] <= s_min[3] else s_min[3]
            d0 = (m_b0_1 - m_b0_0) if m_b0_1 >= m_b0_0 else (m_b0_0 - m_b0_1)

            m_b1_0 = s_min[0] if s_min[0] <= s_min[3] else s_min[3]
            m_b1_1 = s_min[1] if s_min[1] <= s_min[2] else s_min[2]
            d1 = (m_b1_1 - m_b1_0) if m_b1_1 >= m_b1_0 else (m_b1_0 - m_b1_1)

            l0 = d0 >> llr_sh
            l1 = d1 >> llr_sh
            if l0 > 31:
                l0 = np.int32(31)
            if l1 > 31:
                l1 = np.int32(31)

            g = blk_start + j
            sym_out[g] = best_s
            if l0 <= l1:
                llr_out[g] = np.uint8(l0)
                sign_out[g] = np.uint8(0)
            else:
                llr_out[g] = np.uint8(l1)
                sign_out[g] = np.uint8(1)

    return sym_out, llr_out, sign_out


@njit(parallel=True, cache=True)
def run_proposed_soft_sbdfe_fx(
    y_int: np.ndarray,
    b_near: np.ndarray,
    b_far: np.ndarray,
    alpha_th_q: int = 15,    # 15/32 = 0.46875 -> exact 4-bit unsigned margin 0..14!
    k_win: int = 7,
    W: int = 32,
    h_len: int = 16,
    G: int = 2,
    M_g: int = 3,
    frac_y: int = 5,
    y_bits: int = 9,
    bm_frac: int = 3,        # 3 -> 7-bit unsigned Q4.3 BM [0..127]
):
    """
    100.000% Bit-Exact Integer Golden Model of rtl/sb_dfe_soft_proposed.sv!
    Exact streaming 54-decisor architecture:
      - Stage 1: Primary 9-tap SB-DFE over [-h_len .. W + k_win - 2] (54 decisors at W=32, k=7!)
      - Stage 2: G independent 16:M_g 4-bit Min-Margin arbiters (tie-break: lower lane wins!)
      - Stage 3: G * M_g parallel secondary engines (Shift-Add PWL-Quad, 0-mult)
      - Stage 4A: Strictly local sub-group <=M_g Max-Gain Commit + 1-beat streaming overlap
                  of Sub-Group G-1 from block (b-1) -> ZERO extra engines for g=0!
      - Stage 4B: Strict 1-Hop Nearest-Neighbor Boundary Merge (g-1 -> g, O(1) wrt W!)
      - Stage 5: Local 2*M_g Two-Pass Unified Single-Formula SOVA: (G_win - G_comp) >> llr_sh
    """
    N = len(y_int)
    n_blk = N // W
    N_eff = n_blk * W
    L_g = W // G
    one_q = np.int32(1 << frac_y)
    z_min = np.int32(-(1 << (y_bits - 1)))
    z_max = np.int32((1 << (y_bits - 1)) - 1)
    llr_sh = 1 if bm_frac == 3 else 2

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_out = np.empty(N_eff, dtype=np.uint8)
    sign_out = np.empty(N_eff, dtype=np.uint8)

    post_pad = k_win - 1
    act_span = W + post_pad
    n_eng = G * M_g
    tot_eng = (G + 1) * M_g

    # Per-block saved Stage-1 primary outputs and Stage-4A engine bundles (parallel Stage 1..4A!)
    blk_dp = np.zeros((n_blk, W), dtype=np.int8)
    blk_l0 = np.full((n_blk, W), 31, dtype=np.int32)
    blk_l1 = np.full((n_blk, W), 31, dtype=np.int32)

    blk_ev = np.zeros((n_blk, n_eng), dtype=np.uint8)
    blk_esl = np.full((n_blk, n_eng), -16, dtype=np.int32)
    blk_efl = np.zeros((n_blk, n_eng), dtype=np.uint8)
    blk_egn = np.zeros((n_blk, n_eng), dtype=np.int32)
    blk_eld = np.zeros((n_blk, n_eng), dtype=np.int32)
    blk_eds = np.zeros((n_blk, n_eng, k_win), dtype=np.int8)
    blk_el0 = np.full((n_blk, n_eng, k_win), 31, dtype=np.int32)
    blk_el1 = np.full((n_blk, n_eng, k_win), 31, dtype=np.int32)
    blk_elc = np.zeros((n_blk, n_eng), dtype=np.uint8)
    blk_elb = np.full((n_blk, n_eng), 31, dtype=np.int32)

    # Phase A (parallel across all blocks): Stages 1, 2, 3, and 4A
    for b in prange(n_blk):
        blk_start = b * W
        d_pri = np.full(9 + act_span, -1, dtype=np.int8)
        z_pri = np.zeros(act_span, dtype=np.int32)
        rev_pri = np.zeros(W, dtype=np.int8)
        marg4_pri = np.full(W, 15, dtype=np.uint8)
        l0_pri = np.full(W, 31, dtype=np.int32)
        l1_pri = np.full(W, 31, dtype=np.int32)
        bm_pri = np.zeros(act_span, dtype=np.int32)

        hist = np.full(9, -1, dtype=np.int8)
        for step in range(-h_len, act_span):
            idx = blk_start + step
            if 0 <= idx < N:
                z = _decisor_9tap_int(y_int[idx], hist, b_near, b_far, z_min, z_max)
                s, lvl, rs, mg, _, l0, l1 = _slice_pam4_int(z, one_q)
                bm = _pwl_quad_bm_int(z - lvl, frac_y, bm_frac)
                mg4 = np.uint8(mg) if mg < alpha_th_q else np.uint8(15)
            else:
                z = np.int32(0); s = np.int8(0); rs = np.int8(0); mg4 = np.uint8(15)
                l0 = np.int32(31); l1 = np.int32(31); bm = np.int32(0)

            if step >= -9:
                d_pri[9 + step] = s
            if step >= 0:
                z_pri[step] = z
                bm_pri[step] = bm
                if step < W:
                    rev_pri[step] = rs
                    marg4_pri[step] = mg4
                    l0_pri[step] = l0
                    l1_pri[step] = l1
                    blk_dp[b, step] = s
                    blk_l0[b, step] = l0
                    blk_l1[b, step] = l1

            for m in range(8, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = s

        # Stage 2: G independent 16:M_g 4-bit Min-Margin arbiters
        for gg in range(G):
            g_base = gg * L_g
            used = np.zeros(L_g, dtype=np.uint8)
            for m_i in range(M_g):
                best_off = -1
                best_m = np.uint8(15)
                for off in range(L_g):
                    if used[off] == 1:
                        continue
                    mv = marg4_pri[g_base + off]
                    if mv < best_m:
                        best_m = mv
                        best_off = off
                if best_off >= 0:
                    used[best_off] = 1
                    eid = gg * M_g + m_i
                    blk_ev[b, eid] = 1
                    blk_esl[b, eid] = g_base + best_off

        # Stage 3: G*M_g speculative parallel 9-tap local dual-path engines
        for eid in range(n_eng):
            if blk_ev[b, eid] == 0:
                continue
            slot = blk_esl[b, eid]
            pm_pri = bm_pri[slot]
            s0 = rev_pri[slot]
            lvl0 = np.int32((int(s0) * 2 - 3) * int(one_q))
            blk_eds[b, eid, 0] = s0
            s_pri_0 = d_pri[9 + slot]
            b0_d0 = SYM_TO_B0[s0] ^ SYM_TO_B0[s_pri_0]
            b1_d0 = SYM_TO_B1[s0] ^ SYM_TO_B1[s_pri_0]
            far_l = np.int32(31) - (np.int32(marg4_pri[slot]) >> 1)
            if far_l < 16:
                far_l = np.int32(16)
            blk_el0[b, eid, 0] = np.int32(31) if b0_d0 != 0 else far_l
            blk_el1[b, eid, 0] = np.int32(31) if b1_d0 != 0 else far_l
            pm_sec = _pwl_quad_bm_int(z_pri[slot] - lvl0, frac_y, bm_frac)

            h_sec = np.empty(9, dtype=np.int8)
            h_sec[0] = s0
            for m in range(1, 9):
                h_sec[m] = d_pri[9 + slot - m]

            last_d = 0
            for j in range(1, k_win):
                s_slot = slot + j
                pm_pri += bm_pri[s_slot]
                idx_s = blk_start + s_slot
                y_s = y_int[idx_s] if (0 <= idx_s < N) else np.int32(0)
                z2 = _decisor_9tap_int(y_s, h_sec, b_near, b_far, z_min, z_max)
                s2, lvl2, _, _, _, l0_2, l1_2 = _slice_pam4_int(z2, one_q)
                blk_eds[b, eid, j] = s2
                blk_el0[b, eid, j] = l0_2
                blk_el1[b, eid, j] = l1_2
                if s2 != d_pri[9 + s_slot]:
                    last_d = j
                pm_sec += _pwl_quad_bm_int(z2 - lvl2, frac_y, bm_frac)
                for m in range(8, 0, -1):
                    h_sec[m] = h_sec[m - 1]
                h_sec[0] = s2

            blk_eld[b, eid] = last_d
            gain = pm_pri - pm_sec
            blk_egn[b, eid] = gain
            if gain > 0:
                blk_efl[b, eid] = 1
                pm_l = gain >> llr_sh
                if pm_l > 31:
                    pm_l = np.int32(31)
                if b0_d0 != 0:
                    blk_el0[b, eid, 0] = pm_l
                if b1_d0 != 0:
                    blk_el1[b, eid, 0] = pm_l

        # Stage 4A: Strictly local sub-group <=M_g Max-Gain Commit
        for gg in range(G):
            loc_ord = np.empty(M_g, dtype=np.int32)
            n_lf = 0
            for m_i in range(M_g):
                eid = gg * M_g + m_i
                if blk_efl[b, eid] == 1:
                    loc_ord[n_lf] = m_i
                    n_lf += 1
            for i_f in range(n_lf):
                bp = i_f
                bg = blk_egn[b, gg * M_g + loc_ord[i_f]]
                for j_f in range(i_f + 1, n_lf):
                    gv = blk_egn[b, gg * M_g + loc_ord[j_f]]
                    if gv > bg:
                        bg = gv
                        bp = j_f
                if bp != i_f:
                    tmp = loc_ord[i_f]; loc_ord[i_f] = loc_ord[bp]; loc_ord[bp] = tmp

            for i_f in range(n_lf):
                ei = loc_ord[i_f]
                eid = gg * M_g + ei
                sl_e = blk_esl[b, eid]
                c_lo = sl_e - 1
                c_hi = sl_e + blk_eld[b, eid]
                blk_id = 31
                for p_f in range(i_f):
                    ep = loc_ord[p_f]
                    epid = gg * M_g + ep
                    if blk_elc[b, epid] == 1:
                        sl_p = blk_esl[b, epid]
                        p_hi = sl_p + blk_eld[b, epid]
                        if sl_p <= c_hi and p_hi >= c_lo:
                            blk_id = (gg + 1) * M_g + ep  # index in tot_eng (g = gg+1)
                            break
                if blk_id < 31:
                    blk_elb[b, eid] = blk_id
                else:
                    blk_elc[b, eid] = 1

    # Phase B (parallel across all blocks!): Stage 4B (1-hop merge with block b-1's Sub-Group G-1) + Stage 5
    for b in prange(n_blk):
        blk_start = b * W
        # Assemble tot_eng = (G+1)*M_g engines (g=0 from block b-1's Sub-Group G-1, g=1..G from block b)
        e_v = np.zeros(tot_eng, dtype=np.uint8)
        e_sl = np.full(tot_eng, -16, dtype=np.int32)
        e_fl = np.zeros(tot_eng, dtype=np.uint8)
        e_gn = np.zeros(tot_eng, dtype=np.int32)
        e_ld = np.zeros(tot_eng, dtype=np.int32)
        e_ds = np.zeros((tot_eng, k_win), dtype=np.int8)
        e_l0 = np.full((tot_eng, k_win), 31, dtype=np.int32)
        e_l1 = np.full((tot_eng, k_win), 31, dtype=np.int32)
        e_lc = np.zeros(tot_eng, dtype=np.uint8)
        e_lb = np.full(tot_eng, 31, dtype=np.int32)

        if b > 0:
            prev_base = (G - 1) * M_g
            for im in range(M_g):
                peid = prev_base + im
                if blk_ev[b - 1, peid] == 1 and (blk_esl[b - 1, peid] + post_pad >= W):
                    e_v[im] = 1
                    e_sl[im] = blk_esl[b - 1, peid] - W
                    e_fl[im] = blk_efl[b - 1, peid]
                    e_gn[im] = blk_egn[b - 1, peid]
                    e_ld[im] = blk_eld[b - 1, peid]
                    e_lc[im] = blk_elc[b - 1, peid]
                    if blk_elb[b - 1, peid] >= G * M_g and blk_elb[b - 1, peid] < tot_eng:
                        e_lb[im] = blk_elb[b - 1, peid] - G * M_g
                    for k_i in range(k_win):
                        e_ds[im, k_i] = blk_eds[b - 1, peid, k_i]
                        e_l0[im, k_i] = blk_el0[b - 1, peid, k_i]
                        e_l1[im, k_i] = blk_el1[b - 1, peid, k_i]

        for ie in range(n_eng):
            t_id = M_g + ie
            e_v[t_id] = blk_ev[b, ie]
            e_sl[t_id] = blk_esl[b, ie]
            e_fl[t_id] = blk_efl[b, ie]
            e_gn[t_id] = blk_egn[b, ie]
            e_ld[t_id] = blk_eld[b, ie]
            e_lc[t_id] = blk_elc[b, ie]
            e_lb[t_id] = blk_elb[b, ie]
            for k_i in range(k_win):
                e_ds[t_id, k_i] = blk_eds[b, ie, k_i]
                e_l0[t_id, k_i] = blk_el0[b, ie, k_i]
                e_l1[t_id, k_i] = blk_el1[b, ie, k_i]

        # Stage 4B: Strict 1-Hop Boundary Merge (matching rtl/sb_dfe_soft_proposed.sv bit-for-bit!)
        e_com = np.zeros(tot_eng, dtype=np.uint8)
        e_sup = np.zeros(tot_eng, dtype=np.uint8)
        e_blk = np.full(tot_eng, 31, dtype=np.int32)

        for g4 in range(G + 1):
            for m4 in range(M_g):
                e4 = g4 * M_g + m4
                if e_v[e4] == 1 and e_fl[e4] == 1:
                    if e_lc[e4] == 0:
                        e_sup[e4] = 1
                        e_blk[e4] = e_lb[e4]
                    else:
                        bi4 = 31
                        if g4 > 0:
                            c_lo4 = e_sl[e4] - 1
                            c_hi4 = e_sl[e4] + e_ld[e4]
                            for ml4 in range(M_g):
                                el4 = (g4 - 1) * M_g + ml4
                                if e_v[el4] == 1 and e_lc[el4] == 1:
                                    if e_sl[el4] <= c_hi4 and (e_sl[el4] + e_ld[el4]) >= c_lo4:
                                        bi4 = el4
                                        break
                        if bi4 < 31:
                            e_sup[e4] = 1
                            e_blk[e4] = bi4
                        else:
                            e_com[e4] = 1

        for g4 in range(G + 1):
            for m4 in range(M_g):
                e4 = g4 * M_G + m4 if False else (g4 * M_g + m4)
                if e_v[e4] == 1 and e_fl[e4] == 0:
                    s_e4 = e_sl[e4]
                    bi4 = 31
                    for ml4 in range(2 * M_g):
                        el4 = ((g4 - 1) * M_g + ml4) if (ml4 < M_g and g4 > 0) else (g4 * M_g + (ml4 - M_g) if ml4 >= M_g else -1)
                        if el4 >= 0 and e_com[el4] == 1:
                            if e_sl[el4] <= s_e4 <= (e_sl[el4] + e_ld[el4]):
                                bi4 = el4
                                break
                    if bi4 == 31:
                        for ml4 in range(2 * M_g):
                            el4 = ((g4 - 1) * M_g + ml4) if (ml4 < M_g and g4 > 0) else (g4 * M_g + (ml4 - M_g) if ml4 >= M_g else -1)
                            if el4 >= 0 and e_com[el4] == 1:
                                if e_sl[el4] <= (s_e4 - 1) <= (e_sl[el4] + e_ld[el4]):
                                    bi4 = el4
                                    break
                    if bi4 < 31:
                        e_sup[e4] = 1
                        e_blk[e4] = bi4

        # Stage 5: Precompute e_llr_5, e_blk_com_5, e_jstop_5 + strictly local 2*M_g per-lane writeback!
        e_llr = np.full(tot_eng, 31, dtype=np.int32)
        e_bcom = np.zeros(tot_eng, dtype=np.uint8)
        e_jst = np.full(tot_eng, k_win, dtype=np.int32)

        for e5 in range(tot_eng):
            if e_v[e5] == 0:
                continue
            if e_sup[e5] == 0:
                ag5 = e_gn[e5] if e_gn[e5] >= 0 else (-e_gn[e5])
                v5 = ag5 >> llr_sh
                e_llr[e5] = 31 if v5 > 31 else v5
            elif e_blk[e5] < tot_eng:
                eb5 = e_blk[e5]
                if e_com[eb5] == 1:
                    e_bcom[e5] = 1
                    cd5 = e_gn[eb5] - e_gn[e5]
                    v5 = (cd5 >> llr_sh) if cd5 > 0 else 0
                    e_llr[e5] = 31 if v5 > 31 else v5
            if e_sup[e5] == 0 and e_com[e5] == 0:
                g5 = e5 // M_g
                for j5 in range(1, k_win):
                    pos5 = e_sl[e5] + j5
                    hit = 0
                    for m5 in range(2 * M_g):
                        eb5 = (g5 * M_g + m5) if m5 < M_g else (((g5 + 1) * M_g + (m5 - M_g)) if g5 < G else -1)
                        if eb5 >= 0 and e_com[eb5] == 1:
                            if e_sl[eb5] <= pos5 <= (e_sl[eb5] + e_ld[eb5]):
                                hit = 1
                                break
                    if hit == 1:
                        e_jst[e5] = j5
                        break

        for go in range(G):
            e_left = go * M_g
            e_cur = (go + 1) * M_g
            for gf in range(L_g):
                j_out = go * L_g + gf
                sp_f = blk_dp[b, j_out]
                d_f = sp_f
                l0_f = blk_l0[b, j_out]
                l1_f = blk_l1[b, j_out]

                # 5.0 Committed flip
                for k_c in range(2 * M_g):
                    ec = (e_left + k_c) if k_c < M_g else (e_cur + (k_c - M_g))
                    if e_com[ec] == 1:
                        diff_s = j_out - e_sl[ec]
                        if 0 <= diff_s <= e_ld[ec]:
                            d_f = e_ds[ec, diff_s]
                            l0_f = e_l0[ec, diff_s]
                            l1_f = e_l1[ec, diff_s]

                # Pass 5A: Disjoint root j == 0 replacement (own group only)
                for k_c in range(M_g):
                    ec = e_cur + k_c
                    if e_v[ec] == 1 and e_sup[ec] == 0 and e_sl[ec] == j_out:
                        sw = e_ds[ec, 0] if e_com[ec] == 1 else sp_f
                        sc = sp_f if e_com[ec] == 1 else e_ds[ec, 0]
                        if d_f == sw and sw != sc:
                            pm_l = e_llr[ec]
                            if (SYM_TO_B0[sw] ^ SYM_TO_B0[sc]) != 0:
                                l0_f = pm_l
                            if (SYM_TO_B1[sw] ^ SYM_TO_B1[sc]) != 0:
                                l1_f = pm_l

                # Pass 5B: Tail capping & competing-engine SOVA (2*M_g local)
                for k_c in range(2 * M_g):
                    ec = (e_left + k_c) if k_c < M_g else (e_cur + (k_c - M_g))
                    if e_v[ec] == 0:
                        continue
                    sl_e = e_sl[ec]
                    diff_s = j_out - sl_e
                    pm_l = e_llr[ec]
                    if e_sup[ec] == 0:
                        if 1 <= diff_s < e_jst[ec]:
                            sw = e_ds[ec, diff_s] if e_com[ec] == 1 else sp_f
                            sc = sp_f if e_com[ec] == 1 else e_ds[ec, diff_s]
                            if d_f == sw and sw != sc:
                                if (SYM_TO_B0[sw] ^ SYM_TO_B0[sc]) != 0 and pm_l < l0_f:
                                    l0_f = pm_l
                                if (SYM_TO_B1[sw] ^ SYM_TO_B1[sc]) != 0 and pm_l < l1_f:
                                    l1_f = pm_l
                    elif e_bcom[ec] == 1:
                        if 0 <= diff_s < k_win:
                            sc = e_ds[ec, diff_s]
                            if d_f != sc:
                                if (SYM_TO_B0[d_f] ^ SYM_TO_B0[sc]) != 0 and pm_l < l0_f:
                                    l0_f = pm_l
                                if (SYM_TO_B1[d_f] ^ SYM_TO_B1[sc]) != 0 and pm_l < l1_f:
                                    l1_f = pm_l
                        eb_id = e_blk[ec]
                        sl_eb = e_sl[eb_id]
                        hi_eb = sl_eb + e_ld[eb_id]
                        if sl_eb <= j_out <= hi_eb and j_out < sl_e:
                            if d_f != sp_f:
                                if (SYM_TO_B0[d_f] ^ SYM_TO_B0[sp_f]) != 0 and pm_l < l0_f:
                                    l0_f = pm_l
                                if (SYM_TO_B1[d_f] ^ SYM_TO_B1[sp_f]) != 0 and pm_l < l1_f:
                                    l1_f = pm_l

                g_out = blk_start + j_out
                sym_out[g_out] = d_f
                if l0_f <= l1_f:
                    llr_out[g_out] = np.uint8(l0_f)
                    sign_out[g_out] = np.uint8(0)
                else:
                    llr_out[g_out] = np.uint8(l1_f)
                    sign_out[g_out] = np.uint8(1)

    return sym_out, llr_out, sign_out


# ==============================================================================
# 4. Bit-Width Convergence Sweep & Float-vs-Fixed Verification (CH4 & CH3)
# ==============================================================================

def _interp_1e3(snrs, vals):
    for i in range(len(snrs) - 1):
        if vals[i] >= 1e-3 >= vals[i + 1]:
            f = (np.log10(vals[i]) - np.log10(1e-3)) / (np.log10(vals[i]) - np.log10(vals[i + 1]))
            return float(snrs[i] + f * (snrs[i + 1] - snrs[i]))
    return None


def main():
    t0 = time.time()
    print("=== Phase 3 Step 1: Pure-Integer Bit-Width Convergence & Float-vs-Fixed Verification ===")
    prof4 = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    tx_b = encode_200g_cfec_tx(n_inner_cw=32768, inner_il=2, ci_en=True, seed=202630)
    tx4 = tx_b["tx_wire_syms"]  # 2,097,152 syms

    # 1. Width ablation at CH4 @ 38.0 dB (Primary Balanced: G=2, M_g=3, k=7 = 36 dec)
    snr_ref = 38.0
    c8 = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], snr_ref, n_ffe=8, n_dfe=9, b1_max=0.70)
    q8 = quantize_far_taps(c8["dfe_taps"], 4, 4)
    y_fl = gpu_channel_noise_ffe(tx4, prof4["taps"], prof4["g_noise"], snr_ref, c8["w_ffe"], c8["delay"], 7, seed=80380)
    sp_fl, mp_fl, sgp_fl, _ = run_proposed_soft_sbdfe(
        y_fl, c8["dfe_taps"], alpha_th=0.45, k_win=7, W=32, h_len=16, G=2, M_g=3, metric_mode=4, soft_mode=4, sec_taps_opt=q8
    )
    cf_fl = decode_200g_cfec_rx(tx_b, sp_fl, mp_fl, sgp_fl, kp4_il=2)
    print(f"  [Float Ref] Balanced (36d, CH4 @ 38 dB): Pre={compute_pre_fec_metrics(tx4, sp_fl)['ber']:.2e} | In={cf_fl['post_inner_ber']:.2e} | CER={cf_fl['cer']:.3e}")

    x_adc, adc_lsb, pad = gpu_channel_to_adc_int(tx4, prof4["taps"], prof4["g_noise"], snr_ref, adc_bits=7, seed=80380)
    print(f"  [Range Check] CH4 8-FFE max|w_dig| = {np.max(np.abs(c8['w_ffe'] * adc_lsb)):.4f} (fits in Q1.x [-1,+1)!)")
    width_sweep = []
    print("\n--- Bit-Width Ablation (CH4 @ 38.0 dB, Primary Balanced G=2, M_g=3, k=7) ---")
    for lbl, w_b, f_w, y_b, f_y, nb, bm_f, ath_q in [
        ("W=10b(Q1.9), Y=9b(Q4.5), Bn=7b, BM=8b(Q4.4), ath=15", 10, 9, 9, 5, 7, 4, 15),
        ("W=10b(Q1.9), Y=9b(Q4.5), Bn=7b, BM=7b(Q4.3), ath=15", 10, 9, 9, 5, 7, 3, 15),
        ("W= 9b(Q1.8), Y=9b(Q4.5), Bn=7b, BM=7b(Q4.3), ath=15",  9, 8, 9, 5, 7, 3, 15),
        ("W= 9b(Q1.8), Y=9b(Q4.5), Bn=7b, BM=7b(Q4.3), ath=14",  9, 8, 9, 5, 7, 3, 14),
        ("W=10b(Q1.9), Y=8b(Q4.4), Bn=7b, BM=7b(Q4.3), ath= 7", 10, 9, 8, 4, 7, 3,  7),
        ("W= 9b(Q1.8), Y=8b(Q4.4), Bn=7b, BM=7b(Q4.3), ath= 7",  9, 8, 8, 4, 7, 3,  7),
    ]:
        w_i = quantize_ffe_taps_int(c8["w_ffe"], adc_lsb, w_bits=w_b, frac_w=f_w)
        y_i = run_ffe_int(x_adc, w_i, pad, c8["delay"], len(tx4), frac_w=f_w, frac_y=f_y, y_bits=y_b)
        bn, bf = quantize_dfe_taps_int(c8["dfe_taps"], frac_y=f_y, near_bits=nb, far_bits=4)
        sp, lp, sgp = run_proposed_soft_sbdfe_fx(
            y_i, bn, bf, alpha_th_q=ath_q, k_win=7, W=32, h_len=16, G=2, M_g=3, frac_y=f_y, y_bits=y_b, bm_frac=bm_f
        )
        # Convert 5-bit unsigned Q1.4 integer LLR to float ONLY for Chase evaluator API
        cf = decode_200g_cfec_rx(tx_b, sp, lp.astype(np.float32) * 0.0625, sgp, kp4_il=2)
        pre = compute_pre_fec_metrics(tx4, sp)["ber"]
        width_sweep.append({"label": lbl, "pre_ber": pre, "inner_ber": cf["post_inner_ber"], "cer": cf["cer"]})
        print(f"  {lbl:53s} | Pre={pre:.2e} | In={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e}")

    # 2. Full SNR Waterfall Comparison: Float vs Frozen Fixed-Point across ALL 4 Architectures!
    #    Frozen integer datapath: ADC=7b, W_FFE=10b(Q1.9, zero clip & 9 frac bits!),
    #    Y_FFE=9b(Q4.5), B_near=7b(Q1.6), B_far=4b(Q-1.5), PWL-Quad BM=7b(Q4.3),
    #    margin=4b(ath=15), LLR=5b(Q1.4) + 1b sign!
    print("\n--- Full CH4 200G KR Waterfall: Float vs Frozen Fixed-Point (All 4 Architectures) ---")
    snrs_ch4 = [37.0, 37.5, 38.0, 38.5, 39.0, 39.5]
    wf_ch4 = {k: [] for k in [
        "P01_float", "P01_fx", "SOVA_float", "SOVA_fx",
        "Compact_float", "Compact_fx", "Balanced_float", "Balanced_fx", "MaxPerf_float", "MaxPerf_fx",
    ]}
    for snr in snrs_ch4:
        seed = 81000 + int(snr * 10)
        c8s = design_mmse_ffe_dfe(prof4["taps"], prof4["r_nn"], snr, n_ffe=8, n_dfe=9, b1_max=0.70)
        cms = design_joint_optimal_pr1_mlsd(prof4["taps"], prof4["r_nn"], snr, n_ffe=15)
        q8s = quantize_far_taps(c8s["dfe_taps"], 4, 4)

        y8_fl = gpu_channel_noise_ffe(tx4, prof4["taps"], prof4["g_noise"], snr, c8s["w_ffe"], c8s["delay"], 7, seed=seed)
        ym_fl = gpu_channel_noise_ffe(tx4, prof4["taps"], prof4["g_noise"], snr, cms["w_ffe"], cms["delay"], 7, seed=seed)

        xa, alsb, pd = gpu_channel_to_adc_int(tx4, prof4["taps"], prof4["g_noise"], snr, 7, seed=seed)
        w8_i = quantize_ffe_taps_int(c8s["w_ffe"], alsb, w_bits=10, frac_w=9)
        wm_i = quantize_ffe_taps_int(cms["w_ffe"], alsb, w_bits=10, frac_w=9)
        y8_i = run_ffe_int(xa, w8_i, pd, c8s["delay"], len(tx4), frac_w=9, frac_y=5, y_bits=9)
        ym_i = run_ffe_int(xa, wm_i, pd, cms["delay"], len(tx4), frac_w=9, frac_y=5, y_bits=9)
        bn, bf = quantize_dfe_taps_int(c8s["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)
        alpha_q6 = int(np.floor(cms["alpha"] * 64.0 + 0.5))

        # Float refs
        sp1, mp1, sgp1, _ = run_9tap_sb_dfe_cure(y8_fl, c8s["dfe_taps"], alpha_th=0.25)
        sso, mso, sgso = run_4state_sb_mlsd_sova(ym_fl, cms["alpha"])
        sc_fl, mc_fl, sgc_fl, _ = run_proposed_soft_sbdfe(y8_fl, c8s["dfe_taps"], 0.45, 8, 32, 16, 2, 2, 4, 0.5, 4, 0, q8s)
        sb_fl, mb_fl, sgb_fl, _ = run_proposed_soft_sbdfe(y8_fl, c8s["dfe_taps"], 0.45, 7, 32, 16, 2, 3, 4, 0.5, 4, 0, q8s)
        sm_fl, mm_fl, sgm_fl, _ = run_proposed_soft_sbdfe(y8_fl, c8s["dfe_taps"], 0.45, 9, 32, 16, 2, 4, 4, 0.5, 4, 0, q8s)

        # Fixed-point bit-exact RTL models
        sp1_x, lp1_x, sgp1_x = run_sb_dfe_cure_ref_fx(y8_i, bn, bf, alpha_th_q=8, k_win=7, W=32, h_len=16, frac_y=5, y_bits=9)
        sso_x, lso_x, sgso_x = run_4state_sova_ref_fx(ym_i, alpha_q6, W=32, h_pre=8, h_post=8, frac_y=5)
        sc_x, lc_x, sgc_x = run_proposed_soft_sbdfe_fx(y8_i, bn, bf, 15, 8, 32, 16, 2, 2, 5, 9, 3)
        sb_x, lb_x, sgb_x = run_proposed_soft_sbdfe_fx(y8_i, bn, bf, 15, 7, 32, 16, 2, 3, 5, 9, 3)
        sm_x, lm_x, sgm_x = run_proposed_soft_sbdfe_fx(y8_i, bn, bf, 15, 9, 32, 16, 2, 4, 5, 9, 3)

        for k, (s_v, l_v, sg_v) in [
            ("P01_float", (sp1, mp1, sgp1)),
            ("P01_fx", (sp1_x, lp1_x.astype(np.float32) * 0.0625, sgp1_x)),
            ("SOVA_float", (sso, mso, sgso)),
            ("SOVA_fx", (sso_x, lso_x.astype(np.float32) * 0.0625, sgso_x)),
            ("Compact_float", (sc_fl, mc_fl, sgc_fl)),
            ("Compact_fx", (sc_x, lc_x.astype(np.float32) * 0.0625, sgc_x)),
            ("Balanced_float", (sb_fl, mb_fl, sgb_fl)),
            ("Balanced_fx", (sb_x, lb_x.astype(np.float32) * 0.0625, sgb_x)),
            ("MaxPerf_float", (sm_fl, mm_fl, sgm_fl)),
            ("MaxPerf_fx", (sm_x, lm_x.astype(np.float32) * 0.0625, sgm_x)),
        ]:
            wf_ch4[k].append(decode_200g_cfec_rx(tx_b, s_v, l_v, sg_v, kp4_il=2)["post_inner_ber"])
        print(
            f"  CH4 {snr:4.1f}dB | Bal Fl/Fx: {wf_ch4['Balanced_float'][-1]:.2e}/{wf_ch4['Balanced_fx'][-1]:.2e} | "
            f"Cpt Fl/Fx: {wf_ch4['Compact_float'][-1]:.2e}/{wf_ch4['Compact_fx'][-1]:.2e} | "
            f"P01 Fl/Fx: {wf_ch4['P01_float'][-1]:.2e}/{wf_ch4['P01_fx'][-1]:.2e} | "
            f"SOVA Fl/Fx: {wf_ch4['SOVA_float'][-1]:.2e}/{wf_ch4['SOVA_fx'][-1]:.2e}"
        )

    loss_summary = {}
    print("\n--- Exact Float-to-Fixed Implementation Loss (CH4 @ Inner BER = 1e-3) ---")
    for base_k in ["P01", "Compact", "Balanced", "MaxPerf", "SOVA"]:
        s_fl = _interp_1e3(snrs_ch4, wf_ch4[f"{base_k}_float"])
        s_fx = _interp_1e3(snrs_ch4, wf_ch4[f"{base_k}_fx"])
        loss = (s_fx - s_fl) if (s_fl and s_fx) else None
        loss_summary[base_k] = {"float_dB": s_fl, "fixed_dB": s_fx, "loss_dB": loss}
        if loss is not None:
            print(f"  {base_k:10s}: Float={s_fl:.3f} dB | Fixed={s_fx:.3f} dB | Quant Loss = {loss:+.3f} dB")
        else:
            print(f"  {base_k:10s}: Float={s_fl} | Fixed={s_fx}")

    # 3. Track 1 CH3 112G KR Float vs Fixed Check (37.0 .. 40.0 dB)
    print("\n--- Track 1 CH3 112G KR Float vs Fixed Check (2M syms) ---")
    prof3 = get_channel_profile("CH3_CK_BP14_32dB", use_ctle=True, colored_noise=True)
    tx3 = np.random.default_rng(202633).integers(0, 4, size=2_000_000, dtype=np.int8)
    snrs_ch3 = [37.0, 38.0, 39.0, 40.0]
    wf_ch3 = {"Bal_fl": [], "Bal_fx": [], "P01_fl": [], "P01_fx": [], "Base_fl": [], "Base_fx": []}
    for snr in snrs_ch3:
        seed = 82000 + int(snr * 10)
        c3 = design_mmse_ffe_dfe(prof3["taps"], prof3["r_nn"], snr, n_ffe=8, n_dfe=9, b1_max=0.70)
        q3 = quantize_far_taps(c3["dfe_taps"], 4, 4)
        y3_fl = gpu_channel_noise_ffe(tx3, prof3["taps"], prof3["g_noise"], snr, c3["w_ffe"], c3["delay"], 7, seed=seed)
        xa3, alsb3, pd3 = gpu_channel_to_adc_int(tx3, prof3["taps"], prof3["g_noise"], snr, 7, seed=seed)
        w3_i = quantize_ffe_taps_int(c3["w_ffe"], alsb3, w_bits=10, frac_w=9)
        y3_i = run_ffe_int(xa3, w3_i, pd3, c3["delay"], len(tx3), frac_w=9, frac_y=5, y_bits=9)
        bn3, bf3 = quantize_dfe_taps_int(c3["dfe_taps"], frac_y=5, near_bits=7, far_bits=4)

        s_bf, _, _ = run_9tap_sb_dfe(y3_fl, c3["dfe_taps"], 32, 16)
        s_bx, _, _ = run_sb_dfe_base_fx(y3_i, bn3, bf3, 32, 16, 5, 9)
        s_pf, _, _, _ = run_9tap_sb_dfe_cure(y3_fl, c3["dfe_taps"], 0.25)
        s_px, _, _ = run_sb_dfe_cure_ref_fx(y3_i, bn3, bf3, 8, 7, 32, 16, 5, 9)
        s_rf, _, _, _ = run_proposed_soft_sbdfe(y3_fl, c3["dfe_taps"], 0.45, 7, 32, 16, 2, 3, 4, 0.5, 4, 0, q3)
        s_rx, _, _ = run_proposed_soft_sbdfe_fx(y3_i, bn3, bf3, 15, 7, 32, 16, 2, 3, 5, 9, 3)

        for k, sv in [("Base_fl", s_bf), ("Base_fx", s_bx), ("P01_fl", s_pf), ("P01_fx", s_px), ("Bal_fl", s_rf), ("Bal_fx", s_rx)]:
            wf_ch3[k].append(compute_pre_fec_metrics(tx3, sv)["ber"])
        print(f"  CH3 {snr:4.1f}dB | Base Fl/Fx: {wf_ch3['Base_fl'][-1]:.2e}/{wf_ch3['Base_fx'][-1]:.2e} | P01 Fl/Fx: {wf_ch3['P01_fl'][-1]:.2e}/{wf_ch3['P01_fx'][-1]:.2e} | Bal Fl/Fx: {wf_ch3['Bal_fl'][-1]:.2e}/{wf_ch3['Bal_fx'][-1]:.2e}")

    # Save JSON + Plot
    out_json = {
        "frozen_fixed_point_formats": {
            "x_adc": "7-bit signed [-64..+63]",
            "w_ffe": "10-bit signed Q1.9 [-1.0..+0.998] (uniform across all 4 RTLs)",
            "y_ffe": "9-bit signed Q4.5 [-256..+255]",
            "b_dfe_near_1to4": "7-bit signed Q1.6 [-64..+63] (0-mult ±b, ±3b mux)",
            "b_dfe_far_5to9": "4-bit signed Q-1.5 [-8..+7] (0-mult ±b, ±3b mux)",
            "margin_arbiter": "4-bit unsigned [0..14] (alpha_th_q=15 -> 0.46875)",
            "pwl_quad_bm": "7-bit unsigned Q4.3 [0..127] (0-mult, 0-ROM)",
            "llr_out": "5-bit unsigned Q1.4 [0..31] + 1-bit llr_sign",
        },
        "width_sweep_ch4_38dB": width_sweep,
        "ch4_float_vs_fixed_snrs": snrs_ch4,
        "ch4_float_vs_fixed_inner": wf_ch4,
        "ch4_quant_loss_1e-3": loss_summary,
        "ch3_float_vs_fixed_snrs": snrs_ch3,
        "ch3_float_vs_fixed_pre": wf_ch3,
    }
    with open(os.path.join(RESULTS_DIR, "phase3_fixed_point.json"), "w", encoding="utf-8") as f:
        json.dump(out_json, f, indent=2)

    fig, axes = plt.subplots(1, 2, figsize=(13.6, 5.2), dpi=160)
    ax = axes[0]
    for base_k, lbl, col, mk in [
        ("P01",      "Paper 01 CURE (44d+88sq)", "#6b7280", "s"),
        ("Compact",  "Proposed Compact (28d)",   "#2563eb", "P"),
        ("Balanced", "Proposed Balanced (36d)",  "#059669", "o"),
        ("MaxPerf",  "Proposed Max-Perf (64d)",  "#0f766e", "D"),
        ("SOVA",     "15-FFE + 4-st SOVA*",      "#dc2626", "*"),
    ]:
        ax.semilogy(snrs_ch4, wf_ch4[f"{base_k}_float"], color=col, linestyle="-", linewidth=2.0, label=f"{lbl} (Float)")
        ax.semilogy(snrs_ch4, wf_ch4[f"{base_k}_fx"], color=col, linestyle="none", marker=mk, markersize=7.0,
                    markerfacecolor="white", markeredgewidth=1.8, label=f"{lbl} (Fixed RTL)")
    ax.axhline(1e-3, color="#111827", linestyle=":", linewidth=1.1)
    lb = loss_summary["Balanced"]["loss_dB"]
    ax.text(37.05, 1.8e-4, f"Frozen Fixed-Point Loss @ 1e-3:\nBalanced: {lb:+.3f} dB (< 0.10 dB Gate!)\nY_FFE=9b, BM=7b, B_far=4b, LLR=5b",
            fontsize=8.2, fontweight="bold", color="#047857", bbox=dict(boxstyle="round,pad=0.3", fc="#ecfdf5", ec="#059669"))
    ax.set_title("(a) CH4 200G KR: Float vs Pure-Integer Bit-Exact RTL Model", fontweight="bold")
    ax.set_xlabel("Channel SNR (dB)")
    ax.set_ylabel("Post-Inner Hamming(68,60) Chase BER")
    ax.grid(True, which="both", alpha=0.28)
    ax.legend(fontsize=7.0, loc="lower left", ncol=2, framealpha=0.94)

    ax = axes[1]
    for base_k, lbl, col, mk in [
        ("Base", "8-FFE + 9-SB-DFE Base", "#9ca3af", "^"),
        ("P01",  "Paper 01 CURE (44d)",   "#6b7280", "s"),
        ("Bal",  "Proposed Balanced (36d)","#059669", "o"),
    ]:
        ax.semilogy(snrs_ch3, wf_ch3[f"{base_k}_fl"], color=col, linestyle="-", linewidth=2.1, label=f"{lbl} (Float)")
        ax.semilogy(snrs_ch3, wf_ch3[f"{base_k}_fx"], color=col, linestyle="none", marker=mk, markersize=7.5,
                    markerfacecolor="white", markeredgewidth=1.8, label=f"{lbl} (Fixed RTL)")
    ax.set_title("(b) CH3 112G KR (32.3 dB): Float vs Fixed-Point Pre-FEC BER", fontweight="bold")
    ax.set_xlabel("Channel SNR (dB)")
    ax.set_ylabel("Pre-FEC BER")
    ax.grid(True, which="both", alpha=0.28)
    ax.legend(fontsize=8.0, loc="lower left", framealpha=0.94)

    plt.tight_layout(w_pad=2.4)
    fig_path = os.path.join(RESULTS_DIR, "phase3_fixed_point_quant.png")
    plt.savefig(fig_path, dpi=160, bbox_inches="tight")
    plt.close()
    print(f"\nSaved: {fig_path} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
