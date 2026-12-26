import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
TEST_FILES = sorted((ROOT / "tests").glob("test_*.py"))


def main() -> int:
    if not TEST_FILES:
        print("No test modules found under tests/.")
        return 1

    failed = []
    started = time.perf_counter()

    for test_file in TEST_FILES:
        relative_path = test_file.relative_to(ROOT)
        print(f"\n===== {relative_path} =====", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", str(relative_path)],
            cwd=ROOT,
            check=False,
        )
        if result.returncode:
            failed.append(relative_path)
            print(f"FAILED: {relative_path} (exit code {result.returncode})", flush=True)

    elapsed = time.perf_counter() - started
    print("\n===== MODULE TEST SUMMARY =====")
    print(f"Modules run: {len(TEST_FILES)}")
    print(f"Modules passed: {len(TEST_FILES) - len(failed)}")
    print(f"Modules failed: {len(failed)}")
    print(f"Total time: {elapsed:.2f}s")
    if failed:
        print("Failed modules: " + ", ".join(str(path) for path in failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
