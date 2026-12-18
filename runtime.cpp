// runtime.cpp - executavel de teste (Termux/Linux).
// Carrega o main.dol da sua copia do jogo na memoria simulada, prepara a
// memoria baixa como o IPL faria e chama o ponto de entrada recompilado.
//
// uso: ./re0run main.dol [disco.iso]
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include "funcs.h"

void re0_inicia_diag();

static uint32_t be32(const uint8_t* p) {
    return ((uint32_t)p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3];
}

static std::vector<uint8_t> ler(const char* caminho, size_t max = (size_t)-1) {
    std::vector<uint8_t> v;
    FILE* f = fopen(caminho, "rb");
    if (!f) return v;
    uint8_t buf[65536];
    size_t n;
    while (v.size() < max && (n = fread(buf, 1, sizeof buf, f)) > 0) v.insert(v.end(), buf, buf + n);
    fclose(f);
    if (v.size() > max) v.resize(max);
    return v;
}

int main(int argc, char** argv) {
    if (argc < 2) { fprintf(stderr, "uso: %s main.dol [disco.iso]\n", argv[0]); return 1; }
    re0_inicia_diag();
    g_mem = (uint8_t*)calloc(1, 32u << 20);

    std::vector<uint8_t> dol = ler(argv[1]);
    if (dol.size() < 0x100) { fprintf(stderr, "nao consegui ler %s\n", argv[1]); return 1; }
    // o BSS do cabecalho pode cobrir secoes de dados (.sdata): zera antes de carregar
    memset(P(be32(&dol[0xD8])), 0, be32(&dol[0xDC]));
    for (int i = 0; i < 18; i++) {
        uint32_t off = be32(&dol[4 * i]), addr = be32(&dol[0x48 + 4 * i]), size = be32(&dol[0x90 + 4 * i]);
        if (size) memcpy(P(addr), &dol[off], size);
    }
    uint32_t entrada = be32(&dol[0xE0]);

    // memoria baixa, como o IPL deixa (valores de referencia: ajuste se o boot reclamar)
    std::vector<uint8_t> cab;
    if (argc > 2) cab = ler(argv[2], 0x20);
    if (cab.size() >= 0x20) memcpy(P(0x80000000), cab.data(), 0x20);
    else memcpy(P(0x80000000), "GBZP08", 6);
    wr32(0x80000020, 0x0D15EA5E);   // OS: boot normal
    wr32(0x80000024, 1);
    wr32(0x80000028, 0x01800000);   // memoria fisica: 24 MB
    wr32(0x8000002C, 3);            // tipo de console (a confirmar)
    wr32(0x800000CC, 1);            // formato de video: PAL
    wr32(0x800000D0, 0x01000000);   // ARAM: 16 MB
    wr32(0x800000EC, 0x01800000);
    wr32(0x800000F0, 0x01800000);
    wr32(0x800000F8, 162000000);    // clock do barramento
    wr32(0x800000FC, 486000000);    // clock da CPU

    static CPU c;
    memset(&c, 0, sizeof c);
    c.r[1] = 0x816FFFF0;            // pilha
    c.msr = 0x2030;

    fprintf(stderr, "entrada %08X\n", entrada);
    call_ind(c, entrada);
    fprintf(stderr, "a entrada retornou (r3=%u)\n", c.r[3]);
    return 0;
}
