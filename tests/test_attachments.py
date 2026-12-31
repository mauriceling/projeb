import os
from pathlib import Path
import shutil
import sqlite3
from unittest import mock

from tests.helpers import Args, ProjEBTestCase


class TestProjEBAttachments(ProjEBTestCase):
    """Attachment ingestion, rollback, retrieval, and traversal guards."""

    def test_entry_and_note_attachment_ingestion_and_missing(self):
        """Binary entry & note attachments copy with UUIDs; missing fails."""
        payload = b'\x00\x01\x02ProjEB-binary-data\xff\xfe'
        entry_src = self.make_file('src/sample.bin', payload)
        note_src = self.make_file('src/note_data.txt', 'note attachment body')

        nb_id = self.make_notebook('NB_Ingest', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='Binary Entry',
            content='body',
            attachments=str(entry_src),
        )
        e_rows = self.peb.db.get_attachments(entry_id=entry_id)
        self.assertEqual(len(e_rows), 1)
        self.assertEqual(e_rows[0][1], 'sample.bin')
        self.assertRegex(e_rows[0][2], r'^[0-9a-f-]{36}\.bin$')
        stored_e = self.dirs['attachments'] / e_rows[0][2]
        self.assertEqual(stored_e.read_bytes(), payload)
        self.assertEqual(entry_src.read_bytes(), payload)

        note_id = self.make_note(
            entry_id=entry_id,
            content='Note with file',
            attachments=str(note_src),
        )
        n_rows = self.peb.db.get_attachments(note_id=note_id)
        self.assertEqual(len(n_rows), 1)
        self.assertEqual(n_rows[0][1], 'note_data.txt')
        self.assertEqual(
            (self.dirs['attachments'] / n_rows[0][2]).read_text(),
            'note attachment body',
        )

        for idx, missing in enumerate(
            ('nonexistent.txt', 'invalid_path/attachment.txt')
        ):
            with self.subTest(missing=missing):
                res = self.peb.create_entry(
                    Args(
                        notebook_id=nb_id,
                        title=f'Missing_{idx}',
                        content='c',
                        attachments=missing,
                    )
                )
                self.assert_fail(res, 'Attachment not found')

        notes_before = len(self.peb.db.get_notes(entry_id))
        bad_note = self.peb.create_note(
            Args(
                entry_id=entry_id,
                content='Should not save',
                attachments=str(self.base_dir / 'missing.txt'),
            )
        )
        self.assert_fail(bad_note, 'Attachment not found')
        self.assertEqual(len(self.peb.db.get_notes(entry_id)), notes_before)

    def test_attachment_csv_whitespace_and_repeatable_counts(self):
        """CSV trimming, repeatable --attachment, and Attachment counts."""
        file_a = self.make_file('src_csv/a.txt', 'alpha')
        file_b = self.make_file('src_csv/b.csv', 'col1,col2\n1,2\n')
        comma_e = self.make_file('src_csv/sample,v1.txt', b'comma-bytes')
        comma_n = self.make_file('src_csv/note,log.txt', b'note-bytes')

        nb_id = self.make_notebook('NB_CSV', 'd')
        e_csv = self.make_entry(
            notebook_id=nb_id,
            title='Padded CSV',
            content='body',
            attachments=f' {file_a} , {file_b} ,',
        )
        rows = self.peb.db.get_attachments(entry_id=e_csv)
        self.assertEqual({r[1] for r in rows}, {'a.txt', 'b.csv'})
        for r in rows:
            self.assertTrue((self.dirs['attachments'] / r[2]).is_file())

        e_blank = self.make_entry(
            notebook_id=nb_id,
            title='Blank CSV',
            content='body',
            attachments=' ,  , ',
        )
        self.assertEqual(self.peb.db.get_attachments(entry_id=e_blank), [])

        bad_att = self.peb.create_entry(
            Args(
                notebook_id=nb_id,
                title='BadAtt',
                content='c',
                attachment=['   '],
            )
        )
        self.assert_fail(bad_att, 'cannot be empty')

        e_rep = self.make_entry(
            notebook_id=nb_id,
            title='E_WithAtts',
            content='c',
            attachments=str(file_a),
            attachment=[str(comma_e)],
        )
        n_rep = self.make_note(
            entry_id=e_rep, content='note att', attachment=[str(comma_n)]
        )
        n_none = self.make_note(entry_id=e_rep, content='no note att')

        by_eid = {
            r['ID']: r
            for r in self.peb.list_entries(Args(notebook_id=nb_id))['data']
        }
        self.assertEqual(by_eid[e_rep]['Attachments'], 2)
        self.assertEqual(by_eid[e_blank]['Attachments'], 0)

        by_nid = {
            r['ID']: r
            for r in self.peb.list_notes(Args(entry_id=e_rep))['data']
        }
        self.assertEqual(by_nid[n_rep]['Attachments'], 1)
        self.assertEqual(by_nid[n_none]['Attachments'], 0)

    def test_duplicate_attachment_filenames_get_distinct_stored_names(self):
        """Identical source filenames never overwrite each other in storage."""
        file_a = self.make_file('dirA/data.csv', 'from_A')
        file_b = self.make_file('dirB/data.csv', 'from_B')

        nb_id = self.make_notebook('NB_DupNames', 'd')
        e1 = self.make_entry(
            notebook_id=nb_id,
            title='Entry 1',
            content='c1',
            attachments=f'{file_a},{file_b}',
        )
        e2 = self.make_entry(
            notebook_id=nb_id,
            title='Entry 2',
            content='c2',
            attachments=str(file_a),
        )
        rows1 = self.peb.db.get_attachments(entry_id=e1)
        rows2 = self.peb.db.get_attachments(entry_id=e2)
        all_rows = rows1 + rows2
        self.assertEqual(len(all_rows), 3)
        self.assertEqual(len({r[2] for r in all_rows}), 3)
        self.assertEqual(
            {(self.dirs['attachments'] / r[2]).read_text() for r in rows1},
            {'from_A', 'from_B'},
        )
        self.assertEqual(
            (self.dirs['attachments'] / rows2[0][2]).read_text(), 'from_A'
        )

    def test_attachment_copy_failure_rolls_back_and_cleans_up(self):
        """Copy failure rolls back DB and deletes normal/read-only copies."""
        nb_id = self.make_notebook('NB_CopyFail', 'd')
        real_copy2 = shutil.copy2

        for readonly in (False, True):
            with self.subTest(readonly=readonly):
                f1 = self.make_file(f'rb_{readonly}/first.txt', 'one')
                f2 = self.make_file(f'rb_{readonly}/second.txt', 'two')
                if readonly:
                    os.chmod(str(f1), 0o444)
                try:
                    before_files = set(self.dirs['attachments'].iterdir())
                    calls = {'count': 0}

                    def flaky_copy2(src, dst, *args, **kwargs):
                        calls['count'] += 1
                        if calls['count'] == 2:
                            raise OSError('simulated disk full')
                        return real_copy2(src, dst, *args, **kwargs)

                    with mock.patch(
                        'database.shutil.copy2', side_effect=flaky_copy2
                    ):
                        res = self.peb.create_entry(
                            Args(
                                notebook_id=nb_id,
                                title=f'Rollback_{readonly}',
                                content='body',
                                attachments=f'{f1},{f2}',
                            )
                        )
                    self.assert_fail(res)
                    self.assertEqual(
                        self.peb.db.get_entries(notebook_id=nb_id), []
                    )
                    count = self.peb.db.connect().execute(
                        'SELECT COUNT(*) FROM attachments'
                    ).fetchone()[0]
                    self.assertEqual(count, 0)
                    self.assertEqual(
                        set(self.dirs['attachments'].iterdir()), before_files
                    )
                finally:
                    if readonly and f1.exists():
                        os.chmod(str(f1), 0o666)

    def test_attachment_precondition_guards_prevent_copies(self):
        """Unwritable dir, duplicate title, and missing entry_id copy none."""
        src_file = self.make_file('src_guard/doc.txt', 'hello')
        blocker = self.make_file('not_a_dir.txt', 'blocker')
        nb_id = self.make_notebook('NB_PreGuard', 'd')
        self.make_entry(notebook_id=nb_id, title='Unique Title', content='b')

        orig_dir = self.peb.db.attachments_dir
        try:
            self.peb.db.attachments_dir = blocker / 'nested'
            res_unw = self.peb.create_entry(
                Args(
                    notebook_id=nb_id,
                    title='Unwritable Entry',
                    content='b',
                    attachments=str(src_file),
                )
            )
            self.assert_fail(res_unw)
        finally:
            self.peb.db.attachments_dir = orig_dir

        before_files = set(self.dirs['attachments'].iterdir())
        dup = self.peb.create_entry(
            Args(
                notebook_id=nb_id,
                title='Unique Title',
                content='b2',
                attachments=str(src_file),
            )
        )
        self.assert_fail(dup)

        bad_note = self.peb.create_note(
            Args(
                entry_id=99999,
                content='Orphan note',
                attachments=str(src_file),
            )
        )
        self.assert_fail(bad_note, 'not found')
        self.assertEqual(self.peb.db.get_notes(99999), [])
        self.assertEqual(set(self.dirs['attachments'].iterdir()), before_files)

    def test_list_export_and_open_attachments(self):
        """list_attachments, export_attachment, and open_attachment work."""
        payload = b'\x00\x01ProjEB-Step10\xff'
        src = self.make_file('src_ret/report,2026.bin', payload)

        nb_id = self.make_notebook('RetNB', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='RetEntry',
            content='body',
            attachment=[str(src)],
        )
        note_id = self.make_note(
            entry_id=entry_id, content='note', attachment=[str(src)]
        )

        by_eid = self.peb.list_attachments(Args(entry_id=entry_id))
        self.assertEqual(len(by_eid['data']), 1)
        att_row = by_eid['data'][0]
        self.assertEqual(
            set(att_row.keys()),
            {
                'ID',
                'OriginalName',
                'StoredName',
                'EntryID',
                'NoteID',
                'Created',
                'SHA256',
            },
        )
        self.assertEqual(att_row['OriginalName'], 'report,2026.bin')
        self.assertEqual(
            len(
                self.peb.list_attachments(
                    Args(notebook='RetNB', entry='RetEntry')
                )['data']
            ),
            1,
        )
        self.assertEqual(
            len(self.peb.list_attachments(Args(note_id=note_id))['data']), 1
        )

        for bad in (
            Args(),
            Args(entry_id=entry_id, note_id=note_id),
            Args(note_id=99999),
        ):
            self.assert_fail(
                self.peb.list_attachments(bad), 'Failed to list attachments'
            )

        with self.assertRaises(ValueError):
            self.peb.db.get_attachments()
        with self.assertRaises(ValueError):
            self.peb.db.get_attachments(entry_id=1, note_id=1)
        with self.assertRaises(ValueError):
            self.peb.db.get_attachment_counts()
        self.assertIsNone(self.peb.db.get_attachment_by_id(True))
        self.assertIsNone(self.peb.db.get_attachment_by_id('1'))
        chunk_ids = [entry_id] + list(range(10000, 11250))
        self.assertEqual(
            self.peb.db.get_attachment_counts(entry_ids=chunk_ids),
            {entry_id: 1},
        )

        att_id = att_row['ID']
        stored = self.dirs['attachments'] / att_row['StoredName']
        exp_def = self.peb.export_attachment(Args(id=att_id))
        def_path = Path(self.assert_ok(exp_def)['output_path'])
        self.assertEqual(def_path.read_bytes(), payload)
        self.assertEqual(stored.read_bytes(), payload)

        self.assert_fail(
            self.peb.export_attachment(Args(id=att_id)), '--overwrite'
        )
        def_path.write_bytes(b'corrupted')
        self.assert_ok(
            self.peb.export_attachment(Args(id=att_id, overwrite=True))
        )
        self.assertEqual(def_path.read_bytes(), payload)

        custom_out = self.base_dir / 'sub' / 'copied.bin'
        self.assert_ok(
            self.peb.export_attachment(Args(id=att_id, output=str(custom_out)))
        )
        self.assertEqual(custom_out.read_bytes(), payload)

        out_dir = self.base_dir / 'dir_target'
        out_dir.mkdir()
        self.assert_ok(
            self.peb.export_attachment(Args(id=att_id, output=str(out_dir)))
        )
        self.assertEqual((out_dir / 'report,2026.bin').read_bytes(), payload)

        colliding_dir = out_dir / 'dir_collision'
        (colliding_dir / 'report,2026.bin').mkdir(parents=True)
        bad_outputs = [
            ('   ', 'cannot be empty'),
            ('bad\x00path.bin', 'NUL byte'),
            (str(colliding_dir), 'is a directory'),
            (self.peb.config['database']['file'], 'active database'),
            (str(stored), 'attachments directory'),
            (
                str(self.dirs['attachments'] / 'x.bin'),
                'attachments directory',
            ),
        ]
        if os.name == 'nt':
            bad_outputs.append(('C:rel_out.bin', 'Drive-relative'))
        for bad_out, expected_msg in bad_outputs:
            with self.subTest(bad_out=bad_out):
                self.assert_fail(
                    self.peb.export_attachment(
                        Args(id=att_id, output=bad_out, overwrite=True)
                    ),
                    expected_msg,
                )

        for bad_id in (True, '1', None):
            self.assert_fail(self.peb.export_attachment(Args(id=bad_id)))
            self.assert_fail(self.peb.open_attachment(Args(id=bad_id)))

        with mock.patch.object(self.peb, '_launch_file') as launcher:
            opened = self.peb.open_attachment(Args(id=att_id))
            self.assertEqual(self.assert_ok(opened)['id'], att_id)
            launcher.assert_called_once()

        with mock.patch.object(
            self.peb, '_launch_file', side_effect=OSError('no viewer')
        ):
            self.assert_fail(
                self.peb.open_attachment(Args(id=att_id)), 'no viewer'
            )

        self.assert_fail(self.peb.export_attachment(Args(id=99999)))
        self.assert_fail(self.peb.open_attachment(Args(id=99999)))

        stored.unlink()
        self.assertEqual(
            len(self.peb.list_attachments(Args(entry_id=entry_id))['data']), 1
        )
        self.assert_fail(
            self.peb.export_attachment(Args(id=att_id, overwrite=True))
        )
        self.assert_fail(self.peb.open_attachment(Args(id=att_id)))

    def test_traversal_launch_and_sqlite_error_guards(self):
        """Traversal defenses, _launch_file platforms, and DB errors."""
        src = self.make_file('src_guard/ok.txt', b'safe-bytes')
        nb_id = self.make_notebook('GuardNB', '')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='GuardEntry',
            content='c',
            attachment=[str(src)],
        )
        note_id = self.make_note(entry_id=entry_id, content='guard-note')
        att = self.peb.list_attachments(Args(entry_id=entry_id))['data'][0]
        att_id, orig_stored = att['ID'], att['StoredName']

        cur = self.peb.db.conn.cursor()
        for idx, unsafe_orig in enumerate(
            ('../escape.txt', '..', '.', 'bad\x00.txt')
        ):
            cur.execute(
                'UPDATE attachments SET original_name = ? WHERE id = ?',
                (unsafe_orig, att_id),
            )
            self.peb.db.conn.commit()
            out_sub = self.base_dir / f'safe_{idx}'
            out_sub.mkdir(exist_ok=True)
            exp = self.peb.export_attachment(
                Args(id=att_id, output=str(out_sub), overwrite=True)
            )
            written = Path(self.assert_ok(exp)['output_path']).resolve()
            self.assertEqual(written.parent, out_sub.resolve())

        bad_stored = ['../outside.txt', str(src.resolve()), 'a\x00b.txt']
        if os.name == 'nt':
            bad_stored.append('C:drive_rel.txt')
        for evil_stored in bad_stored:
            cur.execute(
                'UPDATE attachments SET stored_name = ? WHERE id = ?',
                (evil_stored, att_id),
            )
            self.peb.db.conn.commit()
            self.assert_fail(
                self.peb.export_attachment(Args(id=att_id)),
                'Unsafe stored attachment',
            )
            self.assert_fail(
                self.peb.open_attachment(Args(id=att_id)),
                'Unsafe stored attachment',
            )

        cur.execute(
            'UPDATE attachments SET stored_name = ? WHERE id = ?',
            (orig_stored, att_id),
        )
        self.peb.db.conn.commit()

        with mock.patch('peb.sys.platform', 'win32'), mock.patch(
            'peb.os.startfile', create=True
        ) as mock_sf:
            self.peb._launch_file(src)
            mock_sf.assert_called_once_with(str(src))

        ok_res = mock.Mock(returncode=0, stderr=b'')
        with mock.patch('peb.sys.platform', 'darwin'), mock.patch(
            'peb.subprocess.run', return_value=ok_res
        ) as mock_run:
            self.peb._launch_file(src)
            self.assertEqual(mock_run.call_args[0][0], ['open', str(src)])

        fail_res = mock.Mock(returncode=3, stderr=b'no display')
        with mock.patch('peb.sys.platform', 'linux'), mock.patch(
            'peb.subprocess.run', return_value=fail_res
        ):
            with self.assertRaises(OSError) as ctx:
                self.peb._launch_file(src)
            self.assertIn('no display', str(ctx.exception))

        with mock.patch.object(self.peb.db, 'connect', return_value=None):
            for call in (
                lambda: self.peb.db.get_attachment_by_id(att_id),
                lambda: self.peb.db.get_attachment_counts(
                    entry_ids=[entry_id]
                ),
                lambda: self.peb.db.get_notebook_by_name('GuardNB'),
                lambda: self.peb.db.get_notebook_by_id(1),
                lambda: self.peb.db.get_note_by_id(note_id),
                lambda: self.peb.db.get_entry_by_id(entry_id),
                lambda: self.peb.db.get_entry_by_title(1, 'GuardEntry'),
            ):
                with self.assertRaises(sqlite3.Error):
                    call()

            for ctrl_call in (
                lambda: self.peb.list_attachments(Args(entry_id=entry_id)),
                lambda: self.peb.list_attachments(Args(note_id=note_id)),
                lambda: self.peb.export_attachment(Args(id=att_id)),
                lambda: self.peb.open_attachment(Args(id=att_id)),
                lambda: self.peb.list_entries(Args()),
                lambda: self.peb.list_notes(Args(entry_id=entry_id)),
            ):
                msg = self.assert_fail(ctrl_call())
                self.assertNotIn('not found', msg)
