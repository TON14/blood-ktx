#!/usr/bin/env python3
"""Differential byte-exact oracle: blood-ktx vs compiled C++ basis_universal."""
import argparse
import json
import os
import pathlib
import struct
import subprocess
import sys
import tempfile

SUITE_NAMES = {
    0: "ktx2_none",
    1: "ktx2_etc1s_basislz",
    2: "ktx2_uastc_zstd",
}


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
        for path, _pw, _ph, lv, sc in files:
            check_levels = [0]
            if lv > 1:
                check_levels.append(lv - 1)
            if lv > 3:
                check_levels.append(lv // 2)
            rel = path.relative_to(samples_dir)
            for lvl in check_levels:
                c_out = os.path.join(tmp, "c.bin")
                b_out = os.path.join(tmp, "b.bin")
                pathlib.Path(c_out).unlink(missing_ok=True)
                pathlib.Path(b_out).unlink(missing_ok=True)
                rc_c = subprocess.run(
                    [str(cpp_cli), str(path), c_out, str(lvl)],
                    capture_output=True,
                    text=True,
                )
                rc_b = subprocess.run(
                    [str(blood_cli), str(path), b_out, str(lvl)],
                    capture_output=True,
                    text=True,
                )
                bucket = stats[sc]
                bucket["total"] += 1

                if rc_c.returncode != 0 or rc_b.returncode != 0:
                    bucket["failed"] += 1
                    if rc_c.returncode != 0 and rc_b.returncode == 0:
                        bucket["false_accepts"] += 1
                    msg = (
                        f"FAIL [sc={sc}] {rel} L{lvl}: "
                        f"cpp={rc_c.returncode} (out={rc_c.stdout.strip()} err={rc_c.stderr.strip()}) "
                        f"blood={rc_b.returncode} (out={rc_b.stdout.strip()} err={rc_b.stderr.strip()})"
                    )
                    failures.append(msg)
                    print(f"  {msg}")
                    continue

                if not pathlib.Path(c_out).is_file() or not pathlib.Path(b_out).is_file():
                    bucket["failed"] += 1
                    msg = f"FAIL [sc={sc}] {rel} L{lvl}: missing output file"
                    failures.append(msg)
                    print(f"  {msg}")
                    continue

                cb = pathlib.Path(c_out).read_bytes()
                bb = pathlib.Path(b_out).read_bytes()
                if len(cb) < 12 or len(bb) < 8:
                    bucket["failed"] += 1
                    msg = f"FAIL [sc={sc}] {rel} L{lvl}: truncated output (cpp={len(cb)}B blood={len(bb)}B)"
                    failures.append(msg)
                    print(f"  {msg}")
                    continue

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
                        f"DIFF [sc={sc}] {rel} L{lvl} ({cw}x{ch} vs {bw}x{bh}): "
                        f"bytes={len(cp)}/{expected_len} vs {len(bp)}, "
                        f"diff_bytes={n_diff}, max_delta={max_d}"
                    )
                    failures.append(msg)
                    print(f"  {msg}")

    suites = []
    for sc in (2, 1, 0):
        n_files = counts_by_sc[sc]
        if n_files == 0:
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

    total_levels = sum(s["total"] for s in stats.values())
    total_passed = sum(s["passed"] for s in stats.values())
    total_failed = sum(s["failed"] for s in stats.values())
    total_false_accepts = sum(s["false_accepts"] for s in stats.values())

    if len(files) == 0:
        failures.append("EMPTY: found 0 supported .ktx2 files")
    if total_levels == 0:
        failures.append("EMPTY: checked 0 mip levels")
    if args.expected_files is not None and len(files) != args.expected_files:
        failures.append(
            f"COUNT: expected {args.expected_files} supported .ktx2 files, found {len(files)}"
        )
    if args.expected_levels is not None and total_levels != args.expected_levels:
        failures.append(
            f"COUNT: expected {args.expected_levels} mip levels, checked {total_levels}"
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
        and total_failed == 0
        and total_false_accepts == 0
        and len(unsupported) == 0
        and (args.expected_files is None or len(files) == args.expected_files)
        and (args.expected_levels is None or total_levels == args.expected_levels)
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
            if failure.startswith(("EMPTY:", "COUNT:", "UNSUPPORTED ")):
                print(f"error: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
