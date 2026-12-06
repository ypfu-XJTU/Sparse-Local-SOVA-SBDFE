# Sparse Local-Trellis Soft-Output Sliding-Block DFE for 112/224-Gb/s PAM-4 Receivers

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![RTL: SystemVerilog](https://img.shields.io/badge/RTL-SystemVerilog-2ea44f.svg)](rtl/)
[![FPGA: Xilinx ZCU104](https://img.shields.io/badge/FPGA-Xilinx%20ZCU104-orange.svg)](fpga/)
[![ASIC: 28-nm CMOS](https://img.shields.io/badge/ASIC-28nm%20Pre--Layout%20Synthesis-purple.svg)](syn/dc/)

Official open-source RTL, dual-track IEEE 802.3ck/dj simulation suite, bit-true Verilator verification framework, Xilinx ZCU104 FPGA link evaluator, and pre-layout 28-nm ASIC synthesis scripts for the paper:

> **Sparse Local-Trellis Soft-Output Sliding-Block DFE for 112/224-Gb/s PAM-4 Receivers**  
> **Yunpeng Fu**, **Feng Liang**, and **Zhan Qu**  
> *School of Microelectronics, Xi'an Jiaotong University, Xi'an 710049, China*  
> Target Venue: *IEEE Transactions on Circuits and Systems II: Express Briefs (TCAS-II)*  
> Corresponding Author: Feng Liang (`fengliang@xjtu.edu.cn`)

---

## Overview & Key Contributions

Scaling PAM-4 wireline receivers from 112-Gb/s (IEEE 802.3ck) to 200/224-Gb/s (IEEE 802.3dj) pairs outer RS(544,514) KP4 with a `(128,120)` Gray-XOR inner code whose **60 Gray-XOR payload bits and 8 parity bits** form a soft Hamming(68,60) Chase kernel (CFEC; standardized for IM-DD and studied for KR copper links). Under multi-tap DFE burst propagation, residual ISI pushes trailing error symbols near wrong PAM-4 centers—causing **69.7%** of burst errors to emit over-confident wrong log-likelihood ratios (`|L| > 0.5`)—whereas full 4-state Max-Log-MAP equalizers require 15-tap FFEs and incur severe hardware cost.

This repository provides an end-to-end **error-propagation-aware sparse local-trellis soft-output SB-DFE** with three core innovations:

1. **Multi-Tap Sparse Local SOVA (`sim/proposed_soft_sbdfe.py`)**: Formulating local path gain relative to the primary path (`G_pri = 0`) unifies root confirmation, multi-tap burst correction, and rival suppression into `L_seq = max(G_win - G_comp, 0) / 4` via sequential two-pass updating (order-independent Pass 5B)—cutting over-confident burst LLRs (`|L| > 0.5`) by **4.9×** (`69.7% -> 14.1%`), guided by a 1st-order 2-state Markov trigger-drop model.
2. **Partitioned O(1) Zero-Multiplier Microarchitecture (`rtl/sb_dfe_soft_proposed.sv`)**: Co-designs a 4-segment shift-add piecewise-linear quadratic (PWL-Quad) branch metric (`0` multipliers/squarers/ROM, `< 0.02 dB` loss), an exact reverse-BM identity (`|z_0 - a_rev| = 1 + m_0`) deleting all 9-bit `z_pri` delay FFs, lossless 6-bit Q1.4 PAM-4 LLR packing given `d_pri` (`-40%` LLR FFs, `-33.3%` Stage 1–5 lane registers), parallel root-clock engine gating (`USE_STAGE3_ICG`, `50.5%` / `20.5%` / `2.6%` clock-off at Nom / Cliff / Stress), and Stage 5A/5B binary-tree LLR capping for width-invariant **O(1)** timing across `W = 32` and `W = 64`.
3. **Dual-Track Link & Pre-Layout Hardware Verification (`verif/`, `fpga/`, `syn/`)**: Benchmarked against pure-hard `HARD_ONLY=1` SB-DFE Base and shadow-pipelined SB-DFE-CURE plus a cleaned 48-multiplier, 0-DSP 4-state Max-Log-MAP across three `>31`-dB IEEE 802.3ck/dj channels (plus three mild 20.0–28.3-dB channels in `channels/sbr/`), `715,264`-symbol `-DSIM_ICG` Verilator bit-true tests (`0` mismatches), Xilinx ZCU104 OOC P&R, `8.5e9`-bit Verilator RTL link runs (including `10^5` hardware KP4 codewords at 38.5 dB), and pre-layout commercial 28-nm CMOS SAIF synthesis with iso-stimulus Stage-3 ICG ablation.

<p align="center">
  <img src="docs/figs/fig2_microarch_5stage.png" width="96%" alt="Proposed Five-Stage Partitioned O(1) Soft-Output SB-DFE Microarchitecture"/>
</p>

---

## Headline Results

### 1. Dual-Track IEEE 802.3ck/dj Link Performance

<p align="center">
  <img src="docs/figs/fig3_dual_track_ber.png" width="96%" alt="Dual-Track IEEE 802.3ck/dj BER and CER Comparison"/>
</p>

Full floating-point and Verilator RTL datasets are archived in [`results/round2_part1_python.json`](results/round2_part1_python.json), [`results/round2_part2_rtl.json`](results/round2_part2_rtl.json), and [`results/phase4_link_emul.json`](results/phase4_link_emul.json).

| Track / IEEE Channel | Insertion Loss | Metric @ Target | SB-DFE-CURE (Hard) | Proposed Compact (`28d`) | **Proposed Balanced★ (`36d`)** | Proposed Max-Perf (`64d`) | 4-State Max-Log-MAP (`15F`) |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **Track 2: 200G KR CH4** | 31.4 dB @ 53.125 GHz | CFEC Gain @ KP4 Cliff (`2.4e-4` Chase BER, Float / **RTL**) | Ref. (`0.00 dB`) | `+0.85` / **`+0.94 dB`** | **`+1.00` / `+1.08 dB`** | `+1.18` / **`+1.29 dB`** | `+1.68 dB` (float) |
| **Track 2: 224G KR CH5** | 33.6 dB @ 56.0 GHz | CFEC Gain @ KP4 Cliff (`2.4e-4` Chase BER, Float / **RTL**) | Ref. (`0.00 dB`) | `+1.27` / **`+0.98 dB`** | **`+1.32` / `+1.07 dB`** | `+1.53` / **`+1.41 dB`** | — |
| **Track 1: 112G KR CH3** | 32.3 dB @ 26.56 GHz | HW KP4 CER @ 38.5 dB (`10^5` cw, Prec. OFF / ON) | `4.50e-4` / `1.62e-3` | — | **`1.90e-4` / `6.50e-4`** (**`2.37× / 2.49×`** lower) | — | `1.10e-3` / `3.33e-3` (`5.79× / 5.12×` higher) |

> **Ablations on CH4 (`1e-3` / `2.4e-4` cliff)**: Hard-Pool Only (`M_G=3`, slicer LLR) gains only `+0.11 / +0.05 dB`, CURE + 1-bit burst erasure *degrades* `-0.05` to `-0.14 dB` (false alarms flood `Q=6`), and Pass 5A Root Only gains `+0.26 / +0.18 dB`—confirming that 88%–95% of the gain comes from two-pass sparse local SOVA.

### 2. Xilinx ZCU104 Post-Implementation OOC Results (Table I, Vivado 2024.2, `xczu7ev-ffvc1156-2-e`)

All 10 standalone cores use `0` DSPs and close Place & Route under an over-constrained 6.250-ns target with `<= Level-4` congestion and zero routing overflow (full data in [`results/phase4_fpga_table1.json`](results/phase4_fpga_table1.json) and [`fpga/reports_cores/summary_cores_zcu104.csv`](fpga/reports_cores/summary_cores_zcu104.csv)):

| Architecture | Taps | Sec. Dec. / Sq. | Tot. LUTs | Core LUTs | CLB FFs | CARRY8 | DSP | Routed Fmax | Throughput |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| SB-DFE Base (`32w`, Hard) | 8F+9D | 0 / 0 | 31,636 | 7,988 | 3,988 | 2,432 | 0 | 173.2 MHz | 11.08 Gb/s |
| SB-DFE-CURE (`32w`, Hard) | 8F+9D | 44 / 88 | 53,554 | 29,904 | 6,893 | 4,137 | 0 | 114.9 MHz | 7.35 Gb/s |
| 4-State Max-Log-MAP (`32w`, Soft) | 15F+1a | ACS / 0 | 143,553 | 99,342 | 20,076 | 13,901 | 0 | 111.2 MHz | 7.12 Gb/s |
| Proposed Compact (`32w`, Soft) | 8F+9D | 28 / **0** | 56,986 | 33,340 | 11,775 | 3,379 | **0** | **132.2 MHz** | **8.46 Gb/s** |
| **Proposed Balanced★ (`32w`, Soft)** | 8F+9D | 36 / **0** | **65,788** (`-54.2%`) | **42,139** (`-57.6%`) | 12,951 | 3,927 | **0** | **127.2 MHz** | **8.14 Gb/s** |
| Proposed Max-Perf (`32w`, Soft) | 8F+9D | 64 / **0** | 87,459 | 63,813 | 16,822 | 5,294 | **0** | 87.7 MHz | 5.61 Gb/s |
| SB-DFE Base / CURE (`6F`, `32w`, Hard) | 6F+9D | 0/0, 44/88 | 25,859 / 47,614 | 8,037 / 29,790 | 3,398 / 6,302 | 1,952 / 3,663 | 0 | 172.8 / 114.6 MHz | 11.06 / 7.34 Gb/s |
| Proposed Balanced★ (`6F`, `32w`, Soft) | 6F+9D | 36 / **0** | 60,408 | 42,585 | 12,368 | 3,445 | **0** | 125.8 MHz | 8.05 Gb/s |
| **Proposed Balanced★ (`8F`, `64w`, Soft)** | 8F+9D | 72 / **0** | **128,729** (`1.96×`) | **81,518** (`1.93×`) | 24,813 (`1.92×`) | 7,532 | **0** | **124.6 MHz** (`-2.0%`) | **15.95 Gb/s** |

> **Benchmarks & Full PL Link**: Reference Base and CURE strip soft-LLR pipes (`HARD_ONLY=1`, shadow-pipelined squarers); 4-state Max-Log-MAP is a cleaned 48-mult, 0-DSP core with registered `alpha` and on-the-fly marginalization. The OOC full ZCU104 dual-track PL link (`axi_lite_serdes_wrapper`, Balanced★ + PRBS/Hamming TX + 26-Tap FIR + Q3.6 Colored AWGN + 8× Chase + CI + RS-KP4 + AXI4-Lite, `II=2`) uses `153,529` LUTs (`66.6%`), `53,406` FFs (`11.6%`), `32` DSPs, `0` BRAM, closing at `WNS = +0.301 ns` (`93.5 MHz`, 11.0-ns target; `5.98 Gb/s` KP4 / `2.99 Gb/s` CFEC).

### 3. Pre-Layout Commercial 28-nm CMOS Synthesis & Causal Stage-3 ICG Ablation (Table II)

Equalizer-core pre-layout synthesis (excluding AFE/CDR/LMS/CTS) in **commercial 28-nm CMOS (LVT, TT, 1.0 V, 25 °C)** with Synopsys Design Compiler (`T-2022.03-SP2`, `RETIME=0`, target `875 MHz`, ideal clock, `1 GE = 0.294 µm²`, LVT leakage `0.4%–0.8%`) and full-rate VCS (`T-2022.06`) SAIF switching activity (`100%` port, `98.0%–99.9%` net coverage, `0%` default; full data in [`results/phase5_28nm_dc_signoff.json`](results/phase5_28nm_dc_signoff.json) and [`results/phase5_28nm_icg_ablation.json`](results/phase5_28nm_icg_ablation.json)):

| Architecture | Rate | Gate Eq. (kGE) | Fmax (MHz) | Area (mm²) | Power Nom / Stress (mW) | Energy Nom / Stress (pJ/b) |
| :--- | :---: | ---: | ---: | ---: | :---: | :---: |
| SB-DFE Base (`8F`, `32w`, Hard) | 56 Gb/s | 211.3k | 875.0 | 0.062 | 102.6 / 112.9 | 1.83 / 2.02 |
| SB-DFE-CURE (`8F`, `32w`, Hard) | 56 Gb/s | 371.0k | 875.0 | 0.109 | 152.6 / 179.7 | 2.73 / 3.21 |
| 4-State Max-Log-MAP (`15F`, `32w`, Soft) | 54.6 Gb/s* | 1,488.1k | 852.6* | 0.438 | 427.2 / 654.3* | 7.83 / 11.99 |
| Proposed Compact (`8F`, `32w`, Soft) | 56 Gb/s | 453.1k (`-69.6%`) | 875.0 | 0.133 | 208.8 / 243.9 | 3.73 / 4.36 |
| **Proposed Balanced★ (`8F`, `32w`, Soft)** | 56 Gb/s | **490.4k** (`-67.0%`) | **875.0** | **0.144** (`0.108` core, `-70.8%`) | **203.5 / 253.6** | **3.63 / 4.53** (`-53.6% / -62.2%`) |
| Proposed Max-Perf (`8F`, `32w`, Soft) | 56 Gb/s | 639.0k (`-57.1%`) | 875.0 | 0.188 | 235.8 / 316.4 | 4.21 / 5.65 |
| SB-DFE Base / CURE (`6F`, `32w`, Hard) | 56 Gb/s | 181.2k / 340.5k | 875.0 | 0.053 / 0.100 | 88.3 / 99.1 & 144.9 / 168.3 | 1.58 / 1.77 & 2.59 / 3.01 |
| Proposed Balanced★ (`6F`, `32w`, Soft) | 56 Gb/s | 460.1k (`-69.1%`) | 875.0 | 0.135 | 205.8 / 244.7 | 3.68 / 4.37 |
| **Proposed Balanced★ (`8F`, `64w`, Soft)** | **112 Gb/s** | **1,039.2k** (`2.12×`) | **875.0** | **0.306** | **473.6 / 572.5** | **4.23 / 5.11** |

*\*All nine SB-DFE/proposed cores close 875.0 MHz (`WNS = 0.00 ns`). Unretimed 4-state Max-Log-MAP closes `852.6 MHz` (`-0.03 ns`, `54.6 Gb/s`, `427.2 / 654.3 mW` incl. `3.3 mW` leakage; `438.3 / 671.4 mW` at 875 MHz, identical `7.83 / 11.99 pJ/b`). Proprietary foundry `.db` libraries, netlists, and raw vendor logs are omitted in compliance with foundry NDA.*

#### Causal Iso-Stimulus Stage-3 Root-ICG Ablation (`USE_STAGE3_ICG=1` vs. `0`, 3 Operating Points)

Re-synthesizing Balanced★ (`8F`, `32w`) with Stage-3 ICG disabled (`clk_eng = clk_g`, `0.1442 mm²`, `WNS = 0.00 ns`) under identical SAIF vectors cleanly separates Stage-3 root-ICG savings from channel-activity scaling (see [`results/phase5_28nm_icg_ablation.md`](results/phase5_28nm_icg_ablation.md)):

| Operating Point (CH4 31.4 dB) | Stage-3 Clock-Off | Base (`8F`, Hard) | CURE (`8F`, Hard) | Balanced★ (`ICG=0`) | **Balanced★ (`ICG=1`)** | **Causal Stage-3 ICG Delta** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Nom (`41.2 dB`, `+1.9 dB` margin)** | `50.5%` | `102.6 mW` | `152.6 mW` | `215.8 mW` (`3.85 pJ/b`) | **`203.6 mW` (`3.64 pJ/b`)** | **`-12.2 mW (-5.6%)`** (Reg `-7.8`, Comb `-5.0`) |
| **True CH4 KP4 Cliff (`39.3 dB`)** | `20.5%` | `114.6 mW` | `176.4 mW` | `249.8 mW` (`4.46 pJ/b`) | **`244.2 mW` (`4.36 pJ/b`)** | **`-5.6 mW (-2.2%)`** (Reg `-3.4`, Comb `-3.3`) |
| **Stress (`37.0 dB`, `15.8%` trig.)** | `2.6%` | `112.9 mW` | `179.7 mW` | `253.0 mW` (`4.52 pJ/b`) | `253.6 mW` (`4.53 pJ/b`) | `+0.7 mW (+0.3%)` (break-even) |

<p align="center">
  <img src="docs/figs/fig4_zcu104_ppa_icg.png" width="66%" alt="ZCU104 PPA Scaling and Three-Point Stage-3 Root-ICG Activity"/>
</p>

---

## Repository Structure

```text
Sparse-Local-SOVA-SBDFE/
├── rtl/                        # Synthesizable SystemVerilog RTL (10 modules)
│   ├── sb_dfe_soft_proposed.sv #   Proposed 5-stage partitioned O(1) soft-output SB-DFE (w/ USE_STAGE3_ICG)
│   ├── sb_dfe_base.sv          #   Pure-hard (HARD_ONLY=1 default) 9-tap SB-DFE (Bailey et al., JSSC'22)
│   ├── sb_dfe_cure_ref.sv      #   Pure-hard shadow-pipelined SB-DFE-CURE (Park et al., TCAS-II'26)
│   ├── mlsd_sova_ref.sv        #   Cleaned 48-mult, 0-DSP 4-state Max-Log-MAP (15-tap FFE + 1+aD)
│   ├── arbiter_min_margin.sv   #   O(1) 16:M_G staggered subgroup tournament arbiter
│   ├── decisor_9tap.sv         #   Zero-multiplier 4:1-mux 9-tap DFE decisor
│   ├── dfe_tap_precomp.sv      #   Chip-wide 3*b_i shift-add precomputation block
│   ├── ffe_bank.sv             #   Shared 2-tap pair-summing FFE bank + 3-beat rolling buffer
│   ├── pwl_quad_bm.sv          #   4-segment shift-add PWL-Quad branch metric (0 multipliers)
│   └── icg_cell.sv             #   Portable glitch-free ICG cell (SYNTHESIS_28NM / SIM_ICG / FPGA)
├── sim/                        # Python floating-point, Markov model, CFEC/KP4 & fixed-point suite
│   ├── proposed_soft_sbdfe.py  #   Unified sparse local-trellis SOVA + 1st-order 2-state Markov model
│   ├── baselines.py            #   SB-DFE Base, SB-DFE-CURE, 4-State MLSD/Max-Log-MAP references
│   ├── channel.py              #   IEEE 802.3ck/dj 26-tap SBR + exact colored CTLE/AFE noise + MMSE FFE
│   ├── fec_eval.py             #   Bit-exact RS-KP4(544,514), Hamming(68,60) Chase (Q=6), Conv. Interleaver
│   ├── fixed_point.py          #   Bit-exact RTL-matching fixed-point equalizer models
│   ├── extract_channels.py     #   Touchstone .s4p -> causal SBR + IEEE COM CTLE extraction
│   ├── run_phase1_*.py         #   Calibration & IEEE 802.3ck/dj baseline sweeps
│   ├── run_phase2_*.py         #   Ablation, PWL-Quad, Markov trigger-drop & Pareto sweeps
│   └── lut/                    #   MIT-licensed Hamming(68,60) Chase syndrome & test-pattern LUTs
├── verif/                      # Bit-true Verilator (-DSIM_ICG) RTL verification suite
│   ├── gen_vectors.py          #   Generates 102,400-symbol golden fixed-point vectors per config
│   ├── tb_equalizer.cpp        #   C++ harness (20% random stalls + 55-cycle drain checks)
│   ├── lint_all.sh             #   Zero-warning Verilator lint across all 4 top-level RTLs
│   └── run_verif.sh            #   7-configuration bit-true regression (715,264 symbols, 0 mismatches)
├── fpga/                       # Xilinx ZCU104 dual-track link evaluator & Vivado 2024.2 P&R scripts
│   ├── rtl/                    #   Full synthesizable PL link (TX, 26-tap Ch+Q3.6 AWGN, 8x Chase, KP4, AXI)
│   ├── sim/                    #   Cycle-accurate Verilator RTL link simulation sweep (`8.5e9` aggregate bits)
│   ├── scripts/                #   Vivado 2024.2 OOC core & full-system P&R Tcl/PowerShell scripts
│   ├── sw/                     #   Vitis C bare-metal host application for ZCU104 PS
│   └── reports_cores/          #   Post-implementation ZCU104 summary CSV
├── syn/
│   ├── yosys/                  #   Open-source Yosys + OpenSTA pre-signoff flow (`cmos28_pre.lib`)
│   └── dc/                     #   Generic commercial 28-nm Synopsys DC + 3-point VCS SAIF & ICG ablation flow
├── channels/sbr/               # Extracted IEEE 802.3ck/dj 6-channel SBR catalog & `.npz` data
├── scripts/                    # Public IEEE P802.3ck/dj `.s4p` archive fetcher
├── results/                    # Clean quantitative JSON/Markdown datasets reproducing all paper tables/plots
└── docs/figs/                  # High-resolution (300-DPI) STIX/Times paper figures
```

---

## Quick Start & Reproduction Guide

### 1. Environment Setup (Python 3.10+)

```bash
git clone https://github.com/ypfu-XJTU/Sparse-Local-SOVA-SBDFE.git
cd Sparse-Local-SOVA-SBDFE
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Run Algorithm, Markov Trigger-Drop & Dual-Track IEEE 802.3ck/dj Simulations

Pre-extracted IEEE 802.3ck/dj channel SBRs (all 6 channels: mild 20.0–28.3-dB CH0–CH2 and `>31`-dB CH3–CH5) are included in [`channels/sbr/`](channels/sbr/) so all simulations run immediately:

```bash
# Phase 1: Baseline IEEE 802.3ck (112G KP4) & 802.3dj (200G/224G CFEC) sweeps
PYTHONPATH=sim python3 sim/run_phase1_calibration.py
PYTHONPATH=sim python3 sim/run_phase1_baselines.py

# Phase 2: Two-pass local SOVA ablation, Markov trigger-drop validation & Pareto sweep
PYTHONPATH=sim python3 sim/run_phase2_ablation.py
PYTHONPATH=sim python3 sim/run_phase2_arch_study.py

# Phase 3: Bit-exact fixed-point quantization audit
PYTHONPATH=sim python3 sim/fixed_point.py
```

*(Optional)* To re-fetch the raw IEEE P802.3ck/dj `.s4p` archives directly from `ieee802.org` and re-extract SBRs from scratch:

```bash
python3 scripts/fetch_ieee_channels.py
python3 sim/extract_channels.py
```

### 3. Run Bit-True Verilator RTL Verification (`-DSIM_ICG`, 7/7 Configs)

Requires **Verilator 5.x** (`verilator` in `PATH`):

```bash
# Lint all 4 equalizer top modules
bash verif/lint_all.sh

# Generate golden vectors + compile & run all 7 configurations with real latch clock gating
bash verif/run_verif.sh
```

Expected result: **7/7 targets pass (`715,264` aggregate symbols checked, `0` symbol/LLR/sign mismatches)**, matching [`results/phase3_verilator_regression.log`](results/phase3_verilator_regression.log).

### 4. Open-Source Pre-Signoff Synthesis (Yosys + OpenSTA)

```bash
bash syn/yosys/run_yosys_sta.sh
python3 syn/yosys/parse_ppa.py
```

### 5. Xilinx ZCU104 FPGA Link Simulation & Vivado 2024.2 Place & Route

```bash
# Cycle-accurate ZCU104 full-link RTL simulation sweep (Verilator -O3)
python3 fpga/sim/run_zcu104_emul_sweep.py
```

On Windows/Linux with **Vivado 2024.2** installed:

```powershell
# All 10 standalone cores (Table I, pure-hard HARD_ONLY=1 Base/CURE & 48-mult 0-DSP Max-Log-MAP)
$env:VIVADO_BIN = "C:\Xilinx\Vivado\2024.2\bin\vivado.bat"
.\fpga\scripts\run_all_zcu104_pnr.ps1

# Full ZCU104 dual-track PL system
vivado -mode batch -source fpga/scripts/build_zcu104_system.tcl
```

### 6. Pre-Layout Commercial 28-nm ASIC Synthesis & Causal ICG Ablation Flow

Bring your own NDA-licensed 28-nm `.db` standard-cell library and Synopsys `dc_shell` / `vcs` / `vcd2saif`. See [`syn/dc/README.md`](syn/dc/README.md) for full details:

```bash
cd syn/dc
# 1. Single-core smoke test
SMOKE_ONE=1 MAX_CORES=8 TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_all_28nm_dc.sh

# 2. Full 10-configuration Table II batch run
unset SMOKE_ONE
nohup env MAX_CORES=16 TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_all_28nm_dc.sh > run_all.log 2>&1 &

# 3. 3-point (Nom 41.2 dB / Cliff 39.3 dB / Stress 37.0 dB) causal Stage-3 ICG ablation
nohup env MAX_CORES=16 WAVE_PAR=1 TARGET_DB="/path/to/28nm_stdcell_tt.db" bash run_icg_ablation_28nm.sh > run_icg.log 2>&1 &
```

---

## Acknowledgments & Third-Party Licenses

- The Hamming(68,60) Chase syndrome and `Q=6` test-pattern lookup tables in [`sim/lut/`](sim/lut/) are adapted from [`richard259/FPGA-FEC`](https://github.com/richard259/FPGA-FEC) (Barrie *et al.*, *IEEE TCAS-II*, Aug. 2025) under the MIT License; see [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).
- Channel S-parameter models are sourced from the public IEEE P802.3ck and IEEE P802.3dj task force repositories.

---

## Citation

If you find this code, RTL, or methodology useful in your research, please cite:

```bibtex
@article{fu2026sparse_sova_sbdfe,
  author  = {Fu, Yunpeng and Liang, Feng and Qu, Zhan},
  title   = {Sparse Local-Trellis Soft-Output Sliding-Block {DFE} for 112/224-{Gb/s} {PAM-4} Receivers},
  journal = {IEEE Transactions on Circuits and Systems II: Express Briefs},
  year    = {2026},
  note    = {Submitted; code available at \url{https://github.com/ypfu-XJTU/Sparse-Local-SOVA-SBDFE}}
}
```

## License

This repository is released under the [MIT License](LICENSE).
