#!/usr/bin/env python3
"""Differential byte-exact oracle: blood-ktx vs compiled C++ basis_universal."""
import argparse
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile

KTX2_MAGIC = b"\xABKTX 20\xBB\r\n\x1A\n"

SUITE_NAMES = {
    0: "ktx2_none",
    1: "ktx2_etc1s_basislz",
    2: "ktx2_uastc_zstd",
}


def build_uastc_none_ktx2(w: int, h: int, raw_blocks: bytes, dfd: bytes, layers: int = 0, faces: int = 1) -> bytes:
    """Wrap raw 4x4 UASTC blocks into a 16-byte-aligned KTX2 (supercompression=0)."""
    dfd_mut = bytearray(dfd)
    dfd_mut[20] = 16  # bytesPlane0 = 16 for uncompressed UASTC
    dfd_off = 80 + 24
    data_off = (dfd_off + len(dfd_mut) + 15) & ~15
    pad = data_off - (dfd_off + len(dfd_mut))
    hdr = bytearray(KTX2_MAGIC)
    hdr += struct.pack(
        "<9I4I2Q",
        0, 1, w, h, 0, layers, faces, 1, 0,
        dfd_off, len(dfd_mut), 0, 0,
        0, 0,
    )
    lvl = struct.pack("<3Q", data_off, len(raw_blocks), len(raw_blocks))
    return bytes(hdr) + lvl + bytes(dfd_mut) + (b"\x00" * pad) + raw_blocks


def make_synthetic_uastc_none_cases(out_dir: pathlib.Path) -> list[tuple[pathlib.Path, str]]:
    """Build synthetic NONE UASTC fixtures (mode 8 solid + mode 18 interpolated + edges)."""
    def solid_block(r: int, g: int, b: int, a: int) -> bytes:
        bits = 0x17 | (r << 5) | (g << 13) | (b << 21) | (a << 29)
        return struct.pack("<2Q", bits, 0)

    def mode18_block(seed: int) -> bytes:
        acc = 0
        nb = 0
        def put(val: int, n: int) -> None:
            nonlocal acc, nb
            acc |= (val & ((1 << n) - 1)) << nb
            nb += n
        put(0x09, 4)
        put(0, 15)
        for k in (3, 25, 7, 19, 1, 27):
            put((seed * 5 + k) & 31, 5)
        put(seed & 15, 4)
        for p in range(1, 16):
            put((seed + p * 3) & 31, 5)
        assert nb == 128
        return acc.to_bytes(16, "little")

    dfd = bytearray(44)
    struct.pack_into("<IIHH", dfd, 0, 44, 0, 2, 40)
    dfd[12] = 166  # UASTC
    dfd[13] = 1    # colorPrimaries
    dfd[14] = 2    # sRGB
    dfd[16] = 3    # blockDim 4x4x1x1
    dfd[17] = 3
    dfd[20] = 16   # bytesPlane0
    # Sample 0: 128-bit RGBA at bitOffset 0, bitLength 127
    struct.pack_into("<HBB", dfd, 28, 0, 127, 0)

    cases: list[tuple[pathlib.Path, str]] = []
    for name, w, h in (("synth_5x3_none.ktx2", 5, 3), ("synth_13x9_none.ktx2", 13, 9), ("synth_16x16_none.ktx2", 16, 16)):
        bw = (w + 3) // 4
        bh = (h + 3) // 4
        buf = bytearray()
        for idx in range(bw * bh):
            if idx % 3 == 0:
                buf += solid_block((idx * 37) & 255, (idx * 73) & 255, (idx * 19) & 255, 255)
            else:
                buf += mode18_block(idx + 3)
        p = out_dir / name
        p.write_bytes(build_uastc_none_ktx2(w, h, bytes(buf), bytes(dfd)))
        cases.append((p, f"synthetic/{name}"))
    return cases


def unwrap_uastc_zstd_to_none(
    src_path: pathlib.Path,
    level: int,
    zstd_bin: str,
    out_path: pathlib.Path,
) -> bool:
    """Decompress one UASTC-Zstd mip level into a standalone supercompression=0 KTX2 file."""
    data = src_path.read_bytes()
    if len(data) < 80 or data[:12] != KTX2_MAGIC:
        return False
    _vk, _ts, pw, ph, _pd, _la, _fa, lv, sc = struct.unpack_from("<9I", data, 12)
    if sc != 2 or level >= max(1, lv):
        return False
    dfd_off, dfd_len = struct.unpack_from("<II", data, 48)
    if dfd_len != 44 or dfd_off + dfd_len > len(data):
        return False
    dfd = data[dfd_off : dfd_off + dfd_len]
    if dfd[12] != 166:
        return False
    idx_off = 80 + level * 24
    if idx_off + 24 > len(data):
        return False
    bo, bl, ul = struct.unpack_from("<3Q", data, idx_off)
    if bo + bl > len(data):
        return False
    proc = subprocess.run(
        [zstd_bin, "-d", "-c", "-q"],
        input=data[bo : bo + bl],
        capture_output=True,
    )
    if proc.returncode != 0 or len(proc.stdout) != ul:
        return False
    w = max(1, pw >> level)
    h = max(1, ph >> level)
    out_path.write_bytes(build_uastc_none_ktx2(w, h, proc.stdout, dfd, layers=_la, faces=_fa))
    return True


def byte_diff_stats(expected: bytes, actual: bytes) -> tuple[int, int]:
    if len(expected) != len(actual):
        return -1, -1
    diff_bytes = 0
    max_delta = 0
    for a, b in zip(expected, actual):
        if a != b:
            diff_bytes += 1
            delta = abs(a - b)
            if delta > max_delta:
                max_delta = delta
    return diff_bytes, max_delta


def write_summary(path: pathlib.Path, result: dict) -> None:
    lines = [
        "### KTX2 Differential Oracle Results",
        "",
        "| Suite | Files | Passed | Failed | False Accepts | Status |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for suite in result["suites"]:
        lines.append(
            f"| `{suite['name']}` | {suite['files']} | {suite['passed']}/{suite['total']} "
            f"| {suite['failed']} | {suite['false_accepts']} | {suite['status'].upper()} |"
        )
    totals = result["totals"]
    lines.extend(
        [
            "",
            f"**Total:** {totals['passed']}/{totals['total']} exact byte-for-byte "
            f"across {result['files']} files "
            f"({totals['failed']} failed, {totals['false_accepts']} false accepts, "
            f"{result['unsupported_files']} unsupported).",
        ]
    )
    if result["failures"]:
        lines.extend(["", "Failures:"])
        for failure in result["failures"]:
            lines.append(f"- `{failure}`")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare blood-ktx RGBA8 output byte-for-byte against basis_universal."
    )
    parser.add_argument(
        "--samples-dir",
        default=os.environ.get("KTX_SAMPLES_DIR"),
        help="Directory containing .ktx2 sample files (recursive)",
    )
    parser.add_argument(
        "--cpp-cli",
        default=os.environ.get("KTX_CPP_CLI"),
        help="Path to compiled C++ ktx_oracle binary",
    )
    parser.add_argument(
        "--blood-cli",
        default=os.environ.get("KTX_BLOOD_CLI"),
        help="Path to compiled Blood ktx_oracle_cli binary",
    )
    parser.add_argument("--report", type=pathlib.Path, help="Optional JSON output path")
    parser.add_argument(
        "--summary", type=pathlib.Path, help="Optional Markdown summary output path"
    )
    parser.add_argument(
        "--expected-files",
        type=int,
        help="Optional exact expected count of supported .ktx2 files",
    )
    parser.add_argument(
        "--expected-levels",
        type=int,
        help="Optional exact expected count of mip levels checked",
    )
    parser.add_argument(
        "--expected-suite",
        action="append",
        default=[],
        metavar="NAME=FILES:LEVELS",
        help="Optional exact expected suite file and level counts (may be repeated)",
    )
    parser.add_argument(
        "--verify-none",
        action="store_true",
        help="Also verify supercompressionScheme=0 (NONE) differential vectors (unwrapped real UASTC via zstd CLI + synthetic edge fixtures)",
    )
    args = parser.parse_args()

    expected_suites: dict[str, tuple[int, int]] = {}
    for spec in args.expected_suite:
        try:
            name, counts = spec.split("=", 1)
            f_str, l_str = counts.split(":", 1)
            expected_suites[name] = (int(f_str), int(l_str))
        except ValueError:
            parser.error(f"invalid --expected-suite value {spec!r}; expected NAME=FILES:LEVELS")

    if not args.samples_dir or not args.cpp_cli or not args.blood_cli:
        parser.error("--samples-dir, --cpp-cli, and --blood-cli (or env equivalents) are required")

    samples_dir = pathlib.Path(args.samples_dir)
    if not samples_dir.is_dir():
        print(f"error: samples directory not found: {samples_dir}", file=sys.stderr)
        return 1

    cpp_cli = pathlib.Path(args.cpp_cli)
    blood_cli = pathlib.Path(args.blood_cli)
    if not cpp_cli.is_file() or not os.access(cpp_cli, os.X_OK):
        print(f"error: C++ oracle binary not executable: {cpp_cli}", file=sys.stderr)
        return 1
    if not blood_cli.is_file() or not os.access(blood_cli, os.X_OK):
        print(f"error: Blood oracle binary not executable: {blood_cli}", file=sys.stderr)
        return 1

    files: list[tuple[pathlib.Path, int, int, int, int]] = []
    unsupported: list[str] = []
    for path in sorted(samples_dir.rglob("*.ktx2")):
        if not path.is_file():
            continue
        with path.open("rb") as f:
            header = f.read(80)
        if len(header) < 80:
            unsupported.append(f"{path.relative_to(samples_dir)}: truncated header ({len(header)} bytes)")
            continue
        _vk, _ts, pw, ph, _pd, _la, _fa, lv, sc = struct.unpack_from("<9I", header, 12)
        if sc in SUITE_NAMES:
            files.append((path, pw, ph, lv, sc))
        else:
            unsupported.append(f"{path.relative_to(samples_dir)}: supercompressionScheme={sc}")

    counts_by_sc = {sc: sum(1 for item in files if item[4] == sc) for sc in SUITE_NAMES}
    print(
        f"Found {len(files)} .ktx2 files "
        f"(UASTC-Zstd={counts_by_sc[2]}, ETC1S-BasisLZ={counts_by_sc[1]}, "
        f"NONE={counts_by_sc[0]}, unsupported={len(unsupported)})"
    )

    stats = {
        sc: {"passed": 0, "failed": 0, "total": 0, "false_accepts": 0}
        for sc in SUITE_NAMES
    }
    failures: list[str] = []
    for item in unsupported:
        failures.append(f"UNSUPPORTED {item}")

    with tempfile.TemporaryDirectory() as tmp:
        def compare_pair(sc: int, ktx_path: pathlib.Path, lvl: int, label: str, bucket: dict) -> None:
            c_out = os.path.join(tmp, "c.bin")
            b_out = os.path.join(tmp, "b.bin")
            pathlib.Path(c_out).unlink(missing_ok=True)
            pathlib.Path(b_out).unlink(missing_ok=True)
            rc_c = subprocess.run(
                [str(cpp_cli), str(ktx_path), c_out, str(lvl)],
                capture_output=True,
                text=True,
            )
            rc_b = subprocess.run(
                [str(blood_cli), str(ktx_path), b_out, str(lvl)],
                capture_output=True,
                text=True,
            )
            bucket["total"] += 1

            if rc_c.returncode != 0 or rc_b.returncode != 0:
                bucket["failed"] += 1
                if rc_c.returncode != 0 and rc_b.returncode == 0:
                    bucket["false_accepts"] += 1
                msg = (
                    f"FAIL [sc={sc}] {label} L{lvl}: "
                    f"cpp={rc_c.returncode} (out={rc_c.stdout.strip()} err={rc_c.stderr.strip()}) "
                    f"blood={rc_b.returncode} (out={rc_b.stdout.strip()} err={rc_b.stderr.strip()})"
                )
                failures.append(msg)
                print(f"  {msg}")
                return

            if not pathlib.Path(c_out).is_file() or not pathlib.Path(b_out).is_file():
                bucket["failed"] += 1
                msg = f"FAIL [sc={sc}] {label} L{lvl}: missing output file"
                failures.append(msg)
                print(f"  {msg}")
                return

            cb = pathlib.Path(c_out).read_bytes()
            bb = pathlib.Path(b_out).read_bytes()
            if len(cb) < 12 or len(bb) < 8:
                bucket["failed"] += 1
                msg = f"FAIL [sc={sc}] {label} L{lvl}: truncated output (cpp={len(cb)}B blood={len(bb)}B)"
                failures.append(msg)
                print(f"  {msg}")
                return

            cw, ch, _fmt = struct.unpack_from("<III", cb, 0)
            bw, bh = struct.unpack_from("<II", bb, 0)
            cp = cb[12:]
            bp = bb[8:]
            expected_len = cw * ch * 4
            if (
                expected_len > 0
                and (cw, ch) == (bw, bh)
                and len(cp) == expected_len
                and len(bp) == expected_len
                and cp == bp
            ):
                bucket["passed"] += 1
            else:
                bucket["failed"] += 1
                n_diff, max_d = byte_diff_stats(cp, bp)
                msg = (
                    f"DIFF [sc={sc}] {label} L{lvl} ({cw}x{ch} vs {bw}x{bh}): "
                    f"bytes={len(cp)}/{expected_len} vs {len(bp)}, "
                    f"diff_bytes={n_diff}, max_delta={max_d}"
                )
                failures.append(msg)
                print(f"  {msg}")

        for path, _pw, _ph, lv, sc in files:
            check_levels = [0]
            if lv > 1:
                check_levels.append(lv - 1)
            if lv > 3:
                check_levels.append(lv // 2)
            rel = str(path.relative_to(samples_dir))
            for lvl in check_levels:
                compare_pair(sc, path, lvl, rel, stats[sc])

        real_sc0_levels = stats[0]["total"]
        none_extra_files = 0
        missing_zstd = False
        if args.verify_none:
            none_dir = pathlib.Path(tmp) / "none_ktx2"
            none_dir.mkdir(parents=True, exist_ok=True)
            zstd_bin = shutil.which("zstd")
            if not zstd_bin:
                missing_zstd = True
                failures.append("MISSING_TOOL: --verify-none requires zstd CLI to unwrap real Khronos UASTC levels")
            else:
                none_cases: list[tuple[pathlib.Path, str]] = make_synthetic_uastc_none_cases(none_dir)
                idx = 0
                for path, _pw, _ph, lv, sc in files:
                    if sc != 2:
                        continue
                    check_levels = [0]
                    if lv > 1:
                        check_levels.append(lv - 1)
                    if lv > 3:
                        check_levels.append(lv // 2)
                    rel = str(path.relative_to(samples_dir))
                    for lvl in check_levels:
                        out_p = none_dir / f"unwrap_{idx}.ktx2"
                        idx += 1
                        if unwrap_uastc_zstd_to_none(path, lvl, zstd_bin, out_p):
                            none_cases.append((out_p, f"{rel}@L{lvl}"))
                        else:
                            stats[0]["total"] += 1
                            stats[0]["failed"] += 1
                            failures.append(f"FAIL [sc=0] unwrap failed for {rel} L{lvl}")
                none_extra_files = len(none_cases)
                for np, label in none_cases:
                    compare_pair(0, np, 0, label, stats[0])

    suites = []
    for sc in (2, 1, 0):
        n_files = counts_by_sc[sc] if sc != 0 else (counts_by_sc[0] + none_extra_files)
        if n_files == 0 and stats[sc]["total"] == 0:
            continue
        bucket = stats[sc]
        suites.append(
            {
                "name": SUITE_NAMES[sc],
                "files": n_files,
                "total": bucket["total"],
                "passed": bucket["passed"],
                "failed": bucket["failed"],
                "skipped": 0,
                "false_accepts": bucket["false_accepts"],
                "status": "pass" if bucket["failed"] == 0 and bucket["total"] > 0 else "fail",
            }
        )

    corpus_levels = stats[1]["total"] + stats[2]["total"] + real_sc0_levels
    total_levels = sum(s["total"] for s in stats.values())
    total_passed = sum(s["passed"] for s in stats.values())
    total_failed = sum(s["failed"] for s in stats.values())
    total_false_accepts = sum(s["false_accepts"] for s in stats.values())

    if len(files) == 0:
        failures.append("EMPTY: found 0 supported .ktx2 files")
    if total_levels == 0:
        failures.append("EMPTY: checked 0 mip levels")
    if args.verify_none and not missing_zstd and stats[0]["total"] == 0:
        failures.append("EMPTY: --verify-none checked 0 NONE cases")
    if args.expected_files is not None and len(files) != args.expected_files:
        failures.append(
            f"COUNT: expected {args.expected_files} supported .ktx2 files, found {len(files)}"
        )
    if args.expected_levels is not None and corpus_levels != args.expected_levels:
        failures.append(
            f"COUNT: expected {args.expected_levels} mip levels, checked {corpus_levels}"
        )
    suite_map = {s["name"]: s for s in suites}
    count_mismatch = False
    for name, (exp_files, exp_levels) in expected_suites.items():
        actual = suite_map.get(name)
        act_files = actual["files"] if actual else 0
        act_levels = actual["total"] if actual else 0
        if act_files != exp_files or act_levels != exp_levels:
            count_mismatch = True
            failures.append(
                f"COUNT: suite {name} expected {exp_files} files / {exp_levels} levels, "
                f"found {act_files} files / {act_levels} levels"
            )

    overall_ok = (
        len(files) > 0
        and total_levels > 0
        and not missing_zstd
        and (not args.verify_none or stats[0]["total"] > 0)
        and total_failed == 0
        and total_false_accepts == 0
        and len(unsupported) == 0
        and (args.expected_files is None or len(files) == args.expected_files)
        and (args.expected_levels is None or corpus_levels == args.expected_levels)
        and not count_mismatch
    )

    result = {
        "files": len(files),
        "unsupported_files": len(unsupported),
        "suites": suites,
        "totals": {
            "total": total_levels,
            "passed": total_passed,
            "failed": total_failed,
            "skipped": 0,
            "false_accepts": total_false_accepts,
        },
        "failures": failures,
        "overall_status": "pass" if overall_ok else "fail",
    }

    print(
        f"Result: {total_passed}/{total_levels} exact byte-for-byte "
        f"(NONE={stats[0]['passed']}/{stats[0]['total']}, "
        f"ETC1S={stats[1]['passed']}/{stats[1]['total']}, "
        f"UASTC={stats[2]['passed']}/{stats[2]['total']}), "
        f"{total_failed} fails, {total_false_accepts} false_accepts, "
        f"{len(unsupported)} unsupported across {len(files)} files"
    )

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.summary:
        write_summary(args.summary, result)

    if not overall_ok:
        for failure in failures:
            if failure.startswith(("EMPTY:", "COUNT:", "UNSUPPORTED ", "MISSING_TOOL:")):
                print(f"error: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
