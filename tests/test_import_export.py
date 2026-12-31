import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
from unittest import mock

from peb import ProjEB
from tests.helpers import Args, ProjEBTestCase


class TestProjEBImportExport(ProjEBTestCase):
    """Lossless JSON export/import, FK remapping, and atomic error guards."""

    def test_lossless_export_import_round_trip(self):
        """Export and import preserve all 7 tables and metadata."""
        entry_att = self.make_file('src_rt/entry_sample.txt', 'entry body')
        note_att = self.make_file('src_rt/note_sample.bin', b'\x00\x01note')

        nb1_id = self.make_notebook('Export_Active_NB', 'Active description')
        nb2_id = self.make_notebook(
            'Export_Archived_NB', 'Archived description'
        )
        self.assertTrue(
            self.peb.db.update_notebook_status(nb2_id, 'archived')
        )
        self.assertIsNotNone(
            self.peb.db.create_tag('desc_tag', 'custom tag description')
        )

        entry_id = self.make_entry(
            notebook_id=nb1_id,
            title='Experiment 01',
            content='Volume: 25 µL at 37 °C',
            tags='desc_tag,entry_tag',
            attachments=str(entry_att),
        )
        self.make_note(
            entry_id=entry_id,
            content='Follow-up note ±0.1',
            tags='desc_tag,note_tag',
            attachments=str(note_att),
        )
        original_snapshot = self.peb.db.get_export_data()

        export_res = self.peb.export_data(Args())
        self.assert_ok(export_res, 'Data exported to')
        export_file = Path(export_res['data']['path'])
        raw_text = export_file.read_text(encoding='utf-8')
        parsed = json.loads(raw_text)
        self.assertEqual(
            list(parsed.keys()),
            [
                'attachments',
                'entries',
                'entry_links',
                'entry_tags',
                'note_tags',
                'notebooks',
                'notes',
                'tags',
            ],
        )
        self.assertEqual(
            raw_text,
            json.dumps(parsed, indent=2, sort_keys=True, default=str),
        )

        self.peb.db.close()
        os.remove(self.db_file)
        self.peb = ProjEB(api_mode=True)

        imp_res = self.peb.import_data(Args(file=str(export_file)))
        self.assert_ok(imp_res, 'Data imported successfully')
        self.assertEqual(self.peb.db.get_export_data(), original_snapshot)

    def test_import_remaps_fks_into_nonempty_db_and_is_idempotent(self):
        """Import remaps FKs without collision, is idempotent, warns bad."""
        att_file = self.make_file('src_imp/imp_att.txt', 'imp payload')

        src_nb = self.make_notebook('Imported_NB', 'Imported NB desc')
        src_shared = self.make_notebook('Shared_NB', 'Imported shared desc')
        src_entry = self.make_entry(
            notebook_id=src_nb,
            title='Imported_Entry',
            content='Imported body',
            tags='imp_tag',
            attachments=str(att_file),
        )
        self.make_note(
            entry_id=src_entry,
            content='Imported note',
            tags='imp_note_tag',
            attachments=str(att_file),
        )
        shared_dup = self.make_entry(
            notebook_id=src_shared,
            title='Shared_Entry',
            content='Should NOT overwrite',
            tags='imp_tag',
        )
        self.make_note(
            entry_id=shared_dup,
            content='Should NOT attach to existing Shared_Entry',
        )
        shared_new = self.make_entry(
            notebook_id=src_shared,
            title='New_In_Shared_NB',
            content='Appended entry',
            tags='imp_tag',
        )
        self.make_note(
            entry_id=shared_new, content='Appended note', tags='imp_note_tag'
        )

        export_file = self.base_dir / 'payload.json'
        self.assert_ok(
            self.peb.export_data(Args(output=str(export_file))),
            'Data exported to',
        )

        self.peb.db.close()
        os.remove(self.db_file)
        self.peb = ProjEB(api_mode=True)

        dest_nb = self.make_notebook('Dest_NB', 'Dest desc')
        dest_entry = self.make_entry(
            notebook_id=dest_nb,
            title='Dest_Entry',
            content='Dest body',
            tags='dest_only_tag',
        )
        self.make_note(
            entry_id=dest_entry, content='Dest note', tags='dest_only_tag'
        )
        dest_shared = self.make_notebook('Shared_NB', 'Original shared desc')
        dest_shared_e = self.make_entry(
            notebook_id=dest_shared,
            title='Shared_Entry',
            content='Original shared content',
            tags='dest_only_tag',
        )
        self.make_note(
            entry_id=dest_shared_e, content='Original shared note'
        )

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            imp_res = self.peb.import_data(Args(file=str(export_file)))
        self.assert_ok(imp_res, 'Data imported successfully')
        self.assertIn('Warning: Skipped duplicate', err.getvalue())
        self.assertIn('1 entry(ies)', err.getvalue())
        self.assertIn('1 note(s)', err.getvalue())

        imp_nb_row = self.peb.db.get_notebook_by_name('Imported_NB')
        self.assertIsNotNone(imp_nb_row)
        imp_entries = self.peb.db.get_entries(notebook_id=imp_nb_row[0])
        self.assertEqual(len(imp_entries), 1)
        imp_eid = imp_entries[0][0]
        self.assertNotEqual(imp_eid, dest_entry)
        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(imp_eid)], ['imp_tag']
        )
        imp_notes = self.peb.db.get_notes(imp_eid)
        self.assertEqual([n[2] for n in imp_notes], ['Imported note'])
        self.assertEqual(
            [t[1] for t in self.peb.db.get_note_tags(imp_notes[0][0])],
            ['imp_note_tag'],
        )
        self.assertEqual(
            len(self.peb.db.get_attachments(entry_id=imp_eid)), 1
        )
        self.assertEqual(
            len(self.peb.db.get_attachments(note_id=imp_notes[0][0])), 1
        )

        shared_row = self.peb.db.get_notebook_by_name('Shared_NB')
        self.assertEqual(shared_row[2], 'Original shared desc')
        shared_e = self.peb.db.get_entry_by_title(
            shared_row[0], 'Shared_Entry'
        )
        self.assertEqual(shared_e[3], 'Original shared content')
        self.assertEqual(
            [n[2] for n in self.peb.db.get_notes(shared_e[0])],
            ['Original shared note'],
        )
        new_in_shared = self.peb.db.get_entry_by_title(
            shared_row[0], 'New_In_Shared_NB'
        )
        self.assertIsNotNone(new_in_shared)
        self.assertEqual(
            [n[2] for n in self.peb.db.get_notes(new_in_shared[0])],
            ['Appended note'],
        )

        before_second = self.peb.db.get_export_data()
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            imp2 = self.peb.import_data(Args(file=str(export_file)))
        self.assert_ok(imp2, 'Data imported successfully')
        self.assertIn('2 attachment(s)', err2.getvalue())
        self.assertEqual(self.peb.db.get_export_data(), before_second)

        # Missing attachment file emits stderr warning without failing import
        missing_att_file = self.make_file(
            'missing_att_import.json',
            json.dumps({
                'notebooks': [
                    [1, 'ImpAttNB', 'd', '2025-01-01 00:00:00', 'active']
                ],
                'entries': [
                    [1, 1, 'ImpE', 'c', '2025-01-01 00:01:00']
                ],
                'notes': [],
                'tags': [],
                'entry_tags': [],
                'note_tags': [],
                'attachments': [[
                    1, 'missing.csv', 'no_such_uuid.csv', 1, None,
                    '2025-01-01 00:02:00',
                ]],
            }),
        )
        err3 = io.StringIO()
        with contextlib.redirect_stderr(err3):
            imp3 = self.peb.import_data(Args(file=str(missing_att_file)))
        self.assert_ok(imp3, 'Data imported successfully')
        self.assertIn('not found in', err3.getvalue())

    def test_import_legacy_empty_and_malformed_payloads(self):
        """Legacy/empty JSON imports; invalid files/payloads fail cleanly."""
        legacy_file = self.make_file(
            'imp_cases/legacy.json',
            json.dumps({
                'notebooks': [
                    [1, 'LegacyNB', 'Legacy desc', '2025-01-01 00:00:00',
                     'active']
                ],
                'entries': [
                    [1, 1, 'LegacyEntry', 'Body', '2025-01-01 00:01:00']
                ],
                'notes': [],
                'tags': [[1, 'legacy_tag', '']],
            }),
        )
        self.assert_ok(
            self.peb.import_data(Args(file=str(legacy_file))),
            'Data imported successfully',
        )
        self.assertIsNotNone(self.peb.db.get_notebook_by_name('LegacyNB'))

        short_file = self.make_file(
            'imp_cases/short_legacy.json',
            json.dumps({
                'notebooks': [[1, 'ShortNB', 'Short desc']],
                'entries': [[1, 1, 'ShortEntry', 'Short body']],
                'notes': [[1, 1, 'Short note']],
                'tags': [[1, 'short_tag']],
                'entry_tags': [[1, 1]],
                'note_tags': [[1, 1]],
            }),
        )
        self.assert_ok(
            self.peb.import_data(Args(file=str(short_file))),
            'Data imported successfully',
        )
        self.assertIsNotNone(self.peb.db.get_notebook_by_name('ShortNB'))

        empty_json = self.make_file('imp_cases/empty.json', '{}')
        self.assert_ok(
            self.peb.import_data(Args(file=str(empty_json))), 'successfully'
        )

        baseline = self.peb.db.get_export_data()
        bad_utf8 = self.make_file(
            'imp_cases/bad_utf8.json', b'\xff\xfe\x00\x80'
        )
        bad_syntax = self.make_file(
            'imp_cases/bad_syntax.json', '{"invalid": json}'
        )
        for bad_args, expected_substr in (
            (Args(file='  '), 'cannot be empty'),
            (Args(file='bad\x00.json'), 'Import failed'),
            (Args(file=str(self.base_dir / 'missing.json')), 'File not found'),
            (Args(file=str(self.base_dir)), 'is a directory'),
            (Args(file=str(bad_utf8)), 'Invalid JSON file'),
            (Args(file=str(bad_syntax)), 'Invalid JSON file'),
        ):
            with self.subTest(file=bad_args.file):
                self.assert_fail(
                    self.peb.import_data(bad_args), expected_substr
                )

        invalid_cases = [
            ([], 'JSON root must be an object'),
            ({'entry_tag': []}, 'Unknown top-level key(s): entry_tag'),
            ({'entries': {}}, "'entries' must be a list"),
            ({'notebooks': [[1, 'OnlyTwo']]}, "Invalid row at 'notebooks[0]'"),
            (
                {'notebooks': [[True, 'BoolID', 'd', '2025-01-01', 'active']]},
                "Invalid or duplicate id at 'notebooks[0]'",
            ),
            (
                {
                    'notebooks': [
                        [1, 'NB1', 'd', '2025-01-01', 'active'],
                        [1, 'NB2', 'd', '2025-01-01', 'active'],
                    ]
                },
                "Invalid or duplicate id at 'notebooks[1]'",
            ),
            (
                {'notebooks': [[1, '  ', 'd', '2025-01-01', 'active']]},
                "Invalid 'name' at 'notebooks[0]'",
            ),
            (
                {'notebooks': [[1, 'BadDesc', 123, '2025-01-01', 'active']]},
                "Invalid 'description' at 'notebooks[0]'",
            ),
            (
                {'notebooks': [[1, 'BadTS', 'd', '  ', 'active']]},
                "Invalid 'created_at' at 'notebooks[0]'",
            ),
            (
                {'notebooks': [[1, 'BadStat', 'd', '2025-01-01', 'deleted']]},
                "Invalid status 'deleted'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 99, 'Orphan', 'c', '2025-01-01']],
                },
                "Dangling notebook_id=99 at 'entries[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', ['not-str'], '2025-01-01']],
                },
                "Invalid 'content' at 'entries[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'notes': [[1, 77, 'Orphan note', '2025-01-01']],
                },
                "Dangling entry_id=77 at 'notes[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'notes': [[1, 1, None, '2025-01-01']],
                },
                "Invalid 'content' at 'notes[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'entry_tags': [[1, 55]],
                },
                "Dangling tag_id=55 at 'entry_tags[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'notes': [[1, 1, 'N', '2025-01-01']],
                    'note_tags': [[1, 88]],
                },
                "Dangling tag_id=88 at 'note_tags[0]'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', '../evil.txt', 1, None, '2025-01-01']
                    ],
                },
                "Invalid stored_name '../evil.txt'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', 'sub\\evil.txt', 1, None, '2025-01-01']
                    ],
                },
                "Invalid stored_name 'sub\\evil.txt'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', 'ok\x00.txt', 1, None, '2025-01-01']
                    ],
                },
                'Invalid stored_name',
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', 'C:evil.txt', 1, None, '2025-01-01']
                    ],
                },
                "Invalid stored_name 'C:evil.txt'",
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'notes': [[1, 1, 'N', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', 'ok.txt', 1, 1, '2025-01-01']
                    ],
                },
                'must reference exactly one of entry_id or note_id',
            ),
            (
                {
                    'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                    'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                    'attachments': [
                        [1, 'a.txt', 'ok.txt', None, None, '2025-01-01']
                    ],
                },
                'must reference exactly one of entry_id or note_id',
            ),
        ]

        for idx, (payload, expected_substr) in enumerate(invalid_cases):
            with self.subTest(case=idx, expected=expected_substr):
                bad_file = self.make_file(
                    f'imp_cases/bad_{idx}.json', json.dumps(payload)
                )
                res = self.peb.import_data(Args(file=str(bad_file)))
                self.assert_fail(res, 'Import failed')
                self.assertIn(expected_substr, res['message'])
                self.assertEqual(self.peb.db.get_export_data(), baseline)

    def test_import_mid_transaction_rollback_and_whitespace_tags(self):
        """Mid-transaction SQLite error rolls back; padded tags dedup."""
        conn = self.peb.db.connect()
        try:
            conn.execute(
                'CREATE TRIGGER fail_note_insert BEFORE INSERT ON notes '
                "BEGIN SELECT RAISE(ABORT, 'simulated mid-tx failure'); END;"
            )
            conn.commit()
            tx_file = self.make_file(
                'tx_fail.json',
                json.dumps({
                    'notebooks': [
                        [1, 'TxRollbackNB', 'd', '2025-01-01 00:00:00',
                         'active']
                    ],
                    'entries': [
                        [1, 1, 'TxRollbackEntry', 'body',
                         '2025-01-01 00:01:00']
                    ],
                    'notes': [
                        [1, 1, 'Trigger fails here', '2025-01-01 00:02:00']
                    ],
                }),
            )
            baseline = self.peb.db.get_export_data()
            res = self.peb.import_data(Args(file=str(tx_file)))
            self.assert_fail(res, 'simulated mid-tx failure')
            self.assertEqual(self.peb.db.get_export_data(), baseline)
        finally:
            conn.execute('DROP TRIGGER IF EXISTS fail_note_insert')
            conn.commit()

        conn.execute(
            'INSERT INTO tags(name, description) VALUES(?, ?)',
            (' legacy_pad ', 'keep desc'),
        )
        conn.commit()
        ws_file = self.make_file(
            'ws_tags.json',
            json.dumps({
                'notebooks': [
                    [1, 'WsTagNB', 'd', '2025-01-01 00:00:00', 'active']
                ],
                'entries': [
                    [1, 1, 'WsTagEntry', 'body', '2025-01-01 00:01:00']
                ],
                'tags': [
                    [1, 'legacy_pad', 'should not overwrite'],
                    [2, 'dup_ws', 'first'],
                    [3, ' dup_ws ', 'second'],
                ],
                'entry_tags': [[1, 1], [1, 2], [1, 3]],
            }),
        )
        self.assert_ok(
            self.peb.import_data(Args(file=str(ws_file))),
            'Data imported successfully',
        )
        self.assertEqual(len(self.peb.db.get_tags()), 2)
        self.assertEqual(
            self.peb.db.get_tag_by_name('legacy_pad')[2], 'keep desc'
        )
        nb_row = self.peb.db.get_notebook_by_name('WsTagNB')
        entry_row = self.peb.db.get_entry_by_title(nb_row[0], 'WsTagEntry')
        self.assertEqual(len(self.peb.db.get_entry_tags(entry_row[0])), 2)

    def test_export_output_overwrite_and_atomic_error_guards(self):
        """Export --output, --overwrite, and atomic error guards work."""
        self.make_notebook('CustomOutNB', 'd')
        custom_out = self.base_dir / 'custom_export.json'
        before_default = set(self.dirs['exports'].iterdir())

        res = self.peb.export_data(Args(output=str(custom_out)))
        self.assert_ok(res, f'Data exported to {custom_out}')
        self.assertTrue(custom_out.is_file())
        self.assertEqual(set(self.dirs['exports'].iterdir()), before_default)

        # Overwrite refusal & explicit --overwrite replacement
        custom_out.write_text('{"keep": true}', encoding='utf-8')
        self.assert_fail(
            self.peb.export_data(Args(output=str(custom_out))),
            'already exists',
        )
        self.assertEqual(
            custom_out.read_text(encoding='utf-8'), '{"keep": true}'
        )
        self.assert_ok(
            self.peb.export_data(Args(output=str(custom_out), overwrite=True)),
            f'Data exported to {custom_out}',
        )
        self.assertIn('"notebooks"', custom_out.read_text(encoding='utf-8'))

        for bad_out, expected in (
            ('   ', 'cannot be empty'),
            ('bad\x00.json', 'Export failed'),
            (str(self.dirs['exports']), 'is a directory'),
            (str(self.db_file), 'cannot overwrite active database'),
            (str(self.base_dir / 'no_such_dir' / 'out.json'), 'not writable'),
        ):
            with self.subTest(bad_out=bad_out):
                self.assert_fail(
                    self.peb.export_data(Args(output=bad_out)), expected
                )

        # DB error preserves existing file even with --overwrite
        existing = self.make_file('exp_guard/keep.json', '{"preserve": true}')
        with mock.patch.object(
            self.peb.db,
            'get_export_data',
            side_effect=sqlite3.Error('db read failed'),
        ):
            db_err = self.peb.export_data(
                Args(output=str(existing), overwrite=True)
            )
        self.assert_fail(db_err, 'db read failed')
        self.assertEqual(
            existing.read_text(encoding='utf-8'), '{"preserve": true}'
        )

        # Read-only target file is refused without altering bytes
        ro_file = self.make_file('exp_guard/ro.json', '{"readonly": true}')
        os.chmod(str(ro_file), 0o444)
        try:
            self.assert_fail(
                self.peb.export_data(Args(output=str(ro_file))), 'not writable'
            )
            self.assertEqual(
                ro_file.read_text(encoding='utf-8'), '{"readonly": true}'
            )
        finally:
            os.chmod(str(ro_file), 0o666)

        # Unwritable default export dir fails deterministically on all OSes
        blocker = self.make_file('exp_blocker.txt', 'not a dir')
        orig_exp_dir = self.peb.config['export']['dir']
        try:
            self.peb.config['export']['dir'] = str(blocker / 'nested')
            self.assert_fail(self.peb.export_data(Args()), 'not writable')
        finally:
            self.peb.config['export']['dir'] = orig_exp_dir

        self.assertEqual(
            list((self.base_dir / 'exp_guard').glob('.projeb_export_*.tmp')),
            [],
        )

    def test_import_export_utc_legacy_timestamps_and_author(self):
        """Export/import preserves UTC/legacy timestamps, author, and arity."""
        nb_id = self.make_notebook('AuthorRoundNB', 'd')
        self.make_entry(
            notebook_id=nb_id,
            title='WithAuthor',
            content='body',
            author='Dr. Ada',
        )
        self.make_note(entry_id=1, content='note', author='Grace')

        out_json = self.base_dir / 'author_round.json'
        self.assert_ok(self.peb.export_data(Args(output=str(out_json))))
        snap = self.peb.db.get_export_data()
        self.assertEqual(snap['entries'][0][5], 'Dr. Ada')
        self.assertEqual(snap['notes'][0][4], 'Grace')

        self.peb.db.close()
        os.remove(self.db_file)
        self.peb = ProjEB(api_mode=True)
        self.assert_ok(self.peb.import_data(Args(file=str(out_json))))
        self.assertEqual(self.peb.db.get_export_data(), snap)

        # Legacy 4/5-element entries and 3/4-element notes still import
        legacy_json = self.base_dir / 'legacy_arity.json'
        legacy_json.write_text(
            json.dumps({
                'notebooks': [
                    [1, 'LegNB', 'd', '2025-01-01 08:00:00', 'active']
                ],
                'entries': [
                    [1, 1, 'E4', 'c'],
                    [2, 1, 'E5', 'c', '2025-01-02 09:00:00'],
                ],
                'notes': [
                    [1, 1, 'N3'],
                    [2, 2, 'N4', '2025-01-02T09:05:00Z'],
                ],
            }),
            encoding='utf-8',
        )
        self.assert_ok(self.peb.import_data(Args(file=str(legacy_json))))
        e5 = self.peb.db.get_entry_by_title(
            self.peb.db.get_notebook_by_name('LegNB')[0], 'E5'
        )
        self.assertEqual(e5[4], '2025-01-02 09:00:00')
        self.assertIsNone(e5[5])

        # Invalid timestamps and bad author values are rejected cleanly
        for idx, bad_payload in enumerate((
            {
                'notebooks': [[1, 'BadTS', 'd', 'not-a-ts', 'active']],
            },
            {
                'notebooks': [[1, 'B', 'd', '2025-01-01T00:00:00Z', 'active']],
                'entries': [[1, 1, 'E', 'c', 'bad-ts']],
            },
            {
                'notebooks': [[1, 'B', 'd', '2025-01-01T00:00:00Z', 'active']],
                'entries': [[1, 1, 'E', 'c', '2025-01-01T00:00:00Z', '   ']],
            },
            {
                'notebooks': [[1, 'B', 'd', '2025-01-01T00:00:00Z', 'active']],
                'entries': [[1, 1, 'E', 'c', '2025-01-01T00:00:00Z']],
                'notes': [[1, 1, 'n', '2025-01-01T00:00:00Z', 'a\x00b']],
            },
        )):
            bad_file = self.base_dir / f'bad_{idx}.json'
            bad_file.write_text(json.dumps(bad_payload), encoding='utf-8')
            self.assert_fail(
                self.peb.import_data(Args(file=str(bad_file))), 'Import failed'
            )
