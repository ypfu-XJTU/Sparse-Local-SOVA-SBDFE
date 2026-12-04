// =============================================================================
// ZCU104 Hardware Link Emulator — Module 4: Pipelined High-Fmax (>200 MHz)
// Parallel Pre-FEC Burst Analyzer + 2x-Interleaved RS-KP4(544,514,t=15,m=10)
//   - Pipelined input stage breaks FIFO RAM read path completely
//   - Parallel O(1)-depth head/tail split replaces 12-stage serial loop (since
//     n_pairs <= 12 << 544, each 544-symbol RS codeword wraps at most once/cyc!)
// =============================================================================
module fpga_kp4_ber_counters (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         clear_cnt,
    input  logic         track2_en,
    input  logic         prec_en,
    input  logic [15:0]  warmup_beats_in,

    input  logic         eq_vld_in,
    input  logic [63:0]  tx_unprec_syms_in,
    input  logic [63:0]  eq_rx_syms_in,

    input  logic         t2_vld_in,
    input  logic [239:0] tx_t2_inner_bits_in,
    input  logic [239:0] rx_t2_inner_bits_in,
    input  logic [239:0] tx_t2_outer_bits_in,
    input  logic [239:0] rx_t2_outer_bits_in,

    output logic [63:0]  tot_bits_out,
    output logic [63:0]  pre_sym_errs_out,
    output logic [63:0]  pre_bit_errs_out,
    output logic [63:0]  consec_pair_errs_out,
    output logic [63:0]  post_inner_bits_out,
    output logic [63:0]  post_inner_errs_out,
    output logic [63:0]  kp4_frames_out,
    output logic [63:0]  kp4_frame_errs_out,
    output logic [63:0]  kp4_post_bit_errs_out
);
    // Stage P0: Register FIFO/Equalizer inputs (isolates RAM read delay!)
    logic         eq_vld_s0, t2_vld_s0;
    logic [63:0]  tx_unp_s0, eq_rx_s0;
    logic [239:0] in_xor_s0, out_xor_s0;

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n || clear_cnt) begin
            eq_vld_s0  <= 1'b0;
            t2_vld_s0  <= 1'b0;
            tx_unp_s0  <= '0;
            eq_rx_s0   <= '0;
            in_xor_s0  <= '0;
            out_xor_s0 <= '0;
        end else begin
            eq_vld_s0  <= eq_vld_in;
            t2_vld_s0  <= t2_vld_in;
            tx_unp_s0  <= tx_unprec_syms_in;
            eq_rx_s0   <= eq_rx_syms_in;
            in_xor_s0  <= tx_t2_inner_bits_in ^ rx_t2_inner_bits_in;
            out_xor_s0 <= tx_t2_outer_bits_in ^ rx_t2_outer_bits_in;
        end
    end

    // Stage P1: Pre-FEC & RX Precoder Decode (note: mod-4 `(1+D)` RX decode is
    // strictly feed-forward `rs_dec[j] = eq_rx_s0[j] + eq_rx_s0[j-1]` — ZERO serial carry chain!!)
    logic [15:0] beat_warmup_r;
    logic [1:0]  rx_prec_last_r;
    logic        prev_sym_err_r;

    logic [5:0]  pre_se_add_c;
    logic [6:0]  pre_be_add_c;
    logic [5:0]  consec_add_c;
    logic [63:0] t1_xor_bits_c;
    logic [31:0] lane_se_c;

    integer j;
    logic [1:0] prev_raw, rs_raw, rs_dec, ts_v;
    logic       b0_t, b1_t, b0_r, b1_r;
    always_comb begin
        pre_se_add_c  = 6'd0;
        pre_be_add_c  = 7'd0;
        consec_add_c  = 6'd0;
        t1_xor_bits_c = 64'd0;
        lane_se_c     = 32'd0;
        prev_raw = 2'd0; rs_raw = 2'd0; rs_dec = 2'd0; ts_v = 2'd0;
        b0_t = 1'b0; b1_t = 1'b0; b0_r = 1'b0; b1_r = 1'b0;

        for (j = 0; j < 32; j = j + 1) begin
            rs_raw   = eq_rx_s0[j*2 +: 2];
            prev_raw = (j == 0) ? rx_prec_last_r : eq_rx_s0[(j-1)*2 +: 2];
            rs_dec   = (prec_en && !track2_en) ? (rs_raw + prev_raw) : rs_raw;

            ts_v = tx_unp_s0[j*2 +: 2];
            b0_t = ts_v[1];   b1_t = ts_v[1] ^ ts_v[0];
            b0_r = rs_dec[1]; b1_r = rs_dec[1] ^ rs_dec[0];

            lane_se_c[j]           = (ts_v != rs_dec);
            t1_xor_bits_c[2*j]     = b0_t ^ b0_r;
            t1_xor_bits_c[2*j + 1] = b1_t ^ b1_r;

            pre_se_add_c = pre_se_add_c + {5'd0, lane_se_c[j]};
            pre_be_add_c = pre_be_add_c + {6'd0, b0_t ^ b0_r} + {6'd0, b1_t ^ b1_r};
            if (j == 0) begin
                if (lane_se_c[0] && prev_sym_err_r) consec_add_c = consec_add_c + 6'd1;
            end else begin
                if (lane_se_c[j] && lane_se_c[j-1]) consec_add_c = consec_add_c + 6'd1;
            end
        end
    end

    wire active_pre_c = eq_vld_s0 & (beat_warmup_r >= warmup_beats_in);

    // Register `t1_xor_r` & `out_xor_r` into Stage P2 for KP4 batch extractor
    logic         act_pre_s1, act_t2_s1;
    logic [63:0]  t1_xor_s1;
    logic [239:0] out_xor_s1;
    logic [8:0]   in_ecnt_s1;
    logic [15:0]  t2_warmup_r;

    logic [8:0] in_ecnt_c;
    integer bi;
    always_comb begin
        in_ecnt_c = 9'd0;
        for (bi = 0; bi < 240; bi = bi + 1) begin
            in_ecnt_c = in_ecnt_c + {8'd0, in_xor_s0[bi]};
        end
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n || clear_cnt) begin
            beat_warmup_r        <= 16'd0;
            t2_warmup_r          <= 16'd0;
            rx_prec_last_r       <= 2'd0;
            prev_sym_err_r       <= 1'b0;
            tot_bits_out         <= 64'd0;
            pre_sym_errs_out     <= 64'd0;
            pre_bit_errs_out     <= 64'd0;
            consec_pair_errs_out <= 64'd0;
            post_inner_bits_out  <= 64'd0;
            post_inner_errs_out  <= 64'd0;
            act_pre_s1           <= 1'b0;
            act_t2_s1            <= 1'b0;
            t1_xor_s1            <= '0;
            out_xor_s1           <= '0;
            in_ecnt_s1           <= 9'd0;
        end else begin
            act_pre_s1 <= active_pre_c;
            t1_xor_s1  <= t1_xor_bits_c;
            out_xor_s1 <= out_xor_s0;
            in_ecnt_s1 <= in_ecnt_c;

            if (eq_vld_s0) begin
                rx_prec_last_r <= eq_rx_s0[63:62];
                prev_sym_err_r <= lane_se_c[31];
                if (beat_warmup_r < warmup_beats_in) begin
                    beat_warmup_r <= beat_warmup_r + 16'd1;
                end else begin
                    tot_bits_out         <= tot_bits_out + 64'd64;
                    pre_sym_errs_out     <= pre_sym_errs_out + {58'd0, pre_se_add_c};
                    pre_bit_errs_out     <= pre_bit_errs_out + {57'd0, pre_be_add_c};
                    consec_pair_errs_out <= consec_pair_errs_out + {58'd0, consec_add_c};
                end
            end

            if (t2_vld_s0) begin
                if (t2_warmup_r < (warmup_beats_in >> 2) + 16'd4) begin
                    t2_warmup_r <= t2_warmup_r + 16'd1;
                    act_t2_s1   <= 1'b0;
                end else begin
                    act_t2_s1           <= 1'b1;
                    post_inner_bits_out <= post_inner_bits_out + 64'd240;
                    post_inner_errs_out <= post_inner_errs_out + {55'd0, in_ecnt_c};
                end
            end else begin
                act_t2_s1 <= 1'b0;
            end
        end
    end

    // Stage P2: Extract 0/3/4/12 RS-symbol pairs & compute per-pair (se, be) in parallel!
    logic [159:0] t1_ebuf_r, t1_ebuf_n;
    logic [7:0]   t1_ecnt_r, t1_ecnt_n;
    logic [3:0]   npairs_s2;
    logic [11:0]  se0_s2, se1_s2;
    logic [47:0]  be0_s2, be1_s2;

    logic [3:0]   npairs_c;
    logic [239:0] batch_c;
    logic [223:0] merged_c;
    logic [11:0]  se0_c, se1_c;
    logic [47:0]  be0_c, be1_c;
    integer sp, bk;
    logic [9:0] s0v, s1v;
    logic [3:0] bs0, bs1;
    always_comb begin
        t1_ebuf_n = t1_ebuf_r;
        t1_ecnt_n = t1_ecnt_r;
        npairs_c  = 4'd0;
        batch_c   = '0;
        merged_c  = '0;
        s0v = '0; s1v = '0; bs0 = '0; bs1 = '0;

        if (track2_en) begin
            if (act_t2_s1) begin
                npairs_c = 4'd12;
                batch_c  = out_xor_s1;
            end
        end else if (act_pre_s1) begin
            merged_c = {64'd0, t1_ebuf_r} | ({160'd0, t1_xor_s1} << t1_ecnt_r);
            if ((t1_ecnt_r + 8'd64) >= 8'd80) begin
                npairs_c      = 4'd4;
                batch_c[79:0] = merged_c[79:0];
                t1_ebuf_n     = merged_c[223:80];
                t1_ecnt_n     = t1_ecnt_r + 8'd64 - 8'd80;
            end else begin
                npairs_c      = 4'd3;
                batch_c[59:0] = merged_c[59:0];
                t1_ebuf_n     = merged_c[219:60];
                t1_ecnt_n     = t1_ecnt_r + 8'd64 - 8'd60;
            end
        end

        for (sp = 0; sp < 12; sp = sp + 1) begin
            s0v = batch_c[(2*sp)*10     +: 10];
            s1v = batch_c[(2*sp + 1)*10 +: 10];
            bs0 = 4'd0; bs1 = 4'd0;
            for (bk = 0; bk < 10; bk = bk + 1) begin
                bs0 = bs0 + {3'd0, s0v[bk]};
                bs1 = bs1 + {3'd0, s1v[bk]};
            end
            se0_c[sp]        = |s0v;
            se1_c[sp]        = |s1v;
            be0_c[sp*4 +: 4] = bs0;
            be1_c[sp*4 +: 4] = bs1;
        end
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n || clear_cnt) begin
            t1_ebuf_r <= '0;
            t1_ecnt_r <= 8'd0;
            npairs_s2 <= 4'd0;
            se0_s2    <= '0; se1_s2 <= '0;
            be0_s2    <= '0; be1_s2 <= '0;
        end else begin
            t1_ebuf_r <= t1_ebuf_n;
            t1_ecnt_r <= t1_ecnt_n;
            npairs_s2 <= npairs_c;
            se0_s2    <= se0_c; se1_s2 <= se1_c;
            be0_s2    <= be0_c; be1_s2 <= be1_c;
        end
    end

    // Stage P3: Parallel Head/Tail Split RS-KP4(544,514,t=15) Accumulator (O(1) ~3ns depth!)
    // Since npairs_s2 <= 12 << 544, each CW wraps around 544 at most ONCE per cycle at `rem = 544 - scnt`!
    logic [9:0]  cw0_scnt_r, cw1_scnt_r;
    logic [9:0]  cw0_serr_r, cw1_serr_r;
    logic [13:0] cw0_berr_r, cw1_berr_r;
    logic [1:0]  f_add_s3, fe_add_s3;
    logic [14:0] pbe_add_s3;

    logic [10:0] rem0_c, rem1_c;
    logic        wrap0_c, wrap1_c;
    logic [3:0]  hse0, tse0, hse1, tse1;
    logic [7:0]  hbe0, tbe0, hbe1, tbe1;
    logic [9:0]  fin_se0, fin_se1;
    logic [13:0] fin_be0, fin_be1;
    integer pk;
    always_comb begin
        rem0_c  = 11'd544 - {1'b0, cw0_scnt_r};
        rem1_c  = 11'd544 - {1'b0, cw1_scnt_r};
        wrap0_c = ({7'd0, npairs_s2} >= rem0_c) && (npairs_s2 != 4'd0);
        wrap1_c = ({7'd0, npairs_s2} >= rem1_c) && (npairs_s2 != 4'd0);

        hse0 = 4'd0; tse0 = 4'd0; hbe0 = 8'd0; tbe0 = 8'd0;
        hse1 = 4'd0; tse1 = 4'd0; hbe1 = 8'd0; tbe1 = 8'd0;
        for (pk = 0; pk < 12; pk = pk + 1) begin
            if (pk < int'(npairs_s2)) begin
                if (pk < int'(rem0_c)) begin
                    hse0 = hse0 + {3'd0, se0_s2[pk]};
                    hbe0 = hbe0 + {4'd0, be0_s2[pk*4 +: 4]};
                end else begin
                    tse0 = tse0 + {3'd0, se0_s2[pk]};
                    tbe0 = tbe0 + {4'd0, be0_s2[pk*4 +: 4]};
                end
                if (pk < int'(rem1_c)) begin
                    hse1 = hse1 + {3'd0, se1_s2[pk]};
                    hbe1 = hbe1 + {4'd0, be1_s2[pk*4 +: 4]};
                end else begin
                    tse1 = tse1 + {3'd0, se1_s2[pk]};
                    tbe1 = tbe1 + {4'd0, be1_s2[pk*4 +: 4]};
                end
            end
        end
        fin_se0 = cw0_serr_r + {6'd0, hse0};
        fin_be0 = cw0_berr_r + {6'd0, hbe0};
        fin_se1 = cw1_serr_r + {6'd0, hse1};
        fin_be1 = cw1_berr_r + {6'd0, hbe1};
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n || clear_cnt) begin
            cw0_scnt_r            <= 10'd0; cw1_scnt_r <= 10'd0;
            cw0_serr_r            <= 10'd0; cw1_serr_r <= 10'd0;
            cw0_berr_r            <= 14'd0; cw1_berr_r <= 14'd0;
            f_add_s3              <= 2'd0;  fe_add_s3  <= 2'd0;
            pbe_add_s3            <= 15'd0;
            kp4_frames_out        <= 64'd0;
            kp4_frame_errs_out    <= 64'd0;
            kp4_post_bit_errs_out <= 64'd0;
        end else begin
            if (wrap0_c) begin
                cw0_scnt_r <= {6'd0, npairs_s2} - rem0_c[9:0];
                cw0_serr_r <= {6'd0, tse0};
                cw0_berr_r <= {6'd0, tbe0};
            end else begin
                cw0_scnt_r <= cw0_scnt_r + {6'd0, npairs_s2};
                cw0_serr_r <= fin_se0;
                cw0_berr_r <= fin_be0;
            end

            if (wrap1_c) begin
                cw1_scnt_r <= {6'd0, npairs_s2} - rem1_c[9:0];
                cw1_serr_r <= {6'd0, tse1};
                cw1_berr_r <= {6'd0, tbe1};
            end else begin
                cw1_scnt_r <= cw1_scnt_r + {6'd0, npairs_s2};
                cw1_serr_r <= fin_se1;
                cw1_berr_r <= fin_be1;
            end

            f_add_s3   <= {1'b0, wrap0_c} + {1'b0, wrap1_c};
            fe_add_s3  <= {1'b0, wrap0_c & (fin_se0 > 10'd15)} + {1'b0, wrap1_c & (fin_se1 > 10'd15)};
            pbe_add_s3 <= ((wrap0_c && (fin_se0 > 10'd15)) ? {1'b0, fin_be0} : 15'd0)
                        + ((wrap1_c && (fin_se1 > 10'd15)) ? {1'b0, fin_be1} : 15'd0);

            kp4_frames_out        <= kp4_frames_out        + {62'd0, f_add_s3};
            kp4_frame_errs_out    <= kp4_frame_errs_out    + {62'd0, fe_add_s3};
            kp4_post_bit_errs_out <= kp4_post_bit_errs_out + {49'd0, pbe_add_s3};
        end
    end
endmodule
