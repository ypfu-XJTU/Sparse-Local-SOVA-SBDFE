// =============================================================================
// Multiplier-Free & ROM-Free 4-Segment Power-of-2 Shift-Add PWL-Quad BM
// Bit-exact match to sim/fixed_point.py :: _pwl_quad_bm_int (frac_y=5, bm_frac=3)
//   - Input  : e_q  (10-bit signed Q4.5 residual z - lvl)
//   - Output : bm_q (7-bit unsigned UQ4.3 [0..126], sat. 15.75 for |e|>=3.97; ZERO mult/ROM!)
// =============================================================================
module pwl_quad_bm (
    input  logic signed [9:0] e_q,
    output logic        [6:0] bm_q
);
    logic [9:0] abs_e;
    logic [6:0] ae5;
    logic signed [8:0] bm_s;

    always_comb begin
        abs_e = e_q[9] ? (~e_q + 10'd1) : e_q;
        ae5   = (abs_e > 10'd127) ? 7'd127 : abs_e[6:0];

        if (ae5 < 7'd16) begin
            bm_s = $signed({5'd0, ae5[6:3]});
        end else if (ae5 < 7'd32) begin
            bm_s = $signed({4'd0, ae5[6:2]}) + $signed({5'd0, ae5[6:3]}) - 9'sd4;
        end else if (ae5 < 7'd64) begin
            bm_s = $signed({3'd0, ae5[6:1]}) + $signed({4'd0, ae5[6:2]}) - 9'sd16;
        end else begin
            bm_s = $signed({2'd0, ae5}) + $signed({3'd0, ae5[6:1]}) - 9'sd64;
        end

        if (bm_s < 9'sd0) begin
            bm_q = 7'd0;
        end else if (bm_s > 9'sd127) begin
            bm_q = 7'd127;
        end else begin
            bm_q = bm_s[6:0];
        end
    end
endmodule
