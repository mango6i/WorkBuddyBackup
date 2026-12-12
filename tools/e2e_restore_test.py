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

    def damaged_legacy_archive(self, replacement):
        """Model a pre-existing bad backup without requiring today's writer to create one."""
        self.backup_selected()
        old = self.zip.with_name("legacy.zip")
        with zipfile.ZipFile(self.zip) as source, zipfile.ZipFile(old, "w") as dest:
            for member in source.namelist():
                if member == ".workbuddy/sessions/keep.json":
                    if replacement is not None:
                        dest.writestr(member, replacement)
                else:
                    dest.writestr(member, source.read(member))
        return old

    def test_missing_empty_or_invalid_selected_body_cannot_replace_previous_backup(self):
        self.backup_selected()
        previous = self.zip.read_bytes()
        body = self.directory / "source/sessions/keep.json"
        for data in (None, b"", b"{", b"\xff"):
            with self.subTest(data=data):
                if data is None:
                    body.unlink()
                else:
                    body.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "JSON"):
                    self.backup_selected()
                self.assertEqual(self.zip.read_bytes(), previous)
                self.assertEqual(list(self.zip.parent.iterdir()), [self.zip])

    def test_selected_body_checked_as_archived_not_only_before_file_read(self):
        original_write = zipfile.ZipFile.write

        def change_while_writing(archive, filename, arc):
            if arc == ".workbuddy/sessions/keep.json":
                Path(filename).write_bytes(b"{")
            return original_write(archive, filename, arc)

        with patch.object(zipfile.ZipFile, "write", change_while_writing):
            with self.assertRaisesRegex(ValueError, "JSON"):
                self.backup_selected()
        self.assertFalse(self.zip.exists())

    def test_selected_ids_must_match_exact_entries_in_snapshot(self):
        sql(self.db, "UPDATE sessions SET id='Keep' WHERE id='keep'")
        with self.assertRaisesRegex(ValueError, "索引"):
            self.backup_selected()
        self.assertFalse(self.zip.exists())

    def test_selected_body_accepts_bom_and_ignores_unselected_bad_body(self):
        body = self.directory / "source/sessions/keep.json"
        body.write_bytes(b'\xef\xbb\xbf{"message":"ok"}')
        (body.parent / "omit.json").write_bytes(b'{')
        self.source.backup(self.zip, selected_ids=["keep"])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertEqual(archive.read(".workbuddy/sessions/keep.json"), body.read_bytes())
            self.assertFalse(any(name.startswith("workspaces/") for name in archive.namelist()))

    def test_unrelated_project_or_missing_directory_not_restored(self):
        self.source.backup(self.zip)
        create_db(self.target_db, [("local", "old", "keep", "local")])
        before = self.target_db.read_bytes()
        for name in ("two", "absent"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "工作空间"):
                    self.target.restore(self.zip, selected_ids=["keep"], selected_ws=[name])
                self.assert_preflight_kept_target(before)
                self.assertFalse((self.directory / "target-ws" / name).exists())

    def test_explicit_session_selection_does_not_expand_to_manifest_projects(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "keep", "local")])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "清单"):
            self.target.restore(self.zip, selected_ids=["omit"])
        self.assert_preflight_kept_target(before)
        self.assertTrue(self.target.restore(self.zip, selected_ids=["keep"]))
        self.assertTrue((self.directory / "target/sessions/keep.json").exists())
        self.assertFalse((self.directory / "target-ws/one").exists())

    def test_stale_session_project_mapping_is_rechecked_before_archive_publication(self):
        sql(self.db, "UPDATE sessions SET cwd=? WHERE id='keep'", (str(self.directory / "other/one"),))
        with self.assertRaisesRegex(ValueError, "工作空间"):
            self.backup_selected()
        self.assertFalse(self.zip.exists())

    def test_selected_empty_workspace_is_not_reported_as_backed_up(self):
        (self.directory / "source-ws/one/file.txt").unlink()
        with self.assertRaisesRegex(ValueError, "工作空间"):
            self.backup_selected()
        self.assertFalse(self.zip.exists())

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
        engine.backup(self.zip, selected_ids=["keep"], selected_ws=["one"])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertFalse(any("retained.zip" in name or ".bak." in name for name in archive.namelist()))

    def test_fresh_scoped_target_must_be_initialized_no_db_seed(self):
        self.backup_selected()
        with self.assertRaisesRegex(ValueError, "先启动并登录同一账号"):
            self.target.restore(self.zip)
        self.assertFalse(self.target_db.exists())
        self.assertFalse((self.directory / "target/sessions/keep.json").exists())
        self.assertFalse((self.directory / "target-ws/one").exists())

    def test_full_archive_can_restore_into_fresh_target_only(self):
        self.source.backup(self.zip)
        with self.assertRaisesRegex(ValueError, "未明确选中恢复范围"):
            self.target.restore(self.zip)
        self.assertTrue(self.target.restore(self.zip, full_restore=True))
        self.assertEqual(sql(self.target_db, "SELECT id,user_id,cwd FROM sessions ORDER BY id"),
                         [("keep", "old", str(self.directory / "target-ws" / "one")),
                          ("omit", "old", str(self.directory / "target-ws" / "two"))])
        self.assertEqual(sql(self.target_db, "SELECT id FROM automations"), [("source-job",)])
        self.assertTrue((self.directory / "target/sessions/keep.json").is_file())
        self.assertTrue((self.directory / "target/sessions/omit.json").exists())
        self.assertTrue((self.directory / "target-ws/one/file.txt").is_file())
        self.assertTrue((self.directory / "target-ws/two").exists())
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "整库恢复只支持目标没有"):
            self.target.restore(self.zip, full_restore=True)
        self.assertEqual(self.target_db.read_bytes(), before)

    def test_same_account_scoped_restore_does_not_modify_unrelated_tables_or_rows(self):
        sql(self.db, "CREATE TABLE settings (id TEXT PRIMARY KEY, value TEXT)")
        sql(self.db, "INSERT INTO settings VALUES ('prefs','archived')")
        self.backup_selected()
        kept_path = str(self.directory / "source-ws" / "unrelated")
        create_db(self.target_db, [("local", "old", "local", "local"),
                                   ("unrelated", "old", "preserve", kept_path)])
        sql(self.target_db, "ALTER TABLE automations ADD COLUMN action TEXT")
        sql(self.target_db, "INSERT INTO automations VALUES (?,?,?)", ("source-job", "old", "do not overwrite"))
        sql(self.target_db, "INSERT INTO workspaces VALUES (?)", (kept_path,))
        sql(self.target_db, "CREATE TABLE settings (id TEXT PRIMARY KEY, value TEXT)")
        sql(self.target_db, "INSERT INTO settings VALUES ('prefs','local')")
        self.assertTrue(self.target.restore(self.zip, selected_ids=["keep"], selected_ws=[]))
        self.assertEqual(sql(self.target_db, "SELECT id,user_id,cwd FROM sessions ORDER BY id"),
                         [("keep", "old", str(self.directory / "target-ws" / "one")),
                          ("local", "old", "local"), ("unrelated", "old", kept_path)])
        self.assertEqual(sql(self.target_db, "SELECT * FROM automations"),
                         [("source-job", "old", "do not overwrite")])
        self.assertEqual(sql(self.target_db, "SELECT * FROM workspaces"), [(kept_path,)])
        self.assertEqual(sql(self.target_db, "SELECT * FROM settings"), [("prefs", "local")])
        self.assertFalse((self.directory / "target-ws" / "one").exists())
        rollback, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(rollback, "SELECT count(*) FROM sessions"), [(2,)])

    def assert_preflight_kept_target(self, before, *, expected_body=None):
        self.assertEqual(self.target_db.read_bytes(), before)
        self.assertEqual(list(self.target_db.parent.glob("workbuddy.db.bak.*")), [])
        body = self.directory / "target/sessions/keep.json"
        if expected_body is None:
            self.assertFalse(body.exists())
        else:
            self.assertEqual(body.read_bytes(), expected_body)
        self.assertFalse((self.directory / "target-ws/one").exists())

    def test_account_mismatch_does_not_change_target(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "other", "keep", "local")])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "不会转移对话归属"):
            self.target.restore(self.zip)
        self.assert_preflight_kept_target(before)

    def test_multiple_target_accounts_not_guessed(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "keep", "local")])
        sql(self.target_db, "INSERT INTO automations VALUES ('other-job','other')")
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "目标数据库存在多个账号"):
            self.target.restore(self.zip)
        self.assert_preflight_kept_target(before)

    def test_mixed_selected_source_accounts_not_imported(self):
        sql(self.db, "UPDATE sessions SET user_id='other' WHERE id='omit'")
        self.source.backup(self.zip, selected_ids=["keep", "omit"], selected_ws=[])
        create_db(self.target_db, [])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "所选对话属于多个账号"):
            self.target.restore(self.zip)
        self.assert_preflight_kept_target(before)

    def test_missing_selected_body_does_not_write(self):
        damaged = self.damaged_legacy_archive(None)
        create_db(self.target_db, [("local", "old", "keep", "local")])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "缺少本工具支持的独立 JSON 正文"):
            self.target.restore(damaged)
        self.assert_preflight_kept_target(before)

    def test_malformed_selected_body_does_not_write(self):
        damaged = self.damaged_legacy_archive(b"{invalid syntactic JSON")
        create_db(self.target_db, [("local", "old", "keep", "local")])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "无法读取的独立 JSON 正文"):
            self.target.restore(damaged)
        self.assert_preflight_kept_target(before)

    def test_same_id_row_conflict_does_not_write(self):
        self.backup_selected()
        create_db(self.target_db, [("keep", "old", "different newer title", "local")])
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "同 ID 数据库记录冲突"):
            self.target.restore(self.zip)
        self.assert_preflight_kept_target(before)

    def test_same_id_body_conflict_does_not_write(self):
        self.backup_selected()
        path = str(self.directory / "target-ws/one")
        create_db(self.target_db, [("keep", "old", "selected", path)])
        previous = b'{"message":"existing newer body"}'
        (self.directory / "target/sessions/keep.json").write_bytes(previous)
        before = self.target_db.read_bytes()
        with self.assertRaisesRegex(ValueError, "同 ID 正文冲突"):
            self.target.restore(self.zip)
        self.assert_preflight_kept_target(before, expected_body=previous)

    def test_same_id_identical_record_and_body_not_replaced(self):
        self.backup_selected()
        create_db(self.target_db, [("keep", "old", "selected", str(self.directory / "target-ws/one"))])
        previous = (self.directory / "source/sessions/keep.json").read_bytes()
        (self.directory / "target/sessions/keep.json").write_bytes(previous)
        before = self.target_db.read_bytes()
        with patch.object(self.target, "_copy_file") as copy:
            self.target.restore(self.zip, selected_ids=["keep"], selected_ws=[])
        copy.assert_not_called()
        self.assert_preflight_kept_target(before, expected_body=previous)

    def test_incompatible_target_rolls_back_database_and_does_not_copy_files(self):
        sql(self.db, "UPDATE sessions SET title='blocked' WHERE id='keep'")
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "valid", "local")], forbidden_title="blocked")
        with self.assertRaises(sqlite3.IntegrityError):
            self.target.restore(self.zip)
        self.assertEqual(sql(self.target_db, "SELECT id FROM sessions"), [("local",)])
        self.assertEqual(sql(self.target_db, "SELECT id FROM automations"), [])
        self.assertFalse((self.directory / "target/sessions/keep.json").exists())
        self.assertFalse((self.directory / "target-ws/one").exists())

    def test_file_failure_reports_partial_restore_and_keeps_rollback_snapshot(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "valid", "local")])
        with patch.object(self.target, "_copy_file", side_effect=OSError("synthetic output unavailable")):
            with self.assertRaisesRegex(RuntimeError, "部分数据可能已写入.*恢复前数据库快照"):
                self.target.restore(self.zip)
        self.assertEqual(sql(self.target_db, "SELECT id FROM sessions ORDER BY id"), [("keep",), ("local",)])
        snapshot, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(snapshot, "SELECT id FROM sessions"), [("local",)])
        self.assertTrue(self.zip.is_file())
        self.assertFalse((self.directory / "target/sessions/keep.json").exists())

    def test_body_appearing_after_db_preflight_is_not_overwritten(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "valid", "local")])
        destination = self.directory / "target/sessions/keep.json"
        previous = b'{"message":"body created after preflight"}'
        copy = self.target._copy_file

        def interleave(src, dst, **kwargs):
            self.assertFalse(dst.exists())
            dst.write_bytes(previous)
            return copy(src, dst, **kwargs)

        with patch.object(self.target, "_copy_file", side_effect=interleave):
            with self.assertRaisesRegex(RuntimeError, "未覆盖原文件.*部分数据可能已写入.*数据库快照"):
                self.target.restore(self.zip)
        self.assertEqual(destination.read_bytes(), previous)
        snapshot, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(snapshot, "SELECT id FROM sessions"), [("local",)])

    def test_link_unsupported_stops_without_falling_back_to_replace(self):
        self.backup_selected()
        create_db(self.target_db, [("local", "old", "valid", "local")])
        destination = self.directory / "target/sessions/keep.json"
        with patch.object(app.os, "link", side_effect=OSError("synthetic unsupported hardlink")):
            with self.assertRaisesRegex(RuntimeError, "未尝试覆盖.*数据库快照"):
                self.target.restore(self.zip)
        self.assertFalse(destination.exists())
        snapshot, = self.target_db.parent.glob("workbuddy.db.bak.*")
        self.assertEqual(sql(snapshot, "SELECT id FROM sessions"), [("local",)])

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
        create_db(self.target_db, [])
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

    def test_outside_or_neighbor_same_named_folder_is_not_selected(self):
        window = self.window
        ws = Path(window.engine.ws_root)
        wb = Path(window.engine.wb_dir)
        (ws / "same").mkdir(parents=True)
        (ws / "same/fixture.txt").write_bytes(b"unrelated")
        (wb / "sessions").mkdir(parents=True)
        (wb / "sessions/keep.json").write_bytes(b'{"message":"selected"}')
        other = str(ws.parent / "elsewhere/same")
        create_db(wb / "workbuddy.db", [("keep", "old", "selected", other)])
        for cwd in (other, str(ws.parent / "WorkBuddy/same"), str(ws.parent / "ws-other/same"),
                    str(ws / ".." / "elsewhere/same"), "same"):
            with self.subTest(cwd=cwd):
                window._fill_tree(window.tree_backup, [dict(id="keep", cwd=cwd, title="test")])
                self.assertEqual(window._ws_names_for(window.tree_backup), [])
        window.load_local_sessions()
        archive = ws.parent / "backup.zip"
        window.engine.backup(archive, selected_ids=window._checked_ids(window.tree_backup),
                             selected_ws=window._ws_names_for(window.tree_backup))
        with zipfile.ZipFile(archive) as zf:
            self.assertNotIn("workspaces/same/fixture.txt", zf.namelist())

    def test_restore_does_not_map_external_cwd_to_unrelated_archive_project(self):
        window = self.window
        ws = Path(window.engine.ws_root)
        wb = Path(window.engine.wb_dir)
        src_wb, src_ws = ws.parent / "source", ws.parent / "projects"
        (src_ws / "same").mkdir(parents=True)
        (src_ws / "same/fixture.txt").write_bytes(b"unrelated")
        (src_wb / "sessions").mkdir(parents=True)
        (src_wb / "sessions/keep.json").write_bytes(b'{"message":"selected"}')
        create_db(src_wb / "workbuddy.db", [
            ("keep", "old", "selected", str(ws.parent / "elsewhere/same"))])
        source = app.BackupEngine(dict(workbuddy_dir=str(src_wb), workspaces_root=str(src_ws),
                                       save_root=str(ws.parent / "out")))
        archive = ws.parent / "full.zip"
        source.backup(archive)
        wb.mkdir()
        create_db(wb / "workbuddy.db", [("local", "old", "preserved", "local")])
        (ws / "same").mkdir(parents=True)
        local = ws / "same/fixture.txt"
        local.write_bytes(b"newer local data")
        window.load_backup_zip(str(archive))
        window.engine.restore(archive, selected_ids=window._checked_ids(window.tree_restore),
                              selected_ws=window._ws_names_for(window.tree_restore))
        self.assertEqual(local.read_bytes(), b"newer local data")
        self.assertEqual(window._ws_names_for(window.tree_restore), [])

    def test_nested_project_survives_move_to_different_root_without_source_access(self):
        window = self.window
        ws = Path(window.engine.ws_root)
        wb = Path(window.engine.wb_dir)
        (ws / "project/nested").mkdir(parents=True)
        (ws / "project/nested/file.txt").write_bytes(b"selected")
        (wb / "sessions").mkdir(parents=True)
        (wb / "sessions/keep.json").write_bytes(b'{"message":"selected"}')
        create_db(wb / "workbuddy.db", [
            ("keep", "old", "selected", str(ws / "project/nested"))])
        window.load_local_sessions()
        self.assertEqual(window._ws_names_for(window.tree_backup), ["project"])
        archive = ws.parent / "backup.zip"
        window.engine.backup(archive, selected_ids=window._checked_ids(window.tree_backup),
                             selected_ws=window._ws_names_for(window.tree_backup))
        ws.rename(ws.parent / "no-longer-mounted")
        dest_wb = ws.parent / "dest-wb"
        dest_ws = ws.parent / "different-root"
        dest_wb.mkdir()
        create_db(dest_wb / "workbuddy.db", [])
        window.engine = app.BackupEngine(dict(workbuddy_dir=str(dest_wb), workspaces_root=str(dest_ws),
                                              save_root=str(ws.parent / "out")))
        window.load_backup_zip(str(archive))
        self.assertEqual(window._ws_names_for(window.tree_restore), ["project"])
        window.engine.restore(archive, selected_ids=window._checked_ids(window.tree_restore),
                              selected_ws=window._ws_names_for(window.tree_restore))
        self.assertEqual((dest_ws / "project/nested/file.txt").read_bytes(), b"selected")
        self.assertEqual(sql(dest_wb / "workbuddy.db", "SELECT cwd FROM sessions"),
                         [(str(dest_ws / "project/nested"),)])

    def test_historical_root_is_lexical_and_requires_archive_project(self):
        window = self.window
        root = Path(window.engine.ws_root).parent
        db = root / "catalog.db"
        source_root = r"Q:\OldUser\CustomProjects"
        rows = [
            ("in", "old", "nested", r"q:\OldUser\CustomProjects\one\subfolder"),
            ("outside", "old", "outside", r"Q:\OldUser\Elsewhere\two"),
            ("near", "old", "near", r"Q:\OldUser\CustomProjects-other\two"),
            ("absent", "old", "missing", source_root + r"\absent"),
            ("excluded", "old", "excluded", source_root + r"\two"),
        ]
        create_db(db, rows)
        for recorded, expected in ((source_root, ["one"]), ("", []), ("relative", [])):
            with self.subTest(root=recorded):
                archive = root / "archive.zip"
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr("backup_manifest.json", json.dumps({
                        "source_workspaces_root": recorded, "selection_version": 2,
                        "selected_workspaces": ["one", "absent"]}))
                    zf.write(db, ".workbuddy/workbuddy.db")
                    zf.writestr("workspaces/one/file.txt", "one")
                    zf.writestr("workspaces/two/file.txt", "two")
                with patch.object(app, "scan_local_workspaces", side_effect=AssertionError("disk lookup")):
                    window.load_backup_zip(str(archive))
                    self.assertEqual(window._ws_names_for(window.tree_restore), expected)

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
