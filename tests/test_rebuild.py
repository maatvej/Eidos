"""Isolated tests for the local rebuild CLI and its deletion safeguards."""

import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

import rebuild


class RebuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.base_dir = self.workspace / "checkout"
        self.frontend_dir = self.base_dir / "frontend"
        self.data_files = (
            "dev_app.db",
            "dev_app.db-wal",
            "dev_app.db-shm",
            "dev_app.db-journal",
            "archive.sqlite3",
            "archive.sqlite3-wal",
            "orphan.sqlite3-journal",
            "test_sample.db",
            "test_sample.db-shm",
            "local_storage/build/recording.wav",
            "local_storage/results/report.txt",
            "profiles/trace.json",
        )
        self.build_files = (
            ".pytest_cache/content",
            "app/__pycache__/module.pyc",
            "frontend/dist/bundle.js",
            "django_static/admin/css/base.css",
        )
        self.other_files = ("local_storage/.gitkeep", "backups/archive.sqlite3", "notes.db")
        for name in (*self.data_files, *self.build_files, *self.other_files):
            file = self.base_dir / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(name, encoding="utf-8")

        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        self.stderr = self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(
            patch.multiple(rebuild, BASE_DIR=self.base_dir, FRONTEND_DIR=self.frontend_dir)
        )
        self.terminal = self.enterContext(patch("sys.stdin.isatty", return_value=False))
        self.prompt = self.enterContext(patch("builtins.input"))
        self.sync = self.enterContext(patch.object(rebuild, "sync_python_dependencies"))
        self.frontend = self.enterContext(patch.object(rebuild, "rebuild_frontend"))
        self.migrate = self.enterContext(
            patch.object(rebuild, "run_database_migrations_and_static")
        )

    def assert_files_preserved(self, names: tuple[str, ...]) -> None:
        for name in names:
            assert (self.base_dir / name).read_text(encoding="utf-8") == name

    def assert_no_rebuild_steps(self) -> None:
        self.sync.assert_not_called()
        self.frontend.assert_not_called()
        self.migrate.assert_not_called()
        self.assert_files_preserved((*self.data_files, *self.build_files, *self.other_files))

    def test_default_rebuild_preserves_files(self) -> None:
        assert rebuild.main([]) == 0

        self.prompt.assert_not_called()
        self.sync.assert_called_once_with()
        self.frontend.assert_called_once_with(self.frontend_dir)
        self.migrate.assert_called_once_with()
        self.assert_files_preserved((*self.data_files, *self.build_files, *self.other_files))

    def test_reset_requires_a_terminal_even_if_the_input_would_confirm(self) -> None:
        self.prompt.return_value = "RESET"

        assert rebuild.main(["--reset-data"]) == 1

        self.prompt.assert_not_called()
        self.assert_no_rebuild_steps()
        assert "requires an interactive terminal" in self.stderr.getvalue()

    def test_blank_and_incorrect_confirmation_cancel_the_rebuild(self) -> None:
        self.terminal.return_value = True
        for reply in ("", "yes", "reset", "RESET "):
            with self.subTest(reply=reply):
                self.prompt.return_value = reply

                assert rebuild.main(["--reset-data"]) == 1

                self.assert_no_rebuild_steps()
        assert self.prompt.call_count == 4

    def test_interrupted_confirmation_cancels_the_rebuild(self) -> None:
        self.terminal.return_value = True
        for error in (EOFError, KeyboardInterrupt):
            with self.subTest(error=error):
                self.prompt.side_effect = error

                assert rebuild.main(["--reset-data"]) == 1

                self.assert_no_rebuild_steps()
        assert self.prompt.call_count == 2

    def test_confirmed_reset_removes_only_local_reset_targets(self) -> None:
        self.terminal.return_value = True

        def confirm_after_warning(_prompt: str) -> str:
            warning = self.stderr.getvalue()
            assert str(self.base_dir) in warning
            assert "permanently delete" in warning
            assert "local_storage/" in warning
            self.sync.assert_not_called()
            self.assert_files_preserved((*self.data_files, *self.build_files))
            return "RESET"

        self.prompt.side_effect = confirm_after_warning

        assert rebuild.main(["--reset-data"]) == 0

        self.prompt.assert_called_once()
        self.sync.assert_called_once_with()
        self.frontend.assert_called_once_with(self.frontend_dir)
        self.migrate.assert_called_once_with()
        for name in (*self.data_files, *self.build_files):
            assert not (self.base_dir / name).exists(), name
        self.assert_files_preserved(self.other_files)

    def test_frontend_build_failure_preserves_local_data(self) -> None:
        self.terminal.return_value = True
        self.prompt.return_value = "RESET"
        self.frontend.side_effect = RuntimeError("build failed")

        assert rebuild.main(["--reset-data"]) == 1

        self.assert_files_preserved((*self.data_files, *self.other_files))
        self.migrate.assert_not_called()

    def test_dry_run_prints_both_plans_without_prompting_or_building(self) -> None:
        assert rebuild.main(["--dry-run"]) == 0
        assert "Would keep local SQLite" in self.stdout.getvalue()
        self.stdout.truncate(0)
        self.stdout.seek(0)

        assert rebuild.main(["--dry-run", "--reset-data"]) == 0
        assert "permanently delete" in self.stdout.getvalue()
        assert "local_storage/" in self.stdout.getvalue()

        self.prompt.assert_not_called()
        self.assert_no_rebuild_steps()

    def test_reset_refuses_to_traverse_a_symlinked_storage_directory(self) -> None:
        storage = self.base_dir / "local_storage"
        moved_storage = self.workspace / "external_storage"
        storage.rename(moved_storage)
        try:
            storage.symlink_to(moved_storage, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest("Directory symlinks are unavailable")
        self.terminal.return_value = True
        self.prompt.return_value = "RESET"

        assert rebuild.main(["--reset-data"]) == 1

        assert storage.is_symlink()
        self.prompt.assert_not_called()
        self.assert_no_rebuild_steps()

    def test_reset_removes_only_the_link_for_symlinked_media(self) -> None:
        outside_media = self.workspace / "external.wav"
        outside_media.write_text("external data", encoding="utf-8")
        link = self.base_dir / "local_storage" / "linked.wav"
        try:
            link.symlink_to(outside_media)
        except (NotImplementedError, OSError):
            self.skipTest("File symlinks are unavailable")
        self.terminal.return_value = True
        self.prompt.return_value = "RESET"

        assert rebuild.main(["--reset-data"]) == 0

        assert not link.is_symlink()
        assert outside_media.read_text(encoding="utf-8") == "external data"

    def test_default_build_refuses_to_write_through_a_symlinked_frontend_output(self) -> None:
        dist = self.frontend_dir / "dist"
        outside_output = self.workspace / "external_output"
        dist.rename(outside_output)
        try:
            dist.symlink_to(outside_output, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest("Directory symlinks are unavailable")

        assert rebuild.main([]) == 1

        self.prompt.assert_not_called()
        self.assert_no_rebuild_steps()


class DjangoRebuildTests(unittest.TestCase):
    def test_rebuild_only_runs_migrations_and_static_collection(self) -> None:
        with patch.object(rebuild.subprocess, "run") as run:
            rebuild.run_database_migrations_and_static()

        command = ["uv", "run", "--no-sync", "python", "manage.py"]
        assert run.call_args_list == [
            call([*command, "migrate", "--no-input"], cwd=rebuild.BASE_DIR, check=True),
            call(
                [*command, "collectstatic", "--no-input", "--verbosity", "0"],
                cwd=rebuild.BASE_DIR,
                check=True,
            ),
        ]
