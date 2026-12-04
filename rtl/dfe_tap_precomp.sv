// =============================================================================
// Shared Chip-Wide 9-Tap DFE 3x-Coefficient Precomputer (dfe_tap_precomp.sv)
//   - Computes 3*b_m = b_m + (b_m <<< 1) ONCE at top level instead of inside
//     every decisor_9tap instance (eliminates 800+ redundant adders & removes
//     3*b computation completely from the DFE critical path!).
//   - Shared identically across sb_dfe_base, sb_dfe_cure_ref, sb_dfe_soft_proposed.
// =============================================================================
module dfe_tap_precomp (
    input  logic [4*7-1:0]  b_near_in,     // 4 x 7-bit signed Q1.6 (taps 1..4)
    input  logic [5*4-1:0]  b_far_in,      // 5 x 4-bit signed Q-1.5 (taps 5..9)
    output logic [4*10-1:0] b_near_3x_out, // 4 x 10-bit signed (3 * b_near)
    output logic [5*7-1:0]  b_far_3x_out   // 5 x 7-bit signed  (3 * b_far)
);
    genvar gn, gf;
    generate
        for (gn = 0; gn < 4; gn = gn + 1) begin : gen_n3x
            logic signed [6:0] bn;
            logic signed [9:0] bx, b3;
            assign bn = $signed(b_near_in[gn*7 +: 7]);
            assign bx = $signed({{3{bn[6]}}, bn});
            assign b3 = bx + (bx <<< 1);
            assign b_near_3x_out[gn*10 +: 10] = b3;
        end
        for (gf = 0; gf < 5; gf = gf + 1) begin : gen_f3x
            logic signed [3:0] bf;
            logic signed [6:0] bx, b3;
            assign bf = $signed(b_far_in[gf*4 +: 4]);
            assign bx = $signed({{3{bf[3]}}, bf});
            assign b3 = bx + (bx <<< 1);
            assign b_far_3x_out[gf*7 +: 7] = b3;
        end
    endgenerate
endmodule
