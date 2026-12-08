// =============================================================================
// RTL #4: Proposed Error-Propagation-Aware Sparse Local-Trellis Soft-Output
//         SB-DFE (sb_dfe_soft_proposed.sv) — Tapeout-Grade Ultra-Lean Edition
// =============================================================================
// Fully Parameterized Family (W in {32,64}, N_FFE in {6,8}, M_G in {2,3,4}, K_WIN in {7,8,9}):
//   - Compact  (W=32, G=2, M_G=2, K_WIN=8): 4 eng = 28 sec dec (-36.4% vs Paper 01's 44), 0 sq
//   - Balanced (W=32, G=2, M_G=3, K_WIN=7): 6 eng = 36 sec dec (-18.2% vs Paper 01's 44), 0 sq [Primary]
//   - Max-Perf (W=32, G=2, M_G=4, K_WIN=9): 8 eng = 64 sec dec (+45.5% vs Paper 01's 44), 0 sq
//   - 112G/224G Scale (W=64, G=4, M_G=3, K_WIN=7): 12 eng = 72 sec dec (-5.3% vs 76), strict O(1) path!
//
// Tapeout-Grade Silicon Optimizations (ALL 100.000% Bit-Exact):
//   1. Chip-wide dfe_tap_precomp (3*b computed ONCE) + static compile-time hist_valid
//      (zero shared-FF fanout merge across decisors!)
//   2. Exact PAM-4 Reverse-BM Identity: |z0 - lvl(d_rev)| == 32 + m4_0 -> ZERO zpri FFs!
//   3. 6-bit 100% Lossless PAM-4 LLR Compaction (10b l0+l1 -> 6b lpack across ALL pipes!)
//   4. Staggered Sub-Group Launch + direct pick_m4 from arbiter (ZERO *_a2 FFs, O(W*L_g)!)
//   5. Stage-5 Engine Pre-Decode (eb_id/hi_eb computed ONCE per engine instead of 192x!)
//      + Geometric E_LEFT Pruning (62.5% of lanes have ZERO left-neighbor hardware!)
//   6. Unconditional feed-forward shifts + deadlock-free top ICG + per-engine fine ICG!
// =============================================================================
module sb_dfe_soft_proposed #(
    parameter int W     = 32,
    parameter int N_FFE = 8,
    parameter int H_LEN = 16,
    parameter int G     = 2,
    parameter int M_G   = 3,
    parameter int K_WIN = 7,
    parameter bit USE_STAGE3_ICG = 1'b1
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
    localparam int L_G           = W / G;                       // 16 lanes/sub-group
    localparam int POST_PAD      = K_WIN - 1;                   // 6..8
    localparam int TOT_PRI       = H_LEN + W + POST_PAD;        // 54 at W=32, K=7
    localparam int N_PRI_STG     = (TOT_PRI + 1) / 2;           // 27 stages
    localparam int ACT_SPAN      = W + POST_PAD;                // 38 at W=32, K=7
    localparam int DPRI_LEN      = 9 + ACT_SPAN;
    localparam int N_ENG         = G * M_G;                     // 4 / 6 / 8 (12 @ W=64)
    localparam int N_SEC_STG     = (POST_PAD + 1) / 2;          // 3 (K=7), 4 (K=8/9)
    localparam int TOT_ENG_M     = (G + 1) * M_G;               // g=0 overlap + g=1..G
    localparam int LOOK_DLY      = (POST_PAD + 1) / 2;
    localparam int LNCH_OFF      = (M_G > LOOK_DLY) ? M_G : LOOK_DLY;
    localparam int ARB_TAIL      = LNCH_OFF - M_G;
    localparam int ENG_LAT       = 1 + N_SEC_STG;
    localparam int STG_LNCH_LAST = (H_LEN + W) / 2 + LNCH_OFF;
    localparam int DLY_PRI_TAIL  = (STG_LNCH_LAST - N_PRI_STG) + ENG_LAT;
    // Exact overflow-free PM & gain widths (rev_bm<=18, pwl<=126 -> max PM<=900 for K<=8, <=1026 for K=9)
    localparam int PM_W          = (K_WIN <= 8) ? 10 : 11;      // UQ7.3 (K<=8) or UQ8.3 (K=9)
    localparam int GAIN_W        = PM_W + 1;                    // signed Q8.3 (K<=8) or Q9.3 (K=9)

    logic unused_sova;
    assign unused_sova = ^alpha_sova_in;

    // Chip-wide 3*b precomputation (shared fairly across Base / Paper 01 / Proposed)
    logic [4*10-1:0] b_near_3x;
    logic [5*7-1:0]  b_far_3x;
    dfe_tap_precomp u_precomp (
        .b_near_in     (b_near_in),
        .b_far_in      (b_far_in),
        .b_near_3x_out (b_near_3x),
        .b_far_3x_out  (b_far_3x)
    );

    // Deadlock-free top-level ICG covering full pipeline occupancy (including Stage 5A!)
    logic v_ffe, v_ffe_d1, v_4a, v_4b, v_5a;
    logic [N_PRI_STG:0]    v_p1_bus;
    logic [DLY_PRI_TAIL:0] v_s3_bus;
    logic pipe_busy;
    assign pipe_busy = valid_in | v_ffe_d1 | v_ffe | (|v_p1_bus) | (|v_s3_bus) | v_4a | v_4b | v_5a | valid_out;

    logic clk_g;
    icg_cell u_icg (.clk_in(clk), .en(pipe_busy), .test_en(1'b0), .clk_out(clk_g));

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) v_ffe_d1 <= 1'b0;
        else        v_ffe_d1 <= valid_in;
    end

    // Pure combinational helpers
    function automatic logic gray_b0(input logic [1:0] s);
        gray_b0 = s[1];
    endfunction

    function automatic logic gray_b1(input logic [1:0] s);
        gray_b1 = s[1] ^ s[0];
    endfunction

    function automatic logic [4:0] min2_u5(input logic [4:0] a, input logic [4:0] b);
        min2_u5 = (a <= b) ? a : b;
    endfunction

    // Balanced 4-level binary min-tree over 9 unsigned 5-bit candidates (~8 LUT levels vs 20+ serial!)
    function automatic logic [4:0] min9_u5(
        input logic [4:0] x0, input logic [4:0] x1, input logic [4:0] x2,
        input logic [4:0] x3, input logic [4:0] x4, input logic [4:0] x5,
        input logic [4:0] x6, input logic [4:0] x7, input logic [4:0] x8
    );
        logic [4:0] m01, m23, m45, m67, m0123, m4567, m0_7;
        begin
            m01     = min2_u5(x0, x1);
            m23     = min2_u5(x2, x3);
            m45     = min2_u5(x4, x5);
            m67     = min2_u5(x6, x7);
            m0123   = min2_u5(m01, m23);
            m4567   = min2_u5(m45, m67);
            m0_7    = min2_u5(m0123, m4567);
            min9_u5 = min2_u5(x8, m0_7);
        end
    endfunction

    // Exact PAM-4 Reverse-Decision PWL-Quad BM from 4-bit margin4_0 alone!
    function automatic logic [6:0] rev_bm_from_m4(input logic [3:0] m4);
        logic [5:0] ae5;
        logic [5:0] bm_v;
        begin
            ae5  = 6'd32 + {2'd0, m4};
            bm_v = {1'b0, ae5[5:1]} + {2'd0, ae5[5:2]} - 6'd16;
            rev_bm_from_m4 = {1'b0, bm_v};
        end
    endfunction

    // 100% lossless unpack of 6-bit lpack -> 5-bit (l0, l1)
    function automatic logic [4:0] unpack_l0(input logic [1:0] sym, input logic [5:0] lpk);
        if ((sym == 2'd0) || (sym == 2'd3)) unpack_l0 = 5'd31;
        else                                unpack_l0 = lpk[5:1];
    endfunction

    function automatic logic [4:0] unpack_l1(input logic [1:0] sym, input logic [5:0] lpk);
        logic [6:0] d;
        if ((sym == 2'd0) || (sym == 2'd3)) begin
            unpack_l1 = lpk[4:0];
        end else if (lpk <= 6'd1) begin
            unpack_l1 = 5'd31;
        end else begin
            d = 7'd64 - {1'b0, lpk};
            unpack_l1 = d[5:1];
        end
    endfunction

    // =========================================================================
    // Stage 0: Shared FFE + 3-Block Rolling Window (true state regs hold on v_ffe)
    // =========================================================================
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

    logic [W*9-1:0]     y_cur_r;
    logic [H_LEN*9-1:0] y_prev_tail_r;
    logic               v_cur_r;

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            y_cur_r       <= '0;
            y_prev_tail_r <= '0;
            v_cur_r       <= 1'b0;
        end else if (v_ffe) begin
            y_prev_tail_r <= y_cur_r[(W - H_LEN)*9 +: H_LEN*9];
            y_cur_r       <= y_ffe;
            v_cur_r       <= 1'b1;
        end
    end

    logic                 v_blk_start;
    logic [TOT_PRI*9-1:0] y_blk_start;
    assign v_blk_start = v_ffe & v_cur_r;
    assign y_blk_start = {y_ffe[0 +: POST_PAD*9], y_cur_r, y_prev_tail_r};

    // =========================================================================
    // Stage 1: Primary 9-Tap SB-DFE Chain (54 decisors @ W=32, K=7)
    //   - Compile-time constant hist_valid (ZERO hp_vld FFs -> ZERO fanout spike!)
    //   - 6-bit lossless lpk_p1 (40% fewer LLR FFs!) + ZERO zpri_p1!
    //   - m4_p1 only read at STG_ARB[gg] (dropped 3-4 cycles earlier via arbiter pick_m4!)
    // =========================================================================
    logic                   v_p1      [0:N_PRI_STG];
    logic [TOT_PRI*9-1:0]   y_p1      [0:N_PRI_STG];
    logic [17:0]            hp_sym    [0:N_PRI_STG];
    logic [DPRI_LEN*2-1:0]  dpri_p1   [0:N_PRI_STG];
    logic [W*2-1:0]         rev_p1    [0:N_PRI_STG];
    logic [W*4-1:0]         m4_p1     [0:N_PRI_STG];
    logic [W*6-1:0]         lpk_p1    [0:N_PRI_STG];
    logic [ACT_SPAN*7-1:0]  bm_p1     [0:N_PRI_STG];

    assign v_p1[0]     = v_blk_start;
    assign v_p1_bus[0] = v_blk_start;
    assign y_p1[0]     = y_blk_start;
    assign hp_sym[0]   = 18'd0;
    assign dpri_p1[0]  = '0;
    assign rev_p1[0]   = '0;
    assign m4_p1[0]    = '0;
    assign lpk_p1[0]   = '0;
    assign bm_p1[0]    = '0;

    genvar gs;
    generate
        for (gs = 0; gs < N_PRI_STG; gs = gs + 1) begin : gen_pri_stg
            localparam int IDX0     = 2 * gs;
            localparam int IDX1     = 2 * gs + 1;
            localparam logic [8:0] HVLD0 = (IDX0 >= 9) ? 9'h1ff : ((9'd1 << IDX0) - 9'd1);
            localparam logic [8:0] HVLD1 = (IDX1 >= 9) ? 9'h1ff : ((9'd1 << IDX1) - 9'd1);
            localparam bit HAS_DEC1 = (IDX1 < TOT_PRI);
            localparam bit SAVE_DP0 = (IDX0 >= (H_LEN - 9));
            localparam int DP0_I    = SAVE_DP0 ? (IDX0 - (H_LEN - 9)) : 0;
            localparam bit SAVE_AC0 = (IDX0 >= H_LEN);
            localparam int AC0_I    = SAVE_AC0 ? (IDX0 - H_LEN) : 0;
            localparam bit SAVE_W0  = (IDX0 >= H_LEN) && (IDX0 < (H_LEN + W));
            localparam int W0_I     = SAVE_W0 ? (IDX0 - H_LEN) : 0;
            localparam bit SAVE_DP1 = HAS_DEC1 && (IDX1 >= (H_LEN - 9));
            localparam int DP1_I    = SAVE_DP1 ? (IDX1 - (H_LEN - 9)) : 0;
            localparam bit SAVE_AC1 = HAS_DEC1 && (IDX1 >= H_LEN);
            localparam int AC1_I    = SAVE_AC1 ? (IDX1 - H_LEN) : 0;
            localparam bit SAVE_W1  = HAS_DEC1 && (IDX1 >= H_LEN) && (IDX1 < (H_LEN + W));
            localparam int W1_I     = SAVE_W1 ? (IDX1 - H_LEN) : 0;

            logic signed [8:0] y0, zp0_u;
            logic [1:0] sp0, rp0;
            logic [3:0] m40;
            logic [8:0] mr0_u;
            logic [4:0] l00_u, l10_u;
            logic [5:0] lpk0;
            logic signed [9:0] e0_u;
            logic [6:0] bm0;

            assign y0 = $signed(y_p1[gs][IDX0*9 +: 9]);

            decisor_9tap #(.USE_PWL_BM(1'b1)) u_pdec0 (
                .y_in(y0), .hist_sym(hp_sym[gs]), .hist_valid(HVLD0),
                .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                .z_out(zp0_u), .sym_out(sp0), .rev_sym_out(rp0), .margin4_out(m40),
                .margin_raw_out(mr0_u), .l0_out(l00_u), .l1_out(l10_u), .lpack_out(lpk0),
                .err_out(e0_u), .bm_pwl_out(bm0)
            );

            logic [17:0] hp_sym_m;
            assign hp_sym_m = {hp_sym[gs][15:0], sp0};

            logic signed [8:0] zp1_u;
            logic [1:0] sp1, rp1;
            logic [3:0] m41;
            logic [8:0] mr1_u;
            logic [4:0] l01_u, l11_u;
            logic [5:0] lpk1;
            logic signed [9:0] e1_u;
            logic [6:0] bm1;
            logic [17:0] hp_sym_n;

            if (HAS_DEC1) begin : gen_pdec1
                logic signed [8:0] y1;
                assign y1 = $signed(y_p1[gs][IDX1*9 +: 9]);
                decisor_9tap #(.USE_PWL_BM(1'b1)) u_pdec1 (
                    .y_in(y1), .hist_sym(hp_sym_m), .hist_valid(HVLD1),
                    .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                    .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                    .z_out(zp1_u), .sym_out(sp1), .rev_sym_out(rp1), .margin4_out(m41),
                    .margin_raw_out(mr1_u), .l0_out(l01_u), .l1_out(l11_u), .lpack_out(lpk1),
                    .err_out(e1_u), .bm_pwl_out(bm1)
                );
                assign hp_sym_n = {hp_sym_m[15:0], sp1};
            end else begin : gen_nopdec1
                assign zp1_u = 9'sd0; assign sp1 = 2'd0; assign rp1 = 2'd0;
                assign m41 = 4'd15; assign lpk1 = 6'd31; assign bm1 = 7'd0;
                assign hp_sym_n = hp_sym_m;
            end

            assign v_p1_bus[gs+1] = v_p1[gs+1];

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_p1[gs+1]    <= 1'b0;
                    y_p1[gs+1]    <= '0;
                    hp_sym[gs+1]  <= 18'd0;
                    dpri_p1[gs+1] <= '0;
                    rev_p1[gs+1]  <= '0;
                    m4_p1[gs+1]   <= '0;
                    lpk_p1[gs+1]  <= '0;
                    bm_p1[gs+1]   <= '0;
                end else begin
                    v_p1[gs+1]    <= v_p1[gs];
                    y_p1[gs+1]    <= y_p1[gs];
                    hp_sym[gs+1]  <= hp_sym_n;
                    dpri_p1[gs+1] <= dpri_p1[gs];
                    rev_p1[gs+1]  <= rev_p1[gs];
                    m4_p1[gs+1]   <= m4_p1[gs];
                    lpk_p1[gs+1]  <= lpk_p1[gs];
                    bm_p1[gs+1]   <= bm_p1[gs];

                    if (SAVE_DP0) dpri_p1[gs+1][DP0_I*2 +: 2] <= sp0;
                    if (SAVE_AC0) bm_p1[gs+1][AC0_I*7 +: 7]   <= bm0;
                    if (SAVE_W0) begin
                        rev_p1[gs+1][W0_I*2 +: 2] <= rp0;
                        m4_p1[gs+1][W0_I*4 +: 4]  <= m40;
                        lpk_p1[gs+1][W0_I*6 +: 6] <= lpk0;
                    end

                    if (SAVE_DP1) dpri_p1[gs+1][DP1_I*2 +: 2] <= sp1;
                    if (SAVE_AC1) bm_p1[gs+1][AC1_I*7 +: 7]   <= bm1;
                    if (SAVE_W1) begin
                        rev_p1[gs+1][W1_I*2 +: 2] <= rp1;
                        m4_p1[gs+1][W1_I*4 +: 4]  <= m41;
                        lpk_p1[gs+1][W1_I*6 +: 6] <= lpk1;
                    end
                end
            end
        end
    endgenerate

    // =========================================================================
    // Stages 2 & 3: Staggered Sub-Group Arbiters + Local-Trellis Speculative Engines
    // =========================================================================
    logic                       eng_v_sync     [0:N_ENG-1];
    logic [6:0]                 eng_slot_sync  [0:N_ENG-1];
    logic                       eng_flip_sync  [0:N_ENG-1];
    logic signed [GAIN_W-1:0]   eng_gain_sync  [0:N_ENG-1];
    logic [3:0]                 eng_ld_sync    [0:N_ENG-1];
    logic [2:0]                 eng_m4hi_sync  [0:N_ENG-1]; // m4_0[3:1] for exact j=0 far_l0
    logic [K_WIN*2-1:0]         eng_dsec_sync  [0:N_ENG-1];
    logic [POST_PAD*6-1:0]      eng_lpk_sync   [0:N_ENG-1]; // 6-bit lossless lpack for steps 1..K_WIN-1!
    logic                       loc_com_sync   [0:N_ENG-1];
    logic [4:0]                 loc_blk_sync   [0:N_ENG-1];

    genvar gg, gm;
    generate
        for (gg = 0; gg < G; gg = gg + 1) begin : gen_subgrp
            localparam int G_BASE   = gg * L_G;
            localparam int STG_ARB  = (H_LEN + (gg + 1) * L_G) / 2;
            localparam int STG_LNCH = STG_ARB + LNCH_OFF;
            localparam int SYNC_DLY = STG_LNCH_LAST - STG_LNCH;

            logic             arb_v_raw;
            logic [M_G-1:0]   arb_pv_raw;
            logic [M_G*4-1:0] arb_pi_raw;
            logic [M_G*4-1:0] arb_pm_raw;

            arbiter_min_margin #(.L_G(L_G), .M_G(M_G)) u_arb (
                .clk        (clk_g),
                .rst_n      (rst_n),
                .valid_in   (v_p1[STG_ARB]),
                .marg4_in   (m4_p1[STG_ARB][G_BASE*4 +: L_G*4]),
                .allow_in   ({L_G{1'b1}}),
                .valid_out  (arb_v_raw),
                .pick_valid (arb_pv_raw),
                .pick_idx   (arb_pi_raw),
                .pick_m4    (arb_pm_raw)
            );

            logic             arb_v_al  [0:ARB_TAIL];
            logic [M_G-1:0]   arb_pv_al [0:ARB_TAIL];
            logic [M_G*4-1:0] arb_pi_al [0:ARB_TAIL];
            logic [M_G*4-1:0] arb_pm_al [0:ARB_TAIL];
            assign arb_v_al[0]  = arb_v_raw;
            assign arb_pv_al[0] = arb_pv_raw;
            assign arb_pi_al[0] = arb_pi_raw;
            assign arb_pm_al[0] = arb_pm_raw;

            genvar gat;
            for (gat = 0; gat < ARB_TAIL; gat = gat + 1) begin : gen_arb_tail
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        arb_v_al[gat+1]  <= 1'b0;
                        arb_pv_al[gat+1] <= '0;
                        arb_pi_al[gat+1] <= '0;
                        arb_pm_al[gat+1] <= '0;
                    end else begin
                        arb_v_al[gat+1]  <= arb_v_al[gat];
                        arb_pv_al[gat+1] <= arb_pv_al[gat];
                        arb_pi_al[gat+1] <= arb_pi_al[gat];
                        arb_pm_al[gat+1] <= arb_pm_al[gat];
                    end
                end
            end

            logic                  eg_v     [0:M_G-1];
            logic [6:0]            eg_slot  [0:M_G-1];
            logic                  eg_flip  [0:M_G-1];
            logic signed [GAIN_W-1:0] eg_gain  [0:M_G-1];
            logic [3:0]            eg_ld    [0:M_G-1];
            logic [2:0]            eg_m4hi  [0:M_G-1];
            logic [K_WIN*2-1:0]    eg_dsec  [0:M_G-1];
            logic [POST_PAD*6-1:0] eg_lpk   [0:M_G-1];

            for (gm = 0; gm < M_G; gm = gm + 1) begin : gen_eng_inst
                logic        ev_0;
                logic [3:0]  loc_idx, m4_0;
                logic [6:0]  slot_0;
                logic [1:0]  s0_0;
                logic [6:0]  bm_pri_0 [0:K_WIN-1];
                logic [8:0]  y_loc_0  [0:POST_PAD-1];
                logic [1:0]  dp_loc_0 [0:POST_PAD-1];
                logic [17:0] h_init_0;
                logic [6:0]  bm0_sec;

                assign ev_0    = arb_pv_al[ARB_TAIL][gm] & arb_v_al[ARB_TAIL];
                assign loc_idx = arb_pi_al[ARB_TAIL][gm*4 +: 4];
                assign m4_0    = arb_pm_al[ARB_TAIL][gm*4 +: 4]; // direct from arbiter (ZERO 16:1 mux!)
                assign slot_0  = G_BASE[6:0] + {3'd0, loc_idx};

                integer kk, hm;
                always_comb begin
                    s0_0 = rev_p1[STG_LNCH][(G_BASE + loc_idx)*2 +: 2];
                    for (hm = 0; hm < 9; hm = hm + 1) begin
                        if (hm == 0) begin
                            h_init_0[1:0] = s0_0;
                        end else begin
                            h_init_0[hm*2 +: 2] = dpri_p1[STG_LNCH][(9 + G_BASE + loc_idx - hm)*2 +: 2];
                        end
                    end

                    bm_pri_0[0] = bm_p1[STG_LNCH][(G_BASE + loc_idx)*7 +: 7];
                    for (kk = 0; kk < POST_PAD; kk = kk + 1) begin
                        y_loc_0[kk]    = y_p1[STG_LNCH][(H_LEN + G_BASE + loc_idx + kk + 1)*9 +: 9];
                        dp_loc_0[kk]   = dpri_p1[STG_LNCH][(9 + G_BASE + loc_idx + kk + 1)*2 +: 2];
                        bm_pri_0[kk+1] = bm_p1[STG_LNCH][(G_BASE + loc_idx + kk + 1)*7 +: 7];
                    end

                    bm0_sec = rev_bm_from_m4(m4_0);
                end

                // Per-engine fine-grained PARALLEL ICG (single ICG level from root `clk` -> zero CTS skew vs `clk_g`!)
                // Controlled by `USE_STAGE3_ICG` (default 1'b1) to support iso-stimulus 28nm ICG ablation.
                logic                   ev_p    [0:N_SEC_STG];
                logic [N_SEC_STG:0]     ev_p_bus;
                logic                   clk_eng;
                assign ev_p_bus[0] = ev_p[0];
                if (USE_STAGE3_ICG) begin : gen_eng_icg
                    icg_cell u_eng_icg (
                        .clk_in  (clk),
                        .en      ((ev_0 | (|ev_p_bus)) & pipe_busy),
                        .test_en (1'b0),
                        .clk_out (clk_eng)
                    );
                end else begin : gen_no_eng_icg
                    assign clk_eng = clk_g;
                end

                logic [6:0]             sl_p    [0:N_SEC_STG];
                logic [17:0]            hs_p    [0:N_SEC_STG];
                logic [PM_W-1:0]        pmp_p   [0:N_SEC_STG];
                logic [PM_W-1:0]        pms_p   [0:N_SEC_STG];
                logic [3:0]             ld_p    [0:N_SEC_STG];
                logic [2:0]             m4h_p   [0:N_SEC_STG];
                logic [K_WIN*2-1:0]     ds_p    [0:N_SEC_STG];
                logic [POST_PAD*6-1:0]  lpks_p  [0:N_SEC_STG];
                logic [POST_PAD*9-1:0]  yl_p    [0:N_SEC_STG];
                logic [POST_PAD*2-1:0]  dpl_p   [0:N_SEC_STG];
                logic [POST_PAD*7-1:0]  bpl_p   [0:N_SEC_STG];

                logic [POST_PAD*9-1:0] yl_0_pk;
                logic [POST_PAD*2-1:0] dpl_0_pk;
                logic [POST_PAD*7-1:0] bpl_0_pk;
                genvar gp;
                for (gp = 0; gp < POST_PAD; gp = gp + 1) begin : gen_pk0
                    assign yl_0_pk[gp*9 +: 9]  = y_loc_0[gp];
                    assign dpl_0_pk[gp*2 +: 2] = dp_loc_0[gp];
                    assign bpl_0_pk[gp*7 +: 7] = bm_pri_0[gp+1];
                end

                always_ff @(posedge clk_eng or negedge rst_n) begin
                    if (!rst_n) begin
                        ev_p[0]   <= 1'b0;
                        sl_p[0]   <= 7'd0;
                        hs_p[0]   <= 18'd0;
                        pmp_p[0]  <= '0;
                        pms_p[0]  <= '0;
                        ld_p[0]   <= 4'd0;
                        m4h_p[0]  <= 3'd0;
                        ds_p[0]   <= '0;
                        lpks_p[0] <= '0;
                        yl_p[0]   <= '0;
                        dpl_p[0]  <= '0;
                        bpl_p[0]  <= '0;
                    end else begin
                        ev_p[0]      <= ev_0;
                        sl_p[0]      <= slot_0;
                        hs_p[0]      <= h_init_0;
                        pmp_p[0]     <= {{(PM_W-7){1'b0}}, bm_pri_0[0]};
                        pms_p[0]     <= {{(PM_W-7){1'b0}}, bm0_sec};
                        ld_p[0]      <= 4'd0;
                        m4h_p[0]     <= m4_0[3:1];
                        ds_p[0]      <= '0;
                        ds_p[0][1:0] <= s0_0;
                        lpks_p[0]    <= '0;
                        yl_p[0]      <= yl_0_pk;
                        dpl_p[0]     <= dpl_0_pk;
                        bpl_p[0]     <= bpl_0_pk;
                    end
                end

                genvar gss;
                for (gss = 0; gss < N_SEC_STG; gss = gss + 1) begin : gen_sec_stg
                    localparam int J0     = 2 * gss;
                    localparam bit HAS_J1 = ((2 * gss + 1) < POST_PAD);
                    localparam int J1     = HAS_J1 ? (2 * gss + 1) : 0;
                    localparam int STEP0  = J0 + 1;
                    localparam int STEP1  = HAS_J1 ? (J1 + 1) : 0;

                    logic signed [8:0] ys0, zs0_u;
                    logic [1:0] ss0, rs0_u;
                    logic [3:0] m4s0_u;
                    logic [8:0] mrs0_u;
                    logic [4:0] l0s0_u, l1s0_u;
                    logic [5:0] lpks0;
                    logic signed [9:0] es0_u;
                    logic [6:0] bms0;

                    assign ys0 = $signed(yl_p[gss][J0*9 +: 9]);
                    decisor_9tap #(.USE_PWL_BM(1'b1)) u_sdec0 (
                        .y_in(ys0), .hist_sym(hs_p[gss]), .hist_valid(9'h1ff),
                        .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                        .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                        .z_out(zs0_u), .sym_out(ss0), .rev_sym_out(rs0_u), .margin4_out(m4s0_u),
                        .margin_raw_out(mrs0_u), .l0_out(l0s0_u), .l1_out(l1s0_u), .lpack_out(lpks0),
                        .err_out(es0_u), .bm_pwl_out(bms0)
                    );

                    logic [17:0]      hs_mid;
                    logic [PM_W-1:0]  pmp_mid, pms_mid;
                    logic [3:0]       ld_mid;
                    assign hs_mid  = {hs_p[gss][15:0], ss0};
                    assign pmp_mid = pmp_p[gss] + {{(PM_W-7){1'b0}}, bpl_p[gss][J0*7 +: 7]};
                    assign pms_mid = pms_p[gss] + {{(PM_W-7){1'b0}}, bms0};
                    assign ld_mid  = (ss0 != dpl_p[gss][J0*2 +: 2]) ? STEP0[3:0] : ld_p[gss];

                    logic [17:0]      hs_nxt;
                    logic [PM_W-1:0]  pmp_nxt, pms_nxt;
                    logic [3:0]  ld_nxt;
                    logic [1:0]  ss1;
                    logic [5:0]  lpks1;

                    if (HAS_J1) begin : gen_sj1
                        logic signed [8:0] ys1, zs1_u;
                        logic [1:0] rs1_u;
                        logic [3:0] m4s1_u;
                        logic [8:0] mrs1_u;
                        logic [4:0] l0s1_u, l1s1_u;
                        logic signed [9:0] es1_u;
                        logic [6:0] bms1;

                        assign ys1 = $signed(yl_p[gss][J1*9 +: 9]);
                        decisor_9tap #(.USE_PWL_BM(1'b1)) u_sdec1 (
                            .y_in(ys1), .hist_sym(hs_mid), .hist_valid(9'h1ff),
                            .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                            .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                            .z_out(zs1_u), .sym_out(ss1), .rev_sym_out(rs1_u), .margin4_out(m4s1_u),
                            .margin_raw_out(mrs1_u), .l0_out(l0s1_u), .l1_out(l1s1_u), .lpack_out(lpks1),
                            .err_out(es1_u), .bm_pwl_out(bms1)
                        );
                        assign hs_nxt  = {hs_mid[15:0], ss1};
                        assign pmp_nxt = pmp_mid + {{(PM_W-7){1'b0}}, bpl_p[gss][J1*7 +: 7]};
                        assign pms_nxt = pms_mid + {{(PM_W-7){1'b0}}, bms1};
                        assign ld_nxt  = (ss1 != dpl_p[gss][J1*2 +: 2]) ? STEP1[3:0] : ld_mid;
                    end else begin : gen_nosj1
                        assign ss1 = 2'd0; assign lpks1 = 6'd31;
                        assign hs_nxt  = hs_mid;
                        assign pmp_nxt = pmp_mid;
                        assign pms_nxt = pms_mid;
                        assign ld_nxt  = ld_mid;
                    end

                    assign ev_p_bus[gss+1] = ev_p[gss+1];

                    always_ff @(posedge clk_eng or negedge rst_n) begin
                        if (!rst_n) begin
                            ev_p[gss+1]   <= 1'b0;
                            sl_p[gss+1]   <= 7'd0;
                            hs_p[gss+1]   <= 18'd0;
                            pmp_p[gss+1]  <= '0;
                            pms_p[gss+1]  <= '0;
                            ld_p[gss+1]   <= 4'd0;
                            m4h_p[gss+1]  <= 3'd0;
                            ds_p[gss+1]   <= '0;
                            lpks_p[gss+1] <= '0;
                            yl_p[gss+1]   <= '0;
                            dpl_p[gss+1]  <= '0;
                            bpl_p[gss+1]  <= '0;
                        end else begin
                            ev_p[gss+1]   <= ev_p[gss];
                            sl_p[gss+1]   <= sl_p[gss];
                            hs_p[gss+1]   <= hs_nxt;
                            pmp_p[gss+1]  <= pmp_nxt;
                            pms_p[gss+1]  <= pms_nxt;
                            ld_p[gss+1]   <= ld_nxt;
                            m4h_p[gss+1]  <= m4h_p[gss];
                            ds_p[gss+1]   <= ds_p[gss];
                            lpks_p[gss+1] <= lpks_p[gss];
                            yl_p[gss+1]   <= yl_p[gss];
                            dpl_p[gss+1]  <= dpl_p[gss];
                            bpl_p[gss+1]  <= bpl_p[gss];

                            ds_p[gss+1][STEP0*2 +: 2] <= ss0;
                            lpks_p[gss+1][J0*6 +: 6]  <= lpks0;
                            if (HAS_J1) begin
                                ds_p[gss+1][STEP1*2 +: 2] <= ss1;
                                lpks_p[gss+1][J1*6 +: 6]  <= lpks1;
                            end
                        end
                    end
                end

                logic signed [GAIN_W-1:0] gain_c;
                always_comb begin
                    gain_c       = $signed({1'b0, pmp_p[N_SEC_STG]}) - $signed({1'b0, pms_p[N_SEC_STG]});
                    eg_v[gm]     = ev_p[N_SEC_STG];
                    eg_slot[gm]  = sl_p[N_SEC_STG];
                    eg_gain[gm]  = gain_c;
                    eg_flip[gm]  = ev_p[N_SEC_STG] & (gain_c > $signed({GAIN_W{1'b0}}));
                    eg_ld[gm]    = ld_p[N_SEC_STG];
                    eg_m4hi[gm]  = m4h_p[N_SEC_STG];
                    eg_dsec[gm]  = ds_p[N_SEC_STG];
                    eg_lpk[gm]   = lpks_p[N_SEC_STG];
                end
            end

            // Strictly local <=M_G Max-Gain Sort & Intra-Subgroup Commit
            integer i_f, j_f, p_f, bp, n_lf, ei, ep, tmp_o;
            integer ord_a [0:M_G-1];
            logic signed [GAIN_W-1:0] bg, gv;
            logic signed [7:0]  sl_e, sl_p, c_lo, c_hi, p_hi;
            logic               blk_found;
            logic [4:0]         blk_id;
            logic [M_G-1:0]     lcom_loc;
            logic [4:0]         lblk_loc [0:M_G-1];

            always_comb begin
                i_f = 0; j_f = 0; p_f = 0; bp = 0; ei = 0; ep = 0; tmp_o = 0;
                bg = '0; gv = '0;
                sl_e = 8'sd0; sl_p = 8'sd0; c_lo = 8'sd0; c_hi = 8'sd0; p_hi = 8'sd0;
                blk_found = 1'b0; blk_id = 5'd31;
                n_lf = 0;
                for (i_f = 0; i_f < M_G; i_f = i_f + 1) begin
                    lcom_loc[i_f] = 1'b0;
                    lblk_loc[i_f] = 5'd31;
                    ord_a[i_f]    = 0;
                    if (eg_flip[i_f]) begin
                        ord_a[n_lf] = i_f;
                        n_lf = n_lf + 1;
                    end
                end
                for (i_f = 0; i_f < M_G; i_f = i_f + 1) begin
                    if (i_f < n_lf) begin
                        bp = i_f;
                        bg = eg_gain[ord_a[i_f]];
                        for (j_f = 0; j_f < M_G; j_f = j_f + 1) begin
                            if ((j_f > i_f) && (j_f < n_lf)) begin
                                gv = eg_gain[ord_a[j_f]];
                                if (gv > bg) begin
                                    bg = gv;
                                    bp = j_f;
                                end
                            end
                        end
                        if (bp != i_f) begin
                            tmp_o      = ord_a[i_f];
                            ord_a[i_f] = ord_a[bp];
                            ord_a[bp]  = tmp_o;
                        end
                    end
                end
                for (i_f = 0; i_f < M_G; i_f = i_f + 1) begin
                    if (i_f < n_lf) begin
                        ei   = ord_a[i_f];
                        sl_e = $signed({1'b0, eg_slot[ei]});
                        c_lo = sl_e - 8'sd1;
                        c_hi = sl_e + $signed({4'd0, eg_ld[ei]});
                        blk_found = 1'b0;
                        blk_id    = 5'd31;
                        for (p_f = 0; p_f < M_G; p_f = p_f + 1) begin
                            if (p_f < i_f) begin
                                ep = ord_a[p_f];
                                if (!blk_found && lcom_loc[ep]) begin
                                    sl_p = $signed({1'b0, eg_slot[ep]});
                                    p_hi = sl_p + $signed({4'd0, eg_ld[ep]});
                                    if ((sl_p <= c_hi) && (p_hi >= c_lo)) begin
                                        blk_found = 1'b1;
                                        blk_id    = {2'b01, ep[2:0]};
                                    end
                                end
                            end
                        end
                        if (blk_found) lblk_loc[ei] = blk_id;
                        else           lcom_loc[ei] = 1'b1;
                    end
                end
            end

            // Compact engine bundle sync delay (ONLY 6b lpack x POST_PAD + 3b m4hi!)
            genvar gm_s, gsd;
            for (gm_s = 0; gm_s < M_G; gm_s = gm_s + 1) begin : gen_sync_m
                logic                  sv   [0:SYNC_DLY];
                logic [6:0]            ssl  [0:SYNC_DLY];
                logic                  sfl  [0:SYNC_DLY];
                logic signed [GAIN_W-1:0] sgn  [0:SYNC_DLY];
                logic [3:0]            sld  [0:SYNC_DLY];
                logic [2:0]            sm4h [0:SYNC_DLY];
                logic [K_WIN*2-1:0]    sds  [0:SYNC_DLY];
                logic [POST_PAD*6-1:0] slpk [0:SYNC_DLY];
                logic                  slc  [0:SYNC_DLY];
                logic [4:0]            slb  [0:SYNC_DLY];

                assign sv[0]   = eg_v[gm_s];
                assign ssl[0]  = eg_slot[gm_s];
                assign sfl[0]  = eg_flip[gm_s];
                assign sgn[0]  = eg_gain[gm_s];
                assign sld[0]  = eg_ld[gm_s];
                assign sm4h[0] = eg_m4hi[gm_s];
                assign sds[0]  = eg_dsec[gm_s];
                assign slpk[0] = eg_lpk[gm_s];
                assign slc[0]  = lcom_loc[gm_s];
                assign slb[0]  = lblk_loc[gm_s];

                for (gsd = 0; gsd < SYNC_DLY; gsd = gsd + 1) begin : gen_sdly
                    always_ff @(posedge clk_g or negedge rst_n) begin
                        if (!rst_n) begin
                            sv[gsd+1]   <= 1'b0;
                            ssl[gsd+1]  <= 7'd0;
                            sfl[gsd+1]  <= 1'b0;
                            sgn[gsd+1]  <= '0;
                            sld[gsd+1]  <= 4'd0;
                            sm4h[gsd+1] <= 3'd0;
                            sds[gsd+1]  <= '0;
                            slpk[gsd+1] <= '0;
                            slc[gsd+1]  <= 1'b0;
                            slb[gsd+1]  <= 5'd31;
                        end else begin
                            sv[gsd+1]   <= sv[gsd];
                            ssl[gsd+1]  <= ssl[gsd];
                            sfl[gsd+1]  <= sfl[gsd];
                            sgn[gsd+1]  <= sgn[gsd];
                            sld[gsd+1]  <= sld[gsd];
                            sm4h[gsd+1] <= sm4h[gsd];
                            sds[gsd+1]  <= sds[gsd];
                            slpk[gsd+1] <= slpk[gsd];
                            slc[gsd+1]  <= slc[gsd];
                            slb[gsd+1]  <= slb[gsd];
                        end
                    end
                end

                assign eng_v_sync[gg*M_G + gm_s]    = sv[SYNC_DLY];
                assign eng_slot_sync[gg*M_G + gm_s] = ssl[SYNC_DLY];
                assign eng_flip_sync[gg*M_G + gm_s] = sfl[SYNC_DLY];
                assign eng_gain_sync[gg*M_G + gm_s] = sgn[SYNC_DLY];
                assign eng_ld_sync[gg*M_G + gm_s]   = sld[SYNC_DLY];
                assign eng_m4hi_sync[gg*M_G + gm_s] = sm4h[SYNC_DLY];
                assign eng_dsec_sync[gg*M_G + gm_s] = sds[SYNC_DLY];
                assign eng_lpk_sync[gg*M_G + gm_s]  = slpk[SYNC_DLY];
                assign loc_com_sync[gg*M_G + gm_s]  = slc[SYNC_DLY];
                assign loc_blk_sync[gg*M_G + gm_s]  = slb[SYNC_DLY];
            end
        end
    endgenerate

    // Delay primary (d_pri[W], lpk_pri[W]) by DLY_PRI_TAIL cycles (ONLY 8 bits/lane!)
    logic           v_s3_d   [0:DLY_PRI_TAIL];
    logic [W*2-1:0] dp_s3_d  [0:DLY_PRI_TAIL];
    logic [W*6-1:0] lpk_s3_d [0:DLY_PRI_TAIL];

    assign v_s3_d[0]   = v_p1[N_PRI_STG];
    assign v_s3_bus[0] = v_p1[N_PRI_STG];
    assign dp_s3_d[0]  = dpri_p1[N_PRI_STG][9*2 +: W*2];
    assign lpk_s3_d[0] = lpk_p1[N_PRI_STG];

    genvar gd;
    generate
        for (gd = 0; gd < DLY_PRI_TAIL; gd = gd + 1) begin : gen_s3_dly
            assign v_s3_bus[gd+1] = v_s3_d[gd+1];
            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_s3_d[gd+1]   <= 1'b0;
                    dp_s3_d[gd+1]  <= '0;
                    lpk_s3_d[gd+1] <= '0;
                end else begin
                    v_s3_d[gd+1]   <= v_s3_d[gd];
                    dp_s3_d[gd+1]  <= dp_s3_d[gd];
                    lpk_s3_d[gd+1] <= lpk_s3_d[gd];
                end
            end
        end
    endgenerate

    // =========================================================================
    // Stage 4A: Register Synchronized G Sub-Groups + 1-Beat Streaming Overlap of G-1
    // =========================================================================
    logic                  has_prev_4a;
    logic [W*2-1:0]        dp_4a;
    logic [W*6-1:0]        lpk_4a;

    logic                  e_v_4a      [0:TOT_ENG_M-1];
    logic signed [7:0]     e_slot_4a   [0:TOT_ENG_M-1];
    logic                  e_flip_4a   [0:TOT_ENG_M-1];
    logic signed [GAIN_W-1:0] e_gain_4a   [0:TOT_ENG_M-1];
    logic [3:0]            e_ld_4a     [0:TOT_ENG_M-1];
    logic [2:0]            e_m4hi_4a   [0:TOT_ENG_M-1];
    logic [K_WIN*2-1:0]    e_dsec_4a   [0:TOT_ENG_M-1];
    logic [POST_PAD*6-1:0] e_lpk_4a    [0:TOT_ENG_M-1];
    logic                  e_lcom_4a   [0:TOT_ENG_M-1];
    logic [4:0]            e_lblk_4a   [0:TOT_ENG_M-1];

    integer ie, im;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_4a        <= 1'b0;
            has_prev_4a <= 1'b0;
            dp_4a       <= '0;
            lpk_4a      <= '0;
            for (ie = 0; ie < TOT_ENG_M; ie = ie + 1) begin
                e_v_4a[ie]    <= 1'b0;
                e_slot_4a[ie] <= -8'sd16;
                e_flip_4a[ie] <= 1'b0;
                e_gain_4a[ie] <= '0;
                e_ld_4a[ie]   <= 4'd0;
                e_m4hi_4a[ie] <= 3'd0;
                e_dsec_4a[ie] <= '0;
                e_lpk_4a[ie]  <= '0;
                e_lcom_4a[ie] <= 1'b0;
                e_lblk_4a[ie] <= 5'd31;
            end
        end else begin
            v_4a   <= v_s3_d[DLY_PRI_TAIL];
            dp_4a  <= dp_s3_d[DLY_PRI_TAIL];
            lpk_4a <= lpk_s3_d[DLY_PRI_TAIL];

            if (v_s3_d[DLY_PRI_TAIL]) begin
                has_prev_4a <= 1'b1;

                for (im = 0; im < M_G; im = im + 1) begin
                    if (has_prev_4a && e_v_4a[G*M_G + im] &&
                        ((e_slot_4a[G*M_G + im] + $signed({4'd0, POST_PAD[3:0]})) >= $signed(W[7:0]))) begin
                        e_v_4a[im]    <= 1'b1;
                        e_slot_4a[im] <= e_slot_4a[G*M_G + im] - $signed(W[7:0]);
                        e_flip_4a[im] <= e_flip_4a[G*M_G + im];
                        e_gain_4a[im] <= e_gain_4a[G*M_G + im];
                        e_ld_4a[im]   <= e_ld_4a[G*M_G + im];
                        e_m4hi_4a[im] <= e_m4hi_4a[G*M_G + im];
                        e_dsec_4a[im] <= e_dsec_4a[G*M_G + im];
                        e_lpk_4a[im]  <= e_lpk_4a[G*M_G + im];
                        e_lcom_4a[im] <= e_lcom_4a[G*M_G + im];
                        if (e_lblk_4a[G*M_G + im][4:3] == 2'b01) begin
                            e_lblk_4a[im] <= e_lblk_4a[G*M_G + im];
                        end else begin
                            e_lblk_4a[im] <= 5'd31;
                        end
                    end else begin
                        e_v_4a[im]    <= 1'b0;
                        e_slot_4a[im] <= -8'sd16;
                        e_flip_4a[im] <= 1'b0;
                        e_lcom_4a[im] <= 1'b0;
                        e_lblk_4a[im] <= 5'd31;
                    end
                end

                for (ie = 0; ie < N_ENG; ie = ie + 1) begin
                    e_v_4a[M_G + ie]    <= eng_v_sync[ie];
                    e_slot_4a[M_G + ie] <= $signed({1'b0, eng_slot_sync[ie]});
                    e_flip_4a[M_G + ie] <= eng_flip_sync[ie];
                    e_gain_4a[M_G + ie] <= eng_gain_sync[ie];
                    e_ld_4a[M_G + ie]   <= eng_ld_sync[ie];
                    e_m4hi_4a[M_G + ie] <= eng_m4hi_sync[ie];
                    e_dsec_4a[M_G + ie] <= eng_dsec_sync[ie];
                    e_lpk_4a[M_G + ie]  <= eng_lpk_sync[ie];
                    e_lcom_4a[M_G + ie] <= loc_com_sync[ie];
                    e_lblk_4a[M_G + ie] <= loc_blk_sync[ie];
                end
            end
        end
    end

    // =========================================================================
    // Stage 4B: Strict 1-Hop Nearest-Neighbor Boundary Merge (O(1) wrt W!)
    //   Local blocker encoding `e_blk_4b` (ZERO global TOT_ENG_M mux!):
    //     - 5'd31         : no blocker
    //     - {2'b00, m[2:0]}: blocked by engine `m` in left subgroup (g-1)
    //     - {2'b01, m[2:0]}: blocked by engine `m` in own subgroup (g)
    // =========================================================================
    logic       e_com_4b_c [0:TOT_ENG_M-1];
    logic       e_sup_4b_c [0:TOT_ENG_M-1];
    logic [4:0] e_blk_4b_c [0:TOT_ENG_M-1];

    integer g4, m4, ml4, e4, el4, m_own4;
    logic signed [7:0] s_e4, c_lo4, c_hi4, s_l4, l_hi4;
    logic              bf4;
    logic [4:0]        bi4;

    always_comb begin
        g4 = 0; m4 = 0; ml4 = 0; e4 = 0; el4 = 0; m_own4 = 0;
        s_e4 = 8'sd0; c_lo4 = 8'sd0; c_hi4 = 8'sd0; s_l4 = 8'sd0; l_hi4 = 8'sd0;
        bf4 = 1'b0; bi4 = 5'd31;
        for (g4 = 0; g4 <= G; g4 = g4 + 1) begin
            for (m4 = 0; m4 < M_G; m4 = m4 + 1) begin
                e4 = g4 * M_G + m4;
                e_com_4b_c[e4] = 1'b0;
                e_sup_4b_c[e4] = 1'b0;
                e_blk_4b_c[e4] = 5'd31;
                if (e_v_4a[e4] && e_flip_4a[e4]) begin
                    if (!e_lcom_4a[e4]) begin
                        e_sup_4b_c[e4] = 1'b1;
                        e_blk_4b_c[e4] = e_lblk_4a[e4];
                    end else begin
                        bf4 = 1'b0;
                        bi4 = 5'd31;
                        if (g4 > 0) begin
                            s_e4  = e_slot_4a[e4];
                            c_lo4 = s_e4 - 8'sd1;
                            c_hi4 = s_e4 + $signed({4'd0, e_ld_4a[e4]});
                            for (ml4 = 0; ml4 < M_G; ml4 = ml4 + 1) begin
                                el4 = (g4 - 1) * M_G + ml4;
                                if (!bf4 && e_v_4a[el4] && e_lcom_4a[el4]) begin
                                    s_l4  = e_slot_4a[el4];
                                    l_hi4 = s_l4 + $signed({4'd0, e_ld_4a[el4]});
                                    if ((s_l4 <= c_hi4) && (l_hi4 >= c_lo4)) begin
                                        bf4 = 1'b1;
                                        bi4 = {2'b00, ml4[2:0]};
                                    end
                                end
                            end
                        end
                        if (bf4) begin
                            e_sup_4b_c[e4] = 1'b1;
                            e_blk_4b_c[e4] = bi4;
                        end else begin
                            e_com_4b_c[e4] = 1'b1;
                        end
                    end
                end
            end
        end

        for (g4 = 0; g4 <= G; g4 = g4 + 1) begin
            for (m4 = 0; m4 < M_G; m4 = m4 + 1) begin
                e4 = g4 * M_G + m4;
                if (e_v_4a[e4] && !e_flip_4a[e4]) begin
                    s_e4 = e_slot_4a[e4];
                    bf4  = 1'b0;
                    bi4  = 5'd31;
                    for (ml4 = 0; ml4 < 2 * M_G; ml4 = ml4 + 1) begin
                        m_own4 = ml4 - M_G;
                        if (ml4 < M_G) el4 = (g4 > 0) ? ((g4 - 1) * M_G + ml4) : -1;
                        else           el4 = g4 * M_G + m_own4;
                        if (!bf4 && (el4 >= 0) && e_com_4b_c[el4]) begin
                            s_l4  = e_slot_4a[el4];
                            l_hi4 = s_l4 + $signed({4'd0, e_ld_4a[el4]});
                            if ((s_e4 >= s_l4) && (s_e4 <= l_hi4)) begin
                                bf4 = 1'b1;
                                bi4 = (ml4 < M_G) ? {2'b00, ml4[2:0]} : {2'b01, m_own4[2:0]};
                            end
                        end
                    end
                    if (!bf4) begin
                        for (ml4 = 0; ml4 < 2 * M_G; ml4 = ml4 + 1) begin
                            m_own4 = ml4 - M_G;
                            if (ml4 < M_G) el4 = (g4 > 0) ? ((g4 - 1) * M_G + ml4) : -1;
                            else           el4 = g4 * M_G + m_own4;
                            if (!bf4 && (el4 >= 0) && e_com_4b_c[el4]) begin
                                s_l4  = e_slot_4a[el4];
                                l_hi4 = s_l4 + $signed({4'd0, e_ld_4a[el4]});
                                if (((s_e4 - 8'sd1) >= s_l4) && ((s_e4 - 8'sd1) <= l_hi4)) begin
                                    bf4 = 1'b1;
                                    bi4 = (ml4 < M_G) ? {2'b00, ml4[2:0]} : {2'b01, m_own4[2:0]};
                                end
                            end
                        end
                    end
                    if (bf4) begin
                        e_sup_4b_c[e4] = 1'b1;
                        e_blk_4b_c[e4] = bi4;
                    end
                end
            end
        end
    end

    // Register Stage 4B (ONLY 8b/lane primary + compact 6b/step secondary!)
    logic [W*2-1:0]        dp_4b;
    logic [W*6-1:0]        lpk_4b;
    logic                  e_v_4b      [0:TOT_ENG_M-1];
    logic signed [7:0]     e_slot_4b   [0:TOT_ENG_M-1];
    logic signed [GAIN_W-1:0] e_gain_4b   [0:TOT_ENG_M-1];
    logic [3:0]            e_ld_4b     [0:TOT_ENG_M-1];
    logic [2:0]            e_m4hi_4b   [0:TOT_ENG_M-1];
    logic [K_WIN*2-1:0]    e_dsec_4b   [0:TOT_ENG_M-1];
    logic [POST_PAD*6-1:0] e_lpk_4b    [0:TOT_ENG_M-1];
    logic                  e_com_4b    [0:TOT_ENG_M-1];
    logic                  e_sup_4b    [0:TOT_ENG_M-1];
    logic [4:0]            e_blk_4b    [0:TOT_ENG_M-1];

    integer ie4b;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_4b   <= 1'b0;
            dp_4b  <= '0;
            lpk_4b <= '0;
            for (ie4b = 0; ie4b < TOT_ENG_M; ie4b = ie4b + 1) begin
                e_v_4b[ie4b]    <= 1'b0;
                e_slot_4b[ie4b] <= -8'sd16;
                e_gain_4b[ie4b] <= '0;
                e_ld_4b[ie4b]   <= 4'd0;
                e_m4hi_4b[ie4b] <= 3'd0;
                e_dsec_4b[ie4b] <= '0;
                e_lpk_4b[ie4b]  <= '0;
                e_com_4b[ie4b]  <= 1'b0;
                e_sup_4b[ie4b]  <= 1'b0;
                e_blk_4b[ie4b]  <= 5'd31;
            end
        end else begin
            v_4b   <= v_4a;
            dp_4b  <= dp_4a;
            lpk_4b <= lpk_4a;
            for (ie4b = 0; ie4b < TOT_ENG_M; ie4b = ie4b + 1) begin
                e_v_4b[ie4b]    <= e_v_4a[ie4b];
                e_slot_4b[ie4b] <= e_slot_4a[ie4b];
                e_gain_4b[ie4b] <= e_gain_4a[ie4b];
                e_ld_4b[ie4b]   <= e_ld_4a[ie4b];
                e_m4hi_4b[ie4b] <= e_m4hi_4a[ie4b];
                e_dsec_4b[ie4b] <= e_dsec_4a[ie4b];
                e_lpk_4b[ie4b]  <= e_lpk_4a[ie4b];
                e_com_4b[ie4b]  <= e_com_4b_c[ie4b];
                e_sup_4b[ie4b]  <= e_sup_4b_c[ie4b];
                e_blk_4b[ie4b]  <= e_blk_4b_c[ie4b];
            end
        end
    end

    // =========================================================================
    // Stage 5A: Strictly O(1) Local-2*M_G Engine Pre-Decode + Per-Lane Step 5.0
    //           + 6b lpack Unpack + Pass 5A Root Replacement (~12 LUT levels!)
    // =========================================================================
    function automatic logic [4:0] gain_to_llr5(input logic signed [GAIN_W-1:0] g);
        logic signed [GAIN_W:0] gx, ag;
        logic [GAIN_W-1:0]      sh;
        begin
            gx = $signed({g[GAIN_W-1], g});
            ag = (gx >= $signed({(GAIN_W+1){1'b0}})) ? gx : (-gx);
            sh = ag[GAIN_W:1];
            gain_to_llr5 = (|sh[GAIN_W-1:5]) ? 5'd31 : sh[4:0];
        end
    endfunction

    logic [4:0]        e_llr_5a_c     [0:TOT_ENG_M-1];
    logic              e_blk_com_5a_c [0:TOT_ENG_M-1];
    logic [3:0]        e_jstop_5a_c   [0:TOT_ENG_M-1];
    logic signed [7:0] e_sl_eb_5a_c   [0:TOT_ENG_M-1];
    logic signed [7:0] e_hi_eb_5a_c   [0:TOT_ENG_M-1];

    genvar gg5, gm5;
    generate
        for (gg5 = 0; gg5 <= G; gg5 = gg5 + 1) begin : gen_e5a_grp
            for (gm5 = 0; gm5 < M_G; gm5 = gm5 + 1) begin : gen_e5a_eng
                localparam int E5 = gg5 * M_G + gm5;

                integer kl5, j5, mr5;
                logic signed [GAIN_W:0]   cd5;
                logic signed [GAIN_W-1:0] b_gain;
                logic [GAIN_W-1:0]        sh5;
                logic signed [7:0]  pos5, s_c5, hi_c5, b_sl;
                logic [3:0]         b_ld;
                logic               b_com, hit_own;

                always_comb begin
                    kl5 = 0; j5 = 0; mr5 = 0;
                    cd5 = '0; b_gain = '0; sh5 = '0;
                    pos5 = 8'sd0; s_c5 = 8'sd0; hi_c5 = 8'sd0; b_sl = 8'sd127;
                    b_ld = 4'd0; b_com = 1'b0; hit_own = 1'b0;

                    e_llr_5a_c[E5]     = 5'd31;
                    e_blk_com_5a_c[E5] = 1'b0;
                    e_jstop_5a_c[E5]   = K_WIN[3:0];
                    e_sl_eb_5a_c[E5]   = 8'sd127;
                    e_hi_eb_5a_c[E5]   = -8'sd128;

                    if (e_v_4b[E5]) begin
                        if (!e_sup_4b[E5]) begin
                            e_llr_5a_c[E5] = gain_to_llr5(e_gain_4b[E5]);
                        end else begin
                            // Strictly local <= 2*M_G blocker lookup (compile-time gg5-1 & gg5 ONLY!)
                            for (kl5 = 0; kl5 < M_G; kl5 = kl5 + 1) begin
                                if ((gg5 > 0) && (e_blk_4b[E5][4:3] == 2'b00) && (e_blk_4b[E5][2:0] == kl5[2:0])) begin
                                    b_com  = e_com_4b[(gg5 - 1) * M_G + kl5];
                                    b_sl   = e_slot_4b[(gg5 - 1) * M_G + kl5];
                                    b_ld   = e_ld_4b[(gg5 - 1) * M_G + kl5];
                                    b_gain = e_gain_4b[(gg5 - 1) * M_G + kl5];
                                end
                                if ((e_blk_4b[E5][4:3] == 2'b01) && (e_blk_4b[E5][2:0] == kl5[2:0])) begin
                                    b_com  = e_com_4b[gg5 * M_G + kl5];
                                    b_sl   = e_slot_4b[gg5 * M_G + kl5];
                                    b_ld   = e_ld_4b[gg5 * M_G + kl5];
                                    b_gain = e_gain_4b[gg5 * M_G + kl5];
                                end
                            end
                            if (b_com) begin
                                e_blk_com_5a_c[E5] = 1'b1;
                                e_sl_eb_5a_c[E5]   = b_sl;
                                e_hi_eb_5a_c[E5]   = b_sl + $signed({4'd0, b_ld});
                                cd5 = $signed({b_gain[GAIN_W-1], b_gain}) - $signed({e_gain_4b[E5][GAIN_W-1], e_gain_4b[E5]});
                                sh5 = (cd5 > $signed({(GAIN_W+1){1'b0}})) ? cd5[GAIN_W:1] : '0;
                                e_llr_5a_c[E5] = (|sh5[GAIN_W-1:5]) ? 5'd31 : sh5[4:0];
                            end
                        end

                        if (!e_sup_4b[E5] && !e_com_4b[E5]) begin
                            for (j5 = 1; j5 < K_WIN; j5 = j5 + 1) begin
                                if (e_jstop_5a_c[E5] == K_WIN[3:0]) begin
                                    pos5    = e_slot_4b[E5] + $signed(j5[7:0]);
                                    hit_own = 1'b0;
                                    for (mr5 = 0; mr5 < M_G; mr5 = mr5 + 1) begin
                                        if (e_com_4b[gg5 * M_G + mr5]) begin
                                            s_c5  = e_slot_4b[gg5 * M_G + mr5];
                                            hi_c5 = s_c5 + $signed({4'd0, e_ld_4b[gg5 * M_G + mr5]});
                                            if ((pos5 >= s_c5) && (pos5 <= hi_c5)) hit_own = 1'b1;
                                        end
                                        if ((gg5 < G) && e_com_4b[(gg5 + 1) * M_G + mr5]) begin
                                            s_c5  = e_slot_4b[(gg5 + 1) * M_G + mr5];
                                            hi_c5 = s_c5 + $signed({4'd0, e_ld_4b[(gg5 + 1) * M_G + mr5]});
                                            if ((pos5 >= s_c5) && (pos5 <= hi_c5)) hit_own = 1'b1;
                                        end
                                    end
                                    if (hit_own) e_jstop_5a_c[E5] = j5[3:0];
                                end
                            end
                        end
                    end
                end
            end
        end
    endgenerate

    logic [W*2-1:0] d_5a_c,  sp_5a_c;
    logic [W*5-1:0] l0_5a_c, l1_5a_c;

    genvar go_a, gf_a;
    generate
        for (go_a = 0; go_a < G; go_a = go_a + 1) begin : gen_s5a_grp
            localparam int E_LEFT_A = go_a * M_G;
            localparam int E_CUR_A  = (go_a + 1) * M_G;

            for (gf_a = 0; gf_a < L_G; gf_a = gf_a + 1) begin : gen_s5a_lane
                localparam int J_OUT   = go_a * L_G + gf_a;
                localparam logic signed [7:0] J_OUT_S = J_OUT[7:0];
                localparam int K_START = (gf_a < POST_PAD) ? 0 : M_G;

                logic [1:0]        d_f, sp_f, sw, sc;
                logic [5:0]        lpk_f;
                logic              hit_root0;
                logic [2:0]        m4h_root0;
                logic [4:0]        l0_f, l1_f, pm_l, far0;
                logic signed [7:0] diff_s, sl_e;
                logic [3:0]        off_j, off_m1;
                logic              b0d, b1d;
                integer            k_c, ec;

                always_comb begin
                    sw = 2'd0; sc = 2'd0; pm_l = 5'd0; far0 = 5'd31;
                    diff_s = 8'sd0; sl_e = 8'sd0;
                    off_j = 4'd0; off_m1 = 4'd0; b0d = 1'b0; b1d = 1'b0;
                    k_c = 0; ec = 0;

                    sp_f      = dp_4b[J_OUT*2 +: 2];
                    d_f       = sp_f;
                    lpk_f     = lpk_4b[J_OUT*6 +: 6];
                    hit_root0 = 1'b0;
                    m4h_root0 = 3'd0;

                    // Step 5.0: Apply committed flip (pruned loop K_START .. 2*M_G-1!)
                    for (k_c = K_START; k_c < 2 * M_G; k_c = k_c + 1) begin
                        ec = (k_c < M_G) ? (E_LEFT_A + k_c) : (E_CUR_A + (k_c - M_G));
                        if (e_com_4b[ec]) begin
                            sl_e   = e_slot_4b[ec];
                            diff_s = J_OUT_S - sl_e;
                            if ((diff_s >= 8'sd0) && (diff_s <= $signed({4'd0, e_ld_4b[ec]}))) begin
                                off_j = diff_s[3:0];
                                d_f   = e_dsec_4b[ec][off_j*2 +: 2];
                                if (off_j == 4'd0) begin
                                    hit_root0 = 1'b1;
                                    m4h_root0 = e_m4hi_4b[ec];
                                end else begin
                                    off_m1 = off_j - 4'd1;
                                    lpk_f  = e_lpk_4b[ec][off_m1*6 +: 6];
                                end
                            end
                        end
                    end

                    // Unpack 6-bit lpack -> (l0_f, l1_f) ONCE per lane!
                    if (hit_root0) begin
                        far0 = 5'd31 - {2'd0, m4h_root0};
                        l0_f = far0;
                        l1_f = far0;
                    end else begin
                        l0_f = unpack_l0(d_f, lpk_f);
                        l1_f = unpack_l1(d_f, lpk_f);
                    end

                    // Pass 5A: Disjoint root j == 0 sequence-boosted replacement (own group ONLY)
                    for (k_c = 0; k_c < M_G; k_c = k_c + 1) begin
                        ec = E_CUR_A + k_c;
                        if (e_v_4b[ec] && !e_sup_4b[ec] && (e_slot_4b[ec] == J_OUT_S)) begin
                            sw = e_com_4b[ec] ? e_dsec_4b[ec][1:0] : sp_f;
                            sc = e_com_4b[ec] ? sp_f : e_dsec_4b[ec][1:0];
                            if ((d_f == sw) && (sw != sc)) begin
                                pm_l = gain_to_llr5(e_gain_4b[ec]);
                                b0d  = gray_b0(sw) ^ gray_b0(sc);
                                b1d  = gray_b1(sw) ^ gray_b1(sc);
                                if (b0d) l0_f = pm_l;
                                if (b1d) l1_f = pm_l;
                            end
                        end
                    end

                    d_5a_c[J_OUT*2 +: 2]  = d_f;
                    sp_5a_c[J_OUT*2 +: 2] = sp_f;
                    l0_5a_c[J_OUT*5 +: 5] = l0_f;
                    l1_5a_c[J_OUT*5 +: 5] = l1_f;
                end
            end
        end
    endgenerate

    // Stage 5A Pipeline Registers (compact 14b/lane + pre-decoded engine attributes)
    logic [W*2-1:0]     d_5a,  sp_5a;
    logic [W*5-1:0]     l0_5a, l1_5a;
    logic               e_v_5a       [0:TOT_ENG_M-1];
    logic               e_com_5a     [0:TOT_ENG_M-1];
    logic               e_sup_5a     [0:TOT_ENG_M-1];
    logic               e_blk_com_5a [0:TOT_ENG_M-1];
    logic signed [7:0]  e_slot_5a    [0:TOT_ENG_M-1];
    logic [K_WIN*2-1:0] e_dsec_5a    [0:TOT_ENG_M-1];
    logic [4:0]         e_llr_5a     [0:TOT_ENG_M-1];
    logic [3:0]         e_jstop_5a   [0:TOT_ENG_M-1];
    logic signed [7:0]  e_sl_eb_5a   [0:TOT_ENG_M-1];
    logic signed [7:0]  e_hi_eb_5a   [0:TOT_ENG_M-1];

    integer ie5a;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_5a  <= 1'b0;
            d_5a  <= '0;
            sp_5a <= '0;
            l0_5a <= '0;
            l1_5a <= '0;
            for (ie5a = 0; ie5a < TOT_ENG_M; ie5a = ie5a + 1) begin
                e_v_5a[ie5a]       <= 1'b0;
                e_com_5a[ie5a]     <= 1'b0;
                e_sup_5a[ie5a]     <= 1'b0;
                e_blk_com_5a[ie5a] <= 1'b0;
                e_slot_5a[ie5a]    <= -8'sd16;
                e_dsec_5a[ie5a]    <= '0;
                e_llr_5a[ie5a]     <= 5'd31;
                e_jstop_5a[ie5a]   <= 4'd0;
                e_sl_eb_5a[ie5a]   <= 8'sd127;
                e_hi_eb_5a[ie5a]   <= -8'sd128;
            end
        end else begin
            v_5a  <= v_4b;
            d_5a  <= d_5a_c;
            sp_5a <= sp_5a_c;
            l0_5a <= l0_5a_c;
            l1_5a <= l1_5a_c;
            for (ie5a = 0; ie5a < TOT_ENG_M; ie5a = ie5a + 1) begin
                e_v_5a[ie5a]       <= e_v_4b[ie5a];
                e_com_5a[ie5a]     <= e_com_4b[ie5a];
                e_sup_5a[ie5a]     <= e_sup_4b[ie5a];
                e_blk_com_5a[ie5a] <= e_blk_com_5a_c[ie5a];
                e_slot_5a[ie5a]    <= e_slot_4b[ie5a];
                e_dsec_5a[ie5a]    <= e_dsec_4b[ie5a];
                e_llr_5a[ie5a]     <= e_llr_5a_c[ie5a];
                e_jstop_5a[ie5a]   <= e_jstop_5a_c[ie5a];
                e_sl_eb_5a[ie5a]   <= e_sl_eb_5a_c[ie5a];
                e_hi_eb_5a[ie5a]   <= e_hi_eb_5a_c[ie5a];
            end
        end
    end

    // =========================================================================
    // Stage 5B: Parallel Candidate Decode + Balanced Binary-Tree `min` Reduction
    //           (~12 LUT levels, strictly O(1) wrt W!)
    // =========================================================================
    logic [W*2-1:0] sym_s5_c;
    logic [W*5-1:0] llr_s5_c;
    logic [W-1:0]   sgn_s5_c;

    genvar go, gf;
    generate
        for (go = 0; go < G; go = go + 1) begin : gen_out_grp
            localparam int E_LEFT = go * M_G;
            localparam int E_CUR  = (go + 1) * M_G;

            for (gf = 0; gf < L_G; gf = gf + 1) begin : gen_out_lane
                localparam int J_OUT   = go * L_G + gf;
                localparam logic signed [7:0] J_OUT_S = J_OUT[7:0];
                localparam logic signed [7:0] K_WIN_S = K_WIN[7:0];
                localparam int K_START = (gf < POST_PAD) ? 0 : M_G;

                logic [1:0]        d_f, sp_f, sw, sc, ds_j;
                logic [4:0]        c0 [0:7];
                logic [4:0]        c1 [0:7];
                logic [4:0]        l0_f, l1_f, pm_l;
                logic signed [7:0] diff_s, sl_e;
                logic [3:0]        off_j;
                logic              b0d, b1d;
                integer            k_c, ec;

                always_comb begin
                    sw = 2'd0; sc = 2'd0; ds_j = 2'd0; pm_l = 5'd31;
                    diff_s = 8'sd0; sl_e = 8'sd0; off_j = 4'd0;
                    b0d = 1'b0; b1d = 1'b0; k_c = 0; ec = 0;

                    d_f  = d_5a[J_OUT*2 +: 2];
                    sp_f = sp_5a[J_OUT*2 +: 2];
                    for (k_c = 0; k_c < 8; k_c = k_c + 1) begin
                        c0[k_c] = 5'd31;
                        c1[k_c] = 5'd31;
                    end

                    // Parallel candidate decode across local 2*M_G engines (<= 8 slots)
                    for (k_c = K_START; k_c < 2 * M_G; k_c = k_c + 1) begin
                        ec = (k_c < M_G) ? (E_LEFT + k_c) : (E_CUR + (k_c - M_G));
                        if (e_v_5a[ec]) begin
                            sl_e   = e_slot_5a[ec];
                            diff_s = J_OUT_S - sl_e;
                            pm_l   = e_llr_5a[ec];

                            if (!e_sup_5a[ec]) begin
                                if ((diff_s >= 8'sd1) && (diff_s < $signed({4'd0, e_jstop_5a[ec]}))) begin
                                    off_j = diff_s[3:0];
                                    ds_j  = e_dsec_5a[ec][off_j*2 +: 2];
                                    sw    = e_com_5a[ec] ? ds_j : sp_f;
                                    sc    = e_com_5a[ec] ? sp_f : ds_j;
                                    if ((d_f == sw) && (sw != sc)) begin
                                        b0d = gray_b0(sw) ^ gray_b0(sc);
                                        b1d = gray_b1(sw) ^ gray_b1(sc);
                                        if (b0d) c0[k_c] = pm_l;
                                        if (b1d) c1[k_c] = pm_l;
                                    end
                                end
                            end else if (e_blk_com_5a[ec]) begin
                                if ((diff_s >= 8'sd0) && (diff_s < K_WIN_S)) begin
                                    off_j = diff_s[3:0];
                                    sc    = e_dsec_5a[ec][off_j*2 +: 2];
                                    if (d_f != sc) begin
                                        b0d = gray_b0(d_f) ^ gray_b0(sc);
                                        b1d = gray_b1(d_f) ^ gray_b1(sc);
                                        if (b0d) c0[k_c] = pm_l;
                                        if (b1d) c1[k_c] = pm_l;
                                    end
                                end
                                if ((J_OUT_S >= e_sl_eb_5a[ec]) && (J_OUT_S <= e_hi_eb_5a[ec]) && (J_OUT_S < sl_e)) begin
                                    sc = sp_f;
                                    if (d_f != sc) begin
                                        b0d = gray_b0(d_f) ^ gray_b0(sc);
                                        b1d = gray_b1(d_f) ^ gray_b1(sc);
                                        if (b0d) c0[k_c] = pm_l;
                                        if (b1d) c1[k_c] = pm_l;
                                    end
                                end
                            end
                        end
                    end

                    l0_f = min9_u5(c0[0], c0[1], c0[2], c0[3], c0[4], c0[5], c0[6], c0[7], l0_5a[J_OUT*5 +: 5]);
                    l1_f = min9_u5(c1[0], c1[1], c1[2], c1[3], c1[4], c1[5], c1[6], c1[7], l1_5a[J_OUT*5 +: 5]);

                    sym_s5_c[J_OUT*2 +: 2] = d_f;
                    if (l0_f <= l1_f) begin
                        llr_s5_c[J_OUT*5 +: 5] = l0_f;
                        sgn_s5_c[J_OUT]        = 1'b0;
                    end else begin
                        llr_s5_c[J_OUT*5 +: 5] = l1_f;
                        sgn_s5_c[J_OUT]        = 1'b1;
                    end
                end
            end
        end
    endgenerate

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            valid_out <= 1'b0;
            sym_out   <= '0;
            llr_out   <= '0;
            sign_out  <= '0;
        end else begin
            valid_out <= v_5a;
            sym_out   <= sym_s5_c;
            llr_out   <= llr_s5_c;
            sign_out  <= sgn_s5_c;
        end
    end
endmodule
