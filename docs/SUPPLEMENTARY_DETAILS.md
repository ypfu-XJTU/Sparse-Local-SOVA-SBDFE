# Supplementary Engineering Details & Forensic Ablations

This document archives the extended verification logs, fixed-point arithmetic bounds, statistical confidence intervals, mild-channel benchmarks, and three-operating-point pre-layout 28-nm synthesis breakdowns accompanying:

> **Sparse Local-Trellis Soft-Output Sliding-Block DFE for 112/224-Gb/s-Class PAM-4 Links**  
> Yunpeng Fu, Zhan Qu, Junzhe Liang, and Feng Liang (*IEEE TCAS-II: Express Briefs*, submitted)

All quantitative figures below are reproduced directly from the JSON/CSV datasets in [`results/`](../results/) and [`fpga/reports_cores/`](../fpga/reports_cores/). Proprietary foundry `.db` standard-cell libraries, gate-level netlists, and raw vendor synthesis logs are excluded in compliance with foundry NDA.

---

## 1. Complete Six-Channel IEEE 802.3ck/dj Catalog (`CH0–CH5`)

Six causal single-bit-response (SBR) channel models are extracted in [`channels/sbr/`](../channels/sbr/) using a `0.75 * f_b` 4th-order Butterworth AFE, IEEE COM CTLE, exact 5-tap colored noise, and static MMSE taps under ideal timing, linearity, and ENOB (excluding jitter, crosstalk, and adaptive LMS):

| Channel ID | Physical Touchstone Model | Track / Baud Rate | Nyquist / Eval Freq. | Insertion Loss | Notes & Scope |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **CH0–CH2** | Mild IEEE 802.3ck/dj copper/package models | 112G / 200G | 26.56–53.125 GHz | `20.0–28.3 dB` | Low error-propagation factor (`EPF = 0.50–0.61`); archived in `channels/sbr/` |
| **CH3** | `DPO_14in_Meg7` | Track-1: 112G KP4 (`53.125 GBd`) | `26.56 GHz` | `32.3 dB` | `b_1 = 0.70`, `sum_{i=2..9}|b_i| = 0.67`, 15F MAP `alpha* = 0.75` |
| **CH4** | `KR_1mCabledBP_31p4dB` | Track-2: 200G CFEC (`106.25 GBd`) | `53.125 GHz` | `31.4 dB` | Excludes `+6.76%` baud-overhead IL; `b_1 = 0.70`, `sum_{i=2..9}|b_i| = 0.76`, `alpha* = 0.79` |
| **CH5** | `KR_1mCabledBP_31p4dB` | Track-2: 224G CFEC (`112 GBd`) | `56.0 GHz` | `33.6 dB` | CEI-224G-LR (`1.3%` from `113.44-GBd` Nyquist); `b_1 = 0.70`, `sum_{i=2..9}|b_i| = 0.93`, `alpha* = 0.84` |

---

## 2. Algorithmic, Fixed-Point & Arithmetic Edge Bounds

### 2.1 First-Order Two-State Markov Trigger Model Parameters
Empirical trigger-probability and burst-persistence tuples `(p_u, p_{11})` measured on CH4 (`31.4 dB` IL, `38.0 dB` SNR) for subgroup length `L_G = 16`:
- `alpha_th = 0.45`: `(p_u, p_{11}) = (0.114, 0.179)` → closes `47.7%` of the i.i.d.-to-simulation trigger-drop gap at `M_G = 3`.
- `alpha_th = 0.25`: `(p_u, p_{11}) = (0.038, 0.094)` → lag-1 chain underestimates multi-tap clustering at tight thresholds; direct simulation confirms `M_G = 3, K_win = 7` limits drops to `0.48%` at nominal SNR (`41.2 dB`) and `11.2%` at `38.0 dB`.

### 2.2 Datapath Precision, PWL-Quad & Reverse-BM Bounds
- **Internal Primary/Secondary Summer (`z_n`)**: 12-bit signed intermediate sum saturated to `[-256, 255]` (`9b Q4.5` post-saturation; `0%` clipping impact on CH5 `43.0 dB` BER).
- **Chip-Wide `3*b_i` Precomputation (`rtl/dfe_tap_precomp.sv`)**: `0.27–0.68 kGE` across all evaluated SB-DFE cores (`0.45 kGE` in Balanced★, `0.1%` of total area), with `0.000 mW` dynamic switching power under static MMSE taps.
- **PWL-Quad Branch Metric (`rtl/pwl_quad_bm.sv`)**: `7b UQ4.3`, saturating at `15.75` (`126` LSBs) for `|e| >= 3.97`. Continuous piecewise-linear interpolation exhibits at most `+12.5%` positive root bias on `m in (0, 0.5)`, incurring `< 0.02 dB` SNR loss vs. ideal `l_2` on CH4 (`38 dB`).
- **Exact Reverse-BM Identity (`|z_0 - a_rev| = 32 + m4_0` in UQ4.5)**: `BM_sec,e(0)` depends solely on `4b m4_0 in [0, 14]` (max value `18`, eliminating all `9b z_pri` delay registers). Right-shift quantization in `pwl_quad_bm.sv` incurs at most `-1 LSB` truncation at `m4_0 in {3, 7, 11}` (`0` measurable SNR degradation).
- **Overflow-Free Path Metric & Gain Widths**:
  - `K_win <= 8` (Compact, Balanced★): `PM_W = 10` (`UQ7.3`, worst-case `PM <= 900`), `GAIN_W = 11` (`Q8.3`).
  - `K_win = 9` (Max-Perf): `PM_W = 11` (`UQ8.3`, worst-case `PM <= 1,026`), `GAIN_W = 12` (`Q9.3`), plus `+1`-bit widened `ΔG` subtraction (`+4.2 kGE` area cost vs. 10-bit). Note that `2 * K_win = 18 > L_G = 16` introduces 4 boundary-adjacent engine triples that conservatively over-suppress across subgroup borders with negligible BER impact.
- **Level-Mismatch Ratio (`RLM`) Sensitivity**: Uncompensated `RLM = 0.95` compresses inner PAM-4 levels by `1.6–3.2 LSB` (`Q4.5`) and perturbs 9-tap ISI cancellation by up to `2.6–5.2 LSB` peak. Standard TX/RX RLM calibration (`RLM ~ 1.0`) is therefore assumed for both `lpack` and `3*b_i` precomputation.

---

## 3. Forensic Link Ablations & 95% Confidence Intervals

### 3.1 CH4 Two-Pass SOVA Ablation (at `1e-3` and `2.4e-4` Chase BER)
Relative to soft-slicer SB-DFE-CURE (`HARD_ONLY = 0`):
- **Hard-Pool Only (`M_G = 3`, slicer LLRs)**: `+0.11 dB` at `1e-3`, `+0.05 dB` at `2.4e-4`.
- **Blind Trigger-Based CURE + 1-Bit Erasure (`m_n < alpha_th`)**: `-0.05` to `-0.14 dB` (degradation); at `0.25×` damping, gain remains `<= +0.07 dB`.
- **Pass 5A Root Only (`j = 0`)**: `+0.26 dB` at `1e-3`, `+0.18 dB` at `2.4e-4` (trailing over-confidence increases `69.7% -> 74.8%`).
- **Full Two-Pass Sparse Local SOVA (Float / RTL at `2.4e-4`)**:
  - Compact (`M_G = 2, K_win = 8`): `+0.85 dB` / `+0.94 dB`
  - Balanced★ (`M_G = 3, K_win = 7`): `+1.00 dB` / `+1.08 dB`
  - Max-Perf (`M_G = 4, K_win = 9`): `+1.18 dB` / `+1.29 dB`

### 3.2 CH5 (`33.6 dB` IL, `43.0 dB` SNR) RTL Floor Forensic Ablation
On CH5 at `43.0 dB` SNR, Balanced★ RTL exhibits an inner Chase(68,60) BER floor of `1.56e-4` vs. `1.96e-5` floating-point (and `6.7e-7` for 15-tap MAP RTL), corresponding to a `+0.615 dB` quantization penalty at `2.4e-4` BER. Isolating individual fixed-point mechanisms:
- `9b y_n` output clipping: **`0%`** contribution.
- Widening far post-cursor taps `b_{5..9}` (`4b -> 6b`) alone: **`< 4%`** contribution.
- **Primary root cause**: incomplete convergence of the `H_len = 16` preset history at block-start lanes `0..7` under severe post-cursor ISI (`sum_{i=2..9}|b_i| = 0.93`; floating-point used `32-UI` pre-padding + `H_len`), compounded by `7b` ADC quantization noise (`34.9-dB` SQNR at `4*sigma`, accounting for `68%` of added noise variance):

| Configuration (CH5 `43.0 dB` SNR) | Preset History `H_len` | ADC Resolution | Chase(68,60) BER | Reduction vs. Baseline RTL |
| :--- | :---: | :---: | :---: | :---: |
| Baseline RTL (`Balanced★`) | `16 UI` | `7 bit` | `1.56e-4` | `1.0×` |
| Extended Preset (`H_len = 24`) | `24 UI` | `7 bit` | `3.9e-5` | **`3.8×`** |
| Extended Preset (`H_len = 32`) | `32 UI` | `7 bit` | `3.3e-5` | **`4.5×`** |
| Extended Preset + 8b ADC | `32 UI` | `8 bit` | `1.1e-5` | **`14.1×`** |
| Floating-Point Reference | `32+16 UI` | Float | `1.96e-5` | — |

### 3.3 Sub-Cliff CI+KP4 & Track-1 KP4 Exact Counts and 95% Confidence Intervals
- **Track-2 Sub-Cliff RTL CI+KP4 (`2,756` KP4 codewords; BRAM-free CI `P = 4, D_ci = 2`, 24-RS-symbol span)**:
  - CH4 `38.5 dB`: Balanced★ `12` vs. CURE `964` errors → **`80.3×`** reduction (95% CI `[45.5, 142.0]×`).
  - CH4 `39.0 dB`: Balanced★ `0` vs. CURE `136` errors.
  - CH5 `40.5 dB`: Balanced★ `20` vs. CURE `1,176` errors → **`58.8×`** reduction (95% CI `[37.8, 91.5]×`).
  - CH5 `41.0 dB`: Balanced★ `1` vs. CURE `252` errors (95% CI `[35.4, 1,796]×`).
- **Track-1 CH3 (`38.5 dB`, `10^5` RTL KP4 codewords, hard shared-pool mode)**:
  - Precoding OFF: Balanced★ `19` (`1.90e-4`) vs. hard CURE `45` (`4.50e-4`) → **`2.37×`** reduction (95% Poisson CI `[1.39, 4.05]×`); vs. 15F MAP `110` (`1.10e-3`, **`5.79×`**).
  - Precoding ON (`1/(1+D) mod 4`): Balanced★ `65` (`6.50e-4`) vs. hard CURE `162` (`1.62e-3`) → **`2.49×`** reduction (95% Poisson CI `[1.87, 3.32]×`); vs. 15F MAP `333` (`3.33e-3`, **`5.12×`**).
  - Cross-check at `38.25 dB`: `2.51×` (OFF) and `2.27×` (ON) below hard CURE.
  - Precoding impact: reduces pre-FEC BER by `28%`, but increases `2×`-RS symbol error rate by `+14.9%` and KP4 CER by `3.03–3.60×` because length-`L` bursts span `L + 1` UI across 5-UI RS symbols.

---

## 4. Bit-True Verilator Verification (`-DSIM_ICG`) & Full ZCU104 PL System

- **RTL Regression (`verif/run_verif.sh`)**: All 7 eight-tap configurations (`sb_dfe_base`, `sb_dfe_cure_ref` Hard & Soft, `mlsd_sova_ref`, Proposed Compact, Balanced★, and Max-Perf) are verified with `-DSIM_ICG` active latch clock gating across `102,400` symbols per config (`715,264` aggregate checked symbols, **`0` symbol/LLR/sign mismatches**), injecting `20%` random `valid_in` pipeline stalls plus `55`-cycle end-of-stream drain checks (see [`results/phase3_verilator_regression.log`](../results/phase3_verilator_regression.log)).
- **Full Dual-Track ZCU104 PL Link (`fpga/rtl/axi_lite_serdes_wrapper.sv`)**: Integrates PRBS-31/Hamming TX, 26-tap channel FIR, 32× 64-bit URNG + 256-entry 10b Q4.6 colored AWGN LUT (`5.72*sigma`), Balanced★, 24-cycle folded `8×` Chase(68,60) (`II = 2`), CI (`P = 4, D_ci = 2`), `2×` RS(544,514) KP4 checker, and AXI4-Lite control:
  - Resources: `153,529` LUTs (`66.6%`), `53,406` FFs (`11.6%`), `32` DSPs (strictly inside channel FIR/AWGN; `0` DSPs in equalizer/FEC), `0` BRAM.
  - Timing: closes `93.5 MHz` (`11.0-ns` target, `WNS = +0.301 ns`; critical path is AXI register tap fanout via `3b_i` to Stage 3 with `69.4%` routing delay), sustaining `5.98 Gb/s` (KP4) / `2.99 Gb/s` (CFEC).

---

## 5. Pre-Layout Commercial 28-nm Synthesis & Three-Point SAIF / ICG Breakdown

### 5.1 Synthesis & SAIF Methodology
- **Tool & Corner**: Synopsys Design Compiler (`T-2022.03-SP2`), `RETIME = 0`, commercial 28-nm CMOS LVT standard-cell library at the sole available typical corner (`TT, 1.0 V, 25 °C`), `ZeroWireload`, `50-ps` clock uncertainty, `0.15-ns` input/output delays, ideal clock (excluding AFE/CDR/LMS/CTS). `1 GE = 0.294 µm²`; `25 °C` LVT leakage represents `0.37%–0.52%` of total power.
- **Switching Activity**: Zero-delay Synopsys VCS (`T-2022.06`) SAIF captured under continuous full-rate (`valid_in = 1`) CH4 stimulus over `2,048` blocks (`W = 32`) or `1,024` blocks (`W = 64`) after a `64`-block warm-up. Every `dc_shell` measurement invokes `reset_switching_activity` before `read_saif -auto_map_names` in the same synthesis session (`100%` port coverage, `95.4%–99.7%` net annotated+propagated coverage).

### 5.2 Extended Three-Point Power & Area Observations
- **8-Tap FFE Overhead**: Across all 8F SB-DFE cores, the shared `ffe_bank` accounts for `122.2–122.3 kGE` (`0.036 mm²`) and `62.0–63.7 mW`.
- **Hard vs. Soft-Slicer CURE (`HARD_ONLY = 1` vs. `0`)**: Adding soft-slicer outputs to 8F CURE costs `+46.6 kGE` and `+28.5 / +29.4 / +30.5 mW` across `Nom (41.2 dB) / Cliff (39.3 dB) / Stress (37.0 dB)`. Balanced★'s overhead narrows from `+32.2%` area and `+33.1% / +38.4% / +41.1%` power vs. hard CURE to `+17.4%` area and `+14.0% / +18.6% / +20.6%` power vs. soft CURE.
- **8F Base Slight Cliff-to-Stress Dip (`114.6 -> 112.9 mW`)**: Occurs because the static MMSE 8-tap FFE L1 norm decreases slightly at lower SNR (`sum|w_8|: 266 -> 252`), marginally reducing FFE toggle activity.
- **6F Matched-Tap Cliff Powers (`39.3 dB`)**: Base `98.6 mW`, hard CURE `161.5 mW`, Balanced★ `231.3 mW`. At nominal SNR (`41.2 dB`), 6F Balanced★ saves `14.4 mW` in the shorter FFE but spends `+7.1 mW` more in Stage-3 activity (lower clock-off `34.7%` vs. `50.5%` at 8F due to higher residual ISI), yielding `-7.3 mW` net savings (`219.1` vs. `226.3 mW`).
- **Compact vs. Balanced★ Nominal Power (`231.6` vs. `226.3 mW`)**: `K_win = 8` in Compact adds two pipeline cycles (`40` vs. `38` cycles; `0.0500` vs. `0.0499 mm²` sequential area) while triggering at lower Stage-3 clock-off (`27.1%` vs. `50.5%`).
- **Controlled Stage-3 Root-ICG Power-Group Reconciliation (`USE_STAGE3_ICG = 1` vs. `0`, Balanced★ 8F 32w)**:
  - **Nom (`41.2 dB`, `50.5%` off)**: Reg `-8.78 mW` + Comb `-9.22 mW` = `-18.00 mW` dynamic savings, offset by `+0.68 mW` ICG clock-pin load → **`-17.32 mW (-7.1%)`** net (`226.3` vs. `243.6 mW`).
  - **Cliff (`39.3 dB`, `20.5%` off)**: Reg `-3.28 mW` + Comb `-3.09 mW` + ClkNet `+1.08 mW` → **`-5.29 mW (-2.1%)`** net (`244.2` vs. `249.5 mW`).
  - **Stress (`37.0 dB`, `2.6%` off)**: Reg `-0.15 mW` + Comb `-0.25 mW` + ClkNet `+1.30 mW` → **`+0.90 mW (+0.36%)`** net (`253.5` vs. `252.6 mW`).
