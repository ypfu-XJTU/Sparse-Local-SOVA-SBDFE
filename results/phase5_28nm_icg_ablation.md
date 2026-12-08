# 28-nm Clean 3-Point SAIF Sign-Off & Causal Stage-3 ICG Ablation (C02-Fixed)

Protocol: `reset_switching_activity` executed **before** every `read_saif` (`nom` / `cliff39p3` / `stress15pct`).

| Config | Area (mm^2) | kGE | Core (mm^2) | WNS (ns) | Nom 41.2dB (mW / pJ/b) | Cliff 39.3dB (mW / pJ/b) | Stress 37.0dB (mW / pJ/b) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Balanced* (8F, Stage-3 ICG=1) | 0.1442 | 490.3 | 0.1082 | +0.000 (MET) | 226.33 / 4.04 | 244.19 / 4.36 | 253.54 / 4.53 |
| Balanced* (8F, Stage-3 ICG=0) | 0.1440 | 489.9 | 0.1081 | +0.000 (MET) | 243.65 / 4.35 | 249.48 / 4.46 | 252.64 / 4.51 |
| CURE [7] (8F, HARD_ONLY=1) | 0.1091 | 371.0 | 0.0731 | +0.000 (MET) | 170.09 / 3.04 | 176.45 / 3.15 | 179.68 / 3.21 |
| CURE [7] (8F, HARD_ONLY=0) | 0.1228 | 417.6 | 0.0868 | +0.000 (MET) | 198.62 / 3.55 | 205.83 / 3.68 | 210.17 / 3.75 |
| SB-DFE Base [6] (8F, HARD_ONLY=1) | 0.0621 | 211.3 | 0.0261 | +0.000 (MET) | 113.54 / 2.03 | 114.60 / 2.05 | 112.91 / 2.02 |
| 4-State Max-Log-MAP (15F, @875 MHz raw) | 0.4375 | 1488.1 | 0.3701 | -0.030 (VIOLATED) | 669.28 / 11.95 | 670.08 / 11.97 | 671.39 / 11.99 |

## Causal Iso-Stimulus Stage-3 ICG Savings (`Balanced* ICG=1` vs `Balanced* ICG=0`)

| Operating Point | ICG=0 (mW) | ICG=1 (mW) | Total Delta (mW / %) | dReg (mW) | dComb (mW) | dClkNet (mW) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Nom 41.2 dB (+1.9 dB margin) | 243.646 | 226.333 | -17.313 mW (-7.11%) | -8.775 | -9.218 | +0.680 |
| True CH4 KP4 Cliff 39.3 dB | 249.482 | 244.191 | -5.291 mW (-2.12%) | -3.278 | -3.092 | +1.079 |
| Stress 37.0 dB (15.8% act) | 252.638 | 253.540 | +0.902 mW (+0.36%) | -0.147 | -0.254 | +1.302 |
