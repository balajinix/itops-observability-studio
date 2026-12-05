#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Run every test: the stdlib guards in tests/, and each module's tests/.

    python3 run_tests.py                          # all of them, no services
    python3 run_tests.py --services               # start a throwaway Postgres too
    python3 run_tests.py datasim/mcp/tests        # just these directories
    python3 run_tests.py --ci --services          # 77 ("not run") is a failure

A test is a script: exit 0 passes, anything else fails, and 77 means "not run
here" (testing.py). A tests directory declares what it needs beside it:

    tests/requirements.txt   packages; the tests run in a virtualenv built from it
    tests/services           postgres, one per line

The guards in tests/ and datasim/itbench/tests need nothing but python3. A few
tests also need a Unified Knowledge Graph checkout (UKG_CHECKOUT, or a sibling
clone of unified-knowledge-graph), and report 77 without one.

Taken from the Unified Knowledge Graph's ukg/ops/ci/modtests.py, cut to the one
service these tests use.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NOT_RUN = 77
VENVS = Path(os.getenv("DATASIM_TEST_VENVS", Path.home() / ".cache/datasim-test-venvs"))
PYTHON = os.getenv("DATASIM_TEST_PYTHON", sys.executable)
POSTGRES_IMAGE = "postgres:16"


def test_dirs(only: list[str]) -> list[Path]:
    if only:
        return [ROOT / d for d in only]
    return sorted({p.parent for p in ROOT.glob("**/tests/test_*.py")})


def docker() -> list[str]:
    if subprocess.run(["docker", "info"], capture_output=True).returncode == 0:
        return ["docker"]
    return ["sudo", "docker"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_postgres(d: list[str]) -> tuple[str, str]:
    name = f"datasim-test-postgres-{os.getpid()}"
    port = free_port()
    subprocess.run([*d, "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=ci",
                    "-p", f"127.0.0.1:{port}:5432", POSTGRES_IMAGE], check=True, capture_output=True)
    end = time.time() + 120
    # pg_isready answers before the init scripts finish and the server restarts
    # once; a real query is the reliable signal.
    while subprocess.run([*d, "exec", name, "psql", "-U", "postgres", "-c", "select 1"],
                         capture_output=True).returncode:
        if time.time() > end:
            raise SystemExit("postgres did not become ready in 120s")
        time.sleep(2)
    return name, f"postgresql://postgres:ci@127.0.0.1:{port}/postgres"


def venv_for(tests: Path) -> str:
    req = tests / "requirements.txt"
    if not req.exists():
        return PYTHON
    env = VENVS / hashlib.sha256(req.read_bytes()).hexdigest()[:16]
    py = env / "bin/python"
    if not py.exists():
        subprocess.run([PYTHON, "-m", "venv", str(env)], check=True)
        subprocess.run([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                        "-r", str(req)], check=True)
    return str(py)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dirs", nargs="*", help="tests directories, relative to the repo root")
    ap.add_argument("--services", action="store_true", help="start the services tests declare")
    ap.add_argument("--ci", action="store_true", help="count 'not run' (77) as a failure")
    args = ap.parse_args(argv)

    dirs = test_dirs(args.dirs)
    wanted = {ln.strip() for d in dirs if (d / "services").exists()
              for ln in (d / "services").read_text().splitlines()
              if ln.strip() and not ln.startswith("#")}
    if wanted - {"postgres"}:
        raise SystemExit(f"unknown service(s): {', '.join(sorted(wanted - {'postgres'}))}")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    container = None
    counts = {"passed": 0, "not run": 0, "FAILED": 0}
    try:
        if args.services and wanted:
            d = docker()
            container, env["DATASIM_TEST_PG_DSN"] = start_postgres(d)
        for tdir in dirs:
            rel = tdir.relative_to(ROOT)
            # A directory that needs a service it was not given reports "not
            # run" without building a virtualenv it cannot use.
            py = PYTHON if (tdir / "services").exists() and "DATASIM_TEST_PG_DSN" not in env \
                else venv_for(tdir)
            for t in sorted(tdir.glob("test_*.py")):
                r = subprocess.run([py, str(t)], cwd=ROOT, env=env, capture_output=True,
                                   text=True, timeout=1800)
                status = ("passed" if r.returncode == 0 else
                          "not run" if r.returncode == NOT_RUN else "FAILED")
                counts[status] += 1
                lines = (r.stdout + "\n" + r.stderr).strip().splitlines()
                last = next((x for x in reversed(lines) if x.startswith(("PASS", "FAIL", "NOT RUN"))),
                            lines[-1] if lines else "")
                print(f"  {status:8} {rel}/{t.name}  {last[:100]}", flush=True)
                if status == "FAILED":
                    print("\n".join("      " + x for x in lines[-30:]))
    finally:
        if container:
            subprocess.run([*docker(), "rm", "-f", container], capture_output=True)
    print(f"{counts['passed']} passed, {counts['not run']} not run, {counts['FAILED']} failed")
    failed = counts["FAILED"] + (counts["not run"] if args.ci else 0)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
