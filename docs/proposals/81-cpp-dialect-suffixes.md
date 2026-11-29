# #81 `.tcc`, `.cu` / `.cuh` and `.ino` indexed as C++

status: approved (owner Q/A 2026-11-29)
milestone: v2.4.0

## Problem
2.0.0's P2 (C2) routed every C++ suffix doxygen indexes by default to the AST layers
(`clew/harvest.py` `_CPP_EXTS`). `.tcc`, `.cu` and `.ino` were left to an owner decision. Today
those files reach neither doxygen (`DOXYGEN_DEFAULT_FILE_PATTERNS` lacks them) nor any AST layer
(calls, locks, threads, blocking, macro refs): they are invisible.

Present locally (find, excluding .git and build/):
- entropic: 225 `.cu` and 99 `.cuh`, all under `extern/llama.cpp/ggml/src/ggml-cuda` (vendored)
- greenwood-clock: 1 `.ino` (lvgl's Arduino example)
- `.tcc`: none locally. It is GCC's libstdc++ convention for template implementations, and
  plain C++.

CUDA is not plain C++. Measured on ggml-cuda's 76 top-level `.cu` files (32,822 lines), parsed
by the C++ grammar unchanged:

| | files with parse errors | error nodes | call sites |
|---|---|---|---|
| as written | 70 / 76 | 845 | 7,339 |
| `<<<grid, block>>>` launches masked | 70 | 653 | 7,517 |
| launches and CUDA qualifiers masked | **26** | **247** | 7,512 |

The 247 left are ordinary macro noise (`GGML_TENSOR_LOCALS(...)`), as in any C++ tree.

## Change
- `.tcc`, `.ino`, `.cu`, `.cuh` route to the C++ grammar (`_CPP_EXTS`), so every AST layer
  sees them. The guard's cpp `extensions` default gains them too.
- **CUDA masking**, for `.cu` / `.cuh` only, applied in `_ast_parse_one_file` before the parse:
  each `<<<...>>>` launch configuration, and each of `__global__ __device__ __host__
  __forceinline__ __noinline__ __shared__ __constant__ __managed__ __restrict__
  __launch_bounds__(...)`, is replaced by spaces of the same length. Every byte offset and line
  is unchanged, so every layer's line attribution holds, and `kernel<<<g, b>>>(args)` reads as
  the call `kernel(args)`, which it is.
- **doxygen**: `*.tcc *.ino *.cu *.cuh` join the default FILE_PATTERNS, with forced
  `EXTENSION_MAPPING` entries (`tcc=C++ ino=C++ cu=C++ cuh=C++`). A repository's own Doxyfile
  mapping is respected where it already names one of them.
- The harvest stage versions that read `.cu` content move, because the masking changes what they
  parse. `CLEW_BUILD_VERSION` moves only if a table shape does, and it should not.

## Not changed
- `.m`/`.mm` (Objective-C), `.hip`, `.metal`.
- No CUDA semantics: the masked qualifiers are not recorded (a `__global__` kernel is an ordinary
  function to clew).

## Tests (RED first)
- The router: each suffix gets the C++ grammar.
- Masking: a `.cu` fixture with a launch and `__global__ __launch_bounds__(256)` parses with 0
  error nodes, the launch harvests as a call to the kernel at its own line, and the bytes keep
  their length and newlines.
- A `.cpp` holding the literal text `<<<` is NOT masked (CUDA files only).
- doxygen: the forced patterns and mapping appear in the generated Doxyfile.

## Measurement
- entropic: memberdef rows and call edges before and after, per suffix.
- Parse-error counts on ggml-cuda (the table above, re-run on the real pipeline).
- Build time. ggml-cuda adds 32,822 lines in top-level files plus 135 template instances.

## Decisions (owner Q/A 2026-11-29)
1. **Default on for all four** (`.tcc .ino .cu .cuh`). A repository that does not want them
   excludes the paths.
2. **CUDA masking: yes**, for `.cu` / `.cuh` only, with equal-length spaces.
