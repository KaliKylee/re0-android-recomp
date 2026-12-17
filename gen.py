#!/usr/bin/env python3
"""re0-android-recomp, etapa 2: gera C++ a partir do main.dol.

Traduz inteiros, memoria, comparacoes e desvios. Funcoes com qualquer
instrucao ainda nao suportada viram um stub que avisa e aborta; o relatorio
mostra quais instrucoes bloqueiam mais funcoes.

uso:    python gen.py main1.dol
saida:  build/gen/ (part_*.cpp, funcs.h, dispatch.cpp, ppc.h)
        build/bloqueios.txt
"""
import os
import shutil
import sys
from bisect import bisect_right
from collections import Counter

from recomp import achar_funcoes, carregar, decode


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
SPRS = {1: "xer", 8: "lr", 9: "ctr"}
RC_D = set(ARIT)
RC_A = set(LOGIC) | {"rlwinm", "rlwimi", "rlwnm", "slw", "srw", "sraw",
                     "srawi", "cntlzw", "extsb", "extsh"}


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


def insn(x, a, ini, fim, starts):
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
        if spr not in SPRS:
            raise Nao("%s %d" % (nome, spr))
        if nome == "mfspr":
            L.append("%s = c.%s;" % (R(d), SPRS[spr]))
        else:
            L.append("c.%s = %s;" % (SPRS[spr], R(d)))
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
        if x & 1:
            raise Nao("bclrl")
        cond = condicao(d, ra)
        L.append("return;" if cond is None else "if (%s) return;" % cond)
    elif nome == "bcctr":
        if x & 1 and d == 20:
            L.append("c.lr = %s; call_ind(c, c.ctr);" % u32(a + 4))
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


def traduzir(ini, fim, palavras, starts):
    """Devolve (linhas, bloqueios). linhas e None se algo nao e suportado."""
    alvos = set()
    for k, x in enumerate(palavras):
        t = alvo_desvio(x, ini + 4 * k)
        if t is not None and ini <= t < fim:
            alvos.add(t)
    out, bloq = [], set()
    ultima = None
    for k, x in enumerate(palavras):
        a = ini + 4 * k
        if a in alvos:
            out.append("L_%08X:;" % a)
        if x == 0:  # preenchimento
            continue
        ultima = x
        try:
            out += insn(x, a, ini, fim, starts)
        except Nao as e:
            bloq.add(str(e))
    if ultima is None or not terminal(ultima):
        if fim in starts:
            out.append("f_%08X(c);  // cai na proxima funcao" % fim)
        else:
            bloq.add("fim sem retorno")
    return (None if bloq else out), bloq


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    codigo, entrada = carregar(sys.argv[1])
    starts = set(achar_funcoes(codigo, entrada)) | {i for i, _ in codigo}

    # desvios (sem link) que saem da funcao viram novos pontos de entrada
    lista = sorted(starts)
    faixa = [(i, i + 4 * len(w)) for i, w in codigo]
    novos = set()
    for ini, w in codigo:
        for k, x in enumerate(w):
            t = alvo_desvio(x, ini + 4 * k)
            if t is None or not any(lo <= t < hi for lo, hi in faixa):
                continue
            if bisect_right(lista, ini + 4 * k) != bisect_right(lista, t):
                novos.add(t)
    starts |= novos
    lista = sorted(starts)

    funcs, contagem = [], Counter()
    ok_funcs = ok_insn = tot_insn = 0
    for ini, w in codigo:
        fim_sec = ini + 4 * len(w)
        ss = [s for s in lista if ini <= s < fim_sec]
        for i, s in enumerate(ss):
            e = ss[i + 1] if i + 1 < len(ss) else fim_sec
            pal = w[(s - ini) // 4:(e - ini) // 4]
            linhas, bloq = traduzir(s, e, pal, starts)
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
    shutil.rmtree(gen, ignore_errors=True)
    os.makedirs(gen)
    shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ppc.h"), gen)
    with open(os.path.join(gen, "funcs.h"), "w") as f:
        f.write('#pragma once\n#include "ppc.h"\n')
        for s, _ in funcs:
            f.write("void f_%08X(CPU& c);\n" % s)
    por_arq = 400
    for p in range(0, len(funcs), por_arq):
        with open(os.path.join(gen, "part_%03d.cpp" % (p // por_arq)), "w") as f:
            f.write('#include "funcs.h"\n\n')
            for s, linhas in funcs[p:p + por_arq]:
                f.write("void f_%08X(CPU& c) {\n" % s)
                f.write("\n".join("    " + l for l in linhas))
                f.write("\n}\n\n")
    with open(os.path.join(gen, "dispatch.cpp"), "w") as f:
        f.write('#include "funcs.h"\n\nconst FuncEntry g_funcs[] = {\n')
        for s, _ in funcs:
            f.write("    {%s, f_%08X},\n" % (u32(s), s))
        f.write("};\nconst uint32_t g_nfuncs = %d;\n" % len(funcs))
    with open(os.path.join("build", "bloqueios.txt"), "w") as f:
        for b, n in contagem.most_common():
            f.write("%-28s %d\n" % (b, n))

    print("funcoes: %d | traduzidas: %d (%.1f%%)"
          % (len(funcs), ok_funcs, 100.0 * ok_funcs / len(funcs)))
    print("instrucoes cobertas: %.1f%%" % (100.0 * ok_insn / tot_insn))
    print("o que mais bloqueia (funcoes):")
    for b, n in contagem.most_common(12):
        print("  %-26s %d" % (b, n))
    print("C++ em build/gen/")


if __name__ == "__main__":
    main()
