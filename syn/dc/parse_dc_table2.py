"""
Parse Synopsys Design Compiler 28 nm reports (`reports_28nm/*.txt`) into:
  1. `reports_28nm/table2_28nm_signoff.json`
  2. `reports_28nm/table2_28nm_signoff.md` (Markdown + ready-to-paste IEEE LaTeX rows!)
  3. `reports_28nm/asic_macros_filled.tex` (Drop-in replacement for `paper/asic_macros.tex`!)
Supports automatic power unit scaling (`W`, `mW`, `uW`, `nW`, `pW`), non-zero capture-edge
clock period extraction, NAND2 1-GE reference parsing, and `u_ffe` vs `Core` area split.
"""
import glob
import json
import os
import re

RPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports_28nm")

UNIT_TO_MW = {
    "W":  1.0e3,
    "mW": 1.0,
    "uW": 1.0e-3,
    "nW": 1.0e-6,
    "pW": 1.0e-9,
}


def grab_float(txt: str, pat: str) -> float:
    m = re.search(pat, txt, re.MULTILINE)
    return float(m.group(1)) if m else 0.0


def parse_capture_clk_period(ttxt: str, default_ns: float) -> float:
    """Extract non-zero capture-edge `clock clk (rise edge)` period (preserve exact 875 MHz when DC prints 2-dec 1.14)."""
    vals = [float(v) for v in re.findall(r"clock clk \(rise edge\)\s+([0-9.]+)", ttxt) if float(v) > 1e-6]
    if not vals:
        return default_ns
    p = max(vals)
    return default_ns if abs(p - default_ns) < 0.01 else p


def parse_nand2_area(lib_txt: str) -> float:
    """Extract smallest positive 2-input NAND cell area from `*_lib_info.txt`."""
    vals = [float(v) for v in re.findall(r"LIB_CELL\s+\S+\s+AREA\s*=\s*([0-9.]+)", lib_txt) if float(v) > 0.0]
    return min(vals) if vals else 0.0


def parse_ffe_area(area_txt: str) -> float:
    """Extract `u_ffe` absolute cell area from DC `report_area -hierarchy`."""
    for line in area_txt.splitlines():
        toks = line.split()
        if len(toks) >= 2 and (toks[0] == "u_ffe" or toks[0].endswith("/u_ffe")):
            for t in toks[1:]:
                try:
                    return float(t)
                except ValueError:
                    continue
    return 0.0


def parse_dc_total_power_mw(pwr_txt: str) -> float:
    """Parse DC `report_power` Total row or `Total Power = ...` across W/mW/uW/nW/pW."""
    if not pwr_txt:
        return 0.0
    m_row = re.search(
        r"^\s*Total\s+[0-9.eE+\-]+(?:\s+\w+)?\s+[0-9.eE+\-]+(?:\s+\w+)?\s+[0-9.eE+\-]+(?:\s+\w+)?\s+([0-9.eE+\-]+)\s*(W|mW|uW|nW|pW)\b",
        pwr_txt, re.MULTILINE
    )
    if m_row:
        return float(m_row.group(1)) * UNIT_TO_MW[m_row.group(2)]
    m_tot = re.search(r"Total\s+Power\s*=\s*([0-9.eE+\-]+)\s*(W|mW|uW|nW|pW)\b", pwr_txt)
    if m_tot:
        return float(m_tot.group(1)) * UNIT_TO_MW[m_tot.group(2)]
    m_dyn = re.search(r"Total\s+Dynamic\s+Power\s*=\s*([0-9.eE+\-]+)\s*(W|mW|uW|nW|pW)\b", pwr_txt)
    m_lk  = re.search(r"Cell\s+Leakage\s+Power\s*=\s*([0-9.eE+\-]+)\s*(W|mW|uW|nW|pW)\b", pwr_txt)
    if m_dyn or m_lk:
        p = 0.0
        if m_dyn:
            p += float(m_dyn.group(1)) * UNIT_TO_MW[m_dyn.group(2)]
        if m_lk:
            p += float(m_lk.group(1)) * UNIT_TO_MW[m_lk.group(2)]
        return p
    return 0.0


def main():
    os.makedirs(RPT_DIR, exist_ok=True)
    env_clk_ns = float(os.environ.get("CLK_NS", "1.1428"))
    ORDER = [
        "sb_dfe_base_8f", "cure_p01_8f", "prop_compact_8f", "prop_bal_8f",
        "prop_maxperf_8f", "mlsd_sova_15f", "sb_dfe_base_6f", "cure_p01_6f",
        "prop_bal_6f", "prop_bal_w64_8f",
    ]
    found_map = {os.path.basename(p).replace("_area.txt", ""): p
                 for p in glob.glob(os.path.join(RPT_DIR, "*_area.txt"))}
    ordered_tags = [t for t in ORDER if t in found_map] + sorted(t for t in found_map if t not in ORDER)

    nand2_um2 = 0.0
    for lf in glob.glob(os.path.join(RPT_DIR, "*_lib_info.txt")):
        nand2_um2 = parse_nand2_area(open(lf, errors="ignore").read())
        if nand2_um2 > 0:
            break

    rows = []
    by_tag = {}
    for tag in ordered_tags:
        area_f = found_map[tag]
        atxt = open(area_f, errors="ignore").read()
        tf = area_f.replace("_area.txt", "_timing.txt")
        ttxt = open(tf, errors="ignore").read() if os.path.exists(tf) else ""
        pf_n = area_f.replace("_area.txt", "_power_nom.txt")
        pf_v = area_f.replace("_area.txt", "_power_vectorless.txt")
        pf_s = area_f.replace("_area.txt", "_power_stress15pct.txt")
        ptxt_n = open(pf_n, errors="ignore").read() if os.path.exists(pf_n) else (
            open(pf_v, errors="ignore").read() if os.path.exists(pf_v) else ""
        )
        ptxt_s = open(pf_s, errors="ignore").read() if os.path.exists(pf_s) else ""

        tot_area  = grab_float(atxt, r"Total cell area:\s+([0-9.]+)")
        comb_area = grab_float(atxt, r"Combinational area:\s+([0-9.]+)")
        seq_area  = grab_float(atxt, r"Noncombinational area:\s+([0-9.]+)")
        ffe_area  = parse_ffe_area(atxt)
        core_area = max(0.0, tot_area - ffe_area)
        slack     = grab_float(ttxt, r"slack \((?:MET|VIOLATED)\)\s+([\-0-9.]+)")
        clk_per   = parse_capture_clk_period(ttxt, env_clk_ns)
        tmin_ns   = max(0.05, clk_per - slack)
        fmax_mhz  = 1000.0 / tmin_ns

        pwr_nom_mw = parse_dc_total_power_mw(ptxt_n)
        pwr_str_mw = parse_dc_total_power_mw(ptxt_s)
        gbps   = 112.0 if "w64" in tag else 56.0
        rate_scale = (1000.0 / clk_per) / (1000.0 / 1.142857142857) if abs(clk_per - 1.1428) > 0.01 else 1.0
        eff_gbps = gbps * rate_scale
        pj_nom = (pwr_nom_mw / eff_gbps) if pwr_nom_mw > 0 else 0.0
        pj_str = (pwr_str_mw / eff_gbps) if pwr_str_mw > 0 else 0.0
        kge    = (tot_area / nand2_um2 / 1e3) if nand2_um2 > 0 else 0.0

        rec = {
            "tag": tag,
            "area_tot_um2": round(tot_area, 1),
            "area_mm2": round(tot_area / 1e6, 6),
            "area_ffe_um2": round(ffe_area, 1),
            "area_core_um2": round(core_area, 1),
            "kge_28nm": round(kge, 2),
            "nand2_ref_um2": round(nand2_um2, 4),
            "comb_um2": round(comb_area, 1),
            "seq_um2": round(seq_area, 1),
            "clk_period_ns": round(clk_per, 4),
            "slack_ns": round(slack, 4),
            "tmin_ns": round(tmin_ns, 4),
            "fmax_mhz": round(fmax_mhz, 1),
            "throughput_gbps": round(eff_gbps, 2),
            "pwr_nom_mw": round(pwr_nom_mw, 3),
            "pwr_stress15_mw": round(pwr_str_mw, 3),
            "pj_per_bit_nom": round(pj_nom, 3),
            "pj_per_bit_stress15": round(pj_str, 3),
        }
        rows.append(rec)
        by_tag[tag] = rec

    out_json = os.path.join(RPT_DIR, "table2_28nm_signoff.json")
    with open(out_json, "w") as f:
        json.dump(rows, f, indent=2)

    md = [
        "# 28 nm Synopsys Design Compiler + Dual-SAIF Sign-Off Summary (IEEE TCAS-II Table II)",
        f"- Reference 2-input NAND area: `{nand2_um2:.4f} um^2`" if nand2_um2 > 0 else "- Reference 2-input NAND area: `(see *_lib_info.txt)`",
        "",
        "| Config | Area (mm^2) | Tot Area (um^2) | Core Area (um^2) | 28nm kGE | Slack (ns) | Fmax (MHz) | Nom / Stress Power (mW) | Energy Nom / Stress (pJ/b) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        md.append(
            f"| `{r['tag']}` | {r['area_mm2']:.3f} | {r['area_tot_um2']:,.1f} | {r['area_core_um2']:,.1f} | "
            f"{r['kge_28nm']:.1f}k | {r['slack_ns']:+.4f} | {r['fmax_mhz']:.1f} | "
            f"{r['pwr_nom_mw']:.1f} / {r['pwr_stress15_mw']:.1f} | "
            f"{r['pj_per_bit_nom']:.2f} / {r['pj_per_bit_stress15']:.2f} |"
        )

    out_md = os.path.join(RPT_DIR, "table2_28nm_signoff.md")
    with open(out_md, "w") as f:
        f.write("\n".join(md) + "\n")

    # Emit ready-to-copy `asic_macros_filled.tex` for `paper/asic_macros.tex`!
    def fmt_area(t):
        return f"${by_tag[t]['area_mm2']:.3f}$" if t in by_tag and by_tag[t]["area_tot_um2"] > 0 else r"\tbdSlot{TBD}"

    def fmt_pwr(t):
        if t in by_tag and by_tag[t]["pwr_nom_mw"] > 0:
            r = by_tag[t]
            return f"${r['pwr_nom_mw']:.1f}$ / ${r['pwr_stress15_mw']:.1f}$" if r["pwr_stress15_mw"] > 0 else f"${r['pwr_nom_mw']:.1f}$"
        return r"\tbdSlot{TBD}"

    def fmt_eff(t):
        return f"${by_tag[t]['pj_per_bit_nom']:.2f}$" if t in by_tag and by_tag[t]["pj_per_bit_nom"] > 0 else r"\tbdSlot{TBD}"

    bal = by_tag.get("prop_bal_8f")
    macros = [
        "% Auto-generated from 28-nm Synopsys DC + Dual-SAIF reports (`parse_dc_table2.py`)",
        r"\newcommand{\tbdSlot}[1]{\textbf{\texttt{[#1]}}}",
        r"\newcommand{\AsicNodeName}{28-nm CMOS}",
        r"\newcommand{\AsicTargetFreq}{875~MHz}",
        f"\\newcommand{{\\AsicAreaBalSummary}}{{{bal['area_mm2']:.3f}~\\text{{mm}}^2}}" if bal else r"\newcommand{\AsicAreaBalSummary}{\tbdSlot{28nm-TBD}}",
        f"\\newcommand{{\\AsicPwrNomBalSummary}}{{{bal['pwr_nom_mw']:.1f}~\\text{{mW}}}}" if bal else r"\newcommand{\AsicPwrNomBalSummary}{\tbdSlot{28nm-TBD}}",
        f"\\newcommand{{\\AsicEffNomBalSummary}}{{{bal['pj_per_bit_nom']:.2f}~\\text{{pJ/b}}}}" if bal else r"\newcommand{\AsicEffNomBalSummary}{\tbdSlot{28nm-TBD}}",
        f"\\newcommand{{\\AsicAreaBase}}{{{fmt_area('sb_dfe_base_6f')}}}",
        f"\\newcommand{{\\AsicAreaCureEight}}{{{fmt_area('cure_p01_6f')}}}",
        f"\\newcommand{{\\AsicAreaSova}}{{{fmt_area('mlsd_sova_15f')}}}",
        f"\\newcommand{{\\AsicAreaCompact}}{{{fmt_area('prop_compact_8f')}}}",
        f"\\newcommand{{\\AsicAreaBal}}{{{fmt_area('prop_bal_8f')}}}",
        f"\\newcommand{{\\AsicAreaBalSix}}{{{fmt_area('prop_bal_6f')}}}",
        f"\\newcommand{{\\AsicAreaBalWide}}{{{fmt_area('prop_bal_w64_8f')}}}",
        f"\\newcommand{{\\AsicPwrBase}}{{{fmt_pwr('sb_dfe_base_6f')}}}",
        f"\\newcommand{{\\AsicPwrCureEight}}{{{fmt_pwr('cure_p01_6f')}}}",
        f"\\newcommand{{\\AsicPwrSova}}{{{fmt_pwr('mlsd_sova_15f')}}}",
        f"\\newcommand{{\\AsicPwrCompact}}{{{fmt_pwr('prop_compact_8f')}}}",
        f"\\newcommand{{\\AsicPwrBal}}{{{fmt_pwr('prop_bal_8f')}}}",
        f"\\newcommand{{\\AsicPwrBalSix}}{{{fmt_pwr('prop_bal_6f')}}}",
        f"\\newcommand{{\\AsicPwrBalWide}}{{{fmt_pwr('prop_bal_w64_8f')}}}",
        f"\\newcommand{{\\AsicEffBase}}{{{fmt_eff('sb_dfe_base_6f')}}}",
        f"\\newcommand{{\\AsicEffCureEight}}{{{fmt_eff('cure_p01_6f')}}}",
        f"\\newcommand{{\\AsicEffSova}}{{{fmt_eff('mlsd_sova_15f')}}}",
        f"\\newcommand{{\\AsicEffCompact}}{{{fmt_eff('prop_compact_8f')}}}",
        f"\\newcommand{{\\AsicEffBal}}{{{fmt_eff('prop_bal_8f')}}}",
        f"\\newcommand{{\\AsicEffBalSix}}{{{fmt_eff('prop_bal_6f')}}}",
        f"\\newcommand{{\\AsicEffBalWide}}{{{fmt_eff('prop_bal_w64_8f')}}}",
    ]
    out_tex = os.path.join(RPT_DIR, "asic_macros_filled.tex")
    with open(out_tex, "w") as f:
        f.write("\n".join(macros) + "\n")

    print(f"Wrote {len(rows)} 28nm DC sign-off entries to {out_json}, {out_md}, and {out_tex}")


if __name__ == "__main__":
    main()
