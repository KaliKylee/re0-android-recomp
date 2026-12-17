# re0-android-recomp

Recompilação estática do Resident Evil 0 (GameCube, PAL `GBZP08`) para Android.
Projeto em andamento.

## Como funciona

O recompilador lê o executável (`main.dol`) da **sua própria cópia** do jogo,
traduz o código PowerPC (Gekko) para C++ e o resultado é compilado para ARM64.
O jogo em si (dados, vídeos, áudio) nunca faz parte deste repositório: o app lê
os arquivos da sua cópia, extraídos da sua ISO.

## Aviso importante

- Não envie ISO, `.rvz`, `main.dol` nem o C++ gerado para um repositório **público**.
  Eles são código e dados do jogo. Se quiser guardá-los no GitHub, use um
  repositório **privado**.
- O `.gitignore` já bloqueia ISOs e a pasta `build/`.

## Etapa 1: análise (atual)

```bash
python recomp.py main1.dol
```

Gera na pasta `build/`:

| arquivo | conteúdo |
|---|---|
| `funcs.txt` | endereços das funções encontradas |
| `hw.txt` | funções que acessam registradores de hardware (`0xCC00xxxx`) |
| `mnemonicos.txt` | instruções usadas pelo jogo, com contagem |
| `desconhecidas.txt` | palavras que o decodificador ainda não reconhece |

## Próximas etapas

1. Decodificador 100% (zerar `desconhecidas.txt` ou separar o que é dado).
2. Gerador de C++ para as instruções de inteiros e desvios.
3. Ponto flutuante e paired singles.
4. Runtime: memória, SDK do GameCube, vídeo (GX → OpenGL ES) e áudio.
5. App Android e workflow de build.
