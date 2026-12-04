"""
Phase 2.5 Core Original Architecture (Reviewer-#2 Hardened):
Error-Propagation-Aware Sparse Local-Trellis Soft-Output SB-DFE
===============================================================
RTL-true bit-accurate behavioral kernel uniting two tightly coupled original pillars:

Pillar 1 (Algorithmic Originality — Unified Single-Formula Max-Log-MAP SOVA):
  Define hypothesis gain relative to the primary 9-tap SB-DFE path P_pri:
      G(P) = PM(P_pri) - PM(P),   with G(P_pri) == 0.
  Then EVERY soft-reliability update (active non-flipping, committed flip, and
  superseded competing engine e vs committed winner e_b) collapses into ONE exact
  Max-Log-MAP algebraic identity:
      L_seq(P_win, P_comp) = 0.25 * (G(P_win) - G(P_comp)) >= 0
  applied via a zero-overhead Two-Pass Commutative structure:
    - Pass 5A (Disjoint root j == 0): replace raw 1-symbol slicer LLR with sequence
      LLR L_seq so verified-correct false alarms are boosted out of Chase Q=6.
    - Pass 5B (Propagated tail j >= 1 & superseded competing paths): bit-level
      min-capping L^(b)[n+j] <- min(L^(b)[n+j], L_seq) across differing Gray bits,
      automatically redirecting llr_sign (MSB/LSB) and handling 1- & 2-level jumps.
  ZERO Prefix-Merge registers, ZERO full-span re-merge tables!

Pillar 2 (Microarchitectural Originality — True O(1) Partitioned Shared-Pool):
  - Partitions W-way parallel block into G independent sub-groups of L_g = W/G lanes
    (e.g., W=32 -> G=2 x 16-lane; W=64 -> G=4 x 16-lane).
  - Strictly local L_g:M_g Min-Margin Top-M_g arbitration + strictly local <=M_g
    Max-Gain commit sorting inside each sub-group (ZERO global cross-block sort!).
  - Exact streaming cross-subgroup & cross-block overlap continuity (k_win - 1 tail).
  - True secondary 9-tap decisor count = G * M_g * (k_win - 1) vs Paper 01's static
    linear chain of W + 2*(k-1) = 44 decisors (+ 88 squarers) at W=32, k=7:
      * Compact  (G=2, M_g=2, k=8): 4 eng = 28 sec dec (-36.4% vs 44), 0 squarers
      * Balanced (G=2, M_g=3, k=7): 6 eng = 36 sec dec (-18.2% vs 44), 0 squarers [Primary]
      * Max-Perf (G=2, M_g=4, k=9): 8 eng = 64 sec dec (+45.5% vs 44), 0 squarers

Circuit Implementation Details (explicitly secondary, NOT main claims):
  - 4-segment power-of-2 Shift-Add PWL-Quad branch metric (0 multipliers, 0 ROM)
  - 4-bit far-tap quantization (taps 5..9), 5-bit unsigned Chase output LLR, ICG.
"""

import time
import numpy as np
from numba import njit, prange

from baselines import _slice_pam4, SYM_TO_B0, SYM_TO_B1, gpu_channel_noise_ffe
from channel import get_channel_profile, design_mmse_ffe_dfe, design_joint_optimal_pr1_mlsd
from fec_eval import compute_pre_fec_metrics, encode_200g_cfec_tx, decode_200g_cfec_rx


@njit(inline="always")
def _slicer_bit_llrs(z: float, s: int):
    """
    Exact initial Gray-coded PAM-4 bit LLRs (L0 for MSB, L1 for LSB) in linear
    voltage units matching 0.25 * (e2_alt - e2_best) (identical scale to 4-state SOVA):
      sym 0 (-3, 00): L0 = 2*(-1 - z),  L1 = -2 - z
      sym 1 (-1, 01): L0 = -z,          L1 = z + 2
      sym 2 (+1, 11): L0 = z,           L1 = 2 - z
      sym 3 (+3, 10): L0 = 2*(z - 1),   L1 = z - 2
    """
    if s == 0:
        l0 = 2.0 * (-1.0 - z)
        l1 = -2.0 - z
    elif s == 1:
        l0 = -z
        l1 = z + 2.0
    elif s == 2:
        l0 = z
        l1 = 2.0 - z
    else:
        l0 = 2.0 * (z - 1.0)
        l1 = z - 2.0
    if l0 < 0.0:
        l0 = 0.0
    if l1 < 0.0:
        l1 = 0.0
    return l0, l1


@njit(inline="always")
def _branch_metric(e_val: float, metric_mode: int) -> float:
    """
    Branch metric |z - lvl| transform (100% RTL-identical models):
      0 : Exact float L2 (e^2)                          — theoretical Gaussian ceiling
      1 : Pure L1 (|e|)                                 — linear magnitude (ablation)
      2 : 5-bit |e|->e^2 LUT (32 entries, u2.3 -> u4.4) — ~35 gates, ZERO multipliers
      3 : 6-bit |e|->e^2 LUT (64 entries, u2.4 -> u4.4) — ~65 gates, ZERO multipliers
      4 : 4-seg Shift-Add PWL-Quad (0 mult, 0 ROM)      — FROZEN hardware metric
    """
    ae = abs(e_val)
    if metric_mode == 0:
        return ae * ae
    elif metric_mode == 1:
        return ae
    elif metric_mode == 2:
        q = int(ae * 8.0 + 0.5)
        if q > 31:
            q = 31
        lut_u44 = (q * q + 2) >> 2
        return lut_u44 * 0.0625
    elif metric_mode == 3:
        q = int(ae * 16.0 + 0.5)
        if q > 63:
            q = 63
        lut_u44 = (q * q + 8) >> 4
        return lut_u44 * 0.0625
    else:
        # 4-segment power-of-2 shift-add PWL quadratic (exact at 0, 0.5, 1, 2, 4;
        # linear Huber-like tail for |e|>=2 prevents noise outliers hijacking PM):
        #   [0.0, 0.5): |e| >> 1
        #   [0.5, 1.0): |e| + (|e| >> 1) - 0.5
        #   [1.0, 2.0): (|e| << 1) + |e| - 2.0
        #   [2.0, inf): (|e| << 2) + (|e| << 1) - 8.0
        if ae < 0.5:
            return 0.5 * ae
        elif ae < 1.0:
            return 1.5 * ae - 0.5
        elif ae < 2.0:
            return 3.0 * ae - 2.0
        else:
            return 6.0 * ae - 8.0


def quantize_far_taps(dfe_taps: np.ndarray, far_start_idx: int = 4, n_bits: int = 4) -> np.ndarray:
    """
    Quantize far DFE taps (taps 5..9, 0-based indices 4..8) to signed n_bits
    over range [-0.25, +0.25] (step = 0.25 / (2^(n_bits-1)-1)).
    """
    if n_bits <= 0:
        return dfe_taps.copy()
    out = dfe_taps.copy()
    max_int = (1 << (n_bits - 1)) - 1
    fs = 0.25
    step = fs / max_int
    for i in range(far_start_idx, len(out)):
        v = np.clip(out[i], -fs, fs)
        out[i] = np.round(v / step) * step
    return out


@njit(parallel=True, cache=True)
def run_proposed_soft_sbdfe(
    y_ffe: np.ndarray,
    dfe_taps: np.ndarray,
    alpha_th: float = 0.45,
    k_win: int = 7,
    W: int = 32,
    h_len: int = 16,
    G: int = 2,
    M_g: int = 3,
    metric_mode: int = 4,    # 0=L2, 1=L1, 2=5-bit LUT, 3=6-bit LUT, 4=Shift-Add PWL-Quad [FROZEN]
    gamma: float = 0.50,     # used ONLY when metric_mode == 1 (L1 ablation)
    soft_mode: int = 4,      # 0=hard_const, 1=naive_slicer, 2=root_j0_only, 3=mag_only_keep_sign, 4=full_unified_sova
    arb_mode: int = 0,       # 0=min_margin_priority (Proposed), 1=first_hot (ablation)
    sec_taps_opt: np.ndarray = np.empty(0, dtype=np.float64),
):
    """
    RTL-true O(1) Partitioned Non-Blocking Shared-Pool 9-Tap Local-Trellis Soft-Output SB-DFE.

    Returns:
      sym_out  : final hard PAM-4 decisions (int8, length N_eff)
      llr_mag  : final soft reliability magnitude (float32, length N_eff)
      llr_sign : final most-likely error bit sign (uint8: 0=MSB, 1=LSB, length N_eff)
      stats    : int64[9] = [n_uncert_raw, n_allocated, n_overflow, n_flipped,
                             n_superseded, n_total_eval, n_overflow_blocks,
                             n_markov_trans11, n_markov_trans1]
    """
    N = len(y_ffe)
    n_taps = len(dfe_taps)
    use_sec_taps = (len(sec_taps_opt) == n_taps)
    n_blk = N // W
    N_eff = n_blk * W
    L_g = W // G  # lanes per sub-group (16 for both W=32/G=2 and W=64/G=4!)

    sym_out = np.empty(N_eff, dtype=np.int8)
    llr_mag = np.empty(N_eff, dtype=np.float32)
    llr_sign = np.empty(N_eff, dtype=np.uint8)

    blk_unc = np.zeros(n_blk, dtype=np.int64)
    blk_alloc = np.zeros(n_blk, dtype=np.int64)
    blk_ovf = np.zeros(n_blk, dtype=np.int64)
    blk_flip = np.zeros(n_blk, dtype=np.int64)
    blk_sup = np.zeros(n_blk, dtype=np.int64)
    blk_ovf_flag = np.zeros(n_blk, dtype=np.int64)
    blk_t11 = np.zeros(n_blk, dtype=np.int64)
    blk_t1 = np.zeros(n_blk, dtype=np.int64)

    pre_pad = L_g if L_g >= (k_win - 1) else (k_win - 1)
    post_pad = k_win - 1
    span = pre_pad + W + post_pad
    hist_before_slot0 = h_len if h_len >= n_taps else n_taps
    max_engines = (G + 1) * M_g
    pm_scale = gamma if metric_mode == 1 else 0.25

    for b in prange(n_blk):
        blk_start = b * W
        start_idx = blk_start - pre_pad

        # 1. Primary 9-tap SB-DFE snapshot over [-pre_pad .. W + post_pad - 1]
        d_pri = np.zeros(span + n_taps, dtype=np.int8)
        lvl_pri = np.zeros(span + n_taps, dtype=np.float64)
        z_pri = np.zeros(span, dtype=np.float64)
        rev_pri = np.zeros(span, dtype=np.int8)
        rev_lvl_pri = np.zeros(span, dtype=np.float64)
        margin_pri = np.zeros(span, dtype=np.float64)
        sign_pri = np.zeros(span, dtype=np.uint8)
        l0_pri = np.zeros(span, dtype=np.float64)
        l1_pri = np.zeros(span, dtype=np.float64)
        err_pri = np.zeros(span, dtype=np.float64)

        hist = np.zeros(16, dtype=np.float64)
        for step in range(-hist_before_slot0, span):
            idx = start_idx + step
            if 0 <= idx < N:
                fb = 0.0
                for m in range(n_taps):
                    fb += dfe_taps[m] * hist[m]
                z = y_ffe[idx] - fb
                s, lvl, r_s, r_lvl, margin, sign = _slice_pam4(z)
                l0, l1 = _slicer_bit_llrs(z, s)
            else:
                z = 0.0
                s = 0
                lvl = 0.0
                r_s = 1
                r_lvl = -1.0
                margin = 2.0
                sign = 0
                l0 = 2.0
                l1 = 2.0

            if step >= 0:
                d_pri[n_taps + step] = s
                lvl_pri[n_taps + step] = lvl
                z_pri[step] = z
                rev_pri[step] = r_s
                rev_lvl_pri[step] = r_lvl
                margin_pri[step] = margin
                sign_pri[step] = sign
                l0_pri[step] = l0
                l1_pri[step] = l1
                err_pri[step] = _branch_metric(z - lvl, metric_mode)
            elif step >= -n_taps:
                d_pri[n_taps + step] = s
                lvl_pri[n_taps + step] = lvl

            for m in range(n_taps - 1, 0, -1):
                hist[m] = hist[m - 1]
            hist[0] = lvl

        # Measure 1-step Markov clustering transition P(unc[t] | unc[t-1]) on current block
        t1 = 0
        t11 = 0
        for j in range(W):
            if margin_pri[pre_pad + j] < alpha_th:
                t1 += 1
                if j > 0 and margin_pri[pre_pad + j - 1] < alpha_th:
                    t11 += 1
        blk_t1[b] = t1
        blk_t11[b] = t11

        # Initialize committed outputs for active lanes [0 .. W-1] from primary path
        d_fin = np.empty(W, dtype=np.int8)
        l0_fin = np.empty(W, dtype=np.float64)
        l1_fin = np.empty(W, dtype=np.float64)
        naive_sign_fin = np.empty(W, dtype=np.uint8)
        for j in range(W):
            d_fin[j] = d_pri[n_taps + pre_pad + j]
            l0_fin[j] = l0_pri[pre_pad + j]
            l1_fin[j] = l1_pri[pre_pad + j]
            naive_sign_fin[j] = sign_pri[pre_pad + j]

        # 2. Strictly Local Sub-Group L_g:M_g Arbitration (O(1) per sub-group!)
        eng_slot = np.full(max_engines, -1, dtype=np.int32)
        eng_in_cur = np.zeros(max_engines, dtype=np.uint8)
        grp_start_e = np.zeros(G + 1, dtype=np.int32)
        grp_cnt_e = np.zeros(G + 1, dtype=np.int32)
        n_eng = 0

        c_unc = 0
        c_alloc = 0
        c_ovf = 0

        for g_idx in range(G + 1):
            grp_start_e[g_idx] = n_eng
            if g_idx == 0:
                g_start = pre_pad - L_g
                is_cur_blk = 0
            else:
                g_start = pre_pad + (g_idx - 1) * L_g
                is_cur_blk = 1

            cand_slots = np.empty(L_g, dtype=np.int32)
            cand_margs = np.empty(L_g, dtype=np.float64)
            n_cand = 0
            for off in range(L_g):
                sl = g_start + off
                idx_g = start_idx + sl
                if idx_g < 0 or idx_g + k_win - 1 >= N:
                    continue
                if margin_pri[sl] < alpha_th:
                    cand_slots[n_cand] = sl
                    cand_margs[n_cand] = margin_pri[sl]
                    n_cand += 1

            if is_cur_blk == 1:
                c_unc += n_cand
            if n_cand == 0:
                continue

            if n_cand > M_g:
                if is_cur_blk == 1:
                    c_ovf += (n_cand - M_g)
                if arb_mode == 0:
                    for p in range(M_g):
                        best_k = p
                        best_m = cand_margs[p]
                        for q in range(p + 1, n_cand):
                            if cand_margs[q] < best_m:
                                best_m = cand_margs[q]
                                best_k = q
                        if best_k != p:
                            tm = cand_margs[p]
                            cand_margs[p] = cand_margs[best_k]
                            cand_margs[best_k] = tm
                            ts = cand_slots[p]
                            cand_slots[p] = cand_slots[best_k]
                            cand_slots[best_k] = ts
                n_pick = M_g
            else:
                n_pick = n_cand

            for p in range(n_pick):
                sl_pick = cand_slots[p]
                if is_cur_blk == 0 and (sl_pick + k_win - 1 < pre_pad):
                    continue
                eng_slot[n_eng] = sl_pick
                eng_in_cur[n_eng] = is_cur_blk
                n_eng += 1
                if is_cur_blk == 1:
                    c_alloc += 1
            grp_cnt_e[g_idx] = n_eng - grp_start_e[g_idx]

        # 3. Speculative Parallel 9-Tap Local Dual-Path Evaluation (all engines independent!)
        #    Notice: ZERO eng_pref_dpm prefix array, ZERO full-span d_span table!
        eng_flip = np.zeros(max_engines, dtype=np.uint8)
        eng_gain = np.zeros(max_engines, dtype=np.float64)     # G_e = PM(pri) - PM(sec)
        eng_last_div = np.zeros(max_engines, dtype=np.int32)
        eng_d_sec = np.zeros((max_engines, k_win), dtype=np.int8)
        eng_l0_sec = np.zeros((max_engines, k_win), dtype=np.float64)
        eng_l1_sec = np.zeros((max_engines, k_win), dtype=np.float64)
        eng_sign_sec = np.zeros((max_engines, k_win), dtype=np.uint8)

        for e in range(n_eng):
            slot = eng_slot[e]
            pm_pri = err_pri[slot]

            s0 = rev_pri[slot]
            lvl0 = rev_lvl_pri[slot]
            eng_d_sec[e, 0] = s0
            s_pri_0 = d_pri[n_taps + slot]
            b0_d0 = SYM_TO_B0[s0] ^ SYM_TO_B0[s_pri_0]
            b1_d0 = SYM_TO_B1[s0] ^ SYM_TO_B1[s_pri_0]
            far_llr = 2.0 - margin_pri[slot]
            if far_llr < 1.0:
                far_llr = 1.0
            eng_l0_sec[e, 0] = 1e9 if b0_d0 != 0 else far_llr
            eng_l1_sec[e, 0] = 1e9 if b1_d0 != 0 else far_llr
            eng_sign_sec[e, 0] = sign_pri[slot]

            pm_sec = _branch_metric(z_pri[slot] - lvl0, metric_mode)
            lvl_sec_local = np.empty(k_win, dtype=np.float64)
            lvl_sec_local[0] = lvl0
            last_d = 0

            for j in range(1, k_win):
                s_slot = slot + j
                pm_pri += err_pri[s_slot]
                fb_sec = 0.0
                for m in range(1, n_taps + 1):
                    tap_v = sec_taps_opt[m - 1] if use_sec_taps else dfe_taps[m - 1]
                    if m <= j:
                        fb_sec += tap_v * lvl_sec_local[j - m]
                    else:
                        fb_sec += tap_v * lvl_pri[n_taps + s_slot - m]
                z_sec = y_ffe[start_idx + s_slot] - fb_sec
                s2, lvl2, _, _, _, sg2 = _slice_pam4(z_sec)
                l0_2, l1_2 = _slicer_bit_llrs(z_sec, s2)
                eng_d_sec[e, j] = s2
                eng_l0_sec[e, j] = l0_2
                eng_l1_sec[e, j] = l1_2
                eng_sign_sec[e, j] = sg2
                lvl_sec_local[j] = lvl2
                if s2 != d_pri[n_taps + s_slot]:
                    last_d = j
                pm_sec += _branch_metric(z_sec - lvl2, metric_mode)

            eng_last_div[e] = last_d
            gain = pm_pri - pm_sec
            eng_gain[e] = gain
            if gain > 0.0:
                eng_flip[e] = 1
                pm_llr = pm_scale * gain
                if b0_d0 != 0:
                    eng_l0_sec[e, 0] = pm_llr
                if b1_d0 != 0:
                    eng_l1_sec[e, 0] = pm_llr

        # 4. Strictly O(1) Local-Group Max-Gain Commit (sorts ONLY <= M_g engines per sub-group!)
        eng_committed = np.zeros(max_engines, dtype=np.uint8)
        eng_superseded = np.zeros(max_engines, dtype=np.uint8)
        eng_blocker = np.full(max_engines, -1, dtype=np.int32)
        slot_owned = np.zeros(span, dtype=np.uint8)
        slot_owner_eng = np.full(span, -1, dtype=np.int32)

        c_flip = 0
        c_sup = 0

        for g_idx in range(G + 1):
            es = grp_start_e[g_idx]
            ec = grp_cnt_e[g_idx]
            if ec == 0:
                continue
            loc_ord = np.empty(M_g, dtype=np.int32)
            n_lf = 0
            for e in range(es, es + ec):
                if eng_flip[e] == 1:
                    loc_ord[n_lf] = e
                    n_lf += 1
            # Tiny local sort over <= M_g (2..4) engines — O(1) wrt parallelism W!
            for i_f in range(n_lf):
                best_pos = i_f
                best_g = eng_gain[loc_ord[i_f]]
                for j_f in range(i_f + 1, n_lf):
                    g_val = eng_gain[loc_ord[j_f]]
                    if g_val > best_g:
                        best_g = g_val
                        best_pos = j_f
                if best_pos != i_f:
                    tmp = loc_ord[i_f]
                    loc_ord[i_f] = loc_ord[best_pos]
                    loc_ord[best_pos] = tmp

            for i_f in range(n_lf):
                e = loc_ord[i_f]
                slot = eng_slot[e]
                ld = eng_last_div[e]
                blocker = -1
                c_lo = slot - 1 if slot > 0 else 0
                c_hi = slot + ld
                for s_chk in range(c_lo, c_hi + 1):
                    if slot_owned[s_chk] == 1:
                        blocker = slot_owner_eng[s_chk]
                        break
                if blocker >= 0:
                    eng_superseded[e] = 1
                    eng_blocker[e] = blocker
                    if eng_in_cur[e] == 1:
                        c_sup += 1
                    continue

                eng_committed[e] = 1
                if eng_in_cur[e] == 1:
                    c_flip += 1
                for j in range(ld + 1):
                    slot_owned[slot + j] = 1
                    slot_owner_eng[slot + j] = e
                    out_pos = (slot + j) - pre_pad
                    if 0 <= out_pos < W:
                        d_fin[out_pos] = eng_d_sec[e, j]
                        l0_fin[out_pos] = eng_l0_sec[e, j]
                        l1_fin[out_pos] = eng_l1_sec[e, j]
                        naive_sign_fin[out_pos] = eng_sign_sec[e, j]

        # Non-flipping engine whose trigger slot (or immediate predecessor) was overwritten
        # is superseded by that committed winner `blocker` -> handled by unified G_win - G_comp!
        for e in range(n_eng):
            if eng_flip[e] == 0:
                sl_e = eng_slot[e]
                if slot_owned[sl_e] == 1:
                    eng_superseded[e] = 1
                    eng_blocker[e] = slot_owner_eng[sl_e]
                    if eng_in_cur[e] == 1:
                        c_sup += 1
                elif sl_e > 0 and slot_owned[sl_e - 1] == 1:
                    eng_superseded[e] = 1
                    eng_blocker[e] = slot_owner_eng[sl_e - 1]
                    if eng_in_cur[e] == 1:
                        c_sup += 1

        # 5. Unified Single-Formula Max-Log-MAP SOVA:
        #       L_seq = pm_scale * (G_win - G_comp),   with G_pri == 0.
        #    Two-Pass Commutative Structure (0 extra RTL gates):
        #      Pass 5A: Disjoint root j == 0 sequence-boosted replacement
        #      Pass 5B: Propagated tail j >= 1 & superseded competing-engine min-capping
        if soft_mode >= 2:
            j_limit = 1 if soft_mode == 2 else k_win

            # Pass 5A: Disjoint root j == 0 replacement (active engines)
            for e in range(n_eng):
                if eng_superseded[e] == 0:
                    slot = eng_slot[e]
                    out_pos = slot - pre_pad
                    if out_pos < 0 or out_pos >= W:
                        continue
                    s_pri_0 = d_pri[n_taps + slot]
                    s_sec_0 = eng_d_sec[e, 0]
                    s_win = s_sec_0 if eng_committed[e] == 1 else s_pri_0
                    s_cmp = s_pri_0 if eng_committed[e] == 1 else s_sec_0
                    if d_fin[out_pos] != s_win or s_win == s_cmp:
                        continue
                    pm_llr = pm_scale * abs(eng_gain[e])
                    b0_diff = SYM_TO_B0[s_win] ^ SYM_TO_B0[s_cmp]
                    b1_diff = SYM_TO_B1[s_win] ^ SYM_TO_B1[s_cmp]
                    if soft_mode == 3:
                        if l0_fin[out_pos] <= l1_fin[out_pos]:
                            l0_fin[out_pos] = pm_llr
                        else:
                            l1_fin[out_pos] = pm_llr
                    else:
                        if b0_diff != 0:
                            l0_fin[out_pos] = pm_llr
                        if b1_diff != 0:
                            l1_fin[out_pos] = pm_llr

            # Pass 5B: Unified tail capping & competing-engine SOVA (G_win - G_comp)
            if j_limit > 1:
                for e in range(n_eng):
                    slot = eng_slot[e]
                    if eng_superseded[e] == 0:
                        did_flip = eng_committed[e]
                        pm_llr = pm_scale * abs(eng_gain[e])
                        for j in range(1, j_limit):
                            if did_flip == 0 and slot_owned[slot + j] == 1:
                                break
                            out_pos = (slot + j) - pre_pad
                            if out_pos < 0 or out_pos >= W:
                                continue
                            s_pri_j = d_pri[n_taps + slot + j]
                            s_sec_j = eng_d_sec[e, j]
                            s_win = s_sec_j if did_flip == 1 else s_pri_j
                            s_cmp = s_pri_j if did_flip == 1 else s_sec_j
                            if d_fin[out_pos] != s_win or s_win == s_cmp:
                                continue
                            b0_diff = SYM_TO_B0[s_win] ^ SYM_TO_B0[s_cmp]
                            b1_diff = SYM_TO_B1[s_win] ^ SYM_TO_B1[s_cmp]
                            if soft_mode == 3:
                                if l0_fin[out_pos] <= l1_fin[out_pos]:
                                    if pm_llr < l0_fin[out_pos]:
                                        l0_fin[out_pos] = pm_llr
                                else:
                                    if pm_llr < l1_fin[out_pos]:
                                        l1_fin[out_pos] = pm_llr
                            else:
                                if b0_diff != 0 and pm_llr < l0_fin[out_pos]:
                                    l0_fin[out_pos] = pm_llr
                                if b1_diff != 0 and pm_llr < l1_fin[out_pos]:
                                    l1_fin[out_pos] = pm_llr
                    elif eng_blocker[e] >= 0:
                        eb = eng_blocker[e]
                        comp_diff = eng_gain[eb] - eng_gain[e]
                        if comp_diff < 0.0:
                            comp_diff = 0.0
                        comp_llr = pm_scale * comp_diff
                        # Update differing symbols over e's window [slot .. slot + k_win - 1]
                        for j in range(k_win):
                            out_pos = (slot + j) - pre_pad
                            if out_pos < 0 or out_pos >= W:
                                continue
                            s_win = d_fin[out_pos]
                            s_cmp = eng_d_sec[e, j]
                            if s_win == s_cmp:
                                continue
                            b0_diff = SYM_TO_B0[s_win] ^ SYM_TO_B0[s_cmp]
                            b1_diff = SYM_TO_B1[s_win] ^ SYM_TO_B1[s_cmp]
                            if soft_mode == 3:
                                if l0_fin[out_pos] <= l1_fin[out_pos]:
                                    if comp_llr < l0_fin[out_pos]:
                                        l0_fin[out_pos] = comp_llr
                                else:
                                    if comp_llr < l1_fin[out_pos]:
                                        l1_fin[out_pos] = comp_llr
                            else:
                                if b0_diff != 0 and comp_llr < l0_fin[out_pos]:
                                    l0_fin[out_pos] = comp_llr
                                if b1_diff != 0 and comp_llr < l1_fin[out_pos]:
                                    l1_fin[out_pos] = comp_llr
                        # Update eb's committed prefix before slot (where P_e stayed on P_pri)
                        sl_eb = eng_slot[eb]
                        ld_eb = eng_last_div[eb]
                        for jb in range(ld_eb + 1):
                            s_pos = sl_eb + jb
                            if s_pos >= slot:
                                break
                            out_pos = s_pos - pre_pad
                            if out_pos < 0 or out_pos >= W:
                                continue
                            s_win = d_fin[out_pos]
                            s_cmp = d_pri[n_taps + s_pos]
                            if s_win == s_cmp:
                                continue
                            b0_diff = SYM_TO_B0[s_win] ^ SYM_TO_B0[s_cmp]
                            b1_diff = SYM_TO_B1[s_win] ^ SYM_TO_B1[s_cmp]
                            if soft_mode == 3:
                                if l0_fin[out_pos] <= l1_fin[out_pos]:
                                    if comp_llr < l0_fin[out_pos]:
                                        l0_fin[out_pos] = comp_llr
                                else:
                                    if comp_llr < l1_fin[out_pos]:
                                        l1_fin[out_pos] = comp_llr
                            else:
                                if b0_diff != 0 and comp_llr < l0_fin[out_pos]:
                                    l0_fin[out_pos] = comp_llr
                                if b1_diff != 0 and comp_llr < l1_fin[out_pos]:
                                    l1_fin[out_pos] = comp_llr

        # 6. Write Final Hard Symbols & Soft Outputs (llr_mag, llr_sign)
        for j in range(W):
            g_out = blk_start + j
            sym_out[g_out] = d_fin[j]
            if soft_mode == 0:
                llr_mag[g_out] = 1.0
                llr_sign[g_out] = naive_sign_fin[j]
            elif soft_mode == 3:
                lm = l0_fin[j] if l0_fin[j] <= l1_fin[j] else l1_fin[j]
                llr_mag[g_out] = lm
                llr_sign[g_out] = naive_sign_fin[j]
            else:
                if l0_fin[j] <= l1_fin[j]:
                    llr_mag[g_out] = l0_fin[j]
                    llr_sign[g_out] = 0
                else:
                    llr_mag[g_out] = l1_fin[j]
                    llr_sign[g_out] = 1

        blk_unc[b] = c_unc
        blk_alloc[b] = c_alloc
        blk_ovf[b] = c_ovf
        blk_flip[b] = c_flip
        blk_sup[b] = c_sup
        if c_ovf > 0:
            blk_ovf_flag[b] = 1

    stats = np.array([
        np.sum(blk_unc),
        np.sum(blk_alloc),
        np.sum(blk_ovf),
        np.sum(blk_flip),
        np.sum(blk_sup),
        N_eff,
        np.sum(blk_ovf_flag),
        np.sum(blk_t11),
        np.sum(blk_t1),
    ], dtype=np.int64)
    return sym_out, llr_mag, llr_sign, stats


def self_test():
    print("=== Phase 2.5 Clean O(1) LocalGroupSort + Unified (G_win - G_comp) Smoke Test (CH4 @ 38 dB) ===")
    prof = get_channel_profile("CH4_DJ_KR200G_31dB", use_ctle=True, colored_noise=True)
    tx_b = encode_200g_cfec_tx(n_inner_cw=32768, inner_il=2, ci_en=True, seed=202602)
    tx_wire = tx_b["tx_wire_syms"]
    c8 = design_mmse_ffe_dfe(prof["taps"], prof["r_nn"], 38.0, n_ffe=8, n_dfe=9, b1_max=0.70)
    q8 = quantize_far_taps(c8["dfe_taps"], 4, 4)
    y8 = gpu_channel_noise_ffe(tx_wire, prof["taps"], prof["g_noise"], 38.0,
                               c8["w_ffe"], c8["delay"], adc_bits=7, seed=40005)
    for lbl, G, Mg, kw in [
        ("Compact  (4 eng, 28 dec = -36.4% vs P01)", 2, 2, 8),
        ("Balanced (6 eng, 36 dec = -18.2% vs P01)", 2, 3, 7),
        ("Max-Perf (8 eng, 64 dec = +45.5% vs P01)", 2, 4, 9),
    ]:
        t0 = time.time()
        sp, mp, sgp, st = run_proposed_soft_sbdfe(
            y8, c8["dfe_taps"], alpha_th=0.45, k_win=kw, W=32, h_len=16,
            G=G, M_g=Mg, metric_mode=4, soft_mode=4, sec_taps_opt=q8
        )
        dt = time.time() - t0
        cf = decode_200g_cfec_rx(tx_b, sp, mp, sgp, kp4_il=2)
        p11 = st[7] / max(st[8], 1)
        print(f"  {lbl}: Pre={compute_pre_fec_metrics(tx_wire, sp)['ber']:.2e} | Inner={cf['post_inner_ber']:.2e} | CER={cf['cer']:.3e} | ovf={st[2]/max(st[0],1)*100:.1f}% | p11={p11:.3f} ({dt:.2f}s)")


if __name__ == "__main__":
    self_test()
