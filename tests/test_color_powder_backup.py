import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import backup_color_powder as backup


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def fixture_libsql(self, expected_url, expected_token):
        class Replica:
            def __init__(self, path):
                self.path = path

            def sync(self):
                db = sqlite3.connect(self.path)
                try:
                    db.executescript("""
                        PRAGMA journal_mode=WAL;
                        CREATE TABLE color_powders(id TEXT PRIMARY KEY);
                        CREATE TABLE inventory_movements(id TEXT PRIMARY KEY);
                        CREATE TABLE production_orders(id TEXT PRIMARY KEY);
                        INSERT INTO inventory_movements VALUES ('verified test row');
                    """)
                    db.commit()
                finally:
                    db.close()

            def close(self):
                pass

        def connect(path, *, sync_url, auth_token):
            self.assertEqual((sync_url, auth_token), (expected_url, expected_token))
            return Replica(path)

        return types.SimpleNamespace(connect=connect)

    def test_pull_package_restore_and_drive_receipt(self):
        url, token = "libsql://example-owner.aws-ap-northeast-1.turso.io", "test-read-only"
        with patch.dict(os.environ, {
            "TURSO_DATABASE_URL": url, "TURSO_BACKUP_READ_TOKEN": token,
            "TURSO_AUTH_TOKEN": "should-not-be-selected",
        }), patch.dict("sys.modules", {"libsql": self.fixture_libsql(url, token)}):
            snapshot = backup.export_turso_snapshot(self.root)
        orig_repo = self.root / "fixture-repo"
        orig_repo.mkdir()
        backup.git("-C", orig_repo, "init", "--quiet", "--initial-branch=main")
        (orig_repo / "app.py").write_text("print('fixture')\n")
        backup.git("-C", orig_repo, "add", "app.py")
        backup.git("-C", orig_repo, "-c", "user.name=Backup Test",
                   "-c", "user.email=backup-test@example.invalid", "commit", "-qm", "fixture")
        first_commit = backup.git("-C", orig_repo, "rev-parse", "HEAD", capture=True)
        backup.git("-C", orig_repo, "tag", "fixture-v1")
        backup.git("-C", orig_repo, "branch", "fixture-history")
        (orig_repo / "app.py").write_text("print('new fixture')\n")
        backup.git("-C", orig_repo, "add", "app.py")
        backup.git("-C", orig_repo, "-c", "user.name=Backup Test",
                   "-c", "user.email=backup-test@example.invalid", "commit", "-qm", "second fixture")
        with patch.object(backup, "REPOSITORY", str(orig_repo)):
            archive, commit = backup.build_backup(self.root, snapshot)
        zip_path = backup.write_to_destination(archive, self.root, commit)
        with ZipFile(zip_path) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertCountEqual(bundle.namelist(), [
                "color-powder-app.bundle", backup.TURSO_MEMBER, "backup-info.txt",
            ])
            packed_git = self.root / "restore.bundle"
            packed_git.write_bytes(bundle.read("color-powder-app.bundle"))
            output = self.root / "restore.db"
            output.write_bytes(bundle.read(backup.TURSO_MEMBER))
        clone = self.root / "restored-src"
        backup.git("clone", "--quiet", str(packed_git), str(clone))
        self.assertEqual((clone / "app.py").read_text(), "print('new fixture')\n")
        self.assertEqual(backup.git("-C", clone, "rev-parse", "HEAD", capture=True), commit)
        mirror = self.root / "restored.git"
        backup.git("clone", "--quiet", "--mirror", str(packed_git), str(mirror))
        self.assertEqual(
            backup.git("-C", mirror, "show-ref", capture=True),
            backup.git("-C", orig_repo, "show-ref", capture=True),
        )
        self.assertEqual(
            backup.git("-C", mirror, "show", f"{first_commit}:app.py", capture=True),
            "print('fixture')",
        )
        backup.validate_snapshot(output)
        with sqlite3.connect(output) as db:
            self.assertEqual(db.execute("SELECT id FROM inventory_movements").fetchone()[0], "verified test row")
        def make_receipt(request, **kwargs):
            payload = json.loads(request.data)
            return io.BytesIO(json.dumps({
                "ok": True, "id": "test_file", "name": payload["name"],
                "sha256": payload["sha256"], "size": zip_path.stat().st_size,
            }).encode())
        with patch.object(backup, "urlopen", make_receipt):
            self.assertEqual(backup.upload_to_drive(zip_path, "https://example.invalid", "secret"), "test_file")
        with patch.object(backup, "urlopen", lambda *_args, **_kwargs: io.BytesIO(b'{"ok":true,"id":"test"}')):
            with self.assertRaisesRegex(ValueError, "checksum"):
                backup.upload_to_drive(zip_path, "https://example.invalid", "secret")

    def test_large_zip_stops_before_network(self):
        path = self.root / "oversize.zip"
        path.write_bytes(b"1234")
        with patch.object(backup, "MAX_BACKUP_BYTES", 3), patch.object(backup, "urlopen") as upload:
            with self.assertRaisesRegex(ValueError, "4 bytes; limit 3 bytes"):
                backup.upload_to_drive(path, "https://example.invalid", "secret")
            upload.assert_not_called()

    def test_recognizes_legacy_and_regional_turso_hosts_only(self):
        for url in (
            "libsql://example-owner.turso.io",
            "libsql://example-owner.aws-ap-northeast-1.turso.io",
            "https://example-owner.aws-eu-west-1.turso.io/",
            "libsql://example-owner.eu-west-1.aws.turso.io",
        ):
            with self.subTest(url=url):
                self.assertTrue(backup.valid_turso_backup_url(url))
        for url in (
            "", "https://app.turso.tech/example", "http://example.turso.io",
            "https://example.turso.io.other.invalid", "https://turso.io",
            "libsql://example..turso.io", "libsql://-example.turso.io",
            "libsql://example.turso.io@other.invalid",
            "libsql://example.turso.io:1234", "libsql://example.turso.io/path",
            "libsql://example.turso.io?authToken=example", "libsql://example.turso.io#fragment",
        ):
            with self.subTest(url=url):
                self.assertFalse(backup.valid_turso_backup_url(url))

    def test_empty_or_wrong_database_cannot_be_certified(self):
        path = self.root / "other.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE other(id)")
        with self.assertRaisesRegex(ValueError, "tables"):
            backup.validate_snapshot(path)


if __name__ == "__main__":
    unittest.main()
