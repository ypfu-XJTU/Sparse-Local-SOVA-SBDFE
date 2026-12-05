// =============================================================================
// RTL #3: Clean Zero-Bloat 15-FFE + 4-State Sliding-Block Max-Log-MAP SOVA
// (mlsd_sova_ref.sv)
// Bit-exact match to sim/fixed_point.py :: run_4state_sova_ref_fx
//   - Shared ffe_bank (N_FFE = 15, 10b Q1.9 taps -> 9b Q4.5 y_ffe)
//   - Sliding block span = H_PRE (8) + W (32) + H_POST (8) = 48 steps
//   - Registered quasi-static alpha_r -> k_const_r using 8 symmetric pure-LUT
//     shift-add squares (ZERO DSPs on FPGA, ZERO combinational alpha port path
//     into ACS stages — 100% symmetric Vivado & Synopsys DC timing!)
//   - EXACTLY 48 shared 7b x 9b linear multipliers across SPAN = 48 (1 per
//     sample, down from 110 -> -56.4% multipliers!) with triangular ay_store
//   - Balanced 2-level binary min-tree in 4-state 10-bit ACS + min-norm
//   - On-the-fly marginalization for lanes j = 1..30 reusing bm_f / bm_b
//     (deletes 30/32 Stage-M1 BM units + triangular-pruned fwd/bwd/y pipes!)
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
    localparam int HALF_W  = W / 2;              // 16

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

    // 3. Registered Quasi-Static Alpha -> 16 Branch Offset Constants K[sp, sc]
    //    Exploits odd symmetry cq6(3-sp, 3-sc) = -cq6(sp, sc) -> ONLY 8 pure shift-add
    //    unsigned 10b squares -> ZERO DSPs on FPGA & ZERO port-to-ACS timing path in DC!
    //    Settles in 2 cycles after reset (2 cycles BEFORE first block reaches gen_sova_stg[0]!).
    function automatic logic [19:0] sq_u10_nodsp(input logic [9:0] x);
        logic [19:0] acc;
        integer bi;
        begin
            acc = 20'd0;
            for (bi = 0; bi < 10; bi = bi + 1) begin
                if (x[bi]) acc = acc + ({10'd0, x} << bi);
            end
            sq_u10_nodsp = acc;
        end
    endfunction

    logic [6:0]       alpha_r;
    logic [16*13-1:0] k_const_c;
    (* max_fanout = 64 *) logic [16*13-1:0] k_const_r;

    integer sp_k, sc_k;
    logic signed [9:0]  lv2_k [0:3];
    logic signed [3:0]  mp_k  [0:1];
    logic signed [10:0] cq6, am_s;
    logic [9:0]         abs_cq6;
    logic [20:0]        csq_u;
    logic [12:0]        kv;
    always_comb begin
        lv2_k[0] = -10'sd192;
        lv2_k[1] = -10'sd64;
        lv2_k[2] =  10'sd64;
        lv2_k[3] =  10'sd192;
        mp_k[0]  = -4'sd3;
        mp_k[1]  = -4'sd1;
        k_const_c = '0;
        cq6 = '0; am_s = '0; abs_cq6 = '0; csq_u = '0; kv = '0;
        for (sp_k = 0; sp_k < 2; sp_k = sp_k + 1) begin
            am_s = (sp_k == 0) ? -($signed({4'd0, alpha_r}) + ($signed({4'd0, alpha_r}) <<< 1))
                               : -($signed({4'd0, alpha_r}));
            for (sc_k = 0; sc_k < 4; sc_k = sc_k + 1) begin
                cq6     = $signed({lv2_k[sc_k][9], lv2_k[sc_k]}) + am_s;
                abs_cq6 = cq6[10] ? (~cq6[9:0] + 10'd1) : cq6[9:0];
                csq_u   = {1'b0, sq_u10_nodsp(abs_cq6)} + 21'd32;
                kv      = 13'd4096 + csq_u[18:6];
                k_const_c[(sp_k*4 + sc_k)*13 +: 13]           = kv;
                k_const_c[((3 - sp_k)*4 + (3 - sc_k))*13 +: 13] = kv;
            end
        end
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            alpha_r   <= 7'd0;
            k_const_r <= '0;
        end else begin
            alpha_r   <= alpha_sova_in;
            k_const_r <= k_const_c;
        end
    end

    // Helper A1: Single 7b x 9b signed multiplier (called EXACTLY ONCE per sample = 48 total!)
    function automatic logic signed [15:0] mul_ay(
        input logic signed [8:0] y_s,
        input logic [6:0]        alpha_u
    );
        logic signed [16:0] prod;
        begin
            prod   = $signed({1'b0, alpha_u}) * y_s;
            mul_ay = prod[15:0];
        end
    endfunction

    // Helper A2: Pure 2-adder assembly of {y12[12:0], y4[10:0], p3[12:0], p1[10:0]} (ZERO multipliers!)
    function automatic logic [47:0] lt_from_y_ay(
        input logic signed [8:0]  y_s,
        input logic signed [15:0] ay16
    );
        logic signed [10:0] y4, p1;
        logic signed [12:0] y12, p3;
        logic signed [16:0] ay17;
        logic signed [18:0] ay3;
        begin
            y4   = $signed({y_s, 2'b00});
            y12  = $signed({{2{y4[10]}}, y4}) + $signed({y_s[8], y_s, 3'b000});
            ay17 = $signed({ay16[15], ay16});
            ay3  = $signed({{2{ay17[16]}}, ay17}) + $signed({ay17[16], ay17, 1'b0});
            p1   = ay17[14:4];
            p3   = ay3[16:4];
            lt_from_y_ay = {y12, y4, p3, p1};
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

    function automatic logic [14:0] min2_u15(input logic [14:0] a, input logic [14:0] b);
        min2_u15 = (a <= b) ? a : b;
    endfunction

    // Helper C: 1-step 4-state ACS + 10-bit saturated min-normalization with balanced binary min-trees
    function automatic logic [4*10-1:0] acs4_step_10b(
        input logic [4*10-1:0]  prev_m,
        input logic [16*14-1:0] bm16,
        input logic             is_bwd
    );
        logic [9:0]  pm   [0:3];
        logic [14:0] c0, c1, c2, c3, best [0:3], mn, diff;
        logic [13:0] b0, b1, b2, b3;
        integer s_out, s_in;
        begin
            for (s_in = 0; s_in < 4; s_in = s_in + 1) pm[s_in] = prev_m[s_in*10 +: 10];
            for (s_out = 0; s_out < 4; s_out = s_out + 1) begin
                b0 = is_bwd ? bm16[(s_out*4 + 0)*14 +: 14] : bm16[(0*4 + s_out)*14 +: 14];
                b1 = is_bwd ? bm16[(s_out*4 + 1)*14 +: 14] : bm16[(1*4 + s_out)*14 +: 14];
                b2 = is_bwd ? bm16[(s_out*4 + 2)*14 +: 14] : bm16[(2*4 + s_out)*14 +: 14];
                b3 = is_bwd ? bm16[(s_out*4 + 3)*14 +: 14] : bm16[(3*4 + s_out)*14 +: 14];
                c0 = {5'b0, pm[0]} + {1'b0, b0};
                c1 = {5'b0, pm[1]} + {1'b0, b1};
                c2 = {5'b0, pm[2]} + {1'b0, b2};
                c3 = {5'b0, pm[3]} + {1'b0, b3};
                best[s_out] = min2_u15(min2_u15(c0, c1), min2_u15(c2, c3));
            end
            mn = min2_u15(min2_u15(best[0], best[1]), min2_u15(best[2], best[3]));
            for (s_out = 0; s_out < 4; s_out = s_out + 1) begin
                diff = best[s_out] - mn;
                acs4_step_10b[s_out*10 +: 10] = (diff > 15'd1023) ? 10'd1023 : diff[9:0];
            end
        end
    endfunction

    // Helper D: 4-state Marginalization min_{sp}(fj[sp] + bm[sp,sc] + bj[sc]) (balanced binary tree!)
    function automatic logic [59:0] marg_smin4(
        input logic [39:0]      fj,
        input logic [16*14-1:0] bmj,
        input logic [39:0]      bj
    );
        logic [14:0] m0, m1, m2, m3, sm;
        integer sc_m;
        begin
            for (sc_m = 0; sc_m < 4; sc_m = sc_m + 1) begin
                m0 = {5'b0, fj[0  +: 10]} + {1'b0, bmj[(0*4 + sc_m)*14 +: 14]} + {5'b0, bj[sc_m*10 +: 10]};
                m1 = {5'b0, fj[10 +: 10]} + {1'b0, bmj[(1*4 + sc_m)*14 +: 14]} + {5'b0, bj[sc_m*10 +: 10]};
                m2 = {5'b0, fj[20 +: 10]} + {1'b0, bmj[(2*4 + sc_m)*14 +: 14]} + {5'b0, bj[sc_m*10 +: 10]};
                m3 = {5'b0, fj[30 +: 10]} + {1'b0, bmj[(3*4 + sc_m)*14 +: 14]} + {5'b0, bj[sc_m*10 +: 10]};
                sm = min2_u15(min2_u15(m0, m1), min2_u15(m2, m3));
                marg_smin4[sc_m*15 +: 15] = sm;
            end
        end
    endfunction

    // Helper E: Max-Log-MAP bit-LLR extraction -> {sgn[1b], llr[5b], sym[2b]} (8 bits)
    function automatic logic [7:0] extract_sym_llr(input logic [59:0] smin4);
        logic [14:0] s0, s1, s2, s3, bv;
        logic [14:0] mb00, mb01, d0, mb10, mb11, d1;
        logic [1:0]  bs;
        logic [10:0] l0s, l1s;
        logic [4:0]  l0_5, l1_5, l_min;
        logic        sgn_b;
        begin
            s0 = smin4[0  +: 15];
            s1 = smin4[15 +: 15];
            s2 = smin4[30 +: 15];
            s3 = smin4[45 +: 15];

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

            if (l0_5 <= l1_5) begin
                l_min = l0_5;
                sgn_b = 1'b0;
            end else begin
                l_min = l1_5;
                sgn_b = 1'b1;
            end
            extract_sym_llr = {sgn_b, l_min, bs};
        end
    endfunction

    // 4. Stage B0: Pre-decode step-0 & step-47 linear terms (2 multipliers: t=0, t=47)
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
            lt_f_b0 <= lt_from_y_ay($signed(y_blk_start[0*9 +: 9]),
                                    mul_ay($signed(y_blk_start[0*9 +: 9]), alpha_r));
            lt_b_b0 <= lt_from_y_ay($signed(y_blk_start[(SPAN-1)*9 +: 9]),
                                    mul_ay($signed(y_blk_start[(SPAN-1)*9 +: 9]), alpha_r));
        end
    end

    // 5. Pipelined Forward & Backward 4-State Trellis Recursions (N_RECUR = 39 stages)
    //    - Multipliers ONLY in gs = 0..22 (23*2 = 46 mults + 2 in B0 = EXACTLY 48 mults total!)
    //    - Triangular lifetime pruning on y_pipe, ay_store, fwd_store (16 lanes), bwd_store (16 lanes)
    //    - On-the-fly marginalization for lanes j = 1..30 in gs = 24..38 reusing bm_f & bm_b!
    logic                 v_pipe        [0:N_RECUR];
    logic [SPAN*9-1:0]    y_pipe        [0:N_RECUR];
    logic [W*16-1:0]      ay_store      [0:N_RECUR];
    logic [47:0]          lt_f_pipe     [0:N_RECUR-1];
    logic [47:0]          lt_b_pipe     [0:N_RECUR-1];
    logic [4*10-1:0]      fwd_cur       [0:N_RECUR];
    logic [4*10-1:0]      bwd_cur       [0:N_RECUR];
    logic [HALF_W*40-1:0] fwd_store     [0:N_RECUR]; // ONLY left half j = 0..15!
    logic [HALF_W*40-1:0] bwd_store     [0:N_RECUR]; // ONLY right half j = 16..31!
    logic [59:0]          smin_l_pipe   [0:N_RECUR]; // on-the-fly left-lane smin (1-cyc to extract)
    logic [59:0]          smin_r_pipe   [0:N_RECUR]; // on-the-fly right-lane smin
    logic [W*2-1:0]       out_sym_pipe  [0:N_RECUR];
    logic [W*5-1:0]       out_llr_pipe  [0:N_RECUR];
    logic [W-1:0]         out_sgn_pipe  [0:N_RECUR];
    logic [47:0]          lt_marg_0_r, lt_marg_31_r; // ONLY 2 boundary lanes j=0, j=31!

    assign v_pipe[0]       = v_b0;
    assign v_pipe_bus[0]   = v_b0;
    assign y_pipe[0]       = y_b0;
    assign ay_store[0]     = '0;
    assign lt_f_pipe[0]    = lt_f_b0;
    assign lt_b_pipe[0]    = lt_b_b0;
    assign fwd_cur[0]      = 40'd0;
    assign bwd_cur[0]      = 40'd0;
    assign fwd_store[0]    = '0;
    assign bwd_store[0]    = '0;
    assign smin_l_pipe[0]  = 60'd0;
    assign smin_r_pipe[0]  = 60'd0;
    assign out_sym_pipe[0] = '0;
    assign out_llr_pipe[0] = '0;
    assign out_sgn_pipe[0] = '0;

    genvar gs;
    generate
        for (gs = 0; gs < N_RECUR; gs = gs + 1) begin : gen_sova_stg
            localparam int T_FWD      = gs;
            localparam int T_BWD      = SPAN - 1 - gs;
            localparam bit SAVE_FWD   = ((T_FWD + 1) >= H_PRE) && ((T_FWD + 1) < (H_PRE + HALF_W));
            localparam int FWD_J      = SAVE_FWD ? ((T_FWD + 1) - H_PRE) : 0; // 0..15
            localparam bit SAVE_BWD   = (T_BWD >= (H_PRE + HALF_W + 1)) && (T_BWD <= (H_PRE + W));
            localparam int BWD_J_OFF  = SAVE_BWD ? (T_BWD - (H_PRE + HALF_W + 1)) : 0; // 0..15 -> j=16..31
            localparam bit DO_OTF     = (gs >= (H_PRE + HALF_W)); // gs = 24..38 -> 15 stages, 30 lanes!
            localparam int OTF_JR     = DO_OTF ? (gs - H_PRE) : 16;          // 16..30
            localparam int OTF_JL     = DO_OTF ? (N_RECUR - gs) : 15;        // 15..1
            localparam bit DO_EXT     = (gs >= (H_PRE + HALF_W + 1));        // gs = 25..38 extracts prev OTF!
            localparam int EXT_JR     = DO_EXT ? ((gs - 1) - H_PRE) : 16;    // 16..29
            localparam int EXT_JL     = DO_EXT ? (N_RECUR - (gs - 1)) : 15;  // 15..2

            logic [16*14-1:0] bm_f, bm_b;
            logic [4*10-1:0]  fwd_next, bwd_next;
            logic [59:0]      smin_l_c, smin_r_c;
            logic [7:0]       ext_l_c, ext_r_c;

            assign bm_f     = assemble_bm16(lt_f_pipe[gs], k_const_r);
            assign bm_b     = assemble_bm16(lt_b_pipe[gs], k_const_r);
            assign fwd_next = acs4_step_10b(fwd_cur[gs], bm_f, 1'b0);
            assign bwd_next = acs4_step_10b(bwd_cur[gs], bm_b, 1'b1);
            assign v_pipe_bus[gs+1] = v_pipe[gs+1];

            if (DO_OTF) begin : gen_otf
                assign smin_r_c = marg_smin4(fwd_cur[gs], bm_f, bwd_store[gs][(OTF_JR - HALF_W)*40 +: 40]);
                assign smin_l_c = marg_smin4(fwd_store[gs][OTF_JL*40 +: 40], bm_b, bwd_cur[gs]);
            end else begin : gen_no_otf
                assign smin_r_c = 60'd0;
                assign smin_l_c = 60'd0;
            end

            if (DO_EXT) begin : gen_ext
                assign ext_l_c = extract_sym_llr(smin_l_pipe[gs]);
                assign ext_r_c = extract_sym_llr(smin_r_pipe[gs]);
            end else begin : gen_no_ext
                assign ext_l_c = 8'd0;
                assign ext_r_c = 8'd0;
            end

            // Next-stage linear-term pre-decode:
            //   - gs = 0..22: FIRST visit of T_FWD_NXT (1..23) & T_BWD_NXT (46..24) -> 2 multipliers!
            //   - gs = 23..37: SECOND visit -> ZERO multipliers (reuses ay_store!)
            //   - gs = 38: pre-decodes ONLY boundary lanes j=0 (t=8) & j=31 (t=39) -> ZERO multipliers!
            if (gs < (SPAN / 2 - 1)) begin : gen_first_visit_mul
                localparam int T_FN = gs + 1;           // 1..23
                localparam int T_BN = SPAN - 2 - gs;    // 46..24
                logic signed [8:0]  y_fn, y_bn;
                logic signed [15:0] ay_fn, ay_bn;
                assign y_fn  = $signed(y_pipe[gs][T_FN*9 +: 9]);
                assign y_bn  = $signed(y_pipe[gs][T_BN*9 +: 9]);
                assign ay_fn = mul_ay(y_fn, alpha_r);
                assign ay_bn = mul_ay(y_bn, alpha_r);

                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        lt_f_pipe[gs+1] <= 48'd0;
                        lt_b_pipe[gs+1] <= 48'd0;
                    end else begin
                        lt_f_pipe[gs+1] <= lt_from_y_ay(y_fn, ay_fn);
                        lt_b_pipe[gs+1] <= lt_from_y_ay(y_bn, ay_bn);
                    end
                end

                // Triangular-pruned ay_store update (stores active lanes 8..23 and 24..39)
                integer aj;
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        ay_store[gs+1] <= '0;
                    end else begin
                        for (aj = 0; aj < W; aj = aj + 1) begin
                            if ((T_FN >= H_PRE) && (aj == (T_FN - H_PRE))) begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_fn;
                            end else if ((T_BN < (H_PRE + W)) && (aj == (T_BN - H_PRE))) begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_bn;
                            end else begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_store[gs][aj*16 +: 16];
                            end
                        end
                    end
                end
            end else if (gs < N_RECUR - 1) begin : gen_second_visit_nomul
                localparam int T_FN = gs + 1;           // 24..38
                localparam int T_BN = SPAN - 2 - gs;    // 23..9
                logic signed [8:0]  y_fn, y_bn;
                logic signed [15:0] ay_fn, ay_bn;
                assign y_fn  = $signed(y_pipe[gs][T_FN*9 +: 9]);
                assign y_bn  = $signed(y_pipe[gs][T_BN*9 +: 9]);
                assign ay_fn = $signed(ay_store[gs][(T_FN - H_PRE)*16 +: 16]);
                assign ay_bn = $signed(ay_store[gs][(T_BN - H_PRE)*16 +: 16]);

                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        lt_f_pipe[gs+1] <= 48'd0;
                        lt_b_pipe[gs+1] <= 48'd0;
                    end else begin
                        lt_f_pipe[gs+1] <= lt_from_y_ay(y_fn, ay_fn);
                        lt_b_pipe[gs+1] <= lt_from_y_ay(y_bn, ay_bn);
                    end
                end

                // Explicit triangular pruning: drop ay_store[aj] immediately after second visit!
                integer aj;
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        ay_store[gs+1] <= '0;
                    end else begin
                        for (aj = 0; aj < W; aj = aj + 1) begin
                            if (aj == 0 || aj == (W - 1)) begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_store[gs][aj*16 +: 16];
                            end else if ((aj < HALF_W) && ((gs + 1) <= (N_RECUR - 1 - aj))) begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_store[gs][aj*16 +: 16];
                            end else if ((aj >= HALF_W) && ((gs + 1) <= (H_PRE - 1 + aj))) begin
                                ay_store[gs+1][aj*16 +: 16] <= ay_store[gs][aj*16 +: 16];
                            end else begin
                                ay_store[gs+1][aj*16 +: 16] <= 16'd0;
                            end
                        end
                    end
                end
            end else begin : gen_marg_boundary_nomul
                assign ay_store[gs+1] = '0;
                always_ff @(posedge clk_g or negedge rst_n) begin
                    if (!rst_n) begin
                        lt_marg_0_r  <= 48'd0;
                        lt_marg_31_r <= 48'd0;
                    end else begin
                        lt_marg_0_r  <= lt_from_y_ay($signed(y_pipe[gs][H_PRE*9 +: 9]),
                                                     $signed(ay_store[gs][0*16 +: 16]));
                        lt_marg_31_r <= lt_from_y_ay($signed(y_pipe[gs][(H_PRE + W - 1)*9 +: 9]),
                                                     $signed(ay_store[gs][(W - 1)*16 +: 16]));
                    end
                end
            end

            // Main pipeline stage registers with explicit triangular lifetime pruning
            integer yt, fj_i, bj_i;
            always_ff @(posedge clk_g or negedge rst_n) begin
                if (!rst_n) begin
                    v_pipe[gs+1]       <= 1'b0;
                    y_pipe[gs+1]       <= '0;
                    fwd_cur[gs+1]      <= 40'd0;
                    bwd_cur[gs+1]      <= 40'd0;
                    fwd_store[gs+1]    <= '0;
                    bwd_store[gs+1]    <= '0;
                    smin_l_pipe[gs+1]  <= 60'd0;
                    smin_r_pipe[gs+1]  <= 60'd0;
                    out_sym_pipe[gs+1] <= '0;
                    out_llr_pipe[gs+1] <= '0;
                    out_sgn_pipe[gs+1] <= '0;
                end else begin
                    v_pipe[gs+1]      <= v_pipe[gs];
                    fwd_cur[gs+1]     <= fwd_next;
                    bwd_cur[gs+1]     <= bwd_next;
                    smin_l_pipe[gs+1] <= smin_l_c;
                    smin_r_pipe[gs+1] <= smin_r_c;

                    // Triangular-pruned y_pipe: keep sample yt ONLY while a downstream stage needs it!
                    for (yt = 0; yt < SPAN; yt = yt + 1) begin
                        if (gs == N_RECUR - 1) begin
                            y_pipe[gs+1][yt*9 +: 9] <= 9'd0;
                        end else if (yt < H_PRE) begin
                            if ((gs + 1) <= (yt - 1)) y_pipe[gs+1][yt*9 +: 9] <= y_pipe[gs][yt*9 +: 9];
                            else                      y_pipe[gs+1][yt*9 +: 9] <= 9'd0;
                        end else if (yt >= (H_PRE + W)) begin
                            if ((gs + 1) <= (SPAN - 2 - yt)) y_pipe[gs+1][yt*9 +: 9] <= y_pipe[gs][yt*9 +: 9];
                            else                             y_pipe[gs+1][yt*9 +: 9] <= 9'd0;
                        end else if (yt == H_PRE || yt == (H_PRE + W - 1)) begin
                            y_pipe[gs+1][yt*9 +: 9] <= y_pipe[gs][yt*9 +: 9];
                        end else if (yt < (SPAN / 2)) begin
                            if ((gs + 1) <= (SPAN - 2 - yt)) y_pipe[gs+1][yt*9 +: 9] <= y_pipe[gs][yt*9 +: 9];
                            else                             y_pipe[gs+1][yt*9 +: 9] <= 9'd0;
                        end else begin
                            if ((gs + 1) <= (yt - 1)) y_pipe[gs+1][yt*9 +: 9] <= y_pipe[gs][yt*9 +: 9];
                            else                      y_pipe[gs+1][yt*9 +: 9] <= 9'd0;
                        end
                    end

                    // Triangular-pruned fwd_store (ONLY left half j = 0..15; dropped right after OTF use!)
                    for (fj_i = 0; fj_i < HALF_W; fj_i = fj_i + 1) begin
                        if (SAVE_FWD && (fj_i == FWD_J)) begin
                            fwd_store[gs+1][fj_i*40 +: 40] <= fwd_next;
                        end else if ((gs + 1) <= (N_RECUR - fj_i)) begin
                            fwd_store[gs+1][fj_i*40 +: 40] <= fwd_store[gs][fj_i*40 +: 40];
                        end else begin
                            fwd_store[gs+1][fj_i*40 +: 40] <= 40'd0;
                        end
                    end

                    // Triangular-pruned bwd_store (ONLY right half j = 16..31; dropped right after OTF use!)
                    for (bj_i = 0; bj_i < HALF_W; bj_i = bj_i + 1) begin
                        if (SAVE_BWD && (bj_i == BWD_J_OFF)) begin
                            bwd_store[gs+1][bj_i*40 +: 40] <= bwd_next;
                        end else if ((gs + 1) <= (H_PRE + HALF_W + bj_i)) begin
                            bwd_store[gs+1][bj_i*40 +: 40] <= bwd_store[gs][bj_i*40 +: 40];
                        end else begin
                            bwd_store[gs+1][bj_i*40 +: 40] <= 40'd0;
                        end
                    end

                    out_sym_pipe[gs+1] <= out_sym_pipe[gs];
                    out_llr_pipe[gs+1] <= out_llr_pipe[gs];
                    out_sgn_pipe[gs+1] <= out_sgn_pipe[gs];
                    if (DO_EXT) begin
                        out_sym_pipe[gs+1][EXT_JL*2 +: 2] <= ext_l_c[1:0];
                        out_llr_pipe[gs+1][EXT_JL*5 +: 5] <= ext_l_c[6:2];
                        out_sgn_pipe[gs+1][EXT_JL]        <= ext_l_c[7];
                        out_sym_pipe[gs+1][EXT_JR*2 +: 2] <= ext_r_c[1:0];
                        out_llr_pipe[gs+1][EXT_JR*5 +: 5] <= ext_r_c[6:2];
                        out_sgn_pipe[gs+1][EXT_JR]        <= ext_r_c[7];
                    end
                end
            end
        end
    endgenerate

    // 6. Stage M1: Boundary lanes j = 0 & j = 31 marginalization (ONLY 2 BM units!)
    //    + extract final OTF lanes j = 1 & j = 30
    logic [59:0]    smin_0_m1, smin_31_m1;
    logic [W*2-1:0] out_sym_m1;
    logic [W*5-1:0] out_llr_m1;
    logic [W-1:0]   out_sgn_m1;

    logic [16*14-1:0] bm_m0, bm_m31;
    logic [7:0]       ext_1_c, ext_30_c;
    assign bm_m0    = assemble_bm16(lt_marg_0_r,  k_const_r);
    assign bm_m31   = assemble_bm16(lt_marg_31_r, k_const_r);
    assign ext_1_c  = extract_sym_llr(smin_l_pipe[N_RECUR]);
    assign ext_30_c = extract_sym_llr(smin_r_pipe[N_RECUR]);

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            v_m1       <= 1'b0;
            smin_0_m1  <= 60'd0;
            smin_31_m1 <= 60'd0;
            out_sym_m1 <= '0;
            out_llr_m1 <= '0;
            out_sgn_m1 <= '0;
        end else begin
            v_m1       <= v_pipe[N_RECUR];
            smin_0_m1  <= marg_smin4(fwd_store[N_RECUR][0*40 +: 40], bm_m0, bwd_cur[N_RECUR]);
            smin_31_m1 <= marg_smin4(fwd_cur[N_RECUR], bm_m31, bwd_store[N_RECUR][(HALF_W-1)*40 +: 40]);
            out_sym_m1 <= out_sym_pipe[N_RECUR];
            out_llr_m1 <= out_llr_pipe[N_RECUR];
            out_sgn_m1 <= out_sgn_pipe[N_RECUR];
            out_sym_m1[1*2 +: 2]     <= ext_1_c[1:0];
            out_llr_m1[1*5 +: 5]     <= ext_1_c[6:2];
            out_sgn_m1[1]            <= ext_1_c[7];
            out_sym_m1[(W-2)*2 +: 2] <= ext_30_c[1:0];
            out_llr_m1[(W-2)*5 +: 5] <= ext_30_c[6:2];
            out_sgn_m1[W-2]          <= ext_30_c[7];
        end
    end

    // 7. Stage M2: Extract boundary lanes j = 0 & j = 31 -> Final W-lane output register
    logic [7:0] ext_0_c, ext_31_c;
    assign ext_0_c  = extract_sym_llr(smin_0_m1);
    assign ext_31_c = extract_sym_llr(smin_31_m1);

    always_ff @(posedge clk_g or negedge rst_n) begin
        if (!rst_n) begin
            valid_out <= 1'b0;
            sym_out   <= '0;
            llr_out   <= '0;
            sign_out  <= '0;
        end else begin
            valid_out <= v_m1;
            sym_out   <= out_sym_m1;
            llr_out   <= out_llr_m1;
            sign_out  <= out_sgn_m1;
            sym_out[0*2 +: 2]        <= ext_0_c[1:0];
            llr_out[0*5 +: 5]        <= ext_0_c[6:2];
            sign_out[0]              <= ext_0_c[7];
            sym_out[(W-1)*2 +: 2]    <= ext_31_c[1:0];
            llr_out[(W-1)*5 +: 5]    <= ext_31_c[6:2];
            sign_out[W-1]            <= ext_31_c[7];
        end
    end
endmodule
