# run_tests.py
"""Runs pytest, showing each result as it happens and saving the same output to
tests.txt. Used by PYTESTS.BAT; any arguments go straight to pytest, e.g.
    python run_tests.py tests/test_silver.py
"""
import subprocess
import sys

LOG = "tests.txt"


def main(args):
    cmd = [sys.executable, "-u", "-m", "pytest", "-v", *args]
    with open(LOG, "wb") as log:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in proc.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.flush()
            log.write(line)
        return proc.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
