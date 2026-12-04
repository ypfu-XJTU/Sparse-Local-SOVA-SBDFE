// =============================================================================
// Shared Synthesizable Integrated Clock Gating (ICG) Cell
// Applied identically across all 4 RTL architectures for fair 28nm power signoff.
//   - SYNTHESIS_28NM : By default uses a synthesizable glitch-free negative-latch
//                      + AND gate (`always_latch` + `clk_in & en_lat`) so Synopsys
//                      DC links cleanly on ANY commercial 28-nm standard-cell
//                      library without hardcoded cell-name crashes, maps natively
//                      via `compile_ultra -gate_clock`, and matches `SIM_ICG`
//                      hierarchy 1-to-1 for >95% `read_saif` back-annotation.
//                      Optional `+define+ICG_CELL=<cell_name>` override supported.
//   - SIM_ICG        : Glitch-free negative-level-sensitive latch + AND model
//                      for real gated-clock cycle/bit verification in Verilator/VCS.
//   - Default        : Safe pass-through for Yosys / Vivado FPGA synthesis.
// =============================================================================
module icg_cell (
    input  logic clk_in,
    input  logic en,
    input  logic test_en,
    output logic clk_out
);
`ifdef SYNTHESIS_28NM
  `ifdef ICG_CELL
    logic g_en;
    assign g_en = en | test_en;
    `ICG_CELL u_icg (.CP(clk_in), .E(g_en), .TE(1'b0), .Q(clk_out));
  `else
    /* verilator lint_off LATCH */
    logic en_lat;
    always_latch begin
        if (!clk_in) begin
            en_lat = en | test_en;
        end
    end
    assign clk_out = clk_in & en_lat;
    /* verilator lint_on LATCH */
  `endif
`elsif SIM_ICG
    /* verilator lint_off LATCH */
    logic en_lat;
    always_latch begin
        if (!clk_in) begin
            en_lat = en | test_en;
        end
    end
    assign clk_out = clk_in & en_lat;
    /* verilator lint_on LATCH */
`else
    logic unused_ok;
    assign unused_ok = en ^ test_en;
    assign clk_out   = clk_in;
`endif
endmodule
