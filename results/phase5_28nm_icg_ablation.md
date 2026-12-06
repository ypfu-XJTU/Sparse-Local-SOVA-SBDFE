# 28-nm Causal Stage-3 ICG Ablation & 3-Point SAIF Sign-Off Summary

| Config | Area (mm^2) | kGE | Core (mm^2) | WNS (ns) | Nom 41.2dB (mW / pJ/b) | Cliff 39.3dB (mW / pJ/b) | Stress 37.0dB (mW / pJ/b) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Balanced* (8F, Stage-3 ICG=1) | 0.1441 | 490.3 | 0.1082 | 0.000 (MET) | 203.62 / 3.64 | 244.18 / 4.36 | 253.62 / 4.53 |
| Balanced* (8F, Stage-3 ICG=0) | 0.1442 | 490.6 | 0.1083 | 0.000 (MET) | 215.79 / 3.85 | 249.77 / 4.46 | 252.96 / 4.52 |
| CURE [7] (8F, HARD_ONLY=1) | 0.1091 | 371.0 | 0.0731 | 0.000 (MET) | 152.65 / 2.73 | 176.45 / 3.15 | 179.68 / 3.21 |
| SB-DFE Base [6] (8F, HARD_ONLY=1) | 0.0621 | 211.3 | 0.0261 | 0.000 (MET) | 102.63 / 1.83 | 114.60 / 2.05 | 112.91 / 2.02 |

## Causal Iso-Stimulus Stage-3 ICG Savings (`Balanced* ICG=1` vs `Balanced* ICG=0`)

| Operating Point | ICG=0 (mW) | ICG=1 (mW) | Total Delta (mW / %) | dClkInt (mW) | dRegTot (mW) | dCombTot (mW) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Nom 41.2 dB (+1.9 dB margin) | 215.79 | 203.62 | -12.17 mW (-5.64%) | -5.06 | -7.81 | -5.05 |
| True CH4 KP4 Cliff 39.3 dB | 249.77 | 244.18 | -5.59 mW (-2.24%) | -1.86 | -3.38 | -3.29 |
| Stress 37.0 dB (15.8% act) | 252.96 | 253.62 | +0.66 mW (+0.26%) | -0.10 | -0.22 | -0.42 |
