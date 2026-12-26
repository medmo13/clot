<p align="center">
  <img src="assets/banner.png" alt="clot — stop leaks at the commit" width="100%">
</p>

# clot

**`clot`** is a fast, native drop-in replacement for `pre-commit` + `gitleaks`, written in [Blood](https://blood-lang.org) (`v0.0.22`).

It compiles to a single **1.60 MiB** native binary that links **`libc.so.6` only**, reads `.git/index` directly with **zero `git` process spawns**, checks staged files against a crash-safe **BLAKE3 content-addressed verdict cache** (`.clotcas`), scans for secrets with a **zero-allocation (`@budget(max_heap_allocs: 0)`)** fast path, and isolates external hooks inside a fail-closed **Linux Landlock** sandbox.

---

## Benchmarks

Measured on Linux x86_64 against an equivalent Python hook runner (`git diff --cached` + `python3` checking the same 9 rules across a 100-file staged repository: 55 `.py`, 15 `.yaml`, 15 `.toml`, 15 `.json`, plus `.pre-commit-config.yaml` = 101 staged files):

<p align="center">
  <img src="bench/clot_benchmarks.png" alt="clot benchmarks" width="100%">
</p>

| Workload (101 staged files, 9 hooks + secrets) | Median wall time | In-process time | Speedup vs Python |
|---|---:|---:|---:|
| Python hooks (`git` + `python3`) | `48.91 ms` | — | `1.0×` |
| `clot run --no-cache` (cold) | `6.09 ms` | `3.06 ms` | **`8.0×`** |
| `clot scan` (101 files) | `1.36 ms` | `0.46 ms` | **`36.0×`** |
| `clot run` (warm `.clotcas` CAS, 101/101 hits) | **`1.31 ms`** | **`0.17 ms`** | **`37.3×`** |

### Pure-Blood Core Kernels (`clot bench-core --iters 50000`)

| Kernel (`core/`, `caps: []`, zero FFI) | Latency | Throughput / Notes |
|---|---:|---|
| `has_secret_fast` (4,131 B Python buffer) | `6,915 ns/op` | ~597 MB/s, **0 heap allocs** (`@budget(max_heap_allocs: 0)`) |
| `clean_whitespace_fast` (4,131 B Python buffer) | `2,204 ns/op` | ~1.87 GB/s, **0 heap allocs** (`@budget(max_heap_allocs: 0)`) |
| `parse_git_index` (`DIRC` v2 binary fixture) | `152 ns/op` | Direct `.git/index` v2/v3 parser, zero `git` spawns |

Reproduce locally:
```sh
python3 bench/bench_clot.py
python3 bench/plot_clot.py
```

---

## Features

- **11 native built-in hooks (zero Python/Node runtime):**
  `trailing-whitespace`, `end-of-file-fixer`, `mixed-line-ending`, `check-merge-conflict`, `check-added-large-files`, `check-json`, `check-toml`, `check-yaml`, `detect-private-key`, `gitleaks` / `clot-secrets`, `check-executables-have-shebangs`, plus repo-level `check-case-conflict` and `no-commit-to-branch`.
- **Drop-in config:** Parses existing `.pre-commit-config.yaml` and `.gitleaks.toml` allowlists, or runs with sensible defaults when no config is present.
- **Built-in secret scanner (`clot scan`):** Detects AWS access keys, GitHub PATs, OpenAI/Anthropic keys, Stripe live keys, Slack tokens, Google API keys, PEM private keys, JWTs, and high-entropy generic assignments (`H >= 4.0 bits/char`). Honors `# clot:allow`, `# gitleaks:allow`, and `# pragma: allowlist secret`, and redacts findings (`first6...last4`) before printing.
- **Crash-safe BLAKE3 verdict cache (`.clotcas`):** Verified with Blood's `std.sys.SimFs` (`sim_fs_cut_sweep`) across simulated power-loss cuts; sorted 32-byte digest table searched via zero-allocation `O(log N)` binary search.
- **Fail-closed Linux Landlock sandbox (`--sandbox`):** External hooks run with `PR_SET_NO_NEW_PRIVS` and Landlock filesystem rules granting read-only system access and read/write access strictly to the repository and `/tmp` (blocking writes outside the repo and blocking `~/.ssh`, `~/.aws`, etc.).
- **Native MCP server (`clot mcp serve`):** Zero-dependency JSON-RPC 2.0 stdio server exposing `clot_scan` and `clot_check` tools for coding agents.

---

## Quick Start

```sh
# Build from source (requires Blood v0.0.22 + Clang 16+)
blood build clot.main -o ./clot

# Run on staged files in the current Git repository
./clot run

# Auto-fix whitespace / EOF / line endings atomically
./clot run --fix

# Run external hooks inside a fail-closed Linux Landlock sandbox
./clot run --sandbox

# Scan a file or directory for secrets
./clot scan . --json

# Install / remove .git/hooks/pre-commit
./clot install
./clot uninstall

# Inspect or clear the verdict cache
./clot cache dir
./clot cache clean

# Start stdio MCP server for coding agents
./clot mcp serve
```

---

## Verification

- **Static linking surface (`ldd ./clot`):** links `libc.so.6` only (`1.60 MiB` ELF binary).
- **Test suite:** `blood test core/ cli/ --all-reaching` — 100% pass (including `SimFs` crash-consistency proofs and `@budget(max_heap_allocs: 0)` allocation proofs).
- **Lint & type check:** `blood check core/ cli/` and `blood lint core/ cli/` — 0 errors, 0 warnings.

---

## Caveats

- Built on **Blood `v0.0.22` (pre-alpha)**.
- `--sandbox` uses Linux Landlock syscalls (Linux kernel 5.13+); on unsupported kernels it fails closed when `--sandbox` is requested.
- External hook ecosystems (e.g., arbitrary remote `pre-commit` Python/Node hook environments) are not auto-provisioned; external `local`/`system` hooks execute directly via `entry`.

---

## License

MIT — see [LICENSE](LICENSE).
