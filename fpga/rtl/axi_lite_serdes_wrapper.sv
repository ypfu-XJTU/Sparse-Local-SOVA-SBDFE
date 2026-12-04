// =============================================================================
// ZCU104 PS <-> PL AXI4-Lite Memory-Mapped Wrapper (`axi_lite_serdes_wrapper.sv`)
// Connects Zynq UltraScale+ MPSoC `M_AXI_HPM0_LPD` (32-bit AXI4-Lite @ 150-250 MHz)
// directly to `zcu104_serdes_eval_top`, providing:
//   0x000 : CTRL_REG  [0]=run_en, [1]=clear_cnt, [2]=track2_en, [3]=prec_en,
//                     [6:4]=pace_div, [12:8]=cursor_dly, [19:16]=alpha_th, [26:20]=alpha_sova
//   0x004 : NOISE_CFG [13:0]=noise_scale_q8, [31:16]=warmup_beats
//   0x010..0x074 : 26 x 12-bit signed IEEE SBR channel taps `h_ch_q10[0..25]`
//   0x080..0x090 : 5 x 10-bit signed noise-coloring FIR taps `g_noise_q8[0..4]`
//   0x0A0..0x0D8 : up to 15 x 10-bit signed FFE taps `w_ffe[0..14]`
//   0x0E0..0x0EC : 4 x 7-bit signed near DFE taps `b_near[0..3]`
//   0x0F0..0x100 : 5 x 4-bit signed far DFE taps `b_far[0..4]`
//   0x200..0x25C : 12 x 64-bit (Lo/Hi 32b atomic shadow-latched!) live telemetry counters
// =============================================================================
module axi_lite_serdes_wrapper #(
    parameter int EQ_ARCH  = 4,
    parameter int N_FFE_P  = (EQ_ARCH == 2) ? 15 : 8,
    parameter int ADDR_W   = 10
) (
    input  logic                s_axi_aclk,
    input  logic                s_axi_aresetn,

    input  logic [ADDR_W-1:0]   s_axi_awaddr,
    input  logic                s_axi_awvalid,
    output logic                s_axi_awready,
    input  logic [31:0]         s_axi_wdata,
    input  logic [3:0]          s_axi_wstrb,
    input  logic                s_axi_wvalid,
    output logic                s_axi_wready,
    output logic [1:0]          s_axi_bresp,
    output logic                s_axi_bvalid,
    input  logic                s_axi_bready,

    input  logic [ADDR_W-1:0]   s_axi_araddr,
    input  logic                s_axi_arvalid,
    output logic                s_axi_arready,
    output logic [31:0]         s_axi_rdata,
    output logic [1:0]          s_axi_rresp,
    output logic                s_axi_rvalid,
    input  logic                s_axi_rready
);
    logic unused_strb;
    assign unused_strb = ^s_axi_wstrb;

    logic [31:0] ctrl_reg_r;
    logic [31:0] noise_cfg_r;
    logic [11:0] h_ch_r    [0:25];
    logic [9:0]  g_nfir_r  [0:4];
    logic [9:0]  w_ffe_r   [0:14];
    logic [6:0]  b_near_r  [0:3];
    logic [3:0]  b_far_r   [0:4];

    // Pack CSR arrays
    logic [26*12-1:0]     cfg_h_ch_bus;
    logic [5*10-1:0]      cfg_g_nf_bus;
    logic [N_FFE_P*10-1:0] cfg_w_ffe_bus;
    logic [4*7-1:0]       cfg_b_near_bus;
    logic [5*4-1:0]       cfg_b_far_bus;

    genvar gi;
    generate
        for (gi = 0; gi < 26; gi = gi + 1)      begin : pk_h  assign cfg_h_ch_bus[gi*12 +: 12]   = h_ch_r[gi];   end
        for (gi = 0; gi < 5;  gi = gi + 1)      begin : pk_g  assign cfg_g_nf_bus[gi*10 +: 10]   = g_nfir_r[gi]; end
        for (gi = 0; gi < N_FFE_P; gi = gi + 1) begin : pk_w  assign cfg_w_ffe_bus[gi*10 +: 10]  = w_ffe_r[gi];  end
        for (gi = 0; gi < 4;  gi = gi + 1)      begin : pk_bn assign cfg_b_near_bus[gi*7 +: 7]   = b_near_r[gi]; end
        for (gi = 0; gi < 5;  gi = gi + 1)      begin : pk_bf assign cfg_b_far_bus[gi*4 +: 4]    = b_far_r[gi];  end
    endgenerate

    // AXI4-Lite single-beat write channel
    wire wr_fire = s_axi_awvalid & s_axi_wvalid & (~s_axi_bvalid);
    assign s_axi_awready = wr_fire;
    assign s_axi_wready  = wr_fire;
    assign s_axi_bresp   = 2'b00;

    integer k;
    wire [7:0] w_idx = s_axi_awaddr[9:2];
    always_ff @(posedge s_axi_aclk or negedge s_axi_aresetn) begin
        if (!s_axi_aresetn) begin
            s_axi_bvalid <= 1'b0;
            ctrl_reg_r   <= 32'h000F_0500; // default cursor_dly=5, alpha_th=15
            noise_cfg_r  <= 32'h0020_0000; // default warmup=32 beats
            for (k = 0; k < 26; k = k + 1) h_ch_r[k]   <= 12'd0;
            for (k = 0; k < 5;  k = k + 1) g_nfir_r[k] <= (k == 0) ? 10'd256 : 10'd0;
            for (k = 0; k < 15; k = k + 1) w_ffe_r[k]  <= 10'd0;
            for (k = 0; k < 4;  k = k + 1) b_near_r[k] <= 7'd0;
            for (k = 0; k < 5;  k = k + 1) b_far_r[k]  <= 4'd0;
        end else begin
            if (wr_fire) begin
                s_axi_bvalid <= 1'b1;
                if (w_idx == 8'h00) ctrl_reg_r  <= s_axi_wdata;
                else if (w_idx == 8'h01) noise_cfg_r <= s_axi_wdata;
                else if (w_idx >= 8'h04 && w_idx < 8'h1E) h_ch_r[w_idx - 8'h04]   <= s_axi_wdata[11:0];
                else if (w_idx >= 8'h20 && w_idx < 8'h25) g_nfir_r[w_idx - 8'h20] <= s_axi_wdata[9:0];
                else if (w_idx >= 8'h28 && w_idx < 8'h37) w_ffe_r[w_idx - 8'h28]  <= s_axi_wdata[9:0];
                else if (w_idx >= 8'h38 && w_idx < 8'h3C) b_near_r[w_idx - 8'h38] <= s_axi_wdata[6:0];
                else if (w_idx >= 8'h3C && w_idx < 8'h41) b_far_r[w_idx - 8'h3C]  <= s_axi_wdata[3:0];
            end else if (s_axi_bvalid && s_axi_bready) begin
                s_axi_bvalid <= 1'b0;
            end
        end
    end

    // Instantiate Full Dual-Track Evaluator Core
    logic [63:0] st_cnt [0:11];
    zcu104_serdes_eval_top #(.EQ_ARCH(EQ_ARCH), .N_FFE_P(N_FFE_P)) u_eval (
        .clk                   (s_axi_aclk),
        .rst_n                 (s_axi_aresetn),
        .ctrl_run_en           (ctrl_reg_r[0]),
        .ctrl_clear_cnt        (ctrl_reg_r[1]),
        .ctrl_track2_en        (ctrl_reg_r[2]),
        .ctrl_prec_en          (ctrl_reg_r[3]),
        .ctrl_pace_div         (ctrl_reg_r[6:4]),
        .ctrl_cursor_dly       (ctrl_reg_r[12:8]),
        .ctrl_warmup_beats     (noise_cfg_r[31:16]),
        .ctrl_noise_scale_q8   (noise_cfg_r[13:0]),
        .cfg_h_ch_q10          (cfg_h_ch_bus),
        .cfg_g_noise_q8        (cfg_g_nf_bus),
        .cfg_w_ffe             (cfg_w_ffe_bus),
        .cfg_b_near            (cfg_b_near_bus),
        .cfg_b_far             (cfg_b_far_bus),
        .cfg_alpha_sova        (ctrl_reg_r[26:20]),
        .cfg_alpha_th          (ctrl_reg_r[19:16]),
        .stat_tot_bits         (st_cnt[0]),
        .stat_pre_sym_errs     (st_cnt[1]),
        .stat_pre_bit_errs     (st_cnt[2]),
        .stat_consec_errs      (st_cnt[3]),
        .stat_post_inner_bits  (st_cnt[4]),
        .stat_post_inner_errs  (st_cnt[5]),
        .stat_kp4_frames       (st_cnt[6]),
        .stat_kp4_frame_errs   (st_cnt[7]),
        .stat_kp4_post_bit_errs(st_cnt[8]),
        .stat_subgrp_cycles    (st_cnt[9]),
        .stat_eng_act_sum      (st_cnt[10]),
        .stat_subgrp_ovf_cnt   (st_cnt[11])
    );

    // Atomic 64-bit counter readback (reading Lo word at 0x200 + 8*i latches Hi word!)
    logic [31:0] hi_shadow_r;
    wire rd_fire = s_axi_arvalid & (~s_axi_rvalid);
    assign s_axi_arready = rd_fire;
    assign s_axi_rresp   = 2'b00;

    wire [7:0] r_idx = s_axi_araddr[9:2];
    wire [3:0] c_id  = (r_idx - 8'h80) >> 1;
    always_ff @(posedge s_axi_aclk or negedge s_axi_aresetn) begin
        if (!s_axi_aresetn) begin
            s_axi_rvalid <= 1'b0;
            s_axi_rdata  <= 32'd0;
            hi_shadow_r  <= 32'd0;
        end else begin
            if (rd_fire) begin
                s_axi_rvalid <= 1'b1;
                if (r_idx == 8'h00) s_axi_rdata <= ctrl_reg_r;
                else if (r_idx == 8'h01) s_axi_rdata <= noise_cfg_r;
                else if (r_idx >= 8'h80 && r_idx < 8'h98) begin
                    if (!r_idx[0]) begin
                        s_axi_rdata <= st_cnt[c_id][31:0];
                        hi_shadow_r <= st_cnt[c_id][63:32];
                    end else begin
                        s_axi_rdata <= hi_shadow_r;
                    end
                end else begin
                    s_axi_rdata <= 32'hCAFE_2026;
                end
            end else if (s_axi_rvalid && s_axi_rready) begin
                s_axi_rvalid <= 1'b0;
            end
        end
    end
endmodule
