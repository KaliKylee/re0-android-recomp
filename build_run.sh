#!/bin/sh
# Compila o C++ gerado (build/gen) + runtime.cpp + mmio.cpp e liga em ./re0run.
# So recompila o que mudou. uso: sh build_run.sh   (opcionais: CXX=clang++  JOBS=4)
set -e
CXX=${CXX:-clang++}
JOBS=${JOBS:-4}
mkdir -p build/obj
cp ppc.h build/gen/ppc.h
for o in build/obj/part_*.o; do   # remove objetos de partes que nao existem mais
  [ -e "$o" ] || continue
  [ -f "build/gen/$(basename "$o" .o)" ] || rm -f "$o"
done
for f in build/gen/*.cpp runtime.cpp mmio.cpp; do
  o="build/obj/$(basename "$f").o"
  if [ ! -f "$o" ] || [ "$f" -nt "$o" ] || [ ppc.h -nt "$o" ] || [ build/gen/funcs.h -nt "$o" ]; then echo "$f"; fi
done | xargs -r -P "$JOBS" -I{} sh -c '"$0" -std=c++17 -O1 -w -DRE0_CALLS -Ibuild/gen -c "$1" -o "build/obj/$(basename "$1").o"' "$CXX" {}
"$CXX" build/obj/*.o -o re0run
echo "pronto: ./re0run main1.dol"
