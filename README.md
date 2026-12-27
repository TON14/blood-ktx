# ktx

Pure-Blood, zero-FFI, zero-`unsafe` **KTX2** container parser/validator, **Zstd** level decompressor (via `std.compress.zstd`), and **UASTC / ETC1S (BasisLZ) 4×4 → RGBA8** transcoder (`namespace ktx`, `caps: []`).

## Features (`v0.2.0`)

- Strict KTX2 header, level index, `DFD` (Data Format Descriptor), `KVD`, and `SGD` bounds/overlap validation (`Limits`).
- Supercompression `NONE` (`0`), `BasisLZ` / `ETC1S` (`1`), and `ZSTD` (`2`) via Blood's built-in `std.compress.zstd.decompress`.
- Full 19-mode UASTC `4×4` → straight `RGBA8` decoder (modes `0..18`, including solid-color mode 8, 2/3-subset partitions, dual-plane modes, L+A modes, and ASTC BISE trit/quint endpoint unquantization).
- BasisLZ / `ETC1S` `4×4` → straight `RGBA8` decoder: single-slice RGB (`dfd = 44`) and dual-slice RGBA (`dfd = 60`, alpha in green channel), canonical Huffman tables with 10-bit fast lookup, endpoint/selector delta codebooks, `approx_move_to_front` history, and P-frame / `KTXanimData` rejection.
- Unified `decode_level` / `decode_rgba8` entry points plus format-specific `decode_uastc_level` / `decode_etc1s_level`.
- Zero host capabilities (`caps: []`), zero dependencies outside `std`.

## Verification (`v0.2.0`)

- `blood check`: 0 errors | `blood lint` (`{"lexicon": true}`): 0 findings | `blood test`: 5 / 5 PASS
- Differential oracle vs compiled C++ `BinomialLLC/basis_universal`: **172 / 172 mip levels exact byte-for-byte** across **all 60** Khronos `glTF-Sample-Assets` `.ktx2` files (**36 UASTC Zstd** = `100 / 100`, **24 ETC1S BasisLZ** = `72 / 72`, `0` diffs).

## Scope

- Supports `UASTC` (`colorModel = 166`) with `NONE` / `ZSTD` and `ETC1S` (`colorModel = 163`) with `BasisLZ` (`supercompressionScheme = 1`).
- Out of scope: ETC1S video P-frame sequences (`KTXanimData` / `imageFlags & 2`), global/hybrid selector codebooks, and raw uncompressed `vkFormat != 0` textures.

## License

MIT
