// =============================================================================
// RTL #1: Baseline N_FFE-Tap FFE + 9-Tap Sliding-Block DFE (sb_dfe_base.sv)
// Bit-exact match to sim/fixed_point.py :: run_sb_dfe_base_fx
//   - Shared industrial ffe_bank + chip-wide dfe_tap_precomp + 0-mult decisor_9tap
//   - Register Cut every 2 decisors (24 pipeline stages for h=16, W=32)
//   - HARD_ONLY = 1 (default for fair Hard PPA synthesis): pure 2b/lane hard
//     output pipeline (ZERO soft-LLR shift registers, matching Bailey JSSC'22)
//   - HARD_ONLY = 0 (Track-2 Chase verification): includes memoryless slicer LLR
//   - Zero redundant data-path hold muxes + deadlock-free top-level ICG
// =============================================================================
module sb_dfe_base #(
    parameter int W         = 32,
    parameter int N_FFE     = 8,
    parameter int H_LEN     = 16,
    parameter bit HARD_ONLY = 1'b1
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    valid_in,
    input  logic [W*7-1:0]          x_adc_in,
    input  logic [N_FFE*10-1:0]     w_ffe_in,
    input  logic [4*7-1:0]          b_near_in,
    input  logic [5*4-1:0]          b_far_in,
    input  logic [6:0]              alpha_sova_in,
    input  logic [3:0]              alpha_th_in,
    output logic                    valid_out,
    output logic [W*2-1:0]          sym_out,
    output logic [W*5-1:0]          llr_out,
    output logic [W-1:0]            sign_out
);
    localparam int TOT_DEC = H_LEN + W;       // 48 at H=16, W=32
    localparam int N_STG   = TOT_DEC / 2;     // 24 stages (2 decisors per stage)

    logic unused_sova;
    assign unused_sova = ^alpha_sova_in;

    // Precompute 3*b ONCE for the whole chip
    logic [4*10-1:0] b_near_3x;
    logic [5*7-1:0]  b_far_3x;
    dfe_tap_precomp u_precomp (
        .b_near_in     (b_near_in),
        .b_far_in      (b_far_in),
        .b_near_3x_out (b_near_3x),
        .b_far_3x_out  (b_far_3x)
    );

    // Pipeline valid vector for deadlock-free ICG (covers FFE 2-cycle latency + all N_STG stages!)
    logic v_ffe;
    logic v_ffe_d1;
    logic [N_STG:0] v_pipe_bus;
    logic pipe_busy;
    assign pipe_busy = valid_in | v_ffe_d1 | v_ffe | (|v_pipe_bus) | valid_out;

    logic clk_g;
    icg_cell u_icg (.clk_in(clk), .en(pipe_busy), .test_en(1'b0), .clk_out(clk_g));

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) v_ffe_d1 <= 1'b0;
        else        v_ffe_d1 <= valid_in;
    end

    // 1. Shared FFE Front-End (2-cycle latency)
    logic [W*9-1:0] y_ffe;
    ffe_bank #(.W(W), .N_FFE(N_FFE)) u_ffe (
        .clk       (clk_g),
        .rst_n     (rst_n),
        .valid_in  (valid_in),
        .x_adc_in  (x_adc_in),
        .w_ffe_in  (w_ffe_in),
        .valid_out (v_ffe),
        .y_ffe_out (y_ffe)
    );

    // 2. Rolling previous-block tail [H_LEN samples] (true state register -> holds on v_ffe)
    logic [H_LEN*9-1:0] prev_y_tail;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            prev_y_tail <= '0;
        end else if (v_ffe) begin
            prev_y_tail <= y_ffe[(W - H_LEN)*9 +: H_LEN*9];
        end
    end

    logic [TOT_DEC*9-1:0] y_stage0;
    assign y_stage0 = {y_ffe, prev_y_tail};

    // 3. Pipelined 9-Tap SB-DFE Chain (compile-time constant hist_valid -> ZERO shared-FF fanout!)
    logic                 v_pipe    [0:N_STG];
    logic [17:0]          hsym_pipe [0:N_STG];
    logic [TOT_DEC*9-1:0] y_pipe    [0:N_STG];
    logic [W*2-1:0]       sym_pipe  [0:N_STG];
    logic [W*5-1:0]       llr_pipe  [0:N_STG];
    logic [W-1:0]         sgn_pipe  [0:N_STG];

    assign v_pipe[0]     = v_ffe;
    assign v_pipe_bus[0] = v_ffe;
    assign hsym_pipe[0]  = 18'd0;
    assign y_pipe[0]     = y_stage0;
    assign sym_pipe[0]   = '0;
    assign llr_pipe[0]   = '0;
    assign sgn_pipe[0]   = '0;

    genvar gs;
    generate
        for (gs = 0; gs < N_STG; gs = gs + 1) begin : gen_sb_stg
            localparam int IDX0 = 2 * gs;
            localparam int IDX1 = 2 * gs + 1;
            localparam int OUT0 = (IDX0 >= H_LEN) ? (IDX0 - H_LEN) : 0;
            localparam int OUT1 = (IDX1 >= H_LEN) ? (IDX1 - H_LEN) : 0;
            localparam logic [8:0] HVLD0 = (IDX0 >= 9) ? 9'h1ff : ((9'd1 << IDX0) - 9'd1);
            localparam logic [8:0] HVLD1 = (IDX1 >= 9) ? 9'h1ff : ((9'd1 << IDX1) - 9'd1);

            logic signed [8:0] y0, y1, z0_u, z1_u;
            logic [1:0] s0, s1, r0_u, r1_u;
            logic [3:0] m40_u, m41_u;
            logic [8:0] mr0_u, mr1_u;
            logic [4:0] l0_0, l1_0, l0_1, l1_1;
            logic [5:0] lpk0_u, lpk1_u;
            logic signed [9:0] e0_u, e1_u;
            logic [6:0] bm0_u, bm1_u;

            assign y0 = $signed(y_pipe[gs][IDX0*9 +: 9]);
            assign y1 = $signed(y_pipe[gs][IDX1*9 +: 9]);

            decisor_9tap #(.USE_PWL_BM(1'b0)) u_dec0 (
                .y_in           (y0),
                .hist_sym       (hsym_pipe[gs]),
                .hist_valid     (HVLD0),
                .b_near_in      (b_near_in),
                .b_near_3x_in   (b_near_3x),
                .b_far_in       (b_far_in),
                .b_far_3x_in    (b_far_3x),
                .alpha_th_in    (alpha_th_in),
                .z_out          (z0_u),
                .sym_out        (s0),
                .rev_sym_out    (r0_u),
                .margin4_out    (m40_u),
                .margin_raw_out (mr0_u),
                .l0_out         (l0_0),
                .l1_out         (l1_0),
                .lpack_out      (lpk0_u),
                .err_out        (e0_u),
                .bm_pwl_out     (bm0_u)
            );

            logic [17:0] hsym_mid;
            assign hsym_mid = {hsym_pipe[gs][15:0], s0};

            decisor_9tap #(.USE_PWL_BM(1'b0)) u_dec1 (
                .y_in           (y1),
                .hist_sym       (hsym_mid),
                .hist_valid     (HVLD1),
                .b_near_in      (b_near_in),
                .b_near_3x_in   (b_near_3x),
                .b_far_in       (b_far_in),
                .b_far_3x_in    (b_far_3x),
                .alpha_th_in    (alpha_th_in),
                .z_out          (z1_u),
                .sym_out        (s1),
                .rev_sym_out    (r1_u),
                .margin4_out    (m41_u),
                .margin_raw_out (mr1_u),
                .l0_out         (l0_1),
                .l1_out         (l1_1),
                .lpack_out      (lpk1_u),
                .err_out        (e1_u),
                .bm_pwl_out     (bm1_u)
            );

            assign v_pipe_bus[gs+1] = v_pipe[gs+1];

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_pipe[gs+1]    <= 1'b0;
                    hsym_pipe[gs+1] <= 18'd0;
                    y_pipe[gs+1]    <= '0;
                    sym_pipe[gs+1]  <= '0;
                end else begin
                    v_pipe[gs+1]    <= v_pipe[gs];
                    hsym_pipe[gs+1] <= {hsym_mid[15:0], s1};
                    y_pipe[gs+1]    <= y_pipe[gs];
                    sym_pipe[gs+1]  <= sym_pipe[gs];
                    if (IDX0 >= H_LEN) sym_pipe[gs+1][OUT0*2 +: 2] <= s0;
                    if (IDX1 >= H_LEN) sym_pipe[gs+1][OUT1*2 +: 2] <= s1;
                end
            end

            if (!HARD_ONLY) begin : gen_soft_pipe
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        llr_pipe[gs+1] <= '0;
                        sgn_pipe[gs+1] <= '0;
                    end else begin
                        llr_pipe[gs+1] <= llr_pipe[gs];
                        sgn_pipe[gs+1] <= sgn_pipe[gs];
                        if (IDX0 >= H_LEN) begin
                            if (l0_0 <= l1_0) begin
                                llr_pipe[gs+1][OUT0*5 +: 5] <= l0_0;
                                sgn_pipe[gs+1][OUT0]        <= 1'b0;
                            end else begin
                                llr_pipe[gs+1][OUT0*5 +: 5] <= l1_0;
                                sgn_pipe[gs+1][OUT0]        <= 1'b1;
                            end
                        end
                        if (IDX1 >= H_LEN) begin
                            if (l0_1 <= l1_1) begin
                                llr_pipe[gs+1][OUT1*5 +: 5] <= l0_1;
                                sgn_pipe[gs+1][OUT1]        <= 1'b0;
                            end else begin
                                llr_pipe[gs+1][OUT1*5 +: 5] <= l1_1;
                                sgn_pipe[gs+1][OUT1]        <= 1'b1;
                            end
                        end
                    end
                end
            end else begin : gen_hard_only
                assign llr_pipe[gs+1] = '0;
                assign sgn_pipe[gs+1] = '0;
            end
        end
    endgenerate

    assign valid_out = v_pipe[N_STG];
    assign sym_out   = sym_pipe[N_STG];
    assign llr_out   = HARD_ONLY ? '0 : llr_pipe[N_STG];
    assign sign_out  = HARD_ONLY ? '0 : sgn_pipe[N_STG];
endmodule
