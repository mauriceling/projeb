import contextlib
import io
from unittest import mock

from tests.helpers import Args, ProjEBTestCase


class TestProjEBTags(ProjEBTestCase):
    """Tag creation, resolution, merging, renaming, linking, and cascade."""

    def test_idempotent_tag_creation(self):
        """create_tag is idempotent on padded names and rejects blanks."""
        tag_id1 = self.peb.db.create_tag('alpha')
        tag_id2 = self.peb.db.create_tag('  alpha  ')
        self.assertIsNotNone(tag_id1)
        self.assertEqual(tag_id1, tag_id2)

        for blank in ('', '   ', None):
            self.assertIsNone(self.peb.db.create_tag(blank))

        nb_id = self.make_notebook('TagNB', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='Tagged Entry',
            content='body',
            tags='alpha, beta, alpha, ',
        )
        note_id = self.make_note(
            entry_id=entry_id,
            content='Tagged Note',
            tags=' beta , alpha , gamma ',
        )

        self.assertEqual(
            [t[1] for t in self.peb.db.get_tags()],
            ['alpha', 'beta', 'gamma'],
        )
        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(entry_id)],
            ['alpha', 'beta'],
        )
        self.assertEqual(
            [t[1] for t in self.peb.db.get_note_tags(note_id)],
            ['alpha', 'beta', 'gamma'],
        )

        self.assertTrue(self.peb.db.add_tag_to_entry(entry_id, tag_id1))
        self.assertTrue(self.peb.db.add_tag_to_note(note_id, tag_id1))
        self.assertFalse(self.peb.db.add_tag_to_entry(entry_id, None))
        self.assertFalse(self.peb.db.add_tag_to_note(note_id, None))

    def test_legacy_padded_tag_names_are_found(self):
        """Legacy padded tag rows are matched without creating duplicates."""
        conn = self.peb.db.connect()
        conn.execute(
            'INSERT INTO tags(name, description) VALUES(?, ?)',
            (' legacy ', ''),
        )
        conn.commit()
        legacy_id = conn.execute(
            'SELECT id FROM tags WHERE name = ?', (' legacy ',)
        ).fetchone()[0]

        self.assertEqual(self.peb.db.create_tag('legacy'), legacy_id)
        self.assertEqual(self.peb.db.get_tag_by_name('legacy')[0], legacy_id)
        self.assertEqual(len(self.peb.db.get_tags()), 1)

        self.peb.db.create_tag('other')
        res = self.peb.merge_tags(Args(tags='other', new_tag='legacy'))
        self.assert_fail(res, 'already exists')

    def test_numeric_name_id_ambiguity_warns_and_prefers_id(self):
        """Numeric token matching ID and name picks ID and warns on stderr."""
        first_id = self.peb.db.create_tag('first')
        numeric_named_id = self.peb.db.create_tag(str(first_id))
        self.assertNotEqual(first_id, numeric_named_id)

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            resolved = self.peb._resolve_tag_id(str(first_id))
        self.assertEqual(resolved, first_id)
        self.assertIn('Warning', err.getvalue())

        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            self.assertEqual(self.peb._resolve_tag_id('first'), first_id)
        self.assertEqual(err2.getvalue(), '')

    def test_tag_link_validation_and_error_reporting(self):
        """Tag links validate owners/tags and report failures in messages."""
        tag_id = self.peb.db.create_tag('real')
        self.assertFalse(self.peb.db.add_tag_to_entry(9999, tag_id))
        self.assertFalse(self.peb.db.add_tag_to_note(9999, tag_id))

        nb_id = self.make_notebook('LinkNB', 'd')
        entry_id = self.make_entry(notebook_id=nb_id, title='E', content='c')
        self.assertFalse(self.peb.db.add_tag_to_entry(entry_id, 9999))
        self.assertTrue(self.peb.db.add_tag_to_entry(entry_id, tag_id))
        self.assertTrue(self.peb.db.add_tag_to_entry(entry_id, tag_id))

        conn = self.peb.db.connect()
        self.assertEqual(
            conn.execute('SELECT COUNT(*) FROM entry_tags').fetchone()[0], 1
        )
        self.assertEqual(
            conn.execute('SELECT COUNT(*) FROM note_tags').fetchone()[0], 0
        )

        with mock.patch.object(self.peb.db, 'create_tag', return_value=None):
            e_res = self.peb.create_entry(
                Args(
                    notebook_id=nb_id,
                    title='E2',
                    content='c',
                    tags='alpha,beta',
                )
            )
            e2_id = self.assert_ok(e_res, 'failed to link tag(s): alpha, beta')
            n_res = self.peb.create_note(
                Args(entry_id=e2_id['id'], content='n', tags='alpha')
            )
            self.assert_ok(n_res, 'failed to link tag(s): alpha')

    def test_merge_tags_by_id_name_and_mixed(self):
        """merge_tags handles names, IDs, multi-entry links, and refusals."""
        nb_id = self.make_notebook('MergeNB', 'd')
        e1_id = self.make_entry(
            notebook_id=nb_id, title='E1', content='b1', tags='t1, t2'
        )
        e2_id = self.make_entry(
            notebook_id=nb_id, title='E2', content='b2', tags='t2, t3'
        )
        note_id = self.make_note(
            entry_id=e1_id, content='Merge note', tags='t2, t3'
        )

        res1 = self.peb.merge_tags(Args(tags='t1, t2', new_tag='merged12'))
        data1 = self.assert_ok(res1, 'Tags merged successfully')
        merged12_id = self.peb.db.get_tag_by_name('merged12')[0]
        self.assertEqual(data1, {'id': merged12_id, 'name': 'merged12'})
        self.assertIsNone(self.peb.db.get_tag_by_name('t1'))
        self.assertIsNone(self.peb.db.get_tag_by_name('t2'))

        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(e1_id)], ['merged12']
        )
        self.assertEqual(
            sorted(t[1] for t in self.peb.db.get_entry_tags(e2_id)),
            ['merged12', 't3'],
        )
        self.assertEqual(
            sorted(t[1] for t in self.peb.db.get_note_tags(note_id)),
            ['merged12', 't3'],
        )

        res2 = self.peb.merge_tags(
            Args(tags=f'{merged12_id}, t3', new_tag='final')
        )
        self.assert_ok(res2, 'Tags merged successfully')
        for owner_tags in (
            self.peb.db.get_entry_tags(e1_id),
            self.peb.db.get_entry_tags(e2_id),
            self.peb.db.get_note_tags(note_id),
        ):
            self.assertEqual([t[1] for t in owner_tags], ['final'])

        self.peb.db.create_tag('extra')
        self.assert_fail(
            self.peb.merge_tags(Args(tags='final, extra', new_tag='final')),
            'already exists',
        )
        self.assertIsNotNone(self.peb.db.get_tag_by_name('extra'))
        self.assert_fail(
            self.peb.merge_tags(Args(tags='extra', new_tag='extra')),
            'already exists',
        )
        self.assert_fail(
            self.peb.merge_tags(
                Args(tags='final, nonexistent', new_tag='bad')
            ),
            'not found',
        )
        self.assert_fail(
            self.peb.merge_tags(Args(tags='final, 99999', new_tag='bad')),
            'not found',
        )
        self.assert_fail(self.peb.merge_tags(Args(tags=' , ', new_tag='bad')))
        self.assert_fail(self.peb.merge_tags(Args(tags='final', new_tag='  ')))

    def test_merge_tags_preserves_descriptions(self):
        """Source tag descriptions are concatenated when merging."""
        id1 = self.peb.db.create_tag('d1', 'first desc')
        id2 = self.peb.db.create_tag('d2', 'second desc')
        self.peb.db.create_tag('d3')
        res = self.peb.merge_tags(Args(tags='d1,d2,d3', new_tag='dm'))
        self.assert_ok(res, 'Tags merged successfully')
        self.assertEqual(
            self.peb.db.get_tag_by_name('dm')[2], 'first desc; second desc'
        )
        self.assertIsNone(self.peb.db.get_tag_by_id(id1))
        self.assertIsNone(self.peb.db.get_tag_by_id(id2))

    def test_rename_delete_add_remove_tag_and_cascade(self):
        """rename/delete/add/remove tag commands enforce rules and cascade."""
        self.make_notebook('TagOpsNB', 'd')
        entry_id = self.make_entry(
            notebook='TagOpsNB', title='TagEntry', content='body'
        )
        note_id = self.make_note(entry_id=entry_id, content='note')

        self.assert_ok(
            self.peb.add_tag(
                Args(notebook='TagOpsNB', entry='TagEntry', tag='orig_tag')
            )
        )
        self.assert_ok(self.peb.add_tag(Args(note_id=note_id, tag='note_tag')))
        self.assert_fail(
            self.peb.add_tag(
                Args(entry_id=entry_id, note_id=note_id, tag='bad')
            ),
            'not both',
        )
        self.assert_fail(self.peb.add_tag(Args(entry_id=entry_id, tag='  ')))
        self.assert_fail(self.peb.add_tag(Args(note_id=99999, tag='x')))

        self.assert_ok(
            self.peb.rename_tag(
                Args(old_tag='orig_tag', new_tag='renamed_tag')
            )
        )
        self.assertIsNotNone(self.peb.db.get_tag_by_name('renamed_tag'))
        self.assertIsNone(self.peb.db.get_tag_by_name('orig_tag'))

        self.assert_fail(
            self.peb.rename_tag(
                Args(old_tag='renamed_tag', new_tag='note_tag')
            ),
            'already exists',
        )
        self.assert_fail(
            self.peb.rename_tag(Args(old_tag='ghost', new_tag='other')),
            'not found',
        )

        conn = self.peb.db.connect()
        conn.execute(
            'INSERT INTO tags(name, description) VALUES(?, ?)',
            (' legacy_pad_ren ', ''),
        )
        conn.commit()
        src_tag_id = self.peb.db.create_tag('src_for_id_rename')
        self.assert_fail(
            self.peb.rename_tag(Args(old_tag=str(src_tag_id), new_tag='  '))
        )
        self.assert_fail(
            self.peb.rename_tag(
                Args(old_tag=str(src_tag_id), new_tag='legacy_pad_ren')
            ),
            'already exists',
        )
        ren_id = self.peb.rename_tag(
            Args(old_tag=str(src_tag_id), new_tag='renamed_by_id')
        )
        self.assertEqual(
            ren_id['data'], {'id': src_tag_id, 'name': 'renamed_by_id'}
        )

        # Idempotent re-link and cascade delete across entry_tags + note_tags
        self.assert_ok(
            self.peb.add_tag(Args(entry_id=entry_id, tag='renamed_by_id'))
        )
        self.assert_ok(
            self.peb.add_tag(Args(entry_id=entry_id, tag='renamed_by_id'))
        )
        self.assert_ok(
            self.peb.add_tag(Args(note_id=note_id, tag='renamed_by_id'))
        )
        del_live = self.peb.delete_tag(Args(tag=str(src_tag_id)))
        self.assertEqual(del_live['data'], {'id': src_tag_id})
        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(entry_id)],
            ['renamed_tag'],
        )
        self.assertEqual(
            [t[1] for t in self.peb.db.get_note_tags(note_id)],
            ['note_tag'],
        )

        self.assert_ok(
            self.peb.remove_tag(
                Args(notebook='TagOpsNB', entry='TagEntry', tag='renamed_tag')
            )
        )
        self.assert_fail(
            self.peb.remove_tag(Args(entry_id=entry_id, tag='renamed_tag')),
            'not linked',
        )
        self.assert_fail(
            self.peb.remove_tag(Args(entry_id=entry_id, tag='ghost_tag'))
        )
        self.assert_fail(
            self.peb.remove_tag(Args(note_id=99999, tag='note_tag'))
        )
        self.assert_ok(
            self.peb.remove_tag(Args(note_id=note_id, tag='note_tag'))
        )
        self.assert_fail(
            self.peb.remove_tag(Args(note_id=note_id, tag='note_tag')),
            'not linked',
        )

        self.assert_ok(self.peb.delete_tag(Args(tag='renamed_tag')))
        self.assertIsNone(self.peb.db.get_tag_by_name('renamed_tag'))
        self.assert_fail(
            self.peb.delete_tag(Args(tag='renamed_tag')), 'not found'
        )
