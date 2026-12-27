# ktx

Pure-Blood, zero-FFI, zero-`unsafe` **KTX2** container parser/validator, **Zstd** level decompressor (via `std.compress.zstd`), and **UASTC 4×4 → RGBA8** transcoder (`namespace ktx`, `caps: []`).

## Features (`v0.1.0`)

- Strict KTX2 header, level index, `DFD` (Data Format Descriptor), `KVD`, and `SGD` bounds validation (`Limits`).
- Supercompression `NONE` (`0`) and `ZSTD` (`2`) via Blood's built-in `std.compress.zstd.decompress`.
- Full 19-mode UASTC `4×4` → straight `RGBA8` decoder (modes `0..18`, including solid-color mode 8, 2/3-subset partitions, dual-plane modes, L+A modes, and ASTC BISE trit/quint endpoint unquantization).
- Zero host capabilities (`caps: []`), zero dependencies outside `std`.

## Verification (`v0.1.0`)

- `blood check`: 0 errors | `blood lint` (`{"lexicon": true}`): 0 findings | `blood test`: 3 / 3 PASS
- Differential oracle vs compiled C++ `BinomialLLC/basis_universal`: **100 / 100 mip levels exact byte-for-byte** across **all 36** Khronos `glTF-Sample-Assets` UASTC `.ktx2` files (**all 19 modes `0..18` exercised**, >4.2M L0 blocks, `0` diffs).

## Scope

- `v0.1.0` supports `UASTC` (`colorModel = 166`) with `NONE` / `ZSTD` supercompression; `ETC1S` / `BasisLZ` (`supercompressionScheme = 1`, the remaining 24/60 Khronos `.ktx2` files) is planned for `v0.2.0`.

## License

MIT
