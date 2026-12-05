from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path


ROOT = Path(__file__).resolve().parent
BACKEND_DIR = ROOT / "GUI_backend"
FRONTEND_DIR = ROOT / "GUI_Training"
VENV_DIR = ROOT / ".venv"
VENV_PYTHON = VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def npm_command(*args: str) -> list[str]:
    if os.name == "nt":
        return ["cmd.exe", "/d", "/s", "/c", "npm " + " ".join(args)]
    return ["npm", *args]


def install_dependencies() -> None:
    if shutil.which("npm") is None:
        raise SystemExit("Node.js and npm are required. Install them, then rerun this script.")

    if not VENV_PYTHON.exists():
        print("Creating Python virtual environment...", flush=True)
        venv.EnvBuilder(with_pip=True).create(VENV_DIR)

    print("Installing Python dependencies...", flush=True)
    subprocess.run(
        [str(VENV_PYTHON), "-m", "pip", "install", "-r", str(BACKEND_DIR / "requirements.txt")],
        check=True,
    )

    print("Installing frontend dependencies...", flush=True)
    subprocess.run(npm_command("install"), cwd=FRONTEND_DIR, check=True)


def run_servers() -> int:
    environment = os.environ.copy()
    environment["FLASK_SECRET_KEY"] = secrets.token_hex(32)
    processes: list[subprocess.Popen[bytes]] = []

    try:
        print("Starting Flask backend...", flush=True)
        processes.append(
            subprocess.Popen(
                [str(VENV_PYTHON), "app.py"],
                cwd=BACKEND_DIR,
                env=environment,
            )
        )

        print("Starting Vite frontend...", flush=True)
        processes.append(
            subprocess.Popen(npm_command("run", "dev"), cwd=FRONTEND_DIR)
        )

        print("Both services are running. Press Ctrl+C to stop them.", flush=True)
        while True:
            for process in processes:
                exit_code = process.poll()
                if exit_code is not None:
                    return exit_code
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\nStopping local services...", flush=True)
        return 130
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main() -> int:
    install_dependencies()
    return run_servers()


if __name__ == "__main__":
    sys.exit(main())
