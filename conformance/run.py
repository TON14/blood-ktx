#!/usr/bin/env python3
"""One-command orchestrator for the blood-ktx KTX2 differential oracle."""
import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

IGNORED_DIRS = {
    ".git",
    ".github",
    ".blood",
    ".blood-cache",
    "bench",
    "conformance",
    "target",
    "__pycache__",
}
IGNORED_FILES = {"conformance-report.json"}
IGNORED_SUFFIXES = {".wasm", ".o", ".so", ".dylib", ".a", ".pyc"}


def run_cmd(cmd: list[str], cwd: pathlib.Path | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=True,
        text=True,
        capture_output=capture,
    )


def find_tool(env_var: str, candidates: list[str]) -> str:
    env_val = os.environ.get(env_var)
    if env_val:
        return env_val
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError(f"required tool not found (checked ${env_var} and {candidates})")


def git_head(repo: pathlib.Path) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return "unknown"
    return res.stdout.strip()


def blood_version() -> str:
    res = run_cmd(["blood", "--version"], capture=True)
    return res.stdout.strip().splitlines()[0]


def fetch_sparse_repo(name: str, spec: dict, cache_dir: pathlib.Path) -> pathlib.Path:
    dest = cache_dir / name
    commit = spec["commit"]
    repo_url = spec["repo"]
    sparse_paths = spec["sparse_paths"]

    if (dest / ".git").is_dir():
        cur_head = git_head(dest)
        all_populated = all(
            (dest / rel).is_file()
            or ((dest / rel).is_dir() and any(p.is_file() for p in (dest / rel).rglob("*")))
            for rel in sparse_paths
        )
        if cur_head == commit and all_populated:
            print(f"Using cached {name} @ {commit[:12]}")
            return dest
        print(f"Cache mismatch or empty sparse path for {name} (head={cur_head[:12]}), refreshing...")
        shutil.rmtree(dest)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    print(f"Fetching {name} @ {commit[:12]} (sparse: {sparse_paths})")
    run_cmd(["git", "init", str(dest)])
    run_cmd(["git", "-C", str(dest), "remote", "add", "origin", repo_url])
    run_cmd(["git", "-C", str(dest), "sparse-checkout", "init", "--cone"])
    run_cmd(["git", "-C", str(dest), "sparse-checkout", "set", *sparse_paths])
    run_cmd(
        ["git", "-C", str(dest), "fetch", "--depth", "1", "--filter=blob:none", "origin", commit]
    )
    run_cmd(["git", "-C", str(dest), "checkout", "--detach", "FETCH_HEAD"])

    actual = git_head(dest)
    if actual != commit:
        raise RuntimeError(f"{name}: expected commit {commit}, got {actual}")
    return dest


def copy_ktx_sources(repo_root: pathlib.Path, dst: pathlib.Path) -> None:
    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            full = pathlib.Path(directory) / name
            if full.is_dir() and name in IGNORED_DIRS:
                ignored.add(name)
            elif name in IGNORED_FILES or name.endswith("_bench.blood") or full.suffix in IGNORED_SUFFIXES:
                ignored.add(name)
        return ignored

    shutil.copytree(repo_root, dst, ignore=ignore)
    pkg_manifest = dst / "package.blood"
    if pkg_manifest.is_file():
        # `toolchain` is root-only in Blood manifests; strip it when staging as a workspace member.
        text = pkg_manifest.read_text(encoding="utf-8")
        pkg_manifest.write_text(
            re.sub(r'(?m)^[ \t]*toolchain[ \t]*:[ \t]*"[^"]*"[ \t]*,?[ \t]*\r?\n?', "", text),
            encoding="utf-8",
        )


def compile_cpp_oracle(
    oracle_cpp: pathlib.Path, basis_dir: pathlib.Path, work_dir: pathlib.Path
) -> pathlib.Path:
    transcoder_cpp = basis_dir / "transcoder" / "basisu_transcoder.cpp"
    zstd_c = basis_dir / "zstd" / "zstddeclib.c"
    if not transcoder_cpp.is_file() or not zstd_c.is_file():
        raise RuntimeError(
            f"basis_universal missing transcoder/basisu_transcoder.cpp or zstd/zstddeclib.c in {basis_dir}"
        )

    cc = find_tool("CC", ["gcc", "clang", "cc"])
    cxx = find_tool("CXX", ["g++", "clang++", "c++"])
    zstd_obj = work_dir / "zstddeclib.o"
    out_bin = work_dir / "ktx_oracle"

    print(f"Compiling C++ oracle ({cc}, {cxx})...")
    run_cmd([cc, "-O2", "-c", str(zstd_c), "-o", str(zstd_obj)])
    run_cmd(
        [
            cxx,
            "-O2",
            "-std=c++17",
            f"-I{basis_dir}",
            "-DBASISD_SUPPORT_KTX2=1",
            "-DBASISD_SUPPORT_KTX2_ZSTD=1",
            "-pthread",
            str(oracle_cpp),
            str(transcoder_cpp),
            str(zstd_obj),
            "-o",
            str(out_bin),
        ]
    )
    return out_bin


def build_blood_oracle(
    repo_root: pathlib.Path, cli_dir: pathlib.Path, work_dir: pathlib.Path
) -> pathlib.Path:
    ws_dir = work_dir / "blood_ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "workspace.blood").write_text(
        'Workspace {\n    members: ["cli", "ktx"]\n}\n', encoding="utf-8"
    )
    shutil.copytree(cli_dir, ws_dir / "cli")
    copy_ktx_sources(repo_root, ws_dir / "ktx")
    lock_src = repo_root / "package.lock"
    if lock_src.is_file():
        shutil.copy2(lock_src, ws_dir / "package.lock")
    out_bin = work_dir / "ktx_oracle_cli"

    print("Fetching locked package dependencies in temp workspace...")
    run_cmd(["blood", "pkg", "fetch"], cwd=ws_dir)
    print("Building Blood oracle CLI against live repo sources...")
    run_cmd(
        ["blood", "build", "ktx_oracle_cli.main", "--release", "-o", str(out_bin)],
        cwd=ws_dir,
    )
    return out_bin


def write_markdown_summary(path: pathlib.Path, report: dict) -> None:
    lines = [
        f"## {report['repo']} Conformance Report",
        "",
        f"- **Commit:** `{report['commit']}`",
        f"- **Blood toolchain:** `{report['blood_version']}`",
        f"- **Overall status:** **{report['overall_status'].upper()}**",
        "",
        "### Suites",
        "",
        "| Suite | Files | Passed | Failed | Skipped | False Accepts | Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for suite in report["suites"]:
        lines.append(
            f"| `{suite['name']}` | {suite['files']} | {suite['passed']}/{suite['total']} "
            f"| {suite['failed']} | {suite['skipped']} | {suite['false_accepts']} "
            f"| {suite['status'].upper()} |"
        )
    totals = report["totals"]
    lines.extend(
        [
            "",
            f"**Totals:** {totals['passed']}/{totals['total']} passed, "
            f"{totals['failed']} failed, {totals['skipped']} skipped, "
            f"{totals['false_accepts']} false accepts.",
            "",
            "### Pinned Upstreams",
            "",
        ]
    )
    for name, spec in report["pinned_commits"].items():
        lines.append(f"- `{name}`: `{spec['commit']}` ({spec['repo']})")

    if report.get("failures"):
        lines.extend(["", "### Failures", ""])
        for failure in report["failures"]:
            lines.append(f"- `{failure}`")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    conf_dir = pathlib.Path(__file__).resolve().parent
    default_repo_root = conf_dir.parent

    parser = argparse.ArgumentParser(
        description="Run the blood-ktx KTX2 differential conformance oracle."
    )
    parser.add_argument("--repo-root", type=pathlib.Path, default=default_repo_root)
    parser.add_argument("--fetch", action="store_true", help="Fetch pinned upstreams")
    parser.add_argument(
        "--cache-dir",
        type=pathlib.Path,
        default=conf_dir / ".cache" / "upstreams",
        help="Cache directory for fetched pinned upstreams",
    )
    parser.add_argument(
        "--basis-dir",
        type=pathlib.Path,
        help="Override path to basis_universal checkout",
    )
    parser.add_argument(
        "--samples-dir",
        type=pathlib.Path,
        help="Override path to glTF-Sample-Assets root or Models directory",
    )
    parser.add_argument(
        "--report",
        type=pathlib.Path,
        default=pathlib.Path("conformance-report.json"),
        help="Output JSON report path",
    )
    parser.add_argument(
        "--summary", type=pathlib.Path, help="Optional Markdown summary output path"
    )
    parser.add_argument(
        "--expected-files",
        type=int,
        help="Override exact expected count of supported .ktx2 files",
    )
    parser.add_argument(
        "--expected-levels",
        type=int,
        help="Override exact expected count of mip levels checked",
    )
    parser.add_argument(
        "--enforce-pinned-counts",
        action="store_true",
        help="Enforce pinned corpus file/level/suite expectations from pinned-commits.json even with --samples-dir",
    )
    args = parser.parse_args()

    repo_root = args.repo_root.resolve()
    pinned_path = conf_dir / "pinned-commits.json"
    pinned = json.loads(pinned_path.read_text(encoding="utf-8"))

    if args.basis_dir:
        basis_dir = args.basis_dir.resolve()
    elif args.fetch:
        basis_dir = fetch_sparse_repo(
            "basis_universal", pinned["basis_universal"], args.cache_dir.resolve()
        )
    else:
        parser.error("provide --basis-dir or --fetch")

    if args.samples_dir:
        samples_base = args.samples_dir.resolve()
    elif args.fetch:
        samples_base = fetch_sparse_repo(
            "glTF-Sample-Assets", pinned["glTF-Sample-Assets"], args.cache_dir.resolve()
        )
    else:
        parser.error("provide --samples-dir or --fetch")

    samples_dir = (
        samples_base / "Models" if (samples_base / "Models").is_dir() else samples_base
    )

    samples_spec = pinned["glTF-Sample-Assets"]
    use_pinned_counts = (
        args.enforce_pinned_counts
        or (not args.samples_dir and args.expected_files is None and args.expected_levels is None)
    )
    expected_files = (
        args.expected_files
        if args.expected_files is not None
        else (samples_spec.get("expected_files") if use_pinned_counts else None)
    )
    expected_levels = (
        args.expected_levels
        if args.expected_levels is not None
        else (samples_spec.get("expected_levels") if use_pinned_counts else None)
    )
    expected_suites = (
        dict(samples_spec.get("expected_suites", {}))
        if (use_pinned_counts and args.expected_files is None and args.expected_levels is None)
        else {}
    )
    if (
        use_pinned_counts
        and args.expected_files is None
        and args.expected_levels is None
        and "expected_none_files" in samples_spec
        and "expected_none_levels" in samples_spec
    ):
        expected_suites["ktx2_none"] = {
            "files": samples_spec["expected_none_files"],
            "levels": samples_spec["expected_none_levels"],
        }

    oracle_cpp = conf_dir / "ktx_ref" / "ktx_oracle.cpp"
    verify_py = conf_dir / "ktx_ref" / "verify_ktx.py"
    cli_dir = conf_dir / "ktx_ref" / "blood_ws" / "cli"

    b_ver = blood_version()
    repo_commit = git_head(repo_root)
    repo_name = os.environ.get("GITHUB_REPOSITORY", "TON14/blood-ktx")

    with tempfile.TemporaryDirectory(prefix="blood-ktx-conf-") as tmp_str:
        work_dir = pathlib.Path(tmp_str)
        cpp_bin = compile_cpp_oracle(oracle_cpp, basis_dir, work_dir)
        blood_bin = build_blood_oracle(repo_root, cli_dir, work_dir)
        verify_json = work_dir / "verify.json"

        verify_cmd = [
            sys.executable,
            str(verify_py),
            "--samples-dir",
            str(samples_dir),
            "--cpp-cli",
            str(cpp_bin),
            "--blood-cli",
            str(blood_bin),
            "--verify-none",
            "--report",
            str(verify_json),
        ]
        if expected_files is not None:
            verify_cmd.extend(["--expected-files", str(expected_files)])
        if expected_levels is not None:
            verify_cmd.extend(["--expected-levels", str(expected_levels)])
        for suite_name, counts in expected_suites.items():
            verify_cmd.extend(
                ["--expected-suite", f"{suite_name}={counts['files']}:{counts['levels']}"]
            )
        verify_proc = subprocess.run(verify_cmd)

        if verify_json.is_file():
            verify_data = json.loads(verify_json.read_text(encoding="utf-8"))
        else:
            verify_data = {
                "files": 0,
                "unsupported_files": 0,
                "suites": [],
                "totals": {
                    "total": 0,
                    "passed": 0,
                    "failed": 1,
                    "skipped": 0,
                    "false_accepts": 0,
                },
                "failures": [f"verify_ktx.py exited with code {verify_proc.returncode} without report"],
                "overall_status": "fail",
            }

        overall_ok = (
            verify_proc.returncode == 0
            and verify_data.get("overall_status") == "pass"
        )
        report = {
            "repo": repo_name,
            "commit": repo_commit,
            "blood_version": b_ver,
            "pinned_commits": pinned,
            "files": verify_data.get("files", 0),
            "unsupported_files": verify_data.get("unsupported_files", 0),
            "suites": verify_data.get("suites", []),
            "totals": verify_data["totals"],
            "failures": verify_data.get("failures", []),
            "overall_status": "pass" if overall_ok else "fail",
        }

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.summary:
        write_markdown_summary(args.summary, report)

    print(f"Wrote conformance report to {args.report} (status={report['overall_status']})")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
