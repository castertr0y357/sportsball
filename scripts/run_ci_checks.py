"""Cross-platform local runner matching the GitHub Actions CI checks."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parent.parent


def build_ci_env() -> dict[str, str]:
    """Return a clean environment matching the GitHub Actions CI workflow."""
    env = os.environ.copy()
    env["DJANGO_SECRET_KEY"] = "ci-secret-key-for-testing"
    env["DJANGO_DEBUG"] = "True"
    env["POSTGRES_HOST"] = ""
    env["PYTHONUNBUFFERED"] = "1"
    return env


def ensure_playwright_installed() -> None:
    """Verify Playwright is importable before attempting E2E browser tests."""
    try:
        import playwright  # noqa: F401
    except ImportError:
        print(
            "Error: Playwright is not installed in this Python environment.\n"
            "Run: pip install -r requirements.txt && python -m playwright install chromium",
            file=sys.stderr,
        )
        sys.exit(1)


def run_step(label: str, manage_args: list[str], env: dict[str, str]) -> None:
    """Execute manage.py with the given arguments and exit fast on failure."""
    print(f"\n==> {label}", flush=True)
    result = subprocess.run(
        [sys.executable, "manage.py", *manage_args],
        cwd=REPO_ROOT,
        env=env,
    )
    if result.returncode != 0:
        print(f"\nFAILED ({result.returncode}): {label}", file=sys.stderr)
        sys.exit(result.returncode)


def main() -> None:
    """Parse CLI flags and run the requested CI checks."""
    parser = argparse.ArgumentParser(
        description="Run Django checks, unit tests, and Playwright E2E tests with CI-parity settings."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--e2e-only",
        action="store_true",
        help="Run only Playwright end-to-end browser tests (tests.e2e).",
    )
    mode_group.add_argument(
        "--unit-only",
        action="store_true",
        help="Run only Django system checks and unit tests (leagues, users, core).",
    )
    mode_group.add_argument(
        "--target",
        metavar="DOTTED_PATH",
        help="Run a single test module, class, or method (e.g. tests.e2e.test_scorekeeper_suite).",
    )
    args = parser.parse_args()
    env = build_ci_env()

    if args.target:
        if args.target.startswith("tests.e2e"):
            ensure_playwright_installed()
        run_step(f"Targeted test: {args.target}", ["test", args.target, "--noinput", "-v", "2"], env)
    elif args.unit_only:
        run_step("Django system checks", ["check"], env)
        run_step("Unit tests (leagues, users, core)", ["test", "leagues", "users", "core", "--noinput"], env)
    elif args.e2e_only:
        ensure_playwright_installed()
        run_step("Playwright E2E browser tests", ["test", "tests.e2e", "--noinput", "-v", "2"], env)
    else:
        ensure_playwright_installed()
        run_step("Django system checks", ["check"], env)
        run_step("Unit tests (leagues, users, core)", ["test", "leagues", "users", "core", "--noinput"], env)
        run_step("Playwright E2E browser tests", ["test", "tests.e2e", "--noinput", "-v", "2"], env)

    print("\nAll requested CI checks passed!")


if __name__ == "__main__":
    main()
