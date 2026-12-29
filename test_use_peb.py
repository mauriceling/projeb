import json
import unittest
import os
import re
import shlex
import subprocess
import sys
import tempfile
import shutil  # Add this import
from pathlib import Path
import time

class TestUsePebBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Setup test environment"""
        cls.original_config = os.environ.get('PROJEB_CONFIG', None)
        cls.batch_file = Path('use_peb.bat')
        
        # Verify batch file exists
        if not cls.batch_file.exists():
            raise FileNotFoundError("use_peb.bat not found")

    def setUp(self):
        """Set up test fixtures before each test method"""
        # Create local test directories with absolute paths
        self.test_dir = Path.cwd() / 'test_data'
        if self.test_dir.exists():
            shutil.rmtree(self.test_dir)
        self.test_dir.mkdir()
        
        self.db_file = self.test_dir / "test.db"
        
        # Create test directories with absolute paths
        self.dirs = {
            'attachments': self.test_dir / 'attachments',
            'backups': self.test_dir / 'backups',
            'exports': self.test_dir / 'exports'
        }
        
        # Create directories
        for dir_path in self.dirs.values():
            dir_path.mkdir(parents=True, exist_ok=True)
            
        # Create test configuration
        self.config_path = self.test_dir / 'test_config.ini'
        config_content = f"""
[database]
file = {str(self.db_file.absolute())}

[attachments]
dir = {str(self.dirs['attachments'].absolute())}

[backup]
dir = {str(self.dirs['backups'].absolute())}

[export]
dir = {str(self.dirs['exports'].absolute())}
"""
        self.config_path.write_text(config_content)
        
        # Set test configuration
        os.environ['PROJEB_CONFIG'] = str(self.config_path.absolute())

    def tearDown(self):
        """Clean up after each test"""
        try:
            # Close any open file handles
            time.sleep(0.1)  # Give time for handles to close
            
            # Remove test directory and all contents
            if self.test_dir.exists():
                # Force close any SQLite connections
                try:
                    import sqlite3
                    if self.db_file.exists():
                        conn = sqlite3.connect(self.db_file)
                        conn.close()
                except:
                    pass
                    
                # Remove directory with retries
                max_retries = 3
                for i in range(max_retries):
                    try:
                        shutil.rmtree(self.test_dir, ignore_errors=True)
                        break
                    except PermissionError:
                        time.sleep(0.5)
                        continue
                        
        finally:
            # Restore original config
            if self.original_config:
                os.environ['PROJEB_CONFIG'] = self.original_config
            else:
                os.environ.pop('PROJEB_CONFIG', None)

    def run_batch_command(self, command):
        """Helper method to run batch file commands"""
        try:
            # Split the command into parts to avoid shell interpretation issues
            cmd_parts = ['python', 'peb.py'] + command.split()
            
            # Add environment variables
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(self.config_path)
            
            result = subprocess.run(
                cmd_parts,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10,  # Increased timeout
                env=env,
                cwd=os.path.dirname(os.path.abspath(__file__))  # Set working directory
            )
            return result
        except subprocess.TimeoutExpired:
            self.fail(f"Command timed out: {command}")
        except Exception as e:
            self.fail(f"Command failed: {str(e)}")

    def test_notebook_creation(self):
        """Test notebook creation command"""
        result = self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.assertEqual(result.returncode, 0, 
                        f"Command failed with stderr: {result.stderr}")
        self.assertIn("Notebook created successfully", result.stdout)

    def test_entry_creation(self):
        """Test entry creation command"""
        # Create notebook first
        notebook_result = self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.assertEqual(notebook_result.returncode, 0, 
                        f"Notebook creation failed: {notebook_result.stderr}")
        
        # Create entry
        entry_result = self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent"'
        )
        self.assertEqual(entry_result.returncode, 0, 
                        f"Entry creation failed: {entry_result.stderr}")
        self.assertIn("Entry created successfully", entry_result.stdout)

    def test_note_creation(self):
        """Test note creation command"""
        # Create notebook and entry first
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent"'
        )
        
        # Create note
        note_result = self.run_batch_command(
            'create-note --entry-id 1 --content "TestNoteContent"'
        )
        self.assertEqual(note_result.returncode, 0, 
                        f"Note creation failed: {note_result.stderr}")
        self.assertIn("Note created successfully", note_result.stdout)

    def test_search_functionality(self):
        """Test search command"""
        # Create test data
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "UniqueSearchContent"'
        )
        
        # Search for unique content
        search_result = self.run_batch_command(
            'search --query "UniqueSearchContent"'
        )
        self.assertEqual(search_result.returncode, 0,
                        f"Search failed: {search_result.stderr}")
        self.assertIn("UniqueSearchContent", search_result.stdout)

    def test_tag_management(self):
        """Test tag management commands"""
        # Create notebook and entry with tags
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        
        # Create entry with tags
        entry_result = self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent" --tags "testtag1,testtag2"'
        )
        self.assertEqual(entry_result.returncode, 0,
                        f"Entry creation failed: {entry_result.stderr}")
        
        # List tags to verify creation
        list_result = self.run_batch_command('list-tags')
        self.assertEqual(list_result.returncode, 0,
                        f"Tag listing failed: {list_result.stderr}")
        self.assertIn("testtag1", list_result.stdout)
        self.assertIn("testtag2", list_result.stdout)
        
        # Merge tags
        merge_result = self.run_batch_command(
            'merge-tags --tags 1,2 --new-tag merged_tag'
        )
        self.assertEqual(merge_result.returncode, 0,
                        f"Tag merge failed: {merge_result.stderr}")
        self.assertIn("Tags merged successfully", merge_result.stdout)
        
        # Verify merged tag exists and old tags are gone
        final_list = self.run_batch_command('list-tags')
        self.assertEqual(final_list.returncode, 0)
        self.assertIn("merged_tag", final_list.stdout)
        self.assertNotIn("testtag1", final_list.stdout)
        self.assertNotIn("testtag2", final_list.stdout)

    def test_list_notebooks(self):
        """Test notebook listing command"""
        # Create a notebook
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        
        # List notebooks
        list_result = self.run_batch_command('list-notebooks')
        self.assertEqual(list_result.returncode, 0,
                        f"Listing notebooks failed: {list_result.stderr}")
        self.assertIn("TestNotebook", list_result.stdout)

    def test_list_notes(self):
        """Test note listing command"""
        # Create test data
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent"'
        )
        self.run_batch_command(
            'create-note --entry-id 1 --content "TestNoteContent"'
        )
        
        # List notes
        list_result = self.run_batch_command('list-notes --entry-id 1')
        self.assertEqual(list_result.returncode, 0,
                        f"Listing notes failed: {list_result.stderr}")
        self.assertIn("TestNoteContent", list_result.stdout)

    def test_backup_restore(self):
        """Test backup and restore functionality"""
        # Create test data
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent"'
        )
        
        # Create backup
        backup_result = self.run_batch_command('backup')
        self.assertEqual(backup_result.returncode, 0,
                        f"Backup failed with stderr: {backup_result.stderr}")
        self.assertIn("Backup created at", backup_result.stdout)
        
        # Get backup file path from output
        backup_file = None
        for line in backup_result.stdout.splitlines():
            if "Backup created at" in line:
                backup_file = Path(line.split("at")[-1].strip())
                backup_file = self.dirs['backups'] / backup_file.name
                break
        
        self.assertIsNotNone(backup_file, "Backup file path not found in output")
        self.assertTrue(backup_file.exists(), f"Backup file not found at {backup_file}")
        
        # Store original database content
        original_notebooks = self.run_batch_command('list-notebooks')
        
        # Clean up existing data
        try:
            if self.db_file.exists():
                self.db_file.unlink()
        except FileNotFoundError:
            pass
        
        self.assertFalse(self.db_file.exists(), "Database file still exists after removal")
        
        # Restore from backup - use raw string for path
        restore_cmd = f'restore --backup-file {backup_file}'
        restore_result = self.run_batch_command(restore_cmd)
        self.assertEqual(restore_result.returncode, 0,
                        f"Restore failed with stderr: {restore_result.stderr}")
        self.assertIn("Restore completed successfully", restore_result.stdout)
        
        # Verify restored data
        restored_notebooks = self.run_batch_command('list-notebooks')
        self.assertEqual(restored_notebooks.stdout, original_notebooks.stdout,
                        "Restored data doesn't match original")

    def test_export_import(self):
        """Test export and import functionality"""
        # Create test data
        self.run_batch_command(
            'create-notebook --name "TestNotebook" --description "TestDescription"'
        )
        self.run_batch_command(
            'create-entry --notebook-id 1 --title "TestEntry" --content "TestContent"'
        )
        
        # Export data
        export_result = self.run_batch_command('export')
        self.assertEqual(export_result.returncode, 0,
                        f"Export failed: {export_result.stderr}")
        self.assertIn("Data exported to", export_result.stdout)
        
        # Get export file path
        export_file = None
        for line in export_result.stdout.splitlines():
            if "Data exported to" in line:
                export_file = line.split("to")[-1].strip()
                break
                
        self.assertIsNotNone(export_file, "Export file path not found in output")
        
        # Clean up existing data
        os.remove(self.db_file)
        
        # Import data - using normalized path without quotes
        import_result = self.run_batch_command(f'import --file {export_file}')
        self.assertEqual(import_result.returncode, 0,
                        f"Import failed: {import_result.stderr}")
        self.assertIn("Data imported successfully", import_result.stdout)

        # Verify imported notebook and entry exist in the restored DB
        nb_list = self.run_batch_command('list-notebooks')
        self.assertEqual(nb_list.returncode, 0, nb_list.stderr)
        self.assertIn("TestNotebook", nb_list.stdout)
        entry_search = self.run_batch_command('search --query TestContent')
        self.assertEqual(entry_search.returncode, 0, entry_search.stderr)
        self.assertIn("TestEntry", entry_search.stdout)

    def test_tag_name_resolution_and_idempotency(self):
        """Test idempotent tag creation and name resolution in CLI mode"""
        self.run_batch_command(
            'create-notebook --name TestNotebook --description TestDescription'
        )
        entry_result = self.run_batch_command(
            'create-entry --notebook-id 1 --title TaggedEntry --content UniqueTagBody --tags alpha,beta'
        )
        self.assertEqual(entry_result.returncode, 0, entry_result.stderr)
        self.assertNotIn("UNIQUE constraint failed", entry_result.stdout)

        note_result = self.run_batch_command(
            'create-note --entry-id 1 --content NoteBody --tags beta,gamma'
        )
        self.assertEqual(note_result.returncode, 0, note_result.stderr)
        self.assertNotIn("UNIQUE constraint failed", note_result.stdout)

        search_by_name = self.run_batch_command('search --query UniqueTagBody --tag beta')
        self.assertEqual(search_by_name.returncode, 0, search_by_name.stderr)
        self.assertIn("UniqueTagBody", search_by_name.stdout)

        search_by_id = self.run_batch_command('search --query UniqueTagBody --tag 2')
        self.assertEqual(search_by_id.returncode, 0, search_by_id.stderr)
        self.assertIn("UniqueTagBody", search_by_id.stdout)

        merge_result = self.run_batch_command(
            'merge-tags --tags alpha,beta --new-tag merged_ab'
        )
        self.assertEqual(merge_result.returncode, 0, merge_result.stderr)
        self.assertIn("Tags merged successfully", merge_result.stdout)

        final_list = self.run_batch_command('list-tags')
        self.assertEqual(final_list.returncode, 0, final_list.stderr)
        self.assertIn("merged_ab", final_list.stdout)
        self.assertIn("gamma", final_list.stdout)
        self.assertNotIn("alpha", final_list.stdout)
        self.assertNotIn("beta", final_list.stdout)

    def test_attachment_storage_and_backup_restore_cli(self):
        """Test CLI attachment storage, missing-file API failure, and backup/restore round-trip."""
        src_dir = self.test_dir / 'cli_sources'
        src_dir.mkdir(exist_ok=True)
        entry_file = src_dir / 'entry_cli.txt'
        note_file = src_dir / 'note_cli.txt'
        entry_file.write_text('cli entry payload')
        note_file.write_text('cli note payload')

        nb_res = self.run_batch_command(
            'create-notebook --name AttachNB --description Desc'
        )
        self.assertEqual(nb_res.returncode, 0, nb_res.stderr)

        # Use explicit subprocess.run list for whitespace-padded CSV
        env = os.environ.copy()
        env['PROJEB_CONFIG'] = str(self.config_path)
        entry_res = subprocess.run(
            [
                'python', 'peb.py', 'create-entry',
                '--notebook-id', '1',
                '--title', 'CLI_Attach_Entry',
                '--content', 'Body',
                '--attachments', f" {entry_file} , "
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=10,
            env=env,
            cwd=os.path.dirname(os.path.abspath(__file__))
        )
        self.assertEqual(entry_res.returncode, 0, entry_res.stderr)
        self.assertIn("Entry created successfully", entry_res.stdout)

        note_res = self.run_batch_command(
            f'create-note --entry-id 1 --content NoteWithFile --attachments {note_file}'
        )
        self.assertEqual(note_res.returncode, 0, note_res.stderr)
        self.assertIn("Note created successfully", note_res.stdout)

        stored_files = list(self.dirs['attachments'].iterdir())
        self.assertEqual(len(stored_files), 2)
        stored_contents = {p.name: p.read_bytes() for p in stored_files}
        self.assertEqual(
            set(stored_contents.values()),
            {b'cli entry payload', b'cli note payload'}
        )

        # --api create-note with missing attachment must exit 1
        missing_res = subprocess.run(
            [
                'python', 'peb.py', '--api', 'create-note',
                '--entry-id', '1',
                '--content', 'BadNote',
                '--attachments', str(src_dir / 'does_not_exist.txt')
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=10,
            env=env,
            cwd=os.path.dirname(os.path.abspath(__file__))
        )
        self.assertEqual(missing_res.returncode, 1)

        # Backup, wipe DB and attachments dir, then restore
        backup_res = self.run_batch_command('backup')
        self.assertEqual(backup_res.returncode, 0, backup_res.stderr)
        backup_file = None
        for line in backup_res.stdout.splitlines():
            if "Backup created at" in line:
                backup_file = self.dirs['backups'] / Path(line.split("at")[-1].strip()).name
                break
        self.assertIsNotNone(backup_file)

        os.remove(self.db_file)
        shutil.rmtree(self.dirs['attachments'])

        restore_res = self.run_batch_command(f'restore --backup-file {backup_file}')
        self.assertEqual(restore_res.returncode, 0, restore_res.stderr)
        self.assertIn("Restore completed successfully", restore_res.stdout)

        restored_contents = {
            p.name: p.read_bytes()
            for p in self.dirs['attachments'].iterdir()
        }
        self.assertEqual(restored_contents, stored_contents)

    def test_lossless_export_output_and_import_cli(self):
        """Test CLI export --output, collision-free import, and --api malformed rejection."""
        src_dir = self.test_dir / 'cli_export_src'
        src_dir.mkdir(exist_ok=True)
        att_file = src_dir / 'cli_sample.txt'
        att_file.write_text('cli export attachment', encoding='utf-8')

        self.assertEqual(
            self.run_batch_command(
                'create-notebook --name ExportNB --description ExportDesc'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                f'create-entry --notebook-id 1 --title ExportEntry '
                f'--content UniqueExportBody --tags alpha,beta '
                f'--attachments {att_file}'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                f'create-note --entry-id 1 --content ExportNoteBody '
                f'--tags beta,gamma --attachments {att_file}'
            ).returncode,
            0
        )

        custom_out = self.test_dir / 'cli_custom_export.json'
        exp_res = self.run_batch_command(f'export --output {custom_out}')
        self.assertEqual(exp_res.returncode, 0, exp_res.stderr)
        self.assertIn(f"Data exported to {custom_out}", exp_res.stdout)
        self.assertTrue(custom_out.is_file())

        # Wipe DB and pre-populate colliding ID=1 records
        os.remove(self.db_file)
        self.assertEqual(
            self.run_batch_command(
                'create-notebook --name ExistingNB --description Keep'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'create-entry --notebook-id 1 --title ExistingEntry '
                '--content ExistingBody --tags existing_only'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'create-note --entry-id 1 --content ExistingNote '
                '--tags existing_only'
            ).returncode,
            0
        )

        imp_res = self.run_batch_command(f'import --file {custom_out}')
        self.assertEqual(imp_res.returncode, 0, imp_res.stderr)
        self.assertIn("Data imported successfully", imp_res.stdout)

        notes_res = self.run_batch_command('list-notes --entry-id 2')
        self.assertEqual(notes_res.returncode, 0, notes_res.stderr)
        self.assertIn("ExportNoteBody", notes_res.stdout)

        tags_res = self.run_batch_command('list-tags')
        self.assertEqual(tags_res.returncode, 0, tags_res.stderr)
        for tag in ('alpha', 'beta', 'gamma', 'existing_only'):
            self.assertIn(tag, tags_res.stdout)

        search_ok = self.run_batch_command(
            'search --query UniqueExportBody --tag alpha'
        )
        self.assertEqual(search_ok.returncode, 0, search_ok.stderr)
        self.assertIn("UniqueExportBody", search_ok.stdout)

        search_isolated = self.run_batch_command(
            'search --query UniqueExportBody --tag existing_only'
        )
        self.assertEqual(search_isolated.returncode, 0, search_isolated.stderr)
        self.assertNotIn("UniqueExportBody", search_isolated.stdout)

        bad_json = self.test_dir / 'bad_import.json'
        bad_json.write_text('[]', encoding='utf-8')
        env = os.environ.copy()
        env['PROJEB_CONFIG'] = str(self.config_path)
        bad_res = subprocess.run(
            ['python', 'peb.py', '--api', 'import', '--file', str(bad_json)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=10,
            env=env,
            cwd=os.path.dirname(os.path.abspath(__file__))
        )
        self.assertEqual(bad_res.returncode, 1)

    def test_step6_cli_subcommands_and_note_search(self):
        """Test init, version, help, notebook rename/status, list-entries, tag ops, and note search."""
        env = os.environ.copy()
        env['PROJEB_CONFIG'] = str(self.config_path)
        cwd = os.path.dirname(os.path.abspath(__file__))

        for cmd in (
            ['python', 'peb.py', 'version'],
            ['python', 'peb.py', '--api', 'version'],
            ['python', 'peb.py', 'help'],
            ['python', 'peb.py', 'init'],
        ):
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10,
                env=env,
                cwd=cwd
            )
            self.assertEqual(res.returncode, 0, res.stderr)

        self.assertEqual(
            self.run_batch_command(
                'create-notebook --name LabNB --description Desc'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'rename-notebook --notebook LabNB --new-name RenamedNB'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'set-notebook-status --notebook RenamedNB --status archived'
            ).returncode,
            0
        )

        # Archived notebook blocks create-entry in --api mode (exit 1)
        blocked = subprocess.run(
            [
                'python', 'peb.py', '--api', 'create-entry',
                '--notebook', 'RenamedNB',
                '--title', 'Blocked',
                '--content', 'Nope'
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=10,
            env=env,
            cwd=cwd
        )
        self.assertEqual(blocked.returncode, 1)

        # Re-activate and create entry + note via --notebook + --entry
        self.assertEqual(
            self.run_batch_command(
                'set-notebook-status --notebook RenamedNB --status active'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'create-entry --notebook RenamedNB --title Exp1 --content EntryBody'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'add-tag --notebook RenamedNB --entry Exp1 --tag exp_tag'
            ).returncode,
            0
        )
        list_e = self.run_batch_command(
            'list-entries --notebook RenamedNB --tag exp_tag'
        )
        self.assertEqual(list_e.returncode, 0, list_e.stderr)
        self.assertIn('Exp1', list_e.stdout)

        note_res = self.run_batch_command(
            'create-note --notebook RenamedNB --entry Exp1 '
            '--content UniqueNoteNeedle --tags note_only_cli'
        )
        self.assertEqual(note_res.returncode, 0, note_res.stderr)
        self.assertIn('Note created successfully', note_res.stdout)

        list_n = self.run_batch_command(
            'list-notes --notebook RenamedNB --entry Exp1'
        )
        self.assertEqual(list_n.returncode, 0, list_n.stderr)
        self.assertIn('UniqueNoteNeedle', list_n.stdout)

        # Search finds note by note-only tag
        search_n = self.run_batch_command(
            'search --query UniqueNoteNeedle --tag note_only_cli'
        )
        self.assertEqual(search_n.returncode, 0, search_n.stderr)
        self.assertIn('UniqueNoteNeedle', search_n.stdout)
        self.assertIn('note', search_n.stdout)

        # rename-tag, remove-tag, delete-tag
        self.assertEqual(
            self.run_batch_command(
                'rename-tag --old-tag exp_tag --new-tag exp_tag_v2'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command(
                'remove-tag --notebook RenamedNB --entry Exp1 --tag exp_tag_v2'
            ).returncode,
            0
        )
        self.assertEqual(
            self.run_batch_command('delete-tag --tag exp_tag_v2').returncode,
            0
        )

        # --api failure exit code 1 checks for Step 6 commands
        for bad_api_cmd in (
            ['python', 'peb.py', '--api', 'rename-notebook',
             '--notebook', 'NoSuchNB', '--new-name', 'X'],
            ['python', 'peb.py', '--api', 'rename-tag',
             '--old-tag', 'no_such_tag', '--new-tag', 'Y'],
            ['python', 'peb.py', '--api', 'delete-tag',
             '--tag', 'exp_tag_v2'],
            ['python', 'peb.py', '--api', 'remove-tag',
             '--notebook', 'RenamedNB', '--entry', 'Exp1', '--tag', 'note_only_cli'],
            ['python', 'peb.py', '--api', 'create-note',
             '--entry-id', '1', '--notebook', 'RenamedNB', '--entry', 'Exp1',
             '--content', 'Ambiguous'],
            ['python', 'peb.py', '--api', 'list-notes',
             '--notebook', 'RenamedNB'],
        ):
            bad_api_res = subprocess.run(
                bad_api_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10,
                env=env,
                cwd=cwd
            )
            self.assertEqual(
                bad_api_res.returncode, 1, f"Expected exit 1 for {bad_api_cmd}"
            )

    @unittest.skipUnless(os.name == 'nt', 'Windows batch script test')
    def test_batch_wrapper_and_demo_modes(self):
        """Test use_peb.bat wrapper dispatch and demo modes."""
        repo_dir = Path(__file__).resolve().parent
        bat_path = str(repo_dir / 'use_peb.bat')

        with tempfile.TemporaryDirectory(prefix='projeb_bat_') as tmp_dir:
            tmp = Path(tmp_dir)
            cfg_path = tmp / 'test_bat.ini'
            cfg_path.write_text(
                '\n'.join([
                    '[database]',
                    f'file = {tmp / "bat_test.db"}',
                    '[attachments]',
                    f'dir = {tmp / "attachments"}',
                    '[backup]',
                    f'dir = {tmp / "backups"}',
                    '[export]',
                    f'dir = {tmp / "exports"}',
                ]),
                encoding='utf-8'
            )

            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_path)
            env['PATH'] = (
                str(Path(sys.executable).parent)
                + os.pathsep
                + env.get('PATH', '')
            )

            # 1. Wrapper success mode must not fall through into demo mode
            wrap_ok = subprocess.run(
                ['cmd', '/c', bat_path, 'version'],
                cwd=tmp_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=15
            )
            self.assertEqual(wrap_ok.returncode, 0, wrap_ok.stderr)
            self.assertIn('ProjEB version', wrap_ok.stdout)
            self.assertNotIn('Testing ProjEB Commands', wrap_ok.stdout)

            # 2. Wrapper --api failure must propagate exit code 1
            wrap_fail = subprocess.run(
                [
                    'cmd', '/c', bat_path, '--api', 'delete-tag',
                    '--tag', 'missing_tag'
                ],
                cwd=tmp_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=15
            )
            self.assertEqual(wrap_fail.returncode, 1)
            self.assertNotIn('Testing ProjEB Commands', wrap_fail.stdout)

            # 3. Demo mode with PROJEB_CONFIG produces export + backup
            demo_res = subprocess.run(
                ['cmd', '/c', bat_path],
                cwd=tmp_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60
            )
            self.assertEqual(demo_res.returncode, 0, demo_res.stderr)
            self.assertIn('ProjEB test commands completed.', demo_res.stdout)
            self.assertNotIn('Attachment file not found', demo_res.stdout)
            self.assertNotIn('unrecognized arguments', demo_res.stderr)
            self.assertTrue((tmp / 'export_data.json').is_file())
            self.assertTrue(list((tmp / 'backups').glob('backup_*.zip')))
            # Created placeholder attachments are cleaned up
            for stub in ('sample_data.csv', 'results.png', 'observation.jpg'):
                self.assertFalse((tmp / stub).exists())

        # 4. Demo mode without PROJEB_CONFIG uses %TEMP% and leaves CWD clean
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
                cwd=clean_dir,
                env=env_no_cfg,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60
            )
            self.assertEqual(auto_res.returncode, 0, auto_res.stderr)
            self.assertIn('ProjEB test commands completed.', auto_res.stdout)
            self.assertEqual(list(Path(clean_dir).iterdir()), [])

    def test_docs_and_requirements_alignment(self):
        """Verify requirements.txt, README.md metadata, and CLI commands."""
        repo_dir = Path(__file__).resolve().parent
        peb_py = str(repo_dir / 'peb.py')
        license_text = (repo_dir / 'LICENSE').read_text(encoding='utf-8')
        readme_text = (repo_dir / 'README.md').read_text(encoding='utf-8')
        bat_text = (repo_dir / 'use_peb.bat').read_text(encoding='utf-8')
        req_text = (repo_dir / 'requirements.txt').read_text(encoding='utf-8')
        req_lines = [
            line.strip()
            for line in req_text.splitlines()
            if line.strip() and not line.strip().startswith('#')
        ]

        self.assertIn('GNU GENERAL PUBLIC LICENSE', license_text)
        self.assertIn('Version 3', license_text)
        self.assertEqual(
            req_lines,
            ['tabulate==0.9.0'],
            f"requirements.txt must list only ['tabulate==0.9.0'], "
            f"got {req_lines!r}"
        )

        self.assertIn('GPL-3.0', readme_text)
        self.assertNotIn('MIT License', readme_text)
        self.assertIn('https://github.com/mauriceling/projeb.git', readme_text)
        self.assertNotIn('yourusername/projeb.git', readme_text)
        self.assertIn('unittest', readme_text)
        self.assertNotIn('pytest', readme_text)

        # Extract authoritative subcommands and flags from peb.py --help
        help_res = subprocess.run(
            [sys.executable, peb_py, '--help'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=10,
            cwd=str(repo_dir)
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        subcmd_match = re.search(r'\{([^}]+)\}', help_res.stdout)
        self.assertIsNotNone(
            subcmd_match, 'Could not parse subcommands from peb.py --help'
        )
        valid_subcmds = {s.strip() for s in subcmd_match.group(1).split(',')}
        subcmd_flags = {}

        def get_flags(subcmd):
            if subcmd not in subcmd_flags:
                sub_help = subprocess.run(
                    [sys.executable, peb_py, subcmd, '--help'],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=10,
                    cwd=str(repo_dir)
                )
                self.assertEqual(sub_help.returncode, 0, sub_help.stderr)
                subcmd_flags[subcmd] = set(
                    re.findall(r'--[a-z0-9-]+', sub_help.stdout)
                )
            return subcmd_flags[subcmd]

        # Collect concrete peb.py commands from README.md fenced code blocks
        readme_cmds = []
        in_fence = False
        for raw_line in readme_text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith('```'):
                in_fence = not in_fence
                continue
            if in_fence and stripped.startswith('python peb.py '):
                if '<command>' in stripped:
                    continue
                readme_cmds.append(stripped)
        self.assertGreater(
            len(readme_cmds), 0, 'No peb.py commands found in README.md'
        )

        # Collect concrete peb.py commands from use_peb.bat demo section
        bat_cmds = []
        for raw_line in bat_text.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith('python ') or '%*' in stripped:
                continue
            cmd_part = stripped.split('||', 1)[0].strip()
            cmd_part = cmd_part.replace('"%~dp0peb.py"', 'peb.py')
            bat_cmds.append(cmd_part)
        self.assertGreater(
            len(bat_cmds), 0, 'No demo commands found in use_peb.bat'
        )

        sources = (('README.md', readme_cmds), ('use_peb.bat', bat_cmds))
        for source_name, cmd_list in sources:
            for cmd_line in cmd_list:
                tokens = shlex.split(cmd_line, posix=True)
                self.assertGreaterEqual(
                    len(tokens),
                    3,
                    f'Malformed command in {source_name}: {cmd_line}'
                )
                args = tokens[2:]
                if args[0] == '--api':
                    args = args[1:]
                subcmd = args[0]
                self.assertIn(
                    subcmd,
                    valid_subcmds,
                    f'Unknown subcommand {subcmd!r} in {source_name}: '
                    f'{cmd_line}'
                )
                allowed = get_flags(subcmd) | {'--help'}
                for tok in args[1:]:
                    if tok.startswith('--'):
                        self.assertIn(
                            tok,
                            allowed,
                            f'Unsupported flag {tok!r} for {subcmd!r} '
                            f'in {source_name}: {cmd_line}'
                        )

        # Execute concrete README.md commands sequentially in a temp dir
        with tempfile.TemporaryDirectory(prefix='projeb_readme_') as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / 'data.csv').write_text('x,y\n1,2\n', encoding='utf-8')
            (tmp / 'results.png').write_text('png_stub\n', encoding='utf-8')
            cfg_path = tmp / 'readme_test.ini'
            cfg_path.write_text(
                '\n'.join([
                    '[database]',
                    f'file = {tmp / "readme.db"}',
                    '[attachments]',
                    f'dir = {tmp / "attachments"}',
                    '[backup]',
                    f'dir = {tmp / "backups"}',
                    '[export]',
                    f'dir = {tmp / "exports"}',
                ]),
                encoding='utf-8'
            )
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_path)

            for cmd_line in readme_cmds:
                tokens = shlex.split(cmd_line, posix=True)
                cli_args = tokens[2:]
                if cli_args[0] == 'restore':
                    backups = sorted((tmp / 'backups').glob('backup_*.zip'))
                    self.assertTrue(
                        backups, 'Expected backup zip before restore example'
                    )
                    cli_args = ['restore', '--backup-file', str(backups[-1])]
                res = subprocess.run(
                    [sys.executable, peb_py] + cli_args,
                    cwd=tmp_dir,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=15
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f'README command failed ({cmd_line}): '
                    f'{res.stderr or res.stdout}'
                )

    def test_step8_config_relative_paths_and_backup_output_cli(self):
        """CLI resolves relative INI paths and backup --output."""
        repo_dir = Path(__file__).resolve().parent
        peb_py = str(repo_dir / 'peb.py')

        with tempfile.TemporaryDirectory(prefix='projeb_s8_cli_') as root:
            root_path = Path(root)
            cfg_root = root_path / 'cfg_root'
            work_cwd = root_path / 'work_cwd'
            (cfg_root / 'nested').mkdir(parents=True)
            work_cwd.mkdir()

            cfg_file = cfg_root / 'rel_config.ini'
            cfg_file.write_text(
                '[database]\nfile = nested/lab.db\n'
                '[attachments]\ndir = my_attachments\n'
                '[backup]\ndir = my_backups\n'
                '[export]\ndir = my_exports\n',
                encoding='utf-8'
            )
            sample_att = work_cwd / 'sample.txt'
            sample_att.write_text('cli-s8-payload', encoding='utf-8')

            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_file)

            def run_peb(*cli_args):
                return subprocess.run(
                    [sys.executable, peb_py] + list(cli_args),
                    cwd=str(work_cwd),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=15
                )

            self.assertEqual(run_peb('init').returncode, 0)
            self.assertEqual(
                run_peb(
                    'create-notebook', '--name', 'CliS8NB',
                    '--description', 'd'
                ).returncode,
                0
            )
            self.assertEqual(
                run_peb(
                    'create-entry', '--notebook', 'CliS8NB',
                    '--title', 'CliS8Entry', '--content', 'Body',
                    '--attachments', 'sample.txt'
                ).returncode,
                0
            )
            self.assertEqual(run_peb('export').returncode, 0)
            self.assertEqual(run_peb('backup').returncode, 0)

            self.assertTrue((cfg_root / 'nested' / 'lab.db').is_file())
            self.assertTrue(list((cfg_root / 'my_attachments').iterdir()))
            self.assertTrue(
                list((cfg_root / 'my_backups').glob('backup_*.zip'))
            )
            self.assertTrue(
                list((cfg_root / 'my_exports').glob('export_*.json'))
            )
            self.assertEqual(
                [p.name for p in work_cwd.iterdir()], ['sample.txt']
            )

            custom_zip = root_path / 'cli_custom.zip'
            b1 = run_peb('backup', '--output', str(custom_zip))
            self.assertEqual(b1.returncode, 0, b1.stderr)
            self.assertIn(f'Backup created at {custom_zip}', b1.stdout)
            first_bytes = custom_zip.read_bytes()

            b2 = run_peb('backup', '--output', str(custom_zip))
            self.assertEqual(b2.returncode, 1)
            self.assertIn('already exists', b2.stdout)
            self.assertEqual(custom_zip.read_bytes(), first_bytes)

            b3 = run_peb('backup', '--output', str(custom_zip), '--overwrite')
            self.assertEqual(b3.returncode, 0, b3.stderr)
            self.assertIn(f'Backup created at {custom_zip}', b3.stdout)

            (cfg_root / 'nested' / 'lab.db').unlink()
            shutil.rmtree(str(cfg_root / 'my_attachments'))
            rst = run_peb('restore', '--backup-file', str(custom_zip))
            self.assertEqual(rst.returncode, 0, rst.stderr)
            self.assertIn('Restore completed successfully', rst.stdout)

            listed = run_peb('list-entries', '--notebook', 'CliS8NB')
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertIn('CliS8Entry', listed.stdout)
            restored_atts = list((cfg_root / 'my_attachments').iterdir())
            self.assertEqual(len(restored_atts), 1)
            self.assertEqual(
                restored_atts[0].read_text(encoding='utf-8'),
                'cli-s8-payload'
            )
            self.assertEqual(
                [p.name for p in work_cwd.iterdir()], ['sample.txt']
            )

    def test_step9_subprocess_api_json_and_cli_exit_codes(self):
        """Subprocess --api emits JSON; CLI and --api exit 1 on errors."""
        repo_dir = Path(__file__).resolve().parent
        peb_py = str(repo_dir / 'peb.py')

        with tempfile.TemporaryDirectory(prefix='projeb_s9_') as root:
            root_path = Path(root)
            cfg_file = root_path / 's9_config.ini'
            cfg_file.write_text(
                '[database]\nfile = s9.db\n'
                '[attachments]\ndir = att\n'
                '[backup]\ndir = bak\n'
                '[export]\ndir = exp\n',
                encoding='utf-8'
            )
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(cfg_file)

            def run_peb(*cli_args, custom_env=None):
                return subprocess.run(
                    [sys.executable, peb_py] + list(cli_args),
                    cwd=str(root_path),
                    env=custom_env if custom_env is not None else env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=15
                )

            def assert_api_json(proc, expected_rc):
                self.assertEqual(
                    proc.returncode,
                    expected_rc,
                    f'rc={proc.returncode} stdout={proc.stdout!r} '
                    f'stderr={proc.stderr!r}'
                )
                payload = json.loads(proc.stdout)
                self.assertEqual(list(payload.keys()), ['data', 'message'])
                if expected_rc == 0:
                    self.assertIsNotNone(payload['data'])
                else:
                    self.assertIsNone(payload['data'])
                return payload

            # 1. --api version & help emit valid JSON and exit 0
            ver = assert_api_json(run_peb('--api', 'version'), 0)
            self.assertEqual(ver['data']['version'], '0.4.0')
            hlp = assert_api_json(run_peb('--api', 'help'), 0)
            self.assertIn('usage', hlp['data'])

            # 2. --api full lifecycle including export/import/backup/restore
            assert_api_json(run_peb('--api', 'init'), 0)
            nb = assert_api_json(
                run_peb(
                    '--api', 'create-notebook', '--name', 'ApiNB',
                    '--description', 'd'
                ),
                0
            )
            self.assertEqual(nb['data']['id'], 1)
            assert_api_json(
                run_peb(
                    '--api', 'create-entry', '--notebook', 'ApiNB',
                    '--title', 'ApiEntry', '--content', 'Hello',
                    '--tags', 't1,t2'
                ),
                0
            )
            mrg = assert_api_json(
                run_peb('--api', 'merge-tags', '--tags', 't1,t2',
                        '--new-tag', 't_merged'),
                0
            )
            self.assertEqual(mrg['data']['name'], 't_merged')

            exp_out = root_path / 'api_export.json'
            exp = assert_api_json(
                run_peb('--api', 'export', '--output', str(exp_out)), 0
            )
            self.assertEqual(exp['data']['path'], str(exp_out))

            # Duplicate import emits warning to stderr without breaking JSON
            imp_proc = run_peb('--api', 'import', '--file', str(exp_out))
            imp = assert_api_json(imp_proc, 0)
            self.assertEqual(imp['data']['skipped_entries'], 1)
            self.assertIn('Warning: Skipped duplicate', imp_proc.stderr)

            bak_out = root_path / 'api_backup.zip'
            bak = assert_api_json(
                run_peb('--api', 'backup', '--output', str(bak_out)), 0
            )
            self.assertEqual(bak['data']['path'], str(bak_out))

            rst = assert_api_json(
                run_peb('--api', 'restore', '--backup-file', str(bak_out)), 0
            )
            self.assertEqual(rst['data']['backup_file'], str(bak_out))

            # 3. --api failure cases exit 1 with valid JSON & data=None
            assert_api_json(run_peb('--api'), 1)
            assert_api_json(run_peb('--api', 'create-notebook'), 1)
            dup_nb = assert_api_json(
                run_peb('--api', 'create-notebook', '--name', 'ApiNB'), 1
            )
            self.assertIn('Failed', dup_nb['message'])
            assert_api_json(
                run_peb('--api', 'export', '--output', str(exp_out)), 1
            )
            assert_api_json(
                run_peb('--api', 'backup', '--output', str(bak_out)), 1
            )
            assert_api_json(
                run_peb('--api', 'restore', '--backup-file', 'missing.zip'), 1
            )

            # 4. Invalid PROJEB_CONFIG: clean CLI stderr & valid --api JSON
            bad_env = env.copy()
            bad_env['PROJEB_CONFIG'] = str(root_path / 'missing_cfg.ini')
            api_bad_cfg = assert_api_json(
                run_peb('--api', 'list-notebooks', custom_env=bad_env), 1
            )
            self.assertIn('Could not read configuration file',
                          api_bad_cfg['message'])

            cli_bad_cfg = run_peb('list-notebooks', custom_env=bad_env)
            self.assertEqual(cli_bad_cfg.returncode, 1)
            self.assertEqual(cli_bad_cfg.stdout, '')
            self.assertIn('Error:', cli_bad_cfg.stderr)
            self.assertNotIn('Traceback', cli_bad_cfg.stderr)

            # 5. CLI mode exits 1 on command failures
            cli_dup = run_peb('create-notebook', '--name', 'ApiNB')
            self.assertEqual(cli_dup.returncode, 1)
            cli_missing = run_peb('delete-tag', '--tag', 'no_such_tag')
            self.assertEqual(cli_missing.returncode, 1)

            # 6. Trailing --api after subcommand is a normal CLI parse error
            cli_trailing_api = run_peb(
                'create-notebook', '--name', 'TrailNB', '--api'
            )
            self.assertEqual(cli_trailing_api.returncode, 2)
            self.assertEqual(cli_trailing_api.stdout, '')
            self.assertIn('unrecognized arguments', cli_trailing_api.stderr)

    def test_step10_attachment_cli_and_hygiene(self):
        """Step 10 CLI/API attachment retrieval, comma paths, and hygiene."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ini_path = root / 'step10.ini'
            ini_path.write_text(
                '[database]\nfile = s10.db\n\n'
                '[attachments]\ndir = att\n\n'
                '[backup]\ndir = bak\n\n'
                '[export]\ndir = exp\n',
                encoding='utf-8',
            )
            env = os.environ.copy()
            env['PROJEB_CONFIG'] = str(ini_path)

            def run_peb(*cli_args):
                return subprocess.run(
                    ['python', 'peb.py', *cli_args],
                    cwd=str(Path(__file__).resolve().parent),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=15,
                )

            src_file = root / 'data,run1.txt'
            src_file.write_bytes(b'step10-cli-payload')
            src_file2 = root / 'second,file.txt'
            src_file2.write_bytes(b'second-payload')

            self.assertEqual(run_peb('init').returncode, 0)
            self.assertEqual(
                run_peb('create-notebook', '--name', '   ').returncode, 1
            )
            nb = json.loads(
                run_peb('--api', 'create-notebook', '--name', 'S10NB').stdout
            )
            nb_id = nb['data']['id']
            # Trimmed duplicate notebook name fails with exit 1
            self.assertEqual(
                run_peb('create-notebook', '--name', '  S10NB  ').returncode,
                1,
            )
            self.assertEqual(
                run_peb(
                    'create-entry', '--notebook-id', str(nb_id),
                    '--title', '   ', '--content', 'c'
                ).returncode,
                1,
            )

            ent = json.loads(
                run_peb(
                    '--api', 'create-entry',
                    '--notebook', 'S10NB',
                    '--title', 'Run 50%',
                    '--content', 'foo_bar yield',
                    '--attachment', str(src_file),
                    '--attachment', str(src_file2),
                ).stdout
            )
            entry_id = ent['data']['id']
            # Trimmed duplicate entry title fails with exit 1
            self.assertEqual(
                run_peb(
                    'create-entry', '--notebook', 'S10NB',
                    '--title', '  Run 50%  ', '--content', 'dup'
                ).returncode,
                1,
            )

            note = json.loads(
                run_peb(
                    '--api', 'create-note',
                    '--entry-id', str(entry_id),
                    '--content', 'note with comma file',
                    '--attachment', str(src_file),
                ).stdout
            )
            note_id = note['data']['id']

            listed_e = json.loads(
                run_peb('--api', 'list-entries', '--notebook', 'S10NB').stdout
            )
            self.assertEqual(listed_e['data'][0]['Attachments'], 2)

            listed_n = json.loads(
                run_peb(
                    '--api', 'list-notes', '--entry-id', str(entry_id)
                ).stdout
            )
            self.assertEqual(listed_n['data'][0]['Attachments'], 1)

            atts = json.loads(
                run_peb(
                    '--api', 'list-attachments',
                    '--notebook', 'S10NB', '--entry', 'Run 50%'
                ).stdout
            )
            self.assertEqual(len(atts['data']), 2)
            by_orig = {row['OriginalName']: row for row in atts['data']}
            att_id = by_orig['data,run1.txt']['ID']
            self.assertNotIn('Size', by_orig['data,run1.txt'])
            self.assertNotIn('Exists', by_orig['data,run1.txt'])

            note_atts = json.loads(
                run_peb(
                    '--api', 'list-attachments', '--note-id', str(note_id)
                ).stdout
            )
            self.assertEqual(len(note_atts['data']), 1)

            out_file = root / 'exported.txt'
            exp_api = run_peb(
                '--api', 'export-attachment', '--id', str(att_id),
                '--output', str(out_file)
            )
            self.assertEqual(exp_api.returncode, 0)
            exp_payload = json.loads(exp_api.stdout)
            self.assertEqual(
                set(exp_payload['data'].keys()),
                {'id', 'original_name', 'stored_name', 'output_path', 'size'},
            )
            self.assertEqual(exp_payload['data']['size'], 18)
            self.assertEqual(out_file.read_bytes(), b'step10-cli-payload')

            self.assertEqual(
                run_peb(
                    'export-attachment', '--id', str(att_id),
                    '--output', str(out_file)
                ).returncode,
                1,
            )
            self.assertEqual(
                run_peb(
                    'export-attachment', '--id', str(att_id),
                    '--output', str(out_file), '--overwrite'
                ).returncode,
                0,
            )
            self.assertEqual(
                run_peb(
                    'export-attachment', '--id', str(att_id),
                    '--output', str(root / 's10.db'), '--overwrite'
                ).returncode,
                1,
            )

            # open-attachment fails cleanly on missing ID
            bad_open = run_peb('--api', 'open-attachment', '--id', '99999')
            self.assertEqual(bad_open.returncode, 1)
            self.assertIsNone(json.loads(bad_open.stdout)['data'])

            # LIKE wildcard escaping in CLI search
            s_pct = json.loads(
                run_peb('--api', 'search', '--query', '50%').stdout
            )
            self.assertEqual(len(s_pct['data']), 1)
            s_none = json.loads(
                run_peb('--api', 'search', '--query', '50_').stdout
            )
            self.assertEqual(s_none['data'], [])

if __name__ == '__main__':
    unittest.main()