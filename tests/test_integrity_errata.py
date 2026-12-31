import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from database import (
    SCHEMA_VERSION,
    Database,
    _now,
    _validate_import_payload,
)
from peb import ProjEB
from tests.helpers import Args, ProjEBCLITestCase, ProjEBTestCase, write_ini


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _create_v1_db(db_path, att_dir):
    """Create a v1 (user_version=1) database with one legacy attachment."""
    att_dir.mkdir(parents=True, exist_ok=True)
    stored_name = 'legacy-uuid.txt'
    (att_dir / stored_name).write_bytes(b'legacy payload')
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE notebooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT,
                created_at TIMESTAMP NOT NULL,
                status TEXT DEFAULT 'active'
            );
            CREATE TABLE entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notebook_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT,
                created_at TIMESTAMP NOT NULL,
                author TEXT,
                FOREIGN KEY (notebook_id) REFERENCES notebooks (id),
                UNIQUE(notebook_id, title)
            );
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL,
                author TEXT,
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
                FOREIGN KEY (note_id) REFERENCES notes (id),
                CHECK ((entry_id IS NOT NULL) != (note_id IS NOT NULL))
            );
            CREATE TABLE entry_tags (
                entry_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                FOREIGN KEY (entry_id) REFERENCES entries (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (entry_id, tag_id)
            );
            CREATE TABLE note_tags (
                note_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                FOREIGN KEY (note_id) REFERENCES notes (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (note_id, tag_id)
            );
            PRAGMA user_version = 1;
            """
        )
        now = _now()
        conn.execute(
            "INSERT INTO notebooks(id, name, description, created_at, status) "
            "VALUES(1, 'V1NB', 'desc', ?, 'active')",
            (now,),
        )
        conn.execute(
            "INSERT INTO entries(id, notebook_id, title, content, created_at, "
            "author) VALUES(1, 1, 'V1Entry', 'body', ?, 'Ada')",
            (now,),
        )
        conn.execute(
            "INSERT INTO notes(id, entry_id, content, created_at, author) "
            "VALUES(1, 1, 'V1Note', ?, 'Ada')",
            (now,),
        )
        conn.execute(
            "INSERT INTO attachments(id, original_name, stored_name, "
            "entry_id, note_id, created_at) "
            "VALUES(1, 'legacy.txt', ?, 1, NULL, ?)",
            (stored_name, now),
        )
        conn.commit()
    finally:
        conn.close()


class TestIntegrityAndErrata(ProjEBTestCase):
    """Step 12: SHA-256 checksums, verify, errata notes, and entry links."""

    def test_v2_schema_constraints_and_indexes(self):
        """Fresh v2 DB has user_version=2, constraints, and new indexes."""
        uv = self.peb.db.conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(uv, 2)
        self.assertEqual(SCHEMA_VERSION, 2)

        idx_rows = self.peb.db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        idx_names = {r[0] for r in idx_rows}
        self.assertIn('idx_notes_supersedes_note_id', idx_names)
        self.assertIn('idx_entry_links_source_entry_id', idx_names)
        self.assertIn('idx_entry_links_target_entry_id', idx_names)

        nb_id = self.make_notebook('NB')
        e1 = self.make_entry(notebook_id=nb_id, title='E1')
        with self.assertRaises(sqlite3.IntegrityError):
            self.peb.db.conn.execute(
                "INSERT INTO entry_links(source_entry_id, target_entry_id, "
                "link_type, created_at) VALUES(?, ?, 'related', ?)",
                (e1, e1, _now()),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.peb.db.conn.execute(
                "INSERT INTO notes(entry_id, content, created_at, "
                "supersedes_note_id) VALUES(?, 'bad', ?, 9999)",
                (e1, _now()),
            )

    def test_v1_to_v2_migration_and_strict_verify_backfill(self):
        """v1->v2 migrates; NULL sha256 fails verify until backfilled."""
        with tempfile.TemporaryDirectory(prefix='projeb_v1mig_') as tmp:
            base = Path(tmp)
            db_path = base / 'v1.db'
            att_dir = base / 'attachments'
            bak_dir = base / 'backups'
            exp_dir = base / 'exports'
            exp_dir.mkdir(parents=True, exist_ok=True)
            _create_v1_db(db_path, att_dir)
            cfg = write_ini(
                base / 'cfg.ini',
                db_file=str(db_path),
                att_dir=str(att_dir),
                bak_dir=str(bak_dir),
                exp_dir=str(exp_dir),
            )
            orig_cfg = os.environ.get('PROJEB_CONFIG')
            os.environ['PROJEB_CONFIG'] = str(cfg)
            peb = None
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    peb = ProjEB(api_mode=True)
                uv = peb.db.conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(uv, 2)
                baks = list(bak_dir.glob('v1_pre_migration_v1_to_v2_*.db'))
                self.assertEqual(len(baks), 1)

                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rep = peb.verify(Args())
                self.assertFalse(peb._last_ok)
                self.assertFalse(rep['data']['ok'])
                self.assertEqual(len(rep['data']['missing_checksums']), 1)
                self.assertIn('--backfill-checksums', err.getvalue())

                rep2 = peb.verify(Args(backfill_checksums=True))
                self.assertTrue(peb._last_ok)
                self.assertTrue(rep2['data']['ok'])
                self.assertEqual(rep2['data']['backfilled_checksums'], 1)
                self.assertEqual(rep2['data']['missing_checksums'], [])

                atts = peb.list_attachments(Args(entry_id=1))
                self.assertEqual(
                    atts['data'][0]['SHA256'],
                    _sha256_bytes(b'legacy payload'),
                )
            finally:
                if peb is not None and peb.db is not None:
                    peb.db.close()
                if orig_cfg is None:
                    os.environ.pop('PROJEB_CONFIG', None)
                else:
                    os.environ['PROJEB_CONFIG'] = orig_cfg

    def test_attachment_sha256_and_verify_failures(self):
        """Attachments store SHA-256; verify catches tamper/missing/orphan."""
        nb_id = self.make_notebook('NB')
        f1 = self.base_dir / 'sample1.bin'
        f2 = self.base_dir / 'sample2.bin'
        f1.write_bytes(b'alpha-bytes')
        f2.write_bytes(b'beta-bytes')

        e_id = self.make_entry(
            notebook_id=nb_id, title='E1', attachment=[str(f1)]
        )
        n_id = self.make_note(
            entry_id=e_id, content='N1', attachment=[str(f2)]
        )

        e_atts = self.peb.list_attachments(Args(entry_id=e_id))
        n_atts = self.peb.list_attachments(Args(note_id=n_id))
        self.assertEqual(
            e_atts['data'][0]['SHA256'], _sha256_bytes(b'alpha-bytes')
        )
        self.assertEqual(
            n_atts['data'][0]['SHA256'], _sha256_bytes(b'beta-bytes')
        )

        ok_res = self.peb.verify(Args())
        self.assertTrue(self.peb._last_ok)
        self.assertTrue(ok_res['data']['ok'])

        # 1. Tamper stored attachment
        stored_1 = self.dirs['attachments'] / e_atts['data'][0]['StoredName']
        stored_1.write_bytes(b'corrupted!')
        tamper_res = self.peb.verify(Args())
        self.assertFalse(self.peb._last_ok)
        self.assertEqual(len(tamper_res['data']['checksum_mismatches']), 1)

        # Restore f1, then delete f2 to test missing_files
        stored_1.write_bytes(b'alpha-bytes')
        stored_2 = self.dirs['attachments'] / n_atts['data'][0]['StoredName']
        stored_2.unlink()
        miss_res = self.peb.verify(Args())
        self.assertFalse(self.peb._last_ok)
        self.assertEqual(len(miss_res['data']['missing_files']), 1)

        # Restore f2, then add orphan file
        stored_2.write_bytes(b'beta-bytes')
        orphan = self.dirs['attachments'] / 'stray.txt'
        orphan.write_text('stray', encoding='utf-8')
        orphan_res = self.peb.verify(Args())
        self.assertFalse(self.peb._last_ok)
        self.assertEqual(orphan_res['data']['orphan_files'], ['stray.txt'])

    def test_erratum_notes_and_verify_errata_check(self):
        """create-note --supersedes validates same-entry and shows in list."""
        nb_id = self.make_notebook('NB')
        e1 = self.make_entry(notebook_id=nb_id, title='E1')
        e2 = self.make_entry(notebook_id=nb_id, title='E2')
        n1 = self.make_note(entry_id=e1, content='original')

        n2_res = self.peb.create_note(
            Args(entry_id=e1, content='erratum', supersedes=n1)
        )
        self.assert_ok(n2_res, 'Note created successfully')
        n2 = n2_res['data']['id']

        listed = self.peb.list_notes(Args(entry_id=e1))
        by_id = {row['ID']: row for row in listed['data']}
        self.assertIsNone(by_id[n1]['SupersedesNoteID'])
        self.assertEqual(by_id[n2]['SupersedesNoteID'], n1)

        with contextlib.redirect_stderr(io.StringIO()):
            self.assert_fail(
                self.peb.create_note(
                    Args(entry_id=e2, content='cross', supersedes=n1)
                )
            )
            self.assert_fail(
                self.peb.create_note(
                    Args(entry_id=e1, content='missing', supersedes=9999)
                )
            )

        # Corrupt DB directly to test verify_integrity errata_errors
        self.peb.db.conn.execute(
            "UPDATE notes SET supersedes_note_id = ? WHERE id = ?",
            (n1, n1),
        )
        self.peb.db.conn.commit()
        rep = self.peb.verify(Args())
        self.assertFalse(self.peb._last_ok)
        self.assertEqual(len(rep['data']['errata_errors']), 1)

    def test_entry_links_cli_and_api(self):
        """link-entries, list-entry-links, and unlink-entries work e2e."""
        nb_id = self.make_notebook('NB')
        e1 = self.make_entry(notebook_id=nb_id, title='E1')
        e2 = self.make_entry(notebook_id=nb_id, title='E2')

        res1 = self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='follows')
        )
        self.assert_ok(res1, 'Entries linked successfully')
        res_dup = self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='follows')
        )
        self.assertEqual(res_dup['data']['id'], res1['data']['id'])

        out_links = self.peb.list_entry_links(Args(entry_id=e1))
        self.assertEqual(len(out_links['data']), 1)
        self.assertEqual(out_links['data'][0]['Direction'], 'outgoing')
        self.assertEqual(out_links['data'][0]['LinkType'], 'follows')

        in_links = self.peb.list_entry_links(
            Args(notebook='NB', entry='E2')
        )
        self.assertEqual(len(in_links['data']), 1)
        self.assertEqual(in_links['data'][0]['Direction'], 'incoming')

        self.assert_fail(
            self.peb.link_entries(
                Args(source_entry_id=e1, target_entry_id=e1)
            )
        )
        self.assert_fail(
            self.peb.link_entries(
                Args(source_entry_id=e1, target_entry_id=e2, link_type='  ')
            )
        )
        self.assert_fail(
            self.peb.link_entries(
                Args(source_entry_id=e1, target_entry_id=9999)
            )
        )

        unlinked = self.peb.unlink_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='follows')
        )
        self.assert_ok(unlinked, 'Entry link(s) removed successfully')
        self.assertEqual(
            self.peb.list_entry_links(Args(entry_id=e1))['data'], []
        )

        # Unlink without --link-type removes all link types for the pair
        self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='related')
        )
        self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='derived')
        )
        unlinked_all = self.peb.unlink_entries(
            Args(source_entry_id=e1, target_entry_id=e2)
        )
        self.assert_ok(unlinked_all, 'Entry link(s) removed successfully')
        self.assertEqual(
            self.peb.list_entry_links(Args(entry_id=e1))['data'], []
        )

    def test_lossless_export_import_v2_and_legacy_v1_compat(self):
        """Export/import preserves sha256, errata, links; accepts v1 JSON."""
        nb_id = self.make_notebook('NB')
        att_file = self.base_dir / 'exp.txt'
        att_file.write_bytes(b'export-payload')
        e1 = self.make_entry(
            notebook_id=nb_id, title='E1', attachment=[str(att_file)]
        )
        e2 = self.make_entry(notebook_id=nb_id, title='E2')
        n1 = self.make_note(entry_id=e1, content='n1')
        self.peb.create_note(Args(entry_id=e1, content='n2', supersedes=n1))
        self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='derived')
        )

        out_json = self.base_dir / 'v2_export.json'
        self.assert_ok(self.peb.export_data(Args(output=str(out_json))))
        payload = json.loads(out_json.read_text(encoding='utf-8'))
        self.assertEqual(len(payload['entry_links']), 1)
        self.assertEqual(len(payload['attachments'][0]), 7)
        self.assertEqual(
            payload['attachments'][0][6], _sha256_bytes(b'export-payload')
        )

        # Import into fresh DB
        with tempfile.TemporaryDirectory(prefix='projeb_imp2_') as tmp:
            base = Path(tmp)
            db2_path = base / 'imp.db'
            att2_dir = base / 'att'
            att2_dir.mkdir(parents=True, exist_ok=True)
            for p in self.dirs['attachments'].iterdir():
                (att2_dir / p.name).write_bytes(p.read_bytes())
            with Database(str(db2_path), attachments_dir=str(att2_dir)) as db2:
                summary = db2.import_records(payload)
                self.assertEqual(summary['skipped_entry_links'], 0)
                rep = db2.verify_integrity()
                self.assertTrue(rep['ok'])
                exp2 = db2.get_export_data()
                self.assertEqual(len(exp2['entry_links']), 1)
                self.assertEqual(exp2['notes'][1][5], exp2['notes'][0][0])

        # Legacy 7-table payload remains accepted
        legacy_payload = {
            'notebooks': [[1, 'LegNB', 'd', _now(), 'active']],
            'entries': [[1, 1, 'LegE', 'b', _now(), None]],
            'notes': [[1, 1, 'LegN', _now(), None]],
            'tags': [],
            'entry_tags': [],
            'note_tags': [],
            'attachments': [[1, 'a.txt', 'u.txt', 1, None, _now()]],
        }
        norm = _validate_import_payload(legacy_payload)
        self.assertEqual(norm['entry_links'], [])
        self.assertIsNone(norm['attachments'][0][6])

        # Bad sha256 or cross-entry supersedes rejected
        bad_sha = dict(legacy_payload)
        bad_sha['attachments'] = [[1, 'a.txt', 'u.txt', 1, None, _now(), 'zz']]
        with self.assertRaises(ValueError):
            _validate_import_payload(bad_sha)

        bad_sup = {
            'notebooks': [[1, 'NB', 'd', _now(), 'active']],
            'entries': [
                [1, 1, 'E1', 'b', _now(), None],
                [2, 1, 'E2', 'b', _now(), None],
            ],
            'notes': [
                [1, 1, 'N1', _now(), None, None],
                [2, 2, 'N2', _now(), None, 1],
            ],
            'tags': [],
            'entry_tags': [],
            'note_tags': [],
            'attachments': [],
        }
        with self.assertRaises(ValueError):
            _validate_import_payload(bad_sup)

        cycle_sup = {
            'notebooks': [[1, 'NB', 'd', _now(), 'active']],
            'entries': [[1, 1, 'E1', 'b', _now(), None]],
            'notes': [
                [1, 1, 'N1', _now(), None, 2],
                [2, 1, 'N2', _now(), None, 1],
            ],
            'tags': [],
            'entry_tags': [],
            'note_tags': [],
            'attachments': [],
        }
        with self.assertRaises(ValueError):
            _validate_import_payload(cycle_sup)


class TestIntegrityAndErrataCLI(ProjEBCLITestCase):
    """Subprocess CLI and --api tests for verify, errata, and entry links."""

    def test_verify_cli_and_api_exit_codes(self):
        """verify subprocess exits 0 when healthy and 1 with JSON on fail."""
        self.assert_api_json(self.run_peb('--api', 'init'), 0)
        nb = self.assert_api_json(
            self.run_peb('--api', 'create-notebook', '--name', 'VNB'), 0
        )
        src = self.base_dir / 'cli_att.txt'
        src.write_text('hello', encoding='utf-8')
        ent = self.assert_api_json(
            self.run_peb(
                '--api',
                'create-entry',
                '--notebook-id',
                str(nb['data']['id']),
                '--title',
                'VE',
                '--attachment',
                str(src),
            ),
            0,
        )
        self.assert_api_json(self.run_peb('--api', 'verify'), 0)
        self.run_peb('verify', expect_rc=0)

        atts = self.assert_api_json(
            self.run_peb(
                '--api', 'list-attachments', '--entry-id',
                str(ent['data']['id'])
            ),
            0,
        )
        stored = self.dirs['attachments'] / atts['data'][0]['StoredName']
        stored.write_text('tampered', encoding='utf-8')

        fail_proc = self.run_peb('--api', 'verify', expect_rc=1)
        fail_api = json.loads(fail_proc.stdout)
        self.assertEqual(list(fail_api.keys()), ['data', 'message'])
        self.assertFalse(fail_api['data']['ok'])
        self.assertEqual(len(fail_api['data']['checksum_mismatches']), 1)

        self.run_peb('verify', expect_rc=1)


if __name__ == '__main__':
    unittest.main()
