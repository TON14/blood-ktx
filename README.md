# ktx

[![CI](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/ci.yml)
[![Conformance](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml/badge.svg)](https://github.com/TON14/blood-ktx/actions/workflows/conformance.yml)

Pure-Blood, zero-FFI, zero-`unsafe` **KTX2** container parser/validator, **Zstd** level decompressor (via `std.compress.zstd`), and **UASTC / ETC1S (BasisLZ) 4×4 → RGBA8** transcoder (`namespace ktx`, `caps: []`).

## Features (`v0.2.0`)

- Strict KTX2 header, level index, `DFD` (Data Format Descriptor), `KVD`, and `SGD` bounds/overlap validation (`Limits`).
- Supercompression `NONE` (`0`), `BasisLZ` / `ETC1S` (`1`), and `ZSTD` (`2`) via Blood's built-in `std.compress.zstd.decompress`.
- Full 19-mode UASTC `4×4` → straight `RGBA8` decoder (modes `0..18`, including solid-color mode 8, 2/3-subset partitions, dual-plane modes, L+A modes, and ASTC BISE trit/quint endpoint unquantization).
- BasisLZ / `ETC1S` `4×4` → straight `RGBA8` decoder: single-slice RGB (`dfd = 44`) and dual-slice RGBA (`dfd = 60`, alpha in green channel), canonical Huffman tables with 10-bit fast lookup, endpoint/selector delta codebooks, `approx_move_to_front` history, and P-frame / `KTXanimData` rejection.
- Unified `decode_level` / `decode_rgba8` entry points plus format-specific `decode_uastc_level` / `decode_etc1s_level`.
- Zero host capabilities (`caps: []`), zero dependencies outside `std`.

## Verification (`v0.2.0`)

- **CI ([ci.yml](.github/workflows/ci.yml)):** Runs `blood check`, `blood lint` (`{"lexicon": true}`), `blood test`, and compiles `conformance/wasm_smoke` (`wasm32-unknown-unknown --emit cdylib --release --opt z`) with `conformance/check_wasm_imports.py` to catch compiler/lint regressions, accidental host imports, and WebAssembly build breaks.
  - `blood check`: `0` errors | `blood lint`: `0` findings | `blood test`: `5 / 5 PASS`
  - WASM smoke (`ktx_smoke_probe` calling `parse_header` + `decode_level`): `142,497` bytes raw (`53,265` bytes gzip `-9`), `0` imports.
- **Conformance ([conformance.yml](.github/workflows/conformance.yml)):** Compiles C++ `BinomialLLC/basis_universal` and a temporary Blood CLI against live repo sources, then verifies byte-for-byte RGBA8 agreement across Khronos `glTF-Sample-Assets` `.ktx2` textures (pinned in `conformance/pinned-commits.json`). Runs on tag pushes (`v*`), manually via `workflow_dispatch`, and weekly via cron; attaches `conformance-report.json` to tag releases.
  - **172 / 172 mip levels exact byte-for-byte** across **60** `.ktx2` files (**36 UASTC Zstd** = `100 / 100`, **24 ETC1S BasisLZ** = `72 / 72`, `0` fails, `0` false accepts, `0` unsupported).

### Local Reproduction

```sh
python3 conformance/run.py --fetch
```

Requires `blood` (`0.0.25`), `python3` (stdlib only), `git`, and C/C++ compilers (`CC`/`CXX`, defaulting to `gcc`/`clang` and `g++`/`clang++`). Fetches sparse checkouts of the pinned upstream commits into `conformance/.cache/upstreams/`, enforces the pinned corpus counts (`60` files, `172` levels: `ktx2_uastc_zstd` = `36` files / `100` levels, `ktx2_etc1s_basislz` = `24` files / `72` levels), and writes `conformance-report.json`. Pass `--basis-dir` and `--samples-dir` to run offline against existing checkouts (add `--enforce-pinned-counts` to enforce the pinned Khronos counts offline).

## Scope & Limitations

- Supports `UASTC` (`colorModel = 166`) with `NONE` / `ZSTD` and `ETC1S` (`colorModel = 163`) with `BasisLZ` (`supercompressionScheme = 1`).
- Out of scope: ETC1S video P-frame sequences (`KTXanimData` / `imageFlags & 2`), global/hybrid selector codebooks, and raw uncompressed `vkFormat != 0` textures.
- Differential corpus covers `2D` textures across `5` Khronos `glTF-Sample-Assets` models (`AnisotropyBarnLamp`, `CarConcept`, `ChronographWatch`, `FlightHelmet`, `StainedGlassLamp`), checking up to 3 mip levels per file (`0`, `levels - 1`, `levels // 2`). It does not include `supercompressionScheme = 0` (`NONE`) real-world assets or cubemap/array differential vectors. `ktx_tests.blood` covers `NONE` and cubemap face slicing (`faces = 6`), while multi-layer array slicing (`layers > 1`) does not yet have unit test coverage.
- `conformance/wasm_smoke` declares `ffi: Ffi { symbols: ["ktx_smoke_probe"] }` solely to satisfy Blood's `--emit cdylib` export requirement for the smoke module; the `ktx` package itself keeps `caps: []` and zero FFI.

## License

MIT
