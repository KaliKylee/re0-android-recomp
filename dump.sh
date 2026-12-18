#!/bin/sh
# Mostra o C++ gerado de uma funcao.   uso: sh dump.sh 8019BE44
grep -h -A400 "^void f_$1(CPU& c) {" build/gen/part_*.cpp | sed '/^}/q'
