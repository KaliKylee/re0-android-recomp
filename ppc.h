// ppc.h - runtime minimo do re0-android-recomp (etapa 2).
// Estado da CPU, memoria big-endian e auxiliares usados pelo C++ gerado.
#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

struct CPU {
    uint32_t r[32];
    double f[32];
    uint32_t cr;   // campo CR0 no nibble mais alto (bit 0 do PowerPC = bit 31)
    uint32_t lr, ctr, xer;
};

// ---- memoria ---------------------------------------------------------
// Aloque 32 MB e aponte g_mem para eles. Os enderecos 0x80000000 e
// 0xC0000000 caem no mesmo lugar (espelhos do GameCube).
// TODO: interceptar 0xCC000000 (registradores de hardware) no runtime.
inline uint8_t* g_mem = nullptr;
inline uint8_t* P(uint32_t a) { return g_mem + (a & 0x01FFFFFFu); }

inline uint32_t rd32(uint32_t a) { uint32_t v; memcpy(&v, P(a), 4); return __builtin_bswap32(v); }
inline uint32_t rd16(uint32_t a) { uint16_t v; memcpy(&v, P(a), 2); return __builtin_bswap16(v); }
inline uint32_t rd16s(uint32_t a) { return (uint32_t)(int32_t)(int16_t)rd16(a); }
inline uint32_t rd8(uint32_t a) { return *P(a); }
inline void wr32(uint32_t a, uint32_t v) { v = __builtin_bswap32(v); memcpy(P(a), &v, 4); }
inline void wr16(uint32_t a, uint32_t v) { uint16_t h = __builtin_bswap16((uint16_t)v); memcpy(P(a), &h, 2); }
inline void wr8(uint32_t a, uint32_t v) { *P(a) = (uint8_t)v; }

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
