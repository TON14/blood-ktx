# ktx

[![CI](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml)
[![Conformance](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml)
[![Benchmarks](https://github.com/TON14/blood-ktx/actions/workflows/benchmarks.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/benchmarks.yml)

Pure-Blood, zero-FFI, zero-`unsafe` **KTX2** container parser/validator, **Zstd** level decompressor (via `std.compress.zstd`), and **UASTC / ETC1S (BasisLZ) 4×4 → RGBA8** transcoder (`namespace ktx`, `caps: []`, `0` WASM imports).

## Features

- Strict KTX2 header, level index, `DFD` (Data Format Descriptor), `KVD`, and `SGD` bounds/overlap validation (`Limits`).
- Supercompression `NONE` (`0`), `BasisLZ` / `ETC1S` (`1`), and `ZSTD` (`2`) via Blood's built-in `std.compress.zstd.decompress`.
- Full 19-mode UASTC `4×4` → straight `RGBA8` decoder (modes `0..18`, including solid-color mode 8, 2/3-subset partitions, dual-plane modes, L+A modes, and ASTC BISE trit/quint endpoint unquantization) using a 128-bit `u64`-pair bitreader and `std.simd.u32x4` single-subset interpolation (`uastc_simd.blood`).
- BasisLZ / `ETC1S` `4×4` → straight `RGBA8` decoder: single-slice RGB (`dfd = 44`) and dual-slice RGBA (`dfd = 60`, alpha in green channel), `u64`-buffered canonical Huffman tables with 10-bit fast lookup, endpoint/selector delta codebooks, `approx_move_to_front` history, and P-frame / `KTXanimData` rejection.
- Sequential (`decode_level`, `decode_rgba8`, `decode_uastc_level`, `decode_etc1s_level`) and structured-parallel (`decode_level_par`, `decode_uastc_level_par`, `needs { std.tasks.Tasks }` across disjoint 4×4 block rows via `std.tasks.par_for_chunks_mut`) APIs.
- Zero host capabilities on the library (`caps: []`), zero runtime dependencies outside `std`. Tests declare `test_caps: [.Scheduler]` (for `std.tasks.PoolTasks` parity tests) and `test_deps: [Dep { name: "verify", source: .Blood }]` (for property tests).

## Verification

- **CI ([ci.yml](.github/workflows/ci.yml)):** Runs `blood pkg fetch`, `blood check`, `blood lint` (`{"lexicon": true}`), `blood test`, and compiles `conformance/wasm_smoke` (`wasm32-unknown-unknown --emit cdylib --release --opt z`) with `conformance/check_wasm_imports.py`.
  - `blood check`: `0` errors | `blood lint`: `0` findings | `blood lint --dead`: `0` library dead definitions
  - `blood test`: `11 / 11 PASS` | `blood test --release`: `11 / 11 PASS` (including `layers > 1` array and `layers=2, faces=6` cubemap-array slicing, `par == seq` parity + error propagation, `uastc` SIMD vs scalar parity, `@budget(max_heap_allocs: 0, max_buffer_copies: 0)` single 4×4 block wrappers for UASTC and ETC1S, and `pkg/verify` mutation/crash-freedom + `par == seq` property tests).
  - WASM smoke (`ktx_smoke_probe` calling `parse_header` + `decode_level`): `143,732` bytes raw (`53,746` bytes gzip `-9`), `0` imports.
- **Conformance ([conformance.yml](.github/workflows/conformance.yml)):** Compiles C++ `BinomialLLC/basis_universal` and a temporary Blood CLI against live repo sources, then verifies byte-for-byte RGBA8 agreement across Khronos `glTF-Sample-Assets` `.ktx2` textures (pinned in `conformance/pinned-commits.json`) plus `supercompressionScheme = 0` (`NONE`) differential vectors (unwrapped real Khronos UASTC mip levels via `zstd` CLI when available plus synthetic edge-dimension fixtures).
  - **275 / 275 exact byte-for-byte** (`172 / 172` Khronos corpus: **36 UASTC Zstd** = `100 / 100`, **24 ETC1S BasisLZ** = `72 / 72`; plus **103 / 103** `supercompressionScheme = 0` `NONE`; `0` fails, `0` false accepts, `0` unsupported).
- **Warm Benchmarks ([benchmarks.yml](.github/workflows/benchmarks.yml), schema `blood-bench-v1`):** Warm in-process comparison across all 60 Khronos `.ktx2` files / 172 mip levels (`442,063,520` bytes RGBA8), verifying `172 / 172` exact SHA-256 parity across C++ `basis_universal` (`g++ -O3 -std=c++17 -march=x86-64-v3`), Blood 1T, Blood 16T (`PoolTasks`), and Node.js `v24.18.0` / V8 WASM (`--opt 3`, `0` imports) on 16-core Linux `x86_64`:

| Target | Total (ms) | Total (MB/s) | UASTC-Zstd (MB/s) | ETC1S-BasisLZ (MB/s) | Peak RSS (KiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| C++ `basis_universal` (`-O3`) | 469.45 | 898.0 | 781.2 | 1149.1 | 169,924 |
| Blood `ktx` 1T (`decode_level`) | 525.29 | 802.6 | 614.9 | 1483.4 | 152,024 |
| Blood `ktx` 16T (`PoolTasks`) | 259.15 | 1626.8 | 1842.0 | 1392.2 | 168,160 |
| Node.js/V8 WASM (`--opt 3`, 0 imports) | 877.56 | 480.4 | 343.2 | 1206.8 | 261,036 |

### Local Reproduction

```sh
python3 conformance/run.py --fetch
python3 bench/run.py --fetch
blood bench --samples 10
```

Requires `blood` (`0.0.25`), `python3` (stdlib only), `git`, C/C++ compilers (`CC`/`CXX`), and (for `bench/run.py` WASM throughput) `node` and `wasm-ld`/`lld`. Pass `--basis-dir` and `--samples-dir` to run offline against existing checkouts (add `--enforce-pinned-counts` on `conformance/run.py` to enforce the pinned Khronos counts offline).

## Scope & Limitations

- Supports `UASTC` (`colorModel = 166`) with `NONE` / `ZSTD` and `ETC1S` (`colorModel = 163`) with `BasisLZ` (`supercompressionScheme = 1`).
- `decode_level_par` parallelizes UASTC block rows via `std.tasks.Tasks`; ETC1S slices have sequential bitstream dependencies and decode on a single thread.
- Out of scope: ETC1S video P-frame sequences (`KTXanimData` / `imageFlags & 2`), global/hybrid selector codebooks, and raw uncompressed `vkFormat != 0` textures.
- Real-world differential corpus covers `2D` textures across `5` Khronos `glTF-Sample-Assets` models (`AnisotropyBarnLamp`, `CarConcept`, `ChronographWatch`, `FlightHelmet`, `StainedGlassLamp`), checking up to 3 mip levels per file (`0`, `levels - 1`, `levels // 2`). `NONE` differential parity tests unwrapped versions of those 100 real UASTC mip levels plus 3 synthetic edge-dimension fixtures (`5×3`, `13×9`, `16×16`). Cubemap (`faces = 6`) and multi-layer array (`layers > 1`, including `layers = 2, faces = 6`) slicing are covered by unit tests in `ktx_tests.blood` rather than upstream differential vectors.
- `conformance/wasm_smoke` and `bench/wasm_probe` declare `ffi: Ffi` solely to satisfy Blood's `--emit cdylib` export requirement; the `ktx` package itself keeps `caps: []` and zero FFI.

## License

MIT
