import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import REPO_ROOT, ProjEBCLITestCase, write_ini


class TestProjEBCLIE2E(ProjEBCLITestCase):
    """Subprocess CLI, --api JSON/exit-code, batch wrapper, and docs tests."""

    def test_cli_tag_resolution_and_idempotency(self):
        """Idempotent tag creation, resolution by name/ID, and merge in CLI."""
        self.run_peb(
            'create-notebook', '--name', 'TestNotebook',
            '--description', 'TestDescription', expect_rc=0,
        )
        e_res = self.run_peb(
            'create-entry', '--notebook-id', '1', '--title', 'TaggedEntry',
            '--content', 'UniqueTagBody', '--tags', 'alpha,beta', expect_rc=0,
        )
        self.assertNotIn('UNIQUE constraint failed', e_res.stdout)

        n_res = self.run_peb(
            'create-note', '--entry-id', '1', '--content', 'NoteBody',
            '--tags', 'beta,gamma', expect_rc=0,
        )
        self.assertNotIn('UNIQUE constraint failed', n_res.stdout)

        for tag_arg in ('beta', '2'):
            res = self.run_peb(
                'search', '--query', 'UniqueTagBody', '--tag', tag_arg,
                expect_rc=0,
            )
            self.assertIn('UniqueTagBody', res.stdout)

        m_res = self.run_peb(
            'merge-tags', '--tags', 'alpha,beta', '--new-tag', 'merged_ab',
            expect_rc=0,
        )
        self.assertIn('Tags merged successfully', m_res.stdout)

        tags_out = self.run_peb('list-tags', expect_rc=0).stdout
        self.assertIn('merged_ab', tags_out)
        self.assertIn('gamma', tags_out)
        self.assertNotIn('alpha', tags_out)
        self.assertNotIn('beta', tags_out)

    def test_cli_attachment_storage_retrieval_and_backup_restore(self):
        """CLI attachment ingestion, list/export/open, and backup/restore."""
        src_dir = self.base_dir / 'cli_sources'
        src_dir.mkdir()
        comma_f1 = src_dir / 'data,run1.txt'
        comma_f2 = src_dir / 'second,file.txt'
        note_f = src_dir / 'note_cli.txt'
        comma_f1.write_bytes(b'step10-cli-payload')
        comma_f2.write_bytes(b'second-payload')
        note_f.write_bytes(b'cli note payload')

        self.run_peb('init', expect_rc=0)
        self.run_peb('create-notebook', '--name', '   ', expect_rc=1)
        nb = self.assert_api_json(
            self.run_peb('--api', 'create-notebook', '--name', 'AttachNB'), 0
        )
        nb_id = nb['data']['id']
        self.run_peb(
            'create-notebook', '--name', '  AttachNB  ', expect_rc=1
        )
        self.run_peb(
            'create-entry', '--notebook-id', str(nb_id),
            '--title', '   ', '--content', 'c', expect_rc=1,
        )

        # Comma-containing paths via repeatable --attachment & padded CSV
        ent = self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'AttachNB',
                '--title', 'Run 50%', '--content', 'foo_bar yield',
                '--attachment', str(comma_f1),
                '--attachment', str(comma_f2),
            ),
            0,
        )
        entry_id = ent['data']['id']
        self.run_peb(
            'create-entry', '--notebook', 'AttachNB',
            '--title', '  Run 50%  ', '--content', 'dup', expect_rc=1,
        )

        note = self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--entry-id', str(entry_id),
                '--content', 'NoteWithFile',
                '--attachments', f' {note_f} , ',
            ),
            0,
        )
        note_id = note['data']['id']

        self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--entry-id', str(entry_id),
                '--content', 'BadNote',
                '--attachments', str(src_dir / 'does_not_exist.txt'),
            ),
            1,
        )

        listed_e = self.assert_api_json(
            self.run_peb('--api', 'list-entries', '--notebook', 'AttachNB'), 0
        )
        self.assertEqual(listed_e['data'][0]['Attachments'], 2)
        listed_n = self.assert_api_json(
            self.run_peb('--api', 'list-notes', '--entry-id', str(entry_id)),
            0,
        )
        self.assertEqual(listed_n['data'][0]['Attachments'], 1)

        atts = self.assert_api_json(
            self.run_peb(
                '--api', 'list-attachments',
                '--notebook', 'AttachNB', '--entry', 'Run 50%',
            ),
            0,
        )
        self.assertEqual(len(atts['data']), 2)
        by_orig = {r['OriginalName']: r for r in atts['data']}
        att_id = by_orig['data,run1.txt']['ID']
        self.assertNotIn('Size', by_orig['data,run1.txt'])
        self.assertNotIn('Exists', by_orig['data,run1.txt'])
        self.assertEqual(
            len(
                self.assert_api_json(
                    self.run_peb(
                        '--api', 'list-attachments', '--note-id', str(note_id)
                    ),
                    0,
                )['data']
            ),
            1,
        )

        out_file = self.base_dir / 'exported.txt'
        exp_payload = self.assert_api_json(
            self.run_peb(
                '--api', 'export-attachment', '--id', str(att_id),
                '--output', str(out_file),
            ),
            0,
        )
        self.assertEqual(
            set(exp_payload['data'].keys()),
            {'id', 'original_name', 'stored_name', 'output_path', 'size'},
        )
        self.assertEqual(exp_payload['data']['size'], 18)
        self.assertEqual(out_file.read_bytes(), b'step10-cli-payload')
        self.run_peb(
            'export-attachment', '--id', str(att_id),
            '--output', str(out_file), expect_rc=1,
        )
        self.run_peb(
            'export-attachment', '--id', str(att_id),
            '--output', str(out_file), '--overwrite', expect_rc=0,
        )
        self.run_peb(
            'export-attachment', '--id', str(att_id),
            '--output', str(self.db_file), '--overwrite', expect_rc=1,
        )
        self.assert_api_json(
            self.run_peb('--api', 'open-attachment', '--id', '99999'), 1
        )

        # LIKE wildcard escaping in CLI search
        self.assertEqual(
            len(
                self.assert_api_json(
                    self.run_peb('--api', 'search', '--query', '50%'), 0
                )['data']
            ),
            1,
        )
        self.assertEqual(
            self.assert_api_json(
                self.run_peb('--api', 'search', '--query', '50_'), 0
            )['data'],
            [],
        )

        # Backup & restore round-trip preserving attachment bytes
        stored_contents = {
            p.name: p.read_bytes()
            for p in self.dirs['attachments'].iterdir()
        }
        self.assertEqual(len(stored_contents), 3)
        bak_res = self.assert_api_json(self.run_peb('--api', 'backup'), 0)
        bak_file = Path(bak_res['data']['path'])

        self.db_file.unlink()
        shutil.rmtree(self.dirs['attachments'])
        rst_res = self.run_peb(
            'restore', '--backup-file', str(bak_file), expect_rc=0
        )
        self.assertIn('Restore completed successfully', rst_res.stdout)
        self.assertEqual(
            {
                p.name: p.read_bytes()
                for p in self.dirs['attachments'].iterdir()
            },
            stored_contents,
        )

    def test_cli_lossless_export_output_and_import(self):
        """CLI export --output, collision-free import, and --api rejection."""
        att_file = self.base_dir / 'cli_sample.txt'
        att_file.write_text('cli export attachment', encoding='utf-8')

        self.run_peb(
            'create-notebook', '--name', 'ExportNB', '--description', 'Desc',
            expect_rc=0,
        )
        self.run_peb(
            'create-entry', '--notebook-id', '1', '--title', 'ExportEntry',
            '--content', 'UniqueExportBody', '--tags', 'alpha,beta',
            '--attachments', str(att_file), expect_rc=0,
        )
        self.run_peb(
            'create-note', '--entry-id', '1', '--content', 'ExportNoteBody',
            '--tags', 'beta,gamma', '--attachments', str(att_file),
            expect_rc=0,
        )

        custom_out = self.base_dir / 'cli_custom_export.json'
        exp_res = self.run_peb(
            'export', '--output', str(custom_out), expect_rc=0
        )
        self.assertIn(f'Data exported to {custom_out}', exp_res.stdout)
        self.assertTrue(custom_out.is_file())

        self.db_file.unlink()
        self.run_peb(
            'create-notebook', '--name', 'ExistingNB', '--description', 'Keep',
            expect_rc=0,
        )
        self.run_peb(
            'create-entry', '--notebook-id', '1', '--title', 'ExistingEntry',
            '--content', 'ExistingBody', '--tags', 'existing_only',
            expect_rc=0,
        )
        self.run_peb(
            'create-note', '--entry-id', '1', '--content', 'ExistingNote',
            '--tags', 'existing_only', expect_rc=0,
        )

        imp_res = self.run_peb(
            'import', '--file', str(custom_out), expect_rc=0
        )
        self.assertIn('Data imported successfully', imp_res.stdout)

        self.assertIn(
            'ExportNoteBody',
            self.run_peb('list-notes', '--entry-id', '2', expect_rc=0).stdout,
        )
        tags_out = self.run_peb('list-tags', expect_rc=0).stdout
        for tag in ('alpha', 'beta', 'gamma', 'existing_only'):
            self.assertIn(tag, tags_out)

        self.assertIn(
            'UniqueExportBody',
            self.run_peb(
                'search', '--query', 'UniqueExportBody', '--tag', 'alpha',
                expect_rc=0,
            ).stdout,
        )
        self.assertNotIn(
            'UniqueExportBody',
            self.run_peb(
                'search', '--query', 'UniqueExportBody',
                '--tag', 'existing_only', expect_rc=0,
            ).stdout,
        )

        bad_json = self.base_dir / 'bad_import.json'
        bad_json.write_text('[]', encoding='utf-8')
        self.assert_api_json(
            self.run_peb('--api', 'import', '--file', str(bad_json)), 1
        )

    def test_cli_subcommands_note_search_and_api_errors(self):
        """CLI subcommands, note search, and --api exit 1 failure matrix."""
        for cmd in (
            ('version',),
            ('--api', 'version'),
            ('help',),
            ('init',),
        ):
            self.run_peb(*cmd, expect_rc=0)

        self.run_peb(
            'create-notebook', '--name', 'LabNB', '--description', 'Desc',
            expect_rc=0,
        )
        self.run_peb(
            'rename-notebook', '--notebook', 'LabNB',
            '--new-name', 'RenamedNB', expect_rc=0,
        )
        self.run_peb(
            'set-notebook-status', '--notebook', 'RenamedNB',
            '--status', 'archived', expect_rc=0,
        )
        self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'RenamedNB',
                '--title', 'Blocked', '--content', 'Nope',
            ),
            1,
        )

        self.run_peb(
            'set-notebook-status', '--notebook', 'RenamedNB',
            '--status', 'active', expect_rc=0,
        )
        self.run_peb(
            'create-entry', '--notebook', 'RenamedNB', '--title', 'Exp1',
            '--content', 'EntryBody', expect_rc=0,
        )
        self.run_peb(
            'add-tag', '--notebook', 'RenamedNB', '--entry', 'Exp1',
            '--tag', 'exp_tag', expect_rc=0,
        )
        self.assertIn(
            'Exp1',
            self.run_peb(
                'list-entries', '--notebook', 'RenamedNB', '--tag', 'exp_tag',
                expect_rc=0,
            ).stdout,
        )

        n_res = self.run_peb(
            'create-note', '--notebook', 'RenamedNB', '--entry', 'Exp1',
            '--content', 'UniqueNoteNeedle', '--tags', 'note_only_cli',
            expect_rc=0,
        )
        self.assertIn('Note created successfully', n_res.stdout)
        self.assertIn(
            'UniqueNoteNeedle',
            self.run_peb(
                'list-notes', '--notebook', 'RenamedNB', '--entry', 'Exp1',
                expect_rc=0,
            ).stdout,
        )
        s_res = self.run_peb(
            'search', '--query', 'UniqueNoteNeedle', '--tag', 'note_only_cli',
            expect_rc=0,
        )
        self.assertIn('UniqueNoteNeedle', s_res.stdout)
        self.assertIn('note', s_res.stdout)

        self.run_peb(
            'rename-tag', '--old-tag', 'exp_tag', '--new-tag', 'exp_tag_v2',
            expect_rc=0,
        )
        self.run_peb(
            'remove-tag', '--notebook', 'RenamedNB', '--entry', 'Exp1',
            '--tag', 'exp_tag_v2', expect_rc=0,
        )
        self.run_peb('delete-tag', '--tag', 'exp_tag_v2', expect_rc=0)

        for bad_api_cmd in (
            ('--api', 'rename-notebook', '--notebook', 'NoSuchNB',
             '--new-name', 'X'),
            ('--api', 'rename-tag', '--old-tag', 'no_such_tag',
             '--new-tag', 'Y'),
            ('--api', 'delete-tag', '--tag', 'exp_tag_v2'),
            ('--api', 'remove-tag', '--notebook', 'RenamedNB',
             '--entry', 'Exp1', '--tag', 'note_only_cli'),
            ('--api', 'create-note', '--entry-id', '1',
             '--notebook', 'RenamedNB', '--entry', 'Exp1',
             '--content', 'Ambiguous'),
            ('--api', 'list-notes', '--notebook', 'RenamedNB'),
        ):
            with self.subTest(cmd=bad_api_cmd):
                self.assert_api_json(self.run_peb(*bad_api_cmd), 1)

    def test_cli_config_relative_paths_and_backup_output(self):
        """CLI resolves relative INI paths and backup --output/--overwrite."""
        cfg_root = self.base_dir / 'cfg_root'
        work_cwd = self.base_dir / 'work_cwd'
        (cfg_root / 'nested').mkdir(parents=True)
        work_cwd.mkdir()

        cfg_file = write_ini(
            cfg_root / 'rel_config.ini',
            db_file='nested/lab.db',
            att_dir='my_attachments',
            bak_dir='my_backups',
            exp_dir='my_exports',
        )
        (work_cwd / 'sample.txt').write_text(
            'cli-s8-payload', encoding='utf-8'
        )
        env = os.environ.copy()
        env['PROJEB_CONFIG'] = str(cfg_file)

        self.run_peb('init', env=env, cwd=work_cwd, expect_rc=0)
        self.run_peb(
            'create-notebook', '--name', 'CliS8NB', '--description', 'd',
            env=env, cwd=work_cwd, expect_rc=0,
        )
        self.run_peb(
            'create-entry', '--notebook', 'CliS8NB', '--title', 'CliS8Entry',
            '--content', 'Body', '--attachments', 'sample.txt',
            env=env, cwd=work_cwd, expect_rc=0,
        )
        self.run_peb('export', env=env, cwd=work_cwd, expect_rc=0)
        self.run_peb('backup', env=env, cwd=work_cwd, expect_rc=0)

        self.assertTrue((cfg_root / 'nested' / 'lab.db').is_file())
        self.assertTrue(list((cfg_root / 'my_attachments').iterdir()))
        self.assertTrue(list((cfg_root / 'my_backups').glob('backup_*.zip')))
        self.assertTrue(list((cfg_root / 'my_exports').glob('export_*.json')))
        self.assertEqual([p.name for p in work_cwd.iterdir()], ['sample.txt'])

        custom_zip = self.base_dir / 'cli_custom.zip'
        b1 = self.run_peb(
            'backup', '--output', str(custom_zip),
            env=env, cwd=work_cwd, expect_rc=0,
        )
        self.assertIn(f'Backup created at {custom_zip}', b1.stdout)
        first_bytes = custom_zip.read_bytes()

        b2 = self.run_peb(
            'backup', '--output', str(custom_zip),
            env=env, cwd=work_cwd, expect_rc=1,
        )
        self.assertIn('already exists', b2.stdout)
        self.assertEqual(custom_zip.read_bytes(), first_bytes)

        self.run_peb(
            'backup', '--output', str(custom_zip), '--overwrite',
            env=env, cwd=work_cwd, expect_rc=0,
        )

        (cfg_root / 'nested' / 'lab.db').unlink()
        shutil.rmtree(str(cfg_root / 'my_attachments'))
        rst = self.run_peb(
            'restore', '--backup-file', str(custom_zip),
            env=env, cwd=work_cwd, expect_rc=0,
        )
        self.assertIn('Restore completed successfully', rst.stdout)
        self.assertIn(
            'CliS8Entry',
            self.run_peb(
                'list-entries', '--notebook', 'CliS8NB',
                env=env, cwd=work_cwd, expect_rc=0,
            ).stdout,
        )
        restored_atts = list((cfg_root / 'my_attachments').iterdir())
        self.assertEqual(len(restored_atts), 1)
        self.assertEqual(
            restored_atts[0].read_text(encoding='utf-8'), 'cli-s8-payload'
        )
        self.assertEqual([p.name for p in work_cwd.iterdir()], ['sample.txt'])

    def test_cli_subprocess_api_json_and_exit_codes(self):
        """Subprocess --api emits JSON; CLI and --api exit 1/2 on errors."""
        ver = self.assert_api_json(self.run_peb('--api', 'version'), 0)
        self.assertEqual(ver['data']['version'], '0.5.0')
        hlp = self.assert_api_json(self.run_peb('--api', 'help'), 0)
        self.assertIn('usage', hlp['data'])

        self.assert_api_json(self.run_peb('--api', 'init'), 0)
        nb = self.assert_api_json(
            self.run_peb(
                '--api', 'create-notebook', '--name', 'ApiNB',
                '--description', 'd',
            ),
            0,
        )
        self.assertEqual(nb['data']['id'], 1)
        self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'ApiNB',
                '--title', 'ApiEntry', '--content', 'Hello',
                '--tags', 't1,t2',
            ),
            0,
        )
        mrg = self.assert_api_json(
            self.run_peb(
                '--api', 'merge-tags', '--tags', 't1,t2',
                '--new-tag', 't_merged',
            ),
            0,
        )
        self.assertEqual(mrg['data']['name'], 't_merged')

        exp_out = self.base_dir / 'api_export.json'
        self.assertEqual(
            self.assert_api_json(
                self.run_peb('--api', 'export', '--output', str(exp_out)), 0
            )['data']['path'],
            str(exp_out),
        )
        imp_proc = self.run_peb('--api', 'import', '--file', str(exp_out))
        self.assertEqual(
            self.assert_api_json(imp_proc, 0)['data']['skipped_entries'], 1
        )
        self.assertIn('Warning: Skipped duplicate', imp_proc.stderr)

        bak_out = self.base_dir / 'api_backup.zip'
        self.assertEqual(
            self.assert_api_json(
                self.run_peb('--api', 'backup', '--output', str(bak_out)), 0
            )['data']['path'],
            str(bak_out),
        )
        self.assertEqual(
            self.assert_api_json(
                self.run_peb(
                    '--api', 'restore', '--backup-file', str(bak_out)
                ),
                0,
            )['data']['backup_file'],
            str(bak_out),
        )

        for bad_api in (
            ('--api',),
            ('--api', 'create-notebook'),
            ('--api', 'create-notebook', '--name', 'ApiNB'),
            ('--api', 'export', '--output', str(exp_out)),
            ('--api', 'backup', '--output', str(bak_out)),
            ('--api', 'restore', '--backup-file', 'missing.zip'),
        ):
            self.assert_api_json(self.run_peb(*bad_api), 1)

        bad_env = self.env.copy()
        bad_env['PROJEB_CONFIG'] = str(self.base_dir / 'missing_cfg.ini')
        api_bad_cfg = self.assert_api_json(
            self.run_peb('--api', 'list-notebooks', env=bad_env), 1
        )
        self.assertIn(
            'Could not read configuration file', api_bad_cfg['message']
        )

        cli_bad_cfg = self.run_peb('list-notebooks', env=bad_env, expect_rc=1)
        self.assertEqual(cli_bad_cfg.stdout, '')
        self.assertIn('Error:', cli_bad_cfg.stderr)
        self.assertNotIn('Traceback', cli_bad_cfg.stderr)

        self.run_peb('create-notebook', '--name', 'ApiNB', expect_rc=1)
        self.run_peb('delete-tag', '--tag', 'no_such_tag', expect_rc=1)

        cli_trailing = self.run_peb(
            'create-notebook', '--name', 'TrailNB', '--api', expect_rc=2
        )
        self.assertEqual(cli_trailing.stdout, '')
        self.assertIn('unrecognized arguments', cli_trailing.stderr)

    @unittest.skipUnless(os.name == 'nt', 'Windows batch script test')
    def test_batch_wrapper_and_demo_modes(self):
        """use_peb.bat wrapper dispatch and demo modes work cleanly."""
        bat_path = str(REPO_ROOT / 'use_peb.bat')

        with tempfile.TemporaryDirectory(prefix='projeb_bat_') as tmp_dir:
            tmp = Path(tmp_dir)
            cfg_path = write_ini(
                tmp / 'test_bat.ini',
                db_file=str(tmp / 'bat_test.db'),
                att_dir=str(tmp / 'attachments'),
                bak_dir=str(tmp / 'backups'),
                exp_dir=str(tmp / 'exports'),
            )
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_path)
            env['PATH'] = (
                str(Path(sys.executable).parent)
                + os.pathsep
                + env.get('PATH', '')
            )

            wrap_ok = subprocess.run(
                ['cmd', '/c', bat_path, 'version'],
                cwd=tmp_dir, env=env, capture_output=True, text=True,
                timeout=15,
            )
            self.assertEqual(wrap_ok.returncode, 0, wrap_ok.stderr)
            self.assertIn('ProjEB version', wrap_ok.stdout)
            self.assertNotIn('Testing ProjEB Commands', wrap_ok.stdout)

            wrap_fail = subprocess.run(
                ['cmd', '/c', bat_path, '--api', 'delete-tag',
                 '--tag', 'missing_tag'],
                cwd=tmp_dir, env=env, capture_output=True, text=True,
                timeout=15,
            )
            self.assertEqual(wrap_fail.returncode, 1)
            self.assertNotIn('Testing ProjEB Commands', wrap_fail.stdout)

            demo_res = subprocess.run(
                ['cmd', '/c', bat_path],
                cwd=tmp_dir, env=env, capture_output=True, text=True,
                timeout=60,
            )
            self.assertEqual(demo_res.returncode, 0, demo_res.stderr)
            self.assertIn('ProjEB test commands completed.', demo_res.stdout)
            self.assertNotIn('Attachment file not found', demo_res.stdout)
            self.assertNotIn('unrecognized arguments', demo_res.stderr)
            self.assertTrue((tmp / 'export_data.json').is_file())
            self.assertTrue(list((tmp / 'backups').glob('backup_*.zip')))
            for stub in ('sample_data.csv', 'results.png', 'observation.jpg'):
                self.assertFalse((tmp / stub).exists())

        with tempfile.TemporaryDirectory(prefix='projeb_clean_') as clean_dir:
            env_no_cfg = os.environ.copy()
            env_no_cfg.pop('PROJEB_CONFIG', None)
            env_no_cfg['PATH'] = (
                str(Path(sys.executable).parent)
                + os.pathsep
                + env_no_cfg.get('PATH', '')
            )
            auto_res = subprocess.run(
                ['cmd', '/c', bat_path],
                cwd=clean_dir, env=env_no_cfg, capture_output=True, text=True,
                timeout=60,
            )
            self.assertEqual(auto_res.returncode, 0, auto_res.stderr)
            self.assertIn('ProjEB test commands completed.', auto_res.stdout)
            self.assertEqual(list(Path(clean_dir).iterdir()), [])

    def test_docs_and_requirements_alignment(self):
        """Verify requirements.txt, README.md metadata, and CLI commands."""
        license_text = (REPO_ROOT / 'LICENSE').read_text(encoding='utf-8')
        readme_text = (REPO_ROOT / 'README.md').read_text(encoding='utf-8')
        bat_text = (REPO_ROOT / 'use_peb.bat').read_text(encoding='utf-8')
        req_text = (REPO_ROOT / 'requirements.txt').read_text(
            encoding='utf-8'
        )
        req_lines = [
            line.strip()
            for line in req_text.splitlines()
            if line.strip() and not line.strip().startswith('#')
        ]

        self.assertIn('GNU GENERAL PUBLIC LICENSE', license_text)
        self.assertIn('Version 3', license_text)
        self.assertEqual(req_lines, ['tabulate==0.9.0'])

        self.assertIn('GPL-3.0', readme_text)
        self.assertNotIn('MIT License', readme_text)
        self.assertIn(
            'https://github.com/mauriceling/projeb.git', readme_text
        )
        self.assertNotIn('yourusername/projeb.git', readme_text)
        self.assertIn('unittest', readme_text)
        self.assertNotIn('pytest', readme_text)

        help_res = self.run_peb('--help', expect_rc=0)
        subcmd_match = re.search(r'\{([^}]+)\}', help_res.stdout)
        self.assertIsNotNone(subcmd_match)
        valid_subcmds = {s.strip() for s in subcmd_match.group(1).split(',')}
        subcmd_flags = {}

        def get_flags(subcmd):
            if subcmd not in subcmd_flags:
                sub_help = self.run_peb(subcmd, '--help', expect_rc=0)
                subcmd_flags[subcmd] = set(
                    re.findall(r'--[a-z0-9-]+', sub_help.stdout)
                )
            return subcmd_flags[subcmd]

        readme_cmds = []
        in_fence = False
        for raw_line in readme_text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith('```'):
                in_fence = not in_fence
                continue
            if (
                in_fence
                and stripped.startswith('python peb.py ')
                and '<command>' not in stripped
            ):
                readme_cmds.append(stripped)
        self.assertGreater(len(readme_cmds), 0)

        bat_cmds = []
        for raw_line in bat_text.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith('python ') or '%*' in stripped:
                continue
            cmd_part = stripped.split('||', 1)[0].strip()
            bat_cmds.append(cmd_part.replace('"%~dp0peb.py"', 'peb.py'))
        self.assertGreater(len(bat_cmds), 0)

        for source_name, cmd_list in (
            ('README.md', readme_cmds),
            ('use_peb.bat', bat_cmds),
        ):
            for cmd_line in cmd_list:
                tokens = shlex.split(cmd_line, posix=True)
                self.assertGreaterEqual(len(tokens), 3, cmd_line)
                args = tokens[2:]
                if args[0] == '--api':
                    args = args[1:]
                subcmd = args[0]
                self.assertIn(
                    subcmd, valid_subcmds, f'{source_name}: {cmd_line}'
                )
                allowed = get_flags(subcmd) | {'--help'}
                for tok in args[1:]:
                    if tok.startswith('--'):
                        self.assertIn(
                            tok, allowed, f'{source_name}: {cmd_line}'
                        )

        with tempfile.TemporaryDirectory(prefix='projeb_readme_') as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / 'data.csv').write_text('x,y\n1,2\n', encoding='utf-8')
            (tmp / 'results.png').write_text('png_stub\n', encoding='utf-8')
            cfg_path = write_ini(
                tmp / 'readme_test.ini',
                db_file=str(tmp / 'readme.db'),
                att_dir=str(tmp / 'attachments'),
                bak_dir=str(tmp / 'backups'),
                exp_dir=str(tmp / 'exports'),
            )
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_path)

            for cmd_line in readme_cmds:
                cli_args = shlex.split(cmd_line, posix=True)[2:]
                if cli_args[0] == 'restore':
                    backups = sorted((tmp / 'backups').glob('backup_*.zip'))
                    self.assertTrue(backups)
                    cli_args = ['restore', '--backup-file', str(backups[-1])]
                self.run_peb(*cli_args, env=env, cwd=tmp_dir, expect_rc=0)

    def test_cli_migrations_utc_and_author_attribution(self):
        """CLI & --api enforce UTC, --author/[user], and v0->v1 migration."""
        cfg_text = self.config_path.read_text(encoding='utf-8')
        self.config_path.write_text(
            cfg_text + '\n[user]\nname = Config Author\n',
            encoding='utf-8',
        )
        self.assert_api_json(self.run_peb('--api', 'init'), 0)
        self.assert_api_json(
            self.run_peb('--api', 'create-notebook', '--name', 'Step11NB'),
            0,
        )
        self.assert_api_json(
            self.run_peb(
                '--api', 'create-entry', '--notebook', 'Step11NB',
                '--title', 'EntryA', '--content', 'c', '--author', 'Dr. Ada',
            ),
            0,
        )
        self.assert_api_json(
            self.run_peb(
                '--api', 'create-note', '--notebook', 'Step11NB',
                '--entry', 'EntryA', '--content', 'note1',
            ),
            0,
        )
        entries_payload = self.assert_api_json(
            self.run_peb('--api', 'list-entries', '--notebook', 'Step11NB'),
            0,
        )
        e_row = entries_payload['data'][0]
        self.assertEqual(e_row['Author'], 'Dr. Ada')
        self.assertRegex(
            e_row['Created'],
            r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$',
        )
        notes_payload = self.assert_api_json(
            self.run_peb(
                '--api', 'list-notes', '--notebook', 'Step11NB',
                '--entry', 'EntryA',
            ),
            0,
        )
        self.assertEqual(notes_payload['data'][0]['Author'], 'Config Author')

        # Invalid --author exits 1 in both --api and plain CLI modes
        bad_auth = self.run_peb(
            '--api', 'create-entry', '--notebook', 'Step11NB',
            '--title', 'BadAuth', '--content', 'c', '--author', '   ',
        )
        self.assert_api_json(bad_auth, 1)
        bad_cli = self.run_peb(
            'create-entry', '--notebook', 'Step11NB',
            '--title', 'BadAuthCLI', '--content', 'c', '--author', '   ',
            expect_rc=1,
        )
        self.assertIn('Author name cannot be empty', bad_cli.stdout)
        self.assertNotIn('Traceback', bad_cli.stderr)

        # Legacy v0 DB auto-migrates via CLI with clean stdout JSON
        leg_dir = self.base_dir / 'legacy_cli'
        leg_dir.mkdir()
        leg_db = leg_dir / 'leg.db'
        conn = sqlite3.connect(str(leg_db))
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
                    created_at TIMESTAMP NOT NULL
                );
                INSERT INTO notebooks(id, name, description, created_at)
                VALUES(1, 'LegNB', 'd', '2025-01-01 00:00:00');
                INSERT INTO entries(
                    id, notebook_id, title, content, created_at
                )
                VALUES(1, 1, 'LegE', 'c', '2025-01-01 00:00:00');
                PRAGMA user_version = 0;
                """
            )
            conn.commit()
        finally:
            conn.close()

        leg_cfg = write_ini(
            leg_dir / 'leg.ini',
            db_file=str(leg_db),
            att_dir=str(leg_dir / 'att'),
            bak_dir=str(leg_dir / 'bak'),
            exp_dir=str(leg_dir / 'exp'),
        )
        leg_env = os.environ.copy()
        leg_env['PROJEB_CONFIG'] = str(leg_cfg)
        mig_proc = self.run_peb('--api', 'list-notebooks', env=leg_env)
        mig_json = self.assert_api_json(mig_proc, 0)
        self.assertEqual(mig_json['data'][0]['Name'], 'LegNB')
        self.assertIn(
            'Pre-migration database backup created:', mig_proc.stderr
        )

        # Orphan FK row in v0 DB causes clean exit 1 in CLI & --api
        orp_db = leg_dir / 'orphan.db'
        conn = sqlite3.connect(str(orp_db))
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
                    created_at TIMESTAMP NOT NULL
                );
                INSERT INTO entries(
                    id, notebook_id, title, content, created_at
                )
                VALUES(1, 999, 'Orphan', 'c', '2025-01-01 00:00:00');
                PRAGMA user_version = 0;
                """
            )
            conn.commit()
        finally:
            conn.close()
        orp_cfg = write_ini(
            leg_dir / 'orp.ini',
            db_file=str(orp_db),
            att_dir=str(leg_dir / 'att'),
            bak_dir=str(leg_dir / 'bak'),
            exp_dir=str(leg_dir / 'exp'),
        )
        orp_env = os.environ.copy()
        orp_env['PROJEB_CONFIG'] = str(orp_cfg)
        orp_proc = self.run_peb('--api', 'list-notebooks', env=orp_env)
        orp_json = self.assert_api_json(orp_proc, 1)
        self.assertIn('Cannot migrate database', orp_json['message'])

        orp_cli = self.run_peb('list-notebooks', env=orp_env, expect_rc=1)
        self.assertIn('Cannot migrate database', orp_cli.stderr)
        self.assertNotIn('Traceback', orp_cli.stderr)
