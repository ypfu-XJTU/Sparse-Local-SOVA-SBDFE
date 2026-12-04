// =============================================================================
// Pipelined Strictly Local L_g:M_g Tournament Min-Margin Arbiter
// (arbiter_min_margin.sv)
//   - L_g = 16 lanes, 4-bit unsigned margin4 [0..14] (15 = not uncertain)
//   - Latency = M_G cycles (1 tiny 16->1 4-bit binary min-tree per cycle -> ~0.35ns!)
//   - Deterministic tie-breaker: strict `<` left-to-right (lower lane index wins!)
//   - Zero O(L_g^2) full comparator matrix!
// =============================================================================
module arbiter_min_margin #(
    parameter int L_G = 16,
    parameter int M_G = 3
) (
    input  logic              clk,
    input  logic              rst_n,
    input  logic              valid_in,
    input  logic [L_G*4-1:0]  marg4_in,
    input  logic [L_G-1:0]    allow_in,
    output logic              valid_out,
    output logic [M_G-1:0]    pick_valid,
    output logic [M_G*4-1:0]  pick_idx,
    output logic [M_G*4-1:0]  pick_m4
);
    // Single 16->1 4-bit tournament min-tree (15 x 4-bit comparators)
    function automatic logic [8:0] min16_tree(
        input logic [L_G*4-1:0] m_bus,
        input logic [L_G-1:0]   v_mask
    );
        logic [3:0] m0 [0:15], i0 [0:15];
        logic [3:0] m1 [0:7],  i1 [0:7];
        logic [3:0] m2 [0:3],  i2 [0:3];
        logic [3:0] m3 [0:1],  i3 [0:1];
        logic [3:0] m4, i4;
        logic       ok;
        integer k;
        begin
            for (k = 0; k < 16; k = k + 1) begin
                m0[k] = v_mask[k] ? m_bus[k*4 +: 4] : 4'd15;
                i0[k] = k[3:0];
            end
            for (k = 0; k < 8; k = k + 1) begin
                if (m0[2*k + 1] < m0[2*k]) begin
                    m1[k] = m0[2*k + 1]; i1[k] = i0[2*k + 1];
                end else begin
                    m1[k] = m0[2*k];     i1[k] = i0[2*k];
                end
            end
            for (k = 0; k < 4; k = k + 1) begin
                if (m1[2*k + 1] < m1[2*k]) begin
                    m2[k] = m1[2*k + 1]; i2[k] = i1[2*k + 1];
                end else begin
                    m2[k] = m1[2*k];     i2[k] = i1[2*k];
                end
            end
            for (k = 0; k < 2; k = k + 1) begin
                if (m2[2*k + 1] < m2[2*k]) begin
                    m3[k] = m2[2*k + 1]; i3[k] = i2[2*k + 1];
                end else begin
                    m3[k] = m2[2*k];     i3[k] = i2[2*k];
                end
            end
            if (m3[1] < m3[0]) begin
                m4 = m3[1]; i4 = i3[1];
            end else begin
                m4 = m3[0]; i4 = i3[0];
            end
            ok = (m4 < 4'd15);
            min16_tree = {ok, m4, i4};
        end
    endfunction

    logic             v_pipe    [0:M_G];
    logic [L_G*4-1:0] m_pipe    [0:M_G];
    logic [L_G-1:0]   mask_pipe [0:M_G];
    logic [M_G-1:0]   pv_pipe   [0:M_G];
    logic [M_G*4-1:0] pi_pipe   [0:M_G];
    logic [M_G*4-1:0] pm_pipe   [0:M_G];

    assign v_pipe[0]    = valid_in;
    assign m_pipe[0]    = marg4_in;
    assign mask_pipe[0] = allow_in;
    assign pv_pipe[0]   = '0;
    assign pi_pipe[0]   = '0;
    assign pm_pipe[0]   = '0;

    genvar gs;
    generate
        for (gs = 0; gs < M_G; gs = gs + 1) begin : gen_arb_stg
            logic [8:0]       win_c;
            logic [L_G-1:0]   next_mask_c;
            logic [M_G-1:0]   next_pv_c;
            logic [M_G*4-1:0] next_pi_c;
            logic [M_G*4-1:0] next_pm_c;

            always_comb begin
                win_c       = min16_tree(m_pipe[gs], mask_pipe[gs]);
                next_mask_c = mask_pipe[gs];
                if (win_c[8]) begin
                    next_mask_c[win_c[3:0]] = 1'b0;
                end
                next_pv_c             = pv_pipe[gs];
                next_pv_c[gs]         = win_c[8];
                next_pi_c             = pi_pipe[gs];
                next_pi_c[gs*4 +: 4]  = win_c[3:0];
                next_pm_c             = pm_pipe[gs];
                next_pm_c[gs*4 +: 4]  = win_c[7:4];
            end

            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    v_pipe[gs+1]    <= 1'b0;
                    m_pipe[gs+1]    <= '0;
                    mask_pipe[gs+1] <= '0;
                    pv_pipe[gs+1]   <= '0;
                    pi_pipe[gs+1]   <= '0;
                    pm_pipe[gs+1]   <= '0;
                end else begin
                    v_pipe[gs+1]    <= v_pipe[gs];
                    m_pipe[gs+1]    <= m_pipe[gs];
                    mask_pipe[gs+1] <= next_mask_c;
                    pv_pipe[gs+1]   <= next_pv_c;
                    pi_pipe[gs+1]   <= next_pi_c;
                    pm_pipe[gs+1]   <= next_pm_c;
                end
            end
        end
    endgenerate

    assign valid_out  = v_pipe[M_G];
    assign pick_valid = pv_pipe[M_G];
    assign pick_idx   = pi_pipe[M_G];
    assign pick_m4    = pm_pipe[M_G];
endmodule
