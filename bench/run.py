#!/usr/bin/env python3
"""Warm in-process benchmark suite (schema: blood-bench-v1).

Compares blood-ktx (1T sequential and PoolTasks N-T parallel) and Node.js/V8
WASM against C++ BinomialLLC/basis_universal (-O3) across all Khronos .ktx2
corpus files/levels, verifying byte-exact RGBA8 SHA-256 parity and reporting
MB/s, peak RSS (KiB), and WASM raw/gzip-9 sizes + import count.
"""
import argparse
import gzip
import json
import os
import pathlib
import platform
import shutil
import struct
import subprocess
import sys
import tempfile

BENCH_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "conformance"))

import check_wasm_imports  # noqa: E402
import run as conf_run  # noqa: E402

SUITE_MAP = {
    0: "ktx2_none",
    1: "ktx2_etc1s_basislz",
    2: "ktx2_uastc_zstd",
}


def run_with_rusage(
    cmd: list[str], cwd: pathlib.Path | None = None, env: dict[str, str] | None = None
) -> tuple[str, int]:
    """Run subprocess and return (stdout, peak_rss_kb via wait4 ru_maxrss)."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stderr is not None
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    # Read raw bytes until EOF before wait4 so UTF-8 codepoints spanning reads stay intact.
    import selectors

    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, out_chunks)
    sel.register(proc.stderr, selectors.EVENT_READ, err_chunks)
    try:
        while sel.get_map():
            for key, _ in sel.select():
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                else:
                    key.data.append(chunk)
    finally:
        sel.close()
        proc.stdout.close()
        proc.stderr.close()
    _, status, rusage = os.wait4(proc.pid, 0)
    rc = os.waitstatus_to_exitcode(status)
    proc.returncode = rc
    stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
    if rc != 0:
        raise RuntimeError(
            f"command failed ({rc}): {' '.join(cmd)}\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )
    # Linux reports ru_maxrss in KiB; macOS reports bytes.
    rss_kb = int(rusage.ru_maxrss // 1024) if sys.platform == "darwin" else int(rusage.ru_maxrss)
    return stdout, rss_kb


def parse_bench_output(text: str, ns_mode: bool = False) -> tuple[dict, dict[str, str]]:
    summary: dict | None = None
    hashes: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if not parts:
            continue
        if parts[0] in ("SUMMARY", "SUMMARY_NS") and len(parts) == 7:
            scale = 1e-6 if ns_mode else 1.0
            t_ms = float(parts[1]) * scale
            t_bytes = int(parts[2])
            u_ms = float(parts[3]) * scale
            u_bytes = int(parts[4])
            e_ms = float(parts[5]) * scale
            e_bytes = int(parts[6])
            summary = {
                "total_ms": round(t_ms, 4),
                "total_bytes": t_bytes,
                "total_mb_per_s": round((t_bytes / (1024 * 1024)) / (t_ms / 1000.0), 2) if t_ms > 0 else 0.0,
                "suites": {
                    "ktx2_uastc_zstd": {
                        "median_ms": round(u_ms, 4),
                        "bytes": u_bytes,
                        "mb_per_s": round((u_bytes / (1024 * 1024)) / (u_ms / 1000.0), 2) if u_ms > 0 else 0.0,
                    },
                    "ktx2_etc1s_basislz": {
                        "median_ms": round(e_ms, 4),
                        "bytes": e_bytes,
                        "mb_per_s": round((e_bytes / (1024 * 1024)) / (e_ms / 1000.0), 2) if e_ms > 0 else 0.0,
                    },
                },
            }
        elif parts[0] == "HASH" and len(parts) == 3:
            hashes[parts[1]] = parts[2]
    if summary is None:
        raise RuntimeError(f"missing SUMMARY line in benchmark output:\n{text[:500]}")
    return summary, hashes


KTX2_MAGIC = b"\xABKTX 20\xBB\r\n\x1A\n"


def build_manifest(samples_dir: pathlib.Path, out_path: pathlib.Path) -> tuple[int, int]:
    entries: list[str] = []
    n_files = 0
    for path in sorted(samples_dir.rglob("*.ktx2")):
        if not path.is_file():
            continue
        with path.open("rb") as f:
            hdr = f.read(80)
        if len(hdr) < 80 or hdr[:12] != KTX2_MAGIC:
            continue
        _vk, _ts, _pw, _ph, _pd, _la, _fa, lv, sc = struct.unpack_from("<9I", hdr, 12)
        if sc not in (1, 2):
            continue
        n_files += 1
        rel = str(path.relative_to(samples_dir))
        levels = [0]
        if lv > 1:
            levels.append(lv - 1)
        if lv > 3:
            levels.append(lv // 2)
        suite = SUITE_MAP[sc]
        for lvl in levels:
            entries.append(f"{rel}#L{lvl}\t{suite}\t{path}\t{lvl}")
    out_path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return n_files, len(entries)


def verify_hashes(label: str, ref: dict[str, str], got: dict[str, str]) -> None:
    if set(ref.keys()) != set(got.keys()):
        missing = sorted(set(ref.keys()) - set(got.keys()))[:5]
        extra = sorted(set(got.keys()) - set(ref.keys()))[:5]
        raise RuntimeError(f"{label}: hash key mismatch missing={missing} extra={extra}")
    mismatches = [k for k in sorted(ref.keys()) if ref[k] != got[k]]
    if mismatches:
        first = mismatches[0]
        raise RuntimeError(
            f"{label}: SHA-256 mismatch on {len(mismatches)}/{len(ref)} levels "
            f"(first={first}: ref={ref[first]} got={got[first]})"
        )


def compile_cpp_bench(basis_dir: pathlib.Path, work_dir: pathlib.Path) -> tuple[pathlib.Path, str]:
    cc = conf_run.find_tool("CC", ["gcc", "clang", "cc"])
    cxx = conf_run.find_tool("CXX", ["g++", "clang++", "c++"])
    arch_flags = ["-march=x86-64-v3"] if platform.machine().lower() in ("x86_64", "amd64") else []
    zstd_obj = work_dir / "zstddeclib.o"
    out_bin = work_dir / "cpp_bench"
    c_flags = ["-O3", *arch_flags]
    cxx_flags = ["-O3", "-std=c++17", *arch_flags]
    conf_run.run_cmd([cc, *c_flags, "-c", str(basis_dir / "zstd" / "zstddeclib.c"), "-o", str(zstd_obj)])
    conf_run.run_cmd(
        [
            cxx,
            *cxx_flags,
            f"-I{basis_dir}",
            "-DBASISD_SUPPORT_KTX2=1",
            "-DBASISD_SUPPORT_KTX2_ZSTD=1",
            "-pthread",
            str(BENCH_DIR / "cpp_bench.cpp"),
            str(basis_dir / "transcoder" / "basisu_transcoder.cpp"),
            str(zstd_obj),
            "-o",
            str(out_bin),
        ]
    )
    return out_bin, f"{cxx} {' '.join(cxx_flags)}"


def prepare_blood_ws(work_dir: pathlib.Path, extra_members: list[tuple[str, pathlib.Path]]) -> pathlib.Path:
    ws_dir = work_dir / "blood_ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    member_names = ["ktx", *[name for name, _ in extra_members]]
    members_toml = ", ".join(f'"{m}"' for m in member_names)
    (ws_dir / "workspace.blood").write_text(f"Workspace {{\n    members: [{members_toml}]\n}}\n", encoding="utf-8")
    conf_run.copy_ktx_sources(REPO_ROOT, ws_dir / "ktx")
    lock_src = REPO_ROOT / "package.lock"
    if lock_src.is_file():
        shutil.copy2(lock_src, ws_dir / "package.lock")
    for name, src in extra_members:
        shutil.copytree(src, ws_dir / name)
    conf_run.run_cmd(["blood", "pkg", "fetch"], cwd=ws_dir)
    return ws_dir


def write_summary(path: pathlib.Path, report: dict) -> None:
    r = report["results"]
    c = r["cpp_basis_universal_o3"]
    b1 = r["blood_ktx_1t"]
    bn = r["blood_ktx_par"]
    ws = report["wasm_smoke"]
    wn = r.get("wasm_node_v8")
    lines = [
        "## blood-ktx Warm Benchmark Report (`blood-bench-v1`)",
        "",
        f"- **Corpus:** {report['corpus']['files']} `.ktx2` files / {report['corpus']['levels']} mip levels",
        f"- **SHA-256 parity:** {report['parity']['matched']}/{report['parity']['total']} exact",
        f"- **Threads (`PoolTasks`):** `{report['environment']['par_threads']}` | **CPUs:** `{report['environment']['cpus']}`",
        "",
        "| Target | Total (ms) | Total (MB/s) | UASTC-Zstd (MB/s) | ETC1S-BasisLZ (MB/s) | Peak RSS (KiB) |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        f"| C++ `basis_universal` (`-O3`) | {c['total_ms']:.2f} | {c['total_mb_per_s']:.1f} | {c['suites']['ktx2_uastc_zstd']['mb_per_s']:.1f} | {c['suites']['ktx2_etc1s_basislz']['mb_per_s']:.1f} | {c['peak_rss_kb']} |",
        f"| Blood `ktx` 1T (`decode_level`) | {b1['total_ms']:.2f} | {b1['total_mb_per_s']:.1f} | {b1['suites']['ktx2_uastc_zstd']['mb_per_s']:.1f} | {b1['suites']['ktx2_etc1s_basislz']['mb_per_s']:.1f} | {b1['peak_rss_kb']} |",
        f"| Blood `ktx` {report['environment']['par_threads']}T (`PoolTasks`) | {bn['total_ms']:.2f} | {bn['total_mb_per_s']:.1f} | {bn['suites']['ktx2_uastc_zstd']['mb_per_s']:.1f} | {bn['suites']['ktx2_etc1s_basislz']['mb_per_s']:.1f} | {bn['peak_rss_kb']} |",
    ]
    if wn:
        lines.append(
            f"| Node.js/V8 WASM (`--opt 3`, 0 imports) | {wn['total_ms']:.2f} | {wn['total_mb_per_s']:.1f} | {wn['suites']['ktx2_uastc_zstd']['mb_per_s']:.1f} | {wn['suites']['ktx2_etc1s_basislz']['mb_per_s']:.1f} | {wn['peak_rss_kb']} |"
        )
    lines.append("")
    if ws:
        lines.append(
            f"- **WASM smoke (`--opt z`):** `{ws['raw_bytes']}` B raw, `{ws['gzip9_bytes']}` B gzip `-9`, `{ws['imports']}` imports."
        )
    else:
        lines.append("- **WASM smoke (`--opt z`):** skipped.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run warm blood-bench-v1 suite for blood-ktx.")
    parser.add_argument("--fetch", action="store_true", help="Fetch pinned upstreams")
    parser.add_argument(
        "--cache-dir",
        type=pathlib.Path,
        default=REPO_ROOT / "conformance" / ".cache" / "upstreams",
    )
    parser.add_argument("--basis-dir", type=pathlib.Path)
    parser.add_argument("--samples-dir", type=pathlib.Path)
    parser.add_argument("--threads", type=int, default=max(2, os.cpu_count() or 4))
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--iters", type=int, default=3)
    parser.add_argument("--wasm-iters", type=int, default=2)
    parser.add_argument("--skip-wasm", action="store_true")
    parser.add_argument(
        "--report",
        "--out",
        dest="report",
        type=pathlib.Path,
        default=pathlib.Path("benchmark-report.json"),
    )
    parser.add_argument("--summary", type=pathlib.Path)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be >= 1")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    if args.iters < 1:
        parser.error("--iters must be >= 1")
    if args.wasm_iters < 1:
        parser.error("--wasm-iters must be >= 1")

    pinned = json.loads((REPO_ROOT / "conformance" / "pinned-commits.json").read_text(encoding="utf-8"))
    if args.basis_dir:
        basis_dir = args.basis_dir.resolve()
    elif args.fetch:
        basis_dir = conf_run.fetch_sparse_repo("basis_universal", pinned["basis_universal"], args.cache_dir.resolve())
    else:
        parser.error("provide --basis-dir or --fetch")

    if args.samples_dir:
        samples_base = args.samples_dir.resolve()
    elif args.fetch:
        samples_base = conf_run.fetch_sparse_repo("glTF-Sample-Assets", pinned["glTF-Sample-Assets"], args.cache_dir.resolve())
    else:
        parser.error("provide --samples-dir or --fetch")
    samples_dir = samples_base / "Models" if (samples_base / "Models").is_dir() else samples_base

    with tempfile.TemporaryDirectory(prefix="blood-ktx-bench-") as tmp_str:
        work_dir = pathlib.Path(tmp_str)
        manifest = work_dir / "manifest.tsv"
        n_files, n_levels = build_manifest(samples_dir, manifest)
        if n_files == 0 or n_levels == 0:
            raise RuntimeError(f"found 0 supported .ktx2 files under {samples_dir}")

        print(f"Benchmarking {n_files} files / {n_levels} levels (warmup={args.warmup}, iters={args.iters}, par_threads={args.threads})...")
        cpp_bin, cpp_cmd = compile_cpp_bench(basis_dir, work_dir)
        cpp_out, cpp_rss = run_with_rusage([str(cpp_bin), str(manifest), str(args.warmup), str(args.iters)])
        cpp_sum, ref_hashes = parse_bench_output(cpp_out, ns_mode=False)
        if len(ref_hashes) != n_levels:
            raise RuntimeError(f"cpp_bench returned {len(ref_hashes)} hashes, expected {n_levels}")
        cpp_sum["peak_rss_kb"] = cpp_rss

        ws_dir = prepare_blood_ws(
            work_dir,
            [
                ("cli", BENCH_DIR / "blood_ws" / "cli"),
                ("wasm_smoke", REPO_ROOT / "conformance" / "wasm_smoke"),
                ("wasm_bench", BENCH_DIR / "wasm_probe"),
            ],
        )
        blood_bin = work_dir / "ktx_bench_cli"
        conf_run.run_cmd(
            ["blood", "build", "ktx_bench_cli.main", "--release", "-o", str(blood_bin)],
            cwd=ws_dir,
        )

        env_1t = os.environ.copy()
        env_1t["BLOOD_THREADS"] = "1"
        b1_out, b1_rss = run_with_rusage([str(blood_bin), "seq", str(manifest), str(args.warmup), str(args.iters)], env=env_1t)
        b1_sum, b1_hashes = parse_bench_output(b1_out, ns_mode=True)
        b1_sum["peak_rss_kb"] = b1_rss
        verify_hashes("blood_ktx_1t", ref_hashes, b1_hashes)

        env_par = os.environ.copy()
        env_par["BLOOD_THREADS"] = str(args.threads)
        bp_out, bp_rss = run_with_rusage([str(blood_bin), "par", str(manifest), str(args.warmup), str(args.iters)], env=env_par)
        bp_sum, bp_hashes = parse_bench_output(bp_out, ns_mode=True)
        bp_sum["peak_rss_kb"] = bp_rss
        verify_hashes("blood_ktx_par", ref_hashes, bp_hashes)

        wasm_smoke_info: dict = {}
        wasm_node_info: dict | None = None
        if not args.skip_wasm:
            smoke_wasm = work_dir / "ktx_smoke.wasm"
            conf_run.run_cmd(
                [
                    "blood", "build", "wasm_smoke",
                    "--target", "wasm32-unknown-unknown", "--emit", "cdylib",
                    "--release", "--opt", "z", "-o", str(smoke_wasm),
                ],
                cwd=ws_dir,
            )
            smoke_bytes = smoke_wasm.read_bytes()
            imports, exports, code_count = check_wasm_imports.inspect_wasm(smoke_bytes)
            if imports or code_count == 0 or "ktx_smoke_probe" not in {n for n, k in exports if k == 0}:
                raise RuntimeError(f"wasm_smoke invalid: imports={imports} code={code_count}")
            wasm_smoke_info = {
                "raw_bytes": len(smoke_bytes),
                "gzip9_bytes": len(gzip.compress(smoke_bytes, compresslevel=9, mtime=0)),
                "imports": len(imports),
                "functions": code_count,
            }

            bench_wasm = work_dir / "ktx_bench.wasm"
            conf_run.run_cmd(
                [
                    "blood", "build", "wasm_bench",
                    "--target", "wasm32-unknown-unknown", "--emit", "cdylib",
                    "--release", "--opt", "3", "-o", str(bench_wasm),
                ],
                cwd=ws_dir,
            )
            bw_bytes = bench_wasm.read_bytes()
            bw_imports, _, bw_code = check_wasm_imports.inspect_wasm(bw_bytes)
            if bw_imports or bw_code == 0:
                raise RuntimeError(f"wasm_bench invalid: imports={bw_imports} code={bw_code}")

            node_bin = shutil.which("node")
            if node_bin:
                node_ver = conf_run.run_cmd([node_bin, "--version"], capture=True).stdout.strip()
                wn_out, wn_rss = run_with_rusage(
                    [node_bin, str(BENCH_DIR / "wasm_node.mjs"), str(bench_wasm), str(manifest), str(args.warmup), str(args.wasm_iters)]
                )
                wn_sum, wn_hashes = parse_bench_output(wn_out, ns_mode=False)
                verify_hashes("wasm_node_v8", ref_hashes, wn_hashes)
                wn_sum["peak_rss_kb"] = wn_rss
                wn_sum["node_version"] = node_ver
                wn_sum["wasm_raw_bytes"] = len(bw_bytes)
                wn_sum["wasm_gzip9_bytes"] = len(gzip.compress(bw_bytes, compresslevel=9, mtime=0))
                wn_sum["imports"] = len(bw_imports)
                wasm_node_info = wn_sum

        report = {
            "schema": "blood-bench-v1",
            "repo": os.environ.get("GITHUB_REPOSITORY", "TON14/blood-ktx"),
            "commit": conf_run.git_head(REPO_ROOT),
            "blood_version": conf_run.blood_version(),
            "pinned_commits": pinned,
            "environment": {
                "os": platform.platform(),
                "arch": platform.machine(),
                "cpus": os.cpu_count() or 1,
                "par_threads": args.threads,
                "cpp_compiler": cpp_cmd,
                "warmup": args.warmup,
                "iters": args.iters,
                "wasm_iters": args.wasm_iters,
            },
            "corpus": {
                "files": n_files,
                "levels": n_levels,
                "total_rgba8_bytes": cpp_sum["total_bytes"],
            },
            "parity": {
                "algorithm": "sha256",
                "total": n_levels,
                "matched": n_levels,
                "failed": 0,
            },
            "wasm_smoke": wasm_smoke_info,
            "results": {
                "cpp_basis_universal_o3": cpp_sum,
                "blood_ktx_1t": b1_sum,
                "blood_ktx_par": bp_sum,
                **({"wasm_node_v8": wasm_node_info} if wasm_node_info else {}),
            },
        }

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.summary:
        write_summary(args.summary, report)

    print(
        f"blood-bench-v1 OK: {n_levels}/{n_levels} SHA-256 exact | "
        f"C++={cpp_sum['total_mb_per_s']:.1f} MB/s ({cpp_sum['peak_rss_kb']} KiB) | "
        f"Blood1T={b1_sum['total_mb_per_s']:.1f} MB/s ({b1_sum['peak_rss_kb']} KiB) | "
        f"Blood{args.threads}T={bp_sum['total_mb_per_s']:.1f} MB/s ({bp_sum['peak_rss_kb']} KiB)"
        + (f" | V8-WASM={wasm_node_info['total_mb_per_s']:.1f} MB/s" if wasm_node_info else "")
    )
    if wasm_smoke_info:
        print(
            f"wasm_smoke: raw={wasm_smoke_info['raw_bytes']} B gzip9={wasm_smoke_info['gzip9_bytes']} B imports={wasm_smoke_info['imports']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
