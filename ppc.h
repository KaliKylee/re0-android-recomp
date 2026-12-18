// ppc.h - runtime minimo do re0-android-recomp (etapa 2).
// Estado da CPU, memoria big-endian e auxiliares usados pelo C++ gerado.
#pragma once
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

struct CPU {
    uint32_t r[32];
    double f[32];
    uint32_t cr;   // campo CR0 no nibble mais alto (bit 0 do PowerPC = bit 31)
    uint32_t lr, ctr, xer;
    uint32_t fpscr, hid2;
    uint32_t gqr[8];   // registradores de quantizacao (paired singles)
    double ps1[32];    // segunda metade dos paired singles (ps0 fica em f[])
    uint32_t msr;
    uint32_t spr[1024];  // SPRs sem tratamento especial (so guardam o valor)
    uint32_t sr[16];     // registradores de segmento
};

// ---- memoria ---------------------------------------------------------
// RAM: 24 MB em 0x80000000 (cache) e 0xC0000000 (espelho); g_mem tem 32 MB.
// Hardware: 0xCC000000 (registradores e fila de GX) e 0xC8000000 (EFB) vao
// para mmio_read/mmio_write (mmio.cpp). Cache travado: 0xE0000000, 16 KB.
inline uint8_t* g_mem = nullptr;
inline uint8_t g_lc[0x4000];
uint32_t mmio_read(uint32_t addr, unsigned size);
void mmio_write(uint32_t addr, uint32_t value, unsigned size);

inline bool is_mmio(uint32_t a) { uint32_t t = a >> 24; return t == 0xCC || t == 0xC8; }
inline uint8_t* P(uint32_t a) {
    if ((a >> 28) == 0xE) return g_lc + (a & 0x3FFFu);
    return g_mem + (a & 0x01FFFFFFu);
}

inline uint32_t rd32(uint32_t a) {
    if (is_mmio(a)) return mmio_read(a, 4);
    uint32_t v; memcpy(&v, P(a), 4); return __builtin_bswap32(v);
}
inline uint32_t rd16(uint32_t a) {
    if (is_mmio(a)) return mmio_read(a, 2) & 0xFFFF;
    uint16_t v; memcpy(&v, P(a), 2); return __builtin_bswap16(v);
}
inline uint32_t rd16s(uint32_t a) { return (uint32_t)(int32_t)(int16_t)rd16(a); }
inline uint32_t rd8(uint32_t a) {
    if (is_mmio(a)) return mmio_read(a, 1) & 0xFF;
    return *P(a);
}
inline void wr32(uint32_t a, uint32_t v) {
    if (is_mmio(a)) { mmio_write(a, v, 4); return; }
    v = __builtin_bswap32(v); memcpy(P(a), &v, 4);
}
inline void wr16(uint32_t a, uint32_t v) {
    if (is_mmio(a)) { mmio_write(a, v & 0xFFFF, 2); return; }
    uint16_t h = __builtin_bswap16((uint16_t)v); memcpy(P(a), &h, 2);
}
inline void wr8(uint32_t a, uint32_t v) {
    if (is_mmio(a)) { mmio_write(a, v & 0xFF, 1); return; }
    *P(a) = (uint8_t)v;
}

// ---- aritmetica ------------------------------------------------------
constexpr uint32_t XER_CA = 0x20000000u;
inline uint32_t ca(const CPU& c) { return (c.xer >> 29) & 1; }

inline uint32_t addx(CPU& c, uint32_t a, uint32_t b, uint32_t cin) {
    uint64_t s = (uint64_t)a + b + cin;
    c.xer = (c.xer & ~XER_CA) | ((s >> 32) ? XER_CA : 0);
    return (uint32_t)s;
}
inline uint32_t rotl(uint32_t v, unsigned n) { n &= 31; return n ? (v << n) | (v >> (32 - n)) : v; }
inline uint32_t clz32(uint32_t v) { return v ? (uint32_t)__builtin_clz(v) : 32; }
inline uint32_t slw(uint32_t v, uint32_t n) { n &= 63; return (n & 32) ? 0 : v << (n & 31); }
inline uint32_t srw(uint32_t v, uint32_t n) { n &= 63; return (n & 32) ? 0 : v >> (n & 31); }
inline uint32_t sraw(CPU& c, uint32_t v, uint32_t n) {  // n em 0..63
    int32_t s = (int32_t)v;
    uint32_t r, carry;
    if (n & 32) { r = s < 0 ? 0xFFFFFFFFu : 0; carry = s < 0; }
    else if (n == 0) { r = v; carry = 0; }
    else { r = (uint32_t)(s >> n); carry = (s < 0) && ((v & ((1u << n) - 1)) != 0); }
    c.xer = (c.xer & ~XER_CA) | (carry ? XER_CA : 0);
    return r;
}
inline uint32_t divw(uint32_t a, uint32_t b) {
    int32_t x = (int32_t)a, y = (int32_t)b;
    if (y == 0 || (x == INT32_MIN && y == -1)) return x < 0 ? 0xFFFFFFFFu : 0;
    return (uint32_t)(x / y);
}
inline uint32_t divwu(uint32_t a, uint32_t b) { return b ? a / b : 0; }

// ---- registrador de condicao -----------------------------------------
inline uint32_t cr_get(const CPU& c, unsigned bit) { return (c.cr >> (31 - bit)) & 1; }
inline void cr_set(CPU& c, unsigned bit, uint32_t v) {
    uint32_t m = 1u << (31 - bit);
    c.cr = (c.cr & ~m) | (v ? m : 0);
}
inline uint32_t cr_getf(const CPU& c, unsigned f) { return (c.cr >> (28 - 4 * f)) & 0xF; }
inline void cr_setf(CPU& c, unsigned f, uint32_t v) {
    unsigned s = 28 - 4 * f;
    c.cr = (c.cr & ~(0xFu << s)) | ((v & 0xF) << s);
}
inline void setcr0(CPU& c, uint32_t v) {
    int32_t s = (int32_t)v;
    cr_setf(c, 0, (s < 0 ? 8 : (s > 0 ? 4 : 2)) | ((c.xer >> 31) & 1));
}
inline void cmps(CPU& c, unsigned f, int32_t a, int32_t b) {
    cr_setf(c, f, (a < b ? 8 : (a > b ? 4 : 2)) | ((c.xer >> 31) & 1));
}
inline void cmpu(CPU& c, unsigned f, uint32_t a, uint32_t b) {
    cr_setf(c, f, (a < b ? 8 : (a > b ? 4 : 2)) | ((c.xer >> 31) & 1));
}

// ---- ponto flutuante --------------------------------------------------
inline double bitsd(uint64_t v) { double d; memcpy(&d, &v, 8); return d; }
inline uint32_t lowbits(double d) { uint64_t v; memcpy(&v, &d, 8); return (uint32_t)v; }
inline double rdf32(uint32_t a) { uint32_t v = rd32(a); float f; memcpy(&f, &v, 4); return (double)f; }
inline void wrf32(uint32_t a, double d) { float f = (float)d; uint32_t v; memcpy(&v, &f, 4); wr32(a, v); }
inline double rdf64(uint32_t a) {
    uint64_t v;
    if (is_mmio(a)) v = ((uint64_t)mmio_read(a, 4) << 32) | mmio_read(a + 4, 4);
    else { memcpy(&v, P(a), 8); v = __builtin_bswap64(v); }
    double d; memcpy(&d, &v, 8); return d;
}
inline void wrf64(uint32_t a, double d) {
    uint64_t v; memcpy(&v, &d, 8);
    if (is_mmio(a)) { mmio_write(a, (uint32_t)(v >> 32), 4); mmio_write(a + 4, (uint32_t)v, 4); return; }
    v = __builtin_bswap64(v); memcpy(P(a), &v, 8);
}
inline void wrfiw(uint32_t a, double d) { wr32(a, lowbits(d)); }

inline double fctiw_(double v) {
    int32_t r;
    if (v != v) r = INT32_MIN;
    else if (v >= 2147483648.0) r = INT32_MAX;
    else if (v <= -2147483649.0) r = INT32_MIN;
    else r = (int32_t)v;
    return bitsd(0xFFF8000000000000ull | (uint32_t)r);
}
inline double fctiwz(double v) { return fctiw_(v); }
inline double fctiw(double v) { return fctiw_(v == v ? nearbyint(v) : v); }
inline void fcmp(CPU& c, unsigned f, double a, double b) {
    cr_setf(c, f, (a != a || b != b) ? 1 : (a < b ? 8 : (a > b ? 4 : 2)));
}

// ---- paired singles: carga/gravacao quantizada -------------------------
inline double clampd(double v, double lo, double hi) { return v != v ? 0.0 : (v < lo ? lo : (v > hi ? hi : v)); }
// tipos do GQR: 0 float, 4 u8, 5 u16, 6 s8, 7 s16
inline double q_ld(uint32_t g, uint32_t a, uint32_t& n) {
    uint32_t t = (g >> 16) & 7;
    int sc = (g >> 24) & 0x3F; if (sc & 0x20) sc -= 0x40;
    switch (t) {
        case 4: n = 1; return ldexp((double)rd8(a), -sc);
        case 5: n = 2; return ldexp((double)rd16(a), -sc);
        case 6: n = 1; return ldexp((double)(int8_t)rd8(a), -sc);
        case 7: n = 2; return ldexp((double)(int16_t)rd16(a), -sc);
        default: n = 4; return rdf32(a);
    }
}
inline void q_st(uint32_t g, uint32_t a, double v, uint32_t& n) {
    uint32_t t = g & 7;
    int sc = (g >> 8) & 0x3F; if (sc & 0x20) sc -= 0x40;
    switch (t) {
        case 4: n = 1; wr8(a, (uint8_t)clampd(ldexp(v, sc), 0, 255)); break;
        case 5: n = 2; wr16(a, (uint16_t)clampd(ldexp(v, sc), 0, 65535)); break;
        case 6: n = 1; wr8(a, (uint8_t)(int8_t)clampd(ldexp(v, sc), -128, 127)); break;
        case 7: n = 2; wr16(a, (uint16_t)(int16_t)clampd(ldexp(v, sc), -32768, 32767)); break;
        default: n = 4; wrf32(a, v);
    }
}
inline void psq_load(CPU& c, unsigned d, uint32_t ea, unsigned w, unsigned i) {
    uint32_t g = c.gqr[i], n = 0, n2 = 0;
    double v0 = q_ld(g, ea, n);
    double v1 = w ? 1.0 : q_ld(g, ea + n, n2);
    c.f[d] = v0; c.ps1[d] = v1;
}
inline void psq_store(CPU& c, unsigned s, uint32_t ea, unsigned w, unsigned i) {
    uint32_t g = c.gqr[i], n = 0, n2 = 0;
    q_st(g, ea, c.f[s], n);
    if (!w) q_st(g, ea + n, c.ps1[s], n2);
}

// ---- time base (40,5 MHz) ----------------------------------------------
inline uint32_t tb_read(unsigned which) {
    static const auto t0 = std::chrono::steady_clock::now();
    uint64_t ns = (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now() - t0).count();
    uint64_t tb = ns * 81 / 2000;
    return which == 269 ? (uint32_t)(tb >> 32) : (uint32_t)tb;
}

// ---- rastreio das ultimas funcoes chamadas (ligado com -DRE0_CALLS) -----
#ifdef RE0_CALLS
extern uint32_t g_anel[64];
extern unsigned g_anel_i;
extern uint32_t g_pilha[2048];  // pilha de chamadas (so para diagnostico)
extern unsigned g_prof;
struct Quadro {
    explicit Quadro(uint32_t a) {
        if (g_prof < 2048) g_pilha[g_prof] = a;
        g_prof++;
        g_anel[g_anel_i++ & 63] = a;
    }
    ~Quadro() { g_prof--; }
};
#define RE0_ENTER(a) Quadro re0_quadro_(a)
#else
#define RE0_ENTER(a) ((void)0)
#endif

// ---- funcoes e chamadas indiretas ------------------------------------
typedef void (*Fn)(CPU&);
struct FuncEntry { uint32_t addr; Fn fn; };
extern const FuncEntry g_funcs[];   // gerado em dispatch.cpp, ordenado por addr
extern const uint32_t g_nfuncs;

[[noreturn]] inline void unsupported(CPU&, uint32_t addr, const char* why) {
    fprintf(stderr, "funcao nao traduzida: %08X (%s)\n", addr, why);
    abort();
}
inline void call_ind(CPU& c, uint32_t addr) {
    uint32_t lo = 0, hi = g_nfuncs;
    while (lo < hi) {
        uint32_t mid = (lo + hi) / 2;
        if (g_funcs[mid].addr < addr) lo = mid + 1; else hi = mid;
    }
    if (lo < g_nfuncs && g_funcs[lo].addr == addr) { g_funcs[lo].fn(c); return; }
    fprintf(stderr, "chamada indireta para %08X sem funcao\n", addr);
    abort();
}
