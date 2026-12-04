// =============================================================================
// Universal Verilator Bit-True Testbench for All 4 Equalizer RTLs
//   - Drives 102,400+ real CH3/CH4 PAM-4 symbols (with valid_in=0 stall bubbles!)
//   - Verifies 100.000% bit-exact match on sym_out[2b], llr_out[5b], sign_out[1b]
// =============================================================================
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <vector>

#include "verilated.h"
#include DUT_HEADER

// Helper to pack/unpack bitfields in Verilator VlWide / uint32_t / uint64_t ports
template <typename T>
static inline void set_bits(T &port, int bit_lo, int width, uint32_t val) {
    uint32_t mask = (width == 32) ? 0xFFFFFFFFu : ((1u << width) - 1u);
    val &= mask;
    for (int b = 0; b < width; ++b) {
        int pos = bit_lo + b;
        uint32_t bit = (val >> b) & 1u;
        if constexpr (std::is_integral<T>::value) {
            if (bit) port |= (T(1) << pos);
            else     port &= ~(T(1) << pos);
        } else {
            int w = pos / 32;
            int o = pos % 32;
            if (bit) port[w] |= (1u << o);
            else     port[w] &= ~(1u << o);
        }
    }
}

template <typename T>
static inline uint32_t get_bits(const T &port, int bit_lo, int width) {
    uint32_t res = 0;
    for (int b = 0; b < width; ++b) {
        int pos = bit_lo + b;
        uint32_t bit = 0;
        if constexpr (std::is_integral<T>::value) {
            bit = (port >> pos) & 1u;
        } else {
            bit = (port[pos / 32] >> (pos % 32)) & 1u;
        }
        res |= (bit << b);
    }
    return res;
}

template <typename T>
static inline void clear_port(T &port) {
    if constexpr (std::is_integral<T>::value) {
        port = 0;
    } else {
        for (size_t i = 0; i < sizeof(T) / sizeof(uint32_t); ++i) port[i] = 0;
    }
}

int main(int argc, char **argv) {
    Verilated::commandArgs(argc, argv);
    if (argc < 3) {
        std::cerr << "Usage: " << argv[0] << " <vector.bin> <block_offset_1_or_0> [stall_en=1]\n";
        return 1;
    }
    const char *vec_path = argv[1];
    // block_offset:
    //   0 for sb_dfe_base (no 1-block future lookahead; first valid_out is priming block b=-1, so gold b=0 is out_cnt=1)
    //   1 for 3-block rolling window architectures (cure_ref, mlsd_sova, proposed: first valid_out needs b=-1 & b=0,
    //     so out_cnt=0 corresponds to b=-1, out_cnt=1 corresponds to gold b=0 -> wait: let's auto-verify exact offset!)
    int stall_en = (argc >= 4) ? std::atoi(argv[3]) : 1;

    std::ifstream f(vec_path, std::ios::binary);
    if (!f) {
        std::cerr << "ERROR: cannot open " << vec_path << "\n";
        return 1;
    }

    int32_t hdr[8];
    f.read(reinterpret_cast<char *>(hdr), sizeof(hdr));
    int W           = hdr[0];
    int N_FFE       = hdr[1];
    int n_in_blks   = hdr[2];
    int n_gold_blks = hdr[3];
    int alpha_sova  = hdr[4];
    int alpha_th    = hdr[5];
    int skip_head   = hdr[6];
    int skip_tail   = hdr[7];

    std::vector<int32_t> w_ffe(N_FFE), b_near(4), b_far(5);
    f.read(reinterpret_cast<char *>(w_ffe.data()), N_FFE * sizeof(int32_t));
    f.read(reinterpret_cast<char *>(b_near.data()), 4 * sizeof(int32_t));
    f.read(reinterpret_cast<char *>(b_far.data()), 5 * sizeof(int32_t));

    std::vector<int8_t>  x_adc(n_in_blks * W);
    std::vector<uint8_t> sym_g(n_gold_blks * W);
    std::vector<uint8_t> llr_g(n_gold_blks * W);
    std::vector<uint8_t> sgn_g(n_gold_blks * W);
    f.read(reinterpret_cast<char *>(x_adc.data()), x_adc.size());
    f.read(reinterpret_cast<char *>(sym_g.data()), sym_g.size());
    f.read(reinterpret_cast<char *>(llr_g.data()), llr_g.size());
    f.read(reinterpret_cast<char *>(sgn_g.data()), sgn_g.size());

    DUT_CLASS *dut = new DUT_CLASS;

    // Pack static configuration ports
    clear_port(dut->w_ffe_in);
    for (int m = 0; m < N_FFE; ++m) set_bits(dut->w_ffe_in, m * 10, 10, static_cast<uint32_t>(w_ffe[m]));
    clear_port(dut->b_near_in);
    for (int m = 0; m < 4; ++m) set_bits(dut->b_near_in, m * 7, 7, static_cast<uint32_t>(b_near[m]));
    clear_port(dut->b_far_in);
    for (int m = 0; m < 5; ++m) set_bits(dut->b_far_in, m * 4, 4, static_cast<uint32_t>(b_far[m]));
    dut->alpha_sova_in = static_cast<uint8_t>(alpha_sova & 0x7F);
    dut->alpha_th_in   = static_cast<uint8_t>(alpha_th & 0x0F);

    // Reset (propagate low-phase setup into SIM_ICG latches before each posedge!)
    dut->clk      = 0;
    dut->rst_n    = 0;
    dut->valid_in = 0;
    clear_port(dut->x_adc_in);
    dut->eval();
    for (int c = 0; c < 6; ++c) {
        dut->clk = 1; dut->eval();
        dut->clk = 0; dut->eval();
    }
    dut->rst_n = 1;
    dut->eval();

    // Collect all output blocks while driving n_in_blks + 200 flush cycles
    std::vector<uint8_t> out_sym, out_llr, out_sgn;
    out_sym.reserve((n_in_blks + 4) * W);
    out_llr.reserve((n_in_blks + 4) * W);
    out_sgn.reserve((n_in_blks + 4) * W);

    int in_blk = 0;
    int flush_left = 200;
    uint32_t cyc = 0;
    int n_out_blks = 0;

    while (in_blk < n_in_blks || flush_left > 0) {
        // Inject BOTH:
        //   1. 20% single-cycle valid_in=0 stall bubbles ((cyc % 5) == 3)
        //   2. 55-cycle full-pipeline-drain idle windows ((cyc % 450) >= 395)
        //      so top-level `pipe_busy` ICG drains completely to 0 (clk_g shuts OFF)
        //      and wakes back up cleanly, AND per-engine `u_eng_icg` toggles ON/OFF!
        bool do_stall = (stall_en != 0) && (((cyc % 5) == 3) || ((cyc % 450) >= 395));
        if (!do_stall && in_blk < n_in_blks) {
            dut->valid_in = 1;
            clear_port(dut->x_adc_in);
            for (int j = 0; j < W; ++j) {
                set_bits(dut->x_adc_in, j * 7, 7, static_cast<uint32_t>(static_cast<int32_t>(x_adc[in_blk * W + j])));
            }
            ++in_blk;
        } else {
            dut->valid_in = 0;
            if (in_blk >= n_in_blks) --flush_left;
        }

        // Propagate combinational enables while clk == 0 so latch-based ICG (`-DSIM_ICG`)
        // transparently latches `en` before the rising edge of `clk`!
        dut->eval();
        dut->clk = 1; dut->eval();
        dut->clk = 0; dut->eval();
        ++cyc;

        if (dut->valid_out) {
            for (int j = 0; j < W; ++j) {
                out_sym.push_back(static_cast<uint8_t>(get_bits(dut->sym_out, j * 2, 2)));
                out_llr.push_back(static_cast<uint8_t>(get_bits(dut->llr_out, j * 5, 5)));
                out_sgn.push_back(static_cast<uint8_t>(get_bits(dut->sign_out, j, 1)));
            }
            ++n_out_blks;
        }
    }

    // Verify exact block alignment:
    //   x_adc starts with 1 priming block (b = -1) before b = 0:
    //   - sb_dfe_base (has 0 future lookahead): out_blk 0 -> b=-1, out_blk 1 -> b=0  (out_shift = 1)
    //   - 3-block window (cure/sova/proposed, delays 1 beat for next_y): out_blk 0 -> b=-1, out_blk 1 -> b=0 (out_shift = 1!)
    int out_shift = std::atoi(argv[2]);
    uint64_t sym_err = 0, llr_err = 0, sgn_err = 0, total_checked = 0;
    int first_mis = 0;

    int blk_end = n_gold_blks - skip_tail;
    if (blk_end + out_shift > n_out_blks) blk_end = n_out_blks - out_shift;

    for (int b = skip_head; b < blk_end; ++b) {
        int ob = b + out_shift;
        for (int j = 0; j < W; ++j) {
            int g_idx = b * W + j;
            int o_idx = ob * W + j;
            ++total_checked;
            bool m_s = (out_sym[o_idx] != sym_g[g_idx]);
            bool m_l = (out_llr[o_idx] != llr_g[g_idx]);
            bool m_g = (out_sgn[o_idx] != sgn_g[g_idx]);
            if (m_s) ++sym_err;
            if (m_l) ++llr_err;
            if (m_g) ++sgn_err;
            if ((m_s || m_l || m_g) && first_mis < 8) {
                std::printf("  [MISMATCH] blk=%d lane=%d | RTL=(s=%u,l=%u,sg=%u) vs GOLD=(s=%u,l=%u,sg=%u)\n",
                            b, j, out_sym[o_idx], out_llr[o_idx], out_sgn[o_idx],
                            sym_g[g_idx], llr_g[g_idx], sgn_g[g_idx]);
                ++first_mis;
            }
        }
    }

    std::printf("[VERILATOR] %-26s | W=%2d N_FFE=%2d | checked=%7llu syms | sym_err=%llu llr_err=%llu sgn_err=%llu | %s\n",
                vec_path, W, N_FFE,
                (unsigned long long)total_checked,
                (unsigned long long)sym_err, (unsigned long long)llr_err, (unsigned long long)sgn_err,
                (total_checked >= 100000 && sym_err == 0 && llr_err == 0 && sgn_err == 0) ? "PASS (0 MISMATCH!)" : "FAIL");

    delete dut;
    return (total_checked >= 100000 && sym_err == 0 && llr_err == 0 && sgn_err == 0) ? 0 : 2;
}
