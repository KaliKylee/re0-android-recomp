#!/usr/bin/env python3
"""re0-android-recomp, etapa 1.

Le o main.dol, acha as funcoes, decodifica todas as instrucoes PowerPC (Gekko)
e mostra o que o recompilador ainda precisa suportar.

uso:    python recomp.py main1.dol
saida:  pasta build/ com funcs.txt, hw.txt, mnemonicos.txt, desconhecidas.txt
"""
import os
import struct
import sys
from bisect import bisect_right
from collections import Counter


def tabela(txt):
    t = txt.split()
    return dict(zip(map(int, t[::2]), t[1::2]))


PRIMARY = tabela(
    "3 twi 7 mulli 8 subfic 10 cmpli 11 cmpi 12 addic 13 addic. 14 addi 15 addis "
    "16 bc 17 sc 18 b 20 rlwimi 21 rlwinm 23 rlwnm 24 ori 25 oris 26 xori 27 xoris "
    "28 andi. 29 andis. 32 lwz 33 lwzu 34 lbz 35 lbzu 36 stw 37 stwu 38 stb 39 stbu "
    "40 lhz 41 lhzu 42 lha 43 lhau 44 sth 45 sthu 46 lmw 47 stmw 48 lfs 49 lfsu "
    "50 lfd 51 lfdu 52 stfs 53 stfsu 54 stfd 55 stfdu 56 psq_l 57 psq_lu 60 psq_st 61 psq_stu"
)
XL19 = tabela(
    "0 mcrf 16 bclr 33 crnor 50 rfi 129 crandc 150 isync 193 crxor 225 crnand "
    "257 crand 289 creqv 417 crorc 449 cror 528 bcctr"
)
X31 = tabela(
    "0 cmp 4 tw 8 subfc 10 addc 11 mulhwu 19 mfcr 20 lwarx 23 lwzx 24 slw 26 cntlzw "
    "28 and 32 cmpl 40 subf 54 dcbst 55 lwzux 60 andc 75 mulhw 83 mfmsr 86 dcbf "
    "87 lbzx 104 neg 119 lbzux 124 nor 136 subfe 138 adde 144 mtcrf 146 mtmsr "
    "150 stwcx. 151 stwx 183 stwux 200 subfze 202 addze 210 mtsr 215 stbx 232 subfme "
    "234 addme 235 mullw 242 mtsrin 246 dcbtst 247 stbux 266 add 278 dcbt 279 lhzx "
    "284 eqv 306 tlbie 310 eciwx 311 lhzux 316 xor 339 mfspr 343 lhax 371 mftb "
    "375 lhaux 407 sthx 412 orc 438 ecowx 439 sthux 444 or 459 divwu 467 mtspr "
    "470 dcbi 476 nand 491 divw 512 mcrxr 533 lswx 534 lwbrx 535 lfsx 536 srw "
    "566 tlbsync 567 lfsux 595 mfsr 597 lswi 598 sync 599 lfdx 631 lfdux 659 mfsrin "
    "661 stswx 662 stwbrx 663 stfsx 695 stfsux 725 stswi 727 stfdx 759 stfdux "
    "790 lhbrx 792 sraw 824 srawi 854 eieio 918 sthbrx 922 extsh 954 extsb "
    "982 icbi 983 stfiwx 1014 dcbz"
)
# operacoes aritmeticas que tem a variante com OE (bit 0x200), ex.: addo
OE_OPS = {8, 10, 40, 104, 136, 138, 200, 202, 232, 234, 235, 266, 459, 491}
F59_5 = tabela(
    "18 fdivs 20 fsubs 21 fadds 22 fsqrts 24 fres 25 fmuls 26 frsqrtes "
    "28 fmsubs 29 fmadds 30 fnmsubs 31 fnmadds"
)
F63_5 = tabela(
    "18 fdiv 20 fsub 21 fadd 23 fsel 25 fmul 26 frsqrte 28 fmsub 29 fmadd "
    "30 fnmsub 31 fnmadd"
)
F63_10 = tabela(
    "0 fcmpu 12 frsp 14 fctiw 15 fctiwz 32 fcmpo 38 mtfsb1 40 fneg 64 mcrfs "
    "70 mtfsb0 72 fmr 134 mtfsfi 136 fnabs 264 fabs 583 mffs 711 mtfsf"
)
PS_5 = tabela(
    "10 ps_sum0 11 ps_sum1 12 ps_muls0 13 ps_muls1 14 ps_madds0 15 ps_madds1 "
    "18 ps_div 20 ps_sub 21 ps_add 23 ps_sel 24 ps_res 25 ps_mul 26 ps_rsqrte "
    "28 ps_msub 29 ps_madd 30 ps_nmsub 31 ps_nmadd"
)
PS_10 = tabela(
    "0 ps_cmpu0 6 psq_lx 7 psq_stx 32 ps_cmpo0 38 psq_lux 39 psq_stux 40 ps_neg "
    "64 ps_cmpu1 72 ps_mr 96 ps_cmpo1 136 ps_nabs 264 ps_abs 528 ps_merge00 "
    "560 ps_merge01 592 ps_merge10 624 ps_merge11 1014 dcbz_l"
)


def decode(x):
    """Devolve o mnemonico da instrucao, ou None se nao reconhecer."""
    op = x >> 26
    ext10 = (x >> 1) & 0x3FF
    ext5 = (x >> 1) & 0x1F
    if op in PRIMARY:
        return PRIMARY[op]
    if op == 19:
        return XL19.get(ext10)
    if op == 31:
        if ext10 in X31:
            return X31[ext10]
        if ext10 & 0x200 and (ext10 & 0x1FF) in OE_OPS:
            return X31[ext10 & 0x1FF]
        return None
    if op == 59:
        return F59_5.get(ext5)
    if op == 63:
        return F63_5.get(ext5) or F63_10.get(ext10)
    if op == 4:
        return PS_5.get(ext5) or PS_10.get(ext10)
    return None


def chave_desconhecida(x):
    op = x >> 26
    if op in (4, 19, 31, 59, 63):
        return "op%d ext%d" % (op, (x >> 1) & 0x3FF)
    return "op%d" % op


def carregar(caminho):
    d = open(caminho, "rb").read()
    off = struct.unpack(">18I", d[0x00:0x48])
    addr = struct.unpack(">18I", d[0x48:0x90])
    size = struct.unpack(">18I", d[0x90:0xD8])
    entrada = struct.unpack(">I", d[0xE0:0xE4])[0]
    codigo = []
    for i in range(7):  # secoes 0-6 sao codigo
        if size[i]:
            n = size[i] // 4
            palavras = struct.unpack(">%dI" % n, d[off[i]:off[i] + 4 * n])
            codigo.append((addr[i], palavras))
    return codigo, entrada


def achar_funcoes(codigo, entrada):
    lo = min(a for a, _ in codigo)
    hi = max(a + 4 * len(w) for a, w in codigo)
    achadas = {entrada}
    for a, w in codigo:
        for k, x in enumerate(w):
            if x >> 26 == 18 and x & 1 and not x & 2:  # bl relativo
                t = x & 0x03FFFFFC
                if t & 0x02000000:
                    t -= 0x04000000
                t = (a + 4 * k + t) & 0xFFFFFFFF
                if lo <= t < hi:
                    achadas.add(t)
            elif (x >> 16) == 0x9421 and x & 0x8000:  # stwu r1,-N(r1)
                if 0x7C0802A6 in w[k + 1:k + 4]:  # mflr r0
                    achadas.add(a + 4 * k)
    return sorted(achadas)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    codigo, entrada = carregar(sys.argv[1])
    funcs = achar_funcoes(codigo, entrada)

    mn, desc, hw = Counter(), Counter(), Counter()
    exemplos = {}
    total = 0
    for a, w in codigo:
        for k, x in enumerate(w):
            total += 1
            nome = decode(x)
            if nome is None:
                c = chave_desconhecida(x)
                desc[c] += 1
                exemplos.setdefault(c, (a + 4 * k, x))
                continue
            mn[nome] += 1
            if x >> 26 == 15 and (x >> 16) & 31 == 0 and x & 0xFFFF == 0xCC00:
                i = bisect_right(funcs, a + 4 * k) - 1
                hw[funcs[i] if i >= 0 else 0] += 1

    os.makedirs("build", exist_ok=True)
    with open("build/funcs.txt", "w") as f:
        f.write("\n".join("%08X" % x for x in funcs))
    with open("build/hw.txt", "w") as f:
        f.write("\n".join("%08X %d" % kv for kv in sorted(hw.items())))
    with open("build/mnemonicos.txt", "w") as f:
        f.write("\n".join("%-10s %d" % kv for kv in mn.most_common()))
    with open("build/desconhecidas.txt", "w") as f:
        for c, n in desc.most_common():
            a, x = exemplos[c]
            f.write("%-14s %6d  ex.: %08X = %08X\n" % (c, n, a, x))

    ok = total - sum(desc.values())
    print("instrucoes: %d | decodificadas: %.2f%%" % (total, 100.0 * ok / total))
    print("funcoes: %d | tocam 0xCC00: %d" % (len(funcs), len(hw)))
    print("mnemonicos distintos:", len(mn))
    print("desconhecidas (top 8):")
    for c, n in desc.most_common(8):
        a, x = exemplos[c]
        print("  %-14s %6d  ex. %08X = %08X" % (c, n, a, x))
    print("detalhes na pasta build/")


if __name__ == "__main__":
    main()
