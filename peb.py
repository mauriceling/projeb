import argparse
import sys
import os
import sqlite3
import configparser
from pathlib import Path
from database import Database, _safe_unlink
from datetime import datetime
from tabulate import tabulate
import json
import shutil
import subprocess
import tempfile
import zipfile

PROJEB_VERSION = "0.6.0"


def _emit_api_json(payload):
    """Write a deterministic API response JSON object to stdout."""
    if (
        not isinstance(payload, dict)
        or 'message' not in payload
        or 'data' not in payload
    ):
        raise TypeError(
            "API payload must be a dict containing 'message' and 'data'"
        )
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


class _ProjEBArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that emits JSON and exits 1 on --api errors."""

    _active_api_mode = False

    @staticmethod
    def _has_top_level_api_flag(raw_args):
        for tok in raw_args:
            if tok == '--':
                return False
            if tok == '--api':
                return True
            if not tok.startswith('-'):
                return False
        return False

    def parse_args(self, args=None, namespace=None):
        raw = sys.argv[1:] if args is None else list(args)
        prev = _ProjEBArgumentParser._active_api_mode
        _ProjEBArgumentParser._active_api_mode = (
            self._has_top_level_api_flag(raw)
        )
        try:
            return super().parse_args(args, namespace)
        finally:
            _ProjEBArgumentParser._active_api_mode = prev

    def error(self, message):
        if _ProjEBArgumentParser._active_api_mode:
            sys.stderr.write(f"{self.prog}: error: {message}\n")
            _emit_api_json({
                'message': f"Invalid arguments: {message}",
                'data': None,
            })
            self.exit(1)
        super().error(message)


class ProjEB:
    def __init__(self, api_mode=False):
        self.api_mode = api_mode
        self._last_ok = False
        self.db = None
        self.config = self._load_config()
        try:
            self.db = Database(
                self.config['database']['file'],
                attachments_dir=self.config['attachments']['dir'],
                backup_dir=self.config['backup']['dir'],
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
        """Load configuration and resolve relative paths to config dir."""
        config = configparser.ConfigParser(interpolation=None)
        config_file = os.environ.get('PROJEB_CONFIG', 'configuration.ini')
        if (
            not isinstance(config_file, str)
            or not config_file.strip()
            or '\x00' in config_file
        ):
            raise RuntimeError(
                f"Could not read configuration file: {config_file}"
            )
        raw_cfg_path = Path(config_file)
        if raw_cfg_path.drive and not raw_cfg_path.is_absolute():
            raise RuntimeError(
                "Drive-relative configuration path is not allowed: "
                f"{config_file}"
            )
        try:
            if not raw_cfg_path.is_file() or not config.read(
                str(raw_cfg_path), encoding='utf-8-sig'
            ):
                raise RuntimeError(
                    f"Could not read configuration file: {config_file}"
                )
        except (configparser.Error, UnicodeDecodeError, OSError) as e:
            raise RuntimeError(
                f"Could not read configuration file: {config_file}: {e}"
            ) from e

        required_sections = ('database', 'attachments', 'backup', 'export')
        for section in required_sections:
            if section not in config:
                raise RuntimeError(
                    f"Missing required section '{section}' in config file"
                )

        required_paths = (
            ('database', 'file'),
            ('attachments', 'dir'),
            ('backup', 'dir'),
            ('export', 'dir'),
        )
        config_dir = Path(os.path.abspath(str(raw_cfg_path))).parent
        for section, option in required_paths:
            if option not in config[section]:
                raise RuntimeError(
                    f"Missing required '{option}' option in "
                    f"[{section}] section"
                )
            raw_val = config[section][option].strip()
            if not raw_val or '\x00' in raw_val:
                raise RuntimeError(
                    f"Invalid '{option}' path in [{section}] section"
                )
            val_path = Path(raw_val)
            if val_path.drive and not val_path.is_absolute():
                raise RuntimeError(
                    f"Drive-relative '{option}' path in [{section}] "
                    f"section is not allowed: {raw_val}"
                )
            config[section][option] = os.path.abspath(
                str(config_dir / val_path)
            )

        if 'user' in config and 'name' in config['user']:
            raw_user = config['user']['name']
            if '\x00' in raw_user:
                raise RuntimeError("Invalid 'name' in [user] section")

        return config

    def _get_default_author(self):
        """Return optional default author from [user] name, or None."""
        if 'user' not in self.config or 'name' not in self.config['user']:
            return None
        name = self.config['user']['name'].strip()
        return name if name else None

    def _resolve_author(self, args):
        """Resolve author from --author flag or [user] name."""
        raw = getattr(args, 'author', None)
        if raw is not None:
            if not isinstance(raw, str) or '\x00' in raw:
                raise ValueError("Author name contains invalid NUL byte")
            stripped = raw.strip()
            if not stripped:
                raise ValueError("Author name cannot be empty")
            return stripped
        return self._get_default_author()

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
        self._last_ok = data is not None
        if self.api_mode:
            return {"message": message, "data": data}
        else:
            if data:
                if isinstance(data, list):
                    print(tabulate(data, headers='keys', tablefmt='grid'))
                else:
                    print(data)
            print(message)
            return None

    def create_notebook(self, args):
        """Create a new notebook"""
        name = getattr(args, 'name', None)
        if not isinstance(name, str) or not name.strip():
            return self._output(
                "Failed to create notebook: Notebook name cannot be empty",
                None,
            )
        notebook_id = self.db.create_notebook(
            name.strip(), getattr(args, 'description', '')
        )
        data = {'id': notebook_id} if notebook_id else None
        return self._output(
            "Notebook created successfully"
            if notebook_id
            else "Failed to create notebook",
            data,
        )

    def list_notebooks(self, args):
        """List all notebooks"""
        try:
            notebooks = self.db.get_notebooks()
        except sqlite3.Error as e:
            return self._output(f"Failed to list notebooks: {e}", None)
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

    def _parse_attachments(
        self, attachments_csv=None, attachment_list=None
    ):
        """Parse CSV --attachments and repeatable --attachment paths."""
        paths = []
        if attachments_csv:
            paths.extend(
                p.strip()
                for p in str(attachments_csv).split(',')
                if p.strip()
            )
        if attachment_list:
            for item in attachment_list:
                if item is None or not str(item).strip():
                    raise ValueError("Attachment path cannot be empty")
                paths.append(str(item).strip())
        return paths if paths else None

    def _find_missing_attachment(self, attachments):
        """Return the first attachment path that is not an existing file."""
        for attachment in attachments:
            if not Path(attachment).is_file():
                return attachment
        return None

    def _safe_attachment_path(self, stored_name):
        """Resolve stored_name inside attachments_dir or return None."""
        if not isinstance(stored_name, str) or not stored_name.strip():
            return None
        if '\x00' in stored_name:
            return None
        rel = Path(stored_name)
        if rel.is_absolute() or rel.drive or '..' in rel.parts:
            return None
        base = Path(self.config['attachments']['dir']).resolve()
        candidate = (base / rel).resolve()
        try:
            if os.path.commonpath([str(base), str(candidate)]) != str(base):
                return None
        except ValueError:
            return None
        if candidate == base:
            return None
        return candidate

    def _resolve_attachment(self, attachment_id):
        """Resolve attachment row and verified file path by integer ID."""
        if (
            not isinstance(attachment_id, int)
            or isinstance(attachment_id, bool)
        ):
            return None, None, "Attachment ID must be an integer"
        try:
            row = self.db.get_attachment_by_id(attachment_id)
        except sqlite3.Error as e:
            return None, None, str(e)
        if row is None:
            return None, None, f"Attachment ID {attachment_id} not found"
        stored_path = self._safe_attachment_path(row[2])
        if stored_path is None:
            return None, None, f"Unsafe stored attachment path: {row[2]}"
        if not stored_path.is_file():
            return (
                None,
                None,
                f"Stored attachment file is missing on disk: {row[2]}",
            )
        return row, stored_path, None

    def _launch_file(self, file_path):
        """Open a file with the OS default application."""
        if sys.platform == 'win32':
            os.startfile(str(file_path))
            return
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        res = subprocess.run(
            [opener, str(file_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if res.returncode != 0:
            detail = res.stderr.decode('utf-8', errors='replace').strip()
            suffix = f": {detail}" if detail else ""
            raise OSError(
                f"Launcher '{opener}' exited with status "
                f"{res.returncode}{suffix}"
            )

    def _resolve_notebook(self, notebook_name=None, notebook_id=None):
        """Resolve a notebook by name and/or ID; return (row, error_msg)."""
        has_name = notebook_name is not None and str(notebook_name).strip() != ''
        has_id = notebook_id is not None
        if not has_name and not has_id:
            return None, "Must specify --notebook or --notebook-id"

        try:
            nb_by_name = None
            if has_name:
                nb_by_name = self.db.get_notebook_by_name(str(notebook_name))
                if nb_by_name is None:
                    return None, f"Notebook '{notebook_name}' not found"

            nb_by_id = None
            if has_id:
                nb_by_id = self.db.get_notebook_by_id(notebook_id)
                if nb_by_id is None:
                    return None, f"Notebook ID {notebook_id} not found"
        except sqlite3.Error as e:
            return None, str(e)

        if nb_by_name is not None and nb_by_id is not None:
            if nb_by_name[0] != nb_by_id[0]:
                return None, "Conflicting --notebook and --notebook-id"
            return nb_by_name, None

        return (nb_by_name if nb_by_name is not None else nb_by_id), None

    def _resolve_entry(
        self,
        entry_id=None,
        notebook_name=None,
        notebook_id=None,
        entry_title=None
    ):
        """Resolve an entry by ID or by notebook + title; return (row, err)."""
        has_id = entry_id is not None
        has_nb_name = (
            notebook_name is not None and str(notebook_name).strip() != ''
        )
        has_nb_id = notebook_id is not None
        has_title = (
            entry_title is not None and str(entry_title).strip() != ''
        )
        has_name_parts = has_nb_name or has_nb_id or has_title

        if has_id and has_name_parts:
            return (
                None,
                "Specify either --entry-id or --notebook/--notebook-id "
                "with --entry, not both"
            )
        if has_id:
            try:
                entry = self.db.get_entry_by_id(entry_id)
            except sqlite3.Error as e:
                return None, str(e)
            if entry is None:
                return None, f"Entry ID {entry_id} not found"
            return entry, None

        if not has_name_parts:
            return (
                None,
                "Must specify --entry-id or both --notebook/--notebook-id "
                "and --entry"
            )
        if not has_title:
            return None, "--notebook/--notebook-id requires --entry"
        if not has_nb_name and not has_nb_id:
            return None, "--entry requires --notebook or --notebook-id"

        notebook, nb_err = self._resolve_notebook(notebook_name, notebook_id)
        if nb_err:
            return None, nb_err

        try:
            entry = self.db.get_entry_by_title(notebook[0], str(entry_title))
        except sqlite3.Error as e:
            return None, str(e)
        if entry is None:
            return (
                None,
                f"Entry '{entry_title}' not found in notebook '{notebook[1]}'"
            )
        return entry, None

    def init(self, args):
        """Initialize the ProjEB database and configured directories."""
        if not self.db.create_database():
            return self._output(
                "Initialization failed: Could not initialize database tables",
                None
            )
        try:
            self._ensure_directories()
        except OSError as e:
            return self._output(f"Initialization failed: {e}", None)
        data = {
            'database': str(self.config['database']['file']),
            'attachments': str(self.config['attachments']['dir']),
            'backup': str(self.config['backup']['dir']),
            'export': str(self.config['export']['dir']),
        }
        return self._output("ProjEB initialized successfully", data)

    def version(self, args):
        """Display the ProjEB version."""
        return self._output(
            f"ProjEB version {PROJEB_VERSION}",
            {'version': PROJEB_VERSION}
        )

    def rename_notebook(self, args):
        """Rename an existing notebook."""
        notebook, err = self._resolve_notebook(
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None)
        )
        if err:
            return self._output(f"Failed to rename notebook: {err}", None)

        raw_new = getattr(args, 'new_name', None)
        if raw_new is None or not str(raw_new).strip():
            return self._output(
                "Failed to rename notebook: New notebook name cannot be empty",
                None
            )
        new_name = str(raw_new).strip()
        try:
            existing_nb = self.db.get_notebook_by_name(new_name)
        except sqlite3.Error as e:
            return self._output(f"Failed to rename notebook: {e}", None)
        if existing_nb:
            return self._output(
                f"Failed to rename notebook: Notebook '{new_name}' "
                "already exists",
                None
            )

        ok = self.db.rename_notebook(notebook[0], new_name)
        data = {'id': notebook[0], 'name': new_name} if ok else None
        return self._output(
            "Notebook renamed successfully" if ok else "Failed to rename notebook",
            data
        )

    def set_notebook_status(self, args):
        """Set notebook status to 'active' or 'archived'."""
        notebook, err = self._resolve_notebook(
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None)
        )
        if err:
            return self._output(
                f"Failed to update notebook status: {err}",
                None
            )

        status = getattr(args, 'status', None)
        if status not in ('active', 'archived'):
            return self._output(
                f"Failed to update notebook status: Invalid status '{status}' "
                "(expected 'active' or 'archived')",
                None
            )

        ok = self.db.update_notebook_status(notebook[0], status)
        data = {'id': notebook[0], 'status': status} if ok else None
        return self._output(
            f"Notebook '{notebook[1]}' status updated to '{status}'"
            if ok else "Failed to update notebook status",
            data
        )

    def list_entries(self, args):
        """List entries with optional notebook and tag filters."""
        nb_name = getattr(args, 'notebook', None)
        nb_id_arg = getattr(args, 'notebook_id', None)
        notebook_id = None
        if (nb_name is not None and str(nb_name).strip() != '') or (
            nb_id_arg is not None
        ):
            notebook, err = self._resolve_notebook(nb_name, nb_id_arg)
            if err:
                return self._output(f"Failed to list entries: {err}", None)
            notebook_id = notebook[0]

        tag_id = None
        tag_arg = getattr(args, 'tag', None)
        if tag_arg is not None and str(tag_arg).strip() != '':
            tag_id = self._resolve_tag_id(tag_arg)
            if tag_id is None:
                return self._output(
                    f"Entries (tag not found: {tag_arg}):", []
                )

        try:
            entries = self.db.get_entries(
                notebook_id=notebook_id, tag_id=tag_id
            )
            counts = self.db.get_attachment_counts(
                entry_ids=[entry[0] for entry in entries]
            )
        except sqlite3.Error as e:
            return self._output(f"Failed to list entries: {e}", None)
        formatted_entries = []
        for entry in entries:
            formatted_entries.append({
                'ID': entry[0],
                'NotebookID': entry[1],
                'Title': entry[2],
                'Content': entry[3],
                'Created': entry[4],
                'Author': entry[5],
                'Attachments': counts.get(entry[0], 0),
            })
        return self._output("Entries:", formatted_entries)

    def create_entry(self, args):
        """Create a new entry in an active notebook."""
        title = getattr(args, 'title', None)
        if not isinstance(title, str) or not title.strip():
            return self._output(
                "Failed to create entry: Entry title cannot be empty",
                None,
            )
        notebook, err = self._resolve_notebook(
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None)
        )
        if err:
            return self._output(f"Failed to create entry: {err}", None)

        if notebook[4] != 'active':
            return self._output(
                f"Failed to create entry: Notebook '{notebook[1]}' is archived",
                None
            )
        notebook_id = notebook[0]

        try:
            attachments = self._parse_attachments(
                getattr(args, 'attachments', None),
                getattr(args, 'attachment', None),
            )
        except ValueError as e:
            return self._output(f"Failed to create entry: {e}", None)

        if attachments:
            missing = self._find_missing_attachment(attachments)
            if missing is not None:
                return self._output(
                    f"Failed to create entry: Attachment not found: {missing}",
                    None
                )

        try:
            author = self._resolve_author(args)
        except ValueError as e:
            return self._output(f"Failed to create entry: {e}", None)

        entry_id = self.db.create_entry(
            notebook_id,
            title.strip(),
            args.content,
            attachments,
            author=author,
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
                "Failed to merge tags: Invalid tag IDs - not found: "
                f"{', '.join(missing)}",
                None
            )

        new_name = str(args.new_tag).strip()
        if self.db.get_tag_by_name(new_name):
            return self._output(
                f"Failed to merge tags: Tag '{new_name}' already exists",
                None
            )

        result = self.db.merge_tags(tag_ids, new_name)
        data = {'id': result, 'name': new_name} if result else None
        return self._output(
            "Tags merged successfully" if result else "Failed to merge tags",
            data
        )

    def create_note(self, args):
        """Create a new note for an entry"""
        entry, err = self._resolve_entry(
            getattr(args, 'entry_id', None),
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None),
            getattr(args, 'entry', None)
        )
        if err:
            return self._output(f"Failed to create note: {err}", None)
        entry_id = entry[0]
        try:
            notebook = self.db.get_notebook_by_id(entry[1])
        except sqlite3.Error as e:
            return self._output(f"Failed to create note: {e}", None)
        if notebook is not None and notebook[4] != 'active':
            return self._output(
                f"Failed to create note: Notebook '{notebook[1]}' "
                f"is {notebook[4]}",
                None
            )

        try:
            attachments = self._parse_attachments(
                getattr(args, 'attachments', None),
                getattr(args, 'attachment', None),
            )
        except ValueError as e:
            return self._output(f"Failed to create note: {e}", None)
        if attachments:
            missing = self._find_missing_attachment(attachments)
            if missing is not None:
                return self._output(
                    f"Failed to create note: Attachment not found: {missing}",
                    None
                )
        try:
            author = self._resolve_author(args)
        except ValueError as e:
            return self._output(f"Failed to create note: {e}", None)

        supersedes_id = getattr(args, 'supersedes', None)
        if supersedes_id is not None:
            if (
                not isinstance(supersedes_id, int)
                or isinstance(supersedes_id, bool)
            ):
                return self._output(
                    "Failed to create note: "
                    "--supersedes must be an integer note ID",
                    None,
                )
            try:
                target_note = self.db.get_note_by_id(supersedes_id)
            except sqlite3.Error as e:
                return self._output(f"Failed to create note: {e}", None)
            if target_note is None:
                return self._output(
                    f"Failed to create note: Superseded note ID "
                    f"{supersedes_id} not found",
                    None,
                )
            if target_note[1] != entry_id:
                return self._output(
                    f"Failed to create note: Superseded note ID "
                    f"{supersedes_id} does not belong to entry {entry_id}",
                    None,
                )

        note_id = self.db.create_note(
            entry_id,
            args.content,
            attachments,
            author=author,
            supersedes_note_id=supersedes_id,
        )
        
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
        entry, err = self._resolve_entry(
            getattr(args, 'entry_id', None),
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None),
            getattr(args, 'entry', None)
        )
        if err:
            return self._output(f"Failed to list notes: {err}", None)
        try:
            notes = self.db.get_notes(entry[0])
            counts = self.db.get_attachment_counts(
                note_ids=[note[0] for note in notes]
            )
        except sqlite3.Error as e:
            return self._output(f"Failed to list notes: {e}", None)
        formatted_notes = []
        for note in notes:
            formatted_notes.append({
                'ID': note[0],
                'EntryID': note[1],
                'Content': note[2],
                'Created': note[3],
                'Author': note[4],
                'SupersedesNoteID': note[5],
                'Attachments': counts.get(note[0], 0),
            })
        return self._output("Notes:", formatted_notes)

    def list_attachments(self, args):
        """List attachments for an entry or note."""
        note_id = getattr(args, 'note_id', None)
        entry_id_arg = getattr(args, 'entry_id', None)
        nb_name = getattr(args, 'notebook', None)
        nb_id = getattr(args, 'notebook_id', None)
        entry_title = getattr(args, 'entry', None)
        has_entry_args = (
            entry_id_arg is not None
            or (nb_name is not None and str(nb_name).strip() != '')
            or nb_id is not None
            or (entry_title is not None and str(entry_title).strip() != '')
        )

        if note_id is not None and has_entry_args:
            return self._output(
                "Failed to list attachments: Specify either an entry target "
                "or --note-id, not both",
                None,
            )

        target_entry_id = None
        target_note_id = None
        if note_id is not None:
            try:
                note_row = self.db.get_note_by_id(note_id)
            except sqlite3.Error as e:
                return self._output(
                    f"Failed to list attachments: {e}", None
                )
            if note_row is None:
                return self._output(
                    f"Failed to list attachments: Note ID {note_id} not found",
                    None,
                )
            target_note_id = note_id
        else:
            entry, err = self._resolve_entry(
                entry_id_arg, nb_name, nb_id, entry_title
            )
            if err:
                return self._output(
                    f"Failed to list attachments: {err}", None
                )
            target_entry_id = entry[0]

        try:
            rows = self.db.get_attachments(
                entry_id=target_entry_id, note_id=target_note_id
            )
        except sqlite3.Error as e:
            return self._output(f"Failed to list attachments: {e}", None)

        formatted = []
        for row in rows:
            formatted.append({
                'ID': row[0],
                'OriginalName': row[1],
                'StoredName': row[2],
                'EntryID': row[3],
                'NoteID': row[4],
                'Created': row[5],
                'SHA256': row[6],
            })
        return self._output("Attachments:", formatted)

    def export_attachment(self, args):
        """Copy a stored attachment by ID to an output path safely."""
        row, stored_path, err = self._resolve_attachment(
            getattr(args, 'id', None)
        )
        if err:
            return self._output(f"Failed to export attachment: {err}", None)

        raw_orig = '' if row[1] is None else str(row[1])
        orig_name = Path(raw_orig).name if '\x00' not in raw_orig else ''
        if not orig_name or orig_name in ('.', '..'):
            orig_name = Path(row[2]).name

        output_arg = getattr(args, 'output', None)
        if output_arg is not None:
            if (
                not isinstance(output_arg, (str, Path))
                or not str(output_arg).strip()
            ):
                return self._output(
                    "Failed to export attachment: "
                    "Output file path cannot be empty",
                    None,
                )
            raw_output = str(output_arg).strip()
            if '\x00' in raw_output:
                return self._output(
                    "Failed to export attachment: "
                    "Output path contains NUL byte",
                    None,
                )
            out_path = Path(raw_output)
            if out_path.drive and not out_path.is_absolute():
                return self._output(
                    "Failed to export attachment: Drive-relative output path "
                    f"'{out_path}' is not allowed",
                    None,
                )
            dest = out_path / orig_name if out_path.is_dir() else out_path
        else:
            dest = Path(self.config['export']['dir']) / orig_name

        if dest.exists() and dest.is_dir():
            return self._output(
                f"Failed to export attachment: Output path is a directory: "
                f"{dest}",
                None,
            )

        abs_dest = dest.resolve()
        abs_db = Path(self.config['database']['file']).resolve()
        if abs_dest == abs_db:
            return self._output(
                f"Failed to export attachment: Output path '{dest}' "
                "cannot overwrite active database",
                None,
            )
        abs_att = Path(self.config['attachments']['dir']).resolve()
        if abs_dest == abs_att or abs_att in abs_dest.parents:
            return self._output(
                f"Failed to export attachment: Output path '{dest}' "
                "cannot be inside attachments directory",
                None,
            )

        overwrite = bool(getattr(args, 'overwrite', False))
        if dest.exists() and not overwrite:
            return self._output(
                f"Failed to export attachment: Output file already exists: "
                f"{dest} (use --overwrite to replace)",
                None,
            )

        tmp_path = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix='.peb_att_', dir=str(dest.parent)
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            shutil.copyfile(str(stored_path), str(tmp_path))
            os.replace(str(tmp_path), str(dest))
            tmp_path = None
            size = dest.stat().st_size
        except OSError as e:
            return self._output(f"Failed to export attachment: {e}", None)
        finally:
            if tmp_path is not None and tmp_path.exists():
                _safe_unlink(tmp_path)
                if tmp_path.exists():
                    sys.stderr.write(
                        f"Warning: could not remove temp file {tmp_path}\n"
                    )

        return self._output(
            f"Attachment exported successfully to {dest}",
            {
                'id': row[0],
                'original_name': row[1],
                'stored_name': row[2],
                'output_path': str(dest),
                'size': size,
            },
        )

    def open_attachment(self, args):
        """Open a stored attachment by ID with the OS default handler."""
        row, stored_path, err = self._resolve_attachment(
            getattr(args, 'id', None)
        )
        if err:
            return self._output(f"Failed to open attachment: {err}", None)
        try:
            self._launch_file(stored_path)
        except OSError as e:
            return self._output(f"Failed to open attachment: {e}", None)
        return self._output(
            f"Opened attachment {row[1]}",
            {
                'id': row[0],
                'original_name': row[1],
                'stored_name': row[2],
                'path': str(stored_path),
            },
        )

    def search(self, args):
        """Search entries and notes"""
        tag_id = None
        if args.tag is not None and str(args.tag).strip() != '':
            tag_id = self._resolve_tag_id(args.tag)
            if tag_id is None:
                return self._output(f"Search results (tag not found: {args.tag}):", [])
        try:
            results = self.db.search(args.query, tag_id)
        except sqlite3.Error as e:
            return self._output(f"Search failed: {e}", None)
        formatted_results = []
        for result in results:
            formatted_results.append({
                'ID': result[0],
                'Type': result[5],
                'NotebookID': result[1],
                'EntryID': result[6],
                'Title': result[2],
                'Content': result[3],
                'Created': result[4],
                'Author': result[7],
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
            if (
                output_arg is not None
                and export_path.exists()
                and not getattr(args, 'overwrite', False)
            ):
                return self._output(
                    f"Export failed: Output file '{export_path}' already "
                    "exists (use --overwrite to replace)"
                )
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
            return self._output(
                f"Data exported to {export_path}",
                {'path': str(export_path)}
            )
        except (sqlite3.Error, PermissionError, OSError, ValueError) as e:
            return self._output(f"Export failed: {str(e)}", None)
        finally:
            if tmp_path is not None and tmp_path.exists():
                _safe_unlink(tmp_path)
                if tmp_path.exists():
                    sys.stderr.write(
                        f"Warning: could not remove temp file {tmp_path}\n"
                    )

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
            if summary.get('skipped_entry_links'):
                skipped_parts.append(
                    f"{summary['skipped_entry_links']} entry link(s)"
                )
            if skipped_parts:
                sys.stderr.write(
                    "Warning: Skipped duplicate "
                    + ", ".join(skipped_parts)
                    + " already present in destination.\n"
                )
            att_dir = Path(self.config['attachments']['dir'])
            missing_att = sum(
                1 for row in import_data.get('attachments', [])
                if not (att_dir / row[2]).is_file()
            )
            if missing_att:
                sys.stderr.write(
                    f"Warning: {missing_att} imported attachment file(s) "
                    f"not found in {att_dir}.\n"
                )
            data = {
                'path': str(import_path),
                'skipped_entries': summary['skipped_entries'],
                'skipped_notes': summary['skipped_notes'],
                'skipped_attachments': summary['skipped_attachments'],
                'skipped_entry_links': summary.get('skipped_entry_links', 0),
            }
            return self._output("Data imported successfully", data)
        except (ValueError, OSError, sqlite3.Error) as e:
            return self._output(f"Import failed: {e}", None)

    def _snapshot_database(self, db_path, snapshot_path):
        """Write a consistent SQLite snapshot of db_path to snapshot_path."""
        own_src = False
        if (
            self.db is not None
            and self.db.conn is not None
            and Path(os.path.abspath(str(self.db.db_file)))
            == Path(os.path.abspath(str(db_path)))
        ):
            src_conn = self.db.conn
        else:
            src_conn = sqlite3.connect(str(db_path))
            own_src = True

        try:
            dst_conn = sqlite3.connect(str(snapshot_path))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            if own_src:
                src_conn.close()

    def backup(self, args):
        """Create a ZIP backup (DB snapshot + sorted attachments)."""
        snap_db_path = None
        tmp_zip_path = None
        try:
            output_arg = getattr(args, 'output', None)
            overwrite = bool(getattr(args, 'overwrite', False))
            db_path = Path(self.config['database']['file'])
            attachments_dir = Path(self.config['attachments']['dir'])

            if output_arg is not None:
                if (
                    not isinstance(output_arg, (str, Path))
                    or not str(output_arg).strip()
                ):
                    return self._output(
                        "Backup failed: Output file path cannot be empty"
                    )
                raw_output_str = str(output_arg).strip()
                if '\x00' in raw_output_str:
                    return self._output(
                        "Backup failed: Output file path contains invalid "
                        "NUL byte"
                    )
                backup_path = Path(raw_output_str)
                if backup_path.drive and not backup_path.is_absolute():
                    return self._output(
                        "Backup failed: Drive-relative output path "
                        f"'{backup_path}' is not allowed"
                    )
                if backup_path.exists() and backup_path.is_dir():
                    return self._output(
                        f"Backup failed: Output path '{backup_path}' "
                        "is a directory"
                    )
                abs_out = backup_path.resolve()
                if abs_out == db_path.resolve():
                    return self._output(
                        f"Backup failed: Output path '{backup_path}' "
                        "cannot overwrite active database"
                    )
                abs_att = attachments_dir.resolve()
                if abs_out == abs_att or abs_att in abs_out.parents:
                    return self._output(
                        f"Backup failed: Output path '{backup_path}' "
                        "cannot be inside attachments directory"
                    )
                target_dir = (
                    backup_path.parent
                    if str(backup_path.parent) else Path('.')
                )
                if not target_dir.is_dir():
                    return self._output(
                        f"Backup failed: Directory {target_dir} "
                        "is not writable"
                    )
                if backup_path.exists() and not os.access(
                    str(backup_path), os.W_OK
                ):
                    return self._output(
                        f"Backup failed: File {backup_path} is not writable"
                    )
                if backup_path.exists() and not overwrite:
                    return self._output(
                        f"Backup failed: Output file '{backup_path}' "
                        "already exists (use --overwrite to replace)"
                    )
            else:
                target_dir = Path(self.config['backup']['dir'])
                try:
                    target_dir.mkdir(parents=True, exist_ok=True)
                except (PermissionError, OSError):
                    return self._output(
                        f"Backup failed: Directory {target_dir} "
                        "is not writable"
                    )
                if not target_dir.is_dir():
                    return self._output(
                        f"Backup failed: Directory {target_dir} "
                        "is not writable"
                    )
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                backup_path = target_dir / f"backup_{timestamp}.zip"
                if backup_path.exists():
                    return self._output(
                        f"Backup failed: Output file '{backup_path}' "
                        "already exists"
                    )

            if not db_path.is_file():
                return self._output(
                    f"Backup failed: Database file not found at {db_path}"
                )

            try:
                with tempfile.NamedTemporaryFile(
                    mode='wb',
                    dir=str(target_dir),
                    prefix='.projeb_dbsnap_',
                    suffix='.tmp',
                    delete=False
                ) as snap_file:
                    snap_db_path = Path(snap_file.name)
                with tempfile.NamedTemporaryFile(
                    mode='wb',
                    dir=str(target_dir),
                    prefix='.projeb_backup_',
                    suffix='.tmp',
                    delete=False
                ) as tmp_file:
                    tmp_zip_path = Path(tmp_file.name)
            except (PermissionError, OSError):
                return self._output(
                    f"Backup failed: Directory {target_dir} is not writable"
                )

            self._snapshot_database(db_path, snap_db_path)

            with zipfile.ZipFile(str(tmp_zip_path), 'w') as backup_zip:
                backup_zip.write(str(snap_db_path), db_path.name)
                if attachments_dir.exists():
                    att_files = sorted(
                        (
                            p for p in attachments_dir.rglob('*')
                            if p.is_file()
                        ),
                        key=lambda p: p.relative_to(
                            attachments_dir
                        ).as_posix()
                    )
                    for file_path in att_files:
                        rel_path = file_path.relative_to(attachments_dir)
                        backup_zip.write(
                            str(file_path),
                            f"attachments/{rel_path.as_posix()}"
                        )

            os.replace(str(tmp_zip_path), str(backup_path))
            tmp_zip_path = None
            return self._output(
                f"Backup created at {backup_path}",
                {'path': str(backup_path)}
            )
        except (sqlite3.Error, PermissionError, OSError, ValueError) as e:
            return self._output(f"Backup failed: {str(e)}", None)
        finally:
            for tmp_path in (snap_db_path, tmp_zip_path):
                if tmp_path is not None and tmp_path.exists():
                    _safe_unlink(tmp_path)
                    if tmp_path.exists():
                        sys.stderr.write(
                            f"Warning: could not remove temp file "
                            f"{tmp_path}\n"
                        )

    def restore(self, args):
        """Restore ELN from backup"""
        db_path = Path(self.config['database']['file'])
        attachments_dir = Path(self.config['attachments']['dir'])
        db_backup_path = None
        staging_dir = None
        att_backup_dir = None
        db_closed = False
        attachments_swapped = False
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
                attachment_entries = []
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
                    attachment_entries.append((file_info, rel_path))

                # Stage attachments before mutating the live attachments dir
                staging_dir = attachments_dir.with_name(
                    f"{attachments_dir.name}.restore_tmp"
                )
                if staging_dir.exists():
                    shutil.rmtree(str(staging_dir))
                staging_dir.mkdir(parents=True, exist_ok=True)
                for file_info, rel_path in attachment_entries:
                    staged_target = staging_dir / rel_path
                    staged_target.parent.mkdir(parents=True, exist_ok=True)
                    with backup_zip.open(file_info, 'r') as src:
                        with open(staged_target, 'wb') as dst:
                            shutil.copyfileobj(src, dst)

                # Close current DB only after archive & staging succeed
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
                backup_zip.extract(db_name, str(db_path.parent))

                # Swap staged attachments into configured attachments dir
                if attachments_dir.exists():
                    att_backup_dir = attachments_dir.with_name(
                        f"{attachments_dir.name}.restore_bak"
                    )
                    if att_backup_dir.exists():
                        shutil.rmtree(str(att_backup_dir))
                    os.replace(str(attachments_dir), str(att_backup_dir))
                os.replace(str(staging_dir), str(attachments_dir))
                staging_dir = None
                attachments_swapped = True

                # Reconnect to database
                self.db = Database(
                    str(db_path),
                    attachments_dir=str(attachments_dir),
                    backup_dir=self.config['backup']['dir'],
                )
                if not self.db.connect():
                    raise RuntimeError("Database connection failed")

            data = {
                'backup_file': str(backup_path),
                'database': str(db_path),
                'attachments': str(attachments_dir),
            }
            return self._output("Restore completed successfully", data)
        except (
            zipfile.BadZipFile,
            sqlite3.Error,
            OSError,
            RuntimeError,
            ValueError,
        ) as e:
            if attachments_swapped:
                try:
                    if attachments_dir.exists():
                        shutil.rmtree(str(attachments_dir), ignore_errors=True)
                    if att_backup_dir is not None and att_backup_dir.exists():
                        os.replace(str(att_backup_dir), str(attachments_dir))
                        att_backup_dir = None
                except OSError:
                    pass
            if db_closed:
                if db_backup_path is not None and db_backup_path.exists():
                    try:
                        shutil.copy2(str(db_backup_path), str(db_path))
                    except OSError:
                        pass
                try:
                    self.db = Database(
                        str(db_path),
                        attachments_dir=str(attachments_dir),
                        backup_dir=self.config['backup']['dir'],
                    )
                    self.db.connect()
                except (sqlite3.Error, OSError, RuntimeError):
                    pass
            return self._output(f"Restore failed: {str(e)}")
        finally:
            if db_backup_path is not None and db_backup_path.exists():
                try:
                    os.chmod(str(db_backup_path), 0o666)
                except OSError:
                    pass
                try:
                    db_backup_path.unlink()
                except OSError:
                    pass
            for cleanup_dir in (staging_dir, att_backup_dir):
                if cleanup_dir is not None and cleanup_dir.exists():
                    for item in cleanup_dir.rglob('*'):
                        try:
                            os.chmod(str(item), 0o666)
                        except OSError:
                            pass
                    shutil.rmtree(str(cleanup_dir), ignore_errors=True)

    def list_tags(self, args):
        """List all tags"""
        try:
            tags = self.db.get_tags()
        except sqlite3.Error as e:
            return self._output(f"Failed to list tags: {e}", None)
        formatted_tags = []
        for tag in tags:
            formatted_tags.append({
                'ID': tag[0],
                'Name': tag[1],
                'Description': tag[2]
            })
        return self._output("Tags:", formatted_tags)

    def rename_tag(self, args):
        """Rename an existing tag."""
        old_tag = getattr(args, 'old_tag', None)
        tag_id = self._resolve_tag_id(old_tag)
        if tag_id is None:
            return self._output(
                f"Failed to rename tag: Tag '{old_tag}' not found",
                None
            )
        raw_new = getattr(args, 'new_tag', None)
        if raw_new is None or not str(raw_new).strip():
            return self._output(
                "Failed to rename tag: New tag name cannot be empty",
                None
            )
        new_name = str(raw_new).strip()
        if self.db.get_tag_by_name(new_name):
            return self._output(
                f"Failed to rename tag: Tag '{new_name}' already exists",
                None
            )
        ok = self.db.rename_tag(tag_id, new_name)
        data = {'id': tag_id, 'name': new_name} if ok else None
        return self._output(
            "Tag renamed successfully" if ok else "Failed to rename tag",
            data
        )

    def delete_tag(self, args):
        """Delete an existing tag and its associations."""
        tag_arg = getattr(args, 'tag', None)
        tag_id = self._resolve_tag_id(tag_arg)
        if tag_id is None:
            return self._output(
                f"Failed to delete tag: Tag '{tag_arg}' not found",
                None
            )
        ok = self.db.delete_tag(tag_id)
        data = {'id': tag_id} if ok else None
        return self._output(
            "Tag deleted successfully" if ok else "Failed to delete tag",
            data
        )

    def add_tag(self, args):
        """Add a tag to an entry or note."""
        raw_tag = getattr(args, 'tag', None)
        if raw_tag is None or not str(raw_tag).strip():
            return self._output(
                "Failed to add tag: Tag name cannot be empty",
                None
            )
        tag_name = str(raw_tag).strip()

        note_id = getattr(args, 'note_id', None)
        entry_id_arg = getattr(args, 'entry_id', None)
        nb_name = getattr(args, 'notebook', None)
        nb_id = getattr(args, 'notebook_id', None)
        entry_title = getattr(args, 'entry', None)
        has_entry_args = (
            entry_id_arg is not None
            or (nb_name is not None and str(nb_name).strip() != '')
            or nb_id is not None
            or (entry_title is not None and str(entry_title).strip() != '')
        )

        if note_id is not None and has_entry_args:
            return self._output(
                "Failed to add tag: Specify either an entry target "
                "or --note-id, not both",
                None
            )

        if note_id is not None:
            try:
                note_row = self.db.get_note_by_id(note_id)
            except sqlite3.Error as e:
                return self._output(f"Failed to add tag: {e}", None)
            if note_row is None:
                return self._output(
                    f"Failed to add tag: Note ID {note_id} not found",
                    None
                )
            tag_id = self.db.create_tag(tag_name)
            ok = bool(tag_id) and self.db.add_tag_to_note(note_id, tag_id)
            data = {'tag_id': tag_id, 'note_id': note_id} if ok else None
            return self._output(
                "Tag added successfully" if ok else "Failed to add tag",
                data
            )

        entry, err = self._resolve_entry(
            entry_id_arg, nb_name, nb_id, entry_title
        )
        if err:
            return self._output(f"Failed to add tag: {err}", None)
        tag_id = self.db.create_tag(tag_name)
        ok = bool(tag_id) and self.db.add_tag_to_entry(entry[0], tag_id)
        data = {'tag_id': tag_id, 'entry_id': entry[0]} if ok else None
        return self._output(
            "Tag added successfully" if ok else "Failed to add tag",
            data
        )

    def remove_tag(self, args):
        """Remove a tag link from an entry or note."""
        tag_arg = getattr(args, 'tag', None)
        tag_id = self._resolve_tag_id(tag_arg)
        if tag_id is None:
            return self._output(
                f"Failed to remove tag: Tag '{tag_arg}' not found",
                None
            )

        note_id = getattr(args, 'note_id', None)
        entry_id_arg = getattr(args, 'entry_id', None)
        nb_name = getattr(args, 'notebook', None)
        nb_id = getattr(args, 'notebook_id', None)
        entry_title = getattr(args, 'entry', None)
        has_entry_args = (
            entry_id_arg is not None
            or (nb_name is not None and str(nb_name).strip() != '')
            or nb_id is not None
            or (entry_title is not None and str(entry_title).strip() != '')
        )

        if note_id is not None and has_entry_args:
            return self._output(
                "Failed to remove tag: Specify either an entry target "
                "or --note-id, not both",
                None
            )

        if note_id is not None:
            try:
                note_row = self.db.get_note_by_id(note_id)
            except sqlite3.Error as e:
                return self._output(f"Failed to remove tag: {e}", None)
            if note_row is None:
                return self._output(
                    f"Failed to remove tag: Note ID {note_id} not found",
                    None
                )
            ok = self.db.remove_tag_from_note(note_id, tag_id)
            if not ok:
                return self._output(
                    f"Failed to remove tag: Tag '{tag_arg}' is not linked "
                    f"to note {note_id}",
                    None
                )
            return self._output(
                "Tag removed successfully",
                {'tag_id': tag_id, 'note_id': note_id}
            )

        entry, err = self._resolve_entry(
            entry_id_arg, nb_name, nb_id, entry_title
        )
        if err:
            return self._output(f"Failed to remove tag: {err}", None)
        ok = self.db.remove_tag_from_entry(entry[0], tag_id)
        if not ok:
            return self._output(
                f"Failed to remove tag: Tag '{tag_arg}' is not linked "
                f"to entry {entry[0]}",
                None
            )
        return self._output(
            "Tag removed successfully",
            {'tag_id': tag_id, 'entry_id': entry[0]}
        )

    def verify(self, args):
        """Verify database, foreign keys, errata, and attachment SHA-256."""
        backfill = bool(getattr(args, 'backfill_checksums', False))
        try:
            report = self.db.verify_integrity(backfill_checksums=backfill)
        except (sqlite3.Error, OSError) as e:
            return self._output(f"Verification failed: {e}", None)

        if report['missing_checksums']:
            count = len(report['missing_checksums'])
            sys.stderr.write(
                f"Warning: {count} attachment(s) are missing SHA-256 "
                "checksums; run 'verify --backfill-checksums' to compute "
                "them.\n"
            )

        if report['ok']:
            message = (
                "Verification passed "
                f"({report['checked_attachments']} attachment(s) checked)"
            )
        else:
            problems = []
            if not report['integrity_ok']:
                problems.append("SQLite integrity check failed")
            if report['foreign_key_errors']:
                problems.append(
                    f"{len(report['foreign_key_errors'])} FK error(s)"
                )
            if report['errata_errors']:
                problems.append(
                    f"{len(report['errata_errors'])} errata error(s)"
                )
            if report['missing_files']:
                problems.append(
                    f"{len(report['missing_files'])} missing file(s)"
                )
            if report['orphan_files']:
                problems.append(
                    f"{len(report['orphan_files'])} orphan file(s)"
                )
            if report['checksum_mismatches']:
                problems.append(
                    f"{len(report['checksum_mismatches'])} checksum "
                    "mismatch(es)"
                )
            if report['missing_checksums']:
                problems.append(
                    f"{len(report['missing_checksums'])} missing checksum(s)"
                )
            message = "Verification failed: " + ", ".join(problems)

        result = self._output(message, report)
        self._last_ok = bool(report['ok'])
        return result

    def link_entries(self, args):
        """Create a provenance link between two entries."""
        src_id = getattr(args, 'source_entry_id', None)
        dst_id = getattr(args, 'target_entry_id', None)
        raw_type = getattr(args, 'link_type', 'related')
        if raw_type is None:
            raw_type = 'related'
        if not isinstance(src_id, int) or isinstance(src_id, bool):
            return self._output(
                "Failed to link entries: --source-entry-id must be an integer",
                None,
            )
        if not isinstance(dst_id, int) or isinstance(dst_id, bool):
            return self._output(
                "Failed to link entries: --target-entry-id must be an integer",
                None,
            )
        if src_id == dst_id:
            return self._output(
                "Failed to link entries: Cannot link an entry to itself",
                None,
            )
        if not isinstance(raw_type, str) or '\x00' in raw_type:
            return self._output(
                "Failed to link entries: Invalid --link-type",
                None,
            )
        link_type = raw_type.strip()
        if not link_type:
            return self._output(
                "Failed to link entries: --link-type cannot be empty",
                None,
            )

        try:
            if self.db.get_entry_by_id(src_id) is None:
                return self._output(
                    f"Failed to link entries: Source entry ID {src_id} "
                    "not found",
                    None,
                )
            if self.db.get_entry_by_id(dst_id) is None:
                return self._output(
                    f"Failed to link entries: Target entry ID {dst_id} "
                    "not found",
                    None,
                )
        except sqlite3.Error as e:
            return self._output(f"Failed to link entries: {e}", None)

        link_id = self.db.link_entries(src_id, dst_id, link_type=link_type)
        if not link_id:
            return self._output("Failed to link entries", None)
        return self._output(
            "Entries linked successfully",
            {
                'id': link_id,
                'source_entry_id': src_id,
                'target_entry_id': dst_id,
                'link_type': link_type,
            },
        )

    def unlink_entries(self, args):
        """Remove provenance link(s) between two entries."""
        src_id = getattr(args, 'source_entry_id', None)
        dst_id = getattr(args, 'target_entry_id', None)
        raw_type = getattr(args, 'link_type', None)
        if not isinstance(src_id, int) or isinstance(src_id, bool):
            return self._output(
                "Failed to unlink entries: --source-entry-id must be an "
                "integer",
                None,
            )
        if not isinstance(dst_id, int) or isinstance(dst_id, bool):
            return self._output(
                "Failed to unlink entries: --target-entry-id must be an "
                "integer",
                None,
            )
        link_type = None
        if raw_type is not None:
            if not isinstance(raw_type, str) or '\x00' in raw_type:
                return self._output(
                    "Failed to unlink entries: Invalid --link-type",
                    None,
                )
            link_type = raw_type.strip()
            if not link_type:
                return self._output(
                    "Failed to unlink entries: --link-type cannot be empty",
                    None,
                )

        ok = self.db.unlink_entries(src_id, dst_id, link_type=link_type)
        if not ok:
            return self._output(
                "Failed to unlink entries: No matching link found",
                None,
            )
        return self._output(
            "Entry link(s) removed successfully",
            {
                'source_entry_id': src_id,
                'target_entry_id': dst_id,
                'link_type': link_type,
            },
        )

    def list_entry_links(self, args):
        """List provenance links for an entry."""
        entry, err = self._resolve_entry(
            getattr(args, 'entry_id', None),
            getattr(args, 'notebook', None),
            getattr(args, 'notebook_id', None),
            getattr(args, 'entry', None),
        )
        if err:
            return self._output(f"Failed to list entry links: {err}", None)
        try:
            rows = self.db.get_entry_links(entry[0])
        except sqlite3.Error as e:
            return self._output(f"Failed to list entry links: {e}", None)

        formatted = []
        for row in rows:
            direction = 'outgoing' if row[1] == entry[0] else 'incoming'
            formatted.append({
                'ID': row[0],
                'SourceEntryID': row[1],
                'TargetEntryID': row[2],
                'LinkType': row[3],
                'Direction': direction,
                'Created': row[4],
            })
        return self._output("Entry links:", formatted)

def main():
    parser = _ProjEBArgumentParser(
        description='ProjEB - Project Electronic Book'
    )
    parser.add_argument('--api', action='store_true', help='Run in API mode')
    subparsers = parser.add_subparsers(dest='command', help='Commands')

    # General commands
    subparsers.add_parser('init', help='Initialize ProjEB database and directories')
    subparsers.add_parser('version', help='Show ProjEB version')
    subparsers.add_parser('help', help='Show help message')

    # Notebook commands
    notebook_create = subparsers.add_parser('create-notebook', help='Create a new notebook')
    notebook_create.add_argument('--name', required=True, help='Notebook name')
    notebook_create.add_argument('--description', help='Notebook description')

    subparsers.add_parser('list-notebooks', help='List all notebooks')

    notebook_rename = subparsers.add_parser('rename-notebook', help='Rename a notebook')
    notebook_rename.add_argument('--notebook', help='Current notebook name')
    notebook_rename.add_argument('--notebook-id', type=int, help='Notebook ID')
    notebook_rename.add_argument('--new-name', required=True, help='New notebook name')

    notebook_status = subparsers.add_parser(
        'set-notebook-status', help='Set notebook status (active or archived)'
    )
    notebook_status.add_argument('--notebook', help='Notebook name')
    notebook_status.add_argument('--notebook-id', type=int, help='Notebook ID')
    notebook_status.add_argument(
        '--status',
        required=True,
        choices=['active', 'archived'],
        help='New notebook status'
    )

    # Entry commands
    entry_create = subparsers.add_parser('create-entry', help='Create a new entry')
    entry_create.add_argument('--notebook', help='Notebook name')
    entry_create.add_argument('--notebook-id', type=int, help='Notebook ID')
    entry_create.add_argument('--title', required=True, help='Entry title')
    entry_create.add_argument('--content', help='Entry content')
    entry_create.add_argument('--attachments', help='Comma-separated list of attachment paths')
    entry_create.add_argument(
        '--attachment',
        action='append',
        help='Attachment file path (repeatable; supports paths with commas)',
    )
    entry_create.add_argument('--tags', help='Comma-separated list of tags')
    entry_create.add_argument(
        '--author',
        help='Author name (overrides [user] name in configuration.ini)',
    )

    entry_list = subparsers.add_parser('list-entries', help='List entries')
    entry_list.add_argument('--notebook', help='Filter by notebook name')
    entry_list.add_argument('--notebook-id', type=int, help='Filter by notebook ID')
    entry_list.add_argument('--tag', help='Filter by tag name or ID')

    # Tag commands
    subparsers.add_parser('list-tags', help='List all tags')
    tag_rename = subparsers.add_parser('rename-tag', help='Rename a tag')
    tag_rename.add_argument('--old-tag', required=True, help='Existing tag name or ID')
    tag_rename.add_argument('--new-tag', required=True, help='New tag name')

    tag_delete = subparsers.add_parser('delete-tag', help='Delete a tag')
    tag_delete.add_argument('--tag', required=True, help='Tag name or ID to delete')

    tag_add = subparsers.add_parser('add-tag', help='Add a tag to an entry or note')
    tag_add.add_argument('--notebook', help='Notebook name (with --entry)')
    tag_add.add_argument('--notebook-id', type=int, help='Notebook ID (with --entry)')
    tag_add.add_argument('--entry', help='Entry title (with --notebook or --notebook-id)')
    tag_add.add_argument('--entry-id', type=int, help='Entry ID')
    tag_add.add_argument('--note-id', type=int, help='Note ID')
    tag_add.add_argument('--tag', required=True, help='Tag name to add')

    tag_remove = subparsers.add_parser('remove-tag', help='Remove a tag from an entry or note')
    tag_remove.add_argument('--notebook', help='Notebook name (with --entry)')
    tag_remove.add_argument('--notebook-id', type=int, help='Notebook ID (with --entry)')
    tag_remove.add_argument('--entry', help='Entry title (with --notebook or --notebook-id)')
    tag_remove.add_argument('--entry-id', type=int, help='Entry ID')
    tag_remove.add_argument('--note-id', type=int, help='Note ID')
    tag_remove.add_argument('--tag', required=True, help='Tag name or ID to remove')

    tag_merge = subparsers.add_parser('merge-tags', help='Merge multiple tags')
    tag_merge.add_argument('--tags', required=True, help='Comma-separated list of tag IDs or names to merge')
    tag_merge.add_argument('--new-tag', required=True, help='Name for the merged tag')

    # Note management
    note_create = subparsers.add_parser('create-note', help='Create a new note')
    note_create.add_argument('--entry-id', type=int, help='Entry ID')
    note_create.add_argument('--notebook', help='Notebook name (with --entry)')
    note_create.add_argument('--notebook-id', type=int, help='Notebook ID (with --entry)')
    note_create.add_argument('--entry', help='Entry title (with --notebook or --notebook-id)')
    note_create.add_argument('--content', required=True, help='Note content')
    note_create.add_argument('--attachments', help='Comma-separated list of attachment paths')
    note_create.add_argument(
        '--attachment',
        action='append',
        help='Attachment file path (repeatable; supports paths with commas)',
    )
    note_create.add_argument('--tags', help='Comma-separated list of tags')
    note_create.add_argument(
        '--author',
        help='Author name (overrides [user] name in configuration.ini)',
    )
    note_create.add_argument(
        '--supersedes',
        type=int,
        help='Existing note ID in the same entry that this erratum supersedes',
    )

    note_list = subparsers.add_parser('list-notes', help='List notes for an entry')
    note_list.add_argument('--entry-id', type=int, help='Entry ID')
    note_list.add_argument('--notebook', help='Notebook name (with --entry)')
    note_list.add_argument('--notebook-id', type=int, help='Notebook ID (with --entry)')
    note_list.add_argument('--entry', help='Entry title (with --notebook or --notebook-id)')

    # Attachment retrieval
    att_list = subparsers.add_parser(
        'list-attachments',
        help='List attachments for an entry or note',
    )
    att_list.add_argument('--entry-id', type=int, help='Entry ID')
    att_list.add_argument('--notebook', help='Notebook name (with --entry)')
    att_list.add_argument(
        '--notebook-id', type=int, help='Notebook ID (with --entry)'
    )
    att_list.add_argument(
        '--entry', help='Entry title (with --notebook or --notebook-id)'
    )
    att_list.add_argument('--note-id', type=int, help='Note ID')

    att_export = subparsers.add_parser(
        'export-attachment',
        help='Export an attachment by ID to a destination path',
    )
    att_export.add_argument(
        '--id', type=int, required=True, help='Attachment ID'
    )
    att_export.add_argument('--output', help='Output file or directory path')
    att_export.add_argument(
        '--overwrite',
        action='store_true',
        help='Overwrite output file if it already exists',
    )

    att_open = subparsers.add_parser(
        'open-attachment',
        help='Open an attachment by ID with the default application',
    )
    att_open.add_argument(
        '--id', type=int, required=True, help='Attachment ID'
    )

    # Search
    search_parser = subparsers.add_parser('search', help='Search entries and notes')
    search_parser.add_argument('--query', required=True, help='Search query')
    search_parser.add_argument('--tag', help='Filter by tag name or ID')

    # Export/Import
    export_parser = subparsers.add_parser('export', help='Export data')
    export_parser.add_argument('--output', help='Output file path')
    export_parser.add_argument(
        '--overwrite',
        action='store_true',
        help='Overwrite output file if it already exists'
    )
    import_parser = subparsers.add_parser('import', help='Import data')
    import_parser.add_argument('--file', required=True, help='Import file path')

    # Backup/Restore
    backup_parser = subparsers.add_parser('backup', help='Create backup')
    backup_parser.add_argument('--output', help='Output file path')
    backup_parser.add_argument(
        '--overwrite',
        action='store_true',
        help='Overwrite output file if it already exists'
    )
    restore_parser = subparsers.add_parser('restore', help='Restore from backup')
    restore_parser.add_argument('--backup-file', required=True, help='Backup file path')

    # Integrity & provenance
    verify_parser = subparsers.add_parser(
        'verify',
        help='Verify database integrity, foreign keys, errata, and checksums',
    )
    verify_parser.add_argument(
        '--backfill-checksums',
        action='store_true',
        help='Compute and store missing SHA-256 checksums for existing files',
    )

    link_parser = subparsers.add_parser(
        'link-entries',
        help='Create a provenance link between two entries',
    )
    link_parser.add_argument(
        '--source-entry-id', type=int, required=True, help='Source entry ID'
    )
    link_parser.add_argument(
        '--target-entry-id', type=int, required=True, help='Target entry ID'
    )
    link_parser.add_argument(
        '--link-type',
        default='related',
        help="Link type (default: 'related')",
    )

    unlink_parser = subparsers.add_parser(
        'unlink-entries',
        help='Remove provenance link(s) between two entries',
    )
    unlink_parser.add_argument(
        '--source-entry-id', type=int, required=True, help='Source entry ID'
    )
    unlink_parser.add_argument(
        '--target-entry-id', type=int, required=True, help='Target entry ID'
    )
    unlink_parser.add_argument(
        '--link-type',
        help='Optional link type filter to remove',
    )

    links_list = subparsers.add_parser(
        'list-entry-links',
        help='List provenance links for an entry',
    )
    links_list.add_argument('--entry-id', type=int, help='Entry ID')
    links_list.add_argument('--notebook', help='Notebook name (with --entry)')
    links_list.add_argument(
        '--notebook-id', type=int, help='Notebook ID (with --entry)'
    )
    links_list.add_argument(
        '--entry', help='Entry title (with --notebook or --notebook-id)'
    )

    # Parse arguments
    args = parser.parse_args()

    if args.command == 'help':
        if args.api:
            _emit_api_json({
                'message': 'ProjEB help',
                'data': {'usage': parser.format_help()},
            })
        else:
            parser.print_help()
        sys.exit(0)
    if args.command == 'version':
        if args.api:
            _emit_api_json({
                'message': f'ProjEB version {PROJEB_VERSION}',
                'data': {'version': PROJEB_VERSION},
            })
        else:
            print(f"ProjEB version {PROJEB_VERSION}")
        sys.exit(0)
    if not args.command:
        if args.api:
            _emit_api_json({
                'message': 'No command specified',
                'data': None,
            })
        else:
            parser.print_help()
        sys.exit(1)

    # Initialize ProjEB
    try:
        peb = ProjEB(api_mode=args.api)
    except RuntimeError as e:
        if args.api:
            _emit_api_json({'message': str(e), 'data': None})
        else:
            sys.stderr.write(f"Error: {e}\n")
        sys.exit(1)

    try:
        # Execute command
        if args.command == 'init':
            result = peb.init(args)
        elif args.command == 'create-notebook':
            result = peb.create_notebook(args)
        elif args.command == 'list-notebooks':
            result = peb.list_notebooks(args)
        elif args.command == 'rename-notebook':
            result = peb.rename_notebook(args)
        elif args.command == 'set-notebook-status':
            result = peb.set_notebook_status(args)
        elif args.command == 'create-entry':
            result = peb.create_entry(args)
        elif args.command == 'list-entries':
            result = peb.list_entries(args)
        elif args.command == 'list-tags':
            result = peb.list_tags(args)
        elif args.command == 'rename-tag':
            result = peb.rename_tag(args)
        elif args.command == 'delete-tag':
            result = peb.delete_tag(args)
        elif args.command == 'add-tag':
            result = peb.add_tag(args)
        elif args.command == 'remove-tag':
            result = peb.remove_tag(args)
        elif args.command == 'merge-tags':
            result = peb.merge_tags(args)
        elif args.command == 'create-note':
            result = peb.create_note(args)
        elif args.command == 'list-notes':
            result = peb.list_notes(args)
        elif args.command == 'list-attachments':
            result = peb.list_attachments(args)
        elif args.command == 'export-attachment':
            result = peb.export_attachment(args)
        elif args.command == 'open-attachment':
            result = peb.open_attachment(args)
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
        elif args.command == 'verify':
            result = peb.verify(args)
        elif args.command == 'link-entries':
            result = peb.link_entries(args)
        elif args.command == 'unlink-entries':
            result = peb.unlink_entries(args)
        elif args.command == 'list-entry-links':
            result = peb.list_entry_links(args)
        else:
            if args.api:
                _emit_api_json({
                    'message': f'Unknown command: {args.command}',
                    'data': None,
                })
            else:
                parser.print_help()
            sys.exit(1)

        if args.api:
            _emit_api_json(result)
            sys.exit(0 if peb._last_ok else 1)
        sys.exit(0 if peb._last_ok else 1)
    finally:
        if peb.db is not None:
            peb.db.close()

if __name__ == '__main__':
    main()
