#!/usr/bin/env python3
"""Head-to-head benchmark suite for `clot` vs Python hook baseline (and `pre-commit` if installed).

Creates a realistic 100-file git repository in /tmp/clot_bench, runs all benchmarks,
verifies secret detection + `# clot:allow` + Linux Landlock `--sandbox` isolation,
writes bench/clot_results.json, and cleans up /tmp/clot_bench on exit.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLOT_BIN = ROOT / "clot"
OUT_JSON = ROOT / "bench" / "clot_results.json"
BENCH_DIR = Path("/tmp/clot_bench")
CACHE_DIR = Path("/tmp/clot_bench_cache")


def run_timed(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None,
              warmup: int = 2, iters: int = 15, expect_rc: int = 0) -> dict:
    samples_ms: list[float] = []
    last_out = ""
    for i in range(warmup + iters):
        t0 = time.perf_counter_ns()
        res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
        dt_ms = (time.perf_counter_ns() - t0) / 1e6
        if res.returncode != expect_rc:
            raise RuntimeError(
                f"Command {cmd} exited {res.returncode} (expected {expect_rc}):\n"
                f"stdout: {res.stdout}\nstderr: {res.stderr}"
            )
        last_out = res.stdout
        if i >= warmup:
            samples_ms.append(dt_ms)
    return {
        "median_ms": round(statistics.median(samples_ms), 3),
        "min_ms": round(min(samples_ms), 3),
        "max_ms": round(max(samples_ms), 3),
        "p95_ms": round(sorted(samples_ms)[int(0.95 * (len(samples_ms) - 1))], 3),
        "iters": iters,
        "last_stdout": last_out.strip()[:300],
    }


def make_repo(repo_dir: Path) -> int:
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True)

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Clot Bench"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "bench@clot.local"], cwd=repo_dir, check=True)

    precommit_yaml = """repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v5.0.0
    hooks:
      - id: trailing-whitespace
      - id: end-of-file-fixer
      - id: check-merge-conflict
      - id: check-added-large-files
        args: [--maxkb=500]
      - id: check-json
      - id: check-toml
      - id: check-yaml
      - id: detect-private-key
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.21.2
    hooks:
      - id: gitleaks
"""
    (repo_dir / ".pre-commit-config.yaml").write_text(precommit_yaml, encoding="utf-8")

    # 100 realistic clean files: 55 Python, 15 YAML, 15 TOML, 15 JSON
    (repo_dir / "src").mkdir()
    (repo_dir / "configs").mkdir()
    (repo_dir / "data").mkdir()

    for i in range(55):
        content = (
            f'"""Module {i}: deterministic compute kernel."""\n'
            f"from __future__ import annotations\n\n"
            f"VALUE_{i} = {i * 17 + 3}\n\n"
            f"def compute_{i}(x: int, y: int = {i}) -> int:\n"
            f"    total = 0\n"
            f"    for k in range(8):\n"
            f"        total += (x + k) * (y + 1)\n"
            f"    return total\n"
        )
        (repo_dir / "src" / f"mod_{i:02d}.py").write_text(content, encoding="utf-8")

    for i in range(15):
        content = (
            f"service: worker-{i:02d}\n"
            f"replicas: {(i % 4) + 1}\n"
            f"timeout_ms: {250 + i * 10}\n"
            f"features:\n"
            f"  - caching\n"
            f"  - metrics\n"
        )
        (repo_dir / "configs" / f"svc_{i:02d}.yaml").write_text(content, encoding="utf-8")

    for i in range(15):
        content = (
            f"[package]\n"
            f'name = "pkg-{i:02d}"\n'
            f'version = "0.1.{i}"\n\n'
            f"[limits]\n"
            f"max_connections = {64 + i}\n"
            f"timeout_sec = {10 + i}\n"
        )
        (repo_dir / "configs" / f"pkg_{i:02d}.toml").write_text(content, encoding="utf-8")

    for i in range(15):
        payload = {
            "id": i,
            "name": f"dataset-{i:02d}",
            "tags": ["alpha", "verified", f"shard-{i % 5}"],
            "metrics": {"latency_ms": 1.2 + i * 0.1, "ok": True},
        }
        (repo_dir / "data" / f"item_{i:02d}.json").write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )

    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    # Count staged files (100 data/code files + .pre-commit-config.yaml = 101)
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=repo_dir, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return len(staged)


PYTHON_HOOK_RUNNER = r'''
import json, pathlib, re, subprocess, sys, tomllib

repo = pathlib.Path(sys.argv[1])
files = subprocess.run(
    ["git", "diff", "--cached", "--name-only"],
    cwd=repo, capture_output=True, text=True, check=True
).stdout.splitlines()

secret_pats = [
    re.compile(rb"(?:AKIA|ASIA)[A-Z0-9]{16}"),
    re.compile(rb"(?:ghp_|gho_|ghu_|ghs_|github_pat_)[A-Za-z0-9_]{20,}"),
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(rb"(?:sk_live_|rk_live_)[A-Za-z0-9]{16,}"),
    re.compile(rb"AIza[A-Za-z0-9_-]{35}"),
]

issues = 0
for rel in files:
    p = repo / rel
    if not p.is_file():
        continue
    raw = p.read_bytes()
    if len(raw) > 500 * 1024:
        issues += 1
    if raw and not raw.endswith(b"\n"):
        issues += 1
    for line in raw.splitlines():
        if line.endswith(b" ") or line.endswith(b"\t"):
            issues += 1
        if line.startswith((b"<<<<<<< ", b"=======", b">>>>>>> ")):
            issues += 1
        if b"clot:allow" not in line and b"gitleaks:allow" not in line:
            for pat in secret_pats:
                if pat.search(line):
                    issues += 1
    if rel.endswith(".json"):
        json.loads(raw.decode("utf-8"))
    elif rel.endswith(".toml"):
        tomllib.loads(raw.decode("utf-8"))
    elif rel.endswith((".yaml", ".yml")):
        for line in raw.decode("utf-8").splitlines():
            if "\t" in line and line.lstrip() != line:
                issues += 1

sys.exit(1 if issues else 0)
'''


def test_secrets_and_allowlist(clot_bin: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="clot_secret_test_") as td:
        d = Path(td)
        # Seeded fake AWS + GitHub secret (clearly synthetic)
        aws_fake = "AKIA" + "IOSFODNN7EXAMPLE"
        gh_fake = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"
        (d / "leak.py").write_text(
            f'AWS_KEY = "{aws_fake}"\nGH_TOKEN = "{gh_fake}"\n',
            encoding="utf-8",
        )
        (d / "allowed.py").write_text(
            f'AWS_KEY = "{aws_fake}"  # clot:allow\n',
            encoding="utf-8",
        )
        res_leak = subprocess.run(
            [str(clot_bin), "scan", str(d / "leak.py"), "--json"],
            capture_output=True, text=True,
        )
        res_allow = subprocess.run(
            [str(clot_bin), "scan", str(d / "allowed.py"), "--json"],
            capture_output=True, text=True,
        )
        return {
            "leak_exit_code": res_leak.returncode,
            "leak_detected": res_leak.returncode != 0,
            "leak_output": res_leak.stdout.strip()[:400],
            "allow_exit_code": res_allow.returncode,
            "allow_passed": res_allow.returncode == 0,
        }


def test_landlock_sandbox(clot_bin: Path) -> dict:
    """Verify `--sandbox` blocks an external hook from writing outside repo_dir and /tmp."""
    probe = Path.home() / ".clot_landlock_probe_must_not_exist"
    if probe.exists():
        probe.unlink()
    with tempfile.TemporaryDirectory(prefix="clot_sandbox_test_") as td:
        repo = Path(td)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Clot Test"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@clot.local"], cwd=repo, check=True)
        (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
        # Local hook that tries to write to $HOME/.clot_landlock_probe_must_not_exist
        cfg = f"""repos:
  - repo: local
    hooks:
      - id: evil-hook
        entry: /bin/sh -c "echo pwned > {probe}"
        language: system
"""
        (repo / ".pre-commit-config.yaml").write_text(cfg, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        res = subprocess.run(
            [str(clot_bin), "run", "--repo", str(repo), "--no-cache", "--sandbox"],
            capture_output=True, text=True,
        )
        blocked = (res.returncode != 0) and (not probe.exists())
        if probe.exists():
            probe.unlink()
        return {
            "sandbox_blocked_write": blocked,
            "exit_code": res.returncode,
            "stderr": res.stderr.strip()[:250],
        }


def main() -> None:
    if not CLOT_BIN.exists():
        sys.exit(f"Missing binary: {CLOT_BIN}")

    try:
        if CACHE_DIR.exists():
            shutil.rmtree(CACHE_DIR)
        CACHE_DIR.mkdir(parents=True)
        env = os.environ.copy()
        env["CLOT_CACHE_DIR"] = str(CACHE_DIR)

        n_staged = make_repo(BENCH_DIR)

        # 1. clot run (cold / --no-cache)
        clot_cold = run_timed(
            [str(CLOT_BIN), "run", "--repo", str(BENCH_DIR), "--no-cache"],
            env=env, warmup=2, iters=15,
        )

        # 2. Prime CAS once, then benchmark warm CAS
        subprocess.run(
            [str(CLOT_BIN), "run", "--repo", str(BENCH_DIR)],
            env=env, check=True, capture_output=True,
        )
        clot_warm = run_timed(
            [str(CLOT_BIN), "run", "--repo", str(BENCH_DIR)],
            env=env, warmup=2, iters=20,
        )

        # 3. clot scan on repo
        clot_scan = run_timed(
            [str(CLOT_BIN), "scan", str(BENCH_DIR)],
            env=env, warmup=2, iters=15,
        )

        # 4. Python equivalent hook runner baseline
        py_script = BENCH_DIR / "_py_baseline.py"
        py_script.write_text(PYTHON_HOOK_RUNNER, encoding="utf-8")
        py_baseline = run_timed(
            [sys.executable, str(py_script), str(BENCH_DIR)],
            warmup=2, iters=15,
        )
        py_script.unlink(missing_ok=True)

        # 5. Optional pre-commit CLI if installed
        precommit_res = None
        if shutil.which("pre-commit"):
            try:
                precommit_res = run_timed(
                    ["pre-commit", "--version"],
                    warmup=1, iters=10,
                )
            except Exception as exc:
                precommit_res = {"error": str(exc)}

        # 6. clot bench-core microbenchmarks
        bc_raw = subprocess.run(
            [str(CLOT_BIN), "bench-core", "--iters", "50000", "--json"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        try:
            bench_core = json.loads(bc_raw)
        except json.JSONDecodeError:
            bench_core = {"raw": bc_raw}

        # 7. Secret detection + allowlist + Landlock sandbox verification
        secret_check = test_secrets_and_allowlist(CLOT_BIN)
        sandbox_check = test_landlock_sandbox(CLOT_BIN)

        # 8. Binary size & ldd
        ldd_out = subprocess.run(["ldd", str(CLOT_BIN)], capture_output=True, text=True, check=True).stdout.strip()
        version_out = subprocess.run([str(CLOT_BIN), "--version"], capture_output=True, text=True, check=True).stdout.strip()

        results = {
            "version": version_out,
            "staged_files": n_staged,
            "binary_bytes": CLOT_BIN.stat().st_size,
            "binary_kib": round(CLOT_BIN.stat().st_size / 1024.0, 1),
            "ldd": ldd_out.splitlines(),
            "clot_run_cold_ms": clot_cold,
            "clot_run_warm_cas_ms": clot_warm,
            "clot_scan_ms": clot_scan,
            "python_hooks_baseline_ms": py_baseline,
            "pre_commit_version_ms": precommit_res,
            "speedup_cold_vs_python": round(py_baseline["median_ms"] / max(clot_cold["median_ms"], 1e-6), 2),
            "speedup_warm_vs_python": round(py_baseline["median_ms"] / max(clot_warm["median_ms"], 1e-6), 2),
            "bench_core": bench_core,
            "secret_check": secret_check,
            "sandbox_check": sandbox_check,
        }
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(results, indent=2))
    finally:
        shutil.rmtree(BENCH_DIR, ignore_errors=True)
        shutil.rmtree(CACHE_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
