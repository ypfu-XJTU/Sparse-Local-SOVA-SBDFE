// =============================================================================
// Verilator Cycle-Accurate Hardware-RTL Link Emulator Driver (`tb_zcu104_emul.cpp`)
// Drives the EXACT synthesizable `zcu104_serdes_eval_top.sv` FPGA PL RTL
// at hardware speed and prints the live 64-bit hardware BER/CER/telemetry counters!
// =============================================================================
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <vector>

#include "verilated.h"
#include "Vzcu104_serdes_eval_top.h"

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
            port[pos / 32] = bit ? (port[pos / 32] | (1u << (pos % 32)))
                                 : (port[pos / 32] & ~(1u << (pos % 32)));
        }
    }
}

template <typename T>
static inline void clear_port(T &port) {
    if constexpr (std::is_integral<T>::value) port = 0;
    else for (size_t i = 0; i < sizeof(T) / sizeof(uint32_t); ++i) port[i] = 0;
}

int main(int argc, char **argv) {
    Verilated::commandArgs(argc, argv);
    if (argc < 2) {
        std::cerr << "Usage: " << argv[0] << " <cfg_bin_path>\n";
        return 1;
    }
    std::ifstream f(argv[1], std::ios::binary);
    if (!f) {
        std::cerr << "Cannot open " << argv[1] << "\n";
        return 1;
    }

    // Binary config header:
    //   int32[8]: [n_ffe, track2_en, prec_en, pace_div, cursor_dly, alpha_sova, alpha_th, noise_scale_q8]
    //   uint64  : target_bits
    //   int32[26]: h_ch_q7
    //   int32[5] : g_noise_q8
    //   int32[n_ffe]: w_ffe
    //   int32[4] : b_near
    //   int32[5] : b_far
    int32_t hdr[8];
    uint64_t target_bits = 0;
    f.read(reinterpret_cast<char *>(hdr), sizeof(hdr));
    f.read(reinterpret_cast<char *>(&target_bits), sizeof(target_bits));

    int n_ffe       = hdr[0];
    int track2_en   = hdr[1];
    int prec_en     = hdr[2];
    int pace_div    = hdr[3];
    int cursor_dly  = hdr[4];
    int alpha_sova  = hdr[5];
    int alpha_th    = hdr[6];
    int noise_scale = hdr[7];

    std::vector<int32_t> h_ch(26), g_nf(5), w_ffe(n_ffe), b_near(4), b_far(5);
    f.read(reinterpret_cast<char *>(h_ch.data()),   26 * 4);
    f.read(reinterpret_cast<char *>(g_nf.data()),   5 * 4);
    f.read(reinterpret_cast<char *>(w_ffe.data()),  n_ffe * 4);
    f.read(reinterpret_cast<char *>(b_near.data()), 4 * 4);
    f.read(reinterpret_cast<char *>(b_far.data()),  5 * 4);

    auto *dut = new Vzcu104_serdes_eval_top;
    dut->clk                 = 0;
    dut->rst_n               = 0;
    dut->ctrl_run_en         = 0;
    dut->ctrl_clear_cnt      = 1;
    dut->ctrl_track2_en      = track2_en & 1;
    dut->ctrl_prec_en        = prec_en & 1;
    dut->ctrl_pace_div       = pace_div & 7;
    dut->ctrl_cursor_dly     = cursor_dly & 31;
    dut->ctrl_warmup_beats   = 64;
    dut->ctrl_noise_scale_q8 = noise_scale & 0x3FFF;
    dut->cfg_alpha_sova      = alpha_sova & 0x7F;
    dut->cfg_alpha_th        = alpha_th & 0x0F;

    clear_port(dut->cfg_h_ch_q10);
    for (int i = 0; i < 26; ++i) set_bits(dut->cfg_h_ch_q10, i * 12, 12, static_cast<uint32_t>(h_ch[i]));
    clear_port(dut->cfg_g_noise_q8);
    for (int i = 0; i < 5; ++i)  set_bits(dut->cfg_g_noise_q8, i * 10, 10, static_cast<uint32_t>(g_nf[i]));
    clear_port(dut->cfg_w_ffe);
    for (int i = 0; i < n_ffe; ++i) set_bits(dut->cfg_w_ffe, i * 10, 10, static_cast<uint32_t>(w_ffe[i]));
    clear_port(dut->cfg_b_near);
    for (int i = 0; i < 4; ++i)  set_bits(dut->cfg_b_near, i * 7, 7, static_cast<uint32_t>(b_near[i]));
    clear_port(dut->cfg_b_far);
    for (int i = 0; i < 5; ++i)  set_bits(dut->cfg_b_far, i * 4, 4, static_cast<uint32_t>(b_far[i]));

    dut->eval();
    for (int c = 0; c < 8; ++c) {
        dut->clk = 1; dut->eval();
        dut->clk = 0; dut->eval();
    }
    dut->rst_n          = 1;
    dut->ctrl_clear_cnt = 0;
    dut->ctrl_run_en    = 1;
    dut->eval();

    uint64_t max_cycs = (target_bits / 64ULL + 500ULL) * (pace_div + 1ULL) + 2000ULL;
    for (uint64_t cyc = 0; cyc < max_cycs; ++cyc) {
        dut->clk = 1; dut->eval();
        dut->clk = 0; dut->eval();
        if ((cyc & 255ULL) == 0ULL && dut->stat_tot_bits >= target_bits) {
            break;
        }
    }

    std::printf("JSON_OUT: {\"tot_bits\":%llu,\"pre_sym_errs\":%llu,\"pre_bit_errs\":%llu,"
                "\"consec_errs\":%llu,\"in_bits\":%llu,\"in_errs\":%llu,"
                "\"kp4_frames\":%llu,\"kp4_ferrs\":%llu,\"kp4_berrs\":%llu,"
                "\"sg_cycs\":%llu,\"eng_act\":%llu,\"sg_ovf\":%llu}\n",
                (unsigned long long)dut->stat_tot_bits,
                (unsigned long long)dut->stat_pre_sym_errs,
                (unsigned long long)dut->stat_pre_bit_errs,
                (unsigned long long)dut->stat_consec_errs,
                (unsigned long long)dut->stat_post_inner_bits,
                (unsigned long long)dut->stat_post_inner_errs,
                (unsigned long long)dut->stat_kp4_frames,
                (unsigned long long)dut->stat_kp4_frame_errs,
                (unsigned long long)dut->stat_kp4_post_bit_errs,
                (unsigned long long)dut->stat_subgrp_cycles,
                (unsigned long long)dut->stat_eng_act_sum,
                (unsigned long long)dut->stat_subgrp_ovf_cnt);

    delete dut;
    return 0;
}
