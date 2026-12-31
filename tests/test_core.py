import contextlib
from datetime import datetime
import io
import sqlite3
from unittest import mock

from database import Database
from tests.helpers import Args, ProjEBTestCase, parse_ts


class TestProjEBCore(ProjEBTestCase):
    """Core notebook, entry, note, search, timestamp, and schema tests."""

    def test_core_crud_smoke(self):
        """Notebook, entry, and note creation/listing work end-to-end."""
        nb_res = self.peb.create_notebook(
            Args(name='SmokeNB', description='Test Description')
        )
        nb_id = self.assert_ok(nb_res, 'Notebook created successfully')['id']
        listed = self.peb.list_notebooks(None)
        self.assertEqual(len(listed['data']), 1)
        self.assertEqual(listed['data'][0]['Name'], 'SmokeNB')

        e_res = self.peb.create_entry(
            Args(notebook='SmokeNB', title='SmokeEntry', content='Body')
        )
        entry_id = self.assert_ok(e_res, 'Entry created successfully')['id']

        n_res = self.peb.create_note(
            Args(entry_id=entry_id, content='Test Note Content')
        )
        self.assert_ok(n_res, 'Note created successfully')
        self.assertEqual(nb_id, listed['data'][0]['ID'])

    def test_notebook_and_entry_constraints(self):
        """Duplicate names/titles, missing FK, and invalid SQL fail cleanly."""
        nb_id = self.make_notebook('ConstraintNB', 'Original Desc')
        dup_nb = self.peb.create_notebook(
            Args(name='ConstraintNB', description='Another Desc')
        )
        self.assert_fail(dup_nb)
        notebooks = self.peb.list_notebooks(None)['data']
        self.assertEqual(len(notebooks), 1)
        self.assertEqual(notebooks[0]['Description'], 'Original Desc')

        self.make_entry(notebook_id=nb_id, title='UniqueTitle', content='c1')
        dup_entry = self.peb.create_entry(
            Args(notebook_id=nb_id, title='UniqueTitle', content='c2')
        )
        self.assert_fail(dup_entry)

        bad_nb = self.peb.create_entry(
            Args(notebook_id=999999, title='Orphan', content='c')
        )
        self.assert_fail(bad_nb, 'Failed')

        with self.assertRaises(sqlite3.Error):
            self.peb.db.conn.execute('INVALID SQL')

    def test_blank_name_title_parity_and_trimming(self):
        """Blank notebook names and entry titles are rejected and trimmed."""
        for bad_name in ('', '   ', '\t\n', None):
            with self.subTest(bad_name=bad_name):
                res = self.peb.create_notebook(
                    Args(name=bad_name, description='d')
                )
                self.assert_fail(res, 'cannot be empty')
                self.assertIsNone(self.peb.db.create_notebook(bad_name, 'd'))

        nb_id = self.make_notebook('  TrimNB  ', 'd')
        self.assertEqual(self.peb.db.get_notebook_by_id(nb_id)[1], 'TrimNB')
        self.assertIsNone(self.peb.db.create_notebook('TrimNB', 'dup'))

        for bad_title in ('', '   ', '\n', None):
            with self.subTest(bad_title=bad_title):
                res = self.peb.create_entry(
                    Args(notebook_id=nb_id, title=bad_title, content='c')
                )
                self.assert_fail(res, 'cannot be empty')
                self.assertIsNone(
                    self.peb.db.create_entry(nb_id, bad_title, 'c')
                )

        e_id = self.make_entry(
            notebook_id=nb_id, title='  TrimTitle  ', content='c'
        )
        self.assertEqual(
            self.peb.db.get_entry_by_id(e_id)[2], 'TrimTitle'
        )

        summary = self.peb.db.import_records({
            'notebooks': [
                [1, '  TrimNB  ', 'dup', '2026-01-01 00:00:00', 'active'],
                [2, '  ImpTrimNB  ', 'new', '2026-01-01 00:00:00', 'active'],
            ],
            'entries': [
                [1, 1, '  TrimTitle  ', 'dup', '2026-01-01 00:01:00'],
                [2, 2, '  ImpEntry  ', 'new', '2026-01-01 00:02:00'],
            ],
        })
        self.assertEqual(summary['skipped_entries'], 1)
        imp_nb = self.peb.db.get_notebook_by_name('ImpTrimNB')
        self.assertIsNotNone(imp_nb)
        self.assertEqual(imp_nb[1], 'ImpTrimNB')
        imp_e = self.peb.db.get_entry_by_title(imp_nb[0], 'ImpEntry')
        self.assertIsNotNone(imp_e)
        self.assertEqual(imp_e[2], 'ImpEntry')

    def test_notebook_rename_and_status_edge_cases(self):
        """rename_notebook & set_notebook_status validate names and status."""
        nb1_id = self.make_notebook('OldNB', 'd')
        nb2_id = self.make_notebook('TakenNB', 'd')

        ok = self.peb.rename_notebook(
            Args(notebook='OldNB', new_name='NewNB')
        )
        self.assertEqual(ok['data'], {'id': nb1_id, 'name': 'NewNB'})
        self.assertIsNotNone(self.peb.db.get_notebook_by_name('NewNB'))
        self.assertIsNone(self.peb.db.get_notebook_by_name('OldNB'))

        ren_id = self.peb.rename_notebook(
            Args(notebook_id=nb2_id, new_name='TakenNB_Renamed')
        )
        self.assertEqual(
            ren_id['data'], {'id': nb2_id, 'name': 'TakenNB_Renamed'}
        )

        self.assert_fail(
            self.peb.rename_notebook(Args(notebook='NewNB', new_name='  '))
        )
        self.assert_fail(
            self.peb.rename_notebook(
                Args(notebook='NewNB', new_name='TakenNB_Renamed')
            ),
            'already exists',
        )
        self.assert_fail(
            self.peb.rename_notebook(Args(notebook_id=99999, new_name='X'))
        )
        self.assert_fail(
            self.peb.set_notebook_status(
                Args(notebook='NewNB', status='deleted')
            ),
            'Invalid status',
        )
        self.assert_fail(
            self.peb.set_notebook_status(
                Args(notebook_id=99999, status='archived')
            )
        )

        conn = self.peb.db.connect()
        conn.execute(
            "INSERT INTO notebooks(name, description, created_at, status) "
            "VALUES('  PaddedNB  ', 'd', '2025-01-01 00:00:00', 'active')"
        )
        conn.commit()
        self.assertFalse(self.peb.db.rename_notebook(nb1_id, 'PaddedNB'))

    def test_archived_notebook_blocks_entries_notes_and_attachments(self):
        """Archived notebooks block entry and note writes before file copy."""
        att = self.make_file('src_arch/blocked.txt', 'should not copy')
        nb_id = self.make_notebook('NB_Arch', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id, title='Initial', content='body'
        )

        arch = self.peb.set_notebook_status(
            Args(notebook='NB_Arch', status='archived')
        )
        self.assertEqual(arch['data'], {'id': nb_id, 'status': 'archived'})

        before_files = set(self.dirs['attachments'].iterdir())
        blocked_e = self.peb.create_entry(
            Args(
                notebook='NB_Arch',
                title='Blocked Entry',
                content='body',
                attachments=str(att),
            )
        )
        self.assertIn('archived', self.assert_fail(blocked_e).lower())
        self.assertEqual(len(self.peb.db.get_entries(notebook_id=nb_id)), 1)
        self.assertIsNone(
            self.peb.db.create_entry(nb_id, 'Direct Blocked', 'body')
        )

        blocked_n = self.peb.create_note(
            Args(entry_id=entry_id, content='nope', attachments=str(att))
        )
        self.assertIn('archived', self.assert_fail(blocked_n).lower())
        self.assertIsNone(self.peb.db.create_note(entry_id, 'direct nope'))
        self.assertIsNone(self.peb.db.create_note(999999, 'orphan nope'))
        self.assertEqual(set(self.dirs['attachments'].iterdir()), before_files)

        act = self.peb.set_notebook_status(
            Args(notebook_id=nb_id, status='active')
        )
        self.assertEqual(act['data'], {'id': nb_id, 'status': 'active'})
        self.make_entry(notebook='NB_Arch', title='Allowed', content='body')

    def test_note_name_lookup_and_list_notes(self):
        """create_note and list_notes support name/ID lookup and reject bad."""
        nb_id = self.make_notebook('NB_Notes', 'd')
        nb2_id = self.make_notebook('NB_Notes2', 'd')

        conflict = self.peb.create_entry(
            Args(
                notebook='NB_Notes',
                notebook_id=nb2_id,
                title='Bad',
                content='c',
            )
        )
        self.assert_fail(conflict, 'Conflicting --notebook and --notebook-id')

        entry_id = self.make_entry(
            notebook='NB_Notes', notebook_id=nb_id, title='Run 1', content='b'
        )
        n1 = self.peb.create_note(
            Args(notebook='NB_Notes', entry='Run 1', content='By name')
        )
        self.assert_ok(n1)
        n2 = self.peb.create_note(
            Args(notebook_id=nb_id, entry='Run 1', content='By id')
        )
        self.assert_ok(n2)

        for listed in (
            self.peb.list_notes(Args(notebook='NB_Notes', entry='Run 1')),
            self.peb.list_notes(Args(entry_id=entry_id)),
        ):
            self.assertEqual(len(listed['data']), 2)
            self.assertEqual(
                {r['Content'] for r in listed['data']},
                {'By name', 'By id'},
            )
            for row in listed['data']:
                self.assertEqual(row['EntryID'], entry_id)
                self.assertIsInstance(parse_ts(row['Created']), datetime)

        for bad_args, substr in (
            (Args(content='x'), 'Must specify'),
            (
                Args(
                    entry_id=entry_id,
                    notebook='NB_Notes',
                    entry='Run 1',
                    content='x',
                ),
                'not both',
            ),
            (Args(entry='Run 1', content='x'), '--entry requires'),
            (Args(notebook='NB_Notes', content='x'), 'requires --entry'),
            (
                Args(notebook='NB_Notes', entry='Missing', content='x'),
                'not found',
            ),
        ):
            with self.subTest(substr=substr):
                self.assert_fail(self.peb.create_note(bad_args), substr)

        for bad_list in (
            Args(),
            Args(entry_id=entry_id, notebook='NB_Notes', entry='Run 1'),
            Args(entry_id=99999),
        ):
            with self.subTest(bad_list=bad_list):
                self.assert_fail(
                    self.peb.list_notes(bad_list), 'Failed to list notes'
                )

    def test_init_version_and_list_entries(self):
        """init, version, list_entries filters, and DB error propagation."""
        init_res = self.peb.init(Args())
        self.assert_ok(init_res, 'initialized successfully')
        self.assertIn('database', init_res['data'])

        ver_res = self.peb.version(Args())
        self.assert_ok(ver_res, 'ProjEB version')
        self.assertIn('version', ver_res['data'])

        self.make_notebook('NB_One', 'd')
        nb2_id = self.make_notebook('NB_Two', 'd')
        self.make_entry(
            notebook='NB_One', title='E1', content='c1', tags='t_shared,t_one'
        )
        self.make_entry(
            notebook='NB_Two', title='E2', content='c2', tags='t_shared'
        )

        self.assertEqual(len(self.peb.list_entries(Args())['data']), 2)
        self.assertEqual(
            [e['Title'] for e in self.peb.list_entries(
                Args(notebook='NB_One')
            )['data']],
            ['E1'],
        )
        self.assertEqual(
            len(self.peb.list_entries(Args(tag='t_shared'))['data']), 2
        )
        self.assertEqual(
            [e['Title'] for e in self.peb.list_entries(
                Args(notebook_id=nb2_id, tag='t_shared')
            )['data']],
            ['E2'],
        )
        self.assertEqual(
            self.peb.list_entries(Args(tag='no_such_tag'))['data'], []
        )
        self.assert_fail(
            self.peb.list_entries(Args(notebook='NoSuchNB')), 'not found'
        )

        with mock.patch.object(
            self.peb.db, 'create_database', return_value=False
        ):
            self.assert_fail(self.peb.init(Args()), 'Initialization failed')

        with mock.patch.object(
            self.peb.db, 'get_entries', side_effect=sqlite3.Error('boom')
        ):
            self.assert_fail(self.peb.list_entries(Args()), 'boom')

        with mock.patch.object(
            self.peb.db, 'search', side_effect=sqlite3.Error('search_boom')
        ):
            self.assert_fail(self.peb.search(Args(query='x')), 'search_boom')

    def test_search_entries_notes_tags_and_edge_cases(self):
        """Search matches entries, notes, titles, tag names/IDs, and edges."""
        self.assertEqual(self.peb.search(Args(query=''))['data'], [])
        nb_id = self.make_notebook('NB_Search', 'd')
        e1_id = self.make_entry(
            notebook_id=nb_id,
            title='PCR Protocol',
            content='SharedNeedle in entry body',
            tags='entry_tag,2025',
        )
        self.make_entry(
            notebook_id=nb_id,
            title='TitleOnlyNeedle',
            content='plain body',
            tags='other_tag',
        )
        note_id = self.make_note(
            entry_id=e1_id,
            content='SharedNeedle and NoteOnlyNeedle',
            tags='note_only_tag',
        )

        all_hits = self.peb.search(Args(query='SharedNeedle'))
        self.assertEqual(len(all_hits['data']), 2)
        self.assertEqual(
            {r['Type'] for r in all_hits['data']}, {'entry', 'note'}
        )
        note_hit = next(r for r in all_hits['data'] if r['Type'] == 'note')
        self.assertEqual(note_hit['ID'], note_id)
        self.assertEqual(note_hit['EntryID'], e1_id)
        self.assertEqual(note_hit['NotebookID'], nb_id)
        self.assertEqual(note_hit['Title'], 'PCR Protocol')

        title_hit = self.peb.search(Args(query='TitleOnlyNeedle'))
        self.assertEqual(len(title_hit['data']), 1)
        self.assertEqual(title_hit['data'][0]['Type'], 'entry')

        note_only_hit = self.peb.search(Args(query='NoteOnlyNeedle'))
        self.assertEqual(len(note_only_hit['data']), 1)
        self.assertEqual(note_only_hit['data'][0]['Type'], 'note')

        entry_tag_id = self.peb.db.get_tag_by_name('entry_tag')[0]
        for tag_arg in (
            'entry_tag',
            ' entry_tag ',
            str(entry_tag_id),
            entry_tag_id,
            '2025',
        ):
            with self.subTest(tag_arg=tag_arg):
                res = self.peb.search(Args(query='SharedNeedle', tag=tag_arg))
                self.assertEqual(len(res['data']), 1)
                self.assertEqual(res['data'][0]['Type'], 'entry')
                self.assertEqual(res['data'][0]['ID'], e1_id)

        note_tag_id = self.peb.db.get_tag_by_name('note_only_tag')[0]
        for tag_arg in ('note_only_tag', str(note_tag_id)):
            res = self.peb.search(Args(query='SharedNeedle', tag=tag_arg))
            self.assertEqual(len(res['data']), 1)
            self.assertEqual(res['data'][0]['Type'], 'note')
            self.assertEqual(res['data'][0]['ID'], note_id)

        missing = self.peb.search(
            Args(query='SharedNeedle', tag='missing_tag')
        )
        self.assertEqual(missing['data'], [])
        self.assertIn('not found', missing['message'])

        self.assertEqual(
            len(self.peb.search(Args(query=''))['data']), 3
        )
        for edge_args in (
            Args(query='test%_[]'),
            Args(query='a' * 1000),
            Args(query='SharedNeedle', tag=9999),
        ):
            self.assertEqual(self.peb.search(edge_args)['data'], [])

    def test_like_wildcard_escaping(self):
        """Literal %, _, and \\ in search queries do not act as wildcards."""
        nb_id = self.make_notebook('WildNB', 'd')
        self.make_entry(
            notebook_id=nb_id,
            title='Alpha_1 50%',
            content='50% yield',
            tags='wtag',
        )
        self.make_entry(
            notebook_id=nb_id,
            title='Alphax1 500',
            content='500 yield',
            tags='wtag',
        )
        self.make_entry(
            notebook_id=nb_id, title='Gamma', content='foo_bar', tags='wtag'
        )
        self.make_entry(
            notebook_id=nb_id, title='Delta', content='fooxbar', tags='wtag'
        )
        e_bs = self.make_entry(
            notebook_id=nb_id, title='Epsilon', content='plain'
        )
        self.make_note(
            entry_id=e_bs, content='path a\\b here', tags='wtag'
        )

        self.assertEqual(
            [r['Title'] for r in self.peb.search(Args(query='50%'))['data']],
            ['Alpha_1 50%'],
        )
        self.assertEqual(
            [r['Title'] for r in self.peb.search(
                Args(query='Alpha_1', tag='wtag')
            )['data']],
            ['Alpha_1 50%'],
        )
        self.assertEqual(
            [r['Title'] for r in self.peb.search(
                Args(query='foo_bar', tag='wtag')
            )['data']],
            ['Gamma'],
        )
        bsl = self.peb.search(Args(query='a\\b', tag='wtag'))
        self.assertEqual(len(bsl['data']), 1)
        self.assertEqual(bsl['data'][0]['Type'], 'note')

        with self.assertRaises(ValueError):
            self.peb.db.search(None)

    def test_iso_timestamp_format(self):
        """Timestamps across all tables are stored as ISO-8601 strings."""
        att = self.make_file('src_ts/ts.txt', 'timestamp test')
        nb_id = self.make_notebook('TS_NB', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id, title='TS Entry', content='c',
            attachments=str(att)
        )
        self.make_note(entry_id=entry_id, content='TS Note')

        nb_row = self.peb.db.get_notebooks()[0]
        e_row = self.peb.db.get_entries(notebook_id=nb_id)[0]
        att_row = self.peb.db.get_attachments(entry_id=entry_id)[0]
        n_row = self.peb.db.get_notes(entry_id)[0]

        for ts in (nb_row[3], e_row[4], att_row[5], n_row[3]):
            self.assertIsInstance(ts, str)
            self.assertIsInstance(parse_ts(ts), datetime)

    def test_schema_fk_indexes_and_api_surface(self):
        """FK secondary indexes exist, 0.6.0 bumped, dead methods gone."""
        self.assertEqual(self.peb.version(Args())['data']['version'], '0.6.0')
        self.assertFalse(hasattr(Database, 'search_by_tag'))
        self.assertFalse(hasattr(self.peb, 'create_tag'))

        cur = self.peb.db.conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        names = {row[0] for row in cur.fetchall()}
        expected = {
            'idx_entries_notebook_id',
            'idx_notes_entry_id',
            'idx_attachments_entry_id',
            'idx_attachments_note_id',
            'idx_entry_tags_tag_id',
            'idx_note_tags_tag_id',
        }
        self.assertTrue(expected.issubset(names))

        for idx_name in expected:
            cur.execute(f'DROP INDEX {idx_name}')
        self.peb.db.conn.commit()
        self.assertTrue(self.peb.db.create_database())
        cur.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        self.assertTrue(expected.issubset({row[0] for row in cur.fetchall()}))

    def test_author_attribution_and_override(self):
        """Entries/notes use [user] name by default, overridden by --author."""
        nb_id = self.make_notebook('AuthNB', 'd')
        e_none = self.make_entry(
            notebook_id=nb_id, title='NoAuth', content='body authprobe'
        )
        e_cli = self.make_entry(
            notebook_id=nb_id,
            title='ExplicitAuth',
            content='body authprobe',
            author='  Dr. Ada  ',
        )
        self.peb.config['user'] = {'name': 'Default User'}
        e_cfg = self.make_entry(
            notebook_id=nb_id, title='CfgAuth', content='body authprobe'
        )
        n_cfg = self.make_note(entry_id=e_none, content='note authprobe')
        n_cli = self.make_note(
            entry_id=e_none, content='note authprobe 2', author='Grace'
        )

        entries = {
            e['ID']: e for e in self.peb.list_entries(
                Args(notebook_id=nb_id)
            )['data']
        }
        self.assertIsNone(entries[e_none]['Author'])
        self.assertEqual(entries[e_cli]['Author'], 'Dr. Ada')
        self.assertEqual(entries[e_cfg]['Author'], 'Default User')

        notes = {
            n['ID']: n for n in self.peb.list_notes(
                Args(entry_id=e_none)
            )['data']
        }
        self.assertEqual(notes[n_cfg]['Author'], 'Default User')
        self.assertEqual(notes[n_cli]['Author'], 'Grace')

        hits = {
            (r['Type'], r['ID']): r
            for r in self.peb.search(Args(query='authprobe'))['data']
        }
        self.assertEqual(hits[('entry', e_cli)]['Author'], 'Dr. Ada')
        self.assertEqual(hits[('note', n_cfg)]['Author'], 'Default User')
        self.assertEqual(hits[('note', n_cli)]['Author'], 'Grace')

        for bad_author in ('   ', 'bad\x00author'):
            self.assert_fail(
                self.peb.create_entry(
                    Args(
                        notebook_id=nb_id,
                        title='BadAuthE',
                        content='c',
                        author=bad_author,
                    )
                ),
                'Author name',
            )
            self.assert_fail(
                self.peb.create_note(
                    Args(entry_id=e_none, content='c', author=bad_author)
                ),
                'Author name',
            )

        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            for bad in ('   ', 'a\x00b', 123):
                self.assertIsNone(
                    self.peb.db.create_entry(
                        nb_id, f'Direct_{bad}', 'c', author=bad
                    )
                )
                self.assertIsNone(
                    self.peb.db.create_note(e_none, 'c', author=bad)
                )
        self.assertEqual(out.getvalue(), '')
        self.assertIn('Error creating entry', err.getvalue())
        self.assertIn('Error creating note', err.getvalue())
