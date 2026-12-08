# Commercial 28-nm Synopsys Design Compiler Pre-Layout Synthesis + Dual-SAIF Flow

This directory contains the turnkey **Synopsys Design Compiler (`dc_shell`)**, **VCS (`vcs`)**, and **PrimeTime/VCS (`vcd2saif`)** scripts used to generate the 28-nm CMOS ASIC synthesis and switching-activity power results in Table II of the paper.

> **Foundry NDA Notice**: No commercial foundry standard-cell libraries (`.db`/`.lib`), synthesized gate-level netlists, SDF files, or raw vendor tool logs are included in this repository. Users with access to a commercial 28-nm standard-cell `.db` library can reproduce the exact flow by pointing `TARGET_DB` to their licensed library file(s).

## Included Files

- `synth_dc_28nm.tcl` — Parameterized pre-layout Design Compiler synthesis and in-session Dual-SAIF power flow (`875 MHz`, `RETIME=0`, `ZeroWireload`, `50-ps` clock uncertainty, `0.15-ns` I/O delays, `reset_switching_activity` before every `read_saif`, uniform integrated latch clock gating, protected `u_ffe` hierarchy, and pre-CTS high-fanout ICG clock-net ideal-network constraints).
- `gen_saif_vcs.sh` & `tb_saif_dump.sv` — Generates full-rate switching-activity `.saif` files (`tb_top/dut`) at both Nominal (`41.2 dB`, `~3.7%` trigger rate) and Stress (`37.0 dB`, `~15.8%` trigger rate) operating points across all 10 configurations.
- `gen_saif_stim.py`, `saif_operating_points.json`, & `stim/*.hex` — Pre-generated ADC stimulus vectors and quantized equalizer coefficients for reproducible Dual-SAIF evaluation.
- `run_all_28nm_dc.sh` — Turnkey batch runner supporting single-core smoke checks (`SMOKE_ONE=1`) and sequential/parallel 10-configuration Table II runs.
- `run_icg_ablation_28nm.sh` & `parse_icg_ablation.py` — Non-destructive 3-operating-point (`Nom 41.2 dB` / `True CH4 KP4 Cliff 39.3 dB` / `Stress 37.0 dB`) causal Stage-3 ICG ablation (`USE_STAGE3_ICG=1` vs. `USE_STAGE3_ICG=0`) plus pure-hard `Base`/`CURE` cliff evaluation.
- `parse_dc_table2.py` — Parses generated `reports_28nm/*.txt` reports into JSON, Markdown, and LaTeX macro tables.

## Usage

### 1. Single-Core Smoke Check (~3 minutes)

```bash
cd syn/dc
SMOKE_ONE=1 MAX_CORES=8 \
  TARGET_DB="/path/to/28nm_stdcell_tt.db" \
  bash run_all_28nm_dc.sh
```

Verify that:
- Library `Time_unit` is `1ns` (if your library uses `1ps`, scale `CLK_NS` accordingly).
- SAIF back-annotation net coverage in `reports_28nm/prop_bal_8f_saif_nom_coverage.txt` is `>95%` with `0%` default switching activity.

### 2. Full 10-Configuration Table II Batch Run

```bash
cd syn/dc
unset SMOKE_ONE
# Set WAVE_PAR=1 on high-core-count servers to run 4+3+3 parallel DC waves
nohup env MAX_CORES=16 WAVE_PAR=0 \
  TARGET_DB="/path/to/28nm_stdcell_tt.db" \
  bash run_all_28nm_dc.sh > run_all.log 2>&1 &
```

If SAIF files were already generated under `saif_out/`, pass `SKIP_SAIF=1` to reuse them directly.

### 3. Causal Stage-3 ICG Ablation & 39.3-dB KP4 Cliff Run

```bash
cd syn/dc
nohup env MAX_CORES=16 WAVE_PAR=1 \
  TARGET_DB="/path/to/28nm_stdcell_tt.db" \
  bash run_icg_ablation_28nm.sh > run_icg.log 2>&1 &
```

## Key Methodology Guardrails Built Into `synth_dc_28nm.tcl`

1. **Pre-CTS High-Fanout Clock-Net Modeling**: Sets `high_fanout_net_pin_capacitance 0.001` and asserts `set_ideal_network` on `clk` and manual `*u_icg*` clock-gating outputs, preventing inflated pre-CTS unbuffered clock-net dynamic power.
2. **In-Session SAIF Back-Annotation**: Runs `saif_map -start`, `compile_ultra -gate_clock`, `reset_switching_activity`, and `read_saif -auto_map_names -instance tb_top/dut` in the **same** `dc_shell` session to guarantee `95.4%–99.7%` net annotation fidelity without standalone netlist name mismatches or stale pre-NOM switching carry-over.
3. **Uniform ICG Comparison**: `rtl/icg_cell.sv` compiles identically across all four RTL architectures using synthesizable glitch-free latch-AND gating (or optional `+define+ICG_CELL=<cell_name>`), ensuring apples-to-apples clock-gating power comparisons.
