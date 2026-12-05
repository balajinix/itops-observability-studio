# Copyright IBM Corp. 2025, 2026
"""What every module test shares: services, a UKG checkout, and reporting.

    import sys; from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[N]))   # the repo root
    from testing import Checks, service, ukg_checkout

    dsn = service("postgres")          # exits 77 if no Postgres was provided
    ukg = ukg_checkout()               # exits 77 if no UKG checkout was found
    t = Checks("the store")
    t.check(cond, "what went wrong, said so a reader can act on it")
    t.done("what passing means")       # exits 1 with the failures, or 0

Stdlib only, so a test that needs nothing else runs anywhere. Taken from the
Unified Knowledge Graph's ukg/testing.py, which is where the convention began.

WHY EXIT 77

A test that needs Postgres cannot run on a laptop without one. Failing there
would make the suite useless to run locally; passing there would make a test
that silently stopped running read as green. So it exits 77, "not run here",
and says why. run_tests.py reports a 77 and does not count it, unless --ci is
given: then every service a test declares in its directory's `services` file is
provided, and a 77 means the test could not reach what it was given.

A UKG checkout is the same kind of dependency. A few tests check datasim against
the Unified Knowledge Graph's own code (the registry's merge, the DAL's schema),
which lives in its repository and not here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

NOT_RUN = 77
SERVICES = {
    "postgres": ("DATASIM_TEST_PG_DSN",),
}
ROOT = Path(__file__).resolve().parent


def service(name: str) -> str | tuple[str, ...]:
    """The address of a test service (a tuple when it has several parts), or
    exit 77 naming the variable that was not set."""
    names = SERVICES[name]
    values = tuple(os.environ.get(n, "") for n in names)
    if not all(values):
        missing = ", ".join(n for n, v in zip(names, values) if not v)
        print(f"NOT RUN: needs {name} ({missing}). `python3 run_tests.py "
              f"--services` starts one.")
        sys.exit(NOT_RUN)
    return values[0] if len(values) == 1 else values


def find_ukg() -> Path | None:
    """A Unified Knowledge Graph checkout: UKG_CHECKOUT, else a sibling of this
    repository named unified-knowledge-graph or concert-ukg, else None."""
    candidates = [os.environ.get("UKG_CHECKOUT", "")]
    candidates += [str(ROOT.parent / n) for n in ("unified-knowledge-graph", "concert-ukg")]
    for c in candidates:
        if c and (Path(c) / "ukg" / "fr" / "loader").is_dir():
            return Path(c)
    return None


def ukg_checkout() -> Path:
    """find_ukg(), or exit 77 naming the variable."""
    found = find_ukg()
    if found:
        return found
    print("NOT RUN: needs a Unified Knowledge Graph checkout. Set UKG_CHECKOUT, or clone "
          "unified-knowledge-graph beside this repository.")
    sys.exit(NOT_RUN)


class Checks:
    """Collect failures, then report them all at once: a test that stops at the
    first failure hides how much else is broken."""

    def __init__(self, subject: str) -> None:
        self.subject = subject
        self.failures: list[str] = []

    def check(self, cond: bool, message: str) -> bool:
        if not cond:
            self.failures.append(message)
        return cond

    def done(self, passed: str) -> None:
        if self.failures:
            print(f"FAIL ({self.subject}): {len(self.failures)} problem(s)")
            for f in self.failures:
                print(f"  - {f}")
            sys.exit(1)
        print(f"PASS: {passed}")
