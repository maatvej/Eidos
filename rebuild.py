# filename: rebuild.py
"""Rebuild Eidos, preserving local data unless a reset is explicitly confirmed."""

import argparse
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path


# Root directory of the repository
BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend"

SQLITE_PATTERNS = ("dev_app.db", "test_*.db", "*.sqlite3")
SQLITE_SUFFIXES = ("", "-wal", "-shm", "-journal")
BUILD_ARTIFACTS = (
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".coverage",
    "htmlcov",
    ".hypothesis",
    "build",
    "dist",
    "frontend/dist",
    "frontend/.vite",
    "django_static",
)


def print_banner(text: str, color_code: str = "\033[1;36m") -> None:
    """Prints a styled banner with border lines.

    Args:
        text: Header message to display in the banner.
        color_code: ANSI escape color code for terminal output.

    Example:
        >>> print_banner("EIDOS FULL REBUILD")
    """
    reset = "\033[0m"
    width = 75
    print(f"\n{color_code}{'=' * width}")
    print(f"  {text.center(width - 4)}")
    print(f"{'=' * width}{reset}\n")


def print_step(step_idx: int, total_steps: int, title: str) -> None:
    """Prints a step header with step numbering.

    Args:
        step_idx: 1-based index of the current step.
        total_steps: Total number of execution steps.
        title: Descriptive title of the step.

    Example:
        >>> print_step(1, 6, "Cleaning Caches and Resetting Database")
    """
    cyan = "\033[1;34m"
    bold = "\033[1m"
    reset = "\033[0m"
    print(f"{cyan}[{step_idx}/{total_steps}]{reset} {bold}{title}...{reset}")


def _require_local_directory(path: Path) -> None:
    if path.resolve() != path or (path.exists() and not path.is_dir()):
        raise RuntimeError(f"Expected a directory inside the checkout at {path}")


def _remove_artifact(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _clean_sqlite_databases(base_dir: Path) -> None:
    for pattern in SQLITE_PATTERNS:
        for suffix in SQLITE_SUFFIXES:
            for db_file in base_dir.glob(pattern + suffix):
                if db_file.is_symlink() or db_file.is_file():
                    db_file.unlink(missing_ok=True)
                    print(f"  - Removed {db_file.name}")


def reset_local_data(base_dir: Path) -> None:
    """Reset the checkout's default SQLite, media, and profiling paths."""
    storage_dir = base_dir / "local_storage"
    profiles_dir = base_dir / "profiles"
    _require_local_directory(storage_dir)
    _require_local_directory(profiles_dir)

    _clean_sqlite_databases(base_dir)
    if storage_dir.exists():
        for item in storage_dir.iterdir():
            if item.name != ".gitkeep":
                _remove_artifact(item)
    else:
        storage_dir.mkdir(exist_ok=True)
        (storage_dir / ".gitkeep").touch()

    if profiles_dir.exists():
        shutil.rmtree(profiles_dir)
    print("  - Reset local_storage/ and profiles/")


def clean_build_artifacts(base_dir: Path) -> None:
    """Remove known build outputs and Python bytecode caches in source trees."""
    artifacts = [base_dir / name for name in BUILD_ARTIFACTS]
    for source in ("app", "alembic", "tests"):
        source_dir = base_dir / source
        if source_dir.resolve() == source_dir:
            artifacts.extend(source_dir.rglob("__pycache__"))

    for artifact in artifacts:
        if artifact.resolve() == artifact:
            _remove_artifact(artifact)


def describe_data_reset(base_dir: Path) -> str:
    return (
        f"Full reset will permanently delete data in {base_dir}\n"
        f"  - Root SQLite files matching {', '.join(SQLITE_PATTERNS)} "
        "and their -wal, -shm, and -journal files. This removes local accounts and job records.\n"
        "  - Contents of local_storage/ except .gitkeep, including audio uploads and exports.\n"
        "  - The profiles/ directory and its profiling results.\n"
        "  - Generated caches, frontend/dist/, and django_static/.\n"
        "Stop Eidos and its workers and back up any data you need before continuing."
    )


def confirm_data_reset(base_dir: Path) -> bool:
    print(describe_data_reset(base_dir), file=sys.stderr)
    if not sys.stdin.isatty():
        print("A data reset requires an interactive terminal.", file=sys.stderr)
        return False
    try:
        return input("Type RESET to confirm deletion. ") == "RESET"
    except (EOFError, KeyboardInterrupt):
        return False


def sync_python_dependencies() -> None:
    """Syncs Python virtual environment and dependencies using uv.

    Raises:
        RuntimeError: If uv command is missing or dependency sync fails.

    Example:
        >>> sync_python_dependencies()
    """
    uv_bin = shutil.which("uv")
    if not uv_bin:
        raise RuntimeError(
            "The 'uv' package manager was not found on system PATH.\n"
            "Install uv via: curl -LsSf https://astral.sh/uv/install.sh | sh (macOS/Linux) "
            "or pip install uv."
        )

    print(f"  - Using uv at: {uv_bin}")
    cmd = [uv_bin, "sync", "--all-extras"]
    result = subprocess.run(cmd, cwd=BASE_DIR, check=False)
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to sync Python dependencies via uv (exit code {result.returncode})"
        )
    print("  -> Python virtualenv & dependencies synced successfully.")


def rebuild_frontend(frontend_dir: Path) -> None:
    """Installs Node dependencies and compiles the React 19 + TypeScript SPA bundle.

    Args:
        frontend_dir: Path to the frontend directory containing package.json.

    Raises:
        RuntimeError: If node/npm are missing or frontend compilation fails.

    Example:
        >>> rebuild_frontend(Path("frontend"))
    """
    npm_bin = shutil.which("npm")
    if not npm_bin:
        raise RuntimeError(
            "Node.js package manager 'npm' was not found on system PATH.\n"
            "Please install Node.js (v18+) from https://nodejs.org or via 'brew install node'."
        )

    print(f"  - Using npm at: {npm_bin}")
    print("  - Installing frontend dependencies...")
    install_cmd = [npm_bin, "install"]
    install_res = subprocess.run(install_cmd, cwd=frontend_dir, check=False)
    if install_res.returncode != 0:
        raise RuntimeError(f"npm install failed with exit code {install_res.returncode}")

    print("  - Building React SPA production bundle (tsc && vite build)...")
    build_cmd = [npm_bin, "run", "build"]
    build_res = subprocess.run(build_cmd, cwd=frontend_dir, check=False)
    if build_res.returncode != 0:
        raise RuntimeError(f"npm run build failed with exit code {build_res.returncode}")

    print("  -> Frontend React SPA bundle compiled successfully into frontend/dist/")


def run_database_migrations_and_static() -> None:
    """Apply existing migrations and collect assets using the synced environment."""
    django_command = ["uv", "run", "--no-sync", "python", "manage.py"]
    subprocess.run([*django_command, "migrate", "--no-input"], cwd=BASE_DIR, check=True)
    subprocess.run(
        [*django_command, "collectstatic", "--no-input", "--verbosity", "0"],
        cwd=BASE_DIR,
        check=True,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--reset-data",
        action="store_true",
        help="Clean build artifacts and erase local SQLite, media and profiles after confirmation.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the planned rebuild without modifying files or running build commands.",
    )
    args = parser.parse_args(argv)

    if args.dry_run:
        print(
            "Dry run. Would sync dependencies, build the frontend, migrate and collect static files."
        )
        if args.reset_data:
            print(describe_data_reset(BASE_DIR))
        else:
            print("Would keep local SQLite files, media, profiles and existing accounts.")
        return 0

    try:
        for directory in (FRONTEND_DIR, FRONTEND_DIR / "dist", BASE_DIR / "django_static"):
            _require_local_directory(directory)
        if args.reset_data:
            _require_local_directory(BASE_DIR / "local_storage")
            _require_local_directory(BASE_DIR / "profiles")
            if not confirm_data_reset(BASE_DIR):
                print("Rebuild cancelled. Local data preserved.", file=sys.stderr)
                return 1

        print_banner("EIDOS FULL REBUILD WITH DATA RESET" if args.reset_data else "EIDOS REBUILD")
        total_steps = 4 if args.reset_data else 3
        print_step(1, total_steps, "Syncing Python Dependencies via uv")
        sync_python_dependencies()

        print_step(2, total_steps, "Installing & Compiling React 19 SPA Frontend")
        if args.reset_data:
            clean_build_artifacts(BASE_DIR)
        rebuild_frontend(FRONTEND_DIR)

        if args.reset_data:
            print_step(3, total_steps, "Resetting Local SQLite, Media and Profiles")
            reset_local_data(BASE_DIR)

        print_step(
            total_steps, total_steps, "Applying Database Migrations & Collecting Static Files"
        )
        run_database_migrations_and_static()

        green = "\033[1;32m"
        bold = "\033[1m"
        reset = "\033[0m"
        print_banner("PROJECT REBUILD COMPLETED SUCCESSFULLY!", green)
        print(f"{bold}Start the platform locally with{reset}")
        print(f"  {green}uv run python run_local.py{reset}\n")
        print("Create a Django superuser if needed with uv run python manage.py createsuperuser.")
        print(f"\n{bold}Access Points{reset}")
        print("  - Web Application:       http://localhost:8000/")
        print("  - Django Admin Panel:    http://localhost:8000/admin/")
        print("  - FastAPI Swagger Docs:  http://localhost:8000/docs\n")
        return 0

    except Exception as exc:
        red = "\033[1;31m"
        reset = "\033[0m"
        print(f"\n{red}[ERROR] Rebuild failed.{reset} {exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
