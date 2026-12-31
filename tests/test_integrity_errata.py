import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from database import Database, SCHEMA_VERSION
from tests.helpers import Args, ProjEBCLITestCase, ProjEBTestCase


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _create_v1_db(db_path):
    """Create a v1 SQLite DB without v2 columns/tables."""
    conn = sqlite3.connect(str(db_path))
    try:
        db = Database(str(db_path))
        for stmt in db._v1_schema_statements():
            conn.execute(stmt)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()


class TestProjEBIntegrityAndErrata(ProjEBTestCase):
    """Tests for Step 12: SHA-256, verify, errata, and entry_links."""

    def test_v2_schema_constraints_and_indexes(self):
        """Fresh DB has v2 schema, indexes, and entry_links constraints."""
        conn = self.peb.db.conn
        self.assertEqual(SCHEMA_VERSION, 2)
        self.assertEqual(
            conn.execute("PRAGMA user_version").fetchone()[0], 2
        )
        att_cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(attachments)").fetchall()
        }
        note_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(notes)").fetchall()
        }
        self.assertIn('sha256', att_cols)
        self.assertIn('supersedes_note_id', note_cols)

        idx_names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        self.assertTrue(
            {
                'idx_notes_supersedes_note_id',
                'idx_entry_links_source_entry_id',
                'idx_entry_links_target_entry_id',
            }.issubset(idx_names)
        )

        self.make_notebook('NB')
        e1 = self.make_entry(notebook='NB', title='E1')
        e2 = self.make_entry(notebook='NB', title='E2')
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO entry_links("
                "source_entry_id, target_entry_id, link_type, created_at"
                ") VALUES(?, ?, 'related', '2026-01-01T00:00:00Z')",
                (e1, e1),
            )
        conn.rollback()

        conn.execute(
            "INSERT INTO entry_links("
            "source_entry_id, target_entry_id, link_type, created_at"
            ") VALUES(?, ?, 'related', '2026-01-01T00:00:00Z')",
            (e1, e2),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO entry_links("
                "source_entry_id, target_entry_id, link_type, created_at"
                ") VALUES(?, ?, 'related', '2026-01-01T00:00:00Z')",
                (e1, e2),
            )
        conn.rollback()

    def test_v1_to_v2_migration_and_backfill(self):
        """v1 DB migrates to v2 with backup and supports SHA-256 backfill."""
        with tempfile.TemporaryDirectory(prefix='projeb_v1_mig_') as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / 'legacy_v1.db'
            att_dir = tmp_dir / 'att'
            bak_dir = tmp_dir / 'bak'
            att_dir.mkdir()
            bak_dir.mkdir()
            _create_v1_db(db_path)

            payload = b'legacy binary attachment'
            stored_name = 'legacy-uuid.bin'
            (att_dir / stored_name).write_bytes(payload)

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    "INSERT INTO notebooks(name, description, created_at) "
                    "VALUES('V1NB', 'd', '2026-01-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO entries(notebook_id, title, content, "
                    "created_at) VALUES(1, 'E1', 'c', '2026-01-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO notes(entry_id, content, created_at) "
                    "VALUES(1, 'n1', '2026-01-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO attachments(original_name, stored_name, "
                    "entry_id, note_id, created_at) "
                    "VALUES('old.bin', ?, 1, NULL, '2026-01-01T00:00:00Z')",
                    (stored_name,),
                )
                conn.commit()
            finally:
                conn.close()

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                db = Database(
                    str(db_path),
                    attachments_dir=str(att_dir),
                    backup_dir=str(bak_dir),
                )
            try:
                self.assertIn(
                    'Pre-migration database backup created:',
                    err_buf.getvalue(),
                )
                self.assertEqual(
                    db.conn.execute("PRAGMA user_version").fetchone()[0], 2
                )
                pre_mig = list(
                    bak_dir.glob('*_pre_migration_v1_to_v2_*.db')
                )
                self.assertEqual(len(pre_mig), 1)

                rep = db.verify_integrity(backfill_checksums=False)
                self.assertFalse(rep['ok'])
                self.assertEqual(len(rep['missing_checksums']), 1)

                rep_bf = db.verify_integrity(backfill_checksums=True)
                self.assertTrue(rep_bf['ok'])
                self.assertEqual(rep_bf['backfilled_checksums'], 1)

                row = db.get_attachment_by_id(1)
                self.assertEqual(row[6], _sha256_bytes(payload))
            finally:
                db.close()

    def test_attachment_sha256_and_verify_failure_matrix(self):
        """SHA-256 is stored on ingest and verify catches all issue types."""
        payload = b'exact bytes for sha256'
        src = self.make_file('data.bin', payload)
        self.make_notebook('NB')
        eid = self.make_entry(
            notebook='NB', title='E1', attachment=[str(src)]
        )
        atts = self.peb.list_attachments(Args(entry_id=eid))['data']
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0]['SHA256'], _sha256_bytes(payload))
        stored_name = atts[0]['StoredName']

        clean = self.peb.verify(Args())
        self.assert_ok(clean, 'Verification passed')
        self.assertTrue(clean['data']['ok'])

        cases = [
            'missing_checksum',
            'checksum_mismatch',
            'missing_file',
            'orphan_file',
            'errata_cycle',
        ]
        for case in cases:
            with self.subTest(case=case):
                # Reset clean state inside a fresh temporary DB per subtest
                conn = self.peb.db.conn
                stored_path = self.dirs['attachments'] / stored_name
                if case == 'missing_checksum':
                    conn.execute(
                        "UPDATE attachments SET sha256 = NULL WHERE id = 1"
                    )
                    conn.commit()
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        res = self.peb.verify(Args())
                    self.assertFalse(res['data']['ok'])
                    self.assertEqual(len(res['data']['missing_checksums']), 1)
                    self.assertIn('--backfill-checksums', err_buf.getvalue())
                    bf = self.peb.verify(Args(backfill_checksums=True))
                    self.assertTrue(bf['data']['ok'])
                    self.assertEqual(bf['data']['backfilled_checksums'], 1)
                elif case == 'checksum_mismatch':
                    stored_path.write_bytes(b'corrupted!')
                    res = self.peb.verify(Args())
                    self.assertFalse(res['data']['ok'])
                    self.assertEqual(
                        len(res['data']['checksum_mismatches']), 1
                    )
                    # Backfill must NOT overwrite an existing mismatch
                    bf = self.peb.verify(Args(backfill_checksums=True))
                    self.assertFalse(bf['data']['ok'])
                    self.assertEqual(bf['data']['backfilled_checksums'], 0)
                    stored_path.write_bytes(payload)
                elif case == 'missing_file':
                    stored_path.unlink()
                    res = self.peb.verify(Args())
                    self.assertFalse(res['data']['ok'])
                    self.assertEqual(len(res['data']['missing_files']), 1)
                    stored_path.write_bytes(payload)
                elif case == 'orphan_file':
                    orphan = self.dirs['attachments'] / 'stray_orphan.txt'
                    orphan.write_text('stray', encoding='utf-8')
                    res = self.peb.verify(Args())
                    self.assertFalse(res['data']['ok'])
                    self.assertEqual(
                        res['data']['orphan_files'], ['stray_orphan.txt']
                    )
                    orphan.unlink()
                elif case == 'errata_cycle':
                    n1 = self.make_note(entry_id=eid, content='n1')
                    n2 = self.make_note(
                        entry_id=eid, content='n2', supersedes=n1
                    )
                    conn.execute(
                        "UPDATE notes SET supersedes_note_id = ? "
                        "WHERE id = ?",
                        (n2, n1),
                    )
                    conn.commit()
                    res = self.peb.verify(Args())
                    self.assertFalse(res['data']['ok'])
                    self.assertTrue(res['data']['errata_errors'])
                    conn.execute(
                        "UPDATE notes SET supersedes_note_id = NULL "
                        "WHERE id = ?",
                        (n1,),
                    )
                    conn.commit()

    def test_erratum_notes_validation_and_listing(self):
        """create-note --supersedes validates target and lists parent ID."""
        self.make_notebook('NB')
        e1 = self.make_entry(notebook='NB', title='E1')
        e2 = self.make_entry(notebook='NB', title='E2')
        n1 = self.make_note(entry_id=e1, content='initial')
        n2 = self.make_note(
            entry_id=e1, content='erratum', supersedes=n1
        )

        notes = self.peb.list_notes(Args(entry_id=e1))['data']
        by_id = {n['ID']: n for n in notes}
        self.assertIsNone(by_id[n1]['SupersedesNoteID'])
        self.assertEqual(by_id[n2]['SupersedesNoteID'], n1)

        bad_cases = [
            ('missing_note', e1, 9999),
            ('cross_entry', e2, n1),
            ('non_positive', e1, 0),
            ('bool_value', e1, True),
        ]
        for label, target_entry, bad_sup in bad_cases:
            with self.subTest(case=label):
                res = self.peb.create_note(
                    Args(
                        entry_id=target_entry,
                        content='bad',
                        supersedes=bad_sup,
                    )
                )
                self.assert_fail(res, 'Failed to create note')

    def test_entry_links_crud_and_validation(self):
        """link-entries, list-entry-links, and unlink-entries work."""
        self.make_notebook('NB')
        e1 = self.make_entry(notebook='NB', title='Alpha')
        e2 = self.make_entry(notebook='NB', title='Beta')

        r1 = self.peb.link_entries(
            Args(
                source_entry_id=e1,
                target_entry_id=e2,
                link_type='derived_from',
            )
        )
        self.assert_ok(r1, 'Entries linked successfully')
        r1_dup = self.peb.link_entries(
            Args(
                source_entry_id=e1,
                target_entry_id=e2,
                link_type='derived_from',
            )
        )
        self.assertEqual(r1_dup['data']['id'], r1['data']['id'])

        self.assert_ok(
            self.peb.link_entries(
                Args(source_entry_id=e1, target_entry_id=e2)
            )
        )

        out_links = self.peb.list_entry_links(Args(entry_id=e1))['data']
        self.assertEqual(len(out_links), 2)
        self.assertTrue(all(r['Direction'] == 'outgoing' for r in out_links))
        self.assertEqual(out_links[0]['LinkedEntryTitle'], 'Beta')

        in_links = self.peb.list_entry_links(
            Args(notebook='NB', entry='Beta')
        )['data']
        self.assertEqual(len(in_links), 2)
        self.assertTrue(all(r['Direction'] == 'incoming' for r in in_links))
        self.assertEqual(in_links[0]['LinkedEntryTitle'], 'Alpha')

        bad_cases = [
            ('self_link', Args(source_entry_id=e1, target_entry_id=e1)),
            ('missing_src', Args(source_entry_id=999, target_entry_id=e2)),
            ('missing_tgt', Args(source_entry_id=e1, target_entry_id=999)),
            (
                'blank_type',
                Args(source_entry_id=e1, target_entry_id=e2, link_type='   '),
            ),
            (
                'nul_type',
                Args(
                    source_entry_id=e1,
                    target_entry_id=e2,
                    link_type='bad\x00type',
                ),
            ),
        ]
        for label, bad_args in bad_cases:
            with self.subTest(case=label):
                self.assert_fail(
                    self.peb.link_entries(bad_args), 'Failed to link'
                )

        u1 = self.peb.unlink_entries(
            Args(
                source_entry_id=e1,
                target_entry_id=e2,
                link_type='derived_from',
            )
        )
        self.assert_ok(u1, 'Removed 1 entry link(s)')
        u_miss = self.peb.unlink_entries(
            Args(
                source_entry_id=e1,
                target_entry_id=e2,
                link_type='derived_from',
            )
        )
        self.assert_fail(u_miss, 'No matching link found')
        u_all = self.peb.unlink_entries(
            Args(source_entry_id=e1, target_entry_id=e2)
        )
        self.assert_ok(u_all, 'Removed 1 entry link(s)')
        self.assertEqual(
            self.peb.list_entry_links(Args(entry_id=e1))['data'], []
        )

    def test_v2_export_import_round_trip_and_invalid_payloads(self):
        """8-table export/import preserves v2 data and rejects bad payloads."""
        src = self.make_file('sample.txt', b'roundtrip bytes')
        self.make_notebook('NB')
        e1 = self.make_entry(
            notebook='NB', title='E1', attachment=[str(src)]
        )
        e2 = self.make_entry(notebook='NB', title='E2')
        n1 = self.make_note(entry_id=e1, content='orig')
        n2 = self.make_note(entry_id=e1, content='fix1', supersedes=n1)
        self.make_note(entry_id=e1, content='fix2', supersedes=n2)
        self.peb.link_entries(
            Args(source_entry_id=e1, target_entry_id=e2, link_type='refers')
        )

        exp_path = self.base_dir / 'v2_export.json'
        self.assert_ok(self.peb.export_data(Args(output=str(exp_path))))
        exported = json.loads(exp_path.read_text(encoding='utf-8'))

        bad_mutations = [
            (
                'bad_sha256',
                lambda d: d['attachments'][0].__setitem__(6, 'not-hex'),
                "Invalid 'sha256'",
            ),
            (
                'self_supersede',
                lambda d: d['notes'][0].__setitem__(5, d['notes'][0][0]),
                'Self-superseding note',
            ),
            (
                'dangling_supersede',
                lambda d: d['notes'][0].__setitem__(5, 9999),
                'Dangling supersedes_note_id=9999',
            ),
            (
                'cycle_supersede',
                lambda d: d['notes'][0].__setitem__(5, d['notes'][2][0]),
                'Cycle detected in notes.supersedes_note_id',
            ),
            (
                'self_entry_link',
                lambda d: d['entry_links'].append(
                    [99, 1, 1, 'related', '2026-01-01T00:00:00Z']
                ),
                'Self-link entry',
            ),
            (
                'dangling_entry_link',
                lambda d: d['entry_links'].append(
                    [99, 1, 999, 'related', '2026-01-01T00:00:00Z']
                ),
                'Invalid or dangling target_entry_id',
            ),
        ]
        for label, mutate, err_sub in bad_mutations:
            with self.subTest(case=label):
                bad_payload = json.loads(json.dumps(exported))
                mutate(bad_payload)
                with self.assertRaises(ValueError) as ctx:
                    self.peb.db.import_records(bad_payload)
                self.assertIn(err_sub, str(ctx.exception))

        # Import into fresh DB
        with tempfile.TemporaryDirectory(prefix='projeb_imp_v2_') as tmp:
            tmp_dir = Path(tmp)
            db2 = Database(
                str(tmp_dir / 'imp.db'),
                attachments_dir=str(self.dirs['attachments']),
            )
            try:
                self.assertTrue(db2.create_database())
                summary = db2.import_records(exported)
                self.assertEqual(summary['skipped_entry_links'], 0)
                notes2 = sorted(db2.get_notes(1), key=lambda r: r[0])
                self.assertEqual(notes2[1][5], notes2[0][0])
                self.assertEqual(notes2[2][5], notes2[1][0])
                atts2 = db2.get_attachments(entry_id=1)
                self.assertEqual(
                    atts2[0][6], _sha256_bytes(b'roundtrip bytes')
                )
                self.assertEqual(len(db2.get_entry_links(1)), 1)
                # Re-importing skips duplicate entry_links
                summary_dup = db2.import_records(exported)
                self.assertEqual(summary_dup['skipped_entry_links'], 1)

                # Legacy 7-table export remains importable
                legacy = {
                    'notebooks': [[1, 'LegNB', 'd', '2026-01-01T00:00:00Z']],
                    'entries': [
                        [1, 1, 'LegE', 'c', '2026-01-01T00:00:00Z']
                    ],
                    'notes': [[1, 1, 'leg note', '2026-01-01T00:00:00Z']],
                    'tags': [],
                    'entry_tags': [],
                    'note_tags': [],
                    'attachments': [],
                }
                leg_sum = db2.import_records(legacy)
                self.assertEqual(leg_sum['skipped_entries'], 0)
            finally:
                db2.close()


class TestProjEBIntegrityErrataCLI(ProjEBCLITestCase):
    """Subprocess CLI and --api E2E tests for Step 12 commands."""

    def test_cli_verify_errata_and_entry_links_e2e(self):
        """CLI & --api verify, --supersedes, and entry-links exit codes."""
        self.assert_api_json(self.run_peb('--api', 'init'), 0)
        self.assert_api_json(
            self.run_peb('--api', 'create-notebook', '--name', 'NB'), 0
        )
        src = self.base_dir / 'cli_att.txt'
        src.write_text('cli sha256 payload', encoding='utf-8')

        e1 = self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'NB',
                '--title', 'E1', '--attachment', str(src),
            ),
            0,
        )['data']['id']
        e2 = self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'NB', '--title', 'E2'
            ),
            0,
        )['data']['id']

        n1 = self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--entry-id', str(e1),
                '--content', 'first',
            ),
            0,
        )['data']['id']
        n2 = self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--entry-id', str(e1),
                '--content', 'erratum', '--supersedes', str(n1),
            ),
            0,
        )['data']['id']
        self.assertGreater(n2, n1)

        bad_sup = self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--entry-id', str(e2),
                '--content', 'bad', '--supersedes', str(n1),
            ),
            1,
        )
        self.assertIsNone(bad_sup['data'])

        self.assert_api_json(
            self.run_peb(
                '--api', 'link-entries',
                '--source-entry-id', str(e1),
                '--target-entry-id', str(e2),
                '--link-type', 'follows',
            ),
            0,
        )
        links = self.assert_api_json(
            self.run_peb(
                '--api', 'list-entry-links', '--entry-id', str(e1)
            ),
            0,
        )
        self.assertEqual(len(links['data']), 1)
        self.assertEqual(links['data'][0]['LinkType'], 'follows')

        self.assert_api_json(
            self.run_peb(
                '--api', 'unlink-entries',
                '--source-entry-id', str(e1),
                '--target-entry-id', str(e2),
            ),
            0,
        )

        # Verify passes cleanly (exit 0)
        v_ok = self.assert_api_json(self.run_peb('--api', 'verify'), 0)
        self.assertTrue(v_ok['data']['ok'])

        # Missing checksum -> exit 1 in both CLI and --api, hint on stderr
        conn = sqlite3.connect(str(self.db_file))
        try:
            conn.execute("UPDATE attachments SET sha256 = NULL")
            conn.commit()
        finally:
            conn.close()

        v_fail_cli = self.run_peb('verify', expect_rc=1)
        self.assertIn('--backfill-checksums', v_fail_cli.stderr)

        v_fail_res = self.run_peb('--api', 'verify', expect_rc=1)
        v_fail_api = json.loads(v_fail_res.stdout)
        self.assertEqual(set(v_fail_api.keys()), {'data', 'message'})
        self.assertFalse(v_fail_api['data']['ok'])
        self.assertEqual(len(v_fail_api['data']['missing_checksums']), 1)
        self.assertIn('--backfill-checksums', v_fail_res.stderr)

        v_bf = self.assert_api_json(
            self.run_peb('--api', 'verify', '--backfill-checksums'), 0
        )
        self.assertTrue(v_bf['data']['ok'])
        self.assertEqual(v_bf['data']['backfilled_checksums'], 1)


if __name__ == '__main__':
    unittest.main()
