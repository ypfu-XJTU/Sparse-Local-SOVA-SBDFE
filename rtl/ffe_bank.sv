// =============================================================================
// Shared W-Way Parallel N_FFE-Tap Feed-Forward Equalizer (ffe_bank.sv)
// Bit-exact match to sim/fixed_point.py :: run_ffe_int
//   - Input  : W x 7-bit signed ADC samples (packed [W*7-1:0])
//   - Taps   : N_FFE x 10-bit signed Q1.9 coefficients (packed [N_FFE*10-1:0])
//   - Output : W x 9-bit signed Q4.5 samples (packed [W*9-1:0])
//   - Shift  : unbiased round-half-up (acc + 8) >>> 4, saturated to [-256, +255]
//   - Lean Industrial Pipelining (2 cycles):
//       Stage 1: Pair-summed partial products (halves pipeline FFs fairly across
//                6F/8F/15F architectures! Zero redundant data-path hold muxes!)
//       Stage 2: Balanced binary sum + round-half-up + 9-bit saturation
// =============================================================================
module ffe_bank #(
    parameter int W     = 32,
    parameter int N_FFE = 8
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    valid_in,
    input  logic [W*7-1:0]          x_adc_in,
    input  logic [N_FFE*10-1:0]     w_ffe_in,
    output logic                    valid_out,
    output logic [W*9-1:0]          y_ffe_out
);
    localparam int PAD    = N_FFE - 1;
    localparam int TOT    = W + PAD;
    localparam int N_PAIR = (N_FFE + 1) / 2;

    // Previous valid cycle tail [PAD samples] — ONLY true state register holds on valid_in!
    logic signed [6:0] prev_x [0:PAD-1];
    logic signed [6:0] x_ext  [0:TOT-1];
    logic signed [9:0] w_tap  [0:N_FFE-1];

    genvar gt, gx;
    generate
        for (gt = 0; gt < N_FFE; gt = gt + 1) begin : gen_wtap
            assign w_tap[gt] = $signed(w_ffe_in[gt*10 +: 10]);
        end
        for (gx = 0; gx < PAD; gx = gx + 1) begin : gen_xprev
            assign x_ext[gx] = prev_x[gx];
        end
        for (gx = 0; gx < W; gx = gx + 1) begin : gen_xcur
            assign x_ext[PAD + gx] = $signed(x_adc_in[gx*7 +: 7]);
        end
    endgenerate

    // Stage 1: Combinational 2-tap multiply-add pairs -> registered 18-bit pair sums
    // (cuts FFE pipeline FFs in half vs per-tap registering, fair to 6F/8F/15F!)
    logic signed [17:0] pair_c [0:W-1][0:N_PAIR-1];
    logic signed [17:0] pair_r [0:W-1][0:N_PAIR-1];
    logic               v_s1;

    integer i0, p0;
    logic signed [16:0] pr_a, pr_b;
    always_comb begin
        pr_a = 17'sd0;
        pr_b = 17'sd0;
        for (i0 = 0; i0 < W; i0 = i0 + 1) begin
            for (p0 = 0; p0 < N_PAIR; p0 = p0 + 1) begin
                pr_a = x_ext[PAD + i0 - (2 * p0)] * w_tap[2 * p0];
                if ((2 * p0 + 1) < N_FFE) begin
                    pr_b = x_ext[PAD + i0 - (2 * p0 + 1)] * w_tap[2 * p0 + 1];
                    pair_c[i0][p0] = $signed({pr_a[16], pr_a}) + $signed({pr_b[16], pr_b});
                end else begin
                    pair_c[i0][p0] = $signed({pr_a[16], pr_a});
                end
            end
        end
    end

    integer i1, p1;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            v_s1 <= 1'b0;
            for (i1 = 0; i1 < PAD; i1 = i1 + 1) begin
                prev_x[i1] <= 7'sd0;
            end
            for (i1 = 0; i1 < W; i1 = i1 + 1) begin
                for (p1 = 0; p1 < N_PAIR; p1 = p1 + 1) begin
                    pair_r[i1][p1] <= 18'sd0;
                end
            end
        end else begin
            v_s1 <= valid_in;
            if (valid_in) begin
                for (i1 = 0; i1 < PAD; i1 = i1 + 1) begin
                    prev_x[i1] <= $signed(x_adc_in[(W - PAD + i1)*7 +: 7]);
                end
            end
            // Feed-forward data pipeline: shift unconditionally (zero hold MUX2_X1 bloat!)
            for (i1 = 0; i1 < W; i1 = i1 + 1) begin
                for (p1 = 0; p1 < N_PAIR; p1 = p1 + 1) begin
                    pair_r[i1][p1] <= pair_c[i1][p1];
                end
            end
        end
    end

    // Stage 2: Accumulation + round-half-up (acc + 8) >>> 4 + 9-bit saturation
    logic signed [21:0] acc_c  [0:W-1];
    logic signed [21:0] sh_c   [0:W-1];
    logic signed [8:0]  ysat_c [0:W-1];
    logic signed [8:0]  y_s2   [0:W-1];
    logic               v_s2;

    integer i2, p2;
    always_comb begin
        for (i2 = 0; i2 < W; i2 = i2 + 1) begin
            acc_c[i2] = 22'sd0;
            for (p2 = 0; p2 < N_PAIR; p2 = p2 + 1) begin
                acc_c[i2] = acc_c[i2] + $signed({{4{pair_r[i2][p2][17]}}, pair_r[i2][p2]});
            end
            sh_c[i2] = (acc_c[i2] + 22'sd8) >>> 4;
            if (sh_c[i2] > 22'sd255) begin
                ysat_c[i2] = 9'sd255;
            end else if (sh_c[i2] < -22'sd256) begin
                ysat_c[i2] = -9'sd256;
            end else begin
                ysat_c[i2] = sh_c[i2][8:0];
            end
        end
    end

    integer i3;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            v_s2 <= 1'b0;
            for (i3 = 0; i3 < W; i3 = i3 + 1) begin
                y_s2[i3] <= 9'sd0;
            end
        end else begin
            v_s2 <= v_s1;
            for (i3 = 0; i3 < W; i3 = i3 + 1) begin
                y_s2[i3] <= ysat_c[i3];
            end
        end
    end

    assign valid_out = v_s2;
    generate
        for (gx = 0; gx < W; gx = gx + 1) begin : gen_yout
            assign y_ffe_out[gx*9 +: 9] = y_s2[gx];
        end
    endgenerate
endmodule
