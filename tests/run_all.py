"""CLI runner for Night Watch unit and integration test suites."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

import httpx

UNIT_MODULES = ["tests/test_validator_unit.py"]
ALL_MODULES = [
    "tests/test_validator_unit.py",
    "tests/test_night0.py",
    "tests/test_validation_http.py",
    "tests/test_concurrency_ooo.py",
    "tests/test_bank_mechanics.py",
]


def _check_health(base_url: str) -> bool:
    url = f"{base_url.rstrip('/')}/health"
    try:
        resp = httpx.get(url, timeout=10.0)
    except Exception as exc:
        print(f"[FAIL] GET {url} unreachable: {exc}")
        return False
    if resp.status_code != 200:
        print(f"[FAIL] GET {url} returned HTTP {resp.status_code}: {resp.text}")
        return False
    try:
        body = resp.json()
    except Exception:
        print(f"[FAIL] GET {url} returned non-JSON body: {resp.text}")
        return False
    if body != {"status": "ok"}:
        print(f"[FAIL] GET {url} expected {{'status': 'ok'}}, got {body}")
        return False
    print(f"[PASS] GET {url} -> 200 {body}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Night Watch test suite.")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("NIGHT_WATCH_BASE_URL", "http://127.0.0.1:8000"),
        help="Target service base URL (default: NIGHT_WATCH_BASE_URL or http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--unit-only",
        action="store_true",
        help="Run only standalone unit tests without checking /health or hitting HTTP endpoints.",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["NIGHT_WATCH_BASE_URL"] = args.base_url.rstrip("/")

    if not args.unit_only:
        if not _check_health(args.base_url):
            return 1

    modules = UNIT_MODULES if args.unit_only else ALL_MODULES
    results: list[tuple[str, bool]] = []

    for mod in modules:
        print(f"\n=== Running {mod} ===")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", mod, "-v"],
            cwd=str(repo_root),
            env=env,
            check=False,
        )
        results.append((mod, proc.returncode == 0))

    print("\n================ SCORECARD ================")
    passed = 0
    for mod, ok in results:
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {mod}")
        if ok:
            passed += 1
    print(f"Total: {passed}/{len(results)} modules passed")
    print("===========================================")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
