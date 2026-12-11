# check_scripts.py
import glob
import os
import py_compile
import subprocess
import sys


def get_venv_python():
    """Detects and returns the Python executable path inside .venv if present."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    if os.name == "nt":  # Windows
        venv_python = os.path.join(base_dir, ".venv", "Scripts", "python.exe")
    else:  # macOS / Linux
        venv_python = os.path.join(base_dir, ".venv", "bin", "python")

    if os.path.exists(venv_python):
        return venv_python
    return sys.executable  # Fallback to current interpreter


def run_checks():
    py_files = (
        glob.glob("*.py")
        + glob.glob(os.path.join("tests", "*.py"))
        + glob.glob(os.path.join("etl", "*.py"))
    )
    print(f"Scanning directory for Python files... Found {len(py_files)} files.\n")

    python_exe = get_venv_python()
    print(f"[INFO] Using Python interpreter: {python_exe}\n")

    failed_count = 0

    # 1. Syntax & Compilation Check
    print("--- 1. Running Syntax & Compilation Checks ---")
    for file in py_files:
        if file == "check_scripts.py":
            continue
        try:
            py_compile.compile(file, doraise=True)
            print(f"  [OK] {file} compiled successfully.")
        except Exception as e:
            print(f"  [ERROR] Compilation error in {file}:\n{e}")
            failed_count += 1

    # 2. Black Formatting Check
    print("\n--- 2. Running Black Formatting Check ---")
    try:
        black_result = subprocess.run(
            [python_exe, "-m", "black", "--check", "."],
            capture_output=True,
            text=True,
        )
        if black_result.returncode == 0:
            print("  [OK] All files are properly formatted with Black.")
        else:
            output = black_result.stderr.strip() or black_result.stdout.strip()
            print(
                f"  [WARNING/ERROR] Black formatting issues found:\n{output}"
            )  # noqa: E501
            print(
                "  [TIP] Run 'python -m black .' in your terminal "
                "to automatically format all files."
            )
            failed_count += 1
    except Exception as e:
        print(f"  [ERROR] Failed to run Black: {e}")
        failed_count += 1

    # 3. Flake8 Linting Check
    print("\n--- 3. Running Flake8 Linting Check ---")
    try:
        flake8_result = subprocess.run(
            [python_exe, "-m", "flake8"], capture_output=True, text=True
        )
        if flake8_result.returncode == 0:
            print("  [OK] Flake8 linting passed with zero errors.")
        else:
            output = flake8_result.stdout.strip() or flake8_result.stderr.strip()
            print(f"  [ERROR] Flake8 lint violations found:\n{output}")
            failed_count += 1
    except Exception as e:
        print(f"  [ERROR] Failed to run Flake8: {e}")
        failed_count += 1

    print("=" * 60)
    if failed_count > 0:
        print(
            "Validation checks FAILED: "
            f"{failed_count} check category/categories failed."
        )  # noqa: E501
        sys.exit(1)
    else:
        print("All syntax, formatting, and linting checks passed successfully!")


if __name__ == "__main__":
    run_checks()
