$ErrorActionPreference = "Continue"
$Vivado   = if ($env:VIVADO_BIN) { $env:VIVADO_BIN } else { "vivado.bat" }
$RootWin  = (Resolve-Path "$PSScriptRoot\..\..").Path
$Root     = $RootWin -replace '\\', '/'
$RptDir   = "$RootWin\fpga\reports_cores"
$WorkBase = "$RootWin\fpga\work_seq"

New-Item -ItemType Directory -Force -Path $RptDir | Out-Null
New-Item -ItemType Directory -Force -Path $WorkBase | Out-Null

$JobsList = @(
    @{ Tag="sb_dfe_base_8f";  Top="sb_dfe_base";          Sv="sb_dfe_base.sv";          Gen="-generic W=32 -generic N_FFE=8 -generic H_LEN=16 -generic HARD_ONLY=1" },
    @{ Tag="cure_p01_8f";     Top="sb_dfe_cure_ref";      Sv="sb_dfe_cure_ref.sv";      Gen="-generic W=32 -generic N_FFE=8 -generic H_LEN=16 -generic K_WIN=7 -generic HARD_ONLY=1" },
    @{ Tag="prop_compact_8f"; Top="sb_dfe_soft_proposed"; Sv="sb_dfe_soft_proposed.sv"; Gen="-generic W=32 -generic N_FFE=8 -generic H_LEN=16 -generic G=2 -generic M_G=2 -generic K_WIN=8" },
    @{ Tag="prop_bal_8f";     Top="sb_dfe_soft_proposed"; Sv="sb_dfe_soft_proposed.sv"; Gen="-generic W=32 -generic N_FFE=8 -generic H_LEN=16 -generic G=2 -generic M_G=3 -generic K_WIN=7" },
    @{ Tag="prop_maxperf_8f"; Top="sb_dfe_soft_proposed"; Sv="sb_dfe_soft_proposed.sv"; Gen="-generic W=32 -generic N_FFE=8 -generic H_LEN=16 -generic G=2 -generic M_G=4 -generic K_WIN=9" },
    @{ Tag="mlsd_sova_15f";   Top="mlsd_sova_ref";        Sv="mlsd_sova_ref.sv";        Gen="-generic W=32 -generic N_FFE=15 -generic H_PRE=8 -generic H_POST=8" },
    @{ Tag="sb_dfe_base_6f";  Top="sb_dfe_base";          Sv="sb_dfe_base.sv";          Gen="-generic W=32 -generic N_FFE=6 -generic H_LEN=16 -generic HARD_ONLY=1" },
    @{ Tag="cure_p01_6f";     Top="sb_dfe_cure_ref";      Sv="sb_dfe_cure_ref.sv";      Gen="-generic W=32 -generic N_FFE=6 -generic H_LEN=16 -generic K_WIN=7 -generic HARD_ONLY=1" },
    @{ Tag="prop_bal_6f";     Top="sb_dfe_soft_proposed"; Sv="sb_dfe_soft_proposed.sv"; Gen="-generic W=32 -generic N_FFE=6 -generic H_LEN=16 -generic G=2 -generic M_G=3 -generic K_WIN=7" },
    @{ Tag="prop_bal_w64_8f"; Top="sb_dfe_soft_proposed"; Sv="sb_dfe_soft_proposed.sv"; Gen="-generic W=64 -generic N_FFE=8 -generic H_LEN=16 -generic G=4 -generic M_G=3 -generic K_WIN=7" }
)

$ClkNs = "6.250"

foreach ($item in $JobsList) {
    $Tag  = $item.Tag
    $Top  = $item.Top
    $Sv   = $item.Sv
    $Gen  = $item.Gen
    $WDir = "$WorkBase\$Tag"
    New-Item -ItemType Directory -Force -Path $WDir | Out-Null

    $JobTcl = "$WDir\job_${Tag}.tcl"
    $TclContent = @"
set_param general.maxThreads 8
set RTL_DIR "$Root/rtl"
set RPT_DIR "$Root/fpga/reports_cores"

proc extract_num {txt pattern} {
    if {[regexp `$pattern `$txt -> val]} { return [string trim `$val] }
    return "0"
}

create_project -in_memory -part xczu7ev-ffvc1156-2-e
read_verilog -sv [list "`$RTL_DIR/icg_cell.sv" "`$RTL_DIR/dfe_tap_precomp.sv" "`$RTL_DIR/ffe_bank.sv" "`$RTL_DIR/pwl_quad_bm.sv" "`$RTL_DIR/decisor_9tap.sv" "`$RTL_DIR/arbiter_min_margin.sv" "`$RTL_DIR/$Sv"]

synth_design -top $Top -part xczu7ev-ffvc1156-2-e -mode out_of_context -flatten_hierarchy rebuilt $Gen

create_clock -period $ClkNs -name clk [get_ports clk]
set bufg_site [lindex [get_sites BUFGCE*] 0]
set_property HD.CLK_SRC `$bufg_site [get_ports clk]
set_false_path -from [get_ports -quiet [list rst_n valid_in x_adc_in* w_ffe_in* b_near_in* b_far_in* alpha_sova_in* alpha_th_in*]]
set_false_path -to   [get_ports -quiet [list valid_out sym_out* llr_out* sign_out*]]

opt_design
place_design
route_design

set u_txt [report_utilization -return_string]
set fp [open "`$RPT_DIR/${Tag}_util.rpt" "w"]; puts `$fp `$u_txt; close `$fp
report_utilization -hierarchical -hierarchical_depth 2 -file "`$RPT_DIR/${Tag}_util_hier.rpt"
report_timing_summary -delay_type min_max -max_paths 5 -file "`$RPT_DIR/${Tag}_timing.rpt"
report_timing -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 5 -file "`$RPT_DIR/${Tag}_reg2reg.rpt"
report_design_analysis -congestion -timing -complexity -max_paths 3 -file "`$RPT_DIR/${Tag}_design_analysis.rpt"

set p_txt [report_power -return_string]
set fp2 [open "`$RPT_DIR/${Tag}_power.rpt" "w"]; puts `$fp2 `$p_txt; close `$fp2

set r2r_paths [get_timing_paths -from [all_registers -clock_pins] -to [all_registers -data_pins] -max_paths 1 -quiet]
set wns [expr {[llength `$r2r_paths] > 0 ? [get_property SLACK `$r2r_paths] : 0.0}]
set tmin [expr {$ClkNs - `$wns}]
if {`$tmin < 0.2} { set tmin 0.2 }
set fmax [expr {1000.0 / `$tmin}]

set luts   [extract_num `$u_txt {\|\s*CLB LUTs\s*\|\s*([0-9]+)\s*\|}]
set regs   [extract_num `$u_txt {\|\s*CLB Registers\s*\|\s*([0-9]+)\s*\|}]
set carry8 [extract_num `$u_txt {\|\s*CARRY8\s*\|\s*([0-9]+)\s*\|}]
set f7mux  [extract_num `$u_txt {\|\s*F7 Muxes\s*\|\s*([0-9]+)\s*\|}]
set f8mux  [extract_num `$u_txt {\|\s*F8 Muxes\s*\|\s*([0-9]+)\s*\|}]
set dsps   [extract_num `$u_txt {\|\s*DSPs\s*\|\s*([0-9]+)\s*\|}]
set bram   [extract_num `$u_txt {\|\s*Block RAM Tile\s*\|\s*([0-9.]+)\s*\|}]
set tpwr   [extract_num `$p_txt {\|\s*Total On-Chip Power \(W\)\s*\|\s*([0-9.]+)\s*\|}]
set dpwr   [extract_num `$p_txt {\|\s*Dynamic \(W\)\s*\|\s*([0-9.]+)\s*\|}]

set row_fp [open "`$RPT_DIR/${Tag}_row.csv" "w"]
puts `$row_fp [format "%s,%s,%.4f,%.4f,%.4f,%.2f,%s,%s,%s,%s,%s,%s,%s,%s,%s" "$Tag" "$Top" $ClkNs `$wns `$tmin `$fmax `$luts `$regs `$carry8 `$f7mux `$f8mux `$dsps `$bram `$tpwr `$dpwr]
close `$row_fp
exit
"@
    Set-Content -Path $JobTcl -Value $TclContent -Encoding ASCII

    Write-Host "[VIVADO SEQ] Running $Tag ..."
    Push-Location $WDir
    & $Vivado -mode batch -nojournal -nolog -source $JobTcl > "$RptDir\${Tag}_vivado.log" 2>&1
    Pop-Location

    if (Test-Path "$RptDir\${Tag}_row.csv") {
        Write-Host "  [DONE] $(Get-Content "$RptDir\${Tag}_row.csv")"
    } else {
        Write-Host "  [FAIL] $Tag — tail of log:"
        Get-Content "$RptDir\${Tag}_vivado.log" -Tail 15
    }
}

$CsvLines = @("tag,top,clk_target_ns,reg2reg_wns_ns,routed_tmin_ns,routed_fmax_mhz,clb_luts,clb_regs,carry8,f7_muxes,f8_muxes,dsps,bram,tot_pwr_w,dyn_pwr_w")
foreach ($item in $JobsList) {
    $RowFile = "$RptDir\$($item.Tag)_row.csv"
    if (Test-Path $RowFile) {
        $CsvLines += (Get-Content $RowFile)
    }
}
$CsvLines | Set-Content -Path "$RptDir\summary_cores_zcu104.csv" -Encoding ASCII
Write-Host "=== ASSEMBLED summary_cores_zcu104.csv ($($CsvLines.Count - 1) / $($JobsList.Count) cores) ==="

# Run Full ZCU104 Dual-Track System P&R (with pipelined 4-sym/cyc Chase!) in its own isolated directory
$SysWDir = "$WorkBase\full_sys"
New-Item -ItemType Directory -Force -Path $SysWDir | Out-Null
Write-Host "[VIVADO SEQ] Running Full ZCU104 Dual-Track System P&R ..."
Push-Location $SysWDir
& $Vivado -mode batch -nojournal -nolog -source "$RootWin\fpga\scripts\build_zcu104_system.tcl" > "$RootWin\results\phase4_vivado_system.log" 2>&1
Pop-Location
Get-Content "$RootWin\results\phase4_vivado_system.log" -Tail 10
Write-Host "=== ALL SEQUENTIAL ISOLATED ZCU104 RUNS COMPLETE! ==="
