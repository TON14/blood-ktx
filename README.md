# ktx

[![CI](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml)
[![Conformance](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml)
[![Benchmarks](https://github.com/TON14/blood-ktx/actions/workflows/benchmarks.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/benchmarks.yml)
[![BloodPkg](https://bloodpkg.org/badge/ton14/blood-ktx.svg)](https://bloodpkg.org/pkg/ton14/blood-ktx/)

Pure-Blood, zero-FFI, zero-`unsafe` **KTX2** container parser/validator, **Zstd** level decompressor (via `std.compress.zstd`), and **UASTC / ETC1S (BasisLZ) 4×4 → RGBA8** transcoder (`namespace ktx`, `caps: []`, `0` WASM imports).

## Blood Language Features Demonstrated

- **Structured parallelism (`std.tasks.par_for_chunks_mut`)** — [`uastc.blood`](uastc.blood) and [`ktx2.blood`](ktx2.blood) expose `decode_level_par` / `decode_uastc_level_par` (`needs { std.tasks.Tasks }`) across disjoint 4×4 block rows with zero `Mutex`es while keeping the library `caps: []` and compiling to `0`-import `wasm32`.
- **Portable SIMD (`std.simd.u32x4`)** — [`uastc_simd.blood`](uastc_simd.blood) accelerates single-subset UASTC interpolation with verified SIMD ↔ scalar parity (including non-opaque alpha mode 14).
- **Zero-allocation block decoders (`@budget`)** — [`ktx_tests.blood`](ktx_tests.blood) enforces `@budget(max_heap_allocs: 0, max_buffer_copies: 0)` on single 4×4 block UASTC and ETC1S wrappers.
- **Property-based testing (`pkg/verify`)** — [`ktx_tests.blood`](ktx_tests.blood) verifies mutation crash-freedom (with atomic `ok_hits > 0` non-vacuity check) and bit-exact `par == seq` parity (`test_deps: [Dep { name: "verify", source: .Blood }]`, `test_caps: [.Scheduler]`).
- **Built-in benchmarking (`blood bench`)** — [`ktx_bench.blood`](ktx_bench.blood) defines deterministic `std.perf.Bencher` benchmarks for `uastc_none`, `uastc_zstd`, and `etc1s_rgb`.
- **Strict static discipline** — [`blood-lint.json`](blood-lint.json) (`{"lexicon": true}`) passes with `0` findings and `0` library dead definitions (`blood lint --dead`).

## Features

- Strict KTX2 header, level index, `DFD`, `KVD`, and `SGD` bounds/overlap validation (`Limits`).
- Supercompression `NONE` (`0`), `BasisLZ` / `ETC1S` (`1`), and `ZSTD` (`2`) via Blood's built-in `std.compress.zstd.decompress`.
- Full 19-mode UASTC `4×4` → straight `RGBA8` decoder (modes `0..18`, solid-color mode 8, 2/3-subset partitions, dual-plane modes, L+A modes, ASTC BISE trit/quint unquantization).
- BasisLZ / `ETC1S` `4×4` → straight `RGBA8` decoder: single-slice RGB (`dfd = 44`) and dual-slice RGBA (`dfd = 60`), `u64`-buffered canonical Huffman tables with 10-bit fast lookup, endpoint/selector delta codebooks, `approx_move_to_front` history, and P-frame / `KTXanimData` rejection.

## Verified Correctness

Differentially verified byte-for-byte against C++ `BinomialLLC/basis_universal` (`c0a6c16fdc2bc1e0c8478d5834fec88af3550e6a`) across Khronos `glTF-Sample-Assets` (`6927e3f72051`):

| Suite | Result |
|---|---|
| Khronos `UASTC-Zstd` (36 textures) | **100 / 100 exact byte-for-byte** |
| Khronos `ETC1S-BasisLZ` (24 textures) | **72 / 72 exact byte-for-byte** |
| `supercompressionScheme = 0` (`NONE`, 100 unwrapped real levels + 3 synthetic edge-dim fixtures) | **103 / 103 exact byte-for-byte** |
| **Total differential suite** | **275 / 275 exact** (`0` fails, `0` false accepts, `0` unsupported) |
| `blood check`, `blood lint`, `blood lint --dead`, `blood test` & `--release` | **0 errors, 0 findings, 0 lib dead defs, 11 / 11 PASS** |
| WASM smoke `cdylib` (`wasm32-unknown-unknown --release --opt z`) | **0 imports, 143,732 B raw / 53,746 B gzip (`-9`), 221 functions** |

## Verified Performance

Warm in-process comparison (`bench/run.py`, schema `blood-bench-v1`, all **60** Khronos `.ktx2` files / **172** mip levels / `442,063,520` B RGBA8, **172 / 172 exact SHA-256 parity**) on 16-core Linux `x86_64` (`AMD Ryzen 7 8840HS`, Blood `0.0.25`, `g++ -O3 -std=c++17 -march=x86-64-v3`, Node.js `v24.18.0`, `warmup=1`, `iters=3`, `par_threads=16`):

| Target | Total (ms) | Total (MB/s) | UASTC-Zstd (MB/s) | ETC1S-BasisLZ (MB/s) | Peak RSS (KiB) |
|---|---:|---:|---:|---:|---:|
| C++ `basis_universal` (`-O3 -march=x86-64-v3`) | 428.79 | 983.2 | 858.6 | 1257.9 | 170,320 |
| **Blood `ktx` 1T (`decode_level`)** | **428.69** | **983.4** | 757.1 | **1780.1 (1.42× C++)** | **152,024 (-10.7%)** |
| **Blood `ktx` 16T (`PoolTasks`)** | **229.22** | **1839.2 (1.87× C++)** | **2040.6 (2.38× C++)** | **1600.8 (1.27× C++)** | 168,352 |
| **Node.js/V8 WASM (`--opt 3`, `0` imports)** | 798.61 | 527.9 | 378.4 | **1302.4 (1.04× native C++)** | 259,332 |

WASM bench probe (`--opt 3`): `187,127 B` raw / `67,651 B` gzip (`-9`), `0` imports.

## Reproduce Locally

```sh
blood check && blood lint && blood test && blood test --release
blood bench --samples 10
python3 conformance/run.py --fetch
python3 bench/run.py --fetch
```

Workflows: [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`.github/workflows/conformance.yml`](.github/workflows/conformance.yml), [`.github/workflows/benchmarks.yml`](.github/workflows/benchmarks.yml).

## Scope & Limitations

- Supports `UASTC` (`colorModel = 166`) with `NONE` / `ZSTD` and `ETC1S` (`colorModel = 163`) with `BasisLZ` (`supercompressionScheme = 1`).
- `decode_level_par` parallelizes UASTC block rows via `std.tasks.Tasks`; ETC1S slices have sequential bitstream dependencies and decode single-threaded.
- Out of scope: ETC1S video P-frame sequences (`KTXanimData` / `imageFlags & 2`), global/hybrid selector codebooks, and raw uncompressed `vkFormat != 0` textures.
- Cubemap (`faces = 6`) and multi-layer array (`layers > 1`, incl. `layers = 2, faces = 6`) slicing are covered by unit tests in [`ktx_tests.blood`](ktx_tests.blood) rather than upstream differential vectors.
- `conformance/wasm_smoke` and `bench/wasm_probe` declare `ffi: Ffi` solely to satisfy Blood's `--emit cdylib` export requirement; the `ktx` package itself keeps `caps: []` and zero FFI.

## License

MIT
