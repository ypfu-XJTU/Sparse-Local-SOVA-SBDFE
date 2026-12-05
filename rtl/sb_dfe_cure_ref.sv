// =============================================================================
// RTL #2: Paper 01 Faithful Reproduction — SB-DFE-CURE (sb_dfe_cure_ref.sv)
// Strict, ZERO-STRAWMAN reproduction of Park et al., IEEE TCAS-II May 2026 Fig. 2(b)/3/4:
//   - Shared industrial ffe_bank (N_FFE in {6, 8}) + chip-wide dfe_tap_precomp
//     + zero-mult decisor_9tap base (100% identical to Base and Proposed!)
//   - Primary chain D'_{-16 .. W + K_WIN - 2}: 54 decisors at W=32, K_WIN=7
//   - Single linear secondary chain D''_{-(K_WIN-1) .. W + K_WIN - 2}:
//     EXACTLY 44 secondary 9-tap decisors at W=32, K_WIN=7 (76 at W=64)
//   - EXACTLY 88 integer squarers, SHADOW-PIPELINED 1 cycle behind the decisor
//     chain (faithful to Paper 01 Fig. 4 — zero artificial squarer stall on DFE path!)
//   - HARD_ONLY = 1 (default for fair Hard PPA synthesis): pure 2b/lane hard
//     candidate pipes dp_pipe & ds_pipe (ZERO soft-LLR shift registers!)
//   - HARD_ONLY = 0 (Track-2 Chase evaluation): includes memoryless slicer LLR
//   - Compile-time static window commit indices + deadlock-free top-level ICG
//   - Bit-exact match to sim/fixed_point.py :: run_sb_dfe_cure_ref_fx!
// =============================================================================
module sb_dfe_cure_ref #(
    parameter int W         = 32,
    parameter int N_FFE     = 8,
    parameter int H_LEN     = 16,
    parameter int K_WIN     = 7,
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
    localparam int PRE_PAD  = K_WIN - 1;                   // 6
    localparam int POST_PAD = K_WIN - 1;                   // 6
    localparam int TOT_PRI  = H_LEN + W + POST_PAD;        // 54 at W=32, H=16, K=7
    localparam int SEC_LEN  = PRE_PAD + W + POST_PAD;      // 44 at W=32, K=7 (EXACT Paper 01!)
    localparam int WARM_PRE = H_LEN - PRE_PAD;             // 10
    localparam int N_STG    = TOT_PRI / 2;                 // 27 stages (2 decisors/stage)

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

    // Deadlock-free top-level ICG covering full pipeline occupancy
    logic v_ffe, v_ffe_d1, v_dly_fin;
    logic [N_STG:0] v_pipe_bus;
    logic pipe_busy;
    assign pipe_busy = valid_in | v_ffe_d1 | v_ffe | (|v_pipe_bus) | v_dly_fin | valid_out;

    logic clk_g;
    icg_cell u_icg (.clk_in(clk), .en(pipe_busy), .test_en(1'b0), .clk_out(clk_g));

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) v_ffe_d1 <= 1'b0;
        else        v_ffe_d1 <= valid_in;
    end

    // 1. Shared FFE Front-End (2 cycles)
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

    // 2. 3-Block Rolling Window (true state registers -> hold on v_ffe)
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

    function automatic logic signed [9:0] sym_to_lvl(input logic [1:0] s);
        case (s)
            2'd0: sym_to_lvl = -10'sd96;
            2'd1: sym_to_lvl = -10'sd32;
            2'd2: sym_to_lvl =  10'sd32;
            default: sym_to_lvl = 10'sd96;
        endcase
    endfunction

    // 3. Pipelined Primary (54 dec) + Secondary Chain (44 dec) + Shadow-Pipelined 88 Squarers
    logic                 v_pipe      [0:N_STG];
    logic [TOT_PRI*9-1:0] y_pipe      [0:N_STG];
    logic [17:0]          hp_sym      [0:N_STG];
    logic [17:0]          hs_sym      [0:N_STG];
    logic [3:0]           act_rem     [0:N_STG];

    // Active-window hard candidate outputs (2b/lane each; soft LLR pipes instantiated ONLY when HARD_ONLY==0)
    logic [W*2-1:0]       dp_pipe     [0:N_STG];
    logic [W*2-1:0]       ds_pipe     [0:N_STG];
    logic [W*5-1:0]       lp_pipe     [0:N_STG];
    logic [W-1:0]         sgp_pipe    [0:N_STG];
    logic [W*5-1:0]       ls_pipe     [0:N_STG];
    logic [W-1:0]         sgs_pipe    [0:N_STG];

    // Registered error & control taps feeding 1-cycle shadow squarer/BM pipeline (Paper 01 Fig. 4)
    logic signed [9:0]    ep0_r       [0:N_STG];
    logic signed [9:0]    es0_r       [0:N_STG];
    logic                 det0_r      [0:N_STG];
    logic                 act0_r      [0:N_STG];
    logic                 com0_en_r   [0:N_STG];
    logic signed [9:0]    ep1_r       [0:N_STG];
    logic signed [9:0]    es1_r       [0:N_STG];
    logic                 det1_r      [0:N_STG];
    logic                 act1_r      [0:N_STG];
    logic                 com1_en_r   [0:N_STG];

    logic signed [22:0]   acc_diff    [0:N_STG];
    logic [SEC_LEN-1:0]   sel_pipe    [0:N_STG];

    assign v_pipe[0]      = v_blk_start;
    assign v_pipe_bus[0]  = v_blk_start;
    assign y_pipe[0]      = y_blk_start;
    assign hp_sym[0]      = 18'd0;
    assign hs_sym[0]      = 18'd0;
    assign act_rem[0]     = 4'd0;
    assign dp_pipe[0]     = '0;
    assign ds_pipe[0]     = '0;
    assign lp_pipe[0]     = '0;
    assign sgp_pipe[0]    = '0;
    assign ls_pipe[0]     = '0;
    assign sgs_pipe[0]    = '0;
    assign ep0_r[0]       = 10'sd0;
    assign es0_r[0]       = 10'sd0;
    assign det0_r[0]      = 1'b0;
    assign act0_r[0]      = 1'b0;
    assign com0_en_r[0]   = 1'b0;
    assign ep1_r[0]       = 10'sd0;
    assign es1_r[0]       = 10'sd0;
    assign det1_r[0]      = 1'b0;
    assign act1_r[0]      = 1'b0;
    assign com1_en_r[0]   = 1'b0;
    assign acc_diff[0]    = 23'sd0;
    assign sel_pipe[0]    = '0;

    genvar gs;
    generate
        for (gs = 0; gs < N_STG; gs = gs + 1) begin : gen_p01_stg
            localparam int IDX0     = 2 * gs;
            localparam int IDX1     = 2 * gs + 1;
            localparam logic [8:0] HVLD0 = (IDX0 >= 9) ? 9'h1ff : ((9'd1 << IDX0) - 9'd1);
            localparam logic [8:0] HVLD1 = (IDX1 >= 9) ? 9'h1ff : ((9'd1 << IDX1) - 9'd1);
            localparam bit HAS_SEC0 = (IDX0 >= WARM_PRE);
            localparam bit HAS_SEC1 = (IDX1 >= WARM_PRE);
            localparam int P0       = HAS_SEC0 ? (IDX0 - WARM_PRE) : 0;
            localparam int P1       = HAS_SEC1 ? (IDX1 - WARM_PRE) : 0;
            localparam bit IN_W0    = HAS_SEC0 && (P0 >= PRE_PAD) && (P0 < (PRE_PAD + W));
            localparam int W0_I     = IN_W0 ? (P0 - PRE_PAD) : 0;
            localparam bit IN_W1    = HAS_SEC1 && (P1 >= PRE_PAD) && (P1 < (PRE_PAD + W));
            localparam int W1_I     = IN_W1 ? (P1 - PRE_PAD) : 0;
            localparam bit CAN_COM0 = HAS_SEC0 && (P0 >= (K_WIN - 1));
            localparam int WS0      = CAN_COM0 ? (P0 - (K_WIN - 1)) : 0;
            localparam bit CAN_COM1 = HAS_SEC1 && (P1 >= (K_WIN - 1));
            localparam int WS1      = CAN_COM1 ? (P1 - (K_WIN - 1)) : 0;

            logic signed [8:0] y0, y1, zp0, zp1;
            logic [1:0] sp0, sp1, rp0, rp1;
            logic [3:0] m4p0, m4p1;
            logic [8:0] mrp0, mrp1;
            logic [4:0] l0p0, l1p0, l0p1, l1p1;
            logic [5:0] lpkp0_u, lpkp1_u;
            logic signed [9:0] ep0, ep1;
            logic [6:0] bmp0_u, bmp1_u;

            assign y0 = $signed(y_pipe[gs][IDX0*9 +: 9]);
            assign y1 = $signed(y_pipe[gs][IDX1*9 +: 9]);

            decisor_9tap #(.USE_PWL_BM(1'b0)) u_pdec0 (
                .y_in(y0), .hist_sym(hp_sym[gs]), .hist_valid(HVLD0),
                .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                .z_out(zp0), .sym_out(sp0), .rev_sym_out(rp0), .margin4_out(m4p0),
                .margin_raw_out(mrp0), .l0_out(l0p0), .l1_out(l1p0), .lpack_out(lpkp0_u),
                .err_out(ep0), .bm_pwl_out(bmp0_u)
            );

            logic [17:0] hp_sym_m;
            assign hp_sym_m = {hp_sym[gs][15:0], sp0};

            decisor_9tap #(.USE_PWL_BM(1'b0)) u_pdec1 (
                .y_in(y1), .hist_sym(hp_sym_m), .hist_valid(HVLD1),
                .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                .z_out(zp1), .sym_out(sp1), .rev_sym_out(rp1), .margin4_out(m4p1),
                .margin_raw_out(mrp1), .l0_out(l0p1), .l1_out(l1p1), .lpack_out(lpkp1_u),
                .err_out(ep1), .bm_pwl_out(bmp1_u)
            );

            // Secondary decisor 0 (WARM_PRE = 10 >= 9 -> secondary history is ALWAYS 9'h1ff!)
            logic [17:0]       hs_sym_m;
            logic [3:0]        act_m;
            logic [1:0]        ss0_fin;
            logic [4:0]        ls0_fin;
            logic              sgs0_fin;
            logic signed [9:0] es0_use_c;
            logic              det0_c, act0_c, com0_en_c;

            if (HAS_SEC0) begin : gen_sec0
                logic signed [8:0] zs0_u;
                logic [1:0] ss0_dec, rs0_u;
                logic [3:0] m4s0_u;
                logic [8:0] mrs0_u;
                logic [4:0] l0s0_dec, l1s0_dec, l0s0_t, l1s0_t;
                logic [5:0] lpks0_u;
                logic signed [9:0] es0_dec, es0_det;
                logic [6:0] bms0_u;

                decisor_9tap #(.USE_PWL_BM(1'b0)) u_sdec0 (
                    .y_in(y0), .hist_sym(hs_sym[gs]), .hist_valid(9'h1ff),
                    .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                    .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                    .z_out(zs0_u), .sym_out(ss0_dec), .rev_sym_out(rs0_u), .margin4_out(m4s0_u),
                    .margin_raw_out(mrs0_u), .l0_out(l0s0_dec), .l1_out(l1s0_dec), .lpack_out(lpks0_u),
                    .err_out(es0_dec), .bm_pwl_out(bms0_u)
                );

                always_comb begin
                    det0_c    = (act_rem[gs] == 4'd0) && (P0 <= (PRE_PAD + W - 1)) && (mrp0 < {5'd0, alpha_th_in});
                    act0_c    = (act_rem[gs] != 4'd0);
                    com0_en_c = (!det0_c) && (act_rem[gs] == 4'd1);
                    es0_det   = $signed({{1{zp0[8]}}, zp0}) - sym_to_lvl(rp0);
                    es0_use_c = det0_c ? es0_det : es0_dec;

                    if (det0_c) begin
                        ss0_fin  = rp0;
                        l0s0_t   = l0p0;
                        l1s0_t   = l1p0;
                        hs_sym_m = {hp_sym[gs][15:0], rp0};
                        act_m    = K_WIN[3:0] - 4'd1;
                    end else if (act0_c) begin
                        ss0_fin  = ss0_dec;
                        l0s0_t   = l0s0_dec;
                        l1s0_t   = l1s0_dec;
                        hs_sym_m = {hs_sym[gs][15:0], ss0_dec};
                        act_m    = act_rem[gs] - 4'd1;
                    end else begin
                        ss0_fin  = 2'd0;
                        l0s0_t   = 5'd31;
                        l1s0_t   = 5'd31;
                        hs_sym_m = hs_sym[gs];
                        act_m    = 4'd0;
                    end
                    ls0_fin  = (l0s0_t <= l1s0_t) ? l0s0_t : l1s0_t;
                    sgs0_fin = (l0s0_t <= l1s0_t) ? 1'b0   : 1'b1;
                end
            end else begin : gen_nosec0
                assign hs_sym_m  = hs_sym[gs];
                assign act_m     = 4'd0;
                assign ss0_fin   = 2'd0;
                assign ls0_fin   = 5'd31;
                assign sgs0_fin  = 1'b0;
                assign es0_use_c = 10'sd0;
                assign det0_c    = 1'b0;
                assign act0_c    = 1'b0;
                assign com0_en_c = 1'b0;
            end

            // Secondary decisor 1
            logic [17:0]       hs_sym_n;
            logic [3:0]        act_n;
            logic [1:0]        ss1_fin;
            logic [4:0]        ls1_fin;
            logic              sgs1_fin;
            logic signed [9:0] es1_use_c;
            logic              det1_c, act1_c, com1_en_c;

            if (HAS_SEC1) begin : gen_sec1
                logic signed [8:0] zs1_u;
                logic [1:0] ss1_dec, rs1_u;
                logic [3:0] m4s1_u;
                logic [8:0] mrs1_u;
                logic [4:0] l0s1_dec, l1s1_dec, l0s1_t, l1s1_t;
                logic [5:0] lpks1_u;
                logic signed [9:0] es1_dec, es1_det;
                logic [6:0] bms1_u;

                decisor_9tap #(.USE_PWL_BM(1'b0)) u_sdec1 (
                    .y_in(y1), .hist_sym(hs_sym_m), .hist_valid(9'h1ff),
                    .b_near_in(b_near_in), .b_near_3x_in(b_near_3x),
                    .b_far_in(b_far_in), .b_far_3x_in(b_far_3x), .alpha_th_in(alpha_th_in),
                    .z_out(zs1_u), .sym_out(ss1_dec), .rev_sym_out(rs1_u), .margin4_out(m4s1_u),
                    .margin_raw_out(mrs1_u), .l0_out(l0s1_dec), .l1_out(l1s1_dec), .lpack_out(lpks1_u),
                    .err_out(es1_dec), .bm_pwl_out(bms1_u)
                );

                always_comb begin
                    det1_c    = (act_m == 4'd0) && (P1 <= (PRE_PAD + W - 1)) && (mrp1 < {5'd0, alpha_th_in});
                    act1_c    = (act_m != 4'd0);
                    com1_en_c = (!det1_c) && (act_m == 4'd1);
                    es1_det   = $signed({{1{zp1[8]}}, zp1}) - sym_to_lvl(rp1);
                    es1_use_c = det1_c ? es1_det : es1_dec;

                    if (det1_c) begin
                        ss1_fin  = rp1;
                        l0s1_t   = l0p1;
                        l1s1_t   = l1p1;
                        hs_sym_n = {hp_sym_m[15:0], rp1};
                        act_n    = K_WIN[3:0] - 4'd1;
                    end else if (act1_c) begin
                        ss1_fin  = ss1_dec;
                        l0s1_t   = l0s1_dec;
                        l1s1_t   = l1s1_dec;
                        hs_sym_n = {hs_sym_m[15:0], ss1_dec};
                        act_n    = act_m - 4'd1;
                    end else begin
                        ss1_fin  = 2'd0;
                        l0s1_t   = 5'd31;
                        l1s1_t   = 5'd31;
                        hs_sym_n = hs_sym_m;
                        act_n    = 4'd0;
                    end
                    ls1_fin  = (l0s1_t <= l1s1_t) ? l0s1_t : l1s1_t;
                    sgs1_fin = (l0s1_t <= l1s1_t) ? 1'b0   : 1'b1;
                end
            end else begin : gen_nosec1
                assign hs_sym_n  = hs_sym_m;
                assign act_n     = 4'd0;
                assign ss1_fin   = 2'd0;
                assign ls1_fin   = 5'd31;
                assign sgs1_fin  = 1'b0;
                assign es1_use_c = 10'sd0;
                assign det1_c    = 1'b0;
                assign act1_c    = 1'b0;
                assign com1_en_c = 1'b0;
            end

            assign v_pipe_bus[gs+1] = v_pipe[gs+1];

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_pipe[gs+1]    <= 1'b0;
                    y_pipe[gs+1]    <= '0;
                    hp_sym[gs+1]    <= 18'd0;
                    hs_sym[gs+1]    <= 18'd0;
                    act_rem[gs+1]   <= 4'd0;
                    dp_pipe[gs+1]   <= '0;
                    ds_pipe[gs+1]   <= '0;
                    ep0_r[gs+1]     <= 10'sd0;
                    es0_r[gs+1]     <= 10'sd0;
                    det0_r[gs+1]    <= 1'b0;
                    act0_r[gs+1]    <= 1'b0;
                    com0_en_r[gs+1] <= 1'b0;
                    ep1_r[gs+1]     <= 10'sd0;
                    es1_r[gs+1]     <= 10'sd0;
                    det1_r[gs+1]    <= 1'b0;
                    act1_r[gs+1]    <= 1'b0;
                    com1_en_r[gs+1] <= 1'b0;
                end else begin
                    v_pipe[gs+1]    <= v_pipe[gs];
                    y_pipe[gs+1]    <= y_pipe[gs];
                    hp_sym[gs+1]    <= {hp_sym_m[15:0], sp1};
                    hs_sym[gs+1]    <= hs_sym_n;
                    act_rem[gs+1]   <= act_n;
                    dp_pipe[gs+1]   <= dp_pipe[gs];
                    ds_pipe[gs+1]   <= ds_pipe[gs];
                    ep0_r[gs+1]     <= ep0;
                    es0_r[gs+1]     <= es0_use_c;
                    det0_r[gs+1]    <= det0_c;
                    act0_r[gs+1]    <= act0_c;
                    com0_en_r[gs+1] <= com0_en_c;
                    ep1_r[gs+1]     <= ep1;
                    es1_r[gs+1]     <= es1_use_c;
                    det1_r[gs+1]    <= det1_c;
                    act1_r[gs+1]    <= act1_c;
                    com1_en_r[gs+1] <= com1_en_c;

                    if (IN_W0) begin
                        dp_pipe[gs+1][W0_I*2 +: 2] <= sp0;
                        ds_pipe[gs+1][W0_I*2 +: 2] <= ss0_fin;
                    end
                    if (IN_W1) begin
                        dp_pipe[gs+1][W1_I*2 +: 2] <= sp1;
                        ds_pipe[gs+1][W1_I*2 +: 2] <= ss1_fin;
                    end
                end
            end

            if (!HARD_ONLY) begin : gen_soft_pipe
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        lp_pipe[gs+1]  <= '0;
                        sgp_pipe[gs+1] <= '0;
                        ls_pipe[gs+1]  <= '0;
                        sgs_pipe[gs+1] <= '0;
                    end else begin
                        lp_pipe[gs+1]  <= lp_pipe[gs];
                        sgp_pipe[gs+1] <= sgp_pipe[gs];
                        ls_pipe[gs+1]  <= ls_pipe[gs];
                        sgs_pipe[gs+1] <= sgs_pipe[gs];
                        if (IN_W0) begin
                            lp_pipe[gs+1][W0_I*5 +: 5] <= (l0p0 <= l1p0) ? l0p0 : l1p0;
                            sgp_pipe[gs+1][W0_I]       <= (l0p0 <= l1p0) ? 1'b0 : 1'b1;
                            ls_pipe[gs+1][W0_I*5 +: 5] <= ls0_fin;
                            sgs_pipe[gs+1][W0_I]       <= sgs0_fin;
                        end
                        if (IN_W1) begin
                            lp_pipe[gs+1][W1_I*5 +: 5] <= (l0p1 <= l1p1) ? l0p1 : l1p1;
                            sgp_pipe[gs+1][W1_I]       <= (l0p1 <= l1p1) ? 1'b0 : 1'b1;
                            ls_pipe[gs+1][W1_I*5 +: 5] <= ls1_fin;
                            sgs_pipe[gs+1][W1_I]       <= sgs1_fin;
                        end
                    end
                end
            end else begin : gen_hard_only
                assign lp_pipe[gs+1]  = '0;
                assign sgp_pipe[gs+1] = '0;
                assign ls_pipe[gs+1]  = '0;
                assign sgs_pipe[gs+1] = '0;
            end

            // 1-Cycle Shadow-Pipelined Squarers (88 total) & 23-bit BM Accumulator
            // Completely decoupled from u_pdec/u_sdec critical path!
            logic signed [19:0] sq_p0, sq_s0, sq_p1, sq_s1;
            logic signed [22:0] dbm0, dbm1, acc_m, acc_n;
            logic               com0_fire, com1_fire;

            always_comb begin
                sq_p0 = 20'sd0; sq_s0 = 20'sd0; dbm0 = 23'sd0;
                sq_p1 = 20'sd0; sq_s1 = 20'sd0; dbm1 = 23'sd0;
                acc_m = acc_diff[gs];
                acc_n = acc_diff[gs];
                com0_fire = 1'b0;
                com1_fire = 1'b0;

                if (HAS_SEC0) begin
                    sq_p0 = ep0_r[gs+1] * ep0_r[gs+1];
                    sq_s0 = es0_r[gs+1] * es0_r[gs+1];
                    dbm0  = $signed({{3{sq_p0[19]}}, sq_p0}) - $signed({{3{sq_s0[19]}}, sq_s0});
                    if (det0_r[gs+1]) begin
                        acc_m = dbm0;
                    end else if (act0_r[gs+1]) begin
                        acc_m = acc_diff[gs] + dbm0;
                    end
                    com0_fire = com0_en_r[gs+1] && (acc_m > 23'sd0);
                end

                acc_n = acc_m;
                if (HAS_SEC1) begin
                    sq_p1 = ep1_r[gs+1] * ep1_r[gs+1];
                    sq_s1 = es1_r[gs+1] * es1_r[gs+1];
                    dbm1  = $signed({{3{sq_p1[19]}}, sq_p1}) - $signed({{3{sq_s1[19]}}, sq_s1});
                    if (det1_r[gs+1]) begin
                        acc_n = dbm1;
                    end else if (act1_r[gs+1]) begin
                        acc_n = acc_m + dbm1;
                    end
                    com1_fire = com1_en_r[gs+1] && (acc_n > 23'sd0);
                end
            end

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    acc_diff[gs+1] <= 23'sd0;
                    sel_pipe[gs+1] <= '0;
                end else begin
                    acc_diff[gs+1] <= acc_n;
                    sel_pipe[gs+1] <= sel_pipe[gs];
                    // Compile-time static commit slices (ZERO dynamic decoders!)
                    if (CAN_COM0 && com0_fire) begin
                        sel_pipe[gs+1][WS0 +: K_WIN] <= {K_WIN{1'b1}};
                    end
                    if (CAN_COM1 && com1_fire) begin
                        sel_pipe[gs+1][WS1 +: K_WIN] <= {K_WIN{1'b1}};
                    end
                end
            end
        end
    endgenerate

    // 1-cycle alignment register matching the 1-cycle shadow squarer pipeline
    logic [W*2-1:0] dp_fin, ds_fin;
    logic [W*5-1:0] lp_fin, ls_fin;
    logic [W-1:0]   sgp_fin, sgs_fin;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_dly_fin <= 1'b0;
            dp_fin    <= '0;
            ds_fin    <= '0;
        end else begin
            v_dly_fin <= v_pipe[N_STG];
            dp_fin    <= dp_pipe[N_STG];
            ds_fin    <= ds_pipe[N_STG];
        end
    end

    generate
        if (!HARD_ONLY) begin : gen_soft_fin
            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    lp_fin  <= '0;
                    sgp_fin <= '0;
                    ls_fin  <= '0;
                    sgs_fin <= '0;
                end else begin
                    lp_fin  <= lp_pipe[N_STG];
                    sgp_fin <= sgp_pipe[N_STG];
                    ls_fin  <= ls_pipe[N_STG];
                    sgs_fin <= sgs_pipe[N_STG];
                end
            end
        end else begin : gen_hard_fin
            assign lp_fin  = '0;
            assign sgp_fin = '0;
            assign ls_fin  = '0;
            assign sgs_fin = '0;
        end
    endgenerate

    // 4. Final Output Selection Register (W active lanes)
    integer j;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            valid_out <= 1'b0;
            sym_out   <= '0;
        end else begin
            valid_out <= v_dly_fin;
            for (j = 0; j < W; j = j + 1) begin
                if (sel_pipe[N_STG][PRE_PAD + j]) begin
                    sym_out[j*2 +: 2] <= ds_fin[j*2 +: 2];
                end else begin
                    sym_out[j*2 +: 2] <= dp_fin[j*2 +: 2];
                end
            end
        end
    end

    generate
        if (!HARD_ONLY) begin : gen_soft_out
            integer js;
            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    llr_out  <= '0;
                    sign_out <= '0;
                end else begin
                    for (js = 0; js < W; js = js + 1) begin
                        if (sel_pipe[N_STG][PRE_PAD + js]) begin
                            llr_out[js*5 +: 5] <= ls_fin[js*5 +: 5];
                            sign_out[js]       <= sgs_fin[js];
                        end else begin
                            llr_out[js*5 +: 5] <= lp_fin[js*5 +: 5];
                            sign_out[js]       <= sgp_fin[js];
                        end
                    end
                end
            end
        end else begin : gen_hard_out
            assign llr_out  = '0;
            assign sign_out = '0;
        end
    endgenerate
endmodule
