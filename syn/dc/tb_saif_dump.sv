`timescale 1ps / 1ps
// =============================================================================
// Universal 28 nm RTL / Gate-Level VCD & SAIF Switching-Activity Testbench
//   - Direct `tb_top/dut` hierarchy (NO named `generate` wrapper!) guaranteed
//     to match `read_saif -instance tb_top/dut` in `synth_dc_28nm.tcl` 100%!
//   - 100% Continuous Full-Rate Streaming (`valid_in = 1'b1` on every cycle,
//     ZERO artificial bubbles!) representing real 56G/112G PAM-4 SerDes RX!
//   - Select architecture via `+define+ARCH_BASE | ARCH_P01 | ARCH_SOVA | ARCH_PROP`
// =============================================================================
module tb_top #(
    parameter int W     = 32,
    parameter int N_FFE = 8,
    parameter int H_LEN = 16,
    parameter int G     = 2,
    parameter int M_G   = 3,
    parameter int K_WIN = 7,
    parameter bit USE_STAGE3_ICG = 1'b1,
    parameter bit HARD_ONLY      = 1'b1
);
    localparam int CLK_HALF_PS = 571; // ~875.6 MHz (1142 ps period)

    logic                clk;
    logic                rst_n;
    logic                valid_in;
    logic [W*7-1:0]      x_adc_in;
    logic [N_FFE*10-1:0] w_ffe_in;
    logic [27:0]         b_near_in;
    logic [19:0]         b_far_in;
    logic [6:0]          alpha_sova_in;
    logic [3:0]          alpha_th_in;

    logic                valid_out;
    logic [W*2-1:0]      sym_out;
    logic [W*5-1:0]      llr_out;
    logic [W-1:0]        sign_out;

    initial clk = 1'b0;
    always #(CLK_HALF_PS) clk = ~clk;

    // Direct top-level instantiation `tb_top.dut` (strictly `tb_top/dut` in VCD & SAIF!)
`ifdef ARCH_BASE
    localparam int DEFAULT_ATH = 15;
    sb_dfe_base #(.W(W), .N_FFE(N_FFE), .H_LEN(H_LEN), .HARD_ONLY(HARD_ONLY)) dut (
        .clk(clk), .rst_n(rst_n), .valid_in(valid_in), .x_adc_in(x_adc_in),
        .w_ffe_in(w_ffe_in), .b_near_in(b_near_in), .b_far_in(b_far_in),
        .alpha_sova_in(alpha_sova_in), .alpha_th_in(alpha_th_in),
        .valid_out(valid_out), .sym_out(sym_out), .llr_out(llr_out), .sign_out(sign_out)
    );
`elsif ARCH_P01
    localparam int DEFAULT_ATH = 8;
    sb_dfe_cure_ref #(.W(W), .N_FFE(N_FFE), .H_LEN(H_LEN), .K_WIN(K_WIN), .HARD_ONLY(HARD_ONLY)) dut (
        .clk(clk), .rst_n(rst_n), .valid_in(valid_in), .x_adc_in(x_adc_in),
        .w_ffe_in(w_ffe_in), .b_near_in(b_near_in), .b_far_in(b_far_in),
        .alpha_sova_in(alpha_sova_in), .alpha_th_in(alpha_th_in),
        .valid_out(valid_out), .sym_out(sym_out), .llr_out(llr_out), .sign_out(sign_out)
    );
`elsif ARCH_SOVA
    localparam int DEFAULT_ATH = 15;
    mlsd_sova_ref #(.W(W), .N_FFE(N_FFE), .H_PRE(8), .H_POST(8)) dut (
        .clk(clk), .rst_n(rst_n), .valid_in(valid_in), .x_adc_in(x_adc_in),
        .w_ffe_in(w_ffe_in), .b_near_in(b_near_in), .b_far_in(b_far_in),
        .alpha_sova_in(alpha_sova_in), .alpha_th_in(alpha_th_in),
        .valid_out(valid_out), .sym_out(sym_out), .llr_out(llr_out), .sign_out(sign_out)
    );
`else
    localparam int DEFAULT_ATH = 15;
    sb_dfe_soft_proposed #(
        .W(W), .N_FFE(N_FFE), .H_LEN(H_LEN), .G(G), .M_G(M_G), .K_WIN(K_WIN),
        .USE_STAGE3_ICG(USE_STAGE3_ICG)
    ) dut (
        .clk(clk), .rst_n(rst_n), .valid_in(valid_in), .x_adc_in(x_adc_in),
        .w_ffe_in(w_ffe_in), .b_near_in(b_near_in), .b_far_in(b_far_in),
        .alpha_sova_in(alpha_sova_in), .alpha_th_in(alpha_th_in),
        .valid_out(valid_out), .sym_out(sym_out), .llr_out(llr_out), .sign_out(sign_out)
    );
`endif

    localparam int N_BLOCKS = (W == 64) ? 1024 : 2048;
    logic [W*7-1:0] stim_mem [0:N_BLOCKS-1];
    string stim_file, vcd_file;

    initial begin
        if (!$value$plusargs("STIM=%s",  stim_file))     stim_file     = "stim/adc_w32_nom.hex";
        if (!$value$plusargs("VCD=%s",   vcd_file))      vcd_file      = "dump_nom.vcd";
        if (!$value$plusargs("WFFE=%h",  w_ffe_in))      w_ffe_in      = '0;
        if (!$value$plusargs("BN=%h",    b_near_in))     b_near_in     = 28'hdd9_fd2d;
        if (!$value$plusargs("BF=%h",    b_far_in))      b_far_in      = 20'h0_000f;
        if (!$value$plusargs("ASOVA=%d", alpha_sova_in)) alpha_sova_in = 7'd50;
        if (!$value$plusargs("ATH=%d",   alpha_th_in))   alpha_th_in   = DEFAULT_ATH[3:0];

        $readmemh(stim_file, stim_mem);

        rst_n    = 1'b0;
        valid_in = 1'b0;
        x_adc_in = '0;
        repeat (10) @(posedge clk);
        @(negedge clk) rst_n = 1'b1;

        // Warm-up 64 continuous blocks to fill pipeline state before VCD/SAIF window
        for (int i = 0; i < 64; i++) begin
            @(negedge clk);
            valid_in = 1'b1;
            x_adc_in = stim_mem[i];
        end

        $dumpfile(vcd_file);
        $dumpvars(0, tb_top.dut);

        // Stream 100% continuous full-rate blocks (`valid_in = 1'b1` every single cycle!)
        for (int b = 64; b < N_BLOCKS; b++) begin
            @(negedge clk);
            valid_in = 1'b1;
            x_adc_in = stim_mem[b];
        end

        @(negedge clk);
        valid_in = 1'b0;
        $dumpoff;
        repeat (8) @(posedge clk);
        $finish;
    end
endmodule
