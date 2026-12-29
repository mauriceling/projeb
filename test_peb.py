import unittest
from unittest import mock
import contextlib
import io
import os
import json
import sqlite3
import tempfile
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from database import Database
from peb import ProjEB

TS_FORMATS = ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S')

def _parse_ts(ts):
    """Parse a stored timestamp; microseconds may be absent."""
    for fmt in TS_FORMATS:
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue
    raise AssertionError("Unexpected timestamp format: %r" % (ts,))

class Args:
    """Mock class for command line arguments"""
    def __init__(self, **kwargs):
        self.attachments = None
        self.attachment = None
        self.id = None
        self.tags = None
        self.content = None
        self.description = None
        self.tag = None
        self.query = None
        self.name = None
        self.notebook = None
        self.notebook_id = None
        self.entry_id = None
        self.entry = None
        self.note_id = None
        self.title = None
        self.old_tag = None
        self.new_tag = None
        self.new_name = None
        self.status = None
        self.output = None
        self.overwrite = False
        for key, value in kwargs.items():
            setattr(self, key, value)

class TestProjEB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Setup test environment"""
        cls.original_config = os.environ.get('PROJEB_CONFIG', None)
        cls.base_dir = Path.cwd() / 'test_data'
        if cls.base_dir.exists():
            shutil.rmtree(cls.base_dir)
        cls.base_dir.mkdir()

    def setUp(self):
        """Set up test fixtures before each test method"""
        self.test_dir = self.base_dir
        self.db_file = self.base_dir / "test.db"
        
        # Clear existing database
        if self.db_file.exists():
            try:
                if getattr(self, 'peb', None) and getattr(self.peb, 'db', None):
                    self.peb.db.close()
                os.remove(self.db_file)
            except (PermissionError, OSError):
                pass
        
        self.dirs = {
            'attachments': self.base_dir / 'attachments',
            'backups': self.base_dir / 'backups',
            'exports': self.base_dir / 'exports'
        }
        
        # Create directories
        for dir_path in self.dirs.values():
            dir_path.mkdir(parents=True, exist_ok=True)
        for stale_zip in self.dirs['backups'].glob('backup_*.zip'):
            stale_zip.unlink()
        
        # Create test configuration
        self.config_path = self.base_dir / 'test_config.ini'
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
        
        # Create fresh ProjEB instance
        self.peb = ProjEB(api_mode=True)

    def tearDown(self):
        """Clean up after each test"""
        try:
            # Close database connection
            if getattr(self, 'peb', None):
                if getattr(self.peb, 'db', None):
                    self.peb.db.close()
                self.peb = None
            
            # Remove test database
            if self.db_file.exists():
                os.remove(self.db_file)
            
        finally:
            # Restore original config environment variable
            if self.original_config:
                os.environ['PROJEB_CONFIG'] = self.original_config
            else:
                os.environ.pop('PROJEB_CONFIG', None)

    @classmethod
    def tearDownClass(cls):
        """Clean up after all tests"""
        try:
            # Remove test directory and all contents
            if cls.base_dir.exists():
                shutil.rmtree(cls.base_dir, ignore_errors=True)
        except Exception as e:
            print(f"Warning: Failed to clean up test directory: {e}")

    def test_notebook_management(self):
        """Test notebook creation and listing"""
        # Ensure clean database
        if hasattr(self, 'peb'):
            self.peb.db.close()
        if self.db_file.exists():
            os.remove(self.db_file)
        self.peb = ProjEB(api_mode=True)
        
        # Create notebook
        notebook_name = f"Test_Notebook_{os.urandom(4).hex()}"
        result = self.peb.create_notebook(Args(
            name=notebook_name,
            description='Test Description'
        ))
        
        self.assertEqual(result['message'], "Notebook created successfully")
        self.assertIsNotNone(result.get('data'))
        self.assertIn('id', result['data'])
        
        # List notebooks
        list_result = self.peb.list_notebooks(None)
        self.assertEqual(len(list_result['data']), 1, 
                        "Expected exactly one notebook in database")
        self.assertEqual(list_result['data'][0]['Name'], notebook_name)

    def test_entry_management(self):
        """Test entry creation and management"""
        # Create notebook first
        notebook_name = f"Test_Notebook_{os.urandom(4).hex()}"
        notebook = self.peb.create_notebook(Args(
            name=notebook_name,
            description='Test Description'
        ))
        
        # Create entry
        entry_result = self.peb.create_entry(Args(
            notebook=notebook_name,  # Changed from notebook_id
            title='Test Entry',
            content='Test Content'
        ))
        
        self.assertEqual(entry_result['message'], "Entry created successfully")
        self.assertIsNotNone(entry_result.get('data'))
        self.assertIn('id', entry_result['data'])

    def test_note_management(self):
        """Test note creation and management"""
        # Create notebook and entry first
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content='Test Content'
        ))
        
        # Create note
        note_result = self.peb.create_note(Args(
            entry_id=entry['data']['id'],
            content='Test Note Content'
        ))
        
        self.assertEqual(note_result['message'], "Note created successfully")
        self.assertIsNotNone(note_result.get('data'))
        self.assertIn('id', note_result['data'])

    def test_search_functionality(self):
        """Test search capabilities"""
        # Create notebook and entry with searchable content
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Create entry with unique searchable content
        unique_term = f"SEARCHTERM_{os.urandom(4).hex()}"
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content=f'Test content with {unique_term} here'
        ))
        
        # Search for the unique term
        search_result = self.peb.search(Args(
            query=unique_term,
            tag=None
        ))
        
        # Verify search results
        self.assertGreater(len(search_result['data']), 0, 
                      "No search results found")
    
        found = False
        for item in search_result['data']:
            if unique_term in str(item.get('Content', '')):
                found = True
                break
            
        self.assertTrue(found, 
                   f"Search term '{unique_term}' not found in results")
    
        # Verify the complete entry data
        matching_entry = next(
            (item for item in search_result['data'] 
             if unique_term in str(item.get('Content', ''))),
            None
        )
        self.assertIsNotNone(matching_entry, 
                        "Could not find matching entry in results")
        self.assertEqual(matching_entry['NotebookID'], 
                    notebook['data']['id'])

    def test_tag_management(self):
        """Test tag operations"""
        # Create notebook and entry with tags
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        self.assertIsNotNone(notebook.get('data'))
        notebook_id = notebook['data']['id']
        
        # Create unique tag names
        tag1_name = f"tag1_{os.urandom(4).hex()}"
        tag2_name = f"tag2_{os.urandom(4).hex()}"
        
        # Create entry with tags
        entry = self.peb.create_entry(Args(
            notebook_id=notebook_id,
            title='Test Entry',
            content='Test Content',
            attachments=None,
            tags=f"{tag1_name},{tag2_name}"
        ))
        self.assertIsNotNone(entry.get('data'))
        
        # Get tag IDs
        tag1 = self.peb.db.get_tag_by_name(tag1_name)
        tag2 = self.peb.db.get_tag_by_name(tag2_name)
        self.assertIsNotNone(tag1, "First tag not created")
        self.assertIsNotNone(tag2, "Second tag not created")
        
        # Create new tag name for merge
        merged_tag_name = f"merged_tag_{os.urandom(4).hex()}"
        
        # Merge tags
        result = self.peb.merge_tags(Args(
            tags=f"{tag1[0]},{tag2[0]}",
            new_tag=merged_tag_name
        ))
        
        # Verify merge result
        self.assertEqual(result['message'], "Tags merged successfully")
        
        # Verify merged tag exists
        merged_tag = self.peb.db.get_tag_by_name(merged_tag_name)
        self.assertIsNotNone(merged_tag, "Merged tag not found")
        
        # Verify old tags don't exist
        self.assertIsNone(self.peb.db.get_tag_by_name(tag1_name), 
                          "First tag still exists after merge")
        self.assertIsNone(self.peb.db.get_tag_by_name(tag2_name), 
                          "Second tag still exists after merge")

    def test_backup_restore_functionality(self):
        """Test backup and restore functionality"""
        # Create initial test data
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        self.assertIsNotNone(notebook.get('data'))
        
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content='Test Content',
            tags='tag1,tag2'
        ))
        self.assertIsNotNone(entry.get('data'))
        
        # Create backup
        backup_result = self.peb.backup(Args())
        self.assertTrue(backup_result['message'].startswith('Backup created at'))
        
        # Get backup file path from backups directory
        backup_file = None
        for line in backup_result['message'].splitlines():
            if 'Backup created at' in line:
                backup_path = line.split('at')[-1].strip()
                backup_file = self.dirs['backups'] / Path(backup_path).name
                break
        
        self.assertIsNotNone(backup_file, "Backup file path not found in output")
        self.assertTrue(backup_file.exists(), f"Backup file not found at {backup_file}")
        
        # Store original data for comparison
        original_notebooks = self.peb.list_notebooks(None)
        original_tags = self.peb.list_tags(None)
        
        # Close database connection before file operations
        self.peb.db.close()
        
        # Clean database
        if self.db_file.exists():
            os.remove(self.db_file)
        self.assertFalse(self.db_file.exists())
        
        # Create fresh ProjEB instance for restore
        self.peb = ProjEB(api_mode=True)
        
        # Restore from backup
        restore_result = self.peb.restore(Args(backup_file=str(backup_file)))
        self.assertEqual(restore_result['message'], 'Restore completed successfully')
        
        # Verify restored data
        restored_notebooks = self.peb.list_notebooks(None)
        restored_tags = self.peb.list_tags(None)
        
        self.assertEqual(restored_notebooks['data'], original_notebooks['data'])
        self.assertEqual(restored_tags['data'], original_tags['data'])

    def test_export_import_functionality(self):
        """Test lossless export and import across all 7 tables and metadata."""
        src_dir = self.base_dir / 'src_export_rt'
        src_dir.mkdir(exist_ok=True)
        try:
            entry_att = src_dir / 'entry_sample.txt'
            note_att = src_dir / 'note_sample.bin'
            entry_att.write_text('entry file body', encoding='utf-8')
            note_att.write_bytes(b'\x00\x01note-bin')

            nb1 = self.peb.create_notebook(Args(
                name="Test_Export_Active_NB",
                description="Active description"
            ))
            nb2 = self.peb.create_notebook(Args(
                name="Test_Export_Archived_NB",
                description="Archived description"
            ))
            self.assertIsNotNone(nb1.get('data'))
            self.assertIsNotNone(nb2.get('data'))
            self.assertTrue(
                self.peb.db.update_notebook_status(nb2['data']['id'], 'archived')
            )

            desc_tag_id = self.peb.db.create_tag(
                "desc_tag", "custom tag description"
            )
            self.assertIsNotNone(desc_tag_id)

            entry = self.peb.create_entry(Args(
                notebook_id=nb1['data']['id'],
                title="Experiment 01",
                content="Volume: 25 µL at 37 °C",
                tags="desc_tag,entry_tag",
                attachments=str(entry_att)
            ))
            self.assertIsNotNone(entry.get('data'))

            note = self.peb.create_note(Args(
                entry_id=entry['data']['id'],
                content="Follow-up note ±0.1",
                tags="desc_tag,note_tag",
                attachments=str(note_att)
            ))
            self.assertIsNotNone(note.get('data'))

            original_snapshot = self.peb.db.get_export_data()

            export_result = self.peb.export_data(Args())
            self.assertTrue(
                export_result['message'].startswith('Data exported to')
            )
            export_file = Path(
                export_result['message'].split('Data exported to ')[-1].strip()
            )
            raw_text = export_file.read_text(encoding='utf-8')
            parsed = json.loads(raw_text)
            self.assertEqual(
                list(parsed.keys()),
                [
                    'attachments',
                    'entries',
                    'entry_tags',
                    'note_tags',
                    'notebooks',
                    'notes',
                    'tags',
                ]
            )
            self.assertEqual(
                raw_text,
                json.dumps(parsed, indent=2, sort_keys=True, default=str)
            )

            # Wipe DB and re-import into a fresh instance
            self.peb.db.close()
            os.remove(self.db_file)
            self.peb = ProjEB(api_mode=True)

            import_result = self.peb.import_data(Args(file=str(export_file)))
            self.assertEqual(
                import_result['message'], 'Data imported successfully'
            )

            restored_snapshot = self.peb.db.get_export_data()
            self.assertEqual(restored_snapshot, original_snapshot)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_import_remaps_fks_into_nonempty_db_and_is_idempotent(self):
        """Import remaps FKs strictly from payload without ID collision and is idempotent."""
        src_dir = self.base_dir / 'src_nonempty_imp'
        src_dir.mkdir(exist_ok=True)
        try:
            att_file = src_dir / 'imp_att.txt'
            att_file.write_text('imp payload', encoding='utf-8')

            # Build source DB (IDs start at 1)
            src_nb = self.peb.create_notebook(Args(
                name="Imported_NB", description="Imported NB desc"
            ))
            src_shared_nb = self.peb.create_notebook(Args(
                name="Shared_NB", description="Imported shared desc"
            ))
            src_entry = self.peb.create_entry(Args(
                notebook_id=src_nb['data']['id'],
                title="Imported_Entry",
                content="Imported body",
                tags="imp_tag",
                attachments=str(att_file)
            ))
            self.peb.create_note(Args(
                entry_id=src_entry['data']['id'],
                content="Imported note",
                tags="imp_note_tag",
                attachments=str(att_file)
            ))
            shared_dup = self.peb.create_entry(Args(
                notebook_id=src_shared_nb['data']['id'],
                title="Shared_Entry",
                content="Should NOT overwrite",
                tags="imp_tag"
            ))
            self.peb.create_note(Args(
                entry_id=shared_dup['data']['id'],
                content="Should NOT attach to existing Shared_Entry"
            ))
            shared_new = self.peb.create_entry(Args(
                notebook_id=src_shared_nb['data']['id'],
                title="New_In_Shared_NB",
                content="Appended entry",
                tags="imp_tag"
            ))
            self.peb.create_note(Args(
                entry_id=shared_new['data']['id'],
                content="Appended note",
                tags="imp_note_tag"
            ))

            export_file = src_dir / 'payload.json'
            exp_res = self.peb.export_data(Args(output=str(export_file)))
            self.assertIn('Data exported to', exp_res['message'])

            # Reset DB and pre-populate destination with colliding ID=1 rows
            self.peb.db.close()
            os.remove(self.db_file)
            self.peb = ProjEB(api_mode=True)

            dest_nb = self.peb.create_notebook(Args(
                name="Dest_NB", description="Dest desc"
            ))
            dest_entry = self.peb.create_entry(Args(
                notebook_id=dest_nb['data']['id'],
                title="Dest_Entry",
                content="Dest body",
                tags="dest_only_tag"
            ))
            self.peb.create_note(Args(
                entry_id=dest_entry['data']['id'],
                content="Dest note",
                tags="dest_only_tag"
            ))
            dest_shared_nb = self.peb.create_notebook(Args(
                name="Shared_NB", description="Original shared desc"
            ))
            dest_shared_entry = self.peb.create_entry(Args(
                notebook_id=dest_shared_nb['data']['id'],
                title="Shared_Entry",
                content="Original shared content",
                tags="dest_only_tag"
            ))
            self.peb.create_note(Args(
                entry_id=dest_shared_entry['data']['id'],
                content="Original shared note"
            ))

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                imp_res = self.peb.import_data(Args(file=str(export_file)))
            self.assertEqual(imp_res['message'], 'Data imported successfully')
            self.assertIn('Warning: Skipped duplicate', err.getvalue())
            self.assertIn('1 entry(ies)', err.getvalue())
            self.assertIn('1 note(s)', err.getvalue())

            # Verify imported entry got remapped ID and zero dest_only_tag leak
            imp_nb_row = self.peb.db.get_notebook_by_name("Imported_NB")
            self.assertIsNotNone(imp_nb_row)
            imp_entries = self.peb.db.get_entries(notebook_id=imp_nb_row[0])
            self.assertEqual(len(imp_entries), 1)
            imp_entry_id = imp_entries[0][0]
            self.assertNotEqual(imp_entry_id, dest_entry['data']['id'])

            imp_entry_tags = [
                t[1] for t in self.peb.db.get_entry_tags(imp_entry_id)
            ]
            self.assertEqual(imp_entry_tags, ['imp_tag'])

            imp_notes = self.peb.db.get_notes(imp_entry_id)
            self.assertEqual(len(imp_notes), 1)
            self.assertEqual(imp_notes[0][2], 'Imported note')
            imp_note_tags = [
                t[1] for t in self.peb.db.get_note_tags(imp_notes[0][0])
            ]
            self.assertEqual(imp_note_tags, ['imp_note_tag'])

            self.assertEqual(
                len(self.peb.db.get_attachments(entry_id=imp_entry_id)), 1
            )
            self.assertEqual(
                len(self.peb.db.get_attachments(note_id=imp_notes[0][0])), 1
            )

            # Verify existing Shared_NB and Shared_Entry untouched; new appended
            shared_nb_row = self.peb.db.get_notebook_by_name("Shared_NB")
            self.assertEqual(shared_nb_row[2], "Original shared desc")
            shared_e_row = self.peb.db.get_entry_by_title(
                shared_nb_row[0], "Shared_Entry"
            )
            self.assertEqual(shared_e_row[3], "Original shared content")
            shared_e_notes = self.peb.db.get_notes(shared_e_row[0])
            self.assertEqual(
                [n[2] for n in shared_e_notes], ["Original shared note"]
            )
            new_in_shared = self.peb.db.get_entry_by_title(
                shared_nb_row[0], "New_In_Shared_NB"
            )
            self.assertIsNotNone(new_in_shared)
            self.assertEqual(
                [n[2] for n in self.peb.db.get_notes(new_in_shared[0])],
                ["Appended note"]
            )

            # Re-importing the exact same file is a 100% idempotent no-op
            before_second = self.peb.db.get_export_data()
            err2 = io.StringIO()
            with contextlib.redirect_stderr(err2):
                imp_res2 = self.peb.import_data(Args(file=str(export_file)))
            self.assertEqual(imp_res2['message'], 'Data imported successfully')
            self.assertIn('Warning: Skipped duplicate', err2.getvalue())
            self.assertIn('2 attachment(s)', err2.getvalue())
            self.assertEqual(self.peb.db.get_export_data(), before_second)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_export_custom_output_and_invalid_output_paths(self):
        """Test export --output path and deterministic rejection of invalid paths."""
        self.peb.create_notebook(Args(name="CustomOutNB", description="d"))
        custom_out = self.base_dir / 'custom_export.json'
        before_default = set(self.dirs['exports'].iterdir())

        res = self.peb.export_data(Args(output=str(custom_out)))
        self.assertEqual(res['message'], f"Data exported to {custom_out}")
        self.assertTrue(custom_out.is_file())
        self.assertEqual(set(self.dirs['exports'].iterdir()), before_default)

        # Invalid output paths
        empty_res = self.peb.export_data(Args(output="   "))
        self.assertIn("Export failed", empty_res['message'])
        self.assertIn("cannot be empty", empty_res['message'])

        dir_res = self.peb.export_data(Args(output=str(self.dirs['exports'])))
        self.assertIn("Export failed", dir_res['message'])
        self.assertIn("is a directory", dir_res['message'])

        db_res = self.peb.export_data(Args(output=str(self.db_file)))
        self.assertIn("Export failed", db_res['message'])
        self.assertIn("cannot overwrite active database", db_res['message'])

        missing_parent = self.base_dir / 'no_such_dir' / 'out.json'
        parent_res = self.peb.export_data(Args(output=str(missing_parent)))
        self.assertIn("Export failed", parent_res['message'])
        self.assertIn("not writable", parent_res['message'])

        if custom_out.exists():
            custom_out.unlink()

    def test_import_legacy_json_and_malformed_payload_rejection(self):
        """Legacy JSON imports cleanly; malformed payloads fail atomically."""
        work_dir = self.base_dir / 'import_validation_cases'
        work_dir.mkdir(exist_ok=True)
        try:
            # 1. Legacy export JSON (no entry_tags, note_tags, or attachments)
            legacy_file = work_dir / 'legacy.json'
            legacy_payload = {
                'notebooks': [
                    [1, 'LegacyNB', 'Legacy desc', '2025-01-01 00:00:00', 'active']
                ],
                'entries': [
                    [1, 1, 'LegacyEntry', 'Body', '2025-01-01 00:01:00']
                ],
                'notes': [],
                'tags': [[1, 'legacy_tag', '']],
            }
            legacy_file.write_text(
                json.dumps(legacy_payload), encoding='utf-8'
            )
            legacy_res = self.peb.import_data(Args(file=str(legacy_file)))
            self.assertEqual(
                legacy_res['message'], 'Data imported successfully'
            )
            self.assertIsNotNone(self.peb.db.get_notebook_by_name('LegacyNB'))

            # 2. Short-arity legacy rows (omitted created_at / description)
            short_legacy_file = work_dir / 'short_legacy.json'
            short_legacy_payload = {
                'notebooks': [[1, 'ShortNB', 'Short desc']],
                'entries': [[1, 1, 'ShortEntry', 'Short body']],
                'notes': [[1, 1, 'Short note']],
                'tags': [[1, 'short_tag']],
                'entry_tags': [[1, 1]],
                'note_tags': [[1, 1]],
            }
            short_legacy_file.write_text(
                json.dumps(short_legacy_payload), encoding='utf-8'
            )
            short_res = self.peb.import_data(Args(file=str(short_legacy_file)))
            self.assertEqual(
                short_res['message'], 'Data imported successfully'
            )
            self.assertIsNotNone(self.peb.db.get_notebook_by_name('ShortNB'))

            baseline = self.peb.db.get_export_data()

            # 3. Invalid file argument, NUL byte, and invalid UTF-8 cases
            bad_utf8 = work_dir / 'bad_utf8.json'
            bad_utf8.write_bytes(b'\xff\xfe\x00\x80')
            for bad_args, expected_substr in (
                (Args(file="  "), "cannot be empty"),
                (Args(file="bad\x00.json"), "Import failed"),
                (Args(file=str(work_dir / 'missing.json')), "File not found"),
                (Args(file=str(work_dir)), "is a directory"),
                (Args(file=str(bad_utf8)), "Invalid JSON file"),
            ):
                res = self.peb.import_data(bad_args)
                self.assertIn("Import failed", res['message'])
                self.assertIn(expected_substr, res['message'])

            # 4. Malformed payload cases (must fail with zero DB changes)
            invalid_cases = [
                ([], "JSON root must be an object"),
                ({'entry_tag': []}, "Unknown top-level key(s): entry_tag"),
                ({'entries': {}}, "'entries' must be a list"),
                ({'notebooks': [[1, 'OnlyTwo']]}, "Invalid row at 'notebooks[0]'"),
                (
                    {'notebooks': [[True, 'BoolID', 'd', '2025-01-01', 'active']]},
                    "Invalid or duplicate id at 'notebooks[0]'"
                ),
                (
                    {
                        'notebooks': [
                            [1, 'NB1', 'd', '2025-01-01', 'active'],
                            [1, 'NB2', 'd', '2025-01-01', 'active'],
                        ]
                    },
                    "Invalid or duplicate id at 'notebooks[1]'"
                ),
                (
                    {'notebooks': [[1, '  ', 'd', '2025-01-01', 'active']]},
                    "Invalid 'name' at 'notebooks[0]'"
                ),
                (
                    {'notebooks': [[1, 'BadDesc', 123, '2025-01-01', 'active']]},
                    "Invalid 'description' at 'notebooks[0]'"
                ),
                (
                    {'notebooks': [[1, 'BadTS', 'd', '  ', 'active']]},
                    "Invalid 'created_at' at 'notebooks[0]'"
                ),
                (
                    {'notebooks': [[1, 'BadStat', 'd', '2025-01-01', 'deleted']]},
                    "Invalid status 'deleted'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 99, 'Orphan', 'c', '2025-01-01']],
                    },
                    "Dangling notebook_id=99 at 'entries[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', ['not-str'], '2025-01-01']],
                    },
                    "Invalid 'content' at 'entries[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'notes': [[1, 77, 'Orphan note', '2025-01-01']],
                    },
                    "Dangling entry_id=77 at 'notes[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'notes': [[1, 1, None, '2025-01-01']],
                    },
                    "Invalid 'content' at 'notes[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'entry_tags': [[1, 55]],
                    },
                    "Dangling tag_id=55 at 'entry_tags[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'notes': [[1, 1, 'N', '2025-01-01']],
                        'note_tags': [[1, 88]],
                    },
                    "Dangling tag_id=88 at 'note_tags[0]'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'attachments': [
                            [1, 'a.txt', '../evil.txt', 1, None, '2025-01-01']
                        ],
                    },
                    "Invalid stored_name '../evil.txt'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'attachments': [
                            [1, 'a.txt', 'sub\\evil.txt', 1, None, '2025-01-01']
                        ],
                    },
                    "Invalid stored_name 'sub\\evil.txt'"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'attachments': [
                            [1, 'a.txt', 'ok\x00.txt', 1, None, '2025-01-01']
                        ],
                    },
                    "Invalid stored_name"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'attachments': [
                            [1, 'a.txt', 'C:evil.txt', 1, None, '2025-01-01']
                        ],
                    },
                    "Invalid stored_name 'C:evil.txt'"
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
                    "must reference exactly one of entry_id or note_id"
                ),
                (
                    {
                        'notebooks': [[1, 'NB', 'd', '2025-01-01', 'active']],
                        'entries': [[1, 1, 'E', 'c', '2025-01-01']],
                        'attachments': [
                            [1, 'a.txt', 'ok.txt', None, None, '2025-01-01']
                        ],
                    },
                    "must reference exactly one of entry_id or note_id"
                ),
            ]

            for idx, (payload, expected_substr) in enumerate(invalid_cases):
                bad_file = work_dir / f'bad_{idx}.json'
                bad_file.write_text(json.dumps(payload), encoding='utf-8')
                res = self.peb.import_data(Args(file=str(bad_file)))
                self.assertIn(
                    "Import failed", res['message'], f"Case {idx} failed"
                )
                self.assertIn(
                    expected_substr, res['message'], f"Case {idx} failed"
                )
                self.assertEqual(self.peb.db.get_export_data(), baseline)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_import_mid_transaction_rollback_and_whitespace_tags(self):
        """Mid-transaction SQLite error rolls back cleanly; padded tags dedup."""
        work_dir = self.base_dir / 'import_tx_and_ws'
        work_dir.mkdir(exist_ok=True)
        conn = self.peb.db.connect()
        try:
            # 1. Trigger a SQLite error during notes insert after nb/entry inserts
            conn.execute(
                "CREATE TRIGGER fail_note_insert BEFORE INSERT ON notes "
                "BEGIN SELECT RAISE(ABORT, 'simulated mid-tx failure'); END;"
            )
            conn.commit()

            payload = {
                'notebooks': [
                    [1, 'TxRollbackNB', 'd', '2025-01-01 00:00:00', 'active']
                ],
                'entries': [
                    [1, 1, 'TxRollbackEntry', 'body', '2025-01-01 00:01:00']
                ],
                'notes': [
                    [1, 1, 'Trigger fails here', '2025-01-01 00:02:00']
                ],
            }
            tx_file = work_dir / 'tx_fail.json'
            tx_file.write_text(json.dumps(payload), encoding='utf-8')

            baseline = self.peb.db.get_export_data()
            res = self.peb.import_data(Args(file=str(tx_file)))
            self.assertIn("Import failed", res['message'])
            self.assertIn("simulated mid-tx failure", res['message'])
            self.assertEqual(self.peb.db.get_export_data(), baseline)

            conn.execute("DROP TRIGGER fail_note_insert")
            conn.commit()

            # 2. Legacy padded tag in DB + whitespace-variant tags in payload
            conn.execute(
                "INSERT INTO tags(name, description) VALUES(?, ?)",
                (" legacy_pad ", "keep desc")
            )
            conn.commit()
            ws_payload = {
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
            }
            ws_file = work_dir / 'ws_tags.json'
            ws_file.write_text(json.dumps(ws_payload), encoding='utf-8')

            ws_res = self.peb.import_data(Args(file=str(ws_file)))
            self.assertEqual(ws_res['message'], 'Data imported successfully')
            all_tags = self.peb.db.get_tags()
            self.assertEqual(len(all_tags), 2)
            legacy_row = self.peb.db.get_tag_by_name('legacy_pad')
            self.assertEqual(legacy_row[2], 'keep desc')
            nb_row = self.peb.db.get_notebook_by_name('WsTagNB')
            entry_row = self.peb.db.get_entry_by_title(nb_row[0], 'WsTagEntry')
            self.assertEqual(len(self.peb.db.get_entry_tags(entry_row[0])), 2)
        finally:
            conn.execute("DROP TRIGGER IF EXISTS fail_note_insert")
            conn.commit()
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_export_atomic_error_guards_and_readonly_target(self):
        """Export protects existing files on DB error, read-only target, and NUL paths."""
        work_dir = self.base_dir / 'export_guards'
        work_dir.mkdir(exist_ok=True)
        existing_file = work_dir / 'keep_me.json'
        ro_file = work_dir / 'readonly_target.json'
        try:
            existing_file.write_text('{"preserve": true}', encoding='utf-8')
            with mock.patch.object(
                self.peb.db,
                'get_export_data',
                side_effect=sqlite3.Error('db read failed')
            ):
                db_err_res = self.peb.export_data(
                    Args(output=str(existing_file))
                )
            self.assertIn('Export failed', db_err_res['message'])
            self.assertIn('db read failed', db_err_res['message'])
            self.assertEqual(
                existing_file.read_text(encoding='utf-8'),
                '{"preserve": true}'
            )

            ro_file.write_text('{"readonly": true}', encoding='utf-8')
            os.chmod(str(ro_file), 0o444)
            ro_res = self.peb.export_data(Args(output=str(ro_file)))
            self.assertIn('Export failed', ro_res['message'])
            self.assertIn('not writable', ro_res['message'])
            self.assertEqual(
                ro_file.read_text(encoding='utf-8'),
                '{"readonly": true}'
            )

            nul_res = self.peb.export_data(Args(output='bad\x00.json'))
            self.assertIn('Export failed', nul_res['message'])

            # No leftover temp export files
            leftover = list(work_dir.glob('.projeb_export_*.tmp'))
            self.assertEqual(leftover, [])
        finally:
            if ro_file.exists():
                try:
                    os.chmod(str(ro_file), 0o666)
                except OSError:
                    pass
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_search_with_tags(self):
        """Test search functionality with tag filtering"""
        # Create test data
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Create entries with different tags
        tag_name = f"searchtag_{os.urandom(4).hex()}"
        entry1 = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry 1',
            content='Unique content one',
            tags=tag_name
        ))
        
        entry2 = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry 2',
            content='Unique content two',
            tags='othertag'
        ))
        
        # Search with tag filter
        tag = self.peb.db.get_tag_by_name(tag_name)
        self.assertIsNotNone(tag)
        
        search_result = self.peb.search(Args(
            query='Unique',
            tag=tag[0]
        ))
        
        # Verify only tagged entry is found
        self.assertEqual(len(search_result['data']), 1)
        self.assertIn('one', search_result['data'][0]['Content'])

    def test_config_loading(self):
        """Test configuration loading"""
        # Test valid config
        self.assertIsNotNone(self.peb.config)
        self.assertIn('database', self.peb.config)
        self.assertIn('attachments', self.peb.config)
        self.assertIn('backup', self.peb.config)
        self.assertIn('export', self.peb.config)
        
        # Test invalid config
        with self.assertRaises(RuntimeError):
            os.environ['PROJEB_CONFIG'] = 'nonexistent.ini'
            ProjEB(api_mode=True)

    def test_directory_creation(self):
        """Test required directories are created"""
        # Remove directories
        for dir_path in self.dirs.values():
            if dir_path.exists():
                shutil.rmtree(dir_path)
        
        # Create new ProjEB instance
        peb = ProjEB(api_mode=True)
        
        # Verify directories exist
        for dir_path in self.dirs.values():
            self.assertTrue(dir_path.exists(), f"Directory not created: {dir_path}")

    def test_output_handling(self):
        """Test output handling in different modes"""
        peb_api = ProjEB(api_mode=True)
        peb_cli = ProjEB(api_mode=False)
        try:
            # Test API mode
            result = peb_api._output("Test message", {"key": "value"})
            self.assertIsInstance(result, dict)
            self.assertEqual(result["message"], "Test message")
            self.assertEqual(result["data"], {"key": "value"})
            self.assertTrue(peb_api._last_ok)

            # Test CLI mode
            with contextlib.redirect_stdout(io.StringIO()):
                result = peb_cli._output("Test message", {"key": "value"})
            self.assertIsNone(result)
            self.assertTrue(peb_cli._last_ok)

            with contextlib.redirect_stdout(io.StringIO()):
                fail_res = peb_cli._output("Failed message", None)
            self.assertIsNone(fail_res)
            self.assertFalse(peb_cli._last_ok)
        finally:
            if peb_api.db is not None:
                peb_api.db.close()
            if peb_cli.db is not None:
                peb_cli.db.close()

    def test_notebook_validation(self):
        """Test notebook validation"""
        # Test duplicate notebook name
        notebook_name = f"Test_Notebook_{os.urandom(4).hex()}"
        first = self.peb.create_notebook(Args(
            name=notebook_name,
            description='First notebook'
        ))
        self.assertIsNotNone(first.get('data'))
        
        # Try creating notebook with same name
        second = self.peb.create_notebook(Args(
            name=notebook_name,
            description='Second notebook'
        ))
        self.assertIsNone(second.get('data'))

    def test_entry_validation(self):
        """Test entry validation"""
        # Create notebook
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Test duplicate entry title
        entry_title = f"Test_Entry_{os.urandom(4).hex()}"
        first = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title=entry_title,
            content='First entry'
        ))
        self.assertIsNotNone(first.get('data'))
        
        # Try creating entry with same title
        second = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title=entry_title,
            content='Second entry'
        ))
        self.assertIsNone(second.get('data'))

    def test_attachment_handling(self):
        """Test attachment handling"""
        # Create test file
        test_file = self.dirs['attachments'] / 'test.txt'
        test_file.write_text('Test content')
        
        # Create notebook and entry with attachment
        notebook_name = f"Test_Notebook_{os.urandom(4).hex()}"
        notebook = self.peb.create_notebook(Args(
            name=notebook_name,
            description='Test Description'
        ))
        
        entry = self.peb.create_entry(Args(
            notebook=notebook_name,  # Changed from notebook_id
            title='Test Entry',
            content='Test Content',
            attachments=str(test_file)
        ))
        
        self.assertIsNotNone(entry.get('data'))

    def test_multiple_tag_operations(self):
        """Test complex tag operations"""
        # Create notebook
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Create tags first to ensure they exist
        tag_names = [f"testtag_{i}_{os.urandom(4).hex()}" for i in range(3)]
        tag_ids = []
        
        for tag_name in tag_names:
            tag_id = self.peb.db.create_tag(tag_name)
            self.assertIsNotNone(tag_id, f"Failed to create tag {tag_name}")
            tag_ids.append(tag_id)
        
        # Create entries with tag combinations
        entry1 = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Entry One',
            content='Content 1'
        ))
        self.assertIsNotNone(entry1.get('data'))
        
        # Add tags to entry1
        self.peb.db.add_tag_to_entry(entry1['data']['id'], tag_ids[0])
        self.peb.db.add_tag_to_entry(entry1['data']['id'], tag_ids[1])
        
        entry2 = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Entry Two',
            content='Content 2'
        ))
        self.assertIsNotNone(entry2.get('data'))
        
        # Add tags to entry2
        self.peb.db.add_tag_to_entry(entry2['data']['id'], tag_ids[1])
        self.peb.db.add_tag_to_entry(entry2['data']['id'], tag_ids[2])
        
        # Verify initial tag assignments
        entry1_initial_tags = self.peb.db.get_entry_tags(entry1['data']['id'])
        entry2_initial_tags = self.peb.db.get_entry_tags(entry2['data']['id'])
        
        self.assertEqual(len(entry1_initial_tags), 2, "Entry 1 should have 2 tags initially")
        self.assertEqual(len(entry2_initial_tags), 2, "Entry 2 should have 2 tags initially")
        
        # Create unique merged tag name
        merged_tag_name = f"merged_tag_{os.urandom(4).hex()}"
        
        # Merge first two tags
        merge_result = self.peb.merge_tags(Args(
            tags=f"{tag_ids[0]},{tag_ids[1]}",
            new_tag=merged_tag_name
        ))
        
        self.assertEqual(merge_result['message'], "Tags merged successfully")
        
        # Verify merged tag exists
        merged_tag = self.peb.db.get_tag_by_name(merged_tag_name)
        self.assertIsNotNone(merged_tag, "Merged tag not found")
        
        # Verify old tags don't exist
        self.assertIsNone(self.peb.db.get_tag_by_name(tag_names[0]), 
                          "First tag still exists after merge")
        self.assertIsNone(self.peb.db.get_tag_by_name(tag_names[1]), 
                          "Second tag still exists after merge")
        
        # Verify entries have correct tag associations after merge
        entry1_tags = self.peb.db.get_entry_tags(entry1['data']['id'])
        entry2_tags = self.peb.db.get_entry_tags(entry2['data']['id'])
        
        # Entry 1 should only have the merged tag now
        self.assertEqual(len(entry1_tags), 1, "Entry 1 should have only merged tag")
        self.assertEqual(entry1_tags[0][1], merged_tag_name, 
                        "Entry 1 should have merged tag")
        
        # Entry 2 should have merged tag and tag3
        self.assertEqual(len(entry2_tags), 2, "Entry 2 should have merged tag and tag3")
        tag_names_after_merge = [tag[1] for tag in entry2_tags]
        self.assertIn(merged_tag_name, tag_names_after_merge, 
                      "Entry 2 should have merged tag")
        self.assertIn(tag_names[2], tag_names_after_merge, 
                      "Entry 2 should still have tag3")

    def test_config_edge_cases(self):
        """Test configuration edge cases"""
        # Test empty config
        empty_config = Path(self.test_dir) / 'empty_config.ini'
        empty_config.write_text("")
        os.environ['PROJEB_CONFIG'] = str(empty_config)
        with self.assertRaises(RuntimeError):
            ProjEB(api_mode=True)
        
        # Test missing sections
        partial_config = Path(self.test_dir) / 'partial_config.ini'
        partial_config.write_text("[database]\nfile=test.db")
        os.environ['PROJEB_CONFIG'] = str(partial_config)
        with self.assertRaises(RuntimeError):
            ProjEB(api_mode=True)

    def test_error_handling(self):
        """Test error handling in operations"""
        # Test nonexistent notebook ID
        entry_result = self.peb.create_entry(Args(
            notebook_id=9999,
            title='Test Entry',
            content='Test Content'
        ))
        # This should fail because notebook doesn't exist
        self.assertIsNone(entry_result.get('data'), 
                          "Entry creation should fail with nonexistent notebook")
        self.assertIn('Failed', entry_result['message'])
        
        # Create a notebook first to make later tests more reliable
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Test invalid attachment path
        entry_result = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content='Test Content',
            attachments='nonexistent.txt'
        ))
        self.assertIsNone(entry_result.get('data'), 
                          "Entry creation should fail with invalid attachment")
        self.assertIn('Failed', entry_result['message'])

    def test_transaction_handling(self):
        """Test transaction handling"""
        # Test rollback on error
        notebook_name = f"Test_Notebook_{os.urandom(4).hex()}"
        notebook = self.peb.create_notebook(Args(
            name=notebook_name,
            description='Test Description'
        ))
        
        initial_count = len(self.peb.list_notebooks(None)['data'])
        
        # Try to create notebook with same name (should fail)
        duplicate = self.peb.create_notebook(Args(
            name=notebook_name,  # Use same name to cause conflict
            description='Another Description'
        ))
        
        # Verify no partial data was saved
        final_count = len(self.peb.list_notebooks(None)['data'])
        self.assertEqual(initial_count, final_count, 
                        "Number of notebooks should not change after failed creation")
        
        # Verify original notebook is unchanged
        notebook_list = self.peb.list_notebooks(None)['data']
        matching = [n for n in notebook_list if n['Name'] == notebook_name]
        self.assertEqual(len(matching), 1, 
                        "Should find exactly one notebook with the test name")
        self.assertEqual(matching[0]['Description'], 'Test Description', 
                        "Original notebook description should be unchanged")

    def test_database_connection_errors(self):
        """Test database connection error handling"""
        # Test invalid database path
        invalid_config = Path(self.test_dir) / 'invalid_config.ini'
        config_content = f"""
[database]
file = /nonexistent/path/db.sqlite

[attachments]
dir = {str(self.dirs['attachments'])}

[backup]
dir = {str(self.dirs['backups'])}

[export]
dir = {str(self.dirs['exports'])}
"""
        invalid_config.write_text(config_content)
        os.environ['PROJEB_CONFIG'] = str(invalid_config)
        
        with self.assertRaises(Exception):
            ProjEB(api_mode=True)

    def test_attachment_error_handling(self):
        """Test attachment handling errors"""
        # Create notebook first
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        # Test nonexistent attachment
        entry_result = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content='Test Content',
            attachments='nonexistent.txt'
        ))
        self.assertIsNone(entry_result.get('data'))
        self.assertIn('Attachment not found', entry_result['message'])
        
        # Test invalid attachment path
        entry_result = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry 2',
            content='Test Content',
            attachments='invalid_path/attachment.txt'
        ))
        self.assertIsNone(entry_result.get('data'))
        self.assertIn('Attachment not found', entry_result['message'])

    def test_tag_relationship_cascade(self):
        """Test tag relationship cascade operations"""
        # Create notebook and entry with tags
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        
        tag_name = f"test_tag_{os.urandom(4).hex()}"
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Test Entry',
            content='Test Content',
            tags=tag_name
        ))
        
        # Create note with same tag
        note = self.peb.create_note(Args(
            entry_id=entry['data']['id'],
            content='Test Note',
            tags=tag_name
        ))
        
        # Get tag ID
        tag = self.peb.db.get_tag_by_name(tag_name)
        self.assertIsNotNone(tag)

        # Verify tag is linked to both entry and note before deletion
        self.assertEqual(len(self.peb.db.get_entry_tags(entry['data']['id'])), 1)
        self.assertEqual(len(self.peb.db.get_note_tags(note['data']['id'])), 1)

        # Delete tag
        self.peb.db.delete_tag(tag[0])

        # Verify relationships are removed
        entry_tags = self.peb.db.get_entry_tags(entry['data']['id'])
        note_tags = self.peb.db.get_note_tags(note['data']['id'])

        self.assertEqual(len(entry_tags), 0)
        self.assertEqual(len(note_tags), 0)

    def test_idempotent_tag_creation(self):
        """Test idempotent tag creation and link handling"""
        # Direct DB create_tag returns same ID on repeated/padded calls
        tag_id1 = self.peb.db.create_tag("alpha")
        tag_id2 = self.peb.db.create_tag("  alpha  ")
        self.assertIsNotNone(tag_id1)
        self.assertEqual(tag_id1, tag_id2)

        # Empty / whitespace-only / None names return None
        self.assertIsNone(self.peb.db.create_tag(""))
        self.assertIsNone(self.peb.db.create_tag("   "))
        self.assertIsNone(self.peb.db.create_tag(None))

        # Entry & note creation with overlapping, duplicate, whitespace-padded tags
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Tagged Entry',
            content='Entry body',
            tags="alpha, beta, alpha, "
        ))
        self.assertIsNotNone(entry.get('data'))

        note = self.peb.create_note(Args(
            entry_id=entry['data']['id'],
            content='Tagged Note',
            tags=" beta , alpha , gamma "
        ))
        self.assertIsNotNone(note.get('data'))

        # Verify no duplicate tags exist
        all_tags = [t[1] for t in self.peb.db.get_tags()]
        self.assertEqual(all_tags, ['alpha', 'beta', 'gamma'])

        entry_tag_names = [t[1] for t in self.peb.db.get_entry_tags(entry['data']['id'])]
        note_tag_names = [t[1] for t in self.peb.db.get_note_tags(note['data']['id'])]
        self.assertEqual(entry_tag_names, ['alpha', 'beta'])
        self.assertEqual(note_tag_names, ['alpha', 'beta', 'gamma'])

        # Re-linking existing tags is idempotent
        self.assertTrue(self.peb.db.add_tag_to_entry(entry['data']['id'], tag_id1))
        self.assertTrue(self.peb.db.add_tag_to_note(note['data']['id'], tag_id1))
        self.assertFalse(self.peb.db.add_tag_to_entry(entry['data']['id'], None))
        self.assertFalse(self.peb.db.add_tag_to_note(note['data']['id'], None))

    def test_merge_tags_by_name_and_mixed(self):
        """Test merging tags by names and mixed ID/name; refuses existing target"""
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Merge Entry',
            content='Merge body',
            tags="t1, t2"
        ))
        note = self.peb.create_note(Args(
            entry_id=entry['data']['id'],
            content='Merge note',
            tags="t2, t3"
        ))

        # Merge by tag names
        res1 = self.peb.merge_tags(Args(tags="t1, t2", new_tag="merged12"))
        self.assertEqual(res1['message'], "Tags merged successfully")
        merged12_id = self.peb.db.get_tag_by_name("merged12")[0]
        self.assertEqual(
            res1.get('data'), {'id': merged12_id, 'name': 'merged12'}
        )
        self.assertIsNone(self.peb.db.get_tag_by_name("t1"))
        self.assertIsNone(self.peb.db.get_tag_by_name("t2"))

        # Verify note tag migrated
        note_tags = [t[1] for t in self.peb.db.get_note_tags(note['data']['id'])]
        self.assertEqual(sorted(note_tags), ['merged12', 't3'])

        # Merge using mixed numeric ID + name
        res2 = self.peb.merge_tags(Args(tags=f"{merged12_id}, t3", new_tag="final"))
        self.assertEqual(res2['message'], "Tags merged successfully")
        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(entry['data']['id'])],
            ['final']
        )
        self.assertEqual(
            [t[1] for t in self.peb.db.get_note_tags(note['data']['id'])],
            ['final']
        )

        # Merging into an existing tag name is refused and changes nothing
        self.peb.db.create_tag("extra")
        res3 = self.peb.merge_tags(Args(tags="final, extra", new_tag="final"))
        self.assertIn('already exists', res3['message'])
        self.assertIsNone(res3.get('data'))
        self.assertIsNotNone(self.peb.db.get_tag_by_name("extra"))
        self.assertIsNotNone(self.peb.db.get_tag_by_name("final"))
        self.assertEqual(
            [t[1] for t in self.peb.db.get_entry_tags(entry['data']['id'])],
            ['final']
        )
        res4 = self.peb.merge_tags(Args(tags="extra", new_tag="extra"))
        self.assertIn('already exists', res4['message'])
        self.assertIsNotNone(self.peb.db.get_tag_by_name("extra"))

        # Explicit failure cases
        missing_name = self.peb.merge_tags(Args(tags="final, nonexistent", new_tag="bad"))
        self.assertIsNone(missing_name.get('data'))
        self.assertIn('not found', missing_name['message'])

        missing_id = self.peb.merge_tags(Args(tags="final, 99999", new_tag="bad"))
        self.assertIsNone(missing_id.get('data'))
        self.assertIn('not found', missing_id['message'])

        empty_tags = self.peb.merge_tags(Args(tags=" , ", new_tag="bad"))
        self.assertIsNone(empty_tags.get('data'))

        empty_new = self.peb.merge_tags(Args(tags="final", new_tag="  "))
        self.assertIsNone(empty_new.get('data'))

    def test_merge_tags_preserves_descriptions(self):
        """Source tag descriptions must not be lost when merging"""
        id1 = self.peb.db.create_tag("d1", "first desc")
        id2 = self.peb.db.create_tag("d2", "second desc")
        self.peb.db.create_tag("d3")
        res = self.peb.merge_tags(Args(tags="d1,d2,d3", new_tag="dm"))
        self.assertEqual(res['message'], "Tags merged successfully")
        merged = self.peb.db.get_tag_by_name("dm")
        self.assertEqual(merged[2], "first desc; second desc")
        self.assertIsNone(self.peb.db.get_tag_by_id(id1))
        self.assertIsNone(self.peb.db.get_tag_by_id(id2))

    def test_search_with_tag_name_and_id(self):
        """Test search filtering with tag name, padded name, string/int ID, numeric name, and missing tag"""
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}",
            description='Test Description'
        ))
        self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Alpha Entry',
            content='SharedTerm alpha',
            tags="mytag,2025"
        ))
        self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title='Beta Entry',
            content='SharedTerm beta',
            tags="other"
        ))

        mytag = self.peb.db.get_tag_by_name("mytag")
        self.assertIsNotNone(mytag)

        for tag_arg in ("mytag", " mytag ", str(mytag[0]), mytag[0], "2025"):
            res = self.peb.search(Args(query="SharedTerm", tag=tag_arg))
            self.assertEqual(len(res['data']), 1, f"Failed for tag={tag_arg!r}")
            self.assertEqual(res['data'][0]['Title'], 'Alpha Entry')

        missing = self.peb.search(Args(query="SharedTerm", tag="nonexistent_tag"))
        self.assertEqual(missing['data'], [])
        self.assertIn('not found', missing['message'])

    def test_no_misplaced_create_tag_on_projeb(self):
        """Verify dead/misplaced ProjEB.create_tag has been removed"""
        self.assertFalse(hasattr(self.peb, 'create_tag'))

    def test_legacy_padded_tag_names_are_found(self):
        """Tags stored with padding before trimming existed must not be duplicated"""
        conn = self.peb.db.connect()
        conn.execute("INSERT INTO tags(name, description) VALUES(?, ?)",
                     (" legacy ", ""))
        conn.commit()
        legacy_id = conn.execute(
            "SELECT id FROM tags WHERE name = ?", (" legacy ",)).fetchone()[0]

        self.assertEqual(self.peb.db.create_tag("legacy"), legacy_id)
        self.assertEqual(self.peb.db.get_tag_by_name("legacy")[0], legacy_id)
        self.assertEqual(len(self.peb.db.get_tags()), 1)
        # Merging into a name held by a legacy padded tag is still refused
        self.peb.db.create_tag("other")
        res = self.peb.merge_tags(Args(tags="other", new_tag="legacy"))
        self.assertIn('already exists', res['message'])

    def test_numeric_name_id_ambiguity_warns_and_prefers_id(self):
        """A numeric token matching an ID and another tag's name uses the ID and warns"""
        import contextlib
        import io
        first_id = self.peb.db.create_tag("first")
        numeric_named_id = self.peb.db.create_tag(str(first_id))
        self.assertNotEqual(first_id, numeric_named_id)

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            resolved = self.peb._resolve_tag_id(str(first_id))
        self.assertEqual(resolved, first_id)
        self.assertIn('Warning', err.getvalue())

        # Unambiguous tokens produce no warning
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.peb._resolve_tag_id("first"), first_id)
        self.assertEqual(err.getvalue(), '')

    def test_tag_link_requires_existing_owner_and_tag(self):
        """add_tag_to_* must not create orphan rows or report false success"""
        tag_id = self.peb.db.create_tag("real")
        self.assertFalse(self.peb.db.add_tag_to_entry(9999, tag_id))
        self.assertFalse(self.peb.db.add_tag_to_note(9999, tag_id))

        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}", description='d'))
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'], title='E', content='c'))
        self.assertFalse(
            self.peb.db.add_tag_to_entry(entry['data']['id'], 9999))
        self.assertTrue(
            self.peb.db.add_tag_to_entry(entry['data']['id'], tag_id))
        self.assertTrue(  # re-link is a successful no-op
            self.peb.db.add_tag_to_entry(entry['data']['id'], tag_id))

        conn = self.peb.db.connect()
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM entry_tags").fetchone()[0], 1)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM note_tags").fetchone()[0], 0)

    def test_tag_link_failure_is_reported_not_silent(self):
        """Entry/note are kept but a failed tag link is reported in the message"""
        from unittest import mock
        notebook = self.peb.create_notebook(Args(
            name=f"Test_Notebook_{os.urandom(4).hex()}", description='d'))
        with mock.patch.object(self.peb.db, 'create_tag', return_value=None):
            entry = self.peb.create_entry(Args(
                notebook_id=notebook['data']['id'], title='E', content='c',
                tags='alpha,beta'))
            self.assertIsNotNone(entry.get('data'))  # entry preserved
            self.assertIn('failed to link tag(s): alpha, beta',
                          entry['message'])

            note = self.peb.create_note(Args(
                entry_id=entry['data']['id'], content='n', tags='alpha'))
            self.assertIsNotNone(note.get('data'))
            self.assertIn('failed to link tag(s): alpha', note['message'])

    def test_search_edge_cases(self):
        """Test search functionality edge cases"""
        # Clean database first - close connection before removing
        if hasattr(self, 'peb'):
            self.peb.db.close()
            self.peb = None
            
        if self.db_file.exists():
            os.remove(self.db_file)
            
        # Create fresh ProjEB instance
        self.peb = ProjEB(api_mode=True)
        
        # Test empty search
        search_result = self.peb.search(Args(query=''))
        self.assertEqual(len(search_result['data']), 0)
        
        # Test search with special characters
        search_result = self.peb.search(Args(query='test%_[]'))
        self.assertEqual(len(search_result['data']), 0)
        
        # Test search with very long query
        search_result = self.peb.search(Args(query='a' * 1000))
        self.assertEqual(len(search_result['data']), 0)
        
        # Test search with invalid tag
        search_result = self.peb.search(Args(
            query='test',
            tag=9999
        ))
        self.assertEqual(len(search_result['data']), 0)

    def test_backup_restore_edge_cases(self):
        """Test backup/restore edge cases"""
        # Test restore with invalid backup file
        restore_result = self.peb.restore(Args(
            backup_file='nonexistent.zip'
        ))
        self.assertIn('Backup file not found', restore_result['message'])
        
        # Test restore with invalid zip file
        invalid_zip = self.dirs['backups'] / 'invalid.zip'
        invalid_zip.write_text('not a zip file')
        restore_result = self.peb.restore(Args(
            backup_file=str(invalid_zip)
        ))
        self.assertIn('failed', restore_result['message'])
        
        # Test backup to read-only directory
        readonly_dir = self.dirs['backups'] / 'readonly'
        readonly_dir.mkdir(exist_ok=True)
        
        # Store original backup directory
        old_backup_dir = self.peb.config['backup']['dir']
        
        try:
            # Make directory read-only
            if os.name == 'nt':  # Windows
                import stat
                # Remove write permissions from directory
                current_permissions = os.stat(readonly_dir).st_mode
                os.chmod(readonly_dir, current_permissions & ~stat.S_IWRITE)
                
                # Verify directory is actually read-only
                if os.access(readonly_dir, os.W_OK):
                    self.skipTest("Could not make directory read-only on Windows")
            else:
                os.chmod(readonly_dir, 0o444)
            
            # Configure backup directory
            self.peb.config['backup']['dir'] = str(readonly_dir)
            
            # Attempt backup to read-only directory
            backup_result = self.peb.backup(Args())
            self.assertIn('not writable', backup_result['message'])
            
        finally:
            # Restore permissions and configuration
            if os.name == 'nt':  # Windows
                os.chmod(readonly_dir, stat.S_IWRITE | stat.S_IREAD)
            else:
                os.chmod(readonly_dir, 0o777)
            # Restore original backup directory
            self.peb.config['backup']['dir'] = old_backup_dir

    def test_import_export_edge_cases(self):
        """Test import/export edge cases"""
        # Test import with invalid JSON file
        invalid_json = self.dirs['exports'] / 'invalid.json'
        invalid_json.write_text('not a json file')
        import_result = self.peb.import_data(Args(
            file=str(invalid_json)
        ))
        self.assertIn('failed', import_result['message'])
        
        # Test import with missing required fields
        invalid_data = self.dirs['exports'] / 'missing_fields.json'
        invalid_data.write_text('{}')
        
        import_result = self.peb.import_data(Args(
            file=str(invalid_data)
        ))
        self.assertIn('successfully', import_result['message'])
        
        # Test export to read-only directory
        readonly_dir = self.dirs['exports'] / 'readonly'
        readonly_dir.mkdir(exist_ok=True)
        
        # Store original export directory
        old_export_dir = self.peb.config['export']['dir']
        
        try:
            # Make directory read-only
            if os.name == 'nt':  # Windows
                import stat
                # Remove write permissions from directory
                current_permissions = os.stat(readonly_dir).st_mode
                os.chmod(readonly_dir, current_permissions & ~stat.S_IWRITE)
                
                # Verify directory is actually read-only
                if os.access(readonly_dir, os.W_OK):
                    self.skipTest("Could not make directory read-only on Windows")
            else:
                os.chmod(readonly_dir, 0o444)
            
            # Configure export directory
            self.peb.config['export']['dir'] = str(readonly_dir)
            
            # Attempt export to read-only directory
            export_result = self.peb.export_data(Args())
            self.assertIn('not writable', export_result['message'])
            
        finally:
            # Restore permissions and configuration
            if os.name == 'nt':  # Windows
                os.chmod(readonly_dir, stat.S_IWRITE | stat.S_IREAD)
            else:
                os.chmod(readonly_dir, 0o777)
            # Restore original export directory
            self.peb.config['export']['dir'] = old_export_dir

    def test_database_operations_errors(self):
        """Test database operations error handling"""
        # Test invalid SQL
        with self.assertRaises(sqlite3.Error):
            self.peb.db.conn.execute("INVALID SQL")
        
        # Test duplicate constraint violations
        notebook = self.peb.create_notebook(Args(
            name="Test_Notebook",
            description="Test"
        ))
        self.assertIsNotNone(notebook.get('data'))
        
        # Try creating same notebook again
        duplicate = self.peb.create_notebook(Args(
            name="Test_Notebook",
            description="Test"
        ))
        self.assertIsNone(duplicate.get('data'))
        
        # Test invalid foreign key
        invalid_entry = self.peb.create_entry(Args(
            notebook_id=999999,
            title="Test Entry",
            content="Test"
        ))
        self.assertIsNone(invalid_entry.get('data'))

    def test_import_export_errors(self):
        """Test import/export error handling"""
        # Test export with read-only directory (only assert when OS enforces read-only)
        readonly_dir = self.dirs['exports'] / 'readonly_err'
        readonly_dir.mkdir(exist_ok=True)
        old_export_dir = self.peb.config['export']['dir']
        os.chmod(readonly_dir, 0o444)  # Read-only
        
        try:
            self.peb.config['export']['dir'] = str(readonly_dir)
            if not os.access(readonly_dir, os.W_OK):
                result = self.peb.export_data(Args())
                self.assertIn('failed', result['message'].lower())
        finally:
            self.peb.config['export']['dir'] = old_export_dir
            os.chmod(readonly_dir, 0o777)  # Restore permissions
            shutil.rmtree(readonly_dir, ignore_errors=True)
        
        # Test import with invalid JSON
        invalid_json = self.dirs['exports'] / 'invalid.json'
        invalid_json.write_text('{"invalid": json}')
        
        result = self.peb.import_data(Args(file=str(invalid_json)))
        self.assertIn('failed', result['message'].lower())
        
        # Test import with missing required data
        empty_json = self.dirs['exports'] / 'empty.json'
        empty_json.write_text('{}')
        
        result = self.peb.import_data(Args(file=str(empty_json)))
        self.assertIn('successfully', result['message'])

    def test_attachment_operations(self):
        """Test attachment operations and error handling"""
        # Create test files
        valid_file = self.dirs['attachments'] / 'valid.txt'
        valid_file.write_text('Valid content')
        
        # Test valid attachment
        notebook = self.peb.create_notebook(Args(
            name="Test_Notebook",
            description="Test"
        ))
        
        entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title="Test Entry",
            content="Test",
            attachments=str(valid_file)
        ))
        self.assertIsNotNone(entry.get('data'))
        
        # Verify attachment was stored
        attachments = self.peb.db.get_attachments(entry_id=entry['data']['id'])
        self.assertEqual(len(attachments), 1)
        
        # Test invalid attachment path
        invalid_entry = self.peb.create_entry(Args(
            notebook_id=notebook['data']['id'],
            title="Invalid Entry",
            content="Test",
            attachments="nonexistent.txt"
        ))
        self.assertIsNone(invalid_entry.get('data'))

    def test_iso_timestamp_format(self):
        """Test that timestamps are stored as ISO-8601 strings."""
        notebook = self.peb.create_notebook(Args(
            name="Timestamp_Notebook",
            description="Testing ISO timestamps"
        ))
        self.assertIsNotNone(notebook.get('data'))
        notebook_id = notebook['data']['id']

        attachment_file = self.dirs['attachments'] / 'ts_attachment.txt'
        attachment_file.write_text('timestamp test content')

        entry = self.peb.create_entry(Args(
            notebook_id=notebook_id,
            title="Timestamp Entry",
            content="Entry content",
            attachments=str(attachment_file)
        ))
        self.assertIsNotNone(entry.get('data'))
        entry_id = entry['data']['id']

        note = self.peb.create_note(Args(
            entry_id=entry_id,
            content="Note content"
        ))
        self.assertIsNotNone(note.get('data'))

        notebooks = [nb for nb in self.peb.db.get_notebooks() if nb[0] == notebook_id]
        entries = [e for e in self.peb.db.get_entries(notebook_id=notebook_id) if e[0] == entry_id]
        attachments = self.peb.db.get_attachments(entry_id=entry_id)
        notes = self.peb.db.get_notes(entry_id)

        self.assertEqual(len(notebooks), 1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(len(attachments), 1)
        self.assertEqual(len(notes), 1)

        timestamps = [
            notebooks[0][3],
            entries[0][4],
            attachments[0][5],
            notes[0][3],
        ]
        for ts in timestamps:
            self.assertIsInstance(ts, str)
            self.assertIsInstance(_parse_ts(ts), datetime)

    def test_entry_attachment_physical_copy(self):
        """Entry attachments are copied into storage with UUID names and intact bytes."""
        src_dir = self.base_dir / 'src_entry_copy'
        src_dir.mkdir(exist_ok=True)
        try:
            src_file = src_dir / 'sample.bin'
            payload = b'\x00\x01\x02ProjEB-binary-data\xff\xfe'
            src_file.write_bytes(payload)

            nb = self.peb.create_notebook(Args(name='NB_EntryCopy', description='d'))
            entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Binary Entry',
                content='body',
                attachments=str(src_file)
            ))
            self.assertIsNotNone(entry['data'])

            rows = self.peb.db.get_attachments(entry_id=entry['data']['id'])
            self.assertEqual(len(rows), 1)
            original_name, stored_name = rows[0][1], rows[0][2]
            self.assertEqual(original_name, 'sample.bin')
            self.assertRegex(stored_name, r'^[0-9a-f-]{36}\.bin$')

            stored_path = self.dirs['attachments'] / stored_name
            self.assertTrue(stored_path.is_file())
            self.assertEqual(stored_path.read_bytes(), payload)
            # Source file remains untouched
            self.assertTrue(src_file.is_file())
            self.assertEqual(src_file.read_bytes(), payload)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_note_attachment_physical_copy_and_missing(self):
        """Note attachments are copied; missing note attachment fails before DB write."""
        src_dir = self.base_dir / 'src_note_copy'
        src_dir.mkdir(exist_ok=True)
        try:
            src_file = src_dir / 'note_data.txt'
            src_file.write_text('note attachment body')

            nb = self.peb.create_notebook(Args(name='NB_NoteCopy', description='d'))
            entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Entry for Note',
                content='body'
            ))
            entry_id = entry['data']['id']

            note = self.peb.create_note(Args(
                entry_id=entry_id,
                content='Note with file',
                attachments=str(src_file)
            ))
            self.assertIsNotNone(note['data'])
            rows = self.peb.db.get_attachments(note_id=note['data']['id'])
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1], 'note_data.txt')
            stored_path = self.dirs['attachments'] / rows[0][2]
            self.assertTrue(stored_path.is_file())
            self.assertEqual(stored_path.read_text(), 'note attachment body')

            notes_before = len(self.peb.db.get_notes(entry_id))
            bad_note = self.peb.create_note(Args(
                entry_id=entry_id,
                content='Should not be saved',
                attachments=str(src_dir / 'missing.txt')
            ))
            self.assertIsNone(bad_note['data'])
            self.assertIn('Attachment not found', bad_note['message'])
            self.assertEqual(len(self.peb.db.get_notes(entry_id)), notes_before)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_attachment_csv_whitespace_and_blank(self):
        """Whitespace-padded CSV tokens are trimmed; blank CSV adds zero attachments."""
        src_dir = self.base_dir / 'src_csv'
        src_dir.mkdir(exist_ok=True)
        try:
            file_a = src_dir / 'a.txt'
            file_b = src_dir / 'b.csv'
            file_a.write_text('alpha')
            file_b.write_text('col1,col2\n1,2\n')

            nb = self.peb.create_notebook(Args(name='NB_CSV', description='d'))
            entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Padded CSV',
                content='body',
                attachments=f" {file_a} , {file_b} ,"
            ))
            self.assertIsNotNone(entry['data'])
            rows = self.peb.db.get_attachments(entry_id=entry['data']['id'])
            self.assertEqual(len(rows), 2)
            self.assertEqual({r[1] for r in rows}, {'a.txt', 'b.csv'})
            for r in rows:
                self.assertTrue((self.dirs['attachments'] / r[2]).is_file())

            blank_entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Blank CSV',
                content='body',
                attachments=' ,  , '
            ))
            self.assertIsNotNone(blank_entry['data'])
            self.assertEqual(
                len(self.peb.db.get_attachments(entry_id=blank_entry['data']['id'])),
                0
            )
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_duplicate_attachment_filenames_get_distinct_stored_names(self):
        """Same original filename from different sources or entries never overwrites."""
        src_dir = self.base_dir / 'src_dup_names'
        dir_a = src_dir / 'dirA'
        dir_b = src_dir / 'dirB'
        dir_a.mkdir(parents=True, exist_ok=True)
        dir_b.mkdir(parents=True, exist_ok=True)
        try:
            file_a = dir_a / 'data.csv'
            file_b = dir_b / 'data.csv'
            file_a.write_text('from_A')
            file_b.write_text('from_B')

            nb = self.peb.create_notebook(Args(name='NB_DupNames', description='d'))
            e1 = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Entry 1',
                content='c1',
                attachments=f"{file_a},{file_b}"
            ))
            e2 = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Entry 2',
                content='c2',
                attachments=str(file_a)
            ))
            rows1 = self.peb.db.get_attachments(entry_id=e1['data']['id'])
            rows2 = self.peb.db.get_attachments(entry_id=e2['data']['id'])
            all_rows = rows1 + rows2
            self.assertEqual(len(all_rows), 3)
            stored_names = [r[2] for r in all_rows]
            self.assertEqual(len(set(stored_names)), 3)
            contents = {
                (self.dirs['attachments'] / r[2]).read_text()
                for r in rows1
            }
            self.assertEqual(contents, {'from_A', 'from_B'})
            self.assertEqual(
                (self.dirs['attachments'] / rows2[0][2]).read_text(),
                'from_A'
            )
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_attachment_copy_failure_rolls_back_and_cleans_up(self):
        """If copying a later attachment fails, DB rolls back and copied files are removed."""
        src_dir = self.base_dir / 'src_copy_fail'
        src_dir.mkdir(exist_ok=True)
        try:
            f1 = src_dir / 'first.txt'
            f2 = src_dir / 'second.txt'
            f1.write_text('one')
            f2.write_text('two')

            nb = self.peb.create_notebook(Args(name='NB_CopyFail', description='d'))
            before_files = set(self.dirs['attachments'].iterdir())
            real_copy2 = shutil.copy2
            calls = {'count': 0}

            def flaky_copy2(src, dst, *args, **kwargs):
                calls['count'] += 1
                if calls['count'] == 2:
                    raise OSError('simulated disk full')
                return real_copy2(src, dst, *args, **kwargs)

            with mock.patch('database.shutil.copy2', side_effect=flaky_copy2):
                res = self.peb.create_entry(Args(
                    notebook_id=nb['data']['id'],
                    title='Rollback Entry',
                    content='body',
                    attachments=f"{f1},{f2}"
                ))

            self.assertIsNone(res['data'])
            self.assertEqual(self.peb.db.get_entries(notebook_id=nb['data']['id']), [])
            cur = self.peb.db.connect().cursor()
            cur.execute("SELECT COUNT(*) FROM attachments")
            self.assertEqual(cur.fetchone()[0], 0)
            after_files = set(self.dirs['attachments'].iterdir())
            self.assertEqual(after_files, before_files)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_attachment_unwritable_dir_fails_cleanly(self):
        """Pointing attachments_dir beneath a regular file fails cleanly with no DB rows."""
        src_dir = self.base_dir / 'src_unwritable'
        src_dir.mkdir(exist_ok=True)
        blocker = self.base_dir / 'not_a_dir.txt'
        blocker.write_text('blocker')
        orig_dir = self.peb.db.attachments_dir
        try:
            src_file = src_dir / 'doc.txt'
            src_file.write_text('hello')
            nb = self.peb.create_notebook(Args(name='NB_Unwritable', description='d'))
            self.peb.db.attachments_dir = blocker / 'nested'

            res = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Unwritable Entry',
                content='body',
                attachments=str(src_file)
            ))
            self.assertIsNone(res['data'])
            self.assertEqual(self.peb.db.get_entries(notebook_id=nb['data']['id']), [])
            cur = self.peb.db.connect().cursor()
            cur.execute("SELECT COUNT(*) FROM attachments")
            self.assertEqual(cur.fetchone()[0], 0)
        finally:
            self.peb.db.attachments_dir = orig_dir
            if blocker.exists():
                blocker.unlink()
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_duplicate_entry_title_does_not_copy_attachments(self):
        """Duplicate entry title fails before copying any attachment files."""
        src_dir = self.base_dir / 'src_dup_title'
        src_dir.mkdir(exist_ok=True)
        try:
            src_file = src_dir / 'a.txt'
            src_file.write_text('payload')
            nb = self.peb.create_notebook(Args(name='NB_DupTitle', description='d'))
            first = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Unique Title',
                content='body'
            ))
            self.assertIsNotNone(first['data'])

            before_files = set(self.dirs['attachments'].iterdir())
            dup = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Unique Title',
                content='body 2',
                attachments=str(src_file)
            ))
            self.assertIsNone(dup['data'])
            after_files = set(self.dirs['attachments'].iterdir())
            self.assertEqual(after_files, before_files)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_backup_restore_attachment_round_trip(self):
        """Backup and restore preserves DB attachment rows and physical file bytes."""
        src_dir = self.base_dir / 'src_roundtrip'
        src_dir.mkdir(exist_ok=True)
        try:
            entry_file = src_dir / 'entry_data.bin'
            note_file = src_dir / 'note_data.txt'
            entry_bytes = b'\x89PNG\r\n\x1a\nfake-png-bytes'
            note_bytes = b'note-attachment-round-trip'
            entry_file.write_bytes(entry_bytes)
            note_file.write_bytes(note_bytes)

            nb = self.peb.create_notebook(Args(name='NB_RT', description='d'))
            entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='RT Entry',
                content='body',
                attachments=str(entry_file)
            ))
            note = self.peb.create_note(Args(
                entry_id=entry['data']['id'],
                content='RT Note',
                attachments=str(note_file)
            ))
            orig_entry_att = self.peb.db.get_attachments(entry_id=entry['data']['id'])
            orig_note_att = self.peb.db.get_attachments(note_id=note['data']['id'])

            backup_res = self.peb.backup(Args())
            self.assertIn('Backup created at', backup_res['message'])
            backup_path = Path(backup_res['message'].split('Backup created at ')[-1].strip())
            self.assertTrue(backup_path.is_file())

            # Wipe DB and attachments directory
            self.peb.db.close()
            os.remove(self.db_file)
            shutil.rmtree(self.dirs['attachments'])
            self.assertFalse(self.db_file.exists())
            self.assertFalse(self.dirs['attachments'].exists())

            self.peb = ProjEB(api_mode=True)
            restore_res = self.peb.restore(Args(backup_file=str(backup_path)))
            self.assertEqual(restore_res['message'], 'Restore completed successfully')

            restored_entry_att = self.peb.db.get_attachments(entry_id=entry['data']['id'])
            restored_note_att = self.peb.db.get_attachments(note_id=note['data']['id'])
            self.assertEqual(restored_entry_att, orig_entry_att)
            self.assertEqual(restored_note_att, orig_note_att)

            self.assertEqual(
                (self.dirs['attachments'] / restored_entry_att[0][2]).read_bytes(),
                entry_bytes
            )
            self.assertEqual(
                (self.dirs['attachments'] / restored_note_att[0][2]).read_bytes(),
                note_bytes
            )
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_restore_custom_attachments_dir_name(self):
        """Restore writes attachments into the configured dir even when not named 'attachments'."""
        custom_root = self.base_dir / 'custom_restore_case'
        custom_root.mkdir(exist_ok=True)
        try:
            custom_db = custom_root / 'custom.db'
            custom_att = custom_root / 'stored_files'
            custom_bak = custom_root / 'bak'
            custom_exp = custom_root / 'exp'
            custom_ini = custom_root / 'custom.ini'
            custom_ini.write_text(
                f"[database]\nfile = {custom_db.absolute()}\n\n"
                f"[attachments]\ndir = {custom_att.absolute()}\n\n"
                f"[backup]\ndir = {custom_bak.absolute()}\n\n"
                f"[export]\ndir = {custom_exp.absolute()}\n"
            )
            src_file = custom_root / 'payload.txt'
            src_file.write_text('custom dir payload')

            self.peb.db.close()
            os.environ['PROJEB_CONFIG'] = str(custom_ini.absolute())
            self.peb = ProjEB(api_mode=True)

            nb = self.peb.create_notebook(Args(name='NB_Custom', description='d'))
            entry = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='Custom Dir Entry',
                content='body',
                attachments=str(src_file)
            ))
            stored_name = self.peb.db.get_attachments(entry_id=entry['data']['id'])[0][2]
            self.assertTrue((custom_att / stored_name).is_file())

            backup_res = self.peb.backup(Args())
            backup_path = Path(backup_res['message'].split('Backup created at ')[-1].strip())

            self.peb.db.close()
            custom_db.unlink()
            shutil.rmtree(custom_att)

            self.peb = ProjEB(api_mode=True)
            restore_res = self.peb.restore(Args(backup_file=str(backup_path)))
            self.assertEqual(restore_res['message'], 'Restore completed successfully')
            self.assertTrue((custom_att / stored_name).is_file())
            self.assertEqual((custom_att / stored_name).read_text(), 'custom dir payload')
            self.assertFalse((custom_root / 'attachments').exists())
        finally:
            if getattr(self, 'peb', None) and getattr(self.peb, 'db', None):
                self.peb.db.close()
                self.peb = None
            shutil.rmtree(custom_root, ignore_errors=True)

    def test_restore_rejects_zip_slip_and_missing_db(self):
        """Restore rejects zip-slip attachment paths and archives missing the DB."""
        nb = self.peb.create_notebook(Args(name='NB_Intact', description='keep me'))
        self.assertIsNotNone(nb['data'])

        # 1. Archive with zip-slip member
        slip_zip = self.dirs['backups'] / 'zip_slip.zip'
        outside_file = self.base_dir / 'escaped.txt'
        with zipfile.ZipFile(slip_zip, 'w') as zf:
            zf.write(self.db_file, self.db_file.name)
            zf.writestr('attachments/../escaped.txt', 'malicious')

        slip_res = self.peb.restore(Args(backup_file=str(slip_zip)))
        self.assertIn('Restore failed', slip_res['message'])
        self.assertFalse(outside_file.exists())
        # Existing DB remains open and intact
        self.assertEqual(len(self.peb.db.get_notebooks()), 1)

        # 2. Archive with Windows drive-relative member
        if os.name == 'nt':
            drive_zip = self.dirs['backups'] / 'drive_rel.zip'
            with zipfile.ZipFile(drive_zip, 'w') as zf:
                zf.write(self.db_file, self.db_file.name)
                zf.writestr('attachments/C:escaped.txt', 'malicious')
            drive_res = self.peb.restore(Args(backup_file=str(drive_zip)))
            self.assertIn('Restore failed', drive_res['message'])
            self.assertEqual(len(self.peb.db.get_notebooks()), 1)

        # 3. Archive missing the database file
        no_db_zip = self.dirs['backups'] / 'no_db.zip'
        with zipfile.ZipFile(no_db_zip, 'w') as zf:
            zf.writestr('attachments/orphan.txt', 'hello')

        no_db_res = self.peb.restore(Args(backup_file=str(no_db_zip)))
        self.assertIn('Restore failed', no_db_res['message'])
        self.assertEqual(len(self.peb.db.get_notebooks()), 1)

    def test_readonly_attachment_cleaned_up_on_rollback(self):
        """A read-only attachment copied before a later failure is still cleaned up."""
        src_dir = self.base_dir / 'src_ro_rollback'
        src_dir.mkdir(exist_ok=True)
        f1 = src_dir / 'readonly.txt'
        f2 = src_dir / 'second.txt'
        try:
            f1.write_text('read only content')
            f2.write_text('second content')
            os.chmod(str(f1), 0o444)

            nb = self.peb.create_notebook(Args(name='NB_RORollback', description='d'))
            before_files = set(self.dirs['attachments'].iterdir())
            real_copy2 = shutil.copy2
            calls = {'count': 0}

            def flaky_copy2(src, dst, *args, **kwargs):
                calls['count'] += 1
                if calls['count'] == 2:
                    raise OSError('simulated failure on second file')
                return real_copy2(src, dst, *args, **kwargs)

            with mock.patch('database.shutil.copy2', side_effect=flaky_copy2):
                res = self.peb.create_entry(Args(
                    notebook_id=nb['data']['id'],
                    title='RO Rollback Entry',
                    content='body',
                    attachments=f"{f1},{f2}"
                ))

            self.assertIsNone(res['data'])
            self.assertEqual(set(self.dirs['attachments'].iterdir()), before_files)
        finally:
            if f1.exists():
                try:
                    os.chmod(str(f1), 0o666)
                except OSError:
                    pass
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_create_note_nonexistent_entry_id_does_not_copy_attachments(self):
        """create_note rejects a nonexistent entry_id before copying attachments."""
        src_dir = self.base_dir / 'src_bad_entry_id'
        src_dir.mkdir(exist_ok=True)
        try:
            src_file = src_dir / 'orphan.txt'
            src_file.write_text('should not be copied')
            before_files = set(self.dirs['attachments'].iterdir())

            res = self.peb.create_note(Args(
                entry_id=99999,
                content='Orphan note',
                attachments=str(src_file)
            ))
            self.assertIsNone(res['data'])
            self.assertIn('not found', res['message'])
            self.assertEqual(self.peb.db.get_notes(99999), [])
            self.assertEqual(set(self.dirs['attachments'].iterdir()), before_files)
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_restore_mid_extraction_failure_preserves_existing_db(self):
        """If attachment extraction fails mid-restore, the prior DB is restored and usable."""
        src_dir = self.base_dir / 'src_mid_restore'
        src_dir.mkdir(exist_ok=True)
        try:
            src_file = src_dir / 'att.txt'
            src_file.write_text('payload')
            nb1 = self.peb.create_notebook(Args(name='NB_Before', description='d1'))
            self.peb.create_entry(Args(
                notebook_id=nb1['data']['id'],
                title='Before Entry',
                content='body',
                attachments=str(src_file)
            ))

            backup_res = self.peb.backup(Args())
            backup_path = Path(
                backup_res['message'].split('Backup created at ')[-1].strip()
            )

            # Mutate live DB after backup
            self.peb.create_notebook(Args(name='NB_After', description='d2'))
            self.assertEqual(len(self.peb.db.get_notebooks()), 2)

            with mock.patch(
                'peb.shutil.copyfileobj',
                side_effect=OSError('simulated extraction failure')
            ):
                res = self.peb.restore(Args(backup_file=str(backup_path)))

            self.assertIn('Restore failed', res['message'])
            self.assertFalse(
                self.db_file.with_name(f"{self.db_file.name}.restore_bak").exists()
            )
            names = {nb[1] for nb in self.peb.db.get_notebooks()}
            self.assertEqual(names, {'NB_Before', 'NB_After'})
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_search_includes_notes_and_note_only_tags(self):
        """Search returns matching entries and notes, including note-only tags."""
        nb = self.peb.create_notebook(Args(name='NB_NoteSearch', description='d'))
        nb_id = nb['data']['id']
        entry = self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='PCR Protocol',
            content='SharedNeedle in entry body',
            tags='entry_only_tag'
        ))
        entry_id = entry['data']['id']
        note = self.peb.create_note(Args(
            entry_id=entry_id,
            content='SharedNeedle in note body',
            tags='note_only_tag'
        ))
        note_id = note['data']['id']

        # Untagged search returns both entry and note
        all_hits = self.peb.search(Args(query='SharedNeedle'))
        self.assertEqual(len(all_hits['data']), 2)
        types = {row['Type'] for row in all_hits['data']}
        self.assertEqual(types, {'entry', 'note'})
        note_hit = next(r for r in all_hits['data'] if r['Type'] == 'note')
        self.assertEqual(note_hit['ID'], note_id)
        self.assertEqual(note_hit['EntryID'], entry_id)
        self.assertEqual(note_hit['NotebookID'], nb_id)
        self.assertEqual(note_hit['Title'], 'PCR Protocol')
        self.assertEqual(note_hit['Content'], 'SharedNeedle in note body')

        # Tag filter matching only the note (parent entry does not carry it)
        note_tag_hits = self.peb.search(
            Args(query='SharedNeedle', tag='note_only_tag')
        )
        self.assertEqual(len(note_tag_hits['data']), 1)
        self.assertEqual(note_tag_hits['data'][0]['Type'], 'note')
        self.assertEqual(note_tag_hits['data'][0]['ID'], note_id)

        # Tag filter matching only the entry
        entry_tag_hits = self.peb.search(
            Args(query='SharedNeedle', tag='entry_only_tag')
        )
        self.assertEqual(len(entry_tag_hits['data']), 1)
        self.assertEqual(entry_tag_hits['data'][0]['Type'], 'entry')
        self.assertEqual(entry_tag_hits['data'][0]['ID'], entry_id)

    def test_archived_notebook_blocks_create_entry_and_attachments(self):
        """Archived notebooks reject create_entry before copying attachments."""
        src_dir = self.base_dir / 'src_archived_guard'
        src_dir.mkdir(exist_ok=True)
        try:
            att = src_dir / 'blocked.txt'
            att.write_text('should not copy')

            nb = self.peb.create_notebook(Args(name='NB_Arch', description='d'))
            nb_id = nb['data']['id']
            arch_res = self.peb.set_notebook_status(
                Args(notebook='NB_Arch', status='archived')
            )
            self.assertEqual(arch_res['data'], {'id': nb_id, 'status': 'archived'})

            before_files = set(self.dirs['attachments'].iterdir())
            blocked = self.peb.create_entry(Args(
                notebook='NB_Arch',
                title='Blocked Entry',
                content='body',
                attachments=str(att)
            ))
            self.assertIsNone(blocked['data'])
            self.assertIn('archived', blocked['message'].lower())
            self.assertEqual(self.peb.db.get_entries(notebook_id=nb_id), [])
            self.assertEqual(set(self.dirs['attachments'].iterdir()), before_files)

            # Direct DB guard also rejects archived notebook
            self.assertIsNone(
                self.peb.db.create_entry(nb_id, 'Direct Blocked', 'body')
            )

            # Re-activating allows entry creation again
            act_res = self.peb.set_notebook_status(
                Args(notebook_id=nb_id, status='active')
            )
            self.assertEqual(act_res['data'], {'id': nb_id, 'status': 'active'})
            ok_entry = self.peb.create_entry(Args(
                notebook='NB_Arch',
                title='Allowed Entry',
                content='body'
            ))
            self.assertIsNotNone(ok_entry['data'])
        finally:
            shutil.rmtree(src_dir, ignore_errors=True)

    def test_note_name_lookup_and_list_notes_columns(self):
        """create_note and list_notes support --notebook + --entry and reject ambiguity."""
        nb = self.peb.create_notebook(Args(name='NB_Notes', description='d'))
        nb_id = nb['data']['id']
        entry = self.peb.create_entry(Args(
            notebook='NB_Notes',
            title='Run 1',
            content='body'
        ))
        entry_id = entry['data']['id']

        n1 = self.peb.create_note(Args(
            notebook='NB_Notes',
            entry='Run 1',
            content='Note via notebook name'
        ))
        self.assertIsNotNone(n1['data'])

        n2 = self.peb.create_note(Args(
            notebook_id=nb_id,
            entry='Run 1',
            content='Note via notebook ID'
        ))
        self.assertIsNotNone(n2['data'])

        listed = self.peb.list_notes(Args(notebook='NB_Notes', entry='Run 1'))
        self.assertEqual(len(listed['data']), 2)
        contents = {row['Content'] for row in listed['data']}
        self.assertEqual(
            contents, {'Note via notebook name', 'Note via notebook ID'}
        )
        for row in listed['data']:
            self.assertEqual(row['EntryID'], entry_id)
            self.assertIsInstance(_parse_ts(row['Created']), datetime)

        # Ambiguous or incomplete combinations fail explicitly
        for bad_args, substr in (
            (Args(content='x'), 'Must specify'),
            (Args(entry_id=entry_id, notebook='NB_Notes', entry='Run 1', content='x'), 'not both'),
            (Args(entry='Run 1', content='x'), '--entry requires'),
            (Args(notebook='NB_Notes', content='x'), 'requires --entry'),
            (Args(notebook='NB_Notes', entry='Missing', content='x'), 'not found'),
        ):
            res = self.peb.create_note(bad_args)
            self.assertIsNone(res['data'])
            self.assertIn(substr, res['message'])

    def test_init_version_and_list_entries(self):
        """init, version, and list_entries work with optional notebook/tag filters."""
        init_res = self.peb.init(Args())
        self.assertIn('initialized successfully', init_res['message'])
        self.assertIn('database', init_res['data'])

        ver_res = self.peb.version(Args())
        self.assertIn('ProjEB version', ver_res['message'])
        self.assertIn('version', ver_res['data'])

        nb1 = self.peb.create_notebook(Args(name='NB_One', description='d'))
        nb2 = self.peb.create_notebook(Args(name='NB_Two', description='d'))
        self.peb.create_entry(Args(
            notebook='NB_One', title='E1', content='c1', tags='t_shared,t_one'
        ))
        self.peb.create_entry(Args(
            notebook='NB_Two', title='E2', content='c2', tags='t_shared'
        ))

        all_entries = self.peb.list_entries(Args())
        self.assertEqual(len(all_entries['data']), 2)

        nb1_entries = self.peb.list_entries(Args(notebook='NB_One'))
        self.assertEqual([e['Title'] for e in nb1_entries['data']], ['E1'])

        tag_entries = self.peb.list_entries(Args(tag='t_shared'))
        self.assertEqual(len(tag_entries['data']), 2)

        both_entries = self.peb.list_entries(
            Args(notebook_id=nb2['data']['id'], tag='t_shared')
        )
        self.assertEqual([e['Title'] for e in both_entries['data']], ['E2'])

        missing_tag = self.peb.list_entries(Args(tag='no_such_tag'))
        self.assertEqual(missing_tag['data'], [])

        missing_nb = self.peb.list_entries(Args(notebook='NoSuchNB'))
        self.assertIsNone(missing_nb['data'])
        self.assertIn('not found', missing_nb['message'])

    def test_notebook_rename_and_status_edge_cases(self):
        """rename_notebook and set_notebook_status validate names, collisions, and status."""
        nb1 = self.peb.create_notebook(Args(name='OldNB', description='d'))
        self.peb.create_notebook(Args(name='TakenNB', description='d'))

        ok = self.peb.rename_notebook(Args(notebook='OldNB', new_name='NewNB'))
        self.assertEqual(ok['data'], {'id': nb1['data']['id'], 'name': 'NewNB'})
        self.assertIsNotNone(self.peb.db.get_notebook_by_name('NewNB'))
        self.assertIsNone(self.peb.db.get_notebook_by_name('OldNB'))

        # Empty name, collision, and missing notebook
        self.assertIsNone(
            self.peb.rename_notebook(Args(notebook='NewNB', new_name='  '))['data']
        )
        dup = self.peb.rename_notebook(
            Args(notebook='NewNB', new_name='TakenNB')
        )
        self.assertIsNone(dup['data'])
        self.assertIn('already exists', dup['message'])

        bad_status = self.peb.set_notebook_status(
            Args(notebook='NewNB', status='deleted')
        )
        self.assertIsNone(bad_status['data'])
        self.assertIn('Invalid status', bad_status['message'])

    def test_rename_delete_add_remove_tag_commands(self):
        """rename_tag, delete_tag, add_tag, and remove_tag enforce all invariants."""
        nb = self.peb.create_notebook(Args(name='NB_TagOps', description='d'))
        entry = self.peb.create_entry(Args(
            notebook='NB_TagOps', title='TagEntry', content='body'
        ))
        entry_id = entry['data']['id']
        note = self.peb.create_note(Args(entry_id=entry_id, content='note'))
        note_id = note['data']['id']

        # add_tag to entry (by notebook+entry) and to note (by note_id)
        add_e = self.peb.add_tag(Args(
            notebook='NB_TagOps', entry='TagEntry', tag='orig_tag'
        ))
        self.assertIsNotNone(add_e['data'])
        add_n = self.peb.add_tag(Args(note_id=note_id, tag='note_tag'))
        self.assertIsNotNone(add_n['data'])

        # Ambiguous entry + note target rejected
        ambig = self.peb.add_tag(Args(
            entry_id=entry_id, note_id=note_id, tag='bad'
        ))
        self.assertIsNone(ambig['data'])
        self.assertIn('not both', ambig['message'])

        # rename_tag succeeds and blocks collision / nonexistent
        ren_ok = self.peb.rename_tag(
            Args(old_tag='orig_tag', new_tag='renamed_tag')
        )
        self.assertIsNotNone(ren_ok['data'])
        self.assertIsNotNone(self.peb.db.get_tag_by_name('renamed_tag'))
        self.assertIsNone(self.peb.db.get_tag_by_name('orig_tag'))

        ren_dup = self.peb.rename_tag(
            Args(old_tag='renamed_tag', new_tag='note_tag')
        )
        self.assertIsNone(ren_dup['data'])
        self.assertIn('already exists', ren_dup['message'])

        ren_missing = self.peb.rename_tag(
            Args(old_tag='ghost', new_tag='other')
        )
        self.assertIsNone(ren_missing['data'])
        self.assertIn('not found', ren_missing['message'])

        # remove_tag succeeds when linked, fails explicitly when not linked
        rem_ok = self.peb.remove_tag(Args(
            notebook='NB_TagOps', entry='TagEntry', tag='renamed_tag'
        ))
        self.assertIsNotNone(rem_ok['data'])
        rem_again = self.peb.remove_tag(Args(
            entry_id=entry_id, tag='renamed_tag'
        ))
        self.assertIsNone(rem_again['data'])
        self.assertIn('not linked', rem_again['message'])

        rem_note = self.peb.remove_tag(Args(note_id=note_id, tag='note_tag'))
        self.assertIsNotNone(rem_note['data'])

        # delete_tag succeeds and rejects nonexistent
        del_ok = self.peb.delete_tag(Args(tag='renamed_tag'))
        self.assertIsNotNone(del_ok['data'])
        self.assertIsNone(self.peb.db.get_tag_by_name('renamed_tag'))

        del_missing = self.peb.delete_tag(Args(tag='renamed_tag'))
        self.assertIsNone(del_missing['data'])
        self.assertIn('not found', del_missing['message'])

    def test_step6_additional_edge_cases(self):
        """Cover notebook conflicts, tag/note/search edge cases, and DB error propagation."""
        nb1 = self.peb.create_notebook(Args(name='EdgeNB1', description='d1'))
        nb2 = self.peb.create_notebook(Args(name='EdgeNB2', description='d2'))
        nb1_id = nb1['data']['id']
        nb2_id = nb2['data']['id']

        # 1. Conflicting vs matching --notebook and --notebook-id
        conflict = self.peb.create_entry(Args(
            notebook='EdgeNB1', notebook_id=nb2_id, title='Bad', content='c'
        ))
        self.assertIsNone(conflict['data'])
        self.assertIn('Conflicting --notebook and --notebook-id', conflict['message'])

        matched = self.peb.create_entry(Args(
            notebook='EdgeNB1', notebook_id=nb1_id, title='TitleOnlyNeedle',
            content='plain body'
        ))
        self.assertIsNotNone(matched['data'])
        entry_id = matched['data']['id']

        # 2. list_notes via --entry-id (fixed columns) & error paths
        note = self.peb.create_note(Args(
            entry_id=entry_id, content='NoteOnlyNeedle', tags='n_tag_only'
        ))
        note_id = note['data']['id']
        listed_by_id = self.peb.list_notes(Args(entry_id=entry_id))
        self.assertEqual(len(listed_by_id['data']), 1)
        self.assertEqual(listed_by_id['data'][0]['EntryID'], entry_id)
        self.assertEqual(listed_by_id['data'][0]['Content'], 'NoteOnlyNeedle')
        self.assertIsInstance(
            _parse_ts(listed_by_id['data'][0]['Created']), datetime
        )
        for bad_list_args in (
            Args(),
            Args(entry_id=entry_id, notebook='EdgeNB1', entry='TitleOnlyNeedle'),
            Args(entry_id=99999),
        ):
            bad_res = self.peb.list_notes(bad_list_args)
            self.assertIsNone(bad_res['data'])
            self.assertIn('Failed to list notes', bad_res['message'])

        # 3. search: title-only entry match, note-only match, note-only tag by numeric ID
        title_hit = self.peb.search(Args(query='TitleOnlyNeedle'))
        self.assertEqual(len(title_hit['data']), 1)
        self.assertEqual(title_hit['data'][0]['Type'], 'entry')

        note_only_hit = self.peb.search(Args(query='NoteOnlyNeedle'))
        self.assertEqual(len(note_only_hit['data']), 1)
        self.assertEqual(note_only_hit['data'][0]['Type'], 'note')

        n_tag_row = self.peb.db.get_tag_by_name('n_tag_only')
        note_by_tag_id = self.peb.search(
            Args(query='NoteOnlyNeedle', tag=str(n_tag_row[0]))
        )
        self.assertEqual(len(note_by_tag_id['data']), 1)
        self.assertEqual(note_by_tag_id['data'][0]['ID'], note_id)

        # 4. rename_notebook by ID & nonexistent; set_notebook_status nonexistent
        ren_by_id = self.peb.rename_notebook(
            Args(notebook_id=nb2_id, new_name='EdgeNB2_Renamed')
        )
        self.assertEqual(
            ren_by_id['data'], {'id': nb2_id, 'name': 'EdgeNB2_Renamed'}
        )
        self.assertIsNone(
            self.peb.rename_notebook(Args(notebook_id=99999, new_name='X'))['data']
        )
        self.assertIsNone(
            self.peb.set_notebook_status(
                Args(notebook_id=99999, status='archived')
            )['data']
        )

        # 5. rename_tag by numeric ID, blank new_tag, and legacy padded collision
        conn = self.peb.db.connect()
        conn.execute(
            "INSERT INTO tags(name, description) VALUES(?, ?)",
            (" legacy_pad_ren ", "")
        )
        conn.commit()
        src_tag_id = self.peb.db.create_tag('src_for_id_rename')
        self.assertIsNone(
            self.peb.rename_tag(Args(old_tag=str(src_tag_id), new_tag='  '))['data']
        )
        pad_collision = self.peb.rename_tag(
            Args(old_tag=str(src_tag_id), new_tag='legacy_pad_ren')
        )
        self.assertIsNone(pad_collision['data'])
        self.assertIn('already exists', pad_collision['message'])

        ren_id_ok = self.peb.rename_tag(
            Args(old_tag=str(src_tag_id), new_tag='renamed_by_id')
        )
        self.assertEqual(
            ren_id_ok['data'], {'id': src_tag_id, 'name': 'renamed_by_id'}
        )

        # 6. add_tag / remove_tag edge cases
        self.assertIsNone(
            self.peb.add_tag(Args(entry_id=entry_id, tag='  '))['data']
        )
        self.assertIsNone(
            self.peb.add_tag(Args(note_id=99999, tag='x'))['data']
        )
        # Idempotent re-link
        self.assertIsNotNone(
            self.peb.add_tag(Args(entry_id=entry_id, tag='renamed_by_id'))['data']
        )
        self.assertIsNotNone(
            self.peb.add_tag(Args(entry_id=entry_id, tag='renamed_by_id'))['data']
        )
        self.assertIsNone(
            self.peb.remove_tag(Args(entry_id=entry_id, tag='ghost_tag'))['data']
        )
        self.assertIsNone(
            self.peb.remove_tag(Args(note_id=99999, tag='renamed_by_id'))['data']
        )
        unlinked_note = self.peb.remove_tag(
            Args(note_id=note_id, tag='renamed_by_id')
        )
        self.assertIsNone(unlinked_note['data'])
        self.assertIn('not linked', unlinked_note['message'])

        # 7. delete_tag live cascade on entry_tags + note_tags via numeric ID
        self.assertIsNotNone(
            self.peb.add_tag(Args(note_id=note_id, tag='renamed_by_id'))['data']
        )
        del_live = self.peb.delete_tag(Args(tag=str(src_tag_id)))
        self.assertEqual(del_live['data'], {'id': src_tag_id})
        self.assertEqual(self.peb.db.get_entry_tags(entry_id), [])
        self.assertNotIn(
            src_tag_id, [t[0] for t in self.peb.db.get_note_tags(note_id)]
        )

        # 8. DB error propagation in init, list_entries, and search
        with mock.patch.object(
            self.peb.db, 'create_database', return_value=False
        ):
            init_fail = self.peb.init(Args())
            self.assertIsNone(init_fail['data'])
            self.assertIn('Initialization failed', init_fail['message'])

        with mock.patch.object(
            self.peb.db, 'get_entries', side_effect=sqlite3.Error('boom')
        ):
            le_fail = self.peb.list_entries(Args())
            self.assertIsNone(le_fail['data'])
            self.assertIn('boom', le_fail['message'])

        with mock.patch.object(
            self.peb.db, 'search', side_effect=sqlite3.Error('search_boom')
        ):
            s_fail = self.peb.search(Args(query='x'))
            self.assertIsNone(s_fail['data'])
            self.assertIn('search_boom', s_fail['message'])

    def test_step7_review_hardening(self):
        """Verify export --overwrite, atomic restore, archived note guard, and padded rename."""
        work_dir = self.base_dir / 'step7_hardening'
        work_dir.mkdir(exist_ok=True)
        try:
            # 1. export --output refuses silent overwrite unless --overwrite
            out_file = work_dir / 'existing_export.json'
            out_file.write_text('{"keep": true}', encoding='utf-8')
            refused = self.peb.export_data(Args(output=str(out_file)))
            self.assertIn('already exists', refused['message'])
            self.assertEqual(
                out_file.read_text(encoding='utf-8'), '{"keep": true}'
            )
            replaced = self.peb.export_data(
                Args(output=str(out_file), overwrite=True)
            )
            self.assertEqual(replaced['message'], f"Data exported to {out_file}")
            self.assertIn('"notebooks"', out_file.read_text(encoding='utf-8'))

            # 2. create_note blocks archived notebooks and missing entry_id
            nb = self.peb.create_notebook(Args(name='ArchNoteNB', description='d'))
            nb_id = nb['data']['id']
            entry = self.peb.create_entry(
                Args(notebook_id=nb_id, title='E1', content='body')
            )
            entry_id = entry['data']['id']
            self.peb.set_notebook_status(
                Args(notebook_id=nb_id, status='archived')
            )
            att = work_dir / 'blocked_note.txt'
            att.write_text('do not copy', encoding='utf-8')
            before_att = set(self.dirs['attachments'].iterdir())
            blocked_note = self.peb.create_note(Args(
                entry_id=entry_id, content='nope', attachments=str(att)
            ))
            self.assertIsNone(blocked_note['data'])
            self.assertIn('archived', blocked_note['message'].lower())
            self.assertEqual(set(self.dirs['attachments'].iterdir()), before_att)
            self.assertIsNone(self.peb.db.create_note(entry_id, 'direct nope'))
            self.assertIsNone(self.peb.db.create_note(999999, 'orphan nope'))

            # 3. restore rolls back attachments on mid-extraction failure
            self.peb.set_notebook_status(
                Args(notebook_id=nb_id, status='active')
            )
            att2 = work_dir / 'keep_att.txt'
            att2.write_text('original_bytes', encoding='utf-8')
            self.peb.create_entry(Args(
                notebook_id=nb_id,
                title='E_Restore',
                content='b',
                attachments=str(att2)
            ))
            backup_res = self.peb.backup(Args())
            backup_path = Path(
                backup_res['message'].split('Backup created at ')[-1].strip()
            )
            sentinel = self.dirs['attachments'] / 'live_sentinel.txt'
            sentinel.write_text('live_only', encoding='utf-8')
            with mock.patch(
                'peb.shutil.copyfileobj',
                side_effect=OSError('mid-attachment fail')
            ):
                fail_res = self.peb.restore(Args(backup_file=str(backup_path)))
            self.assertIn('Restore failed', fail_res['message'])
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding='utf-8'), 'live_only')
            self.assertFalse(
                self.dirs['attachments'].with_name(
                    f"{self.dirs['attachments'].name}.restore_tmp"
                ).exists()
            )

            # 4. import_data warns on stderr when attachment file is missing
            imp_file = work_dir / 'missing_att_import.json'
            imp_file.write_text(json.dumps({
                'notebooks': [[1, 'ImpAttNB', 'd', '2025-01-01 00:00:00', 'active']],
                'entries': [[1, 1, 'ImpE', 'c', '2025-01-01 00:01:00']],
                'notes': [],
                'tags': [],
                'entry_tags': [],
                'note_tags': [],
                'attachments': [[
                    1, 'missing.csv', 'no_such_uuid.csv', 1, None,
                    '2025-01-01 00:02:00'
                ]],
            }), encoding='utf-8')
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                imp_res = self.peb.import_data(Args(file=str(imp_file)))
            self.assertEqual(imp_res['message'], 'Data imported successfully')
            self.assertIn('not found in', err_buf.getvalue())

            # 5. rename_notebook rejects collision with legacy padded name
            conn = self.peb.db.connect()
            conn.execute(
                "INSERT INTO notebooks(name, description, created_at, status) "
                "VALUES('  PaddedNB  ', 'd', '2025-01-01 00:00:00', 'active')"
            )
            conn.commit()
            self.assertFalse(self.peb.db.rename_notebook(nb_id, 'PaddedNB'))
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_step8_version_and_config_relative_paths(self):
        """Verify SemVer version format and config-relative paths."""
        ver = self.peb.version(Args())
        parts = ver['data']['version'].split('.')
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(p.isdigit() for p in parts))

        orig_cwd = os.getcwd()
        orig_cfg = os.environ.get('PROJEB_CONFIG')
        local_peb = None
        with tempfile.TemporaryDirectory(prefix='projeb_s8_cfg_') as root:
            root_path = Path(root)
            cfg_dir = root_path / 'cfg%20dir'
            run_cwd = root_path / 'other_cwd'
            cfg_dir.mkdir()
            run_cwd.mkdir()

            ini_path = cfg_dir / 'rel.ini'
            ini_path.write_text(
                '[database]\nfile = binder.db\n'
                '[attachments]\ndir = att\n'
                '[backup]\ndir = bak\n'
                '[export]\ndir = exp\n',
                encoding='utf-8-sig'
            )
            att_src = run_cwd / 'sample.txt'
            att_src.write_text('rel-cwd-attachment', encoding='utf-8')

            try:
                os.environ['PROJEB_CONFIG'] = str(ini_path)
                os.chdir(str(run_cwd))
                local_peb = ProjEB(api_mode=True)

                self.assertEqual(
                    Path(local_peb.config['database']['file']),
                    cfg_dir / 'binder.db'
                )
                self.assertEqual(
                    Path(local_peb.config['attachments']['dir']),
                    cfg_dir / 'att'
                )
                self.assertEqual(
                    Path(local_peb.config['backup']['dir']),
                    cfg_dir / 'bak'
                )
                self.assertEqual(
                    Path(local_peb.config['export']['dir']),
                    cfg_dir / 'exp'
                )

                nb = local_peb.create_notebook(
                    Args(name='RelNB', description='d')
                )
                self.assertIsNotNone(nb['data'])
                entry = local_peb.create_entry(Args(
                    notebook='RelNB',
                    title='RelEntry',
                    content='body',
                    attachments='sample.txt'
                ))
                self.assertIsNotNone(entry['data'])

                exp_res = local_peb.export_data(Args())
                self.assertIn('Data exported to', exp_res['message'])
                self.assertTrue(list((cfg_dir / 'exp').glob('export_*.json')))

                bak_res = local_peb.backup(Args())
                self.assertIn('Backup created at', bak_res['message'])
                bak_zips = list((cfg_dir / 'bak').glob('backup_*.zip'))
                self.assertEqual(len(bak_zips), 1)

                # CWD must only contain sample.txt (no DB or config dirs)
                self.assertEqual(
                    [p.name for p in run_cwd.iterdir()],
                    ['sample.txt']
                )

                # Restore from backup while still in run_cwd
                local_peb.db.close()
                (cfg_dir / 'binder.db').unlink()
                shutil.rmtree(str(cfg_dir / 'att'))
                local_peb = ProjEB(api_mode=True)
                rst = local_peb.restore(Args(backup_file=str(bak_zips[0])))
                self.assertEqual(
                    rst['message'], 'Restore completed successfully'
                )
                self.assertEqual(len(local_peb.db.get_notebooks()), 1)
                self.assertEqual(
                    [p.name for p in run_cwd.iterdir()],
                    ['sample.txt']
                )
            finally:
                if local_peb is not None and local_peb.db is not None:
                    local_peb.db.close()
                os.chdir(orig_cwd)
                if orig_cfg is not None:
                    os.environ['PROJEB_CONFIG'] = orig_cfg
                else:
                    os.environ.pop('PROJEB_CONFIG', None)

    def test_step8_config_fast_fail_validation(self):
        """Invalid, malformed, missing-dir, and drive-rel configs fail."""
        orig_cfg = os.environ.get('PROJEB_CONFIG')
        with tempfile.TemporaryDirectory(prefix='projeb_s8_badcfg_') as tmp:
            tmp_path = Path(tmp)
            try:
                # Blank and directory PROJEB_CONFIG
                for bad_env in ('', '   ', str(tmp_path)):
                    os.environ['PROJEB_CONFIG'] = bad_env
                    with self.assertRaises(RuntimeError):
                        ProjEB(api_mode=True)

                # NUL-byte in config path (simulated via os.environ.get)
                with mock.patch.object(
                    os.environ, 'get', return_value='bad\x00.ini'
                ):
                    with self.assertRaises(RuntimeError):
                        ProjEB(api_mode=True)

                # NUL-byte in INI option value
                nul_opt = tmp_path / 'nul_opt.ini'
                nul_opt.write_text(
                    '[database]\nfile = bad\x00.db\n'
                    '[attachments]\ndir = att\n'
                    '[backup]\ndir = bak\n'
                    '[export]\ndir = exp\n',
                    encoding='utf-8'
                )
                os.environ['PROJEB_CONFIG'] = str(nul_opt)
                with self.assertRaises(RuntimeError):
                    ProjEB(api_mode=True)

                # Malformed INI without section header
                malformed = tmp_path / 'malformed.ini'
                malformed.write_text('not_a_section = 1\n', encoding='utf-8')
                os.environ['PROJEB_CONFIG'] = str(malformed)
                with self.assertRaises(RuntimeError):
                    ProjEB(api_mode=True)

                # Missing 'dir' option in [backup]
                no_dir = tmp_path / 'no_dir.ini'
                no_dir.write_text(
                    '[database]\nfile = a.db\n'
                    '[attachments]\ndir = att\n'
                    '[backup]\n'
                    '[export]\ndir = exp\n',
                    encoding='utf-8'
                )
                os.environ['PROJEB_CONFIG'] = str(no_dir)
                with self.assertRaises(RuntimeError):
                    ProjEB(api_mode=True)

                # Blank option value
                blank_opt = tmp_path / 'blank_opt.ini'
                blank_opt.write_text(
                    '[database]\nfile =   \n'
                    '[attachments]\ndir = att\n'
                    '[backup]\ndir = bak\n'
                    '[export]\ndir = exp\n',
                    encoding='utf-8'
                )
                os.environ['PROJEB_CONFIG'] = str(blank_opt)
                with self.assertRaises(RuntimeError):
                    ProjEB(api_mode=True)

                if os.name == 'nt':
                    os.environ['PROJEB_CONFIG'] = 'C:rel.ini'
                    with self.assertRaises(RuntimeError):
                        ProjEB(api_mode=True)

                    drive_opt = tmp_path / 'drive_opt.ini'
                    drive_opt.write_text(
                        '[database]\nfile = C:rel.db\n'
                        '[attachments]\ndir = att\n'
                        '[backup]\ndir = bak\n'
                        '[export]\ndir = exp\n',
                        encoding='utf-8'
                    )
                    os.environ['PROJEB_CONFIG'] = str(drive_opt)
                    with self.assertRaises(RuntimeError):
                        ProjEB(api_mode=True)
            finally:
                if orig_cfg is not None:
                    os.environ['PROJEB_CONFIG'] = orig_cfg
                else:
                    os.environ.pop('PROJEB_CONFIG', None)

    def test_step8_backup_output_guards_and_atomicity(self):
        """Verify backup --output/--overwrite guards and atomicity."""
        work_dir = self.base_dir / 'step8_backup_cases'
        work_dir.mkdir(exist_ok=True)
        ro_target = work_dir / 'readonly.zip'
        blocker = work_dir / 'blocker_file.txt'
        orig_bak_dir = self.peb.config['backup']['dir']
        try:
            att_src = work_dir / 'att_s8.txt'
            att_src.write_text('s8-bytes', encoding='utf-8')
            nb = self.peb.create_notebook(Args(name='S8NB', description='d'))
            self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='S8Entry',
                content='body',
                attachments=str(att_src)
            ))

            # 1. Invalid --output paths
            for bad_out, expected in (
                ('   ', 'cannot be empty'),
                ('bad\x00.zip', 'NUL byte'),
                (str(work_dir), 'is a directory'),
                (str(self.db_file), 'cannot overwrite active database'),
                (
                    str(self.dirs['attachments'] / 'inside.zip'),
                    'inside attachments directory'
                ),
                (str(work_dir / 'missing_dir' / 'x.zip'), 'not writable'),
            ):
                res = self.peb.backup(Args(output=bad_out))
                self.assertIn('Backup failed', res['message'])
                self.assertIn(expected, res['message'])

            if os.name == 'nt':
                dr_res = self.peb.backup(Args(output='C:rel_out.zip'))
                self.assertIn('Drive-relative', dr_res['message'])

            # 2. Unwritable default backup dir (beneath regular file)
            blocker.write_text('not a dir', encoding='utf-8')
            self.peb.config['backup']['dir'] = str(blocker / 'nested')
            unw_res = self.peb.backup(Args())
            self.assertIn('not writable', unw_res['message'])
            self.peb.config['backup']['dir'] = orig_bak_dir

            # 3. Read-only target file
            ro_target.write_bytes(b'ro-keep')
            os.chmod(str(ro_target), 0o444)
            ro_res = self.peb.backup(Args(output=str(ro_target)))
            self.assertIn('not writable', ro_res['message'])
            self.assertEqual(ro_target.read_bytes(), b'ro-keep')

            # 4. Existing target refused without --overwrite; replaced with it
            custom_zip = work_dir / 'custom.zip'
            custom_zip.write_bytes(b'original-zip-bytes')
            refused = self.peb.backup(Args(output=str(custom_zip)))
            self.assertIn('already exists', refused['message'])
            self.assertEqual(custom_zip.read_bytes(), b'original-zip-bytes')

            # 5. Mid-backup failure preserves existing file even w/ overwrite
            with mock.patch(
                'peb.zipfile.ZipFile',
                side_effect=OSError('simulated zip error')
            ):
                fail_res = self.peb.backup(
                    Args(output=str(custom_zip), overwrite=True)
                )
            self.assertIn('Backup failed', fail_res['message'])
            self.assertEqual(custom_zip.read_bytes(), b'original-zip-bytes')
            self.assertEqual(list(work_dir.glob('.projeb_*.tmp')), [])

            # 6. Successful overwrite via conn.backup() & restore round-trip
            ok_res = self.peb.backup(
                Args(output=str(custom_zip), overwrite=True)
            )
            self.assertEqual(
                ok_res['message'], f"Backup created at {custom_zip}"
            )
            self.assertTrue(zipfile.is_zipfile(str(custom_zip)))
            self.assertEqual(list(work_dir.glob('.projeb_*.tmp')), [])

            # 7. Restore round-trip from the overwritten backup
            self.peb.db.close()
            self.db_file.unlink()
            shutil.rmtree(str(self.dirs['attachments']))
            self.peb = ProjEB(api_mode=True)
            rst = self.peb.restore(Args(backup_file=str(custom_zip)))
            self.assertEqual(rst['message'], 'Restore completed successfully')
            self.assertEqual(len(self.peb.db.get_notebooks()), 1)

            # 8. Missing DB file fails without creating empty output zip
            missing_zip = work_dir / 'should_not_exist.zip'
            self.peb.db.close()
            self.db_file.unlink()
            no_db = self.peb.backup(Args(output=str(missing_zip)))
            self.assertIn('Database file not found', no_db['message'])
            self.assertFalse(missing_zip.exists())
        finally:
            self.peb.config['backup']['dir'] = orig_bak_dir
            if ro_target.exists():
                try:
                    os.chmod(str(ro_target), 0o666)
                except OSError:
                    pass
            shutil.rmtree(work_dir, ignore_errors=True)

    def _write_ini(self, path, skip=None, db_file='a.db'):
        """Write a 4-section INI, optionally omitting one option."""
        lines = []
        for section, option, value in (
            ('database', 'file', db_file),
            ('attachments', 'dir', 'att'),
            ('backup', 'dir', 'bak'),
            ('export', 'dir', 'exp'),
        ):
            lines.append(f'[{section}]')
            if (section, option) != skip:
                lines.append(f'{option} = {value}')
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def test_step8_config_missing_options_and_percent_values(self):
        """Each required option is enforced; '%' in values loads."""
        orig_cfg = os.environ.get('PROJEB_CONFIG')
        with tempfile.TemporaryDirectory(prefix='projeb_s8_opt_') as tmp:
            tmp_path = Path(tmp)
            try:
                for skip in (
                    ('database', 'file'),
                    ('attachments', 'dir'),
                    ('backup', 'dir'),
                    ('export', 'dir'),
                ):
                    ini = tmp_path / f'missing_{skip[0]}.ini'
                    self._write_ini(ini, skip=skip)
                    os.environ['PROJEB_CONFIG'] = str(ini)
                    with self.assertRaises(RuntimeError) as ctx:
                        ProjEB(api_mode=True)
                    self.assertIn(skip[1], str(ctx.exception))

                pct_ini = tmp_path / 'pct.ini'
                self._write_ini(pct_ini, db_file='bin%x.db')
                os.environ['PROJEB_CONFIG'] = str(pct_ini)
                local_peb = ProjEB(api_mode=True)
                try:
                    self.assertEqual(
                        Path(local_peb.config['database']['file']),
                        tmp_path / 'bin%x.db'
                    )
                finally:
                    local_peb.db.close()
            finally:
                if orig_cfg is not None:
                    os.environ['PROJEB_CONFIG'] = orig_cfg
                else:
                    os.environ.pop('PROJEB_CONFIG', None)

    def test_step8_default_backup_collision_is_refused(self):
        """Same-second default backups never silently replace a file."""
        self.peb.create_notebook(Args(name='CollideNB', description='d'))
        with mock.patch('peb.datetime') as fake_dt:
            fake_dt.now.return_value.strftime.return_value = '20260101_000000'
            first = self.peb.backup(Args())
            target = self.dirs['backups'] / 'backup_20260101_000000.zip'
            self.assertEqual(
                first['message'], f"Backup created at {target}"
            )
            first_bytes = target.read_bytes()
            self.peb.create_notebook(Args(name='CollideNB2', description='d'))
            second = self.peb.backup(Args())
        self.assertIn('Backup failed', second['message'])
        self.assertIn('already exists', second['message'])
        self.assertEqual(target.read_bytes(), first_bytes)
        self.assertEqual(
            list(self.dirs['backups'].glob('.projeb_*.tmp')), []
        )

    def test_step8_snapshot_uses_online_backup_and_own_connection(self):
        """conn.backup() is used; a closed handle gets its own connection."""
        self.peb.create_notebook(Args(name='SnapNB', description='d'))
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
            path.unlink()

    def test_step8_snapshot_failure_leaves_no_temp_files(self):
        """A sqlite3.Error mid-snapshot preserves target; no temp files."""
        work_dir = self.base_dir / 'step8_snap_fail'
        work_dir.mkdir(exist_ok=True)
        try:
            target = work_dir / 'keep.zip'
            target.write_bytes(b'keep')
            with mock.patch.object(
                self.peb, '_snapshot_database',
                side_effect=sqlite3.Error('snap boom')
            ):
                res = self.peb.backup(
                    Args(output=str(target), overwrite=True)
                )
            self.assertIn('snap boom', res['message'])
            self.assertEqual(target.read_bytes(), b'keep')
            self.assertEqual(list(work_dir.glob('.projeb_*.tmp')), [])
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_step8_backup_zip_member_order_is_sorted(self):
        """ZIP lists the DB first, then attachments sorted by path."""
        work_dir = self.base_dir / 'step8_order'
        work_dir.mkdir(exist_ok=True)
        try:
            self.peb.create_notebook(Args(name='OrderNB', description='d'))
            att_dir = self.dirs['attachments']
            for name in ('zz.txt', 'aa.txt', 'mm.txt'):
                (att_dir / name).write_text(name, encoding='utf-8')
            out = work_dir / 'order.zip'
            res = self.peb.backup(Args(output=str(out)))
            self.assertIn('Backup created at', res['message'])
            with zipfile.ZipFile(str(out)) as zf:
                names = zf.namelist()
            self.assertEqual(names[0], self.db_file.name)
            att_names = [n for n in names[1:] if '/' in n]
            self.assertEqual(att_names, sorted(att_names))
            self.assertEqual(len(att_names), len(names) - 1)
            for name in ('aa.txt', 'mm.txt', 'zz.txt'):
                self.assertIn(f'attachments/{name}', att_names)
            self.assertLess(
                att_names.index('attachments/aa.txt'),
                att_names.index('attachments/mm.txt')
            )
            self.assertLess(
                att_names.index('attachments/mm.txt'),
                att_names.index('attachments/zz.txt')
            )
        finally:
            for name in ('zz.txt', 'aa.txt', 'mm.txt'):
                (self.dirs['attachments'] / name).unlink()
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_step8_output_guard_symlink_and_case_aliases(self):
        """Aliases of the active DB / attachments dir are rejected."""
        work_dir = self.base_dir / 'step8_alias'
        work_dir.mkdir(exist_ok=True)
        try:
            if os.name == 'nt':
                db_alias = str(self.db_file).upper()
                att_alias = str(self.dirs['attachments']).upper() + '\\x.zip'
                res_db = self.peb.backup(Args(output=db_alias))
                self.assertIn('cannot overwrite', res_db['message'])
                res_att = self.peb.backup(Args(output=att_alias))
                self.assertIn('inside attachments', res_att['message'])
            link = work_dir / 'db_link.zip'
            try:
                os.symlink(str(self.db_file), str(link))
            except (OSError, NotImplementedError):
                link = None
            if link is not None:
                res = self.peb.backup(
                    Args(output=str(link), overwrite=True)
                )
                self.assertIn('cannot overwrite', res['message'])
            elif os.name != 'nt':
                self.fail('symlink creation unexpectedly unavailable')
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_step8_relative_output_resolves_against_cwd(self):
        """A relative --output is anchored at CWD, not the config dir."""
        work_dir = self.base_dir / 'step8_rel_out'
        work_dir.mkdir(exist_ok=True)
        orig_cwd = os.getcwd()
        try:
            os.chdir(str(work_dir))
            res = self.peb.backup(Args(output='rel_out.zip'))
            self.assertEqual(
                res['message'], 'Backup created at rel_out.zip'
            )
            self.assertTrue((work_dir / 'rel_out.zip').is_file())
            self.assertFalse((self.base_dir / 'rel_out.zip').exists())
        finally:
            os.chdir(orig_cwd)
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_step9_structured_api_data_payloads(self):
        """Structured data payloads for export/import/backup/restore/merge."""
        from peb import _emit_api_json

        with self.assertRaises(TypeError):
            _emit_api_json("not-a-dict")
        with self.assertRaises(TypeError):
            _emit_api_json({'message': 'missing data key'})

        nb = self.peb.create_notebook(Args(name='S9NB', description='d'))
        nb_id = nb['data']['id']
        self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='S9Entry',
            content='Body',
            tags='s9_a,s9_b'
        ))

        merged = self.peb.merge_tags(Args(tags='s9_a,s9_b', new_tag='s9_m'))
        self.assertEqual(merged['message'], 'Tags merged successfully')
        self.assertIsInstance(merged['data'], dict)
        self.assertEqual(merged['data']['name'], 's9_m')
        self.assertIsInstance(merged['data']['id'], int)

        out_json = self.base_dir / 's9_export.json'
        out_zip = self.base_dir / 's9_backup.zip'
        try:
            exp = self.peb.export_data(Args(output=str(out_json)))
            self.assertEqual(exp['data'], {'path': str(out_json)})
            exp_dup = self.peb.export_data(Args(output=str(out_json)))
            self.assertIsNone(exp_dup['data'])

            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                imp = self.peb.import_data(Args(file=str(out_json)))
            self.assertEqual(imp['data'], {
                'path': str(out_json),
                'skipped_entries': 1,
                'skipped_notes': 0,
                'skipped_attachments': 0,
            })
            self.assertIsNone(
                self.peb.import_data(Args(file='no_such_s9.json'))['data']
            )

            bak = self.peb.backup(Args(output=str(out_zip)))
            self.assertEqual(bak['data'], {'path': str(out_zip)})
            bak_dup = self.peb.backup(Args(output=str(out_zip)))
            self.assertIsNone(bak_dup['data'])

            rst = self.peb.restore(Args(backup_file=str(out_zip)))
            self.assertEqual(rst['data'], {
                'backup_file': str(out_zip),
                'database': str(self.config_path.parent / 'test.db'),
                'attachments': str(self.dirs['attachments'].absolute()),
            })
            self.assertIsNone(
                self.peb.restore(Args(backup_file='no_such_s9.zip'))['data']
            )
        finally:
            for p in (out_json, out_zip):
                if p.exists():
                    p.unlink()

    def test_step9_read_methods_propagate_sqlite_errors(self):
        """get_notebooks, get_tags, get_notes, get_attachments raise errors."""
        nb = self.peb.create_notebook(Args(name='ErrNB', description='d'))
        entry = self.peb.create_entry(Args(
            notebook_id=nb['data']['id'], title='ErrEntry', content='c'
        ))
        entry_id = entry['data']['id']

        with mock.patch.object(self.peb.db, 'connect', return_value=None):
            with self.assertRaises(sqlite3.Error):
                self.peb.db.get_notebooks()
            with self.assertRaises(sqlite3.Error):
                self.peb.db.get_tags()
            with self.assertRaises(sqlite3.Error):
                self.peb.db.get_notes(entry_id)
            with self.assertRaises(sqlite3.Error):
                self.peb.db.get_attachments(entry_id=entry_id)

        with mock.patch.object(
            self.peb.db, 'get_notebooks', side_effect=sqlite3.Error('nb_err')
        ):
            res = self.peb.list_notebooks(Args())
            self.assertIsNone(res['data'])
            self.assertIn('nb_err', res['message'])

        with mock.patch.object(
            self.peb.db, 'get_tags', side_effect=sqlite3.Error('tag_err')
        ):
            res = self.peb.list_tags(Args())
            self.assertIsNone(res['data'])
            self.assertIn('tag_err', res['message'])

        with mock.patch.object(
            self.peb.db, 'get_notes', side_effect=sqlite3.Error('note_err')
        ):
            res = self.peb.list_notes(Args(entry_id=entry_id))
            self.assertIsNone(res['data'])
            self.assertIn('note_err', res['message'])

    def test_step9_database_errors_route_only_to_stderr(self):
        """Database error diagnostics never write to stdout."""
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), \
                contextlib.redirect_stderr(err_buf):
            self.peb.db.create_notebook('DupErrNB', 'd1')
            self.assertIsNone(self.peb.db.create_notebook('DupErrNB', 'd2'))
            t1 = self.peb.db.create_tag('err_t1')
            t2 = self.peb.db.create_tag('err_t2')
            self.assertIsNone(self.peb.db.merge_tags([t1, t2], 'err_t1'))

        self.assertEqual(out_buf.getvalue(), '')
        self.assertIn('Error creating notebook', err_buf.getvalue())
        self.assertIn('Error merging tags', err_buf.getvalue())

    def test_step10_fk_indexes_and_dead_code_removed(self):
        """FK secondary indexes exist, 0.4.0 bumped, dead code removed."""
        self.assertEqual(self.peb.version(Args())['data']['version'], '0.4.0')
        self.assertFalse(hasattr(Database, 'search_by_tag'))
        cur = self.peb.db.conn.cursor()
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        )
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

        # Idempotent on an existing database missing the indexes
        for idx_name in expected:
            cur.execute(f"DROP INDEX {idx_name}")
        self.peb.db.conn.commit()
        self.assertTrue(self.peb.db.create_database())
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        )
        recreated = {row[0] for row in cur.fetchall()}
        self.assertTrue(expected.issubset(recreated))

    def test_step10_blank_name_title_parity_and_trimming(self):
        """Blank notebook names and entry titles are rejected and trimmed."""
        for bad_name in ('', '   ', '\t\n', None):
            res = self.peb.create_notebook(
                Args(name=bad_name, description='d')
            )
            self.assertIsNone(res['data'])
            self.assertIn('cannot be empty', res['message'])
            self.assertIsNone(self.peb.db.create_notebook(bad_name, 'd'))

        nb_res = self.peb.create_notebook(
            Args(name='  TrimNB  ', description='d')
        )
        self.assertIsNotNone(nb_res['data'])
        nb_id = nb_res['data']['id']
        self.assertEqual(self.peb.db.get_notebook_by_id(nb_id)[1], 'TrimNB')
        self.assertIsNone(self.peb.db.create_notebook('TrimNB', 'dup'))

        for bad_title in ('', '   ', '\n', None):
            res = self.peb.create_entry(
                Args(notebook_id=nb_id, title=bad_title, content='c')
            )
            self.assertIsNone(res['data'])
            self.assertIn('cannot be empty', res['message'])
            self.assertIsNone(self.peb.db.create_entry(nb_id, bad_title, 'c'))

        e_res = self.peb.create_entry(
            Args(notebook_id=nb_id, title='  TrimTitle  ', content='c')
        )
        self.assertIsNotNone(e_res['data'])
        self.assertEqual(
            self.peb.db.get_entry_by_id(e_res['data']['id'])[2],
            'TrimTitle',
        )

        # Export->import whitespace normalization and deduplication parity
        summary = self.peb.db.import_records({
            'notebooks': [
                [1, '  TrimNB  ', 'dup_nb', '2026-01-01 00:00:00', 'active'],
                [2, '  ImpTrimNB  ', 'new_nb', '2026-01-01 00:00:00', 'active']
            ],
            'entries': [
                [1, 1, '  TrimTitle  ', 'dup_e', '2026-01-01 00:01:00'],
                [2, 2, '  ImpEntry  ', 'new_e', '2026-01-01 00:02:00'],
            ],
        })
        self.assertEqual(summary['skipped_entries'], 1)
        imp_nb = self.peb.db.get_notebook_by_name('ImpTrimNB')
        self.assertIsNotNone(imp_nb)
        self.assertEqual(imp_nb[1], 'ImpTrimNB')
        imp_e = self.peb.db.get_entry_by_title(imp_nb[0], 'ImpEntry')
        self.assertIsNotNone(imp_e)
        self.assertEqual(imp_e[2], 'ImpEntry')

    def test_step10_like_wildcard_escaping(self):
        """Literal %, _, and \\ in search queries do not act as wildcards."""
        nb = self.peb.create_notebook(Args(name='WildNB', description='d'))
        nb_id = nb['data']['id']
        self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='Alpha_1 50%',
            content='50% yield',
            tags='wtag',
        ))
        self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='Alphax1 500',
            content='500 yield',
            tags='wtag',
        ))
        self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='Gamma',
            content='foo_bar item',
            tags='wtag',
        ))
        self.peb.create_entry(Args(
            notebook_id=nb_id,
            title='Delta',
            content='fooxbar item',
            tags='wtag',
        ))
        e_bs = self.peb.create_entry(
            Args(notebook_id=nb_id, title='Epsilon', content='plain')
        )
        self.peb.create_note(Args(
            entry_id=e_bs['data']['id'],
            content='path a\\b here',
            tags='wtag',
        ))

        pct = self.peb.search(Args(query='50%'))
        self.assertEqual([r['Title'] for r in pct['data']], ['Alpha_1 50%'])
        pct_tag = self.peb.search(Args(query='Alpha_1', tag='wtag'))
        self.assertEqual(
            [r['Title'] for r in pct_tag['data']], ['Alpha_1 50%']
        )

        und = self.peb.search(Args(query='foo_bar', tag='wtag'))
        self.assertEqual([r['Title'] for r in und['data']], ['Gamma'])

        bsl = self.peb.search(Args(query='a\\b', tag='wtag'))
        self.assertEqual(len(bsl['data']), 1)
        self.assertEqual(bsl['data'][0]['Type'], 'note')

        with self.assertRaises(ValueError):
            self.peb.db.search(None)

    def test_step10_repeatable_attachment_and_counts(self):
        """Repeatable --attachment supports commas and counts surface."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            comma_file = tmp_path / 'sample,v1.txt'
            comma_file.write_bytes(b'comma-bytes')
            csv_file = tmp_path / 'other.txt'
            csv_file.write_bytes(b'csv-bytes')
            note_file = tmp_path / 'note,log.txt'
            note_file.write_bytes(b'note-bytes')

            nb = self.peb.create_notebook(Args(name='AttNB', description='d'))
            nb_id = nb['data']['id']

            bad_att = self.peb.create_entry(Args(
                notebook_id=nb_id,
                title='BadAtt',
                content='c',
                attachment=['   '],
            ))
            self.assertIsNone(bad_att['data'])
            self.assertIn('cannot be empty', bad_att['message'])

            e1 = self.peb.create_entry(Args(
                notebook_id=nb_id,
                title='E_WithAtts',
                content='c',
                attachments=str(csv_file),
                attachment=[str(comma_file)],
            ))
            self.assertIsNotNone(e1['data'])
            e1_id = e1['data']['id']
            e2 = self.peb.create_entry(Args(
                notebook_id=nb_id, title='E_NoAtt', content='c'
            ))
            e2_id = e2['data']['id']

            n1 = self.peb.create_note(Args(
                entry_id=e1_id,
                content='with note att',
                attachment=[str(note_file)],
            ))
            self.assertIsNotNone(n1['data'])
            n2 = self.peb.create_note(Args(
                entry_id=e1_id, content='no note att'
            ))

            entries = self.peb.list_entries(Args(notebook_id=nb_id))['data']
            by_eid = {row['ID']: row for row in entries}
            self.assertEqual(by_eid[e1_id]['Attachments'], 2)
            self.assertEqual(by_eid[e2_id]['Attachments'], 0)

            notes = self.peb.list_notes(Args(entry_id=e1_id))['data']
            by_nid = {row['ID']: row for row in notes}
            self.assertEqual(by_nid[n1['data']['id']]['Attachments'], 1)
            self.assertEqual(by_nid[n2['data']['id']]['Attachments'], 0)

    def test_step10_list_export_and_open_attachments(self):
        """list_attachments, export_attachment, and open_attachment work."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            src = tmp_path / 'report,2026.bin'
            payload = b'\x00\x01ProjEB-Step10\xff'
            src.write_bytes(payload)

            nb = self.peb.create_notebook(
                Args(name='RetNB', description='d')
            )
            nb_id = nb['data']['id']
            e = self.peb.create_entry(Args(
                notebook_id=nb_id,
                title='RetEntry',
                content='body',
                attachment=[str(src)],
            ))
            entry_id = e['data']['id']
            n = self.peb.create_note(Args(
                entry_id=entry_id,
                content='note',
                attachment=[str(src)],
            ))
            note_id = n['data']['id']

            # List by entry_id, notebook+entry, and note_id (metadata only)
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
                },
            )
            self.assertEqual(att_row['OriginalName'], 'report,2026.bin')

            by_name = self.peb.list_attachments(
                Args(notebook='RetNB', entry='RetEntry')
            )
            self.assertEqual(len(by_name['data']), 1)

            by_nid = self.peb.list_attachments(Args(note_id=note_id))
            self.assertEqual(len(by_nid['data']), 1)

            # Ambiguous / missing target errors
            for bad in (
                Args(),
                Args(entry_id=entry_id, note_id=note_id),
                Args(note_id=99999),
            ):
                res = self.peb.list_attachments(bad)
                self.assertIsNone(res['data'])
                self.assertIn('Failed to list attachments', res['message'])

            # DAL target & ID guards + >1000-ID chunking in counts
            with self.assertRaises(ValueError):
                self.peb.db.get_attachments()
            with self.assertRaises(ValueError):
                self.peb.db.get_attachments(entry_id=1, note_id=1)
            with self.assertRaises(ValueError):
                self.peb.db.get_attachment_counts()
            self.assertIsNone(self.peb.db.get_attachment_by_id(True))
            self.assertIsNone(self.peb.db.get_attachment_by_id('1'))
            chunk_ids = [entry_id] + list(range(10000, 11250))
            chunk_counts = self.peb.db.get_attachment_counts(
                entry_ids=chunk_ids
            )
            self.assertEqual(chunk_counts, {entry_id: 1})

            # Export default destination, overwrite refusal, and --overwrite
            att_id = att_row['ID']
            stored = (
                Path(self.peb.config['attachments']['dir'])
                / att_row['StoredName']
            )
            exp_def = self.peb.export_attachment(Args(id=att_id))
            self.assertIsNotNone(exp_def['data'])
            def_path = Path(exp_def['data']['output_path'])
            self.assertEqual(def_path.read_bytes(), payload)
            self.assertEqual(stored.read_bytes(), payload)

            exp_refuse = self.peb.export_attachment(Args(id=att_id))
            self.assertIsNone(exp_refuse['data'])
            self.assertIn('--overwrite', exp_refuse['message'])

            def_path.write_bytes(b'corrupted')
            exp_over = self.peb.export_attachment(
                Args(id=att_id, overwrite=True)
            )
            self.assertIsNotNone(exp_over['data'])
            self.assertEqual(def_path.read_bytes(), payload)
            self.assertEqual(stored.read_bytes(), payload)

            # Export to custom file path and existing directory target
            custom_out = tmp_path / 'sub' / 'copied.bin'
            exp_custom = self.peb.export_attachment(
                Args(id=att_id, output=str(custom_out))
            )
            self.assertIsNotNone(exp_custom['data'])
            self.assertEqual(custom_out.read_bytes(), payload)

            out_dir = tmp_path / 'dir_target'
            out_dir.mkdir()
            exp_dir = self.peb.export_attachment(
                Args(id=att_id, output=str(out_dir))
            )
            self.assertIsNotNone(exp_dir['data'])
            self.assertEqual(
                (out_dir / 'report,2026.bin').read_bytes(), payload
            )

            # Destination safety guards (blank, NUL, drive, dir, DB, att)
            colliding_dir = out_dir / 'dir_collision'
            (colliding_dir / 'report,2026.bin').mkdir(parents=True)
            bad_outputs = [
                ('   ', 'cannot be empty'),
                ('bad\x00path.bin', 'NUL byte'),
                (str(colliding_dir), 'is a directory'),
                (self.peb.config['database']['file'], 'active database'),
                (str(stored), 'attachments directory'),
                (
                    str(
                        Path(self.peb.config['attachments']['dir']) / 'x.bin'
                    ),
                    'attachments directory',
                ),
            ]
            if os.name == 'nt':
                bad_outputs.append(('C:rel_out.bin', 'Drive-relative'))
            for bad_out, expected_msg in bad_outputs:
                bad_res = self.peb.export_attachment(
                    Args(id=att_id, output=bad_out, overwrite=True)
                )
                self.assertIsNone(bad_res['data'])
                self.assertIn(expected_msg, bad_res['message'])

            # Invalid ID types (bool, str) rejected
            for bad_id in (True, '1', None):
                self.assertIsNone(
                    self.peb.export_attachment(Args(id=bad_id))['data']
                )
                self.assertIsNone(
                    self.peb.open_attachment(Args(id=bad_id))['data']
                )

            # open_attachment mocks _launch_file cleanly
            with mock.patch.object(self.peb, '_launch_file') as launcher:
                opened = self.peb.open_attachment(Args(id=att_id))
                self.assertIsNotNone(opened['data'])
                self.assertEqual(opened['data']['id'], att_id)
                launcher.assert_called_once()

            with mock.patch.object(
                self.peb, '_launch_file', side_effect=OSError('no viewer')
            ):
                open_err = self.peb.open_attachment(Args(id=att_id))
                self.assertIsNone(open_err['data'])
                self.assertIn('no viewer', open_err['message'])

            # Missing ID & missing physical file
            self.assertIsNone(
                self.peb.export_attachment(Args(id=99999))['data']
            )
            self.assertIsNone(
                self.peb.open_attachment(Args(id=99999))['data']
            )

            stored.unlink()
            listed_missing = self.peb.list_attachments(Args(entry_id=entry_id))
            self.assertEqual(len(listed_missing['data']), 1)
            self.assertIsNone(
                self.peb.export_attachment(Args(id=att_id, overwrite=True))[
                    'data'
                ]
            )
            self.assertIsNone(
                self.peb.open_attachment(Args(id=att_id))['data']
            )

    def test_step10_traversal_launch_and_sqlite_error_guards(self):
        """Traversal defenses, _launch_file platforms, and DB errors."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            src = tmp_path / 'ok.txt'
            src.write_bytes(b'safe-bytes')
            nb = self.peb.create_notebook(Args(name='GuardNB', description=''))
            e = self.peb.create_entry(Args(
                notebook_id=nb['data']['id'],
                title='GuardEntry',
                content='c',
                attachment=[str(src)],
            ))
            entry_id = e['data']['id']
            n = self.peb.create_note(
                Args(entry_id=entry_id, content='guard-note')
            )
            note_id = n['data']['id']
            att = self.peb.list_attachments(Args(entry_id=entry_id))['data'][0]
            att_id = att['ID']
            orig_stored = att['StoredName']

            # 1. Tampered original_name falls back safely inside target dir
            cur = self.peb.db.conn.cursor()
            for unsafe_orig in ('../escape.txt', '..', '.', 'bad\x00.txt'):
                cur.execute(
                    "UPDATE attachments SET original_name = ? WHERE id = ?",
                    (unsafe_orig, att_id),
                )
                self.peb.db.conn.commit()
                out_sub = tmp_path / f"safe_{abs(hash(unsafe_orig))}"
                out_sub.mkdir(exist_ok=True)
                exp = self.peb.export_attachment(
                    Args(id=att_id, output=str(out_sub), overwrite=True)
                )
                self.assertIsNotNone(exp['data'])
                written = Path(exp['data']['output_path']).resolve()
                self.assertEqual(written.parent, out_sub.resolve())

            # 2. Tampered stored_name traversal is blocked deterministically
            bad_stored = ['../outside.txt', str(src.resolve()), 'a\x00b.txt']
            if os.name == 'nt':
                bad_stored.append('C:drive_rel.txt')
            for evil_stored in bad_stored:
                cur.execute(
                    "UPDATE attachments SET stored_name = ? WHERE id = ?",
                    (evil_stored, att_id),
                )
                self.peb.db.conn.commit()
                exp_bad = self.peb.export_attachment(Args(id=att_id))
                self.assertIsNone(exp_bad['data'])
                self.assertIn('Unsafe stored attachment', exp_bad['message'])
                open_bad = self.peb.open_attachment(Args(id=att_id))
                self.assertIsNone(open_bad['data'])
                self.assertIn('Unsafe stored attachment', open_bad['message'])

            cur.execute(
                "UPDATE attachments SET stored_name = ? WHERE id = ?",
                (orig_stored, att_id),
            )
            self.peb.db.conn.commit()

            # 3. _launch_file platform dispatch & non-zero opener failure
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

            # 4. sqlite3.Error propagation across getters and Step 10 methods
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

                for controller_call in (
                    lambda: self.peb.list_attachments(Args(entry_id=entry_id)),
                    lambda: self.peb.list_attachments(Args(note_id=note_id)),
                    lambda: self.peb.export_attachment(Args(id=att_id)),
                    lambda: self.peb.open_attachment(Args(id=att_id)),
                    lambda: self.peb.list_entries(Args()),
                    lambda: self.peb.list_notes(Args(entry_id=entry_id)),
                ):
                    res = controller_call()
                    self.assertIsNone(res['data'])
                    self.assertNotIn('not found', res['message'])

def make_readonly(path):
    """Make a directory read-only in a cross-platform way"""
    if os.name == 'nt':  # Windows
        os.system(f'attrib +R "{path}"')
    else:
        os.chmod(path, 0o444)

def make_writable(path):
    """Make a directory writable in a cross-platform way"""
    if os.name == 'nt':  # Windows
        os.system(f'attrib -R "{path}"')
    else:
        os.chmod(path, 0o777)

if __name__ == '__main__':
    unittest.main()