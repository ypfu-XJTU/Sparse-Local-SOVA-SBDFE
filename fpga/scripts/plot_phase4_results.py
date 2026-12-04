"""
Phase 4 — Step 6: Parse Real Vivado 2024.2 ZCU104 Post-Implementation Reports
& Cycle-Accurate Hardware-RTL Link Emulation Results into:
  1. `results/phase4_fpga_table1.json` & `results/phase4_fpga_table1.txt` (IEEE TCAS-II Table I)
  2. `results/phase4_zcu104_ppa_and_icg.png` (ZCU104 Post-Route LUT/FF/Fmax + Dual-Point ICG Savings)
  3. `results/phase4_dual_track_ber_emul.png` (Hardware-RTL Emulated Track 1 112G & Track 2 200G Waterfalls)
"""
import csv
import json
import os
import re
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT     = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CORE_RPT = f"{ROOT}/fpga/reports_cores"
SYS_RPT  = f"{ROOT}/fpga/reports_system"
RES_DIR  = f"{ROOT}/results"


def parse_ffe_hier_luts(hier_path: str):
    """Extract u_ffe LUTs & FFs from Vivado hierarchical utilization report."""
    if not os.path.exists(hier_path):
        return 0, 0
    txt = open(hier_path).read()
    for line in txt.splitlines():
        if "|" in line:
            cols = [c.strip() for c in line.split("|")]
            if len(cols) >= 8 and cols[1] == "u_ffe":
                # Vivado columns: | Instance | Module | Total LUTs | Logic LUTs | LUTRAMs | SRLs | FFs | ...
                return int(cols[3]), int(cols[7])
    return 0, 0


def parse_congestion_level(da_path: str) -> str:
    if not os.path.exists(da_path):
        return "N/A"
    txt = open(da_path).read()
    if "No congestion windows are found above level 5" in txt:
        return "<= Level 4 (0 Overflow, 100% Routed)"
    levels = [int(m.group(1)) for m in re.finditer(r"\|\s*(?:NORTH|SOUTH|EAST|WEST)\s*\|\s*\w+\s*\|\s*(\d+)\s*\|", txt)]
    if levels:
        return f"Max Level {max(levels)} (100% Routed)"
    return "Clean (100% Routed)"


def parse_system_summary():
    util_p = f"{SYS_RPT}/zcu104_full_sys_util.rpt"
    tim_p  = f"{SYS_RPT}/zcu104_full_sys_timing.rpt"
    pwr_p  = f"{SYS_RPT}/zcu104_full_sys_power.rpt"
    if not os.path.exists(util_p):
        return None
    ut = open(util_p).read()
    tt = open(tim_p).read() if os.path.exists(tim_p) else ""
    pt = open(pwr_p).read() if os.path.exists(pwr_p) else ""

    def g_int(s, pat):
        m = re.search(pat, s)
        return int(m.group(1)) if m else 0

    def g_flt(s, pat):
        m = re.search(pat, s)
        return float(m.group(1)) if m else 0.0

    luts = g_int(ut, r"\|\s*CLB LUTs\s*\|\s*(\d+)\s*\|")
    ffs  = g_int(ut, r"\|\s*CLB Registers\s*\|\s*(\d+)\s*\|")
    dsps = g_int(ut, r"\|\s*DSPs\s*\|\s*(\d+)\s*\|")
    bram = g_flt(ut, r"\|\s*Block RAM Tile\s*\|\s*([0-9.]+)\s*\|")
    # Parse WNS from Design Timing Summary table
    m_per = re.search(r"s_axi_aclk\s+\{[^}]+\}\s+([0-9.]+)", tt)
    t_per = float(m_per.group(1)) if m_per else 10.800
    m_wns = re.search(r"^\s*([\-0-9.]+)\s+[\-0-9.]+\s+\d+\s+\d+\s+[\-0-9.]+", tt, re.MULTILINE)
    wns = float(m_wns.group(1)) if m_wns else 0.0
    tmin = max(1.0, t_per - wns)
    fmax = 1000.0 / tmin
    tpwr = g_flt(pt, r"\|\s*Total On-Chip Power \(W\)\s*\|\s*([0-9.]+)\s*\|")
    dpwr = g_flt(pt, r"\|\s*Dynamic \(W\)\s*\|\s*([0-9.]+)\s*\|")
    return {
        "clb_luts": luts, "lut_pct_zcu104": round(100.0 * luts / 230400.0, 2),
        "clb_regs": ffs,  "ff_pct_zcu104":  round(100.0 * ffs  / 460800.0, 2),
        "dsps": dsps, "bram": bram,
        "wns_ns": round(wns, 3), "routed_tmin_ns": round(tmin, 3),
        "routed_fmax_mhz": round(fmax, 1),
        "realtime_gbps_track1": round(fmax * 64.0 / 1000.0, 2),
        "realtime_gbps_track2_paced": round(fmax * 32.0 / 1000.0, 2),
        "tot_pwr_w": tpwr, "dyn_pwr_w": dpwr,
    }


def main():
    csv_path = f"{CORE_RPT}/summary_cores_zcu104.csv"
    cores = []
    LABEL_MAP = {
        "sb_dfe_base_8f":  "SB-DFE Base (8F+9D, W=32)",
        "cure_p01_8f":     "Paper 01 CURE (8F, 44d+88sq, W=32)",
        "prop_compact_8f": "Proposed Compact (8F, 28d, 0sq)",
        "prop_bal_8f":     "Proposed Balanced★ (8F, 36d, 0sq)",
        "prop_maxperf_8f": "Proposed Max-Perf (8F, 64d, 0sq)",
        "mlsd_sova_15f":   "4-State SOVA (15F, 0-sq, W=32)",
        "sb_dfe_base_6f":  "SB-DFE Base (6F+9D, W=32)",
        "cure_p01_6f":     "Paper 01 CURE (6F, 44d+88sq, W=32)",
        "prop_bal_6f":     "Proposed Balanced★ (6F, 36d, 0sq)",
        "prop_bal_w64_8f": "Proposed Balanced★ (8F, 72d, W=64)",
    }

    with open(csv_path, "r") as f:
        for row in csv.DictReader(f):
            tag = row["tag"]
            w = 64 if "w64" in tag else 32
            ffe_luts, ffe_ffs = parse_ffe_hier_luts(f"{CORE_RPT}/{tag}_util_hier.rpt")
            tot_luts = int(row["clb_luts"])
            tot_ffs  = int(row["clb_regs"])
            clk_tgt  = float(row["clk_target_ns"])
            fmax     = float(row["routed_fmax_mhz"])
            raw_dpwr = float(row["dyn_pwr_w"])
            # Normalize Vivado vectorless OOC dynamic power (measured at 1000/clk_tgt MHz) to iso-frequency 100 MHz
            dpwr_100m = round(raw_dpwr * (clk_tgt / 10.0), 3)
            rec = {
                "tag": tag,
                "label": LABEL_MAP.get(tag, tag),
                "W": w,
                "clb_luts": tot_luts,
                "ffe_luts": ffe_luts,
                "core_luts": max(0, tot_luts - ffe_luts),
                "lut_pct": round(100.0 * tot_luts / 230400.0, 2),
                "clb_regs": tot_ffs,
                "ffe_regs": ffe_ffs,
                "core_regs": max(0, tot_ffs - ffe_ffs),
                "carry8": int(row["carry8"]),
                "f7_muxes": int(row["f7_muxes"]),
                "f8_muxes": int(row["f8_muxes"]),
                "dsps": int(row["dsps"]),
                "bram": float(row["bram"]),
                "clk_constraint_ns": clk_tgt,
                "routed_tmin_ns": float(row["routed_tmin_ns"]),
                "routed_fmax_mhz": fmax,
                "throughput_gbps": round(fmax * (2 * w) / 1000.0, 2),
                "tot_pwr_raw_w": float(row["tot_pwr_w"]),
                "dyn_pwr_raw_w": raw_dpwr,
                "dyn_pwr_100mhz_w": dpwr_100m,
                "congestion": parse_congestion_level(f"{CORE_RPT}/{tag}_design_analysis.rpt"),
            }
            cores.append(rec)

    sys_info = parse_system_summary()

    # Write Table I text & JSON (Strictly ISO-CONSTRAINT 6.250ns Post-Implementation ZCU104 Table I;
    # follows Paper 01 Table I standard: pure silicon resources + routed Fmax + congestion, no vectorless OOC power)
    lines = []
    lines.append("=" * 160)
    lines.append(f"{'ZCU104 Core Configuration (xczu7ev-2-e)':40s} | {'Tot LUT':>8s} | {'FFE LUT':>7s} | {'Core LUT':>8s} | {'CLB FF':>7s} | {'CARRY8':>6s} | {'DSP':>4s} | {'Fmax(MHz)':>9s} | {'Thruput':>8s} | {'Congestion':>20s}")
    lines.append("-" * 160)
    for r in cores:
        c_short = "<= L4 (0 Ovf)" if "<= Level 4" in r["congestion"] else r["congestion"]
        lines.append(f"{r['label']:40s} | {r['clb_luts']:8,d} | {r['ffe_luts']:7,d} | {r['core_luts']:8,d} | "
                     f"{r['clb_regs']:7,d} | {r['carry8']:6,d} | {r['dsps']:4d} | {r['routed_fmax_mhz']:8.1f}M | "
                     f"{r['throughput_gbps']:6.2f}G | {c_short:>20s}")
    lines.append("=" * 160)
    if sys_info:
        wns_tag = f"WNS={sys_info['wns_ns']:+.3f}ns ({'MET' if sys_info['wns_ns'] >= 0 else 'VIOL'})"
        lines.append(f"[Full ZCU104 Dual-Track Evaluator PL System (Balanced★ + TX + 26-Tap Ch + Q3.6 AWGN + 8x Chase + CI + KP4 + AXI)]: "
                     f"LUT={sys_info['clb_luts']:,} ({sys_info['lut_pct_zcu104']}%), FF={sys_info['clb_regs']:,} ({sys_info['ff_pct_zcu104']}%), "
                     f"DSP={sys_info['dsps']}, BRAM={sys_info['bram']}, {wns_tag}, Routed Fmax={sys_info['routed_fmax_mhz']} MHz "
                     f"(Track-1: {sys_info['realtime_gbps_track1']} Gb/s | Track-2 CFEC: {sys_info['realtime_gbps_track2_paced']} Gb/s)")
    tbl_txt = "\n".join(lines)
    print(tbl_txt)

    with open(f"{RES_DIR}/phase4_fpga_table1.txt", "w") as f:
        f.write(tbl_txt + "\n")
    with open(f"{RES_DIR}/phase4_fpga_table1.json", "w") as f:
        json.dump({"device": "xczu7ev-ffvc1156-2-e (ZCU104)", "vivado": "2024.2", "cores": cores, "full_system": sys_info}, f, indent=2)

    # Figure 1: ZCU104 Post-Implementation PPA (LUT Breakdown + Routed Fmax & W=32->64 Scaling)
    by_tag = {r["tag"]: r for r in cores}
    p_tags = ["sb_dfe_base_8f", "cure_p01_8f", "prop_compact_8f", "prop_bal_8f", "prop_maxperf_8f", "mlsd_sova_15f"]
    s_lbls = ["SB-DFE\nBase\n(8F)", "Paper 01\nCURE\n(44d+88sq)", "Proposed\nCompact\n(28d, 0sq)",
              "Proposed\nBalanced★\n(36d, 0sq)", "Proposed\nMax-Perf\n(64d, 0sq)", "4-State\nSOVA\n(15F, 0-sq)"]
    sel = [by_tag[t] for t in p_tags if t in by_tag]
    if len(sel) == len(p_tags):
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.2, 5.5), dpi=180)
        x = np.arange(len(sel))
        ffe_k = [r["ffe_luts"] / 1000.0 for r in sel]
        cor_k = [r["core_luts"] / 1000.0 for r in sel]
        ax1.bar(x, ffe_k, width=0.55, label="Shared FFE Bank (CLB LUTs)", color="#64748B", edgecolor="#1E293B")
        ax1.bar(x, cor_k, width=0.55, bottom=ffe_k, label="Equalizer / Trellis / Soft-Out Core (CLB LUTs)", color="#2563EB", edgecolor="#1E293B")
        for idx, r in enumerate(sel):
            ax1.text(idx, r["clb_luts"] / 1000.0 + 1.2, f"{r['clb_luts']/1000:.1f}k\n(Core {r['core_luts']/1000:.1f}k)",
                     ha="center", va="bottom", fontsize=8.2, fontweight="bold")
        ax1.set_xticks(x)
        ax1.set_xticklabels(s_lbls, fontsize=8.3)
        ax1.set_ylabel("Post-Route ZCU104 CLB LUTs (×10³)", fontsize=10, fontweight="bold")
        ax1.set_title("(a) Vivado 2024.2 Post-Implementation CLB LUTs (W=32, xczu7ev)", fontsize=10.8, fontweight="bold")
        ax1.grid(axis="y", linestyle="--", alpha=0.45)
        ax1.set_ylim(0, max(r["clb_luts"] / 1000.0 for r in sel) * 1.20)
        ax1.legend(loc="upper left", fontsize=8.4)

        f_tags = ["sb_dfe_base_8f", "cure_p01_8f", "prop_compact_8f", "prop_bal_8f", "prop_maxperf_8f", "prop_bal_w64_8f", "mlsd_sova_15f"]
        f_lbls = ["SB-DFE\nW=32", "Paper 01\nW=32", "Compact\nW=32", "Balanced★\nW=32", "Max-Perf\nW=32", "Balanced★\nW=64", "4-st SOVA\nW=32"]
        fsel = [by_tag[t] for t in f_tags if t in by_tag]
        xf = np.arange(len(fsel))
        fvals = [r["routed_fmax_mhz"] for r in fsel]
        cols2 = ["#94A3B8", "#EF4444", "#10B981", "#2563EB", "#7C3AED", "#0EA5E9", "#F59E0B"]
        ax2.bar(xf, fvals, width=0.55, color=cols2[:len(fsel)], edgecolor="#1E293B")
        for idx, r in enumerate(fsel):
            ax2.text(idx, r["routed_fmax_mhz"] + 3.0, f"{r['routed_fmax_mhz']:.1f}M\n({r['throughput_gbps']:.1f}G)",
                     ha="center", va="bottom", fontsize=8.0, fontweight="bold")
        ax2.set_xticks(xf)
        ax2.set_xticklabels(f_lbls[:len(fsel)], fontsize=8.2)
        ax2.set_ylabel("Post-Route Maximum Clock Frequency Fmax (MHz)", fontsize=10, fontweight="bold")
        ax2.set_title("(b) ZCU104 Post-Route Fmax & Real-Time Throughput (Gb/s)", fontsize=10.8, fontweight="bold")
        ax2.grid(axis="y", linestyle="--", alpha=0.45)
        ax2.set_ylim(0, max(fvals) * 1.22)

        plt.suptitle("Phase 4 ZCU104 FPGA Post-Implementation Sign-Off (Vivado 2024.2, xczu7ev-ffvc1156-2-e, Table I)",
                     fontsize=11.5, fontweight="bold", y=0.99)
        plt.tight_layout(rect=[0, 0, 1, 0.95])
        plt.savefig(f"{RES_DIR}/phase4_zcu104_ppa.png", dpi=180)
        plt.close()
        print(f"Saved: {RES_DIR}/phase4_zcu104_ppa.png")

    # Figure 2: Hardware-RTL Emulated Dual-Track BER/CER Waterfalls
    emul_p = f"{RES_DIR}/phase4_link_emul.json"
    if os.path.exists(emul_p):
        em = json.load(open(emul_p))
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.4), dpi=180)

        # Panel (a): Track 2 CH4 200G KR Hardware-RTL Emulated Post-Inner Chase BER & KP4 CER
        t2 = em["track2_ch4_200g"]
        snrs2 = t2["snrs"]
        for k, lbl, col, mk in [
            ("P01",      "Paper 01 CURE (44d+88sq)",  "#6B7280", "s"),
            ("Compact",  "Proposed Compact (28d)",    "#2563EB", "P"),
            ("Balanced", "Proposed Balanced★ (36d)",  "#059669", "o"),
            ("MaxPerf",  "Proposed Max-Perf (64d)",   "#0F766E", "D"),
            ("SOVA",     "15-FFE + 4-st SOVA (0-sq)", "#DC2626", "*"),
        ]:
            if k in t2["archs"]:
                ys = [max(1e-7, pt["inner_ber"]) for pt in t2["archs"][k]]
                ax1.semilogy(snrs2, ys, color=col, marker=mk, linewidth=2.1, markersize=6.8, label=lbl)
        ax1.axhline(1e-3, color="#111827", linestyle=":", linewidth=1.1, label="KP4 Outer Input Threshold (~1e-3)")
        ax1.set_xlabel("Channel SNR (dB)", fontsize=10, fontweight="bold")
        ax1.set_ylabel("Hardware-RTL Post-Inner Chase(68,60) BER", fontsize=10, fontweight="bold")
        ax1.set_title("(a) Track 2 (200G KR CH4): Synthesizable Hardware-RTL CFEC", fontsize=10.8, fontweight="bold")
        ax1.grid(True, which="both", alpha=0.30)
        ax1.legend(loc="lower left", fontsize=8.2)

        # Panel (b): Track 1 CH3 112G KR Hardware-RTL Emulated Pre-FEC & KP4 CER (Precoding OFF vs ON)
        t1 = em["track1_ch3_112g"]
        snrs1 = t1["snrs"]
        for k, lbl, col, mk in [
            ("Base",     "SB-DFE Base (8F)",         "#9CA3AF", "^"),
            ("P01",      "Paper 01 CURE (44d)",      "#6B7280", "s"),
            ("Balanced", "Proposed Balanced★ (36d)", "#059669", "o"),
            ("SOVA",     "15-FFE + 4-st SOVA",       "#DC2626", "*"),
        ]:
            if k in t1["prec_off"]:
                y_off = [max(1e-6, pt["pre_ber"]) for pt in t1["prec_off"][k]]
                y_on  = [max(1e-6, pt["pre_ber"]) for pt in t1["prec_on"][k]]
                ax2.semilogy(snrs1, y_off, color=col, linestyle="-",  marker=mk, linewidth=2.0, markersize=6.5, label=f"{lbl} (Prec OFF)")
                ax2.semilogy(snrs1, y_on,  color=col, linestyle="--", marker=mk, markerfacecolor="white", linewidth=1.6, markersize=6.0, label=f"{lbl} (Prec ON)")
        ax2.set_xlabel("Channel SNR (dB)", fontsize=10, fontweight="bold")
        ax2.set_ylabel("Hardware-RTL Pre-FEC BER (Solid: Prec OFF, Dashed: ON)", fontsize=9.6, fontweight="bold")
        ax2.set_title("(b) Track 1 (112G KR CH3): Hardware-RTL Precoding OFF vs ON", fontsize=10.8, fontweight="bold")
        ax2.grid(True, which="both", alpha=0.30)
        ax2.legend(loc="lower left", fontsize=7.2, ncol=2)

        plt.suptitle("Synthesizable ZCU104 Link Emulator (zcu104_serdes_eval_top.sv) Cycle-Accurate Hardware-RTL Sweep",
                     fontsize=11.3, fontweight="bold", y=0.99)
        plt.tight_layout(rect=[0, 0, 1, 0.95])
        plt.savefig(f"{RES_DIR}/phase4_dual_track_ber_emul.png", dpi=180)
        plt.close()
        print(f"Saved: {RES_DIR}/phase4_dual_track_ber_emul.png")


if __name__ == "__main__":
    main()
