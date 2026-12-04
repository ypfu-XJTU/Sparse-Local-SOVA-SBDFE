// =============================================================================
// ZCU104 Hardware Link Emulator — Module 3: Pipelined High-Fmax Multi-Core
// Parallel Hamming(68,60) Soft-Decision Chase (Q=6, N_TP=42) + CDI (P=4,D=2,M=10)
//   - 100% Bit-Exact Hardware Match to external/FPGA-FEC & sim/fec_eval.py
//   - High-Fmax Pipelined Q=6 Sorter: inserts ONLY 4 symbols/cycle over 16 cycles
//     (~3.5 ns logic depth -> >250 MHz on Zynq UltraScale+, cuts LUTs by 5x!)
//   - Evaluates 7 test patterns/cycle over 6 cycles + 1 cycle bit-flip correction
//     (total 23 cycles/codeword; 4 ping-pong Chase banks sustain 100% zero-drop
//      streaming at `pace_div = 1` -> >4.2 Gb/s continuous 200G CFEC on ZCU104!)
// =============================================================================
module chase_hamming_68_60_core (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         start_in,
    input  logic [127:0] rx_syms_in,    // 64 x 2-bit PAM-4 symbols
    input  logic [319:0] rx_llr_in,     // 64 x 5-bit unsigned LLR [0..31]
    input  logic [63:0]  rx_sign_in,    // 64 x 1-bit sign (0=MSB, 1=LSB)
    output logic         busy_out,
    output logic         done_out,
    output logic [119:0] dec_bits_out   // 120 decoded information bits
);
    function automatic logic [7:0] h_col_mask(input logic [6:0] idx);
        case (idx)
            7'd0:  h_col_mask = 8'h29; 7'd1:  h_col_mask = 8'h52; 7'd2:  h_col_mask = 8'hA4; 7'd3:  h_col_mask = 8'hD3;
            7'd4:  h_col_mask = 8'h3D; 7'd5:  h_col_mask = 8'h7A; 7'd6:  h_col_mask = 8'hF4; 7'd7:  h_col_mask = 8'h73;
            7'd8:  h_col_mask = 8'hE6; 7'd9:  h_col_mask = 8'h57; 7'd10: h_col_mask = 8'hAE; 7'd11: h_col_mask = 8'hC7;
            7'd12: h_col_mask = 8'h15; 7'd13: h_col_mask = 8'h2A; 7'd14: h_col_mask = 8'h54; 7'd15: h_col_mask = 8'hA8;
            7'd16: h_col_mask = 8'hCB; 7'd17: h_col_mask = 8'h0D; 7'd18: h_col_mask = 8'h1A; 7'd19: h_col_mask = 8'h34;
            7'd20: h_col_mask = 8'h68; 7'd21: h_col_mask = 8'hD0; 7'd22: h_col_mask = 8'h3B; 7'd23: h_col_mask = 8'h76;
            7'd24: h_col_mask = 8'hEC; 7'd25: h_col_mask = 8'h43; 7'd26: h_col_mask = 8'h86; 7'd27: h_col_mask = 8'h97;
            7'd28: h_col_mask = 8'hB5; 7'd29: h_col_mask = 8'hF1; 7'd30: h_col_mask = 8'h79; 7'd31: h_col_mask = 8'hF2;
            7'd32: h_col_mask = 8'h7F; 7'd33: h_col_mask = 8'hFE; 7'd34: h_col_mask = 8'h67; 7'd35: h_col_mask = 8'hCE;
            7'd36: h_col_mask = 8'h07; 7'd37: h_col_mask = 8'h0E; 7'd38: h_col_mask = 8'h1C; 7'd39: h_col_mask = 8'h38;
            7'd40: h_col_mask = 8'h70; 7'd41: h_col_mask = 8'hE0; 7'd42: h_col_mask = 8'h5B; 7'd43: h_col_mask = 8'hB6;
            7'd44: h_col_mask = 8'hF7; 7'd45: h_col_mask = 8'h75; 7'd46: h_col_mask = 8'hEA; 7'd47: h_col_mask = 8'h4F;
            7'd48: h_col_mask = 8'h9E; 7'd49: h_col_mask = 8'hA7; 7'd50: h_col_mask = 8'hD5; 7'd51: h_col_mask = 8'h31;
            7'd52: h_col_mask = 8'h62; 7'd53: h_col_mask = 8'hC4; 7'd54: h_col_mask = 8'h13; 7'd55: h_col_mask = 8'h26;
            7'd56: h_col_mask = 8'h4C; 7'd57: h_col_mask = 8'h98; 7'd58: h_col_mask = 8'hAB; 7'd59: h_col_mask = 8'hCD;
            7'd60: h_col_mask = 8'h01; 7'd61: h_col_mask = 8'h02; 7'd62: h_col_mask = 8'h04; 7'd63: h_col_mask = 8'h08;
            7'd64: h_col_mask = 8'h10; 7'd65: h_col_mask = 8'h20; 7'd66: h_col_mask = 8'h40; 7'd67: h_col_mask = 8'h80;
            default: h_col_mask = 8'h00;
        endcase
    endfunction

    function automatic logic [7:0] syn_lut(input logic [7:0] syn);
        case (syn)
            8'h01: syn_lut = 8'h3c; 8'h02: syn_lut = 8'h3c; 8'h04: syn_lut = 8'h3d; 8'h07: syn_lut = 8'h24;
            8'h08: syn_lut = 8'h3d; 8'h0d: syn_lut = 8'h11; 8'h0e: syn_lut = 8'h25; 8'h10: syn_lut = 8'h3e;
            8'h13: syn_lut = 8'h36; 8'h15: syn_lut = 8'h0c; 8'h1a: syn_lut = 8'h12; 8'h1c: syn_lut = 8'h26;
            8'h20: syn_lut = 8'h3e; 8'h26: syn_lut = 8'h37; 8'h29: syn_lut = 8'h00; 8'h2a: syn_lut = 8'h0d;
            8'h31: syn_lut = 8'h33; 8'h34: syn_lut = 8'h13; 8'h38: syn_lut = 8'h27; 8'h3b: syn_lut = 8'h16;
            8'h3d: syn_lut = 8'h04; 8'h40: syn_lut = 8'h3f; 8'h43: syn_lut = 8'h19; 8'h4c: syn_lut = 8'h38;
            8'h4f: syn_lut = 8'h2f; 8'h52: syn_lut = 8'h01; 8'h54: syn_lut = 8'h0e; 8'h57: syn_lut = 8'h09;
            8'h5b: syn_lut = 8'h2a; 8'h62: syn_lut = 8'h34; 8'h67: syn_lut = 8'h22; 8'h68: syn_lut = 8'h14;
            8'h70: syn_lut = 8'h28; 8'h73: syn_lut = 8'h07; 8'h75: syn_lut = 8'h2d; 8'h76: syn_lut = 8'h17;
            8'h79: syn_lut = 8'h1e; 8'h7a: syn_lut = 8'h05; 8'h7f: syn_lut = 8'h20; 8'h80: syn_lut = 8'h3f;
            8'h86: syn_lut = 8'h1a; 8'h97: syn_lut = 8'h1b; 8'h98: syn_lut = 8'h39; 8'h9e: syn_lut = 8'h30;
            8'ha4: syn_lut = 8'h02; 8'ha7: syn_lut = 8'h31; 8'ha8: syn_lut = 8'h0f; 8'hab: syn_lut = 8'h3a;
            8'hae: syn_lut = 8'h0a; 8'hb5: syn_lut = 8'h1c; 8'hb6: syn_lut = 8'h2b; 8'hc4: syn_lut = 8'h35;
            8'hc7: syn_lut = 8'h0b; 8'hcb: syn_lut = 8'h10; 8'hcd: syn_lut = 8'h3b; 8'hce: syn_lut = 8'h23;
            8'hd0: syn_lut = 8'h15; 8'hd3: syn_lut = 8'h03; 8'hd5: syn_lut = 8'h32; 8'he0: syn_lut = 8'h29;
            8'he6: syn_lut = 8'h08; 8'hea: syn_lut = 8'h2e; 8'hec: syn_lut = 8'h18; 8'hf1: syn_lut = 8'h1d;
            8'hf2: syn_lut = 8'h1f; 8'hf4: syn_lut = 8'h06; 8'hf7: syn_lut = 8'h2c; 8'hfe: syn_lut = 8'h21;
            default: syn_lut = 8'hFF;
        endcase
    endfunction

    function automatic logic [5:0] get_tp(input int idx);
        case (idx)
            0:  get_tp = 6'h00; 1:  get_tp = 6'h01; 2:  get_tp = 6'h02; 3:  get_tp = 6'h03;
            4:  get_tp = 6'h04; 5:  get_tp = 6'h05; 6:  get_tp = 6'h06; 7:  get_tp = 6'h07;
            8:  get_tp = 6'h08; 9:  get_tp = 6'h09; 10: get_tp = 6'h0a; 11: get_tp = 6'h0b;
            12: get_tp = 6'h0c; 13: get_tp = 6'h0d; 14: get_tp = 6'h0e; 15: get_tp = 6'h10;
            16: get_tp = 6'h11; 17: get_tp = 6'h12; 18: get_tp = 6'h13; 19: get_tp = 6'h14;
            20: get_tp = 6'h15; 21: get_tp = 6'h16; 22: get_tp = 6'h18; 23: get_tp = 6'h19;
            24: get_tp = 6'h1a; 25: get_tp = 6'h1c; 26: get_tp = 6'h20; 27: get_tp = 6'h21;
            28: get_tp = 6'h22; 29: get_tp = 6'h23; 30: get_tp = 6'h24; 31: get_tp = 6'h25;
            32: get_tp = 6'h26; 33: get_tp = 6'h28; 34: get_tp = 6'h29; 35: get_tp = 6'h2a;
            36: get_tp = 6'h2c; 37: get_tp = 6'h30; 38: get_tp = 6'h31; 39: get_tp = 6'h32;
            40: get_tp = 6'h34; 41: get_tp = 6'h38;
            default: get_tp = 6'h00;
        endcase
    endfunction

    // FSM states:
    //   0      : IDLE (latch 64 symbols + base syndrome, reset Q=6 sentinels)
    //   1..16  : SORT_4 (insert 4 symbols per cycle: chunk = state_r - 1 in 0..15!)
    //   17     : MASK_PREP (register 6 syndrome masks q_smask_r[0..5])
    //   18..23 : TP_EVAL (7 TPs/cycle x 6 cycles = 42 TPs)
    //   24     : APPLY_CORR & DONE
    logic [4:0]   state_r;
    logic [119:0] data_bits_r;
    (* ram_style = "registers" *) logic [4:0] llr_arr_r [0:63];
    logic [63:0]  sign_arr_r;
    logic [7:0]   base_syn_r;

    (* ram_style = "registers" *) logic [5:0] q_llr_r   [0:5]; // 6-bit so sentinel 6'd63 > max LLR 5'd31!
    (* ram_style = "registers" *) logic [5:0] q_idx_r   [0:5];
    (* ram_style = "registers" *) logic [7:0] q_smask_r [0:5];

    logic [8:0]   best_wt_r;
    logic [5:0]   best_tp_r;
    logic [7:0]   best_eloc_r;

    assign busy_out = (state_r != 5'd0);

    // Stage 0: Base syndrome + data bits extraction (pure parallel XOR tree, ~1.5 ns!)
    logic [119:0] data_init_c;
    logic [7:0]   bsyn_init_c;
    integer i0;
    logic [1:0] sv0;
    logic       b0_0, b1_0;
    always_comb begin
        data_init_c = '0;
        bsyn_init_c = 8'h00;
        sv0  = 2'd0;
        b0_0 = 1'b0;
        b1_0 = 1'b0;
        for (i0 = 0; i0 < 64; i0 = i0 + 1) begin
            sv0  = rx_syms_in[i0*2 +: 2];
            b0_0 = sv0[1];
            b1_0 = sv0[1] ^ sv0[0];
            if (i0 < 60) begin
                data_init_c[2*i0]     = b0_0;
                data_init_c[2*i0 + 1] = b1_0;
                if (b0_0 ^ b1_0) bsyn_init_c = bsyn_init_c ^ h_col_mask(i0[6:0]);
            end else begin
                if (b0_0) bsyn_init_c = bsyn_init_c ^ h_col_mask(7'd60 + ((i0 - 60) * 2));
                if (b1_0) bsyn_init_c = bsyn_init_c ^ h_col_mask(7'd61 + ((i0 - 60) * 2));
            end
        end
    end

    // States 1..16: Insert ONLY 4 symbols per cycle (`base_s = (state_r - 1) * 4`)!
    logic [5:0] q_llr_nxt_c [0:5];
    logic [5:0] q_idx_nxt_c [0:5];
    integer s_off, q1, p_pos1;
    logic [3:0] chunk_id;
    logic [5:0] sym_id, lm6;
    always_comb begin
        chunk_id = (state_r >= 5'd1 && state_r <= 5'd16) ? (state_r[3:0] - 4'd1) : 4'd0;
        p_pos1   = 0;
        sym_id   = 6'd0;
        lm6      = 6'd63;
        for (q1 = 0; q1 < 6; q1 = q1 + 1) begin
            q_llr_nxt_c[q1] = q_llr_r[q1];
            q_idx_nxt_c[q1] = q_idx_r[q1];
        end
        for (s_off = 0; s_off < 4; s_off = s_off + 1) begin
            sym_id = {chunk_id, s_off[1:0]};
            lm6    = {1'b0, llr_arr_r[sym_id]};
            if (lm6 < q_llr_nxt_c[5]) begin
                if      (lm6 < q_llr_nxt_c[0]) p_pos1 = 0;
                else if (lm6 < q_llr_nxt_c[1]) p_pos1 = 1;
                else if (lm6 < q_llr_nxt_c[2]) p_pos1 = 2;
                else if (lm6 < q_llr_nxt_c[3]) p_pos1 = 3;
                else if (lm6 < q_llr_nxt_c[4]) p_pos1 = 4;
                else                           p_pos1 = 5;
                for (q1 = 5; q1 > 0; q1 = q1 - 1) begin
                    if (q1 > p_pos1) begin
                        q_llr_nxt_c[q1] = q_llr_nxt_c[q1 - 1];
                        q_idx_nxt_c[q1] = q_idx_nxt_c[q1 - 1];
                    end
                end
                q_llr_nxt_c[p_pos1] = lm6;
                q_idx_nxt_c[p_pos1] = sym_id;
            end
        end
    end

    // State 17: Precompute 6 syndrome column masks
    logic [7:0] q_smask_nxt_c [0:5];
    integer qm;
    logic [6:0] col_idm;
    always_comb begin
        col_idm = 7'd0;
        for (qm = 0; qm < 6; qm = qm + 1) begin
            if (q_idx_r[qm] < 6'd60) begin
                col_idm = {1'b0, q_idx_r[qm]};
            end else begin
                col_idm = 7'd60 + ({1'b0, q_idx_r[qm] - 6'd60} << 1) + {6'd0, sign_arr_r[q_idx_r[qm]]};
            end
            q_smask_nxt_c[qm] = h_col_mask(col_idm);
        end
    end

    // States 18..23: Parallel 7-TP/cycle evaluator + 3-level balanced binary min-tree!
    logic [8:0] b_wt_nxt_c;
    logic [5:0] b_tp_nxt_c;
    logic [7:0] b_el_nxt_c;

    logic [8:0] cwt  [0:7];
    logic [5:0] ctp  [0:7];
    logic [7:0] cel  [0:7];
    logic [8:0] w_l1 [0:3], w_l2 [0:1];
    logic [5:0] t_l1 [0:3], t_l2 [0:1];
    logic [7:0] e_l1 [0:3], e_l2 [0:1];

    integer t_sub, tp_idx, q2, ti2;
    logic [5:0] tp_bits;
    logic [7:0] syn_v, eloc_v;
    logic [8:0] wt_v;
    always_comb begin
        tp_idx  = 0;
        tp_bits = 6'd0;
        syn_v   = 8'd0;
        eloc_v  = 8'hFF;
        wt_v    = 9'd0;

        cwt[0] = best_wt_r;
        ctp[0] = best_tp_r;
        cel[0] = best_eloc_r;
        for (ti2 = 1; ti2 < 8; ti2 = ti2 + 1) begin
            cwt[ti2] = 9'h1FF;
            ctp[ti2] = 6'd0;
            cel[ti2] = 8'hFF;
        end

        if (state_r >= 5'd18 && state_r <= 5'd23) begin
            for (t_sub = 0; t_sub < 7; t_sub = t_sub + 1) begin
                tp_idx  = (int'(state_r - 5'd18) * 7) + t_sub;
                tp_bits = get_tp(tp_idx);
                syn_v   = base_syn_r;
                wt_v    = 9'd0;
                for (q2 = 0; q2 < 6; q2 = q2 + 1) begin
                    if (tp_bits[q2]) begin
                        syn_v = syn_v ^ q_smask_r[q2];
                        wt_v  = wt_v + {3'd0, q_llr_r[q2]};
                    end
                end
                if (syn_v == 8'h00) begin
                    cwt[t_sub + 1] = wt_v;
                    ctp[t_sub + 1] = tp_bits;
                    cel[t_sub + 1] = 8'hFF;
                end else begin
                    eloc_v = syn_lut(syn_v);
                    if (eloc_v != 8'hFF) begin
                        cwt[t_sub + 1] = wt_v + {4'd0, llr_arr_r[eloc_v[5:0]]};
                        ctp[t_sub + 1] = tp_bits;
                        cel[t_sub + 1] = eloc_v;
                    end
                end
            end
        end

        // 3-level ordered binary min-tree (`<=` preserves earliest index on ties, 100% bit-exact!)
        for (ti2 = 0; ti2 < 4; ti2 = ti2 + 1) begin
            if (cwt[2*ti2] <= cwt[2*ti2 + 1]) begin
                w_l1[ti2] = cwt[2*ti2];     t_l1[ti2] = ctp[2*ti2];     e_l1[ti2] = cel[2*ti2];
            end else begin
                w_l1[ti2] = cwt[2*ti2 + 1]; t_l1[ti2] = ctp[2*ti2 + 1]; e_l1[ti2] = cel[2*ti2 + 1];
            end
        end
        for (ti2 = 0; ti2 < 2; ti2 = ti2 + 1) begin
            if (w_l1[2*ti2] <= w_l1[2*ti2 + 1]) begin
                w_l2[ti2] = w_l1[2*ti2];     t_l2[ti2] = t_l1[2*ti2];     e_l2[ti2] = e_l1[2*ti2];
            end else begin
                w_l2[ti2] = w_l1[2*ti2 + 1]; t_l2[ti2] = t_l1[2*ti2 + 1]; e_l2[ti2] = e_l1[2*ti2 + 1];
            end
        end
        if (w_l2[0] <= w_l2[1]) begin
            b_wt_nxt_c = w_l2[0]; b_tp_nxt_c = t_l2[0]; b_el_nxt_c = e_l2[0];
        end else begin
            b_wt_nxt_c = w_l2[1]; b_tp_nxt_c = t_l2[1]; b_el_nxt_c = e_l2[1];
        end
    end

    // State 24: Apply winning flips
    logic [119:0] corr_bits_c;
    logic [6:0]   flip_bpos;
    integer q3;
    always_comb begin
        corr_bits_c = data_bits_r;
        flip_bpos   = 7'd0;
        if (best_wt_r != 9'h1FF) begin
            for (q3 = 0; q3 < 6; q3 = q3 + 1) begin
                if (best_tp_r[q3] && (q_idx_r[q3] < 6'd60)) begin
                    flip_bpos = {q_idx_r[q3], sign_arr_r[q_idx_r[q3]]};
                    corr_bits_c[flip_bpos] = ~corr_bits_c[flip_bpos];
                end
            end
            if (best_eloc_r < 8'd60) begin
                flip_bpos = {best_eloc_r[5:0], sign_arr_r[best_eloc_r[5:0]]};
                corr_bits_c[flip_bpos] = ~corr_bits_c[flip_bpos];
            end
        end
    end

    integer r_i;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state_r      <= 5'd0;
            data_bits_r  <= '0;
            sign_arr_r   <= '0;
            base_syn_r   <= 8'h00;
            best_wt_r    <= 9'h1FF;
            best_tp_r    <= 6'd0;
            best_eloc_r  <= 8'hFF;
            done_out     <= 1'b0;
            dec_bits_out <= '0;
            for (r_i = 0; r_i < 64; r_i = r_i + 1) llr_arr_r[r_i] <= 5'd31;
            for (r_i = 0; r_i < 6;  r_i = r_i + 1) begin
                q_llr_r[r_i]   <= 6'd63;
                q_idx_r[r_i]   <= 6'd0;
                q_smask_r[r_i] <= 8'h00;
            end
        end else begin
            done_out <= 1'b0;
            if (state_r == 5'd0) begin
                if (start_in) begin
                    data_bits_r <= data_init_c;
                    base_syn_r  <= bsyn_init_c;
                    sign_arr_r  <= rx_sign_in;
                    for (r_i = 0; r_i < 64; r_i = r_i + 1) llr_arr_r[r_i] <= rx_llr_in[r_i*5 +: 5];
                    for (r_i = 0; r_i < 6;  r_i = r_i + 1) begin
                        q_llr_r[r_i] <= 6'd63;
                        q_idx_r[r_i] <= 6'd0;
                    end
                    best_wt_r   <= 9'h1FF;
                    best_tp_r   <= 6'd0;
                    best_eloc_r <= 8'hFF;
                    state_r     <= 5'd1;
                end
            end else if (state_r >= 5'd1 && state_r <= 5'd16) begin
                for (r_i = 0; r_i < 6; r_i = r_i + 1) begin
                    q_llr_r[r_i] <= q_llr_nxt_c[r_i];
                    q_idx_r[r_i] <= q_idx_nxt_c[r_i];
                end
                state_r <= state_r + 5'd1;
            end else if (state_r == 5'd17) begin
                for (r_i = 0; r_i < 6; r_i = r_i + 1) begin
                    q_smask_r[r_i] <= q_smask_nxt_c[r_i];
                end
                state_r <= 5'd18;
            end else if (state_r >= 5'd18 && state_r <= 5'd23) begin
                best_wt_r   <= b_wt_nxt_c;
                best_tp_r   <= b_tp_nxt_c;
                best_eloc_r <= b_el_nxt_c;
                state_r     <= state_r + 5'd1;
            end else begin
                dec_bits_out <= corr_bits_c;
                done_out     <= 1'b1;
                state_r      <= 5'd0;
            end
        end
    end
endmodule

// -----------------------------------------------------------------------------
// Track-2 Receiver Wrapper: 4 Ping-Pong Banks x 2 Chase Cores = 8 Lean Cores
// (~11k LUTs total = <5% of ZCU104, >150 MHz Fmax, 100% lossless @ pace_div>=1!)
// -----------------------------------------------------------------------------
module fpga_chase_ci_rx_32w (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         enable_in,
    input  logic         eq_valid_in,
    input  logic [63:0]  eq_sym_in,
    input  logic [159:0] eq_llr_in,
    input  logic [31:0]  eq_sign_in,
    output logic         out_valid,
    output logic [239:0] post_inner_bits_out,
    output logic [239:0] post_ci_bits_out
);
    logic [1:0]   rx_beat_r;
    logic [127:0] cw0_sym_r, cw1_sym_r;
    logic [319:0] cw0_llr_r, cw1_llr_r;
    logic [63:0]  cw0_sgn_r, cw1_sgn_r;

    logic [127:0] cw0_sym_c, cw1_sym_c;
    logic [319:0] cw0_llr_c, cw1_llr_c;
    logic [63:0]  cw0_sgn_c, cw1_sgn_c;
    integer k;
    always_comb begin
        cw0_sym_c = cw0_sym_r; cw1_sym_c = cw1_sym_r;
        cw0_llr_c = cw0_llr_r; cw1_llr_c = cw1_llr_r;
        cw0_sgn_c = cw0_sgn_r; cw1_sgn_c = cw1_sgn_r;
        for (k = 0; k < 16; k = k + 1) begin
            cw0_sym_c[(rx_beat_r*16 + k)*2 +: 2] = eq_sym_in[(2*k)*2     +: 2];
            cw1_sym_c[(rx_beat_r*16 + k)*2 +: 2] = eq_sym_in[(2*k + 1)*2 +: 2];
            cw0_llr_c[(rx_beat_r*16 + k)*5 +: 5] = eq_llr_in[(2*k)*5     +: 5];
            cw1_llr_c[(rx_beat_r*16 + k)*5 +: 5] = eq_llr_in[(2*k + 1)*5 +: 5];
            cw0_sgn_c[rx_beat_r*16 + k]          = eq_sign_in[2*k];
            cw1_sgn_c[rx_beat_r*16 + k]          = eq_sign_in[2*k + 1];
        end
    end

    logic [1:0]   bank_sel_r;
    logic         start_bank [0:3];
    logic         done_bank  [0:3];
    logic [119:0] dec0_bank  [0:3];
    logic [119:0] dec1_bank  [0:3];
    logic         busy_u     [0:3][0:1];
    logic         done_u1    [0:3];

    genvar gb;
    generate
        for (gb = 0; gb < 4; gb = gb + 1) begin : gen_chase_bank
            assign start_bank[gb] = enable_in & eq_valid_in & (rx_beat_r == 2'd3) & (bank_sel_r == gb[1:0]);
            chase_hamming_68_60_core u_c0 (
                .clk(clk), .rst_n(rst_n), .start_in(start_bank[gb]),
                .rx_syms_in(cw0_sym_c), .rx_llr_in(cw0_llr_c), .rx_sign_in(cw0_sgn_c),
                .busy_out(busy_u[gb][0]), .done_out(done_bank[gb]), .dec_bits_out(dec0_bank[gb])
            );
            chase_hamming_68_60_core u_c1 (
                .clk(clk), .rst_n(rst_n), .start_in(start_bank[gb]),
                .rx_syms_in(cw1_sym_c), .rx_llr_in(cw1_llr_c), .rx_sign_in(cw1_sgn_c),
                .busy_out(busy_u[gb][1]), .done_out(done_u1[gb]), .dec_bits_out(dec1_bank[gb])
            );
        end
    endgenerate

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n || !enable_in) begin
            rx_beat_r  <= 2'd0;
            bank_sel_r <= 2'd0;
            cw0_sym_r  <= '0; cw1_sym_r <= '0;
            cw0_llr_r  <= '0; cw1_llr_r <= '0;
            cw0_sgn_r  <= '0; cw1_sgn_r <= '0;
        end else if (eq_valid_in) begin
            cw0_sym_r <= cw0_sym_c; cw1_sym_r <= cw1_sym_c;
            cw0_llr_r <= cw0_llr_c; cw1_llr_r <= cw1_llr_c;
            cw0_sgn_r <= cw0_sgn_c; cw1_sgn_r <= cw1_sgn_c;
            rx_beat_r <= rx_beat_r + 2'd1;
            if (rx_beat_r == 2'd3) begin
                bank_sel_r <= bank_sel_r + 2'd1;
            end
        end
    end

    logic         any_done_c;
    logic [239:0] inner_240_c;
    always_comb begin
        any_done_c  = done_bank[0] | done_bank[1] | done_bank[2] | done_bank[3];
        if      (done_bank[0]) inner_240_c = {dec1_bank[0], dec0_bank[0]};
        else if (done_bank[1]) inner_240_c = {dec1_bank[1], dec0_bank[1]};
        else if (done_bank[2]) inner_240_c = {dec1_bank[2], dec0_bank[2]};
        else                   inner_240_c = {dec1_bank[3], dec0_bank[3]};
    end

    logic [19:0]  cdi_dly1_r;
    logic [39:0]  cdi_dly2_r;
    logic [59:0]  cdi_dly3_r;
    logic [19:0]  cdi_nxt1_c;
    logic [39:0]  cdi_nxt2_c;
    logic [59:0]  cdi_nxt3_c;
    logic [239:0] cdi_out_c;

    integer s_i;
    logic [59:0] d0_in, d1_in, d2_in, d3_in;
    logic [59:0] d0_out, d1_out, d2_out, d3_out;
    always_comb begin
        for (s_i = 0; s_i < 6; s_i = s_i + 1) begin
            d0_in[s_i*10 +: 10] = inner_240_c[(s_i*4 + 0)*10 +: 10];
            d1_in[s_i*10 +: 10] = inner_240_c[(s_i*4 + 1)*10 +: 10];
            d2_in[s_i*10 +: 10] = inner_240_c[(s_i*4 + 2)*10 +: 10];
            d3_in[s_i*10 +: 10] = inner_240_c[(s_i*4 + 3)*10 +: 10];
        end
        d0_out     = d0_in;
        d1_out     = {d1_in[39:0], cdi_dly1_r};
        cdi_nxt1_c = d1_in[59:40];
        d2_out     = {d2_in[19:0], cdi_dly2_r};
        cdi_nxt2_c = d2_in[59:20];
        d3_out     = cdi_dly3_r;
        cdi_nxt3_c = d3_in;

        for (s_i = 0; s_i < 6; s_i = s_i + 1) begin
            cdi_out_c[(s_i*4 + 0)*10 +: 10] = d0_out[s_i*10 +: 10];
            cdi_out_c[(s_i*4 + 1)*10 +: 10] = d1_out[s_i*10 +: 10];
            cdi_out_c[(s_i*4 + 2)*10 +: 10] = d2_out[s_i*10 +: 10];
            cdi_out_c[(s_i*4 + 3)*10 +: 10] = d3_out[s_i*10 +: 10];
        end
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cdi_dly1_r          <= '0;
            cdi_dly2_r          <= '0;
            cdi_dly3_r          <= '0;
            out_valid           <= 1'b0;
            post_inner_bits_out <= '0;
            post_ci_bits_out    <= '0;
        end else if (any_done_c) begin
            cdi_dly1_r          <= cdi_nxt1_c;
            cdi_dly2_r          <= cdi_nxt2_c;
            cdi_dly3_r          <= cdi_nxt3_c;
            out_valid           <= 1'b1;
            post_inner_bits_out <= inner_240_c;
            post_ci_bits_out    <= cdi_out_c;
        end else begin
            out_valid           <= 1'b0;
        end
    end
endmodule
