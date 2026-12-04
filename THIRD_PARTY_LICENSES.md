# Third-Party Licenses & Attributions

## 1. `richard259/FPGA-FEC` (MIT License)

The Hamming(68,60) Chase decoder lookup tables (`sim/lut/syndrome_lut_68_60.mem` and `sim/lut/test_patterns.mem`) and the matching IEEE 802.3dj Hamming(68,60) parity equations and convolutional interleaver parameters referenced in `sim/fec_eval.py`, `fpga/rtl/fpga_tx_gen_32w.sv`, and `fpga/rtl/fpga_chase_ci_rx_32w.sv` are adapted from:

- **Repository**: https://github.com/richard259/FPGA-FEC
- **Publication**: R. Barrie *et al.*, "FPGA-Based Forward Error Correction Emulation Platform for 200G/Lane Wireline Links," *IEEE Transactions on Circuits and Systems II: Express Briefs*, Aug. 2025.
- **License**: MIT License (full license text included below and in `sim/lut/LICENSE_FPGA_FEC.txt`).

```text
MIT License

Copyright (c) 2024 richard259

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 2. IEEE P802.3ck / P802.3dj Public Channel Models

The extracted single-bit responses in `channels/sbr/` are derived from publicly available Touchstone `.s4p` channel contributions hosted on the IEEE 802.3 Task Force public tool directories (`https://www.ieee802.org/3/ck/public/tools/` and `https://www.ieee802.org/3/dj/public/tools/`). See `scripts/fetch_ieee_channels.py` for exact upstream URLs.
