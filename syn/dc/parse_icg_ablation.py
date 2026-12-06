#!/usr/bin/env python3
"""
Stdlib-only 28-nm Synopsys DC Stage-3 ICG Ablation & 3-Point SAIF Parser.
Uses Python standard library only (no third-party dependencies).
Parses `reports_28nm_icg_ablation/` into Markdown + JSON summary tables.
"""
import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RPT_DIR = os.path.join(BASE_DIR, "reports_28nm_icg_ablation")
NAND2_UM2 = 0.2940

TARGETS = [
    ("prop_bal_8f_icg1",     "Balanced* (8F, Stage-3 ICG=1)"),
    ("prop_bal_8f_icg0",     "Balanced* (8F, Stage-3 ICG=0)"),
    ("cure_p01_8f_cliff",    "CURE [7] (8F, HARD_ONLY=1)"),
    ("sb_dfe_base_8f_cliff", "SB-DFE Base [6] (8F, HARD_ONLY=1)"),
]

OPS = [
    ("nom",         "power_nom.txt",         "saif_nom_coverage.txt"),
    ("cliff39p3",   "power_cliff39p3.txt",   "saif_cliff_coverage.txt"),
    ("stress15pct", "power_stress15pct.txt", "saif_stress_coverage.txt"),
]


def parse_area(path):
    res = {"total_um2": None, "comb_um2": None, "seq_um2": None, "ffe_um2": None, "core_um2": None}
    if not os.path.exists(path):
        return res
    txt = open(path, "r", errors="ignore").read()
    m = re.search(r"Total cell area:\s+([\d.]+)", txt)
    if m:
        res["total_um2"] = float(m.group(1))
    m = re.search(r"Combinational area:\s+([\d.]+)", txt)
    if m:
        res["comb_um2"] = float(m.group(1))
    m = re.search(r"Noncombinational area:\s+([\d.]+)", txt)
    if m:
        res["seq_um2"] = float(m.group(1))
    m = re.search(r"^\s*u_ffe\s+([\d.]+)", txt, re.M)
    if m:
        res["ffe_um2"] = float(m.group(1))
    if res["total_um2"] is not None and res["ffe_um2"] is not None:
        res["core_um2"] = res["total_um2"] - res["ffe_um2"]
    return res


def parse_timing(path):
    res = {"wns_ns": None, "status": "MISSING"}
    if not os.path.exists(path):
        return res
    txt = open(path, "r", errors="ignore").read()
    m = re.search(r"slack\s+\((MET|VIOLATED)\)\s+([-\d.]+)", txt)
    if m:
        res["status"] = m.group(1)
        res["wns_ns"] = float(m.group(2))
    return res


def parse_power(path):
    res = {
        "total_mw": None,
        "dyn_mw": None,
        "leak_mw": None,
        "clk_int_mw": None,
        "clk_sw_mw": None,
        "clk_tot_mw": None,
        "reg_tot_mw": None,
        "comb_tot_mw": None,
    }
    if not os.path.exists(path):
        return res
    txt = open(path, "r", errors="ignore").read()
    m = re.search(r"Total Dynamic Power\s*=\s*([\d.eE+-]+)\s*(mW|uW|nW|W)", txt)
    if m:
        val, u = float(m.group(1)), m.group(2)
        scale = {"W": 1e3, "mW": 1.0, "uW": 1e-3, "nW": 1e-6}[u]
        res["dyn_mw"] = val * scale
    m = re.search(r"Cell Leakage Power\s*=\s*([\d.eE+-]+)\s*(mW|uW|nW|W)", txt)
    if m:
        val, u = float(m.group(1)), m.group(2)
        scale = {"W": 1e3, "mW": 1.0, "uW": 1e-3, "nW": 1e-6}[u]
        res["leak_mw"] = val * scale
    m = re.search(r"^Total\s+[\d.eE+-]+\s+\w+\s+[\d.eE+-]+\s+\w+\s+[\d.eE+-]+\s+\w+\s+([\d.eE+-]+)\s*(mW|uW|nW|W)", txt, re.M)
    if m:
        val, u = float(m.group(1)), m.group(2)
        scale = {"W": 1e3, "mW": 1.0, "uW": 1e-3, "nW": 1e-6}[u]
        res["total_mw"] = val * scale
    elif res["dyn_mw"] is not None and res["leak_mw"] is not None:
        res["total_mw"] = res["dyn_mw"] + res["leak_mw"]

    for grp, key_prefix in [("clock_network", "clk"), ("register", "reg"), ("combinational", "comb")]:
        mg = re.search(
            r"^" + grp + r"\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)",
            txt, re.M
        )
        if mg:
            if key_prefix == "clk":
                res["clk_int_mw"] = float(mg.group(1))
                res["clk_sw_mw"] = float(mg.group(2))
                res["clk_tot_mw"] = float(mg.group(4))
            else:
                res[key_prefix + "_tot_mw"] = float(mg.group(4))
    return res


def parse_saif_cov(path):
    if not os.path.exists(path):
        return None
    txt = open(path, "r", errors="ignore").read()
    m = re.search(r"Total\s+Nets\s+.*?\(\s*([\d.]+)%\s*\)", txt)
    if m:
        return float(m.group(1))
    m2 = re.search(r"Annotated\s+nets\s*:\s*\d+\s*\(\s*([\d.]+)%\s*\)", txt, re.I)
    if m2:
        return float(m2.group(1))
    return None


def fmt(v, nd=2):
    return "--" if v is None else f"{v:.{nd}f}"


def main():
    os.makedirs(RPT_DIR, exist_ok=True)
    summary = {"nand2_um2": NAND2_UM2, "configs": {}, "icg_ablation_delta": {}}

    for tag, label in TARGETS:
        area = parse_area(os.path.join(RPT_DIR, f"{tag}_area.txt"))
        tim = parse_timing(os.path.join(RPT_DIR, f"{tag}_timing.txt"))
        ops = {}
        for op_key, pf, cf in OPS:
            p = parse_power(os.path.join(RPT_DIR, f"{tag}_{pf}"))
            p["saif_net_cov_pct"] = parse_saif_cov(os.path.join(RPT_DIR, f"{tag}_{cf}"))
            p["eff_pjb_56g"] = None if p["total_mw"] is None else p["total_mw"] / 56.0
            ops[op_key] = p
        summary["configs"][tag] = {
            "label": label,
            "area": area,
            "area_mm2": None if area["total_um2"] is None else area["total_um2"] / 1e6,
            "area_kge": None if area["total_um2"] is None else area["total_um2"] / NAND2_UM2 / 1e3,
            "core_mm2": None if area["core_um2"] is None else area["core_um2"] / 1e6,
            "timing": tim,
            "power": ops,
        }

    c1 = summary["configs"]["prop_bal_8f_icg1"]
    c0 = summary["configs"]["prop_bal_8f_icg0"]
    for op_key, _, _ in OPS:
        p1 = c1["power"][op_key]
        p0 = c0["power"][op_key]
        if p1["total_mw"] is not None and p0["total_mw"] is not None:
            dtot = p1["total_mw"] - p0["total_mw"]
            dpct = 100.0 * dtot / p0["total_mw"]
            dclk = (p1["clk_int_mw"] - p0["clk_int_mw"]) if (p1["clk_int_mw"] is not None and p0["clk_int_mw"] is not None) else None
            dreg = (p1["reg_tot_mw"] - p0["reg_tot_mw"]) if (p1["reg_tot_mw"] is not None and p0["reg_tot_mw"] is not None) else None
            dcomb = (p1["comb_tot_mw"] - p0["comb_tot_mw"]) if (p1["comb_tot_mw"] is not None and p0["comb_tot_mw"] is not None) else None
            summary["icg_ablation_delta"][op_key] = {
                "icg0_mw": p0["total_mw"],
                "icg1_mw": p1["total_mw"],
                "delta_mw": dtot,
                "delta_pct": dpct,
                "delta_clk_int_mw": dclk,
                "delta_reg_tot_mw": dreg,
                "delta_comb_tot_mw": dcomb,
            }

    lines = []
    lines.append("# 28-nm Causal Stage-3 ICG Ablation & 3-Point SAIF Sign-Off Summary\n")
    lines.append("| Config | Area (mm^2) | kGE | Core (mm^2) | WNS (ns) | Nom 41.2dB (mW / pJ/b) | Cliff 39.3dB (mW / pJ/b) | Stress 37.0dB (mW / pJ/b) |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    for tag, label in TARGETS:
        c = summary["configs"][tag]
        pn, pc, ps = c["power"]["nom"], c["power"]["cliff39p3"], c["power"]["stress15pct"]
        lines.append(
            f"| {label} | {fmt(c['area_mm2'], 4)} | {fmt(c['area_kge'], 1)} | {fmt(c['core_mm2'], 4)} | "
            f"{fmt(c['timing']['wns_ns'], 3)} ({c['timing']['status']}) | "
            f"{fmt(pn['total_mw'], 2)} / {fmt(pn['eff_pjb_56g'], 2)} | "
            f"{fmt(pc['total_mw'], 2)} / {fmt(pc['eff_pjb_56g'], 2)} | "
            f"{fmt(ps['total_mw'], 2)} / {fmt(ps['eff_pjb_56g'], 2)} |"
        )

    lines.append("\n## Causal Iso-Stimulus Stage-3 ICG Savings (`Balanced* ICG=1` vs `Balanced* ICG=0`)\n")
    lines.append("| Operating Point | ICG=0 (mW) | ICG=1 (mW) | Total Delta (mW / %) | dClkInt (mW) | dRegTot (mW) | dCombTot (mW) |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for op_key, op_lbl in [("nom", "Nom 41.2 dB (+1.9 dB margin)"), ("cliff39p3", "True CH4 KP4 Cliff 39.3 dB"), ("stress15pct", "Stress 37.0 dB (15.8% act)")]:
        d = summary["icg_ablation_delta"].get(op_key)
        if d:
            lines.append(
                f"| {op_lbl} | {d['icg0_mw']:.2f} | {d['icg1_mw']:.2f} | "
                f"{d['delta_mw']:+.2f} mW ({d['delta_pct']:+.2f}%) | "
                f"{fmt(d['delta_clk_int_mw'], 2)} | {fmt(d['delta_reg_tot_mw'], 2)} | {fmt(d['delta_comb_tot_mw'], 2)} |"
            )

    with open(os.path.join(RPT_DIR, "icg_ablation_summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(RPT_DIR, "icg_ablation_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
