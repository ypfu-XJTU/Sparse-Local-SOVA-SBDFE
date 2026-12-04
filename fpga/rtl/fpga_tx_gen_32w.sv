// =============================================================================
// ZCU104 Hardware Link Emulator — Module 1: 32-Way Parallel PRBS-31 + Track-2
// Convolutional Interleaver + Hamming(128,120) Inner Encoder + Gray/Precoder TX
//   - 100% Synthesizable on Xilinx Zynq UltraScale+ (ZCU104) & Verilator 5.050
//   - Track 1 (track2_en = 0): 64 PRBS-31 bits/beat -> Gray PAM-4 -> optional
//     mod-4 1/(1+D) precoder (prec_en = 0/1) -> 32 wire symbols/beat
//   - Track 2 (track2_en = 1): Every 4 beats generates 240 PRBS-31 outer bits
//     (24 x 10b RS symbols) -> ConvInterleaver(P=4,D=2,M=10) -> 2x Hamming(68,60)
//     inner encoders (exact external/FPGA-FEC parity matrix) -> inner_il=2
//     symbol interleaving -> 4 beats x 32 Gray PAM-4 wire symbols (prec_en = 0)
// =============================================================================
module fpga_tx_gen_32w (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         step_en,
    input  logic         track2_en,
    input  logic         prec_en,
    output logic         tx_valid_out,
    output logic [1:0]   tx_beat_idx_out,      // 0..3 within 4-beat superframe
    output logic [63:0]  tx_wire_syms_out,     // 32 x 2b wire PAM-4 symbols (to channel)
    output logic [63:0]  tx_unprec_syms_out,   // 32 x 2b unprecoded PAM-4 symbols (for Pre-FEC check)
    output logic         tx_t2_frame_vld_out,  // pulses once per 4-beat Track-2 superframe (at beat 3)
    output logic [239:0] tx_t2_outer_bits_out, // 240 pre-CI outer info bits
    output logic [239:0] tx_t2_inner_bits_out  // 240 post-CI pre-Hamming inner info bits
);
    // Exact 8x60 Hamming(68,60) column parity masks from external/FPGA-FEC/library/hamming_68_60.sv
    function automatic logic [7:0] h_col_mask(input int idx);
        case (idx)
            0:  h_col_mask = 8'h29; 1:  h_col_mask = 8'h52; 2:  h_col_mask = 8'hA4; 3:  h_col_mask = 8'hD3;
            4:  h_col_mask = 8'h3D; 5:  h_col_mask = 8'h7A; 6:  h_col_mask = 8'hF4; 7:  h_col_mask = 8'h73;
            8:  h_col_mask = 8'hE6; 9:  h_col_mask = 8'h57; 10: h_col_mask = 8'hAE; 11: h_col_mask = 8'hC7;
            12: h_col_mask = 8'h15; 13: h_col_mask = 8'h2A; 14: h_col_mask = 8'h54; 15: h_col_mask = 8'hA8;
            16: h_col_mask = 8'hCB; 17: h_col_mask = 8'h0D; 18: h_col_mask = 8'h1A; 19: h_col_mask = 8'h34;
            20: h_col_mask = 8'h68; 21: h_col_mask = 8'hD0; 22: h_col_mask = 8'h3B; 23: h_col_mask = 8'h76;
            24: h_col_mask = 8'hEC; 25: h_col_mask = 8'h43; 26: h_col_mask = 8'h86; 27: h_col_mask = 8'h97;
            28: h_col_mask = 8'hB5; 29: h_col_mask = 8'hF1; 30: h_col_mask = 8'h79; 31: h_col_mask = 8'hF2;
            32: h_col_mask = 8'h7F; 33: h_col_mask = 8'hFE; 34: h_col_mask = 8'h67; 35: h_col_mask = 8'hCE;
            36: h_col_mask = 8'h07; 37: h_col_mask = 8'h0E; 38: h_col_mask = 8'h1C; 39: h_col_mask = 8'h38;
            40: h_col_mask = 8'h70; 41: h_col_mask = 8'hE0; 42: h_col_mask = 8'h5B; 43: h_col_mask = 8'hB6;
            44: h_col_mask = 8'hF7; 45: h_col_mask = 8'h75; 46: h_col_mask = 8'hEA; 47: h_col_mask = 8'h4F;
            48: h_col_mask = 8'h9E; 49: h_col_mask = 8'hA7; 50: h_col_mask = 8'hD5; 51: h_col_mask = 8'h31;
            52: h_col_mask = 8'h62; 53: h_col_mask = 8'hC4; 54: h_col_mask = 8'h13; 55: h_col_mask = 8'h26;
            56: h_col_mask = 8'h4C; 57: h_col_mask = 8'h98; 58: h_col_mask = 8'hAB; 59: h_col_mask = 8'hCD;
            default: h_col_mask = 8'h00;
        endcase
    endfunction

    // Gray bits (b0, b1) -> PAM-4 symbol {0,1,2,3}: 00->0, 01->1, 11->2, 10->3
    function automatic logic [1:0] bits2gray_sym(input logic b0, input logic b1);
        case ({b0, b1})
            2'b00: bits2gray_sym = 2'd0;
            2'b01: bits2gray_sym = 2'd1;
            2'b11: bits2gray_sym = 2'd2;
            2'b10: bits2gray_sym = 2'd3;
        endcase
    endfunction

    // Unrolled 240-bit/step PRBS-31 (advances 64 bits in Track 1, or 240 bits every 4 beats in Track 2)
    logic [30:0] prbs_r;
    logic [1:0]  beat_r;
    logic [1:0]  prec_mem_r;

    // Convolutional Interleaver state (P=4, D=2, M=10):
    //   lane 0 delay = 6 RS-syms (60b), lane 1 delay = 4 RS-syms (40b),
    //   lane 2 delay = 2 RS-syms (20b), lane 3 delay = 0 RS-syms!
    logic [59:0] ci_dly0_r;
    logic [39:0] ci_dly1_r;
    logic [19:0] ci_dly2_r;

    // Track-2 4-beat wire symbol buffer (128 x 2b = 256 bits) + latched 240-bit outer/inner info
    logic [255:0] t2_syms_buf_r;
    logic [239:0] t2_outer_buf_r;
    logic [239:0] t2_inner_buf_r;

    // Combinational PRBS-31 unroll (240 bits max)
    logic [30:0]  sr_t1, sr_t2;
    logic [63:0]  prbs_64_c;
    logic [239:0] prbs_240_c;
    integer k;
    logic fb;
    always_comb begin
        sr_t1 = prbs_r;
        for (k = 0; k < 64; k = k + 1) begin
            fb = sr_t1[30] ^ sr_t1[27];
            prbs_64_c[k] = fb;
            sr_t1 = {sr_t1[29:0], fb};
        end
        sr_t2 = prbs_r;
        for (k = 0; k < 240; k = k + 1) begin
            fb = sr_t2[30] ^ sr_t2[27];
            prbs_240_c[k] = fb;
            sr_t2 = {sr_t2[29:0], fb};
        end
    end

    // Combinational Track-2 Superframe Builder (runs at beat_r == 0 when step_en & track2_en)
    // 24 RS symbols (240 bits): symbol s in 0..23 goes to lane = s % 4 (6 steps per lane!)
    logic [59:0]  ci_nxt0_c;
    logic [39:0]  ci_nxt1_c;
    logic [19:0]  ci_nxt2_c;
    logic [239:0] ci_out_240_c;
    logic [255:0] t2_syms_new_c;

    integer s_i, cw_i, m_i;
    logic [59:0]  l0_in, l1_in, l2_in, l3_in;
    logic [59:0]  l0_out, l1_out, l2_out, l3_out;
    logic [59:0]  tmp1_60;
    logic [39:0]  tmp2_40;
    logic [119:0] cw_info;
    logic [7:0]   cw_par;
    logic [127:0] cw_bits [0:1];
    logic [1:0]   s_ev, s_od;

    always_comb begin
        for (s_i = 0; s_i < 6; s_i = s_i + 1) begin
            l0_in[s_i*10 +: 10] = prbs_240_c[(s_i*4 + 0)*10 +: 10];
            l1_in[s_i*10 +: 10] = prbs_240_c[(s_i*4 + 1)*10 +: 10];
            l2_in[s_i*10 +: 10] = prbs_240_c[(s_i*4 + 2)*10 +: 10];
            l3_in[s_i*10 +: 10] = prbs_240_c[(s_i*4 + 3)*10 +: 10];
        end
        // Lane 0 (delay = 6 RS syms): output all 6 old syms, store all 6 new syms!
        l0_out    = ci_dly0_r;
        ci_nxt0_c = l0_in;

        // Lane 1 (delay = 4 RS syms): concat {l1_in, ci_dly1_r} (10 syms) -> low 6 out, high 4 saved!
        l1_out    = {l1_in[19:0], ci_dly1_r};
        ci_nxt1_c = l1_in[59:20];

        // Lane 2 (delay = 2 RS syms): concat {l2_in, ci_dly2_r} (8 syms) -> low 6 out, high 2 saved!
        l2_out    = {l2_in[39:0], ci_dly2_r};
        ci_nxt2_c = l2_in[59:40];

        // Lane 3 (delay = 0 RS syms)
        l3_out    = l3_in;

        for (s_i = 0; s_i < 6; s_i = s_i + 1) begin
            ci_out_240_c[(s_i*4 + 0)*10 +: 10] = l0_out[s_i*10 +: 10];
            ci_out_240_c[(s_i*4 + 1)*10 +: 10] = l1_out[s_i*10 +: 10];
            ci_out_240_c[(s_i*4 + 2)*10 +: 10] = l2_out[s_i*10 +: 10];
            ci_out_240_c[(s_i*4 + 3)*10 +: 10] = l3_out[s_i*10 +: 10];
        end

        // Encode 2 Hamming(128,120) codewords
        for (cw_i = 0; cw_i < 2; cw_i = cw_i + 1) begin
            cw_info = ci_out_240_c[cw_i*120 +: 120];
            cw_par  = 8'h00;
            for (m_i = 0; m_i < 60; m_i = m_i + 1) begin
                if (cw_info[2*m_i] ^ cw_info[2*m_i + 1]) begin
                    cw_par = cw_par ^ h_col_mask(m_i);
                end
            end
            cw_bits[cw_i] = {cw_par, cw_info};
        end

        // Gray map + inner_il = 2 symbol interleaving (128 wire PAM-4 symbols = 4 beats x 32)
        for (m_i = 0; m_i < 64; m_i = m_i + 1) begin
            s_ev = bits2gray_sym(cw_bits[0][2*m_i], cw_bits[0][2*m_i + 1]);
            s_od = bits2gray_sym(cw_bits[1][2*m_i], cw_bits[1][2*m_i + 1]);
            t2_syms_new_c[(2*m_i)*2     +: 2] = s_ev;
            t2_syms_new_c[(2*m_i + 1)*2 +: 2] = s_od;
        end
    end

    // Current beat's 32 unprecoded & wire symbols
    logic [63:0] cur_unprec_c, cur_wire_c;
    logic [1:0]  pm_c, sym_u, sym_p;
    integer j_i;
    always_comb begin
        if (track2_en) begin
            if (beat_r == 2'd0) begin
                cur_unprec_c = t2_syms_new_c[0 +: 64];
            end else begin
                cur_unprec_c = t2_syms_buf_r[beat_r*64 +: 64];
            end
        end else begin
            for (j_i = 0; j_i < 32; j_i = j_i + 1) begin
                cur_unprec_c[j_i*2 +: 2] = bits2gray_sym(prbs_64_c[2*j_i], prbs_64_c[2*j_i + 1]);
            end
        end

        pm_c = prec_mem_r;
        for (j_i = 0; j_i < 32; j_i = j_i + 1) begin
            sym_u = cur_unprec_c[j_i*2 +: 2];
            if (prec_en && !track2_en) begin
                sym_p = sym_u - pm_c; // exact mod-4 (sym_u - mem) & 3
                pm_c  = sym_p;
            end else begin
                sym_p = sym_u;
            end
            cur_wire_c[j_i*2 +: 2] = sym_p;
        end
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            prbs_r               <= 31'h5A3C9EF;
            beat_r               <= 2'd0;
            prec_mem_r           <= 2'd0;
            ci_dly0_r            <= '0;
            ci_dly1_r            <= '0;
            ci_dly2_r            <= '0;
            t2_syms_buf_r        <= '0;
            t2_outer_buf_r       <= '0;
            t2_inner_buf_r       <= '0;
            tx_valid_out         <= 1'b0;
            tx_beat_idx_out      <= 2'd0;
            tx_wire_syms_out     <= '0;
            tx_unprec_syms_out   <= '0;
            tx_t2_frame_vld_out  <= 1'b0;
            tx_t2_outer_bits_out <= '0;
            tx_t2_inner_bits_out <= '0;
        end else if (step_en) begin
            tx_valid_out       <= 1'b1;
            tx_beat_idx_out    <= beat_r;
            tx_wire_syms_out   <= cur_wire_c;
            tx_unprec_syms_out <= cur_unprec_c;
            prec_mem_r         <= pm_c;

            if (track2_en) begin
                beat_r <= beat_r + 2'd1;
                if (beat_r == 2'd0) begin
                    prbs_r              <= sr_t2;
                    ci_dly0_r           <= ci_nxt0_c;
                    ci_dly1_r           <= ci_nxt1_c;
                    ci_dly2_r           <= ci_nxt2_c;
                    t2_syms_buf_r       <= t2_syms_new_c;
                    t2_outer_buf_r      <= prbs_240_c;
                    t2_inner_buf_r      <= ci_out_240_c;
                    tx_t2_frame_vld_out <= 1'b0;
                end else if (beat_r == 2'd3) begin
                    tx_t2_frame_vld_out  <= 1'b1;
                    tx_t2_outer_bits_out <= t2_outer_buf_r;
                    tx_t2_inner_bits_out <= t2_inner_buf_r;
                end else begin
                    tx_t2_frame_vld_out <= 1'b0;
                end
            end else begin
                prbs_r              <= sr_t1;
                beat_r              <= beat_r + 2'd1;
                tx_t2_frame_vld_out <= 1'b0;
            end
        end else begin
            tx_valid_out        <= 1'b0;
            tx_t2_frame_vld_out <= 1'b0;
        end
    end
endmodule
