// =============================================================================
// RTL #3: Zero-Strawman Industrial 15-FFE + 4-State Sliding-Block Max-Log-MAP SOVA
// (mlsd_sova_ref.sv)
// Bit-exact match to sim/fixed_point.py :: run_4state_sova_ref_fx
//   - Shared ffe_bank (N_FFE = 15, 10b Q1.9 taps -> 9b Q4.5 y_ffe)
//   - Sliding block span = H_PRE (8) + W (32) + H_POST (8) = 48 steps
//   - ZERO-SQUARER Linear Branch Metric Unit (cancels common y_t^2 across all 16
//     branches: (y_t - c)^2 - y_t^2 = c^2 - 2*lvl*y_t - 2*alpha*lvl_prev*y_t;
//     16 chip-wide static constants K[sp,sc] + 1-cycle pre-pipelined 6b*9b ay_t)
//   - Parallel Forward (39 stages) & Backward (39 stages) 4-state ACS with
//     10-bit saturated min-normalization [0..1023] (zero multiplier in ACS loop!)
//   - Exact bit-level Max-Log-MAP soft output: 2b sym + 5b LLR [0..31] + 1b sign
//   - Deadlock-free top-level ICG covering full pipeline occupancy
// =============================================================================
module mlsd_sova_ref #(
    parameter int W      = 32,
    parameter int N_FFE  = 15,
    parameter int H_PRE  = 8,
    parameter int H_POST = 8
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    valid_in,
    input  logic [W*7-1:0]          x_adc_in,
    input  logic [N_FFE*10-1:0]     w_ffe_in,
    input  logic [4*7-1:0]          b_near_in,
    input  logic [5*4-1:0]          b_far_in,
    input  logic [6:0]              alpha_sova_in, // unsigned Q1.6 PR1 tap (0..63)
    input  logic [3:0]              alpha_th_in,
    output logic                    valid_out,
    output logic [W*2-1:0]          sym_out,
    output logic [W*5-1:0]          llr_out,
    output logic [W-1:0]            sign_out
);
    localparam int SPAN    = H_PRE + W + H_POST; // 48
    localparam int N_RECUR = H_PRE + W - 1;      // 39 forward & 39 backward ACS stages

    logic unused_dfe;
    assign unused_dfe = (^b_near_in) ^ (^b_far_in) ^ (^alpha_th_in);

    // Deadlock-free top-level ICG covering full pipeline occupancy
    logic v_ffe, v_ffe_d1, v_b0, v_m1;
    logic [N_RECUR:0] v_pipe_bus;
    logic pipe_busy;
    assign pipe_busy = valid_in | v_ffe_d1 | v_ffe | v_b0 | (|v_pipe_bus) | v_m1 | valid_out;

    logic clk_g;
    icg_cell u_icg (.clk_in(clk), .en(pipe_busy), .test_en(1'b0), .clk_out(clk_g));

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) v_ffe_d1 <= 1'b0;
        else        v_ffe_d1 <= valid_in;
    end

    // 1. Shared 15-Tap FFE Front-End (2 cycles)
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

    // 2. 3-Block Rolling Window assembling SPAN = 48 samples (prev[8], cur[32], next[8])
    logic [W*9-1:0]     y_cur_r;
    logic [H_PRE*9-1:0] y_prev_tail_r;
    logic               v_cur_r;

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            y_cur_r       <= '0;
            y_prev_tail_r <= '0;
            v_cur_r       <= 1'b0;
        end else if (v_ffe) begin
            y_prev_tail_r <= y_cur_r[(W - H_PRE)*9 +: H_PRE*9];
            y_cur_r       <= y_ffe;
            v_cur_r       <= 1'b1;
        end
    end

    logic              v_blk_start;
    logic [SPAN*9-1:0] y_blk_start;
    assign v_blk_start = v_ffe & v_cur_r;
    assign y_blk_start = {y_ffe[0 +: H_POST*9], y_cur_r, y_prev_tail_r};

    // 3. Chip-Wide Static Precomputation of 16 Branch Offset Constants K[sp, sc]
    //    K[sp, sc] = 4096 + ((c_q6^2 + 32) >> 6), where c_q6 = 2*lvl[sc] + alpha_q6*(2*sp-3)
    logic [16*13-1:0] k_const_bus;
    integer sp_k, sc_k;
    logic signed [9:0]  lv2_k [0:3];
    logic signed [3:0]  mp_k  [0:3];
    logic signed [9:0]  aq_s;
    logic signed [10:0] cq6;
    logic signed [21:0] csq;
    logic [12:0]        kv;
    always_comb begin
        aq_s     = $signed({3'b0, alpha_sova_in});
        lv2_k[0] = -10'sd192;
        lv2_k[1] = -10'sd64;
        lv2_k[2] =  10'sd64;
        lv2_k[3] =  10'sd192;
        mp_k[0]  = -4'sd3;
        mp_k[1]  = -4'sd1;
        mp_k[2]  =  4'sd1;
        mp_k[3]  =  4'sd3;
        cq6      = '0;
        csq      = '0;
        kv       = '0;
        for (sp_k = 0; sp_k < 4; sp_k = sp_k + 1) begin
            for (sc_k = 0; sc_k < 4; sc_k = sc_k + 1) begin
                cq6 = $signed({lv2_k[sc_k][9], lv2_k[sc_k]}) + $signed(aq_s * mp_k[sp_k]);
                csq = (cq6 * cq6) + 22'sd32;
                kv  = 13'd4096 + csq[18:6];
                k_const_bus[(sp_k*4 + sc_k)*13 +: 13] = kv;
            end
        end
    end

    // Helper A: Pre-compute 4 linear sample terms {y12[12:0], y4[10:0], p3[12:0], p1[10:0]} (48 bits)
    // Uses ONLY ONE 7b x 9b signed multiplier (alpha_q6 * y_s) + 2 adders per sample!
    function automatic logic [47:0] calc_lin_terms(
        input logic signed [8:0] y_s,
        input logic [6:0]        alpha_u
    );
        logic signed [10:0] y4;
        logic signed [12:0] y12;
        logic signed [16:0] ay;
        logic signed [18:0] ay3;
        logic signed [10:0] p1;
        logic signed [12:0] p3;
        begin
            y4  = $signed({y_s, 2'b00});
            y12 = $signed({{2{y4[10]}}, y4}) + $signed({y_s[8], y_s, 3'b000});
            ay  = $signed({1'b0, alpha_u}) * y_s;
            ay3 = $signed({{2{ay[16]}}, ay}) + $signed({ay[16], ay, 1'b0});
            p1  = ay[14:4];
            p3  = ay3[16:4];
            calc_lin_terms = {y12, y4, p3, p1};
        end
    endfunction

    // Helper B: Pure adder assembly of 16 unsigned 14-bit branch metrics [266..12450] (ZERO multipliers!)
    function automatic logic [16*14-1:0] assemble_bm16(
        input logic [47:0]      lt,
        input logic [16*13-1:0] k_bus
    );
        logic signed [12:0] y12, p3;
        logic signed [10:0] y4, p1;
        logic signed [13:0] tc [0:3];
        logic signed [13:0] tp [0:3];
        logic signed [14:0] kv_s, sum_s;
        integer sp, sc;
        begin
            p1  = $signed(lt[0  +: 11]);
            p3  = $signed(lt[11 +: 13]);
            y4  = $signed(lt[24 +: 11]);
            y12 = $signed(lt[35 +: 13]);

            tc[0] =  $signed({y12[12], y12});
            tc[1] =  $signed({{3{y4[10]}}, y4});
            tc[2] = -$signed({{3{y4[10]}}, y4});
            tc[3] = -$signed({y12[12], y12});

            tp[0] =  $signed({p3[12], p3});
            tp[1] =  $signed({{3{p1[10]}}, p1});
            tp[2] = -$signed({{3{p1[10]}}, p1});
            tp[3] = -$signed({p3[12], p3});

            for (sp = 0; sp < 4; sp = sp + 1) begin
                for (sc = 0; sc < 4; sc = sc + 1) begin
                    kv_s  = $signed({2'b00, k_bus[(sp*4 + sc)*13 +: 13]});
                    sum_s = kv_s + $signed({tc[sc][13], tc[sc]}) + $signed({tp[sp][13], tp[sp]});
                    assemble_bm16[(sp*4 + sc)*14 +: 14] = sum_s[13:0];
                end
            end
        end
    endfunction

    // Helper C: 1-step 4-state ACS + 10-bit saturated min-normalization [0..1023]
    function automatic logic [4*10-1:0] acs4_step_10b(
        input logic [4*10-1:0]  prev_m,
        input logic [16*14-1:0] bm16,
        input logic             is_bwd
    );
        logic [9:0]  pm   [0:3];
        logic [14:0] cand, best [0:3], mn, diff;
        logic [13:0] bmv;
        integer s_out, s_in;
        begin
            for (s_in = 0; s_in < 4; s_in = s_in + 1) begin
                pm[s_in] = prev_m[s_in*10 +: 10];
            end
            mn = 15'h7fff;
            for (s_out = 0; s_out < 4; s_out = s_out + 1) begin
                best[s_out] = 15'h7fff;
                for (s_in = 0; s_in < 4; s_in = s_in + 1) begin
                    bmv  = is_bwd ? bm16[(s_out*4 + s_in)*14 +: 14]
                                  : bm16[(s_in*4  + s_out)*14 +: 14];
                    cand = {5'b0, pm[s_in]} + {1'b0, bmv};
                    if (cand < best[s_out]) begin
                        best[s_out] = cand;
                    end
                end
                if (best[s_out] < mn) begin
                    mn = best[s_out];
                end
            end
            for (s_out = 0; s_out < 4; s_out = s_out + 1) begin
                diff = best[s_out] - mn;
                acs4_step_10b[s_out*10 +: 10] = (diff > 15'd1023) ? 10'd1023 : diff[9:0];
            end
        end
    endfunction

    // 4. Stage B0: 1-Cycle Pre-Decode of Step-0 Linear Terms (isolates multiplier from ACS!)
    logic [SPAN*9-1:0] y_b0;
    logic [47:0]       lt_f_b0, lt_b_b0;
    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_b0    <= 1'b0;
            y_b0    <= '0;
            lt_f_b0 <= '0;
            lt_b_b0 <= '0;
        end else begin
            v_b0    <= v_blk_start;
            y_b0    <= y_blk_start;
            lt_f_b0 <= calc_lin_terms($signed(y_blk_start[0*9 +: 9]), alpha_sova_in);
            lt_b_b0 <= calc_lin_terms($signed(y_blk_start[(SPAN-1)*9 +: 9]), alpha_sova_in);
        end
    end

    // 5. Pipelined Forward & Backward 4-State Trellis Recursions (N_RECUR = 39 stages)
    //    Each stage runs pure-adder BM assembly + 10-bit ACS on pre-decoded lt_f/lt_b,
    //    while pre-decoding the NEXT stage's (yf_nxt, yb_nxt) in parallel!
    logic               v_pipe     [0:N_RECUR];
    logic [SPAN*9-1:0]  y_pipe     [0:N_RECUR];
    logic [47:0]        lt_f_pipe  [0:N_RECUR-1];
    logic [47:0]        lt_b_pipe  [0:N_RECUR-1];
    logic [4*10-1:0]    fwd_cur    [0:N_RECUR];
    logic [4*10-1:0]    bwd_cur    [0:N_RECUR];
    logic [W*4*10-1:0]  fwd_store  [0:N_RECUR]; // 10-bit normalized fwd[H_PRE .. H_PRE+W-1]
    logic [W*4*10-1:0]  bwd_store  [0:N_RECUR]; // 10-bit normalized bwd[H_PRE+1 .. H_PRE+W]
    logic [W*48-1:0]    lt_marg_r;              // pre-decoded linear terms for Stage M1

    assign v_pipe[0]     = v_b0;
    assign v_pipe_bus[0] = v_b0;
    assign y_pipe[0]     = y_b0;
    assign lt_f_pipe[0]  = lt_f_b0;
    assign lt_b_pipe[0]  = lt_b_b0;
    assign fwd_cur[0]    = 40'd0;
    assign bwd_cur[0]    = 40'd0;
    assign fwd_store[0]  = '0;
    assign bwd_store[0]  = '0;

    genvar gs;
    generate
        for (gs = 0; gs < N_RECUR; gs = gs + 1) begin : gen_sova_stg
            localparam int T_FWD    = gs;
            localparam int T_BWD    = SPAN - 1 - gs;
            localparam bit SAVE_FWD = ((T_FWD + 1) >= H_PRE) && ((T_FWD + 1) < (H_PRE + W));
            localparam int FWD_J    = SAVE_FWD ? ((T_FWD + 1) - H_PRE) : 0;
            localparam bit SAVE_BWD = (T_BWD >= (H_PRE + 1)) && (T_BWD <= (H_PRE + W));
            localparam int BWD_J    = SAVE_BWD ? (T_BWD - (H_PRE + 1)) : 0;

            logic [16*14-1:0] bm_f, bm_b;
            logic [4*10-1:0]  fwd_next, bwd_next;

            assign bm_f     = assemble_bm16(lt_f_pipe[gs], k_const_bus);
            assign bm_b     = assemble_bm16(lt_b_pipe[gs], k_const_bus);
            assign fwd_next = acs4_step_10b(fwd_cur[gs], bm_f, 1'b0);
            assign bwd_next = acs4_step_10b(bwd_cur[gs], bm_b, 1'b1);
            assign v_pipe_bus[gs+1] = v_pipe[gs+1];

            if (gs < N_RECUR - 1) begin : gen_nxt_lt
                localparam int T_FWD_NXT = gs + 1;
                localparam int T_BWD_NXT = SPAN - 1 - (gs + 1);
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        lt_f_pipe[gs+1] <= '0;
                        lt_b_pipe[gs+1] <= '0;
                    end else begin
                        lt_f_pipe[gs+1] <= calc_lin_terms($signed(y_pipe[gs][T_FWD_NXT*9 +: 9]), alpha_sova_in);
                        lt_b_pipe[gs+1] <= calc_lin_terms($signed(y_pipe[gs][T_BWD_NXT*9 +: 9]), alpha_sova_in);
                    end
                end
            end else begin : gen_marg_lt
                genvar gm0;
                for (gm0 = 0; gm0 < W; gm0 = gm0 + 1) begin : gen_lt_w
                    always_ff @(posedge clk_g or negedge rst_n) begin
                        if (!rst_n) begin
                            lt_marg_r[gm0*48 +: 48] <= '0;
                        end else begin
                            lt_marg_r[gm0*48 +: 48] <= calc_lin_terms($signed(y_pipe[gs][(H_PRE + gm0)*9 +: 9]), alpha_sova_in);
                        end
                    end
                end
            end

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_pipe[gs+1]    <= 1'b0;
                    y_pipe[gs+1]    <= '0;
                    fwd_cur[gs+1]   <= 40'd0;
                    bwd_cur[gs+1]   <= 40'd0;
                    fwd_store[gs+1] <= '0;
                    bwd_store[gs+1] <= '0;
                end else begin
                    v_pipe[gs+1]    <= v_pipe[gs];
                    y_pipe[gs+1]    <= y_pipe[gs];
                    fwd_cur[gs+1]   <= fwd_next;
                    bwd_cur[gs+1]   <= bwd_next;
                    fwd_store[gs+1] <= fwd_store[gs];
                    bwd_store[gs+1] <= bwd_store[gs];

                    if (SAVE_FWD) begin
                        fwd_store[gs+1][FWD_J*40 +: 40] <= fwd_next;
                    end
                    if (SAVE_BWD) begin
                        bwd_store[gs+1][BWD_J*40 +: 40] <= bwd_next;
                    end
                end
            end
        end
    endgenerate

    // Unused y_pipe[N_RECUR] sink (all 32 active samples were pre-decoded into lt_marg_r in stage N_RECUR-1!)
    logic unused_yp_end;
    assign unused_yp_end = ^y_pipe[N_RECUR];

    // 6. Final Marginalization & Max-Log-MAP Bit-LLR Extraction (2 stages, ZERO multipliers!)
    logic [W*4*15-1:0] smin_m1;

    genvar gj;
    generate
        for (gj = 0; gj < W; gj = gj + 1) begin : gen_marg
            logic [16*14-1:0] bmj;
            logic [4*10-1:0]  fj, bj;
            logic [14:0]      sm_c [0:3];

            assign bmj = assemble_bm16(lt_marg_r[gj*48 +: 48], k_const_bus);
            assign fj  = fwd_store[N_RECUR][gj*40 +: 40];
            assign bj  = bwd_store[N_RECUR][gj*40 +: 40];

            integer sc_m, sp_m;
            logic [14:0] best_v_m, mv_m;
            always_comb begin
                best_v_m = 15'h7fff;
                mv_m     = 15'd0;
                for (sc_m = 0; sc_m < 4; sc_m = sc_m + 1) begin
                    best_v_m = 15'h7fff;
                    for (sp_m = 0; sp_m < 4; sp_m = sp_m + 1) begin
                        mv_m = {5'b0, fj[sp_m*10 +: 10]}
                             + {1'b0, bmj[(sp_m*4 + sc_m)*14 +: 14]}
                             + {5'b0, bj[sc_m*10 +: 10]};
                        if (mv_m < best_v_m) begin
                            best_v_m = mv_m;
                        end
                    end
                    sm_c[sc_m] = best_v_m;
                end
            end

            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    smin_m1[gj*60 +: 60] <= 60'd0;
                end else begin
                    smin_m1[gj*60 + 0  +: 15] <= sm_c[0];
                    smin_m1[gj*60 + 15 +: 15] <= sm_c[1];
                    smin_m1[gj*60 + 30 +: 15] <= sm_c[2];
                    smin_m1[gj*60 + 45 +: 15] <= sm_c[3];
                end
            end
        end
    endgenerate

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_m1 <= 1'b0;
        end else begin
            v_m1 <= v_pipe[N_RECUR];
        end
    end

    // Stage M2: Hard decision + 5-bit LLR + 1-bit sign output register
    logic [W*2-1:0] sym_m2_c;
    logic [W*5-1:0] llr_m2_c;
    logic [W-1:0]   sgn_m2_c;

    genvar gm;
    generate
        for (gm = 0; gm < W; gm = gm + 1) begin : gen_m2
            logic [14:0] s0, s1, s2, s3, bv;
            logic [14:0] mb00, mb01, d0, mb10, mb11, d1;
            logic [1:0]  bs;
            logic [10:0] l0s, l1s;
            logic [4:0]  l0_5, l1_5;

            always_comb begin
                s0 = smin_m1[gm*60 + 0  +: 15];
                s1 = smin_m1[gm*60 + 15 +: 15];
                s2 = smin_m1[gm*60 + 30 +: 15];
                s3 = smin_m1[gm*60 + 45 +: 15];

                bs = 2'd0; bv = s0;
                if (s1 < bv) begin bv = s1; bs = 2'd1; end
                if (s2 < bv) begin bv = s2; bs = 2'd2; end
                if (s3 < bv) begin bv = s3; bs = 2'd3; end

                mb00 = (s0 <= s1) ? s0 : s1;
                mb01 = (s2 <= s3) ? s2 : s3;
                d0   = (mb01 >= mb00) ? (mb01 - mb00) : (mb00 - mb01);

                mb10 = (s0 <= s3) ? s0 : s3;
                mb11 = (s1 <= s2) ? s1 : s2;
                d1   = (mb11 >= mb10) ? (mb11 - mb10) : (mb10 - mb11);

                l0s  = d0[14:4];
                l1s  = d1[14:4];
                l0_5 = (l0s > 11'd31) ? 5'd31 : l0s[4:0];
                l1_5 = (l1s > 11'd31) ? 5'd31 : l1s[4:0];

                sym_m2_c[gm*2 +: 2] = bs;
                if (l0_5 <= l1_5) begin
                    llr_m2_c[gm*5 +: 5] = l0_5;
                    sgn_m2_c[gm]        = 1'b0;
                end else begin
                    llr_m2_c[gm*5 +: 5] = l1_5;
                    sgn_m2_c[gm]        = 1'b1;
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
            valid_out <= v_m1;
            sym_out   <= sym_m2_c;
            llr_out   <= llr_m2_c;
            sign_out  <= sgn_m2_c;
        end
    end
endmodule
