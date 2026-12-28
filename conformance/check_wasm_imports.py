#!/usr/bin/env python3
"""Pure-stdlib WASM import verifier and size reporter.

Parses the binary WebAssembly format directly, verifies that section 2 (Import)
is either absent or declares zero imports, optionally verifies required export
names, and prints raw and deterministic gzip -9 byte sizes.
"""
import argparse
import gzip
import pathlib
import sys

WASM_MAGIC = b"\x00asm"
WASM_VERSION = b"\x01\x00\x00\x00"


class WasmFormatError(ValueError):
    """Raised when a WebAssembly binary is malformed or truncated."""


def read_uleb128(data: bytes, pos: int, end: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= end:
            raise WasmFormatError(f"truncated LEB128 at offset {pos}")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            if shift == 28 and (byte >> 4) != 0:
                raise WasmFormatError(f"u32 LEB128 overflow at offset {pos - 1}")
            return result, pos
        shift += 7
        if shift > 28:
            raise WasmFormatError(f"u32 LEB128 too long at offset {pos - 1}")


def read_name(data: bytes, pos: int, end: int) -> tuple[str, int]:
    length, pos = read_uleb128(data, pos, end)
    if pos + length > end:
        raise WasmFormatError(f"truncated name at offset {pos} (len={length})")
    raw = data[pos : pos + length]
    try:
        return raw.decode("utf-8"), pos + length
    except UnicodeDecodeError as exc:
        raise WasmFormatError(f"invalid UTF-8 name at offset {pos}: {exc}") from exc


def skip_limits(data: bytes, pos: int, end: int) -> int:
    if pos >= end:
        raise WasmFormatError(f"truncated limits flags at offset {pos}")
    flags = data[pos]
    pos += 1
    if flags not in (0x00, 0x01):
        raise WasmFormatError(f"invalid limits flags 0x{flags:02x} at offset {pos - 1}")
    _, pos = read_uleb128(data, pos, end)
    if flags == 0x01:
        _, pos = read_uleb128(data, pos, end)
    return pos


def parse_imports(data: bytes, start: int, end: int) -> list[str]:
    count, pos = read_uleb128(data, start, end)
    imports: list[str] = []
    for _ in range(count):
        module, pos = read_name(data, pos, end)
        field, pos = read_name(data, pos, end)
        if pos >= end:
            raise WasmFormatError(f"truncated import kind at offset {pos}")
        kind = data[pos]
        pos += 1
        if kind == 0x00:  # func
            _, pos = read_uleb128(data, pos, end)
        elif kind == 0x01:  # table
            if pos >= end:
                raise WasmFormatError(f"truncated table reftype at offset {pos}")
            pos += 1
            pos = skip_limits(data, pos, end)
        elif kind == 0x02:  # memory
            pos = skip_limits(data, pos, end)
        elif kind == 0x03:  # global
            if pos + 2 > end:
                raise WasmFormatError(f"truncated global type at offset {pos}")
            pos += 2
        else:
            raise WasmFormatError(f"invalid import kind 0x{kind:02x} at offset {pos - 1}")
        imports.append(f"{module}.{field}")
    if pos != end:
        raise WasmFormatError(f"import section trailing bytes ({end - pos})")
    return imports


def parse_exports(data: bytes, start: int, end: int) -> list[str]:
    count, pos = read_uleb128(data, start, end)
    exports: list[tuple[str, int]] = []
    for _ in range(count):
        name, pos = read_name(data, pos, end)
        if pos >= end:
            raise WasmFormatError(f"truncated export kind at offset {pos}")
        kind = data[pos]
        pos += 1
        if kind not in (0x00, 0x01, 0x02, 0x03):
            raise WasmFormatError(f"invalid export kind 0x{kind:02x} at offset {pos - 1}")
        _, pos = read_uleb128(data, pos, end)
        exports.append((name, kind))
    if pos != end:
        raise WasmFormatError(f"export section trailing bytes ({end - pos})")
    return exports


def parse_code_section(data: bytes, start: int, end: int) -> int:
    count, pos = read_uleb128(data, start, end)
    for idx in range(count):
        body_size, pos = read_uleb128(data, pos, end)
        if pos + body_size > end:
            raise WasmFormatError(
                f"code body {idx} extends past section end ({pos + body_size} > {end})"
            )
        pos += body_size
    if pos != end:
        raise WasmFormatError(f"code section trailing bytes ({end - pos})")
    return count


def inspect_wasm(data: bytes) -> tuple[list[str], list[tuple[str, int]], int]:
    if len(data) < 8:
        raise WasmFormatError(f"file too small ({len(data)} bytes)")
    if data[:4] != WASM_MAGIC:
        raise WasmFormatError("invalid WASM magic header")
    if data[4:8] != WASM_VERSION:
        raise WasmFormatError(f"unsupported WASM version {data[4:8]!r}")

    pos = 8
    total = len(data)
    seen_import = False
    seen_export = False
    seen_code = False
    code_count = 0
    imports: list[str] = []
    exports: list[tuple[str, int]] = []

    while pos < total:
        sec_id = data[pos]
        pos += 1
        if sec_id > 13:
            raise WasmFormatError(f"invalid section id {sec_id} at offset {pos - 1}")
        sec_size, pos = read_uleb128(data, pos, total)
        sec_end = pos + sec_size
        if sec_end > total:
            raise WasmFormatError(
                f"section {sec_id} extends past EOF ({sec_end} > {total})"
            )
        if sec_id == 2:
            if seen_import:
                raise WasmFormatError("duplicate Import section (id 2)")
            seen_import = True
            imports = parse_imports(data, pos, sec_end)
        elif sec_id == 7:
            if seen_export:
                raise WasmFormatError("duplicate Export section (id 7)")
            seen_export = True
            exports = parse_exports(data, pos, sec_end)
        elif sec_id == 10:
            if seen_code:
                raise WasmFormatError("duplicate Code section (id 10)")
            seen_code = True
            code_count = parse_code_section(data, pos, sec_end)
        pos = sec_end

    if pos != total:
        raise WasmFormatError(f"trailing bytes after final section ({total - pos})")

    return imports, exports, code_count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify a WASM module has zero imports and report raw/gzip sizes."
    )
    parser.add_argument("wasm", type=pathlib.Path, help="Path to .wasm file")
    parser.add_argument(
        "--require-export",
        action="append",
        default=[],
        help="Require an export symbol name (may be repeated)",
    )
    args = parser.parse_args()

    if not args.wasm.is_file():
        print(f"error: WASM file not found: {args.wasm}", file=sys.stderr)
        return 1

    data = args.wasm.read_bytes()
    try:
        imports, exports, code_count = inspect_wasm(data)
    except WasmFormatError as exc:
        print(f"error: invalid WASM {args.wasm}: {exc}", file=sys.stderr)
        return 1

    gz_size = len(gzip.compress(data, compresslevel=9, mtime=0))
    print(
        f"wasm: {args.wasm} raw={len(data)} bytes gzip9={gz_size} bytes "
        f"imports={len(imports)} exports={len(exports)} functions={code_count}"
    )

    if code_count == 0:
        print("error: WASM module has no function bodies in Code section (id 10)", file=sys.stderr)
        return 1

    if imports:
        print(
            f"error: expected 0 WASM imports, found {len(imports)}: "
            + ", ".join(imports),
            file=sys.stderr,
        )
        return 1

    func_exports = {name for name, kind in exports if kind == 0x00}
    missing = [name for name in args.require_export if name not in func_exports]
    if missing:
        print(
            "error: missing required WASM function export(s): " + ", ".join(missing),
            file=sys.stderr,
        )
        return 1

    print("ok: zero imports verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
