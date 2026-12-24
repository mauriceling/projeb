import argparse
import sys
import os
import sqlite3
import configparser
from pathlib import Path
from database import Database
from datetime import datetime
from tabulate import tabulate
import json
import shutil
import tempfile
import zipfile

class ProjEB:
    def __init__(self, api_mode=False):
        self.api_mode = api_mode
        self.db = None
        self.config = self._load_config()
        try:
            self.db = Database(
                self.config['database']['file'],
                attachments_dir=self.config['attachments']['dir']
            )
            # Verify database connection works
            if not self.db.connect():
                raise RuntimeError("Database connection failed")
            self._ensure_directories()
        except (sqlite3.Error, OSError, RuntimeError) as e:
            if self.db is not None:
                self.db.close()
            raise RuntimeError(f"Database initialization failed: {str(e)}")

    def _load_config(self):
        """Load configuration from ini file"""
        config = configparser.ConfigParser()
        config_file = os.environ.get('PROJEB_CONFIG', 'configuration.ini')
        
        if not config.read(config_file):
            raise RuntimeError(f"Could not read configuration file: {config_file}")
            
        # Validate required sections and options
        required_sections = ['database', 'attachments', 'backup', 'export']
        for section in required_sections:
            if section not in config:
                raise RuntimeError(f"Missing required section '{section}' in config file")
                
        if 'file' not in config['database']:
            raise RuntimeError("Missing required 'file' option in [database] section")
            
        return config

    def _ensure_directories(self):
        """Ensure required directories exist"""
        dirs = [
            self.config['attachments']['dir'],
            self.config['backup']['dir'],
            self.config['export']['dir']
        ]
        for dir_path in dirs:
            Path(dir_path).mkdir(parents=True, exist_ok=True)

    def _output(self, message, data=None):
        """Handle output based on mode"""
        if self.api_mode:
            return {"message": message, "data": data}
        else:
            if data:
                if isinstance(data, list):
                    print(tabulate(data, headers='keys', tablefmt='grid'))
                else:
                    print(data)
            print(message)

    def create_notebook(self, args):
        """Create a new notebook"""
        notebook_id = self.db.create_notebook(args.name, args.description)
        data = {'id': notebook_id} if notebook_id else None
        return self._output(
            "Notebook created successfully" if notebook_id else "Failed to create notebook",
            data
        )

    def list_notebooks(self, args):
        """List all notebooks"""
        notebooks = self.db.get_notebooks()
        formatted_notebooks = []
        for nb in notebooks:
            formatted_notebooks.append({
                'ID': nb[0],
                'Name': nb[1],
                'Description': nb[2],
                'Created': nb[3],
                'Status': nb[4]
            })
        return self._output("Notebooks:", formatted_notebooks)

    def _resolve_tag_id(self, tag_identifier):
        """Resolve a tag ID or tag name to an existing integer tag ID."""
        if tag_identifier is None or isinstance(tag_identifier, bool):
            return None
        if isinstance(tag_identifier, int):
            tag = self.db.get_tag_by_id(tag_identifier)
            return tag[0] if tag else None
        token = str(tag_identifier).strip()
        if not token:
            return None
        try:
            numeric_id = int(token)
        except ValueError:
            numeric_id = None
        tag = self.db.get_tag_by_name(token)
        by_name_id = tag[0] if tag else None
        if numeric_id is not None:
            tag = self.db.get_tag_by_id(numeric_id)
            if tag:
                # Numeric tokens keep meaning "ID" (backward compatible).
                if by_name_id is not None and by_name_id != tag[0]:
                    sys.stderr.write(
                        f"Warning: '{token}' matches tag ID {tag[0]} and a "
                        f"different tag named '{token}' (ID {by_name_id}); "
                        "using the ID.\n"
                    )
                return tag[0]
        return by_name_id

    def _link_tags(self, tags_csv, owner_id, add_link):
        """Create/link comma-separated tags; return names that failed."""
        failed = []
        for raw_tag in tags_csv.split(','):
            tag_name = raw_tag.strip()
            if not tag_name:
                continue
            tag_id = self.db.create_tag(tag_name)
            if not tag_id or not add_link(owner_id, tag_id):
                failed.append(tag_name)
        return failed

    def _parse_attachments(self, attachments_csv):
        """Parse comma-separated attachment paths, stripping whitespace."""
        if not attachments_csv:
            return None
        paths = [p.strip() for p in str(attachments_csv).split(',') if p.strip()]
        return paths if paths else None

    def _find_missing_attachment(self, attachments):
        """Return the first attachment path that is not an existing file."""
        for attachment in attachments:
            if not Path(attachment).is_file():
                return attachment
        return None

    def create_entry(self, args):
        """Create a new entry in a notebook"""
        notebook_id = None
        
        # Handle both notebook name and notebook_id
        if hasattr(args, 'notebook') and args.notebook:
            notebook = self.db.get_notebook_by_name(args.notebook)
            if notebook:
                notebook_id = notebook[0]  # Get ID from notebook tuple
        elif hasattr(args, 'notebook_id') and args.notebook_id:
            # Verify notebook_id exists
            notebooks = self.db.get_notebooks()
            if not any(nb[0] == args.notebook_id for nb in notebooks):
                return self._output(f"Failed to create entry: Notebook ID {args.notebook_id} not found", None)
            notebook_id = args.notebook_id
        
        if not notebook_id:
            return self._output(f"Failed to create entry: Notebook not found", None)
        
        attachments = self._parse_attachments(args.attachments)
        
        # Verify attachments exist before writing to the database
        if attachments:
            missing = self._find_missing_attachment(attachments)
            if missing is not None:
                return self._output(
                    f"Failed to create entry: Attachment not found: {missing}",
                    None
                )
        
        # Create entry
        entry_id = self.db.create_entry(
            notebook_id,
            args.title,
            args.content,
            attachments
        )
        
        failed_tags = []
        if entry_id and args.tags:
            failed_tags = self._link_tags(
                args.tags, entry_id, self.db.add_tag_to_entry)
        
        data = {'id': entry_id} if entry_id else None
        if entry_id and failed_tags:
            # Entry is kept (append-only); report the tags that were not linked
            return self._output(
                "Entry created, but failed to link tag(s): "
                + ', '.join(failed_tags),
                data
            )
        return self._output(
            "Entry created successfully" if entry_id else "Failed to create entry",
            data
        )

    def merge_tags(self, args):
        """Merge multiple tags (specified by IDs or names) into one"""
        if not args.tags:
            return self._output("Failed to merge tags: No tags specified", None)
        if not args.new_tag or not str(args.new_tag).strip():
            return self._output("Failed to merge tags: New tag name cannot be empty", None)

        tokens = [t.strip() for t in str(args.tags).split(',') if t.strip()]
        if not tokens:
            return self._output("Failed to merge tags: No tags specified", None)

        tag_ids = []
        missing = []
        for token in tokens:
            resolved_id = self._resolve_tag_id(token)
            if resolved_id is None:
                missing.append(token)
            elif resolved_id not in tag_ids:
                tag_ids.append(resolved_id)

        if missing:
            return self._output(
                f"Failed to merge tags: Invalid tag IDs - not found: {', '.join(missing)}"
            )

        new_name = str(args.new_tag).strip()
        if self.db.get_tag_by_name(new_name):
            return self._output(
                f"Failed to merge tags: Tag '{new_name}' already exists"
            )

        # Keep the original return contract: no 'data' payload on merge
        result = self.db.merge_tags(tag_ids, new_name)
        return self._output(
            "Tags merged successfully" if result else "Failed to merge tags"
        )

    def create_note(self, args):
        """Create a new note for an entry"""
        if not self.db.get_entry_by_id(args.entry_id):
            return self._output(
                f"Failed to create note: Entry ID {args.entry_id} not found",
                None
            )
        attachments = self._parse_attachments(args.attachments)
        if attachments:
            missing = self._find_missing_attachment(attachments)
            if missing is not None:
                return self._output(
                    f"Failed to create note: Attachment not found: {missing}",
                    None
                )
        note_id = self.db.create_note(args.entry_id, args.content, attachments)
        
        failed_tags = []
        if note_id and args.tags:
            failed_tags = self._link_tags(
                args.tags, note_id, self.db.add_tag_to_note)
        
        data = {'id': note_id} if note_id else None
        if note_id and failed_tags:
            return self._output(
                "Note created, but failed to link tag(s): "
                + ', '.join(failed_tags),
                data
            )
        return self._output(
            "Note created successfully" if note_id else "Failed to create note",
            data
        )

    def list_notes(self, args):
        """List notes for an entry"""
        notes = self.db.get_notes(args.entry_id)
        formatted_notes = []
        for note in notes:
            formatted_notes.append({
                'ID': note[0],
                'Content': note[1],
                'Created': note[2]
            })
        return self._output("Notes:", formatted_notes)

    def search(self, args):
        """Search entries and notes"""
        tag_id = None
        if args.tag is not None and str(args.tag).strip() != '':
            tag_id = self._resolve_tag_id(args.tag)
            if tag_id is None:
                return self._output(f"Search results (tag not found: {args.tag}):", [])
        results = self.db.search(args.query, tag_id)
        formatted_results = []
        for result in results:
            formatted_results.append({
                'ID': result[0],
                'NotebookID': result[1],
                'Title': result[2],
                'Content': result[3],
                'Created': result[4]
            })
        return self._output("Search results:", formatted_results)

    def export_data(self, args):
        """Export data to JSON format"""
        tmp_path = None
        try:
            output_arg = getattr(args, 'output', None)
            if output_arg is not None:
                if (
                    not isinstance(output_arg, (str, Path))
                    or not str(output_arg).strip()
                ):
                    return self._output(
                        "Export failed: Output file path cannot be empty"
                    )
                export_path = Path(str(output_arg).strip())
                if export_path.exists() and export_path.is_dir():
                    return self._output(
                        f"Export failed: Output path '{export_path}' "
                        "is a directory"
                    )
                db_path = Path(self.config['database']['file']).resolve()
                if export_path.resolve() == db_path:
                    return self._output(
                        f"Export failed: Output path '{export_path}' "
                        "cannot overwrite active database"
                    )
                target_dir = (
                    export_path.parent if str(export_path.parent) else Path('.')
                )
            else:
                target_dir = Path(self.config['export']['dir'])
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                export_path = target_dir / f"export_{timestamp}.json"

            if not target_dir.is_dir():
                return self._output(
                    f"Export failed: Directory {target_dir} is not writable"
                )

            if export_path.exists() and not os.access(
                str(export_path), os.W_OK
            ):
                return self._output(
                    f"Export failed: File {export_path} is not writable"
                )

            export_data = self.db.get_export_data()
            serialized = json.dumps(
                export_data, indent=2, sort_keys=True, default=str
            )

            try:
                with tempfile.NamedTemporaryFile(
                    mode='w',
                    encoding='utf-8',
                    dir=str(target_dir),
                    prefix='.projeb_export_',
                    suffix='.tmp',
                    delete=False
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(serialized)
            except (PermissionError, OSError):
                return self._output(
                    f"Export failed: Directory {target_dir} is not writable"
                )

            os.replace(str(tmp_path), str(export_path))
            tmp_path = None
            return self._output(f"Data exported to {export_path}")
        except (sqlite3.Error, PermissionError, OSError, ValueError) as e:
            return self._output(f"Export failed: {str(e)}")
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def import_data(self, args):
        """Import data from JSON file"""
        raw_file = getattr(args, 'file', None)
        if (
            raw_file is None
            or not isinstance(raw_file, (str, Path))
            or not str(raw_file).strip()
        ):
            return self._output(
                "Import failed: Import file path cannot be empty"
            )
        try:
            import_path = Path(str(raw_file).strip())
            if not import_path.exists():
                return self._output(
                    f"Import failed: File not found: {import_path}"
                )
            if import_path.is_dir():
                return self._output(
                    f"Import failed: Path '{import_path}' is a directory"
                )
            with open(import_path, 'r', encoding='utf-8') as f:
                import_data = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return self._output(f"Import failed: Invalid JSON file: {e}")
        except (ValueError, OSError) as e:
            return self._output(f"Import failed: {e}")

        try:
            summary = self.db.import_records(import_data)
            skipped_parts = []
            if summary['skipped_entries']:
                skipped_parts.append(
                    f"{summary['skipped_entries']} entry(ies)"
                )
            if summary['skipped_notes']:
                skipped_parts.append(f"{summary['skipped_notes']} note(s)")
            if summary['skipped_attachments']:
                skipped_parts.append(
                    f"{summary['skipped_attachments']} attachment(s)"
                )
            if skipped_parts:
                sys.stderr.write(
                    "Warning: Skipped duplicate "
                    + ", ".join(skipped_parts)
                    + " already present in destination.\n"
                )
            return self._output("Data imported successfully")
        except (ValueError, OSError, sqlite3.Error) as e:
            return self._output(f"Import failed: {e}")

    def backup(self, args):
        """Create a backup of the entire ELN"""
        try:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            # Get absolute path of backup directory
            backup_dir = Path(self.config['backup']['dir']).resolve()
            
            # If backup directory is relative, make it relative to config file location
            if not backup_dir.is_absolute():
                config_dir = Path(os.environ.get('PROJEB_CONFIG', 'configuration.ini')).parent
                backup_dir = (config_dir / self.config['backup']['dir']).resolve()
                
            # Create backup directory if it doesn't exist
            backup_dir.mkdir(parents=True, exist_ok=True)
            
            backup_path = backup_dir / f"backup_{timestamp}.zip"
            
            # Test if directory is writable
            test_file = backup_dir / '.write_test'
            try:
                test_file.touch()
                test_file.unlink()
            except (PermissionError, OSError):
                return self._output(f"Backup failed: Directory {backup_dir} is not writable")
                
            with zipfile.ZipFile(backup_path, 'w') as backup_zip:
                # Backup database using absolute paths
                db_path = Path(self.config['database']['file']).resolve()
                if not db_path.exists():
                    return self._output(f"Backup failed: Database file not found at {db_path}")
                backup_zip.write(db_path, db_path.name)
                
                # Backup attachments using absolute paths
                attachments_dir = Path(self.config['attachments']['dir']).resolve()
                if attachments_dir.exists():
                    for file_path in attachments_dir.rglob('*'):
                        if file_path.is_file():
                            rel_path = file_path.relative_to(attachments_dir)
                            backup_zip.write(
                                file_path,
                                f"attachments/{rel_path.as_posix()}"
                            )
            
            return self._output(f"Backup created at {backup_path}")
        except (PermissionError, OSError) as e:
            return self._output(f"Backup failed: {str(e)}")

    def restore(self, args):
        """Restore ELN from backup"""
        db_path = Path(self.config['database']['file'])
        attachments_dir = Path(self.config['attachments']['dir'])
        db_backup_path = None
        db_closed = False
        try:
            backup_path = Path(args.backup_file)
            if not backup_path.exists():
                return self._output(f"Backup file not found: {backup_path}")
                
            with zipfile.ZipFile(backup_path, 'r') as backup_zip:
                db_name = db_path.name
                if db_name not in backup_zip.namelist():
                    return self._output(
                        "Restore failed: Database file "
                        f"'{db_name}' not found in backup"
                    )

                attachments_root = attachments_dir.resolve()
                attachment_targets = []
                for file_info in backup_zip.filelist:
                    if not file_info.filename.startswith('attachments/'):
                        continue
                    if file_info.filename.endswith('/'):
                        continue
                    rel = file_info.filename[len('attachments/'):]
                    rel_path = Path(rel)
                    if (
                        not rel
                        or rel_path.is_absolute()
                        or rel_path.drive
                        or '..' in rel_path.parts
                    ):
                        return self._output(
                            "Restore failed: Invalid attachment path in "
                            f"backup: {file_info.filename}"
                        )
                    target = (attachments_root / rel_path).resolve()
                    try:
                        target.relative_to(attachments_root)
                    except ValueError:
                        return self._output(
                            "Restore failed: Invalid attachment path in "
                            f"backup: {file_info.filename}"
                        )
                    attachment_targets.append((file_info, target))

                # Close current DB only after archive validation succeeds
                if self.db is not None:
                    self.db.close()
                    db_closed = True

                # Snapshot existing DB so a mid-restore failure can roll back
                if db_path.exists():
                    db_backup_path = db_path.with_name(
                        f"{db_path.name}.restore_bak"
                    )
                    shutil.copy2(str(db_path), str(db_backup_path))

                # Extract database
                backup_zip.extract(db_name, db_path.parent)

                # Extract attachments into configured attachments directory
                attachments_dir.mkdir(parents=True, exist_ok=True)
                for file_info, target in attachment_targets:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with backup_zip.open(file_info, 'r') as src:
                        with open(target, 'wb') as dst:
                            shutil.copyfileobj(src, dst)

                # Reconnect to database
                self.db = Database(
                    str(db_path),
                    attachments_dir=str(attachments_dir)
                )
                if not self.db.connect():
                    raise RuntimeError("Database connection failed")

            return self._output("Restore completed successfully")
        except Exception as e:
            if db_closed:
                if db_backup_path is not None and db_backup_path.exists():
                    try:
                        shutil.copy2(str(db_backup_path), str(db_path))
                    except OSError:
                        pass
                try:
                    self.db = Database(
                        str(db_path),
                        attachments_dir=str(attachments_dir)
                    )
                    self.db.connect()
                except Exception:
                    pass
            return self._output(f"Restore failed: {str(e)}")
        finally:
            if db_backup_path is not None and db_backup_path.exists():
                try:
                    db_backup_path.unlink()
                except OSError:
                    pass

    def list_tags(self, args):
        """List all tags"""
        tags = self.db.get_tags()
        formatted_tags = []
        for tag in tags:
            formatted_tags.append({
                'ID': tag[0],
                'Name': tag[1],
                'Description': tag[2]
            })
        return self._output("Tags:", formatted_tags)

def main():
    parser = argparse.ArgumentParser(description='ProjEB - Project Electronic Book')
    parser.add_argument('--api', action='store_true', help='Run in API mode')
    subparsers = parser.add_subparsers(dest='command', help='Commands')

    # Notebook commands
    notebook_create = subparsers.add_parser('create-notebook', help='Create a new notebook')
    notebook_create.add_argument('--name', required=True, help='Notebook name')
    notebook_create.add_argument('--description', help='Notebook description')

    subparsers.add_parser('list-notebooks', help='List all notebooks')

    # Entry commands
    entry_create = subparsers.add_parser('create-entry', help='Create a new entry')
    entry_create.add_argument('--notebook', help='Notebook name')  # Changed from notebook-id
    entry_create.add_argument('--notebook-id', type=int, help='Notebook ID')
    entry_create.add_argument('--title', required=True, help='Entry title')
    entry_create.add_argument('--content', help='Entry content')
    entry_create.add_argument('--attachments', help='Comma-separated list of attachment paths')
    entry_create.add_argument('--tags', help='Comma-separated list of tags')

    # Tag commands
    subparsers.add_parser('list-tags', help='List all tags')
    tag_merge = subparsers.add_parser('merge-tags', help='Merge multiple tags')
    tag_merge.add_argument('--tags', required=True, help='Comma-separated list of tag IDs or names to merge')
    tag_merge.add_argument('--new-tag', required=True, help='Name for the merged tag')

    # Note management
    note_create = subparsers.add_parser('create-note', help='Create a new note')
    note_create.add_argument('--entry-id', required=True, type=int, help='Entry ID')
    note_create.add_argument('--content', required=True, help='Note content')
    note_create.add_argument('--attachments', help='Comma-separated list of attachment paths')
    note_create.add_argument('--tags', help='Comma-separated list of tags')

    note_list = subparsers.add_parser('list-notes', help='List notes for an entry')
    note_list.add_argument('--entry-id', required=True, type=int, help='Entry ID')

    # Search
    search_parser = subparsers.add_parser('search', help='Search entries and notes')
    search_parser.add_argument('--query', required=True, help='Search query')
    search_parser.add_argument('--tag', help='Filter by tag name or ID')

    # Export/Import
    export_parser = subparsers.add_parser('export', help='Export data')
    export_parser.add_argument('--output', help='Output file path')
    import_parser = subparsers.add_parser('import', help='Import data')
    import_parser.add_argument('--file', required=True, help='Import file path')

    # Backup/Restore
    backup_parser = subparsers.add_parser('backup', help='Create backup')
    restore_parser = subparsers.add_parser('restore', help='Restore from backup')
    restore_parser.add_argument('--backup-file', required=True, help='Backup file path')

    # Parse arguments
    args = parser.parse_args()

    # Initialize ProjEB
    peb = ProjEB(api_mode=args.api)

    try:
        # Execute command
        if args.command == 'create-notebook':
            result = peb.create_notebook(args)
        elif args.command == 'list-notebooks':
            result = peb.list_notebooks(args)
        elif args.command == 'create-entry':
            result = peb.create_entry(args)
        elif args.command == 'list-tags':
            result = peb.list_tags(args)
        elif args.command == 'merge-tags':
            result = peb.merge_tags(args)
        elif args.command == 'create-note':
            result = peb.create_note(args)
        elif args.command == 'list-notes':
            result = peb.list_notes(args)
        elif args.command == 'search':
            result = peb.search(args)
        elif args.command == 'export':
            result = peb.export_data(args)
        elif args.command == 'import':
            result = peb.import_data(args)
        elif args.command == 'backup':
            result = peb.backup(args)
        elif args.command == 'restore':
            result = peb.restore(args)
        else:
            parser.print_help()
            sys.exit(1)

        # Return result if in API mode
        if args.api:
            sys.exit(0 if result.get('data') is not None else 1)
    finally:
        if peb.db is not None:
            peb.db.close()

if __name__ == '__main__':
    main()
