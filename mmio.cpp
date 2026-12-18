// mmio.cpp - hardware do GameCube visto pela CPU (0xCC00xxxx e EFB 0xC8000000).
// Guarda os registradores byte a byte (big-endian), registra os acessos e imita o
// minimo de cada bloco: bits que se zeram sozinhos, transferencias instantaneas,
// ARAM de 16 MB. Se o codigo ficar lendo o mesmo registrador sem parar, aborta.
#include <algorithm>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <unistd.h>
#include <vector>
#include "ppc.h"

uint32_t g_anel[64];
unsigned g_anel_i = 0;
uint32_t g_pilha[2048];
unsigned g_prof = 0;

namespace {
struct Cont { uint64_t r = 0, w = 0; };
struct Ev { char t; uint32_t a, v; unsigned s; };
std::map<uint32_t, Cont> g_cont;
uint8_t g_regs[0x10000];          // 0xCC000000..0xCC00FFFF
uint8_t g_aram[16u << 20];        // memoria de audio
Ev g_ev[32];
unsigned g_ev_i = 0;
uint32_t g_ult_leitura = 0;
uint64_t g_repeticoes = 0;
uint64_t g_fifo_bytes = 0;
int g_linhas = 0;
bool g_pronto = false;

uint32_t le(uint32_t off, unsigned size) {
    uint32_t v = 0;
    for (unsigned i = 0; i < size; i++) v = (v << 8) | g_regs[(off + i) & 0xFFFF];
    return v;
}
void se(uint32_t off, unsigned size, uint32_t v) {
    for (unsigned i = 0; i < size; i++) g_regs[(off + i) & 0xFFFF] = (uint8_t)(v >> (8 * (size - 1 - i)));
}

const char* bloco(uint32_t a) {
    if ((a >> 24) == 0xC8) return "EFB";
    uint32_t o = a & 0xFFFF;
    if (o >= 0x8000) return "GXFIFO";
    if (o >= 0x6C00) return "AI";
    if (o >= 0x6800) return "EXI";
    if (o >= 0x6400) return "SI";
    if (o >= 0x6000) return "DI";
    if (o >= 0x5000) return "DSP";
    if (o >= 0x4000) return "MI";
    if (o >= 0x3000) return "PI";
    if (o >= 0x2000) return "VI";
    if (o >= 0x1000) return "PE";
    return "CP";
}

void resumo() {
    fprintf(stderr, "\n--- acessos ao hardware (GXFIFO: %llu bytes) ---\n",
            (unsigned long long)g_fifo_bytes);
    std::vector<std::pair<uint32_t, Cont>> v(g_cont.begin(), g_cont.end());
    std::sort(v.begin(), v.end(), [](auto& a, auto& b) {
        return a.second.r + a.second.w > b.second.r + b.second.w; });
    int n = 0;
    for (auto& kv : v) {
        if (n++ >= 8) break;
        fprintf(stderr, "  %08X %-6s leituras=%llu escritas=%llu\n", kv.first, bloco(kv.first),
                (unsigned long long)kv.second.r, (unsigned long long)kv.second.w);
    }
    unsigned total = g_ev_i < 20 ? g_ev_i : 20;
    if (total) {
        fprintf(stderr, "ultimos acessos (o mais recente por ultimo):\n");
        for (unsigned i = g_ev_i - total; i < g_ev_i; i++) {
            const Ev& e = g_ev[i & 31];
            fprintf(stderr, "  %c %08X (%u) %08X\n", e.t, e.a, e.s, e.v);
        }
    }
    if (g_prof) {
        fprintf(stderr, "pilha de chamadas (a funcao atual primeiro):\n ");
        for (unsigned i = 0; i < 14 && i < g_prof; i++) {
            unsigned k = g_prof - 1 - i;
            if (k < 2048) fprintf(stderr, " %08X", g_pilha[k]);
        }
        fprintf(stderr, "\n");
    }
}
void ao_abortar(int) { resumo(); _exit(134); }
void inicia() {
    if (g_pronto) return;
    g_pronto = true;
    signal(SIGABRT, ao_abortar);
    atexit(resumo);
}
void log(char tipo, uint32_t a, unsigned size, uint32_t v, bool novo) {
    static const bool tudo = getenv("RE0_TRACE") != nullptr;
    g_ev[g_ev_i++ & 31] = Ev{tipo, a, v, size};
    if ((tudo || novo) && g_linhas < 400) {
        g_linhas++;
        fprintf(stderr, "[HW] %c %-6s %08X (%u) %08X\n", tipo, bloco(a), a, size, v);
    }
}

// EXI: 3 canais de 0x14 bytes desde 0xCC006800 (CSR, MAR, LENGTH, CR, DATA)
bool exi_reg(uint32_t a, uint32_t off) {
    return a >= 0xCC006800 && a < 0xCC00683C && ((a - 0xCC006800) % 0x14) == off;
}

// valor que fica no registrador depois de uma escrita
uint32_t apos_escrita(uint32_t a, unsigned size, uint32_t v, uint32_t antigo) {
    if (size == 4 && exi_reg(a, 0x0C)) return v & ~1u;   // transferencia termina na hora
    if (size == 4 && exi_reg(a, 0x00)) return (v & ~0x080Au) | (antigo & 0x080A & ~v);  // bits 1,3,11
    if (size == 2 && a == 0xCC00500A)                     // DSP_CSR: RES e DSPRESET se zeram; flags limpam com 1
        return (v & ~0x08ABu) | (antigo & 0x00AA & ~v);
    if (size == 4 && a == 0xCC006C00) return (v & ~0x28u) | (antigo & 0x08 & ~v);       // AI_CONTROL: SCRESET
    return v;
}

// DMA da ARAM: 0x5020 = endereco na RAM, 0x5024 = endereco na ARAM, 0x5028 = direcao + tamanho
void ar_dma() {
    uint32_t mm = le(0x5020, 4) & 0x01FFFFFF, ar = le(0x5024, 4) & 0x00FFFFFF;
    uint32_t cnt = le(0x5028, 4);
    bool para_ram = cnt >> 31;
    uint32_t len = cnt & 0x7FFFFFFF;
    if (mm + len > (32u << 20)) len = (32u << 20) - mm;
    if (ar + len > sizeof g_aram) len = sizeof g_aram - ar;
    if (para_ram) memcpy(g_mem + mm, g_aram + ar, len);
    else memcpy(g_aram + ar, g_mem + mm, len);
    se(0x5028, 4, 0);                                   // nada pendente
    se(0x500A, 2, le(0x500A, 2) | 0x0020);              // ARINT
}
// DSP: ao sair do reset (HALT 1 -> 0) o codigo de init do DSP manda a mensagem 0xDCD10000
bool g_dsp_halt = false;
bool g_mail_valida = false;
uint32_t g_mail = 0;
void dsp_csr(uint32_t v) {
    if (v & 4) { g_dsp_halt = true; g_mail_valida = false; }
    else if (g_dsp_halt) { g_dsp_halt = false; g_mail = 0xDCD10000u; g_mail_valida = true; }
}
}  // namespace

void re0_inicia_diag() { inicia(); }

uint32_t mmio_read(uint32_t a, unsigned size) {
    inicia();
    auto& c = g_cont[a];
    bool novo = (c.r + c.w) == 0;
    c.r++;
    uint32_t v;
    if (a == 0xCC005000 && size == 2) v = le(0x5000, 2) & 0x7FFF;           // DSP ja pegou a mensagem
    else if (a == 0xCC005000 && size == 4) v = le(0x5000, 4) & 0x7FFFFFFF;
    else if (a == 0xCC005004 && size == 2) v = g_mail_valida ? ((g_mail >> 16) | 0x8000) : 0;
    else if (a == 0xCC005006 && size == 2) { v = g_mail & 0xFFFF; g_mail_valida = false; }  // ler o fim consome
    else if (a == 0xCC005004 && size == 4) { v = g_mail_valida ? (g_mail | 0x80000000u) : 0; g_mail_valida = false; }
    else v = ((a >> 24) == 0xCC) ? le(a & 0xFFFF, size) : 0;
    log('L', a, size, v, novo);
    if (a == g_ult_leitura) {
        if (++g_repeticoes > 200000) {
            fprintf(stderr, "travou: leitura repetida de %08X (%s), valor %08X\n", a, bloco(a), v);
            abort();
        }
    } else {
        g_ult_leitura = a;
        g_repeticoes = 0;
    }
    return v;
}

void mmio_write(uint32_t a, uint32_t v, unsigned size) {
    inicia();
    if ((a >> 24) == 0xCC && (a & 0xFFFF) >= 0x8000) {  // fila de comandos de GX
        g_fifo_bytes += size;
        g_ult_leitura = 0;
        return;
    }
    auto& c = g_cont[a];
    bool novo = (c.r + c.w) == 0;
    c.w++;
    g_repeticoes = 0;
    log('E', a, size, v, novo);
    if ((a >> 24) != 0xCC) return;
    uint32_t off = a & 0xFFFF;
    se(off, size, apos_escrita(a, size, v, le(off, size)));
    if (size == 2 && a == 0xCC00500A) dsp_csr(v);
    if (off <= 0x502B && off + size - 1 >= 0x502B) ar_dma();  // escrever o fim de AR_DMA_CNT inicia a copia
}
