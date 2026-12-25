"""Run CI tests in parallel. Each test has its own SQLite file or PostgreSQL schema."""
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    # Keep whole modules together and distribute larger files first.
    files = sorted(path for path in Path("tests").rglob("*.py") if path.match("test_*.py") or path.match("*_test.py"))
    if not files:
        raise SystemExit("No test modules found")
    groups = [[] for _ in range(min(3, len(files)))]
    sizes = [0] * len(groups)
    for path in sorted(files, key=lambda path: path.stat().st_size, reverse=True):
        index = sizes.index(min(sizes))
        groups[index].append(path)
        sizes[index] += path.stat().st_size

    # A verbose failure in one group must not block another group from finishing.
    with tempfile.TemporaryDirectory() as folder:
        jobs = []
        for index, group in enumerate(groups, 1):
            log = Path(folder) / f"group-{index}.log"
            with log.open("wb") as output:
                process = subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *group],
                                           stdout=output, stderr=subprocess.STDOUT)
            jobs.append((process, log))
        failed = False
        for process, log in jobs:
            status = process.wait()
            print(f"=== {log.stem} (exit {status}) ===", flush=True)
            print(log.read_text(), flush=True)
            failed |= status != 0
        return int(failed)


if __name__ == "__main__":
    sys.exit(main())
