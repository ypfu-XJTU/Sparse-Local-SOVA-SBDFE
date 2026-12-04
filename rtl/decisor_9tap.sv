// =============================================================================
// Shared Industrial-Grade ZERO-MULTIPLIER 9-Tap PAM-4 DFE Decisor & Slicer
// Bit-exact match to sim/fixed_point.py :: _decisor_9tap_int & _slice_pam4_int
//
// Key Industrial Optimizations (shared fairly across Base / Paper 01 / Proposed):
//   - ZERO multipliers & ZERO per-decisor 3*b adders: consumes precomputed
//     b_near_3x_in / b_far_3x_in from chip-wide dfe_tap_precomp -> pure 4:1 muxes!
//   - Far taps 5..9 strictly 4-bit signed Q-1.5; near taps 1..4 7-bit Q1.6.
//   - Explicit valid mask `hist_valid[8:0]` models zero-init seed (-1) identically.
//   - Parallel 3-threshold slicer (-64, 0, +64), exact 5-bit Q1.4 L0/L1,
//     4-bit saturated margin4 [0..14] (15 = >= alpha_th), and 7-bit PWL-Quad BM.
// =============================================================================
module decisor_9tap #(
    parameter bit USE_PWL_BM = 1'b1
) (
    input  logic signed [8:0]   y_in,           // 9-bit signed Q4.5 FFE output
    input  logic        [17:0]  hist_sym,       // 9 x 2-bit symbols (m=0 at [1:0] .. m=8 at [17:16])
    input  logic        [8:0]   hist_valid,     // 1 = valid symbol, 0 = zero seed
    input  logic        [27:0]  b_near_in,      // 4 x 7-bit signed Q1.6 (taps 1..4)
    input  logic        [39:0]  b_near_3x_in,   // 4 x 10-bit signed precomputed 3*b_near
    input  logic        [19:0]  b_far_in,       // 5 x 4-bit signed Q-1.5 (taps 5..9)
    input  logic        [34:0]  b_far_3x_in,    // 5 x 7-bit signed precomputed 3*b_far
    input  logic        [3:0]   alpha_th_in,    // 4-bit unsigned threshold (e.g. 15 or 8)
    output logic signed [8:0]   z_out,          // 9-bit signed Q4.5 DFE summer output
    output logic        [1:0]   sym_out,        // 2-bit hard decision (0=-3,1=-1,2=+1,3=+3)
    output logic        [1:0]   rev_sym_out,    // 2-bit nearest competing reverse decision
    output logic        [3:0]   margin4_out,    // 4-bit unsigned [0..14], 15 = not uncertain
    output logic        [8:0]   margin_raw_out, // full unsigned margin (for Paper 01 / diag)
    output logic        [4:0]   l0_out,         // 5-bit unsigned Q1.4 MSB LLR [0..31]
    output logic        [4:0]   l1_out,         // 5-bit unsigned Q1.4 LSB LLR [0..31]
    output logic        [5:0]   lpack_out,      // 6-bit 100% lossless compacted (l0, l1)
    output logic signed [9:0]   err_out,        // 10-bit signed Q4.5 residual z - lvl
    output logic        [6:0]   bm_pwl_out      // 7-bit unsigned Q4.3 PWL-Quad BM
);
    // Pure 4:1 mux PAM-4 tap product using precomputed ±b, ±3b (ZERO adders!)
    function automatic logic signed [9:0] mux_near(
        input logic [1:0]        sym,
        input logic              vld,
        input logic signed [6:0] b,
        input logic signed [9:0] b3
    );
        logic signed [9:0] bx;
        bx = $signed({{3{b[6]}}, b});
        if (!vld) begin
            mux_near = 10'sd0;
        end else begin
            case (sym)
                2'd0: mux_near = -b3;
                2'd1: mux_near = -bx;
                2'd2: mux_near =  bx;
                default: mux_near = b3;
            endcase
        end
    endfunction

    function automatic logic signed [6:0] mux_far(
        input logic [1:0]        sym,
        input logic              vld,
        input logic signed [3:0] b,
        input logic signed [6:0] b3
    );
        logic signed [6:0] bx;
        bx = $signed({{3{b[3]}}, b});
        if (!vld) begin
            mux_far = 7'sd0;
        end else begin
            case (sym)
                2'd0: mux_far = -b3;
                2'd1: mux_far = -bx;
                2'd2: mux_far =  bx;
                default: mux_far = b3;
            endcase
        end
    endfunction

    logic signed [9:0]  t0, t1, t2, t3;
    logic signed [6:0]  f0, f1, f2, f3, f4;
    logic signed [11:0] fb_near;
    logic signed [9:0]  fb_far;
    logic signed [11:0] z_full;
    logic signed [8:0]  z_sat;
    logic signed [9:0]  z10, lvl_q;
    logic signed [10:0] z11, l0_raw, l1_raw;
    logic signed [10:0] l0_sh, l1_sh;
    logic signed [9:0]  marg_s;
    logic        [9:0]  z_abs_u;

    always_comb begin
        // 1. Pure-mux 9-tap ISI reconstruction (zero multipliers, zero 3*b adders!)
        t0 = mux_near(hist_sym[1:0],   hist_valid[0], $signed(b_near_in[6:0]),   $signed(b_near_3x_in[9:0]));
        t1 = mux_near(hist_sym[3:2],   hist_valid[1], $signed(b_near_in[13:7]),  $signed(b_near_3x_in[19:10]));
        t2 = mux_near(hist_sym[5:4],   hist_valid[2], $signed(b_near_in[20:14]), $signed(b_near_3x_in[29:20]));
        t3 = mux_near(hist_sym[7:6],   hist_valid[3], $signed(b_near_in[27:21]), $signed(b_near_3x_in[39:30]));

        f0 = mux_far(hist_sym[9:8],    hist_valid[4], $signed(b_far_in[3:0]),    $signed(b_far_3x_in[6:0]));
        f1 = mux_far(hist_sym[11:10],  hist_valid[5], $signed(b_far_in[7:4]),    $signed(b_far_3x_in[13:7]));
        f2 = mux_far(hist_sym[13:12],  hist_valid[6], $signed(b_far_in[11:8]),   $signed(b_far_3x_in[20:14]));
        f3 = mux_far(hist_sym[15:14],  hist_valid[7], $signed(b_far_in[15:12]),  $signed(b_far_3x_in[27:21]));
        f4 = mux_far(hist_sym[17:16],  hist_valid[8], $signed(b_far_in[19:16]),  $signed(b_far_3x_in[34:28]));

        fb_near = ($signed({{2{t0[9]}}, t0}) + $signed({{2{t1[9]}}, t1}))
                + ($signed({{2{t2[9]}}, t2}) + $signed({{2{t3[9]}}, t3}));
        fb_far  = ($signed({{3{f0[6]}}, f0}) + $signed({{3{f1[6]}}, f1}))
                + ($signed({{3{f2[6]}}, f2}) + $signed({{3{f3[6]}}, f3}))
                +  $signed({{3{f4[6]}}, f4});

        // Exact Verilog signed >>> 1 matching Python int32 >> 1
        z_full = $signed({{3{y_in[8]}}, y_in}) - $signed({{2{fb_far[9]}}, fb_far}) - (fb_near >>> 1);
        if (z_full > 12'sd255) begin
            z_sat = 9'sd255;
        end else if (z_full < -12'sd256) begin
            z_sat = -9'sd256;
        end else begin
            z_sat = z_full[8:0];
        end
        z_out = z_sat;
        z10   = $signed({{1{z_sat[8]}}, z_sat});
        z11   = $signed({{2{z_sat[8]}}, z_sat});

        // 2. Parallel 3-threshold PAM-4 slicer (-64, 0, +64 in Q4.5)
        if (z_sat < -9'sd64) begin
            sym_out     = 2'd0;
            lvl_q       = -10'sd96;
            rev_sym_out = 2'd1;
            marg_s      = -10'sd64 - z10;
            l0_raw      = (-11'sd32 - z11) <<< 1;
            l1_raw      = -11'sd64 - z11;
        end else if (z_sat < 9'sd0) begin
            sym_out     = 2'd1;
            lvl_q       = -10'sd32;
            if (z_sat < -9'sd32) begin
                rev_sym_out = 2'd0;
                marg_s      = z10 + 10'sd64;
            end else begin
                rev_sym_out = 2'd2;
                marg_s      = -z10;
            end
            l0_raw      = -z11;
            l1_raw      = z11 + 11'sd64;
        end else if (z_sat < 9'sd64) begin
            sym_out     = 2'd2;
            lvl_q       = 10'sd32;
            if (z_sat < 9'sd32) begin
                rev_sym_out = 2'd1;
                marg_s      = z10;
            end else begin
                rev_sym_out = 2'd3;
                marg_s      = 10'sd64 - z10;
            end
            l0_raw      = z11;
            l1_raw      = 11'sd64 - z11;
        end else begin
            sym_out     = 2'd3;
            lvl_q       = 10'sd96;
            rev_sym_out = 2'd2;
            marg_s      = z10 - 10'sd64;
            l0_raw      = (z11 - 11'sd32) <<< 1;
            l1_raw      = z11 - 11'sd64;
        end

        err_out        = z10 - lvl_q;
        margin_raw_out = (marg_s < 10'sd0) ? 9'd0 : marg_s[8:0];

        if (margin_raw_out < {5'd0, alpha_th_in}) begin
            margin4_out = margin_raw_out[3:0];
        end else begin
            margin4_out = 4'd15;
        end

        l0_sh = (l0_raw < 11'sd0) ? 11'sd0 : (l0_raw >>> 1);
        l1_sh = (l1_raw < 11'sd0) ? 11'sd0 : (l1_raw >>> 1);
        l0_out = (l0_sh > 11'sd31) ? 5'd31 : l0_sh[4:0];
        l1_out = (l1_sh > 11'sd31) ? 5'd31 : l1_sh[4:0];

        // 6-bit 100% lossless PAM-4 LLR compaction (replaces 10-bit l0+l1 in pipeline FFs!):
        //   Outer sym (0,3): l0==31 always -> store {1'b0, l1_out}
        //   Inner sym (1,2): l0=|z|>>1, l1=(64-|z|)>>1 -> store clamp(|z|, 0..63)
        z_abs_u = z10[9] ? (~z10 + 10'd1) : z10;
        if ((sym_out == 2'd0) || (sym_out == 2'd3)) begin
            lpack_out = {1'b0, l1_out};
        end else begin
            lpack_out = (z_abs_u >= 10'd64) ? 6'd63 : z_abs_u[5:0];
        end
    end

    generate
        if (USE_PWL_BM) begin : gen_pwl
            pwl_quad_bm u_pwl (.e_q(err_out), .bm_q(bm_pwl_out));
        end else begin : gen_nopwl
            assign bm_pwl_out = 7'd0;
        end
    endgenerate
endmodule
