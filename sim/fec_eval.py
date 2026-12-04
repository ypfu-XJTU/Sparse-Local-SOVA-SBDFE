"""
Phase 1 Dual-Track FEC & Burst-Error Evaluation Suite
=====================================================
100% bit-exact alignment with external/FPGA-FEC (Barrie et al., TCAS-II Aug 2025)
and IEEE 802.3ck (112G) / IEEE 802.3dj (200G/224G) standards:

  - Pre-FEC BER/SER + Burst Error Length Distribution (L = 1..16+) + EPF
  - Track 1 (112G IEEE 802.3ck KR):
      * Optional mod-4 1/(1+D) Gray precoding (OFF & ON explicitly separated)
      * RS-KP4(544, 514, t=15, m=10) with programmable codeword interleaving (1x/2x/4x)
      * RS symbol error count histogram (for analytical FER extrapolation)
  - Track 2 (200G IEEE 802.3dj KR, strictly Precoding OFF):
      * Exact extended Hamming(128,120) / Hamming(68,60) inner encoder & soft-decision
        Chase decoder (Q=6, N_TP=42) loading the exact parity equations,
        syndrome_lut_68_60.mem, and test_patterns.mem from external/FPGA-FEC/library/
      * Programmable inner-codeword symbol interleaving (inner_il = 1 or 2/4)
      * Exact Convolutional Interleaver/Deinterleaver (P=4, D=2, M=10, W=1)
      * Outer RS-KP4(544, 514) with 2x / 4x interleaving
"""

import os
import time
import numpy as np
from numba import njit, prange

from baselines import bits_to_pam4_syms, pam4_syms_to_bits, SYM_TO_B0, SYM_TO_B1

FPGA_FEC_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lut")

# Exact 8x60 generator/parity matrix from external/FPGA-FEC/library/hamming_68_60.sv (lines 18-25)
_PARITY_TAPS = [
    [0, 3, 4, 7, 9, 11, 12, 16, 17, 22, 25, 27, 28, 29, 30, 32, 34, 36, 42, 44, 45, 47, 49, 50, 51, 54, 58, 59],
    [1, 3, 5, 7, 8, 9, 10, 11, 13, 16, 18, 22, 23, 25, 26, 27, 31, 32, 33, 34, 35, 36, 37, 42, 43, 44, 46, 47, 48, 49, 52, 54, 55, 58],
    [2, 4, 6, 8, 9, 10, 11, 12, 14, 17, 19, 23, 24, 26, 27, 28, 32, 33, 34, 35, 36, 37, 38, 43, 44, 45, 47, 48, 49, 50, 53, 55, 56, 59],
    [0, 4, 5, 10, 13, 15, 16, 17, 18, 20, 22, 24, 30, 32, 33, 35, 37, 38, 39, 42, 46, 47, 48, 56, 57, 58, 59],
    [1, 3, 4, 5, 6, 7, 9, 12, 14, 18, 19, 21, 22, 23, 27, 28, 29, 30, 31, 32, 33, 38, 39, 40, 42, 43, 44, 45, 48, 50, 51, 54, 57],
    [0, 2, 4, 5, 6, 7, 8, 10, 13, 15, 19, 20, 22, 23, 24, 28, 29, 30, 31, 32, 33, 34, 39, 40, 41, 43, 44, 45, 46, 49, 51, 52, 55, 58],
    [1, 3, 5, 6, 7, 8, 9, 11, 14, 16, 20, 21, 23, 24, 25, 29, 30, 31, 32, 33, 34, 35, 40, 41, 42, 44, 45, 46, 47, 50, 52, 53, 56, 59],
    [2, 3, 6, 8, 10, 11, 15, 16, 21, 24, 26, 27, 28, 29, 31, 33, 35, 41, 43, 44, 46, 48, 49, 50, 53, 57, 58, 59],
]

# Build compact column-mask lookup H_COL_MASK[0..67]: bit p is set iff bit j participates in parity p
H_COL_MASK = np.zeros(68, dtype=np.uint8)
for p_idx, cols in enumerate(_PARITY_TAPS):
    for c in cols:
        H_COL_MASK[c] |= (1 << p_idx)
for p_idx in range(8):
    H_COL_MASK[60 + p_idx] = (1 << p_idx)


def _load_hex_mem(path: str) -> np.ndarray:
    vals = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                vals.append(int(s, 16))
    return np.array(vals, dtype=np.uint8)


SYNDROME_LUT_68_60 = _load_hex_mem(os.path.join(FPGA_FEC_LIB, "syndrome_lut_68_60.mem"))
TEST_PATTERNS_Q6 = _load_hex_mem(os.path.join(FPGA_FEC_LIB, "test_patterns.mem"))


# ==============================================================================
# 1. Pre-FEC BER / SER & Burst Error Length Distribution
# ==============================================================================

@njit(cache=True)
def compute_burst_stats(tx_syms: np.ndarray, rx_syms: np.ndarray, max_len: int = 16):
    """
    Compute exact symbol error count, bit error count, burst error length histogram
    (burst_hist[L] for L=1..max_len-1, burst_hist[max_len] for L>=max_len), and
    conditional error propagation probability P(err[k] | err[k-1]).
    """
    N = len(tx_syms)
    sym_errs = 0
    bit_errs = 0
    consec_pairs = 0
    burst_hist = np.zeros(max_len + 1, dtype=np.int64)

    cur_len = 0
    prev_err = False
    for i in range(N):
        ts = tx_syms[i]
        rs = rx_syms[i]
        if ts != rs:
            sym_errs += 1
            # Gray bit error count
            b0_diff = SYM_TO_B0[ts] ^ SYM_TO_B0[rs]
            b1_diff = SYM_TO_B1[ts] ^ SYM_TO_B1[rs]
            bit_errs += int(b0_diff) + int(b1_diff)
            if prev_err:
                consec_pairs += 1
            cur_len += 1
            prev_err = True
        else:
            if cur_len > 0:
                if cur_len >= max_len:
                    burst_hist[max_len] += 1
                else:
                    burst_hist[cur_len] += 1
                cur_len = 0
            prev_err = False

    if cur_len > 0:
        if cur_len >= max_len:
            burst_hist[max_len] += 1
        else:
            burst_hist[cur_len] += 1

    return sym_errs, bit_errs, consec_pairs, burst_hist


def compute_pre_fec_metrics(tx_syms: np.ndarray, rx_syms: np.ndarray, guard: int = 64):
    """High-level wrapper returning Pre-FEC SER, BER, EPF, mean burst length, and histogram."""
    ts = tx_syms[guard : len(rx_syms) - guard]
    rs = rx_syms[guard : len(rx_syms) - guard]
    sym_errs, bit_errs, consec_pairs, bhist = compute_burst_stats(ts, rs, max_len=16)
    n_sym = len(ts)
    n_bursts = int(np.sum(bhist))
    return {
        "n_syms": n_sym,
        "n_bits": 2 * n_sym,
        "sym_errs": int(sym_errs),
        "bit_errs": int(bit_errs),
        "ser": float(sym_errs / max(n_sym, 1)),
        "ber": float(bit_errs / max(2 * n_sym, 1)),
        "epf": float(consec_pairs / max(sym_errs, 1)),
        "mean_burst_len": float(sym_errs / max(n_bursts, 1)) if n_bursts > 0 else 0.0,
        "burst_hist": bhist,
    }


# ==============================================================================
# 2. Track 1 (112G IEEE 802.3ck KR): Mod-4 1/(1+D) Precoding & RS-KP4(544,514)
# ==============================================================================

@njit(cache=True)
def precode_tx_syms(syms_in: np.ndarray) -> np.ndarray:
    """Exact mod-4 1/(1+D) TX precoder matching external/FPGA-FEC/library/precode.v."""
    N = len(syms_in)
    out = np.empty(N, dtype=np.int8)
    mem = 0
    for i in range(N):
        p = (int(syms_in[i]) - mem) & 3
        out[i] = p
        mem = p
    return out


@njit(cache=True)
def precode_rx_syms(syms_in: np.ndarray) -> np.ndarray:
    """Exact mod-4 (1+D) RX decoder matching external/FPGA-FEC/library/precode.v."""
    N = len(syms_in)
    out = np.empty(N, dtype=np.int8)
    mem = 0
    for i in range(N):
        cur = int(syms_in[i])
        out[i] = (cur + mem) & 3
        mem = cur
    return out


@njit(cache=True)
def eval_kp4_rs_fec_bits(tx_bits: np.ndarray, rx_bits: np.ndarray,
                         n_interleave: int = 2, N_RS: int = 544,
                         T_RS: int = 15, M_RS: int = 10):
    """
    Exact RS-KP4 (544, 514, t=15, m=10) symbol-interleaved evaluator matching
    prbs63_IL_FEC_checker in external/FPGA-FEC/library/prbs.sv.

    Returns:
      total_bits, pre_bit_errs, post_bit_errs, total_frames, frame_errs, sym_err_hist[0..32]
    """
    n_bits = min(len(tx_bits), len(rx_bits))
    n_rs_syms = n_bits // M_RS
    # Group into super-frames of (N_RS * n_interleave) 10-bit RS symbols
    block_syms = N_RS * n_interleave
    n_super = n_rs_syms // block_syms
    total_frames = n_super * n_interleave
    total_bits = n_super * block_syms * M_RS

    pre_bit_errs = 0
    post_bit_errs = 0
    frame_errs = 0
    sym_err_hist = np.zeros(33, dtype=np.int64)

    for sf in range(n_super):
        base_sym = sf * block_syms
        cw_sym_errs = np.zeros(n_interleave, dtype=np.int32)
        cw_bit_errs = np.zeros(n_interleave, dtype=np.int32)

        for k in range(block_syms):
            cw_id = k % n_interleave
            bit_start = (base_sym + k) * M_RS
            b_err = 0
            for b in range(M_RS):
                if tx_bits[bit_start + b] != rx_bits[bit_start + b]:
                    b_err += 1
            if b_err > 0:
                cw_sym_errs[cw_id] += 1
                cw_bit_errs[cw_id] += b_err

        for cw_id in range(n_interleave):
            se = cw_sym_errs[cw_id]
            be = cw_bit_errs[cw_id]
            pre_bit_errs += be
            if se > T_RS:
                frame_errs += 1
                post_bit_errs += be
            h_idx = se if se < 32 else 32
            sym_err_hist[h_idx] += 1

    return total_bits, pre_bit_errs, post_bit_errs, total_frames, frame_errs, sym_err_hist


def eval_kp4_rs_fec(tx_bits: np.ndarray, rx_bits: np.ndarray, n_interleave: int = 2):
    tb, pre_e, post_e, tf, fe, hist = eval_kp4_rs_fec_bits(tx_bits, rx_bits, n_interleave=n_interleave)
    return {
        "n_interleave": n_interleave,
        "total_bits": int(tb),
        "total_frames": int(tf),
        "pre_bit_errs": int(pre_e),
        "post_bit_errs": int(post_e),
        "frame_errs": int(fe),
        "pre_ber": float(pre_e / max(tb, 1)),
        "post_ber": float(post_e / max(tb, 1)),
        "cer": float(fe / max(tf, 1)),
        "rs_sym_err_hist": hist,
    }


# ==============================================================================
# 3. Track 2 (200G IEEE 802.3dj KR): Hamming(68,60) Soft Chase + CI + KP4
# ==============================================================================

@njit(cache=True)
def conv_interleave_bits(bits_in: np.ndarray, P: int = 4, D: int = 2,
                         M: int = 10, W_ci: int = 1, inverse: bool = False) -> np.ndarray:
    """
    Exact Convolutional Interleaver / Deinterleaver matching
    external/FPGA-FEC/library/convolutional_interleaver.sv (M=10, W=1, P=4, D=2).
    Operates on (M * W_ci)-bit RS symbols distributed round-robin across P sub-lanes:
      TX interleaver   : sub-lane i delayed by (P - 1 - i) * D symbols
      RX deinterleaver : sub-lane i delayed by i * D symbols
    Total round-trip latency = P * (P - 1) * D symbols (for P=4, D=2 -> 24 RS symbols = 240 bits).
    """
    sym_bits = M * W_ci
    n_syms = len(bits_in) // sym_bits
    out = np.zeros(n_syms * sym_bits, dtype=np.uint8)

    max_d = (P - 1) * D
    # Delay buffers per lane: shape (P, max_d + 1, sym_bits)
    buf = np.zeros((P, max_d + 1, sym_bits), dtype=np.uint8)
    head = np.zeros(P, dtype=np.int32)

    for s in range(n_syms):
        lane = s % P
        delay = (lane * D) if inverse else ((P - 1 - lane) * D)
        b0 = s * sym_bits
        if delay == 0:
            for k in range(sym_bits):
                out[b0 + k] = bits_in[b0 + k]
        else:
            pos = head[lane]
            # Output oldest symbol, write incoming symbol
            for k in range(sym_bits):
                out[b0 + k] = buf[lane, pos, k]
                buf[lane, pos, k] = bits_in[b0 + k]
            pos += 1
            if pos >= delay:
                pos = 0
            head[lane] = pos

    return out


@njit(parallel=True, cache=True)
def hamming_68_60_encode_bits(info_bits: np.ndarray, h_col_mask: np.ndarray) -> np.ndarray:
    """
    Bit-exact extended Hamming(128,120) / Hamming(68,60) inner encoder matching
    enc_68_60 & hamming_enc_68_60 in external/FPGA-FEC/library/hamming_68_60.sv.

    Input  : info_bits of length 120 * n_cw (uint8)
    Output : encoded_bits of length 128 * n_cw (uint8), 120 info + 8 parity per codeword
    """
    n_cw = len(info_bits) // 120
    out = np.empty(n_cw * 128, dtype=np.uint8)

    for cw in prange(n_cw):
        in_base = cw * 120
        out_base = cw * 128
        parity_byte = np.uint8(0)
        for i in range(60):
            b0 = info_bits[in_base + 2 * i]
            b1 = info_bits[in_base + 2 * i + 1]
            out[out_base + 2 * i] = b0
            out[out_base + 2 * i + 1] = b1
            if (b0 ^ b1) != 0:
                parity_byte ^= h_col_mask[i]
        for p in range(8):
            out[out_base + 120 + p] = (parity_byte >> p) & 1

    return out


@njit(parallel=True, cache=True)
def hamming_68_60_chase_decode_syms(rx_syms: np.ndarray, llr_mag: np.ndarray,
                                    llr_sign: np.ndarray, h_col_mask: np.ndarray,
                                    syndrome_lut: np.ndarray, test_patterns: np.ndarray,
                                    llr_bits: int = 5, llr_clip: float = 2.0):
    """
    100% bit-exact soft-decision Hamming(68,60) Chase decoder matching
    hamming_dec_68_60 in external/FPGA-FEC/library/hamming_68_60.sv (Q=6, N_TP=42).

    Parameters
    ----------
    rx_syms  : received PAM-4 symbols {0..3}, length 64 * n_cw
    llr_mag  : non-negative symbol reliability magnitude (float32), length 64 * n_cw
    llr_sign : 0 -> MSB is likely error bit, 1 -> LSB is likely error bit (uint8)
    llr_bits : quantization resolution (default 5 -> integers 0..31; set 0 for float32 Chase)
    llr_clip : full-scale LLR saturation level (default 2.0 in {-3,-1,+1,+3} margin units,
               where max inner margin is 1.0 and outer levels extend >1.0)

    Returns
    -------
    dec_info_bits : decoded info bits, length 120 * n_cw (uint8)
    """
    n_cw = len(rx_syms) // 64
    n_tp = len(test_patterns)
    dec_bits = np.empty(n_cw * 120, dtype=np.uint8)
    Q = 6
    max_q_int = (1 << llr_bits) - 1 if llr_bits > 0 else 0

    for cw in prange(n_cw):
        s_base = cw * 64
        b_base = cw * 120

        # Local codeword buffers
        data_bits = np.empty(120, dtype=np.uint8)
        llr_cw = np.empty(64, dtype=np.float32)
        sign_cw = np.empty(64, dtype=np.uint8)
        base_syn = np.uint8(0)

        # Track Q=6 least reliable symbols (insertion sort identical to hamming_68_60.sv)
        least_llrs = np.full(Q, 1e30, dtype=np.float32)
        least_idx = np.zeros(Q, dtype=np.int32)

        for i in range(64):
            s = rx_syms[s_base + i]
            b0 = SYM_TO_B0[s]
            b1 = SYM_TO_B1[s]
            sg = llr_sign[s_base + i]
            lm = llr_mag[s_base + i]
            if lm < 0.0:
                lm = 0.0
            if llr_bits > 0:
                q = int(np.round((lm / llr_clip) * max_q_int))
                if q > max_q_int:
                    q = max_q_int
                elif q < 0:
                    q = 0
                lm = np.float32(q)

            llr_cw[i] = lm
            sign_cw[i] = sg

            if i < 60:
                data_bits[2 * i] = b0
                data_bits[2 * i + 1] = b1
                if (b0 ^ b1) != 0:
                    base_syn ^= h_col_mask[i]
            else:
                p_off = 60 + 2 * (i - 60)
                if b0 != 0:
                    base_syn ^= h_col_mask[p_off]
                if b1 != 0:
                    base_syn ^= h_col_mask[p_off + 1]

            # Maintain sorted Q least reliable symbols
            if lm < least_llrs[Q - 1]:
                pos = Q - 1
                while pos > 0 and lm < least_llrs[pos - 1]:
                    least_llrs[pos] = least_llrs[pos - 1]
                    least_idx[pos] = least_idx[pos - 1]
                    pos -= 1
                least_llrs[pos] = lm
                least_idx[pos] = i

        # Precompute syndrome mask for flipping each of the Q least reliable symbols
        q_syn_mask = np.empty(Q, dtype=np.uint8)
        for q in range(Q):
            idx = least_idx[q]
            if idx < 60:
                q_syn_mask[q] = h_col_mask[idx]
            else:
                q_syn_mask[q] = h_col_mask[60 + 2 * (idx - 60) + sign_cw[idx]]

        # Chase search across all N_TP = 42 test patterns
        best_wt = np.float32(1e30)
        best_tp = 0
        best_err_loc = 255

        for tp_i in range(n_tp):
            tp = test_patterns[tp_i]
            syn = base_syn
            wt = np.float32(0.0)
            for q in range(Q):
                if (tp >> q) & 1:
                    syn ^= q_syn_mask[q]
                    wt += least_llrs[q]

            if syn == 0:
                if wt < best_wt:
                    best_wt = wt
                    best_tp = tp_i
                    best_err_loc = 255
            else:
                err_loc = syndrome_lut[syn]
                if err_loc != 255:
                    tot_wt = wt + llr_cw[err_loc]
                    if tot_wt < best_wt:
                        best_wt = tot_wt
                        best_tp = tp_i
                        best_err_loc = int(err_loc)

        # Apply winning test pattern + syndrome error flip strictly on info symbols (< 60)
        if best_wt < 1e29:
            win_tp = test_patterns[best_tp]
            for q in range(Q):
                if (win_tp >> q) & 1:
                    idx = least_idx[q]
                    if idx < 60:
                        data_bits[2 * idx + sign_cw[idx]] ^= 1
            if best_err_loc < 60:
                data_bits[2 * best_err_loc + sign_cw[best_err_loc]] ^= 1

        for k in range(120):
            dec_bits[b_base + k] = data_bits[k]

    return dec_bits


def interleave_symbols_inner(syms: np.ndarray, inner_il: int = 1) -> np.ndarray:
    """Interleave `inner_il` consecutive 64-symbol Hamming codewords symbol-by-symbol on the wire."""
    if inner_il <= 1:
        return syms
    n_grp = len(syms) // (64 * inner_il)
    usable = n_grp * 64 * inner_il
    # Shape: (n_grp, inner_il, 64) -> transpose to (n_grp, 64, inner_il) -> flatten
    return syms[:usable].reshape(n_grp, inner_il, 64).transpose(0, 2, 1).reshape(-1).copy()


def deinterleave_symbols_inner(arr: np.ndarray, inner_il: int = 1) -> np.ndarray:
    """Inverse of interleave_symbols_inner for symbols, llr_mag, or llr_sign."""
    if inner_il <= 1:
        return arr
    n_grp = len(arr) // (64 * inner_il)
    usable = n_grp * 64 * inner_il
    return arr[:usable].reshape(n_grp, 64, inner_il).transpose(0, 2, 1).reshape(-1).copy()


def encode_200g_cfec_tx(n_inner_cw: int, inner_il: int = 2, ci_en: bool = True,
                        ci_P: int = 4, ci_D: int = 2, seed: int = 2026):
    """
    Generate a full IEEE 802.3dj 200G CFEC TX frame (strictly Precoding OFF):
      Random Outer Info Bits -> [Optional ConvInterleaver(P=4,D=2)]
      -> Hamming(128,120) Inner Enc -> Gray PAM-4 -> [Optional inner_il Symbol Interleave]

    Returns dict with tx_outer_bits, tx_inner_info_bits, tx_wire_syms, metadata.
    """
    # Ensure n_inner_cw is multiple of inner_il
    n_inner_cw = (n_inner_cw // max(inner_il, 1)) * max(inner_il, 1)
    rng = np.random.default_rng(seed)
    tx_outer_bits = rng.integers(0, 2, size=n_inner_cw * 120, dtype=np.uint8)
    if ci_en:
        tx_inner_info_bits = conv_interleave_bits(tx_outer_bits, P=ci_P, D=ci_D, M=10, W_ci=1, inverse=False)
    else:
        tx_inner_info_bits = tx_outer_bits

    tx_enc_bits = hamming_68_60_encode_bits(tx_inner_info_bits, H_COL_MASK)
    tx_cw_syms = bits_to_pam4_syms(tx_enc_bits)
    tx_wire_syms = interleave_symbols_inner(tx_cw_syms, inner_il=inner_il)
    return {
        "tx_outer_bits": tx_outer_bits,
        "tx_inner_info_bits": tx_inner_info_bits,
        "tx_wire_syms": tx_wire_syms,
        "n_inner_cw": n_inner_cw,
        "inner_il": inner_il,
        "ci_en": ci_en,
        "ci_P": ci_P,
        "ci_D": ci_D,
    }


def decode_200g_cfec_rx(tx_bundle: dict, rx_wire_syms: np.ndarray,
                        rx_llr_mag: np.ndarray, rx_llr_sign: np.ndarray,
                        kp4_il: int = 2, llr_bits: int = 5, llr_clip: float = 2.0):
    """
    Full IEEE 802.3dj 200G CFEC RX pipeline:
      [Optional inner_il Deinterleave] -> Hamming(68,60) Soft Chase Dec
      -> [Optional ConvDeinterleaver(P=4,D=2)] -> Outer RS-KP4(544,514) Check
    """
    inner_il = tx_bundle["inner_il"]
    ci_en = tx_bundle["ci_en"]
    ci_P = tx_bundle["ci_P"]
    ci_D = tx_bundle["ci_D"]

    n_usable = len(tx_bundle["tx_wire_syms"])
    rs = deinterleave_symbols_inner(rx_wire_syms[:n_usable], inner_il=inner_il)
    lm = deinterleave_symbols_inner(rx_llr_mag[:n_usable], inner_il=inner_il)
    ls = deinterleave_symbols_inner(rx_llr_sign[:n_usable], inner_il=inner_il)

    dec_inner_bits = hamming_68_60_chase_decode_syms(
        rs, lm, ls, H_COL_MASK, SYNDROME_LUT_68_60, TEST_PATTERNS_Q6,
        llr_bits=llr_bits, llr_clip=llr_clip
    )

    # Trim startup/tail guard inner codewords (equalizer edge margin)
    guard_cw = max(4, inner_il * 2)
    guard_bits = guard_cw * 120
    inner_ber = float(np.mean(
        dec_inner_bits[guard_bits : len(dec_inner_bits) - guard_bits] !=
        tx_bundle["tx_inner_info_bits"][guard_bits : len(dec_inner_bits) - guard_bits]
    ))

    if ci_en:
        dec_outer_bits = conv_interleave_bits(dec_inner_bits, P=ci_P, D=ci_D, M=10, W_ci=1, inverse=True)
        # Exact CI round-trip latency = P * (P - 1) * D * M bits
        ci_delay_bits = ci_P * (ci_P - 1) * ci_D * 10
        # Align dec_outer_bits[ci_delay_bits:] with tx_outer_bits[:-ci_delay_bits]
        skip_bits = max(guard_bits + ci_delay_bits, ((guard_bits + ci_delay_bits + 5440 - 1) // 5440) * 5440)
        end_bits = len(tx_bundle["tx_outer_bits"]) - guard_bits - ci_delay_bits
        ref_outer = tx_bundle["tx_outer_bits"][skip_bits - ci_delay_bits : end_bits]
        rx_outer = dec_outer_bits[skip_bits : end_bits + ci_delay_bits]
    else:
        skip_bits = ((guard_bits + 5440 - 1) // 5440) * 5440
        end_bits = len(tx_bundle["tx_outer_bits"]) - guard_bits
        ref_outer = tx_bundle["tx_outer_bits"][skip_bits:end_bits]
        rx_outer = dec_inner_bits[skip_bits:end_bits]

    kp4_res = eval_kp4_rs_fec(ref_outer, rx_outer, n_interleave=kp4_il)
    kp4_res["post_inner_ber"] = inner_ber
    return kp4_res


def self_test():
    print("=== sim/fec_eval.py Bit-Exact Self-Test ===")
    # 1. Verify H_COL_MASK matches SYNDROME_LUT_68_60 for all 68 bit positions!
    for j in range(60):
        syn = H_COL_MASK[j]
        assert SYNDROME_LUT_68_60[syn] == j, f"Syndrome LUT mismatch at info sym {j}: got {SYNDROME_LUT_68_60[syn]}"
    for p in range(8):
        syn = H_COL_MASK[60 + p]
        assert SYNDROME_LUT_68_60[syn] == 60 + p // 2, f"Syndrome LUT mismatch at parity {p}"
    print("  [PASS 1/5] H_COL_MASK 100% consistent with external/FPGA-FEC/library/syndrome_lut_68_60.mem!")

    # 2. Verify mod-4 1/(1+D) precoding round-trip + alternating burst cancellation
    rng = np.random.default_rng(7)
    s_in = rng.integers(0, 4, size=1000, dtype=np.int8)
    p_tx = precode_tx_syms(s_in)
    s_rec = precode_rx_syms(p_tx)
    assert np.array_equal(s_in, s_rec), "Precoding round-trip failed!"
    # Inject a 6-symbol alternating (+1,-1,+1,-1,+1,-1) burst into p_tx -> decoded errors MUST be exactly 2!
    p_err = p_tx.copy()
    for k in range(6):
        p_err[200 + k] = (int(p_err[200 + k]) + (1 if k % 2 == 0 else -1)) & 3
    s_err = precode_rx_syms(p_err)
    n_dec_errs = int(np.sum(s_err != s_in))
    assert n_dec_errs == 2, f"Expected 2 errors after 1+D burst cancellation, got {n_dec_errs}"
    print("  [PASS 2/5] Mod-4 1/(1+D) precoding round-trip & 6-sym burst -> 2-sym cancellation verified!")

    # 3. Verify Convolutional Interleaver(P=4, D=2) exact bit round-trip
    raw_b = rng.integers(0, 2, size=20000, dtype=np.uint8)
    ci_b = conv_interleave_bits(raw_b, P=4, D=2, inverse=False)
    deci_b = conv_interleave_bits(ci_b, P=4, D=2, inverse=True)
    delay = 4 * 3 * 2 * 10  # 240 bits
    assert np.array_equal(raw_b[:-delay], deci_b[delay:]), "Convolutional interleaver round-trip failed!"
    print("  [PASS 3/5] Convolutional Interleaver (P=4, D=2, M=10) exact 240-bit latency round-trip verified!")

    # 4. Verify RS-KP4(544,514) exact t=15 correction threshold
    tb = np.zeros(544 * 10 * 2, dtype=np.uint8)
    rb = tb.copy()
    # Corrupt 15 symbols in CW0 (correctable) and 16 symbols in CW1 (uncorrectable)
    for k in range(15):
        rb[(2 * k) * 10] = 1
    for k in range(16):
        rb[(2 * k + 1) * 10] = 1
    kp4 = eval_kp4_rs_fec(tb, rb, n_interleave=2)
    assert kp4["total_frames"] == 2 and kp4["frame_errs"] == 1 and kp4["post_bit_errs"] == 16
    print("  [PASS 4/5] RS-KP4(544,514, t=15) 2x-interleaved exact boundary check verified!")

    # 5. Verify Hamming(68,60) Soft Chase (Q=6, N_TP=42) + Speed Benchmark on 1M symbols
    tx_b = encode_200g_cfec_tx(n_inner_cw=16384, inner_il=2, ci_en=True, seed=99)
    n_syms = len(tx_b["tx_wire_syms"])  # 1,048,576 symbols
    rx_s = tx_b["tx_wire_syms"].copy()
    llr_m = np.full(n_syms, 1.5, dtype=np.float32)
    llr_sg = np.ones(n_syms, dtype=np.uint8)

    # Inject 2 adjacent-level errors into codeword 100 (symbol positions 5 and 12) with low LLR
    # In 2x inner_il, codeword 100 sits inside group 50, sub-cw 0 -> wire indices 50*128 + 2*pos
    for pos in (5, 12):
        w_idx = 50 * 128 + 2 * pos
        cur = int(rx_s[w_idx])
        # Flip to adjacent symbol (0<->1: sign=1, 1<->2: sign=0, 2<->3: sign=1)
        if cur == 0:
            rx_s[w_idx], llr_sg[w_idx] = 1, 1
        elif cur == 1:
            rx_s[w_idx], llr_sg[w_idx] = 2, 0
        elif cur == 2:
            rx_s[w_idx], llr_sg[w_idx] = 1, 0
        else:
            rx_s[w_idx], llr_sg[w_idx] = 2, 1
        llr_m[w_idx] = 0.05  # low reliability -> enters Q=6 Chase set!

    # Warmup + time full 1M-symbol soft Chase + CI + KP4 pipeline
    _ = decode_200g_cfec_rx(tx_b, rx_s[:16384], llr_m[:16384], llr_sg[:16384], kp4_il=2)
    t0 = time.time()
    res = decode_200g_cfec_rx(tx_b, rx_s, llr_m, llr_sg, kp4_il=2)
    dt = time.time() - t0
    assert res["post_inner_ber"] == 0.0 and res["frame_errs"] == 0, f"Chase failed to correct 2-err test: {res}"
    print(f"  [PASS 5/5] 200G Hamming(68,60) Soft Chase (Q=6, N_TP=42) + CI + KP4 corrected 2-err CW 100% | 1M syms in {dt:.3f} s!")


if __name__ == "__main__":
    self_test()
