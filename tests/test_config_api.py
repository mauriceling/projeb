import contextlib
import io
import os
from pathlib import Path
import shutil
import sqlite3
from unittest import mock

from peb import ProjEB, _emit_api_json
from tests.helpers import Args, ProjEBTestCase, write_ini


class TestProjEBConfigAndAPI(ProjEBTestCase):
    """Configuration validation, relative paths, and --api contract."""

    def test_config_loading_and_fast_fail_validation(self):
        """Valid config creates dirs; invalid configs/DB paths fail fast."""
        for section in ('database', 'attachments', 'backup', 'export'):
            self.assertIn(section, self.peb.config)

        for dir_path in self.dirs.values():
            if dir_path.exists():
                shutil.rmtree(dir_path)
        local_peb = ProjEB(api_mode=True)
        try:
            for dir_path in self.dirs.values():
                self.assertTrue(dir_path.exists())
        finally:
            local_peb.db.close()

        bad_db_ini = write_ini(
            self.base_dir / 'bad_db.ini',
            db_file='/nonexistent/path/db.sqlite',
        )
        os.environ['PROJEB_CONFIG'] = str(bad_db_ini)
        with self.assertRaises((sqlite3.Error, RuntimeError, OSError)):
            ProjEB(api_mode=True)

        bad_files = [
            ('nonexistent', 'nonexistent.ini', None),
            ('blank_env', '   ', None),
            ('empty_env', '', None),
            ('dir_env', str(self.base_dir), None),
            ('empty_ini', self.make_file('bad_cfg/empty.ini', ''), None),
            (
                'partial_ini',
                self.make_file('bad_cfg/partial.ini', '[database]\nfile=a.db'),
                None,
            ),
            (
                'malformed_ini',
                self.make_file('bad_cfg/malformed.ini', 'not_a_section = 1\n'),
                None,
            ),
            (
                'blank_opt',
                write_ini(self.base_dir / 'bad_cfg/blank.ini', db_file='   '),
                None,
            ),
            (
                'nul_opt',
                write_ini(
                    self.base_dir / 'bad_cfg/nul.ini', db_file='bad\x00.db'
                ),
                None,
            ),
        ]
        for skip in (
            ('database', 'file'),
            ('attachments', 'dir'),
            ('backup', 'dir'),
            ('export', 'dir'),
        ):
            bad_files.append((
                f'missing_{skip[0]}',
                write_ini(
                    self.base_dir / f'bad_cfg/miss_{skip[0]}.ini', skip=skip
                ),
                skip[1],
            ))
        if os.name == 'nt':
            bad_files.append(('drive_rel_env', 'C:rel.ini', None))
            bad_files.append((
                'drive_rel_opt',
                write_ini(
                    self.base_dir / 'bad_cfg/drive.ini', db_file='C:rel.db'
                ),
                None,
            ))

        for label, cfg, expected_substr in bad_files:
            with self.subTest(case=label):
                os.environ['PROJEB_CONFIG'] = str(cfg)
                with self.assertRaises(RuntimeError) as ctx:
                    ProjEB(api_mode=True)
                if expected_substr is not None:
                    self.assertIn(expected_substr, str(ctx.exception))

        with mock.patch.object(os.environ, 'get', return_value='bad\x00.ini'):
            with self.assertRaises(RuntimeError):
                ProjEB(api_mode=True)

        pct_ini = write_ini(
            self.base_dir / 'bad_cfg/pct.ini', db_file='bin%x.db'
        )
        os.environ['PROJEB_CONFIG'] = str(pct_ini)
        pct_peb = ProjEB(api_mode=True)
        try:
            self.assertEqual(
                Path(pct_peb.config['database']['file']),
                self.base_dir / 'bad_cfg' / 'bin%x.db',
            )
        finally:
            pct_peb.db.close()

    def test_config_relative_paths_and_semver_version(self):
        """SemVer has 3 ints; relative INI paths anchor to config dir."""
        parts = self.peb.version(Args())['data']['version'].split('.')
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(p.isdigit() for p in parts))

        cfg_dir = self.base_dir / 'cfg%20dir'
        run_cwd = self.base_dir / 'other_cwd'
        cfg_dir.mkdir()
        run_cwd.mkdir()
        ini_path = cfg_dir / 'rel.ini'
        ini_path.write_text(
            '[database]\nfile = binder.db\n'
            '[attachments]\ndir = att\n'
            '[backup]\ndir = bak\n'
            '[export]\ndir = exp\n',
            encoding='utf-8-sig',
        )
        self.make_file('other_cwd/sample.txt', 'rel-cwd-attachment')

        orig_cwd = os.getcwd()
        local_peb = None
        try:
            os.environ['PROJEB_CONFIG'] = str(ini_path)
            os.chdir(str(run_cwd))
            local_peb = ProjEB(api_mode=True)

            self.assertEqual(
                Path(local_peb.config['database']['file']),
                cfg_dir / 'binder.db',
            )
            self.assertEqual(
                Path(local_peb.config['attachments']['dir']), cfg_dir / 'att'
            )
            self.assertEqual(
                Path(local_peb.config['backup']['dir']), cfg_dir / 'bak'
            )
            self.assertEqual(
                Path(local_peb.config['export']['dir']), cfg_dir / 'exp'
            )

            self.assertIsNotNone(
                local_peb.create_notebook(Args(name='RelNB', description='d'))[
                    'data'
                ]
            )
            self.assertIsNotNone(
                local_peb.create_entry(
                    Args(
                        notebook='RelNB',
                        title='RelEntry',
                        content='body',
                        attachments='sample.txt',
                    )
                )['data']
            )
            self.assertIn(
                'Data exported to', local_peb.export_data(Args())['message']
            )
            self.assertTrue(list((cfg_dir / 'exp').glob('export_*.json')))
            self.assertIn(
                'Backup created at', local_peb.backup(Args())['message']
            )
            bak_zips = list((cfg_dir / 'bak').glob('backup_*.zip'))
            self.assertEqual(len(bak_zips), 1)
            self.assertEqual(
                [p.name for p in run_cwd.iterdir()], ['sample.txt']
            )

            local_peb.db.close()
            (cfg_dir / 'binder.db').unlink()
            shutil.rmtree(str(cfg_dir / 'att'))
            local_peb = ProjEB(api_mode=True)
            rst = local_peb.restore(Args(backup_file=str(bak_zips[0])))
            self.assertEqual(rst['message'], 'Restore completed successfully')
            self.assertEqual(len(local_peb.db.get_notebooks()), 1)
            self.assertEqual(
                [p.name for p in run_cwd.iterdir()], ['sample.txt']
            )
        finally:
            if local_peb is not None and local_peb.db is not None:
                local_peb.db.close()
            os.chdir(orig_cwd)

    def test_output_handling(self):
        """_output returns dict in API mode and None + _last_ok in CLI mode."""
        peb_api = ProjEB(api_mode=True)
        peb_cli = ProjEB(api_mode=False)
        try:
            res = peb_api._output('Test message', {'key': 'value'})
            self.assertEqual(
                res, {'message': 'Test message', 'data': {'key': 'value'}}
            )
            self.assertTrue(peb_api._last_ok)

            with contextlib.redirect_stdout(io.StringIO()):
                cli_ok = peb_cli._output('Test message', {'key': 'value'})
                cli_fail = peb_cli._output('Failed message', None)
            self.assertIsNone(cli_ok)
            self.assertIsNone(cli_fail)
            self.assertFalse(peb_cli._last_ok)
        finally:
            if peb_api.db is not None:
                peb_api.db.close()
            if peb_cli.db is not None:
                peb_cli.db.close()

    def test_structured_api_data_payloads(self):
        """_emit_api_json validates shape; commands return structured data."""
        with self.assertRaises(TypeError):
            _emit_api_json('not-a-dict')
        with self.assertRaises(TypeError):
            _emit_api_json({'message': 'missing data key'})

        nb_id = self.make_notebook('S9NB', 'd')
        self.make_entry(
            notebook_id=nb_id,
            title='S9Entry',
            content='Body',
            tags='s9_a,s9_b',
        )

        merged = self.peb.merge_tags(Args(tags='s9_a,s9_b', new_tag='s9_m'))
        data = self.assert_ok(merged, 'Tags merged successfully')
        self.assertEqual(data['name'], 's9_m')
        self.assertIsInstance(data['id'], int)

        out_json = self.base_dir / 's9_export.json'
        out_zip = self.base_dir / 's9_backup.zip'
        self.assertEqual(
            self.peb.export_data(Args(output=str(out_json)))['data'],
            {'path': str(out_json)},
        )
        self.assert_fail(self.peb.export_data(Args(output=str(out_json))))

        with contextlib.redirect_stderr(io.StringIO()):
            imp = self.peb.import_data(Args(file=str(out_json)))
        self.assertEqual(
            imp['data'],
            {
                'path': str(out_json),
                'skipped_entries': 1,
                'skipped_notes': 0,
                'skipped_attachments': 0,
                'skipped_entry_links': 0,
            },
        )
        self.assert_fail(self.peb.import_data(Args(file='no_such_s9.json')))

        self.assertEqual(
            self.peb.backup(Args(output=str(out_zip)))['data'],
            {'path': str(out_zip)},
        )
        self.assert_fail(self.peb.backup(Args(output=str(out_zip))))

        self.assertEqual(
            self.peb.restore(Args(backup_file=str(out_zip)))['data'],
            {
                'backup_file': str(out_zip),
                'database': str(self.config_path.parent / 'test.db'),
                'attachments': str(self.dirs['attachments'].absolute()),
            },
        )
        self.assert_fail(
            self.peb.restore(Args(backup_file='no_such_s9.zip'))
        )

    def test_read_methods_propagate_sqlite_errors(self):
        """DAL read methods raise sqlite3.Error and controllers surface it."""
        nb_id = self.make_notebook('ErrNB', 'd')
        entry_id = self.make_entry(
            notebook_id=nb_id, title='ErrEntry', content='c'
        )

        with mock.patch.object(self.peb.db, 'connect', return_value=None):
            for call in (
                self.peb.db.get_notebooks,
                self.peb.db.get_tags,
                lambda: self.peb.db.get_notes(entry_id),
                lambda: self.peb.db.get_attachments(entry_id=entry_id),
            ):
                with self.assertRaises(sqlite3.Error):
                    call()

        for attr, err_msg, ctrl in (
            (
                'get_notebooks',
                'nb_err',
                lambda: self.peb.list_notebooks(Args()),
            ),
            ('get_tags', 'tag_err', lambda: self.peb.list_tags(Args())),
            (
                'get_notes',
                'note_err',
                lambda: self.peb.list_notes(Args(entry_id=entry_id)),
            ),
        ):
            with mock.patch.object(
                self.peb.db, attr, side_effect=sqlite3.Error(err_msg)
            ):
                self.assert_fail(ctrl(), err_msg)

    def test_database_errors_route_only_to_stderr(self):
        """Database error diagnostics never write to stdout."""
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(
            err_buf
        ):
            self.peb.db.create_notebook('DupErrNB', 'd1')
            self.assertIsNone(self.peb.db.create_notebook('DupErrNB', 'd2'))
            t1 = self.peb.db.create_tag('err_t1')
            t2 = self.peb.db.create_tag('err_t2')
            self.assertIsNone(self.peb.db.merge_tags([t1, t2], 'err_t1'))

        self.assertEqual(out_buf.getvalue(), '')
        self.assertIn('Error creating notebook', err_buf.getvalue())
        self.assertIn('Error merging tags', err_buf.getvalue())

    def test_optional_user_name_config(self):
        """Optional [user] name loads cleanly and rejects NUL bytes."""
        cfg = self.base_dir / 'user_cfg.ini'
        cfg.write_text(
            self.config_path.read_text(encoding='utf-8')
            + '\n[user]\nname =  Dr. Ada  \n',
            encoding='utf-8',
        )
        os.environ['PROJEB_CONFIG'] = str(cfg)
        user_peb = ProjEB(api_mode=True)
        try:
            self.assertEqual(user_peb._get_default_author(), 'Dr. Ada')
        finally:
            user_peb.db.close()

        blank_cfg = self.base_dir / 'blank_user_cfg.ini'
        blank_cfg.write_text(
            self.config_path.read_text(encoding='utf-8')
            + '\n[user]\nname =    \n',
            encoding='utf-8',
        )
        os.environ['PROJEB_CONFIG'] = str(blank_cfg)
        blank_peb = ProjEB(api_mode=True)
        try:
            self.assertIsNone(blank_peb._get_default_author())
        finally:
            blank_peb.db.close()

        bad_cfg = self.base_dir / 'bad_user_cfg.ini'
        bad_cfg.write_text(
            self.config_path.read_text(encoding='utf-8')
            + '\n[user]\nname = bad\x00name\n',
            encoding='utf-8',
        )
        os.environ['PROJEB_CONFIG'] = str(bad_cfg)
        with self.assertRaises(RuntimeError) as ctx:
            ProjEB(api_mode=True)
        self.assertIn('[user]', str(ctx.exception))
