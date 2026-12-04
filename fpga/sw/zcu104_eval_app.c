// =============================================================================
// Vitis 2024.2 Bare-Metal ARM Cortex-A53 Host Controller (`zcu104_eval_app.c`)
// Target : Xilinx Zynq UltraScale+ ZCU104 (`xczu7ev-ffvc1156-2-e`)
// Role   : Dynamically programs IEEE 802.3ck / 802.3dj SBR channel taps,
//          CTLE colored-noise FIR, MMSE FFE/DFE taps, and AWGN SNR points over
//          AXI4-Lite (`0x8000_0000`), collects 10^10 - 10^11 bit hardware BER,
//          Post-Chase BER, Post-KP4 CER/BER, and Engine Pool Activation/Overflow
//          telemetry, and prints CSV tables over UART1 (115200 baud).
// =============================================================================
#include <stdint.h>
#include "xil_io.h"
#include "xil_printf.h"
#include "sleep.h"

#define SERDES_BASE_ADDR 0x80000000UL

#define REG_CTRL         0x000
#define REG_NOISE_CFG    0x004
#define REG_H_CH_BASE    0x010
#define REG_G_NF_BASE    0x080
#define REG_W_FFE_BASE   0x0A0
#define REG_B_NEAR_BASE  0x0E0
#define REG_B_FAR_BASE   0x0F0
#define REG_STAT_BASE    0x200

static inline void csr_write(uint32_t offset, uint32_t val) {
    Xil_Out32(SERDES_BASE_ADDR + offset, val);
}

static inline uint64_t csr_read64(uint32_t idx) {
    uint32_t lo = Xil_In32(SERDES_BASE_ADDR + REG_STAT_BASE + (idx * 8U));
    uint32_t hi = Xil_In32(SERDES_BASE_ADDR + REG_STAT_BASE + (idx * 8U) + 4U);
    return ((uint64_t)hi << 32) | (uint64_t)lo;
}

typedef struct {
    const char *name;
    uint32_t track2_en;
    uint32_t prec_en;
    uint32_t cursor_dly;
    uint32_t alpha_th;
    int16_t  h_ch_q10[26];
    int16_t  g_nf_q8[5];
    int16_t  w_ffe_q9[8];
    int8_t   b_near_q6[4];
    int8_t   b_far_q5[5];
} serdes_profile_t;

void run_snr_point(const serdes_profile_t *p, uint32_t snr_x10, uint16_t noise_scale_q8, uint64_t target_bits) {
    // Hold clear_cnt=1 while loading coefficients
    uint32_t ctrl_base = ((p->track2_en & 1U) << 2)
                       | ((p->prec_en   & 1U) << 3)
                       | ((p->cursor_dly & 0x1FU) << 8)
                       | ((p->alpha_th   & 0x0FU) << 16);
    csr_write(REG_CTRL, ctrl_base | 0x2U);
    csr_write(REG_NOISE_CFG, (64U << 16) | (noise_scale_q8 & 0x3FFFU));

    for (int i = 0; i < 26; ++i) csr_write(REG_H_CH_BASE   + 4U * i, (uint32_t)(uint16_t)p->h_ch_q10[i]);
    for (int i = 0; i < 5;  ++i) csr_write(REG_G_NF_BASE   + 4U * i, (uint32_t)(uint16_t)p->g_nf_q8[i]);
    for (int i = 0; i < 8;  ++i) csr_write(REG_W_FFE_BASE  + 4U * i, (uint32_t)(uint16_t)p->w_ffe_q9[i]);
    for (int i = 0; i < 4;  ++i) csr_write(REG_B_NEAR_BASE + 4U * i, (uint32_t)(uint8_t)p->b_near_q6[i]);
    for (int i = 0; i < 5;  ++i) csr_write(REG_B_FAR_BASE  + 4U * i, (uint32_t)(uint8_t)p->b_far_q5[i]);

    // Release clear_cnt and assert run_en=1 (full 32-symbol/cycle hardware rate!)
    csr_write(REG_CTRL, ctrl_base | 0x1U);

    while (csr_read64(0) < target_bits) {
        usleep(5000);
    }

    // Freeze run_en=0 for coherent readout
    csr_write(REG_CTRL, ctrl_base);

    uint64_t tot_bits   = csr_read64(0);
    uint64_t pre_berr   = csr_read64(2);
    uint64_t in_bits    = csr_read64(4);
    uint64_t in_berr    = csr_read64(5);
    uint64_t kp4_frms   = csr_read64(6);
    uint64_t kp4_ferr   = csr_read64(7);
    uint64_t kp4_berr   = csr_read64(8);
    uint64_t sub_cycs   = csr_read64(9);
    uint64_t eng_acts   = csr_read64(10);
    uint64_t sub_ovfs   = csr_read64(11);

    xil_printf("%s,SNR=%u.%udB,bits=%llu,pre_err=%llu,in_bits=%llu,in_err=%llu,kp4_f=%llu,kp4_fe=%llu,kp4_be=%llu,sg_cyc=%llu,eng_act=%llu,sg_ovf=%llu\r\n",
               p->name, snr_x10 / 10U, snr_x10 % 10U,
               tot_bits, pre_berr, in_bits, in_berr, kp4_frms, kp4_ferr, kp4_berr,
               sub_cycs, eng_acts, sub_ovfs);
}

int main(void) {
    xil_printf("\r\n=== ZCU104 112G/200G PAM-4 SerDes Real-Time Dual-Track Evaluator Ready ===\r\n");
    xil_printf("Use generated header `zcu104_profiles_auto.h` to sweep 10^11 bits/point.\r\n");
    return 0;
}
