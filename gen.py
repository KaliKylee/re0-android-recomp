#!/usr/bin/env python3
"""re0-android-recomp, etapa 2: gera C++ a partir do main.dol.

Traduz inteiros, memoria, comparacoes, desvios, ponto flutuante e paired singles. Funcoes com qualquer
instrucao ainda nao suportada viram um stub que avisa e aborta; o relatorio
mostra quais instrucoes bloqueiam mais funcoes.

uso:    python gen.py main1.dol
saida:  build/gen/ (part_*.cpp, funcs.h, dispatch.cpp, ppc.h)
        build/bloqueios.txt
"""
import os
import shutil
import struct
import sys
from bisect import bisect_right
from collections import Counter

from recomp import achar_funcoes, carregar, decode


SEM_TABELA = []     # (endereco do bctr, inicio, fim, palavras anteriores)
DESCONHECIDAS = []  # (endereco, palavra)
DUROS = set()        # inicios de funcao certos (bl, prologo, entrada, secao)
DESVIOS = []        # (endereco, alvo, inicio, fim) de desvios para o meio de funcoes


def escreve(caminho, texto):
    """Grava o arquivo so se o conteudo mudou (mantem o build incremental)."""
    try:
        with open(caminho) as f:
            if f.read() == texto:
                return
    except FileNotFoundError:
        pass
    with open(caminho, "w") as f:
        f.write(texto)


class Nao(Exception):
    """Instrucao ainda nao suportada."""


def s16(v):
    return v - 0x10000 if v & 0x8000 else v


def u32(v):
    return "0x%08Xu" % (v & 0xFFFFFFFF)


def mascara(mb, me):
    m1 = 0xFFFFFFFF >> mb
    m2 = (0xFFFFFFFF << (31 - me)) & 0xFFFFFFFF
    return (m1 & m2) if mb <= me else (m1 | m2)


def R(i):
    return "c.r[%d]" % i


LOGIC = {
    "and": "{s} & {b}", "or": "{s} | {b}", "xor": "{s} ^ {b}",
    "nor": "~({s} | {b})", "nand": "~({s} & {b})", "andc": "{s} & ~{b}",
    "orc": "{s} | ~{b}", "eqv": "~({s} ^ {b})",
}
ARIT = {
    "add": "{a} + {b}",
    "subf": "{b} - {a}",
    "neg": "0u - {a}",
    "mullw": "(uint32_t)((int64_t)(int32_t){a} * (int64_t)(int32_t){b})",
    "mulhw": "(uint32_t)(((int64_t)(int32_t){a} * (int64_t)(int32_t){b}) >> 32)",
    "mulhwu": "(uint32_t)(((uint64_t){a} * (uint64_t){b}) >> 32)",
    "divw": "divw({a}, {b})",
    "divwu": "divwu({a}, {b})",
    "addc": "addx(c, {a}, {b}, 0)",
    "adde": "addx(c, {a}, {b}, ca(c))",
    "addze": "addx(c, {a}, 0, ca(c))",
    "subfc": "addx(c, ~{a}, {b}, 1)",
    "subfe": "addx(c, ~{a}, {b}, ca(c))",
    "subfze": "addx(c, ~{a}, 0, ca(c))",
}
CRLOG = {
    "crand": "{a} & {b}", "cror": "{a} | {b}", "crxor": "{a} ^ {b}",
    "crnor": "(~({a} | {b})) & 1", "crandc": "{a} & (~{b} & 1)",
    "creqv": "(~({a} ^ {b})) & 1", "crnand": "(~({a} & {b})) & 1",
    "crorc": "{a} | (~{b} & 1)",
}
LD_D = {"lwz": "rd32", "lbz": "rd8", "lhz": "rd16", "lha": "rd16s"}
LD_DU = {"lwzu": "rd32", "lbzu": "rd8", "lhzu": "rd16", "lhau": "rd16s"}
ST_D = {"stw": "wr32", "stb": "wr8", "sth": "wr16"}
ST_DU = {"stwu": "wr32", "stbu": "wr8", "sthu": "wr16"}
LD_X = {"lwzx": ("rd32", 0), "lwzux": ("rd32", 1), "lbzx": ("rd8", 0),
        "lbzux": ("rd8", 1), "lhzx": ("rd16", 0), "lhzux": ("rd16", 1),
        "lhax": ("rd16s", 0), "lhaux": ("rd16s", 1)}
ST_X = {"stwx": ("wr32", 0), "stwux": ("wr32", 1), "stbx": ("wr8", 0),
        "stbux": ("wr8", 1), "sthx": ("wr16", 0), "sthux": ("wr16", 1)}
NOPS = {"sync", "isync", "eieio", "dcbf", "dcbst", "dcbt", "dcbtst", "dcbi", "icbi"}
SPRS = {1: "c.xer", 8: "c.lr", 9: "c.ctr", 920: "c.hid2"}
for _i in range(8):
    SPRS[912 + _i] = "c.gqr[%d]" % _i
RC_D = set(ARIT)
RC_A = set(LOGIC) | {"rlwinm", "rlwimi", "rlwnm", "slw", "srw", "sraw",
                     "srawi", "cntlzw", "extsb", "extsh"}


# (tipo, funcao, preenche ps1, atualiza ra, indexado)
FMEM = {
    "lfs": ("ld", "rdf32", 1, 0, 0), "lfsu": ("ld", "rdf32", 1, 1, 0),
    "lfsx": ("ld", "rdf32", 1, 0, 1), "lfsux": ("ld", "rdf32", 1, 1, 1),
    "lfd": ("ld", "rdf64", 0, 0, 0), "lfdu": ("ld", "rdf64", 0, 1, 0),
    "lfdx": ("ld", "rdf64", 0, 0, 1), "lfdux": ("ld", "rdf64", 0, 1, 1),
    "stfs": ("st", "wrf32", 0, 0, 0), "stfsu": ("st", "wrf32", 0, 1, 0),
    "stfsx": ("st", "wrf32", 0, 0, 1), "stfsux": ("st", "wrf32", 0, 1, 1),
    "stfd": ("st", "wrf64", 0, 0, 0), "stfdu": ("st", "wrf64", 0, 1, 0),
    "stfdx": ("st", "wrf64", 0, 0, 1), "stfdux": ("st", "wrf64", 0, 1, 1),
    "stfiwx": ("st", "wrfiw", 0, 0, 1),
}
# nome: (expressao, arredonda para single)
FA = {
    "fadd": ("{a} + {b}", 0), "fsub": ("{a} - {b}", 0), "fmul": ("{a} * {c}", 0),
    "fdiv": ("{a} / {b}", 0), "fmadd": ("fma({a}, {c}, {b})", 0),
    "fmsub": ("fma({a}, {c}, -{b})", 0), "fnmadd": ("-fma({a}, {c}, {b})", 0),
    "fnmsub": ("-fma({a}, {c}, -{b})", 0), "frsqrte": ("1.0 / sqrt({b})", 0),
    "fadds": ("{a} + {b}", 1), "fsubs": ("{a} - {b}", 1), "fmuls": ("{a} * {c}", 1),
    "fdivs": ("{a} / {b}", 1), "fmadds": ("fma({a}, {c}, {b})", 1),
    "fmsubs": ("fma({a}, {c}, -{b})", 1), "fnmadds": ("-fma({a}, {c}, {b})", 1),
    "fnmsubs": ("-fma({a}, {c}, -{b})", 1), "fsqrts": ("sqrt({b})", 1),
    "fres": ("1.0 / {b}", 1),
}
FMISC = {"fmr", "fneg", "fabs", "fnabs", "frsp", "fsel", "fctiw", "fctiwz",
         "fcmpu", "fcmpo", "mffs", "mtfsf"}
PSQ = {"psq_l", "psq_lu", "psq_st", "psq_stu"}
PSOPS = {"ps_add", "ps_sub", "ps_mul", "ps_div", "ps_madd", "ps_msub", "ps_nmadd",
         "ps_nmsub", "ps_muls0", "ps_muls1", "ps_madds0", "ps_madds1", "ps_sum0",
         "ps_sum1", "ps_merge00", "ps_merge01", "ps_merge10", "ps_merge11", "ps_mr",
         "ps_neg", "ps_abs", "ps_nabs", "ps_sel", "ps_res", "ps_rsqrte",
         "ps_cmpu0", "ps_cmpo0", "ps_cmpu1", "ps_cmpo1"}


def alvo_desvio(x, a):
    """Alvo de b/bc relativos sem link (usado para achar funcoes extras)."""
    op = x >> 26
    if op == 18 and not x & 3:
        t = x & 0x03FFFFFC
        if t & 0x02000000:
            t -= 0x04000000
        return (a + t) & 0xFFFFFFFF
    if op == 16 and not x & 3:
        t = x & 0xFFFC
        if t & 0x8000:
            t -= 0x10000
        return (a + t) & 0xFFFFFFFF
    return None


def condicao(bo, bi):
    partes = []
    if not bo & 4:  # decrementa CTR (sempre, na ordem certa)
        partes.append("(--c.ctr %s 0)" % ("==" if bo & 2 else "!="))
    if not bo & 0x10:
        partes.append("cr_get(c, %d) == %d" % (bi, 1 if bo & 8 else 0))
    return " && ".join(partes) if partes else None


def insn(x, a, ini, fim, starts, tab=None):
    """Devolve as linhas de C++ de uma instrucao, ou levanta Nao."""
    op = x >> 26
    d = (x >> 21) & 31
    ra = (x >> 16) & 31
    rb = (x >> 11) & 31
    simm = s16(x & 0xFFFF)
    uimm = x & 0xFFFF
    rc = x & 1
    nome = decode(x)
    L = []

    def ea_d():
        return u32(simm) if ra == 0 else "%s + %s" % (R(ra), u32(simm))

    def ea_x():
        return R(rb) if ra == 0 else "%s + %s" % (R(ra), R(rb))

    def tomar(alvo):
        if ini <= alvo < fim:
            return ["goto L_%08X;" % alvo]
        if alvo in starts:
            return ["f_%08X(c); return;" % alvo]
        DESVIOS.append((a, alvo, ini, fim))
        raise Nao("desvio para meio de funcao")

    if nome is None:
        raise Nao("desconhecida")

    # ---- imediatos ----
    if nome == "addi":
        L.append("%s = %s;" % (R(d), u32(simm) if ra == 0 else "%s + %s" % (R(ra), u32(simm))))
    elif nome == "addis":
        v = uimm << 16
        L.append("%s = %s;" % (R(d), u32(v) if ra == 0 else "%s + %s" % (R(ra), u32(v))))
    elif nome in ("addic", "addic."):
        L.append("%s = addx(c, %s, %s, 0);" % (R(d), R(ra), u32(simm)))
        if nome == "addic.":
            L.append("setcr0(c, %s);" % R(d))
    elif nome == "subfic":
        L.append("%s = addx(c, ~%s, %s, 1);" % (R(d), R(ra), u32(simm)))
    elif nome == "mulli":
        L.append("%s = (uint32_t)((int64_t)(int32_t)%s * (int64_t)(%d));" % (R(d), R(ra), simm))
    elif nome in ("ori", "oris", "xori", "xoris", "andi.", "andis."):
        v = uimm << 16 if nome.endswith("is") or nome == "andis." else uimm
        o = {"ori": "|", "oris": "|", "xori": "^", "xoris": "^", "andi.": "&", "andis.": "&"}[nome]
        L.append("%s = %s %s %s;" % (R(ra), R(d), o, u32(v)))
        if nome.startswith("and"):
            L.append("setcr0(c, %s);" % R(ra))
    # ---- aritmetica e logica ----
    elif nome in ARIT:
        if x & 0x400:
            raise Nao(nome + "o")
        L.append("%s = %s;" % (R(d), ARIT[nome].format(a=R(ra), b=R(rb))))
    elif nome in LOGIC:
        L.append("%s = %s;" % (R(ra), LOGIC[nome].format(s=R(d), b=R(rb))))
    elif nome == "rlwinm":
        sh, mb, me = rb, (x >> 6) & 31, (x >> 1) & 31
        m = u32(mascara(mb, me))
        src = R(d) if sh == 0 else "rotl(%s, %d)" % (R(d), sh)
        L.append("%s = %s & %s;" % (R(ra), src, m))
    elif nome == "rlwimi":
        sh, mb, me = rb, (x >> 6) & 31, (x >> 1) & 31
        mk = mascara(mb, me)
        L.append("%s = (rotl(%s, %d) & %s) | (%s & %s);"
                 % (R(ra), R(d), sh, u32(mk), R(ra), u32(~mk)))
    elif nome == "rlwnm":
        mb, me = (x >> 6) & 31, (x >> 1) & 31
        L.append("%s = rotl(%s, %s) & %s;" % (R(ra), R(d), R(rb), u32(mascara(mb, me))))
    elif nome == "slw":
        L.append("%s = slw(%s, %s);" % (R(ra), R(d), R(rb)))
    elif nome == "srw":
        L.append("%s = srw(%s, %s);" % (R(ra), R(d), R(rb)))
    elif nome == "sraw":
        L.append("%s = sraw(c, %s, %s & 63);" % (R(ra), R(d), R(rb)))
    elif nome == "srawi":
        L.append("%s = sraw(c, %s, %d);" % (R(ra), R(d), rb))
    elif nome == "cntlzw":
        L.append("%s = clz32(%s);" % (R(ra), R(d)))
    elif nome == "extsb":
        L.append("%s = (uint32_t)(int32_t)(int8_t)%s;" % (R(ra), R(d)))
    elif nome == "extsh":
        L.append("%s = (uint32_t)(int32_t)(int16_t)%s;" % (R(ra), R(d)))
    # ---- comparacoes ----
    elif nome in ("cmpi", "cmpli", "cmp", "cmpl"):
        crf = (x >> 23) & 7
        if nome == "cmpi":
            L.append("cmps(c, %d, (int32_t)%s, %d);" % (crf, R(ra), simm))
        elif nome == "cmpli":
            L.append("cmpu(c, %d, %s, %s);" % (crf, R(ra), u32(uimm)))
        elif nome == "cmp":
            L.append("cmps(c, %d, (int32_t)%s, (int32_t)%s);" % (crf, R(ra), R(rb)))
        else:
            L.append("cmpu(c, %d, %s, %s);" % (crf, R(ra), R(rb)))
    # ---- memoria ----
    elif nome in LD_D:
        L.append("%s = %s(%s);" % (R(d), LD_D[nome], ea_d()))
    elif nome in ST_D:
        L.append("%s(%s, %s);" % (ST_D[nome], ea_d(), R(d)))
    elif nome in LD_DU:
        if ra == 0 or ra == d:
            raise Nao(nome + " invalida")
        L.append("{ uint32_t ea = %s + %s; %s = %s(ea); %s = ea; }"
                 % (R(ra), u32(simm), R(d), LD_DU[nome], R(ra)))
    elif nome in ST_DU:
        if ra == 0:
            raise Nao(nome + " invalida")
        L.append("{ uint32_t ea = %s + %s; %s(ea, %s); %s = ea; }"
                 % (R(ra), u32(simm), ST_DU[nome], R(d), R(ra)))
    elif nome in LD_X:
        fn, upd = LD_X[nome]
        if upd:
            if ra == 0 or ra == d:
                raise Nao(nome + " invalida")
            L.append("{ uint32_t ea = %s + %s; %s = %s(ea); %s = ea; }"
                     % (R(ra), R(rb), R(d), fn, R(ra)))
        else:
            L.append("%s = %s(%s);" % (R(d), fn, ea_x()))
    elif nome in ST_X:
        fn, upd = ST_X[nome]
        if upd:
            if ra == 0:
                raise Nao(nome + " invalida")
            L.append("{ uint32_t ea = %s + %s; %s(ea, %s); %s = ea; }"
                     % (R(ra), R(rb), fn, R(d), R(ra)))
        else:
            L.append("%s(%s, %s);" % (fn, ea_x(), R(d)))
    elif nome == "lmw":
        L.append("{ uint32_t ea = %s;" % ea_d())
        for i in range(d, 32):
            L.append("  %s = rd32(ea + %d);" % (R(i), 4 * (i - d)))
        L.append("}")
    elif nome == "stmw":
        L.append("{ uint32_t ea = %s;" % ea_d())
        for i in range(d, 32):
            L.append("  wr32(ea + %d, %s);" % (4 * (i - d), R(i)))
        L.append("}")
    elif nome == "dcbz":
        L.append("memset(P((%s) & ~31u), 0, 32);" % ea_x())
    elif nome in NOPS:
        L.append("// %s" % nome)
    # ---- registradores especiais ----
    elif nome in ("mfspr", "mtspr"):
        spr = ra | (rb << 5)
        reg = SPRS.get(spr, "c.spr[%d]" % spr)
        if nome == "mfspr":
            L.append("%s = %s;" % (R(d), reg))
        else:
            L.append("%s = %s;" % (reg, R(d)))
    elif nome == "mfmsr":
        L.append("%s = c.msr;" % R(d))
    elif nome == "mtmsr":
        L.append("c.msr = %s;" % R(d))
    elif nome == "mftb":
        tbr = ra | (rb << 5)
        if tbr not in (268, 269):
            raise Nao("mftb %d" % tbr)
        L.append("%s = tb_read(%d);" % (R(d), tbr))
    elif nome == "mfcr":
        L.append("%s = c.cr;" % R(d))
    elif nome == "mtcrf":
        crm = (x >> 12) & 0xFF
        m = 0
        for i in range(8):
            if crm & (0x80 >> i):
                m |= 0xF << (28 - 4 * i)
        L.append("c.cr = (c.cr & %s) | (%s & %s);" % (u32(~m), R(d), u32(m)))
    elif nome in CRLOG:
        e = CRLOG[nome].format(a="cr_get(c, %d)" % ra, b="cr_get(c, %d)" % rb)
        L.append("cr_set(c, %d, %s);" % (d, e))
    elif nome == "mcrf":
        L.append("cr_setf(c, %d, cr_getf(c, %d));" % ((x >> 23) & 7, (x >> 18) & 7))
    elif nome == "rfi":
        # salta para SRR0 (como o RealMode do SDK); se SRR0 e o endereco de retorno, e um 'blr'
        L.append("{ c.msr = c.spr[27]; uint32_t t = c.spr[26] | 0x80000000u; "
                 "if (t == c.lr) return; call_ind(c, t); return; }")
    elif nome == "sc":  # no GameCube so invalida o cache de instrucoes
        L.append("// sc (sem cache de instrucoes aqui)")
    elif nome == "mcrxr":
        L.append("cr_setf(c, %d, c.xer >> 28); c.xer &= 0x0FFFFFFFu;" % ((x >> 23) & 7))
    elif nome == "mtfsb1":
        L.append("c.fpscr |= %s;" % u32(1 << (31 - d)))
    elif nome == "mtfsb0":
        L.append("c.fpscr &= %s;" % u32(~(1 << (31 - d))))
    elif nome == "lwbrx":
        L.append("%s = __builtin_bswap32(rd32(%s));" % (R(d), ea_x()))
    elif nome == "lhbrx":
        L.append("%s = __builtin_bswap16((uint16_t)rd16(%s));" % (R(d), ea_x()))
    elif nome == "stwbrx":
        L.append("wr32(%s, __builtin_bswap32(%s));" % (ea_x(), R(d)))
    elif nome == "sthbrx":
        L.append("wr16(%s, __builtin_bswap16((uint16_t)%s));" % (ea_x(), R(d)))
    elif nome == "mfsr":
        L.append("%s = c.sr[%d];" % (R(d), ra & 15))
    elif nome == "mtsr":
        L.append("c.sr[%d] = %s;" % (ra & 15, R(d)))
    # ---- ponto flutuante e paired singles ----
    elif (nome in FMEM or nome in FA or nome in FMISC or nome in PSQ
          or nome in PSOPS):
        if rc:
            raise Nao(nome + ".")
        fc = (x >> 6) & 31

        def F(i):
            return "c.f[%d]" % i

        def P1(i):
            return "c.ps1[%d]" % i

        if nome in FMEM:
            tipo, fn, fill, upd, idx = FMEM[nome]
            if idx:
                soma = R(rb) if ra == 0 else "%s + %s" % (R(ra), R(rb))
            else:
                soma = ea_d()
            if upd and ra == 0:
                raise Nao(nome + " invalida")
            if tipo == "ld":
                corpo = "%s = %s(ea);" % (F(d), fn)
                if fill:
                    corpo += " %s = %s;" % (P1(d), F(d))
            else:
                corpo = "%s(ea, %s);" % (fn, F(d))
            if upd:
                corpo += " %s = ea;" % R(ra)
            L.append("{ uint32_t ea = %s; %s }" % (soma, corpo))
        elif nome in FA:
            expr, single = FA[nome]
            e = expr.format(a=F(ra), b=F(rb), c=F(fc))
            if single:
                L.append("{ double v = (double)(float)(%s); %s = v; %s = v; }"
                         % (e, F(d), P1(d)))
            else:
                L.append("%s = %s;" % (F(d), e))
        elif nome in FMISC:
            if nome == "fmr":
                L.append("%s = %s;" % (F(d), F(rb)))
            elif nome == "fneg":
                L.append("%s = -%s;" % (F(d), F(rb)))
            elif nome == "fabs":
                L.append("%s = fabs(%s);" % (F(d), F(rb)))
            elif nome == "fnabs":
                L.append("%s = -fabs(%s);" % (F(d), F(rb)))
            elif nome == "frsp":
                L.append("%s = (double)(float)%s;" % (F(d), F(rb)))
            elif nome == "fsel":
                L.append("%s = (%s >= 0.0) ? %s : %s;" % (F(d), F(ra), F(fc), F(rb)))
            elif nome in ("fctiw", "fctiwz"):
                L.append("%s = %s(%s);" % (F(d), nome, F(rb)))
            elif nome in ("fcmpu", "fcmpo"):
                L.append("fcmp(c, %d, %s, %s);" % ((x >> 23) & 7, F(ra), F(rb)))
            elif nome == "mffs":
                L.append("%s = bitsd(0xFFF8000000000000ull | c.fpscr);" % F(d))
            else:  # mtfsf
                fm = (x >> 17) & 0xFF
                m = 0
                for i in range(8):
                    if fm & (0x80 >> i):
                        m |= 0xF << (28 - 4 * i)
                L.append("c.fpscr = (c.fpscr & %s) | (lowbits(%s) & %s);"
                         % (u32(~m), F(rb), u32(m)))
        elif nome in PSQ:
            W = (x >> 15) & 1
            I = (x >> 12) & 7
            dd = x & 0xFFF
            if dd & 0x800:
                dd -= 0x1000
            ea = u32(dd) if ra == 0 else "%s + %s" % (R(ra), u32(dd))
            fn = "psq_load" if nome.startswith("psq_l") else "psq_store"
            if nome.endswith("u"):
                if ra == 0:
                    raise Nao(nome + " invalida")
                L.append("{ uint32_t ea = %s; %s(c, %d, ea, %d, %d); %s = ea; }"
                         % (ea, fn, d, W, I, R(ra)))
            else:
                L.append("%s(c, %d, %s, %d, %d);" % (fn, d, ea, W, I))
        else:
            A0, A1, B0, B1, C0, C1 = F(ra), P1(ra), F(rb), P1(rb), F(fc), P1(fc)

            def S(e):
                return "(double)(float)(%s)" % e

            if nome.startswith("ps_cmp"):
                u, v = (A0, B0) if nome.endswith("0") else (A1, B1)
                L.append("fcmp(c, %d, %s, %s);" % ((x >> 23) & 7, u, v))
            else:
                t = {
                    "ps_add": (S(A0 + " + " + B0), S(A1 + " + " + B1)),
                    "ps_sub": (S(A0 + " - " + B0), S(A1 + " - " + B1)),
                    "ps_mul": (S(A0 + " * " + C0), S(A1 + " * " + C1)),
                    "ps_div": (S(A0 + " / " + B0), S(A1 + " / " + B1)),
                    "ps_madd": (S("fma(%s, %s, %s)" % (A0, C0, B0)), S("fma(%s, %s, %s)" % (A1, C1, B1))),
                    "ps_msub": (S("fma(%s, %s, -%s)" % (A0, C0, B0)), S("fma(%s, %s, -%s)" % (A1, C1, B1))),
                    "ps_nmadd": (S("-fma(%s, %s, %s)" % (A0, C0, B0)), S("-fma(%s, %s, %s)" % (A1, C1, B1))),
                    "ps_nmsub": (S("-fma(%s, %s, -%s)" % (A0, C0, B0)), S("-fma(%s, %s, -%s)" % (A1, C1, B1))),
                    "ps_muls0": (S(A0 + " * " + C0), S(A1 + " * " + C0)),
                    "ps_muls1": (S(A0 + " * " + C1), S(A1 + " * " + C1)),
                    "ps_madds0": (S("fma(%s, %s, %s)" % (A0, C0, B0)), S("fma(%s, %s, %s)" % (A1, C0, B1))),
                    "ps_madds1": (S("fma(%s, %s, %s)" % (A0, C1, B0)), S("fma(%s, %s, %s)" % (A1, C1, B1))),
                    "ps_sum0": (S(A0 + " + " + B1), C1),
                    "ps_sum1": (C0, S(A0 + " + " + B1)),
                    "ps_merge00": (A0, B0), "ps_merge01": (A0, B1),
                    "ps_merge10": (A1, B0), "ps_merge11": (A1, B1),
                    "ps_mr": (B0, B1), "ps_neg": ("-" + B0, "-" + B1),
                    "ps_abs": ("fabs(%s)" % B0, "fabs(%s)" % B1),
                    "ps_nabs": ("-fabs(%s)" % B0, "-fabs(%s)" % B1),
                    "ps_sel": ("(%s >= 0.0 ? %s : %s)" % (A0, C0, B0), "(%s >= 0.0 ? %s : %s)" % (A1, C1, B1)),
                    "ps_res": (S("1.0 / " + B0), S("1.0 / " + B1)),
                    "ps_rsqrte": (S("1.0 / sqrt(%s)" % B0), S("1.0 / sqrt(%s)" % B1)),
                }[nome]
                L.append("{ double v0 = %s, v1 = %s; %s = v0; %s = v1; }"
                         % (t[0], t[1], F(d), P1(d)))
    # ---- desvios ----
    elif nome == "b":
        if x & 2:
            raise Nao("b absoluto")
        t = x & 0x03FFFFFC
        if t & 0x02000000:
            t -= 0x04000000
        alvo = (a + t) & 0xFFFFFFFF
        if x & 1:
            if alvo not in starts:
                raise Nao("bl para fora do codigo")
            L.append("c.lr = %s; f_%08X(c);" % (u32(a + 4), alvo))
        else:
            L += tomar(alvo)
    elif nome == "bc":
        if x & 3:
            raise Nao("bc com link/absoluto")
        t = x & 0xFFFC
        if t & 0x8000:
            t -= 0x10000
        cond = condicao(d, ra)
        take = " ".join(tomar((a + t) & 0xFFFFFFFF))
        L.append(take if cond is None else "if (%s) { %s }" % (cond, take))
    elif nome == "bclr":
        cond = condicao(d, ra)
        if x & 1:  # blrl: chamada para o endereco que esta em LR
            if cond is not None:
                raise Nao("bclrl condicional")
            L.append("{ uint32_t t = c.lr; c.lr = %s; call_ind(c, t); }" % u32(a + 4))
        else:
            L.append("return;" if cond is None else "if (%s) return;" % cond)
    elif nome == "bcctr":
        if x & 1 and d == 20:
            L.append("c.lr = %s; call_ind(c, c.ctr);" % u32(a + 4))
        elif not x & 1 and d == 20 and tab and a in tab:
            casos = " ".join("case %s: goto L_%08X;" % (u32(t), t) for t in tab[a])
            L.append("switch (c.ctr) { %s default: unsupported(c, %s, \"bctr fora da tabela\"); }"
                     % (casos, u32(a)))
        else:
            raise Nao("bctr")
    else:
        raise Nao(nome)

    if rc and nome in RC_D:
        L.append("setcr0(c, %s);" % R(d))
    elif rc and nome in RC_A:
        L.append("setcr0(c, %s);" % R(ra))
    return L


def terminal(x):
    op = x >> 26
    if op == 18 and not x & 1:
        return True
    return op == 19 and (x >> 1) & 0x3FF == 16 and (x >> 21) & 31 == 20 and not x & 1


def secoes(caminho):
    """Todas as secoes do DOL: (endereco, bytes, eh_codigo)."""
    d = open(caminho, "rb").read()
    off = struct.unpack(">18I", d[0x00:0x48])
    addr = struct.unpack(">18I", d[0x48:0x90])
    size = struct.unpack(">18I", d[0x90:0xD8])
    return [(addr[i], d[off[i]:off[i] + size[i]], i < 7) for i in range(18) if size[i]]


def ler32(dados, a):
    for ini, b, _ in dados:
        if ini <= a and a + 4 <= ini + len(b):
            return struct.unpack(">I", b[a - ini:a - ini + 4])[0]
    return None


def achar_tabela(pal, k, ini, fim, dados, info=None, lim_sec=None, relax=False):
    """Procura a tabela de um 'bctr' (padrao: constante + indice*4 + lwzx + mtctr).
    Segue lis/addi/ori/mr para achar o endereco da tabela e usa o 'cmplwi'
    anterior para saber quantos casos existem. Devolve (tabela, [alvos]) ou
    None (com o motivo em info). lim_sec: limite relaxado para os alvos."""
    motivo = "sem lwzx perto"
    for j in range(k - 1, max(-1, k - 40), -1):
        x = pal[j]
        if x >> 26 != 31 or (x >> 1) & 0x3FF != 23:  # lwzx
            continue
        if motivo == "sem lwzx perto":
            motivo = "sem lis/addi"
        val = {}  # constantes conhecidas antes do lwzx
        for y in pal[max(0, j - 60):j]:
            o, yd, ya, yb = y >> 26, (y >> 21) & 31, (y >> 16) & 31, (y >> 11) & 31
            if o in (14, 15):  # addi / addis (li / lis quando ra = 0)
                b0 = 0 if ya == 0 else val.get(ya)
                imm = (y & 0xFFFF) << 16 if o == 15 else s16(y & 0xFFFF)
                if b0 is None:
                    val.pop(yd, None)
                else:
                    val[yd] = (b0 + imm) & 0xFFFFFFFF
            elif o == 24:  # ori rA, rS, imm
                v0 = val.get(yd)
                if v0 is None:
                    val.pop(ya, None)
                else:
                    val[ya] = v0 | (y & 0xFFFF)
            elif o == 31 and (y >> 1) & 0x3FF == 444 and yd == yb:  # mr rA, rS
                v0 = val.get(yd)
                if v0 is None:
                    val.pop(ya, None)
                else:
                    val[ya] = v0
        ra_, rb_ = (x >> 16) & 31, (x >> 11) & 31
        for reg, idx in ((ra_, rb_), (rb_, ra_)):
            if reg == 0 or reg not in val:
                continue
            base = val[reg]
            primeiro = ler32(dados, base)
            if primeiro is None:
                motivo = "tabela %08X fora dos dados" % base
                continue
            n = None  # numero de casos, pelo cmplwi que antecede o indice
            for m in range(j - 1, max(-1, j - 40), -1):
                y = pal[m]
                if (y >> 26 == 21 and (y >> 16) & 31 == idx and (y >> 11) & 31 == 2
                        and (y >> 6) & 31 == 0 and (y >> 1) & 31 == 29):
                    src = (y >> 21) & 31
                    for m2 in range(m - 1, max(-1, m - 40), -1):
                        z = pal[m2]
                        if z >> 26 == 10 and (z >> 16) & 31 == src:  # cmplwi
                            n = (z & 0xFFFF) + 1
                            break
                    break
            lim = lim_sec if (lim_sec is not None and (n is not None or relax)) else fim
            alvos = []
            a = base
            cnt = 0
            while n is None or cnt < n:
                v = ler32(dados, a)
                if v is None or v & 3 or not (ini <= v < lim):
                    break
                if v not in alvos:
                    alvos.append(v)
                a += 4
                cnt += 1
            if alvos:
                return base, alvos
            motivo = "1a entrada %08X fora de %08X-%08X (tabela %08X)" % (primeiro, ini, fim, base)
    if info is not None:
        info.append(motivo)
    return None


def fim_secao(codigo, a):
    for ini, w in codigo:
        if ini <= a < ini + 4 * len(w):
            return ini + 4 * len(w)
    return a


def faixas(codigo, lista):
    """(inicio, fim, palavras) de cada funcao."""
    for ini, w in codigo:
        fim_sec = ini + 4 * len(w)
        ss = [s for s in lista if ini <= s < fim_sec]
        for i, s in enumerate(ss):
            e = ss[i + 1] if i + 1 < len(ss) else fim_sec
            yield s, e, w[(s - ini) // 4:(e - ini) // 4]


def palavra_em(codigo, a):
    for ini, w in codigo:
        if ini <= a < ini + 4 * len(w):
            return w[(a - ini) // 4]
    return None


def inicio_plausivel(codigo, v):
    """v parece o comeco de uma funcao? (a instrucao anterior termina um bloco)"""
    if v & 3 or palavra_em(codigo, v) is None:
        return False
    ant = palavra_em(codigo, v - 4)
    return ant is None or ant == 0 or terminal(ant) or ant in (0x4E800420, 0x4C000064)


def candidatos(codigo, dados, lista):
    """Enderecos de funcoes referenciados por ponteiros em dados ou por lis/addi."""
    tab_words = set()
    for s, e, pal in faixas(codigo, lista):
        for k, x in enumerate(pal):
            if x == 0x4E800420:
                r = achar_tabela(pal, k, s, e, dados, None, fim_secao(codigo, s))
                if r:
                    tab_words.update(r[0] + 4 * j for j in range(len(r[1])))
    achados = set()
    for ini, b, eh_cod in dados:
        if eh_cod:
            continue
        for p in range(0, len(b) - 3, 4):
            if ini + p in tab_words:
                continue
            v = struct.unpack(">I", b[p:p + 4])[0]
            if inicio_plausivel(codigo, v):
                achados.add(v)
    for ini, w in codigo:
        for k, x in enumerate(w):
            if x >> 26 == 15 and (x >> 16) & 31 == 0:  # lis rX, hi
                rx, hi = (x >> 21) & 31, (x & 0xFFFF) << 16
                for y in w[k + 1:k + 9]:
                    o, yd, ya = y >> 26, (y >> 21) & 31, (y >> 16) & 31
                    if o == 14 and yd == rx and ya == rx:
                        v = (hi + s16(y & 0xFFFF)) & 0xFFFFFFFF
                    elif o == 24 and yd == rx and ya == rx:
                        v = hi | (y & 0xFFFF)
                    else:
                        continue
                    if inicio_plausivel(codigo, v):
                        achados.add(v)
                    break
    return achados


def fim_de_bloco(x):
    return terminal(x) or x in (0x4E800420, 0x4C000064)  # bctr, rfi


def desvios_cruzados(codigo, starts):
    """Desvios que saem da funcao viram pontos de entrada (ate estabilizar)."""
    faixa = [(i, i + 4 * len(w)) for i, w in codigo]
    while True:
        lista = sorted(starts)
        novos = set()
        for ini, w in codigo:
            for k, x in enumerate(w):
                t = alvo_desvio(x, ini + 4 * k)
                if t is None or not any(lo <= t < hi for lo, hi in faixa):
                    continue
                if bisect_right(lista, ini + 4 * k) != bisect_right(lista, t):
                    novos.add(t)
        if novos <= starts:
            return starts
        starts |= novos


def fundir_tabelas(codigo, dados, starts, duros):
    """Se os casos de um switch ficam depois de um limite 'mole' de funcao,
    remove esse limite (o switch e a funcao inteira)."""
    for _ in range(6):
        lista = sorted(starts)
        mudou = False
        for s, e, pal in faixas(codigo, lista):
            for k, x in enumerate(pal):
                if x != 0x4E800420:
                    continue
                lim = min([t for t in lista if t > s and t in duros] + [fim_secao(codigo, s)])
                r = achar_tabela(pal, k, s, e, dados, None, lim)
                if not r:  # falhou por completo: tenta sem exigir o cmplwi
                    r = achar_tabela(pal, k, s, e, dados, None, lim, True)
                if not r:
                    continue
                topo = max(r[1]) + 4
                if topo <= e:
                    continue
                meio = [t for t in lista if s < t < topo]
                if any(t in duros for t in meio):
                    continue
                for t in meio:
                    starts.discard(t)
                    mudou = True
        if not mudou:
            break


HW_BLOCOS = [(0x8000, "GXFIFO"), (0x6C00, "AI"), (0x6800, "EXI"), (0x6400, "SI"),
             (0x6000, "DI"), (0x5000, "DSP"), (0x4000, "MI"), (0x3000, "PI"),
             (0x2000, "VI"), (0x1000, "PE"), (0x0000, "CP")]
HWMAP = {}  # funcao -> Counter de blocos de hardware acessados


def mapa_hw(pal):
    """Quais blocos de hardware (0xCC00xxxx) a funcao acessa, por constantes lis/addi."""
    conhecido, res = {}, Counter()
    for x in pal:
        o, yd, ya = x >> 26, (x >> 21) & 31, (x >> 16) & 31
        if o == 15 and ya == 0 and 0xCC00 <= (x & 0xFFFF) <= 0xCC01:  # lis
            conhecido[yd] = (x & 0xFFFF) << 16
        elif o == 14 and ya in conhecido:  # addi
            conhecido[yd] = (conhecido[ya] + s16(x & 0xFFFF)) & 0xFFFFFFFF
        elif o in (32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45,
                   48, 49, 50, 51, 52, 53, 54, 55) and ya in conhecido:
            ea = (conhecido[ya] + s16(x & 0xFFFF)) & 0xFFFFFFFF
            if 0xCC000000 <= ea < 0xCC010000:
                off = ea - 0xCC000000
                res[next(n for b, n in HW_BLOCOS if off >= b)] += 1
            if o in (32, 33, 34, 35, 40, 41, 42, 43) and yd != ya:
                conhecido.pop(yd, None)
        elif o not in (36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 16, 18, 19):
            conhecido.pop(yd, None)
            conhecido.pop(ya, None)
    return res


def traduzir(ini, fim, palavras, starts, dados):
    """Devolve (linhas, bloqueios). linhas e None se algo nao e suportado."""
    alvos, tab = set(), {}
    for k, x in enumerate(palavras):
        t = alvo_desvio(x, ini + 4 * k)
        if t is not None and ini <= t < fim:
            alvos.add(t)
        elif x == 0x4E800420:
            info = []
            r = achar_tabela(palavras, k, ini, fim, dados, info)
            if r:
                tab[ini + 4 * k] = r[1]
                alvos.update(r[1])
            else:
                mot = (info[0] if info else "") + (" fim=duro" if fim in DUROS else " fim=mole")
                SEM_TABELA.append((ini + 4 * k, ini, fim, palavras[max(0, k - 8):k], mot))
    out, bloq = [], set()
    ultima = None
    apos = False  # estamos depois do fim da funcao (so sobra dado)?
    for k, x in enumerate(palavras):
        a = ini + 4 * k
        if a in alvos:
            out.append("L_%08X:;" % a)
            apos = False
        if x == 0:  # preenchimento
            continue
        if apos and decode(x) is None:  # tabela/texto embutido depois do codigo
            continue
        ultima = x
        try:
            ls = insn(x, a, ini, fim, starts, tab)
            if ls:
                ls[0] += "  // %08X" % a
            out += ls
        except Nao as e:
            bloq.add(str(e))
            if str(e) == "desconhecida":
                DESCONHECIDAS.append((a, x))
        apos = fim_de_bloco(x)
    if ultima is None or not fim_de_bloco(ultima):
        if fim in starts:
            out.append("f_%08X(c);  // cai na proxima funcao" % fim)
        else:
            bloq.add("fim sem retorno")
    return (None if bloq else out), bloq


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    codigo, entrada = carregar(sys.argv[1])
    dados = secoes(sys.argv[1])
    duros = set(achar_funcoes(codigo, entrada)) | {i for i, _ in codigo}
    DUROS.update(duros)
    starts = set(duros)
    starts |= candidatos(codigo, dados, sorted(starts))
    starts = desvios_cruzados(codigo, starts)
    fundir_tabelas(codigo, dados, starts, duros)
    starts = desvios_cruzados(codigo, starts)
    lista = sorted(starts)

    funcs, contagem = [], Counter()
    ok_funcs = ok_insn = tot_insn = 0
    for ini, w in codigo:
        fim_sec = ini + 4 * len(w)
        ss = [s for s in lista if ini <= s < fim_sec]
        for i, s in enumerate(ss):
            e = ss[i + 1] if i + 1 < len(ss) else fim_sec
            pal = w[(s - ini) // 4:(e - ini) // 4]
            hw = mapa_hw(pal)
            if hw:
                HWMAP[s] = hw
            linhas, bloq = traduzir(s, e, pal, starts, dados)
            n = sum(1 for p in pal if p)
            tot_insn += n
            if linhas is None:
                for b in bloq:
                    contagem[b] += 1
                funcs.append((s, ["unsupported(c, %s, \"%s\");" % (u32(s), sorted(bloq)[0])]))
            else:
                ok_funcs += 1
                ok_insn += n
                funcs.append((s, linhas))

    gen = os.path.join("build", "gen")
    os.makedirs(gen, exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ppc.h"), gen)
    escreve(os.path.join(gen, "funcs.h"),
            '#pragma once\n#include "ppc.h"\n'
            + "".join("void f_%08X(CPU& c);\n" % s for s, _ in funcs))
    por_arq = 400
    n_partes = 0
    for p in range(0, len(funcs), por_arq):
        partes = ['#include "funcs.h"\n\n']
        for s, linhas in funcs[p:p + por_arq]:
            partes.append("void f_%08X(CPU& c) {\n    RE0_ENTER(%s);\n%s\n}\n\n"
                          % (s, u32(s), "\n".join("    " + l for l in linhas)))
        escreve(os.path.join(gen, "part_%03d.cpp" % (p // por_arq)), "".join(partes))
        n_partes += 1
    for velho in os.listdir(gen):
        if velho.startswith("part_") and velho.endswith(".cpp") and int(velho[5:8]) >= n_partes:
            os.remove(os.path.join(gen, velho))
    tabela = "".join("    {%s, f_%08X},\n" % (u32(s), s) for s, _ in funcs)
    escreve(os.path.join(gen, "dispatch.cpp"),
            '#include "funcs.h"\n\nconst FuncEntry g_funcs[] = {\n' + tabela
            + "};\nconst uint32_t g_nfuncs = %d;\n" % len(funcs))
    with open(os.path.join("build", "bloqueios.txt"), "w") as f:
        for b, n in contagem.most_common():
            f.write("%-28s %d\n" % (b, n))

    print("funcoes: %d | traduzidas: %d (%.1f%%)"
          % (len(funcs), ok_funcs, 100.0 * ok_funcs / len(funcs)))
    print("instrucoes cobertas: %.1f%%" % (100.0 * ok_insn / tot_insn))
    print("o que mais bloqueia (funcoes):")
    for b, n in contagem.most_common(12):
        print("  %-26s %d" % (b, n))
    pad, exemplo, motivos, ex_mot = Counter(), {}, Counter(), {}
    durezas = Counter()
    with open(os.path.join("build", "diagnostico.txt"), "w") as f:
        f.write("bctr sem tabela: %d\n\n" % len(SEM_TABELA))
        for a, ini_f, fim_f, ant, mot in SEM_TABELA:
            chave = " ".join((decode(w) or "?") for w in ant[-5:])
            pad[chave] += 1
            exemplo.setdefault(chave, a)
            cat = ("entrada fora da funcao" if mot.startswith("1a entrada")
                   else "tabela fora dos dados" if mot.startswith("tabela") else mot)
            motivos[cat] += 1
            durezas[(cat, mot.rsplit("=", 1)[-1])] += 1
            ex_mot.setdefault(cat, (a, mot))
            f.write("%08X (funcao %08X-%08X)  %s\n" % (a, ini_f, fim_f, mot))
            for w in ant:
                f.write("    %08X  %s\n" % (w, decode(w) or "?"))
        f.write("\ndesconhecidas:\n")
        for a, w in DESCONHECIDAS:
            f.write("%08X = %08X\n" % (a, w))
        f.write("\ndesvios para o meio de funcoes:\n")
        for a, t, i_f, f_f in DESVIOS:
            f.write("%08X -> %08X (funcao %08X-%08X)\n" % (a, t, i_f, f_f))
    print("bctr sem tabela, motivos:")
    for cat, n in motivos.most_common(5):
        a, mot = ex_mot[cat]
        print("  %3d  %s" % (n, cat))
        print("       ex. %08X: %s" % (a, mot))
        print("       fim duro: %d | mole: %d" % (durezas[(cat, "duro")], durezas[(cat, "mole")]))
    if DESCONHECIDAS:
        print("desconhecidas:", " ".join("%08X=%08X" % p for p in DESCONHECIDAS[:4]))
    if DESVIOS:
        print("desvios p/ meio:", " ".join("%08X>%08X" % (a, t) for a, t, _, _ in DESVIOS[:3]))
    with open(os.path.join("build", "hw_map.txt"), "w") as f:
        for s in sorted(HWMAP):
            f.write("%08X  %s\n" % (s, " ".join("%s:%d" % kv for kv in HWMAP[s].most_common())))
    nf, na = Counter(), Counter()
    for c in HWMAP.values():
        for b, n in c.items():
            nf[b] += 1
            na[b] += n
    print("hardware (funcoes/acessos):")
    print("  " + " | ".join("%s %d/%d" % (b, nf[b], na[b]) for _, b in HW_BLOCOS if nf[b]))
    print("detalhes em build/diagnostico.txt e build/hw_map.txt")
    print("C++ em build/gen/")


if __name__ == "__main__":
    main()
