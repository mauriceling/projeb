import os
from pathlib import Path
import shutil
import sqlite3
from unittest import mock
import zipfile

from peb import ProjEB
from tests.helpers import Args, ProjEBTestCase, write_ini


class TestProjEBBackupRestore(ProjEBTestCase):
    """ZIP backup/restore, online snapshot, and output guard tests."""

    def test_backup_restore_attachment_round_trip(self):
        """Backup and restore preserve DB rows, tags, and binary bytes."""
        entry_bytes = b'\x89PNG\r\n\x1a\nfake-png-bytes'
        note_bytes = b'note-attachment-round-trip'
        entry_file = self.make_file('src_rt/entry_data.bin', entry_bytes)
        note_file = self.make_file('src_rt/note_data.txt', note_bytes)

        nb_id = self.make_notebook('NB_RT', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='RT Entry',
            content='body',
            tags='tag1,tag2',
            attachments=str(entry_file),
        )
        note_id = self.make_note(
            entry_id=entry_id, content='RT Note', attachments=str(note_file)
        )
        orig_nb = self.peb.list_notebooks(None)['data']
        orig_tags = self.peb.list_tags(None)['data']
        orig_e_att = self.peb.db.get_attachments(entry_id=entry_id)
        orig_n_att = self.peb.db.get_attachments(note_id=note_id)

        bak_res = self.peb.backup(Args())
        bak_path = Path(self.assert_ok(bak_res, 'Backup created at')['path'])
        self.assertTrue(bak_path.is_file())

        self.peb.db.close()
        os.remove(self.db_file)
        shutil.rmtree(self.dirs['attachments'])

        self.peb = ProjEB(api_mode=True)
        rst_res = self.peb.restore(Args(backup_file=str(bak_path)))
        self.assert_ok(rst_res, 'Restore completed successfully')

        self.assertEqual(self.peb.list_notebooks(None)['data'], orig_nb)
        self.assertEqual(self.peb.list_tags(None)['data'], orig_tags)
        self.assertEqual(
            self.peb.db.get_attachments(entry_id=entry_id), orig_e_att
        )
        self.assertEqual(
            self.peb.db.get_attachments(note_id=note_id), orig_n_att
        )
        self.assertEqual(
            (self.dirs['attachments'] / orig_e_att[0][2]).read_bytes(),
            entry_bytes,
        )
        self.assertEqual(
            (self.dirs['attachments'] / orig_n_att[0][2]).read_bytes(),
            note_bytes,
        )

    def test_restore_custom_attachments_dir_name(self):
        """Restore writes attachments into configured dir even if renamed."""
        custom_root = self.base_dir / 'custom_restore'
        custom_root.mkdir()
        custom_db = custom_root / 'custom.db'
        custom_att = custom_root / 'stored_files'
        custom_ini = write_ini(
            custom_root / 'custom.ini',
            db_file=str(custom_db),
            att_dir=str(custom_att),
            bak_dir=str(custom_root / 'bak'),
            exp_dir=str(custom_root / 'exp'),
        )
        src_file = self.make_file('custom_restore/payload.txt', 'custom dir')

        self.peb.db.close()
        os.environ['PROJEB_CONFIG'] = str(custom_ini)
        self.peb = ProjEB(api_mode=True)

        nb_id = self.make_notebook('NB_Custom', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id,
            title='Custom Dir Entry',
            content='body',
            attachments=str(src_file),
        )
        stored_name = self.peb.db.get_attachments(entry_id=entry_id)[0][2]
        self.assertTrue((custom_att / stored_name).is_file())

        bak_path = Path(self.peb.backup(Args())['data']['path'])
        self.peb.db.close()
        custom_db.unlink()
        shutil.rmtree(custom_att)

        self.peb = ProjEB(api_mode=True)
        self.assert_ok(
            self.peb.restore(Args(backup_file=str(bak_path))),
            'Restore completed successfully',
        )
        self.assertEqual(
            (custom_att / stored_name).read_text(), 'custom dir'
        )
        self.assertFalse((custom_root / 'attachments').exists())

    def test_restore_rejects_invalid_archives_and_zip_slip(self):
        """Restore rejects missing, corrupt, zip-slip, and missing-DB zips."""
        self.make_notebook('NB_Intact', 'keep me')

        self.assert_fail(
            self.peb.restore(Args(backup_file='nonexistent.zip')),
            'Backup file not found',
        )
        invalid_zip = self.make_file('backups/invalid.zip', 'not a zip file')
        self.assert_fail(
            self.peb.restore(Args(backup_file=str(invalid_zip))), 'failed'
        )

        slip_zip = self.dirs['backups'] / 'zip_slip.zip'
        outside_file = self.base_dir / 'escaped.txt'
        with zipfile.ZipFile(slip_zip, 'w') as zf:
            zf.write(self.db_file, self.db_file.name)
            zf.writestr('attachments/../escaped.txt', 'malicious')
        self.assert_fail(
            self.peb.restore(Args(backup_file=str(slip_zip))), 'Restore failed'
        )
        self.assertFalse(outside_file.exists())
        self.assertEqual(len(self.peb.db.get_notebooks()), 1)

        if os.name == 'nt':
            drive_zip = self.dirs['backups'] / 'drive_rel.zip'
            with zipfile.ZipFile(drive_zip, 'w') as zf:
                zf.write(self.db_file, self.db_file.name)
                zf.writestr('attachments/C:escaped.txt', 'malicious')
            self.assert_fail(
                self.peb.restore(Args(backup_file=str(drive_zip))),
                'Restore failed',
            )
            self.assertEqual(len(self.peb.db.get_notebooks()), 1)

        no_db_zip = self.dirs['backups'] / 'no_db.zip'
        with zipfile.ZipFile(no_db_zip, 'w') as zf:
            zf.writestr('attachments/orphan.txt', 'hello')
        self.assert_fail(
            self.peb.restore(Args(backup_file=str(no_db_zip))),
            'Restore failed',
        )
        self.assertEqual(len(self.peb.db.get_notebooks()), 1)

    def test_restore_mid_extraction_failure_rolls_back_db_and_attachments(
        self,
    ):
        """Mid-extraction restore error preserves prior DB and attachments."""
        src = self.make_file('src_mid/att.txt', 'payload')
        nb_id = self.make_notebook('NB_Before', 'd1')
        self.make_entry(
            notebook_id=nb_id,
            title='Before Entry',
            content='body',
            attachments=str(src),
        )
        bak_path = Path(self.peb.backup(Args())['data']['path'])

        self.make_notebook('NB_After', 'd2')
        sentinel = self.dirs['attachments'] / 'live_sentinel.txt'
        sentinel.write_text('live_only', encoding='utf-8')

        with mock.patch(
            'peb.shutil.copyfileobj',
            side_effect=OSError('simulated extraction failure'),
        ):
            self.assert_fail(
                self.peb.restore(Args(backup_file=str(bak_path))),
                'Restore failed',
            )

        self.assertFalse(
            self.db_file.with_name(f'{self.db_file.name}.restore_bak').exists()
        )
        self.assertFalse(
            self.dirs['attachments'].with_name(
                f"{self.dirs['attachments'].name}.restore_tmp"
            ).exists()
        )
        self.assertEqual(
            {nb[1] for nb in self.peb.db.get_notebooks()},
            {'NB_Before', 'NB_After'},
        )
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding='utf-8'), 'live_only')

    def test_backup_output_guards_and_atomicity(self):
        """Backup --output, --overwrite, aliases, and CWD resolution work."""
        work_dir = self.base_dir / 'bak_cases'
        work_dir.mkdir()
        att_src = self.make_file('bak_cases/att_s8.txt', 's8-bytes')
        nb_id = self.make_notebook('S8NB', 'd')
        self.make_entry(
            notebook_id=nb_id,
            title='S8Entry',
            content='body',
            attachments=str(att_src),
        )

        bad_outputs = [
            ('   ', 'cannot be empty'),
            ('bad\x00.zip', 'NUL byte'),
            (str(work_dir), 'is a directory'),
            (str(self.db_file), 'cannot overwrite active database'),
            (
                str(self.dirs['attachments'] / 'inside.zip'),
                'inside attachments directory',
            ),
            (str(work_dir / 'missing_dir' / 'x.zip'), 'not writable'),
        ]
        if os.name == 'nt':
            bad_outputs.append(('C:rel_out.zip', 'Drive-relative'))
        for bad_out, expected in bad_outputs:
            with self.subTest(bad_out=bad_out):
                self.assert_fail(
                    self.peb.backup(Args(output=bad_out)), expected
                )

        if os.name == 'nt':
            self.assert_fail(
                self.peb.backup(Args(output=str(self.db_file).upper())),
                'cannot overwrite',
            )
            self.assert_fail(
                self.peb.backup(
                    Args(
                        output=str(self.dirs['attachments']).upper()
                        + '\\x.zip'
                    )
                ),
                'inside attachments',
            )

        link = work_dir / 'db_link.zip'
        link_created = False
        try:
            os.symlink(str(self.db_file), str(link))
            link_created = True
        except (OSError, NotImplementedError):
            if os.name != 'nt':
                self.fail('symlink creation unexpectedly unavailable')
        if link_created:
            self.assert_fail(
                self.peb.backup(Args(output=str(link), overwrite=True)),
                'cannot overwrite',
            )
        else:
            real_resolve = Path.resolve
            db_resolved = self.db_file.resolve()

            def _fake_resolve(path_obj, *args, **kwargs):
                if path_obj == link:
                    return db_resolved
                return real_resolve(path_obj, *args, **kwargs)

            with mock.patch.object(Path, 'resolve', _fake_resolve):
                self.assert_fail(
                    self.peb.backup(Args(output=str(link), overwrite=True)),
                    'cannot overwrite',
                )

        # Unwritable default backup dir
        blocker = self.make_file('bak_blocker.txt', 'not a dir')
        orig_bak_dir = self.peb.config['backup']['dir']
        try:
            self.peb.config['backup']['dir'] = str(blocker / 'nested')
            self.assert_fail(self.peb.backup(Args()), 'not writable')
        finally:
            self.peb.config['backup']['dir'] = orig_bak_dir

        # Read-only target file
        ro_target = self.make_file('bak_cases/readonly.zip', b'ro-keep')
        os.chmod(str(ro_target), 0o444)
        try:
            self.assert_fail(
                self.peb.backup(Args(output=str(ro_target))), 'not writable'
            )
            self.assertEqual(ro_target.read_bytes(), b'ro-keep')
        finally:
            os.chmod(str(ro_target), 0o666)

        # --overwrite refusal, mid-failure preservation, and round-trip
        custom_zip = self.make_file('bak_cases/custom.zip', b'orig-zip')
        self.assert_fail(
            self.peb.backup(Args(output=str(custom_zip))), 'already exists'
        )
        self.assertEqual(custom_zip.read_bytes(), b'orig-zip')

        with mock.patch(
            'peb.zipfile.ZipFile', side_effect=OSError('simulated zip error')
        ):
            self.assert_fail(
                self.peb.backup(Args(output=str(custom_zip), overwrite=True)),
                'Backup failed',
            )
        self.assertEqual(custom_zip.read_bytes(), b'orig-zip')
        self.assertEqual(list(work_dir.glob('.projeb_*.tmp')), [])

        self.assert_ok(
            self.peb.backup(Args(output=str(custom_zip), overwrite=True)),
            f'Backup created at {custom_zip}',
        )
        self.assertTrue(zipfile.is_zipfile(str(custom_zip)))
        self.assertEqual(list(work_dir.glob('.projeb_*.tmp')), [])

        # Restore round-trip from the overwritten custom backup
        self.peb.db.close()
        self.db_file.unlink()
        shutil.rmtree(str(self.dirs['attachments']))
        self.peb = ProjEB(api_mode=True)
        self.assert_ok(
            self.peb.restore(Args(backup_file=str(custom_zip))),
            'Restore completed successfully',
        )
        self.assertEqual(len(self.peb.db.get_notebooks()), 1)
        restored_files = list(self.dirs['attachments'].iterdir())
        self.assertEqual(len(restored_files), 1)
        self.assertEqual(
            restored_files[0].read_text(encoding='utf-8'), 's8-bytes'
        )

        # Relative --output resolves against CWD
        rel_cwd = self.base_dir / 'rel_cwd'
        rel_cwd.mkdir()
        orig_cwd = os.getcwd()
        try:
            os.chdir(str(rel_cwd))
            self.assert_ok(
                self.peb.backup(Args(output='rel_out.zip')),
                'Backup created at rel_out.zip',
            )
            self.assertTrue((rel_cwd / 'rel_out.zip').is_file())
            self.assertFalse((self.base_dir / 'rel_out.zip').exists())
        finally:
            os.chdir(orig_cwd)

        # Missing DB fails without creating output zip
        missing_zip = work_dir / 'should_not_exist.zip'
        self.peb.db.close()
        self.db_file.unlink()
        self.assert_fail(
            self.peb.backup(Args(output=str(missing_zip))),
            'Database file not found',
        )
        self.assertFalse(missing_zip.exists())

    def test_default_backup_collision_and_sorted_zip_members(self):
        """Same-second default backups fail; ZIP members are DB then sorted."""
        self.make_notebook('CollideNB', 'd')
        for name in ('zz.txt', 'aa.txt', 'mm.txt'):
            (self.dirs['attachments'] / name).write_text(
                name, encoding='utf-8'
            )

        with mock.patch('peb.datetime') as fake_dt:
            fake_dt.now.return_value.strftime.return_value = '20260101_000000'
            first = self.peb.backup(Args())
            target = self.dirs['backups'] / 'backup_20260101_000000.zip'
            self.assert_ok(first, f'Backup created at {target}')
            first_bytes = target.read_bytes()

            with zipfile.ZipFile(str(target)) as zf:
                names = zf.namelist()
            self.assertEqual(names[0], self.db_file.name)
            self.assertEqual(
                names[1:],
                ['attachments/aa.txt', 'attachments/mm.txt',
                 'attachments/zz.txt'],
            )

            self.make_notebook('CollideNB2', 'd')
            second = self.peb.backup(Args())
        self.assert_fail(second, 'already exists')
        self.assertEqual(target.read_bytes(), first_bytes)
        self.assertEqual(
            list(self.dirs['backups'].glob('.projeb_*.tmp')), []
        )

    def test_online_snapshot_and_failure_cleanup(self):
        """conn.backup() is used; closed handle opens own; error cleans tmp."""
        self.make_notebook('SnapNB', 'd')
        real_conn = self.peb.db.conn

        class _CountingConn:
            calls = 0

            def backup(self, target):
                type(self).calls += 1
                return real_conn.backup(target)

        self.peb.db.conn = _CountingConn()
        snap = self.base_dir / 'snap_proxy.db'
        try:
            self.peb._snapshot_database(self.db_file, snap)
        finally:
            self.peb.db.conn = real_conn
        self.assertEqual(_CountingConn.calls, 1)

        self.peb.db.close()
        own = self.base_dir / 'snap_own.db'
        self.peb._snapshot_database(self.db_file, own)
        for path in (snap, own):
            chk = sqlite3.connect(str(path))
            try:
                rows = chk.execute('SELECT name FROM notebooks').fetchall()
            finally:
                chk.close()
            self.assertEqual(rows, [('SnapNB',)])

        target = self.make_file('snap_fail/keep.zip', b'keep')
        with mock.patch.object(
            self.peb,
            '_snapshot_database',
            side_effect=sqlite3.Error('snap boom'),
        ):
            res = self.peb.backup(Args(output=str(target), overwrite=True))
        self.assert_fail(res, 'snap boom')
        self.assertEqual(target.read_bytes(), b'keep')
        self.assertEqual(
            list((self.base_dir / 'snap_fail').glob('.projeb_*.tmp')), []
        )

    def test_restore_legacy_v0_backup_auto_migrates(self):
        """Restoring a legacy v0 DB backup migrates to v1 with backup_dir."""
        from tests.test_migrations import _create_legacy_v0_db

        v0_db = self.base_dir / 'v0_src.db'
        _create_legacy_v0_db(v0_db, with_sample_data=True)
        zip_path = self.base_dir / 'v0_backup.zip'
        with zipfile.ZipFile(str(zip_path), 'w') as zf:
            zf.write(str(v0_db), self.db_file.name)

        res = self.peb.restore(Args(backup_file=str(zip_path)))
        self.assert_ok(res, 'Restore completed successfully')
        self.assertEqual(
            self.peb.db.conn.execute("PRAGMA user_version").fetchone()[0], 2
        )
        self.assertEqual(
            self.peb.db.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
        )
        self.assertIsNotNone(self.peb.db.get_notebook_by_name('LegacyNB'))
        pre_mig = list(
            self.dirs['backups'].glob('*_pre_migration_v0_to_v2_*.db')
        )
        self.assertEqual(len(pre_mig), 1)
