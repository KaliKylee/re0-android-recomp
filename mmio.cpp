// mmio.cpp - hardware do GameCube visto pela CPU (0xCC00xxxx e EFB 0xC8000000).
// Registra os acessos, devolve o ultimo valor escrito e imita o comportamento
// minimo de cada bloco (bits que se zeram sozinhos, transferencias instantaneas).
// Se o codigo ficar lendo o mesmo registrador sem parar, avisa e aborta.
#include <algorithm>
#include <csignal>
#include <cstdio>
#include <cstdlib>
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
std::map<uint32_t, Cont> g_cont;
std::map<uint32_t, uint32_t> g_sombra;  // valor atual de cada registrador
uint32_t g_ult_leitura = 0;
uint64_t g_repeticoes = 0;
uint64_t g_fifo_bytes = 0;
int g_linhas = 0;
bool g_pronto = false;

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
        if (n++ >= 20) break;
        fprintf(stderr, "  %08X %-6s leituras=%llu escritas=%llu\n", kv.first, bloco(kv.first),
                (unsigned long long)kv.second.r, (unsigned long long)kv.second.w);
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
void log(const char* tipo, uint32_t a, unsigned size, uint32_t v, bool novo) {
    static const bool tudo = getenv("RE0_TRACE") != nullptr;
    if ((tudo || novo) && g_linhas < 400) {
        g_linhas++;
        fprintf(stderr, "[HW] %s %-6s %08X (%u) %08X\n", tipo, bloco(a), a, size, v);
    }
}

// EXI: 3 canais de 0x14 bytes desde 0xCC006800 (CSR, MAR, LENGTH, CR, DATA)
bool exi_reg(uint32_t a, uint32_t off) {
    return a >= 0xCC006800 && a < 0xCC00683C && ((a - 0xCC006800) % 0x14) == off;
}

// valor que fica no registrador depois de uma escrita
uint32_t apos_escrita(uint32_t a, uint32_t v, uint32_t antigo) {
    if (exi_reg(a, 0x0C)) return v & ~1u;                          // transferencia termina na hora
    if (exi_reg(a, 0x00)) return (v & ~0x080Au) | (antigo & 0x080A & ~v);  // bits 1,3,11: escrever 1 limpa
    if (a == 0xCC00500A) return (v & ~0x00ABu) | (antigo & 0x00AA & ~v);   // DSP_CSR: RES se zera; flags limpam com 1
    if (a == 0xCC006C00) return (v & ~0x28u) | (antigo & 0x08 & ~v);      // AI_CONTROL: SCRESET se zera
    return v;
}
}  // namespace

void re0_inicia_diag() { inicia(); }

uint32_t mmio_read(uint32_t a, unsigned size) {
    inicia();
    auto& c = g_cont[a];
    bool novo = (c.r + c.w) == 0;
    c.r++;
    uint32_t v = 0;
    auto it = g_sombra.find(a);
    if (it != g_sombra.end()) v = it->second;
    log("L", a, size, v, novo);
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
    uint32_t antigo = g_sombra.count(a) ? g_sombra[a] : 0;
    g_sombra[a] = apos_escrita(a, v, antigo);
    g_repeticoes = 0;
    log("E", a, size, v, novo);
}
