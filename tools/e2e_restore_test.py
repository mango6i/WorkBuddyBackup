# -*- coding: utf-8 -*-
"""Synthetic-only backup/restore regression. Never reads a WorkBuddy profile."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from PyQt6.QtGui import QCloseEvent


ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("wbbackup", ROOT / "src" / "WorkBuddy一键备份.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


def sql(path, statement, params=()):
    with closing(sqlite3.connect(path)) as conn, conn:
        return conn.execute(statement, params).fetchall()


def create_db(path, sessions, *, forbidden_title=None):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE automations (id TEXT PRIMARY KEY, owner_user_id TEXT);
            CREATE TABLE workspaces (path TEXT PRIMARY KEY);
        """)
        # Also supports a synthetic incompatible target to verify rollback.
        constraint = "" if forbidden_title is None else " CHECK(title <> 'blocked')"
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT, title TEXT" + constraint +
                     ", custom_title TEXT, cwd TEXT, created_at INTEGER, updated_at INTEGER, deleted_at INTEGER)")
        conn.executemany("INSERT INTO sessions VALUES (?,?,?,NULL,?,1,2,NULL)", sessions)


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        staging = tempfile.TemporaryDirectory(prefix="wbb_test_synthetic_")
        self.addCleanup(staging.cleanup)
        self.directory = Path(staging.name)
        for folder in ("source", "source/sessions", "source-ws", "target", "target/sessions", "target-ws", "out"):
            (self.directory / folder).mkdir()
        source, ws = self.directory / "source", self.directory / "source-ws"
        for name in ("one", "two"):
            (ws / name).mkdir()
            (ws / name / "file.txt").write_text(name, encoding="utf-8")
        (source / "sessions" / "keep.json").write_text('{"message":"selected fixture"}', encoding="utf-8")
        (source / "sessions" / "omit.json").write_text('{"message":"unselected fixture"}', encoding="utf-8")
        self.db = source / "workbuddy.db"
        create_db(self.db, [
            ("keep", "old", "selected", str(ws / "one")),
            ("omit", "old", "unselected", str(ws / "two")),
        ])
        sql(self.db, "INSERT INTO automations VALUES (?,?)", ("source-job", "old"))
        sql(self.db, "INSERT INTO workspaces VALUES (?)", (str(ws / "one"),))
        self.source = self.engine("source", "source-ws")
        self.target = self.engine("target", "target-ws")
        self.zip = self.directory / "out" / "backup.zip"
        self.target_db = self.directory / "target" / "workbuddy.db"
        # Discard application logging to avoid writing test error output to the repo.
        logger = patch.object(app.LOG, "handlers", [])
        logger.start()
        self.addCleanup(logger.stop)

    def engine(self, data, ws, save_root="out"):
        return app.BackupEngine(dict(app.DEFAULT_BACKUP_CONFIG,
                                     workbuddy_dir=str(self.directory / data),
                                     workspaces_root=str(self.directory / ws),
                                     save_root=str(self.directory / save_root)))

    def backup_selected(self):
        self.source.backup(self.zip, selected_ids=["keep"], selected_ws=["one"])

    def test_live_committed_wal_is_in_consistent_snapshot(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            writer.execute("INSERT INTO sessions VALUES ('recent','old','recent',NULL,'',1,2,NULL)")
            writer.commit()
            wal = Path(str(self.db) + "-wal")
            before = wal.read_bytes()
            self.assertGreater(len(before), 0)
            self.source.backup(self.zip)
            self.assertEqual(wal.read_bytes(), before)
            with zipfile.ZipFile(self.zip) as archive:
                copy = self.directory / 'verify.db'
                copy.write_bytes(archive.read('.workbuddy/workbuddy.db'))
                self.assertNotIn('.workbuddy/workbuddy.db-wal', archive.namelist())
                self.assertEqual(sql(copy, "SELECT id FROM sessions WHERE id='recent'"), [('recent',)])

    def test_only_selected_conversation_bodies_and_project_files_are_in_archive(self):
        self.backup_selected()
        with zipfile.ZipFile(self.zip) as archive:
            files = set(archive.namelist())
            self.assertIn('.workbuddy/sessions/keep.json', files)
            self.assertNotIn('.workbuddy/sessions/omit.json', files)
            self.assertNotIn('workspaces/two/file.txt', files)
            self.assertIn('workspaces/one/file.txt', files)
            self.assertEqual(json.loads(archive.read("backup_manifest.json"))["item_count"], len(files) - 1)
        self.assertEqual([row["id"] for row in app.scan_backup_sessions(self.zip)], ["keep"])

    def test_failed_archive_write_keeps_previous_archive(self):
        self.backup_selected()
        previous = self.zip.read_bytes()
        archive_write = zipfile.ZipFile.write

        def fail_middle(archive, path, arc):
            if arc.endswith('/keep.json'):
                raise PermissionError('synthetic file lock')
            return archive_write(archive, path, arc)

        with patch.object(zipfile.ZipFile, "write", fail_middle):
            with self.assertRaises(PermissionError):
                self.backup_selected()
        self.assertEqual(self.zip.read_bytes(), previous)
        self.assertEqual(list(self.zip.parent.iterdir()), [self.zip])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertIsNone(archive.testzip())

    def test_backups_stored_in_workspace_are_not_archived_again(self):
        engine = self.engine("source", "source-ws", "source-ws/one")
        folder = Path(engine.get_default_backup_folder())
        folder.mkdir()
        (folder / "retained.zip").write_bytes(b"prior backup")
        source_rollback = self.directory / "source" / "workbuddy.db.bak.0001"
        source_rollback.write_bytes(b"prior DB rollback")
        engine.backup(self.zip, selected_ids=["keep"])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertFalse(any("retained.zip" in name or ".bak." in name for name in archive.namelist()))

    def test_empty_target_restores_selected_indexes_and_bodies(self):
        self.backup_selected()
        self.assertTrue(self.target.restore(self.zip))
        self.assertEqual(sql(self.target_db, "SELECT id,user_id,cwd FROM sessions"),
                         [("keep", "old", str(self.directory / "target-ws" / "one"))])
        self.assertEqual(sql(self.target_db, "SELECT id FROM automations"), [("source-job",)])
        self.assertTrue((self.directory / "target/sessions/keep.json").is_file())
        self.assertFalse((self.directory / "target/sessions/omit.json").exists())
        self.assertTrue((self.directory / "target-ws/one/file.txt").is_file())
        self.assertFalse((self.directory / "target-ws/two").exists())

    def test_populated_target_keeps_other_accounts_and_paths(self):
        self.backup_selected()
        original_path = str(self.directory / "source-ws" / "unrelated")
        create_db(self.target_db, [("local", "current", "keep", "local"),
                                   ("foreign", "other", "preserve", original_path)])
        sql(self.target_db, "INSERT INTO automations VALUES (?,?)", ("other-job", "other"))
        self.assertTrue(self.target.restore(self.zip, selected_ids=["keep"], selected_ws=[]))
        self.assertEqual(sql(self.target_db, "SELECT id,user_id,cwd FROM sessions ORDER BY id"),
                         [("foreign", "other", original_path),
                          ("keep", "current", str(self.directory / "target-ws" / "one")),
                          ("local", "current", "local")])
        self.assertEqual(sql(self.target_db, "SELECT id,owner_user_id FROM automations ORDER BY id"),
                         [("other-job", "other"), ("source-job", "current")])
        self.assertFalse((self.directory / "target-ws" / "one").exists())
        rollback, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(rollback, "SELECT count(*) FROM sessions"), [(2,)])

    def test_incompatible_target_rolls_back_database_and_does_not_copy_files(self):
        sql(self.db, "UPDATE sessions SET title='blocked' WHERE id='keep'")
        self.backup_selected()
        create_db(self.target_db, [("local", "current", "valid", "local")], forbidden_title="blocked")
        with self.assertRaises(sqlite3.IntegrityError):
            self.target.restore(self.zip)
        self.assertEqual(sql(self.target_db, "SELECT id FROM sessions"), [("local",)])
        self.assertEqual(sql(self.target_db, "SELECT id FROM automations"), [])
        self.assertFalse((self.directory / "target/sessions/keep.json").exists())
        self.assertFalse((self.directory / "target-ws/one").exists())

    def test_file_failure_reports_partial_restore_and_keeps_rollback_snapshot(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "current", "valid", "local")])
        with patch.object(self.target, "_copy_file", side_effect=OSError("synthetic output unavailable")):
            with self.assertRaisesRegex(RuntimeError, "部分数据可能已写入.*恢复前数据库快照"):
                self.target.restore(self.zip)
        self.assertEqual(sql(self.target_db, "SELECT id FROM sessions ORDER BY id"), [("keep",), ("local",)])
        snapshot, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(snapshot, "SELECT id FROM sessions"), [("local",)])
        self.assertTrue(self.zip.is_file())
        self.assertFalse((self.directory / "target/sessions/keep.json").exists())

    def test_empty_legacy_workspace_root_does_not_change_message_text(self):
        body = self.directory / "source/sessions/keep.json"
        path = str(self.directory / "source" / "attachment.txt")
        body.write_text(json.dumps({"message": path, "metadata": {"filePath": path}}), encoding="utf-8")
        self.backup_selected()
        legacy_zip = self.zip.with_name("legacy.zip")
        with zipfile.ZipFile(self.zip) as archive, zipfile.ZipFile(legacy_zip, "w") as legacy:
            for name in archive.namelist():
                data = archive.read(name)
                if name == "backup_manifest.json":
                    manifest = json.loads(data)
                    manifest.pop("selection_version")
                    manifest["source_workspaces_root"] = ""
                    data = json.dumps(manifest).encode()
                legacy.writestr(name, data)
        self.target.restore(legacy_zip)
        restored = json.loads((self.directory / "target/sessions/keep.json").read_text(encoding="utf-8"))
        self.assertEqual(restored["message"], path)
        self.assertEqual(restored["metadata"]["filePath"], str(self.directory / "target/attachment.txt"))

    def test_recycle_failure_preserves_original_zip(self):
        class NoTrash:
            def __init__(self, filename):
                self.filename = filename

            def moveToTrash(self):
                return False

            def errorString(self):
                return "synthetic unsupported trash"

        self.backup_selected()
        with patch("PyQt6.QtCore.QFile", NoTrash):
            self.assertEqual(app.TransparentMacWindow._move_to_recycle_bin(self.zip),
                             (False, "synthetic unsupported trash"))
        self.assertTrue(self.zip.is_file())


class WorkerWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = app.QApplication.instance() or app.QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="wbb_ui_synthetic_")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        cfg = dict(app.DEFAULT_BACKUP_CONFIG, save_root=str(root),
                   workbuddy_dir=str(root / "wb"), workspaces_root=str(root / "ws"))
        with patch.object(app, "load_backup_config", return_value=cfg), \
             patch.object(app, "detect_workbuddy_paths", return_value=("", "", "")), \
             patch.object(app, "save_backup_config"), patch.object(app.QTimer, "singleShot"), \
             patch.object(app.TransparentMacWindow, "setup_tray"):
            self.window = app.TransparentMacWindow()
            self.window.tray_icon = None
        self.addCleanup(self.window.deleteLater)

    def wait_until(self, condition):
        deadline = time.monotonic() + 2
        while not condition() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.005)
        self.assertTrue(condition(), "Qt worker event did not arrive")

    def test_exit_paths_block_while_worker_is_active(self):
        self.window.worker = object()
        dialog = app.ConfirmDialog(self.window)
        with patch.object(app.QApplication, "quit") as quit_app, \
             patch.object(app.AppDialog, "show_warning") as warning, \
             patch.object(app, "save_window_size") as save, \
             patch.object(app, "ConfirmDialog", side_effect=RuntimeError("synthetic dialog error")), \
             patch.object(app.LOG, "handlers", []):
            self.assertFalse(self.window.exit_application())  # tray menu uses this method
            dialog.on_exit()  # title-bar confirmation delegates to the same guard
            self.assertEqual(warning.call_count, 2)
            self.assertEqual(dialog.result(), app.QDialog.DialogCode.Rejected)
            self.window.show_confirm_dialog()  # dialog error must not force exit
            close = QCloseEvent()
            self.window.closeEvent(close)
            self.assertFalse(close.isAccepted())
            quit_app.assert_not_called()
            save.assert_not_called()
            self.window.worker = None
            self.assertTrue(self.window.exit_application())
            quit_app.assert_called_once()
            save.assert_called_once()

    def test_worker_routes_to_operation_tab_until_thread_has_finished(self):
        finish = threading.Event()
        native_exit = threading.Event()

        class SyntheticWorker(app.BackupWorker):
            def run(inner):
                inner.log_signal.emit("synthetic backup")
                inner.progress_signal.emit(2, 4)
                if finish.wait(3):
                    inner.done_signal.emit(True, "backup.zip")
                    native_exit.wait(3)

        worker = SyntheticWorker("backup", self.window.engine)
        try:
            with patch.object(app.AppDialog, "show_success") as result, \
                 patch.object(self.window, "refresh_zip_list") as refresh, \
                 patch.object(self.window, "load_local_sessions") as scan:
                self.window._start_worker(worker)
                self.window.switch_page(1)
                refresh.reset_mock()
                self.wait_until(lambda: self.window.progress_backup.value() == 50)
                self.assertIn("synthetic backup", self.window.log_box_backup.toPlainText())
                self.assertNotIn("synthetic backup", self.window.log_box_restore.toPlainText())
                self.assertNotEqual(self.window.progress_restore.value(), 50)
                finish.set()
                self.wait_until(lambda: result.called)
                self.assertIs(self.window.worker, worker)
                self.assertEqual(self.window.progress_backup.value(), 100)
                self.assertIn("backup.zip", self.window.log_box_backup.toPlainText())
                refresh.assert_not_called()
                scan.assert_called_once()
                native_exit.set()
                self.wait_until(lambda: self.window.worker is None)
        finally:
            finish.set()
            native_exit.set()
            worker.wait(3000)



if __name__ == "__main__":
    unittest.main(verbosity=2)
