#!/bin/sh
# Compila o C++ gerado (build/gen) + runtime.cpp + mmio.cpp e liga em ./re0run
# uso: sh build_run.sh        (variaveis opcionais: CXX=clang++  JOBS=4)
set -e
CXX=${CXX:-clang++}
JOBS=${JOBS:-4}
mkdir -p build/obj
rm -f build/obj/*.o
cp ppc.h build/gen/ppc.h
for f in build/gen/*.cpp runtime.cpp mmio.cpp; do echo "$f"; done |
  xargs -P "$JOBS" -I{} sh -c '"$0" -std=c++17 -O1 -w -Ibuild/gen -c "$1" -o "build/obj/$(basename "$1").o"' "$CXX" {}
"$CXX" build/obj/*.o -o re0run
echo "pronto: ./re0run main1.dol"
