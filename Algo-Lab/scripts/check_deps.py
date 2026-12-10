"""Checks that every package AlgoLab imports is installed. Run after any install:

    python scripts/check_deps.py          # core packages (+ MetaTrader5 on Windows)
    python scripts/check_deps.py --dev    # also pytest

Exits 1 and names the missing packages, so an installer stops instead of leaving a broken environment.
Used by install_windows.ps1, install_server.sh and .devcontainer/post-create.sh.
"""
import importlib
import sys

# import name -> pip name. Keep in step with requirements.txt and pyproject.toml.
CORE = {
    "pandas": "pandas", "numpy": "numpy", "plotly": "plotly", "dash": "dash", "flask": "flask",
    "sklearn": "scikit-learn", "joblib": "joblib", "optuna": "optuna", "dotenv": "python-dotenv",
    "httpx": "httpx", "mcp": "mcp", "anthropic": "anthropic", "fastapi": "fastapi",
    "uvicorn": "uvicorn", "cryptography": "cryptography",
    "pyotp": "pyotp", "qrcode": "qrcode", "playwright": "playwright",
}
WINDOWS_ONLY = {"MetaTrader5": "MetaTrader5"}   # the Linux VPS and Codespaces use no MT5 Python package
DEV = {"pytest": "pytest"}


def main(argv: list[str]) -> int:
    wanted = dict(CORE)
    if sys.platform == "win32":
        wanted.update(WINDOWS_ONLY)
    if "--dev" in argv:
        wanted.update(DEV)
    missing = []
    for mod, pip_name in wanted.items():
        try:
            importlib.import_module(mod)
        except Exception as e:                   # ImportError, or a broken install
            missing.append(f"{pip_name} ({type(e).__name__}: {e})")
    if missing:
        print("MISSING or broken packages:")
        for m in missing:
            print(f"  - {m}")
        print("Fix: python -m pip install -r requirements.txt  (plus requirements-live.txt on Windows)")
        return 1
    print(f"OK: {len(wanted)} packages import on {sys.platform}.")
    try:
        importlib.import_module("numba")
        print("numba: installed (discovery tool runs compiled).")
    except ImportError:
        print("numba: not installed (optional; discovery tool runs slower without it).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
