import contextlib
import datetime
import io
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

from database import (
    BUSY_TIMEOUT_MS,
    SCHEMA_VERSION,
    Database,
    _now,
    parse_timestamp,
)
from peb import ProjEB
from tests.helpers import write_ini


def _create_legacy_v0_db(db_path, with_sample_data=True):
    """Create a v0 (user_version=0) SQLite database without v1 constraints."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE notebooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT,
                created_at TIMESTAMP NOT NULL,
                status TEXT DEFAULT 'active'
            );
            CREATE TABLE entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notebook_id INTEGER,
                title TEXT NOT NULL,
                content TEXT,
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY (notebook_id) REFERENCES notebooks (id),
                UNIQUE(notebook_id, title)
            );
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER,
                content TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY (entry_id) REFERENCES entries (id)
            );
            CREATE TABLE tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT
            );
            CREATE TABLE attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                entry_id INTEGER,
                note_id INTEGER,
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY (entry_id) REFERENCES entries (id),
                FOREIGN KEY (note_id) REFERENCES notes (id)
            );
            CREATE TABLE entry_tags (
                entry_id INTEGER,
                tag_id INTEGER,
                FOREIGN KEY (entry_id) REFERENCES entries (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (entry_id, tag_id)
            );
            CREATE TABLE note_tags (
                note_id INTEGER,
                tag_id INTEGER,
                FOREIGN KEY (note_id) REFERENCES notes (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (note_id, tag_id)
            );
            PRAGMA user_version = 0;
            """
        )
        if with_sample_data:
            conn.execute(
                "INSERT INTO notebooks(id, name, description, created_at, "
                "status) VALUES(1, 'LegacyNB', 'Old desc', "
                "'2025-01-15 09:30:00.123456', 'active')"
            )
            conn.execute(
                "INSERT INTO entries(id, notebook_id, title, content, "
                "created_at) VALUES(1, 1, 'LegacyEntry', 'Body', "
                "'2025-01-15 10:00:00')"
            )
            conn.execute(
                "INSERT INTO notes(id, entry_id, content, created_at) "
                "VALUES(1, 1, 'LegacyNote', '2025-01-15 10:05:00')"
            )
            conn.execute(
                "INSERT INTO tags(id, name, description) "
                "VALUES(1, 'legacy', 'old tag')"
            )
            conn.execute(
                "INSERT INTO entry_tags(entry_id, tag_id) VALUES(1, 1)"
            )
            conn.execute(
                "INSERT INTO note_tags(note_id, tag_id) VALUES(1, 1)"
            )
            conn.execute(
                "INSERT INTO attachments(id, original_name, stored_name, "
                "entry_id, note_id, created_at) "
                "VALUES(1, 'a.txt', 'uuid-a.txt', 1, NULL, "
                "'2025-01-15 10:01:00')"
            )
        conn.commit()
    finally:
        conn.close()


class TestProjEBMigrationsAndConstraints(unittest.TestCase):
    """Schema migrations, enforced FKs, busy_timeout, and UTC chronology."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='projeb_mig_')
        self.base_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_fresh_db_pragmas_and_v1_constraints(self):
        """Fresh DB enables foreign_keys, busy_timeout, user_version."""
        db_path = self.base_dir / 'fresh.db'
        with Database(str(db_path)) as db:
            fk = db.conn.execute("PRAGMA foreign_keys").fetchone()[0]
            bt = db.conn.execute("PRAGMA busy_timeout").fetchone()[0]
            uv = db.conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(fk, 1)
            self.assertEqual(bt, BUSY_TIMEOUT_MS)
            self.assertEqual(uv, SCHEMA_VERSION)

            with self.assertRaises(sqlite3.IntegrityError):
                db.conn.execute(
                    "INSERT INTO entries(notebook_id, title, content, "
                    "created_at) VALUES(NULL, 'NoNB', 'c', ?)",
                    (_now(),),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.conn.execute(
                    "INSERT INTO entries(notebook_id, title, content, "
                    "created_at) VALUES(999, 'DanglingNB', 'c', ?)",
                    (_now(),),
                )

            nb_id = db.create_notebook('NB', 'd')
            entry_id = db.create_entry(nb_id, 'E1', 'body')
            note_id = db.create_note(entry_id, 'note')

            with self.assertRaises(sqlite3.IntegrityError):
                db.conn.execute(
                    "INSERT INTO notes(entry_id, content, created_at) "
                    "VALUES(NULL, 'Orphan', ?)",
                    (_now(),),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.conn.execute(
                    "INSERT INTO attachments(original_name, stored_name, "
                    "entry_id, note_id, created_at) "
                    "VALUES('x.txt', 'u.txt', NULL, NULL, ?)",
                    (_now(),),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.conn.execute(
                    "INSERT INTO attachments(original_name, stored_name, "
                    "entry_id, note_id, created_at) "
                    "VALUES('x.txt', 'u.txt', ?, ?, ?)",
                    (entry_id, note_id, _now()),
                )

    def test_legacy_v0_migration_creates_backup_and_preserves_data(self):
        """Legacy v0 DB migrates to v1 with pre-migration backup on stderr."""
        db_path = self.base_dir / 'legacy.db'
        bak_dir = self.base_dir / 'backups'
        att_dir = self.base_dir / 'attachments'
        _create_legacy_v0_db(db_path, with_sample_data=True)

        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            db = Database(
                str(db_path),
                attachments_dir=str(att_dir),
                backup_dir=str(bak_dir),
            )
            try:
                self.assertEqual(
                    db.conn.execute("PRAGMA user_version").fetchone()[0],
                    SCHEMA_VERSION,
                )
                self.assertEqual(
                    db.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
                )
                entries = db.get_entries()
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0][2], 'LegacyEntry')
                self.assertEqual(entries[0][4], '2025-01-15 10:00:00')
                self.assertIsNone(entries[0][5])

                notes = db.get_notes(1)
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0][2], 'LegacyNote')
                self.assertIsNone(notes[0][4])

                self.assertEqual(len(db.get_attachments(entry_id=1)), 1)
                self.assertEqual(len(db.get_entry_tags(1)), 1)
                self.assertEqual(len(db.get_note_tags(1)), 1)

                with self.assertRaises(sqlite3.IntegrityError):
                    db.conn.execute(
                        "INSERT INTO entries(notebook_id, title, content, "
                        "created_at) VALUES(NULL, 'Bad', 'c', ?)",
                        (_now(),),
                    )
            finally:
                db.close()

        self.assertEqual(out.getvalue(), '')
        self.assertIn('Pre-migration database backup created:', err.getvalue())
        backups = list(bak_dir.glob('legacy_pre_migration_v0_to_v2_*.db'))
        self.assertEqual(len(backups), 1)
        bak_conn = sqlite3.connect(str(backups[0]))
        try:
            self.assertEqual(
                bak_conn.execute("PRAGMA user_version").fetchone()[0], 0
            )
        finally:
            bak_conn.close()

    def test_legacy_v0_orphan_fk_refuses_migration_without_data_loss(self):
        """Orphan FK rows in v0 DB block migration and preserve all rows."""
        db_path = self.base_dir / 'orphan.db'
        bak_dir = self.base_dir / 'backups'
        _create_legacy_v0_db(db_path, with_sample_data=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO entries(id, notebook_id, title, content, "
                "created_at) VALUES(99, 999, 'OrphanEntry', 'keep me', "
                "'2025-01-16 00:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            Database(str(db_path), backup_dir=str(bak_dir))
        self.assertIn('Cannot migrate database', str(ctx.exception))
        self.assertIn('entries', str(ctx.exception))
        self.assertFalse(bak_dir.exists() and list(bak_dir.iterdir()))

        chk = sqlite3.connect(str(db_path))
        try:
            self.assertEqual(
                chk.execute("PRAGMA user_version").fetchone()[0], 0
            )
            row = chk.execute(
                "SELECT title FROM entries WHERE id = 99"
            ).fetchone()
            self.assertEqual(row, ('OrphanEntry',))
        finally:
            chk.close()

    def test_future_schema_version_is_rejected(self):
        """Opening a DB with user_version > SCHEMA_VERSION raises error."""
        db_path = self.base_dir / 'future.db'
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
        finally:
            conn.close()

        with self.assertRaises(RuntimeError) as ctx:
            Database(str(db_path))
        self.assertIn('newer than supported version', str(ctx.exception))

        cfg = write_ini(
            self.base_dir / 'future.ini',
            db_file=str(db_path),
            att_dir=str(self.base_dir / 'att'),
            bak_dir=str(self.base_dir / 'bak'),
            exp_dir=str(self.base_dir / 'exp'),
        )
        orig = os.environ.get('PROJEB_CONFIG')
        os.environ['PROJEB_CONFIG'] = str(cfg)
        try:
            with self.assertRaises(RuntimeError) as peb_ctx:
                ProjEB(api_mode=True)
            self.assertIn(
                'newer than supported version', str(peb_ctx.exception)
            )
        finally:
            if orig is None:
                os.environ.pop('PROJEB_CONFIG', None)
            else:
                os.environ['PROJEB_CONFIG'] = orig

    def test_utc_now_and_parse_timestamp(self):
        """_now emits UTC '...Z'; parse_timestamp accepts UTC & legacy."""
        ts = _now()
        self.assertRegex(
            ts, r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$'
        )
        parsed_utc = parse_timestamp(ts)
        self.assertEqual(parsed_utc.tzinfo, datetime.timezone.utc)

        self.assertEqual(
            parse_timestamp('2025-04-01T12:00:00.5z').tzinfo,
            datetime.timezone.utc,
        )
        self.assertIsNotNone(
            parse_timestamp('2025-04-01T12:00:00+08:00').tzinfo
        )
        self.assertIsNone(
            parse_timestamp('2025-04-01 12:00:00.123456').tzinfo
        )
        self.assertEqual(
            parse_timestamp('2025-04-01'),
            datetime.datetime(2025, 4, 1, 0, 0),
        )
        for bad in (None, '', '   ', 123, 'not-a-timestamp', '2025-13-45'):
            with self.assertRaises(ValueError):
                parse_timestamp(bad)

    def test_pre_migration_backup_failure_aborts_and_cleans_temp_files(self):
        """Unwritable backup_dir or backup error aborts without temp files."""
        db_path = self.base_dir / 'bak_fail.db'
        _create_legacy_v0_db(db_path, with_sample_data=True)
        blocker = self.base_dir / 'not_a_dir.txt'
        blocker.write_text('file', encoding='utf-8')

        with self.assertRaises(OSError):
            Database(str(db_path), backup_dir=str(blocker / 'nested'))

        bak_dir = self.base_dir / 'bak_err_dir'
        bak_dir.mkdir()
        real_connect = sqlite3.connect

        class _FailBackupConn:
            def __init__(self, inner):
                self._inner = inner

            def backup(self, _dst):
                raise sqlite3.Error('simulated backup failure')

            def __getattr__(self, name):
                return getattr(self._inner, name)

        def _connect_proxy(path, *a, **kw):
            raw = real_connect(path, *a, **kw)
            if str(path) == str(db_path):
                return _FailBackupConn(raw)
            return raw

        with mock.patch(
            'database.sqlite3.connect', side_effect=_connect_proxy
        ):
            with self.assertRaises(sqlite3.Error):
                Database(str(db_path), backup_dir=str(bak_dir))

        self.assertEqual(list(bak_dir.glob('.projeb_migbak_*.tmp')), [])
        chk = sqlite3.connect(str(db_path))
        try:
            self.assertEqual(
                chk.execute("PRAGMA user_version").fetchone()[0], 0
            )
        finally:
            chk.close()

    def test_legacy_v0_integrity_checks_all_tables(self):
        """Every legacy v0 FK/NULL/CHECK violation blocks migration cleanly."""
        cases = (
            (
                'entry_null_nb',
                "INSERT INTO entries(id, notebook_id, title, content, "
                "created_at) VALUES(10, NULL, 'NullNB', 'c', "
                "'2025-01-01 00:00:00')",
                'entries',
            ),
            (
                'note_null_entry',
                "INSERT INTO notes(id, entry_id, content, created_at) "
                "VALUES(10, NULL, 'NullEntry', '2025-01-01 00:00:00')",
                'notes',
            ),
            (
                'note_orphan_entry',
                "INSERT INTO notes(id, entry_id, content, created_at) "
                "VALUES(10, 999, 'OrphanNote', '2025-01-01 00:00:00')",
                'notes',
            ),
            (
                'att_both_null',
                "INSERT INTO attachments(id, original_name, stored_name, "
                "entry_id, note_id, created_at) "
                "VALUES(10, 'a.txt', 'u.txt', NULL, NULL, "
                "'2025-01-01 00:00:00')",
                'attachments',
            ),
            (
                'att_both_set',
                "INSERT INTO attachments(id, original_name, stored_name, "
                "entry_id, note_id, created_at) "
                "VALUES(10, 'a.txt', 'u.txt', 1, 1, '2025-01-01 00:00:00')",
                'attachments',
            ),
            (
                'att_orphan_entry',
                "INSERT INTO attachments(id, original_name, stored_name, "
                "entry_id, note_id, created_at) "
                "VALUES(10, 'a.txt', 'u.txt', 999, NULL, "
                "'2025-01-01 00:00:00')",
                'attachments',
            ),
            (
                'att_orphan_note',
                "INSERT INTO attachments(id, original_name, stored_name, "
                "entry_id, note_id, created_at) "
                "VALUES(10, 'a.txt', 'u.txt', NULL, 999, "
                "'2025-01-01 00:00:00')",
                'attachments',
            ),
            (
                'entry_tags_orphan',
                "INSERT INTO entry_tags(entry_id, tag_id) VALUES(999, 1)",
                'entry_tags',
            ),
            (
                'note_tags_orphan',
                "INSERT INTO note_tags(note_id, tag_id) VALUES(1, 999)",
                'note_tags',
            ),
        )
        for label, bad_sql, expected_table in cases:
            with self.subTest(case=label):
                db_path = self.base_dir / f'bad_{label}.db'
                _create_legacy_v0_db(db_path, with_sample_data=True)
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute(bad_sql)
                    conn.commit()
                finally:
                    conn.close()

                with self.assertRaises(sqlite3.IntegrityError) as ctx:
                    Database(str(db_path))
                self.assertIn('Cannot migrate database', str(ctx.exception))
                self.assertIn(expected_table, str(ctx.exception))

                chk = sqlite3.connect(str(db_path))
                try:
                    self.assertEqual(
                        chk.execute("PRAGMA user_version").fetchone()[0], 0
                    )
                finally:
                    chk.close()

    def test_mid_migration_error_rolls_back_and_restores_foreign_keys(self):
        """Mid-migration SQL error rolls back and restores foreign_keys=ON."""
        db_path = self.base_dir / 'mid_fail.db'
        bak_dir = self.base_dir / 'mid_bak'
        _create_legacy_v0_db(db_path, with_sample_data=True)
        # Pre-create entries_v1 so CREATE TABLE entries_v1 fails mid-txn
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("CREATE TABLE entries_v1 (id INTEGER)")
            conn.commit()
        finally:
            conn.close()

        db = Database.__new__(Database)
        db.db_file = str(db_path)
        db.attachments_dir = None
        db.backup_dir = bak_dir
        db.conn = None
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.create_database()
            self.assertEqual(
                db.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )
            self.assertEqual(
                db.conn.execute("PRAGMA user_version").fetchone()[0], 0
            )
            rows = db.conn.execute("SELECT title FROM entries").fetchall()
            self.assertEqual(rows, [('LegacyEntry',)])
        finally:
            db.close()

    def test_connect_closes_handle_if_pragma_fails(self):
        """If PRAGMA setup fails in connect(), opened handle is closed."""
        fake_conn = mock.MagicMock()
        fake_conn.execute.side_effect = sqlite3.Error('pragma boom')
        db = Database.__new__(Database)
        db.db_file = ':memory:'
        db.attachments_dir = None
        db.backup_dir = None
        db.conn = None

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch('database.sqlite3.connect', return_value=fake_conn):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(
                err
            ):
                self.assertIsNone(db.connect())

        fake_conn.close.assert_called_once()
        self.assertIsNone(db.conn)
        self.assertEqual(out.getvalue(), '')
        self.assertIn('pragma boom', err.getvalue())
