# ProjEB (Project Electronic Book)

A command-line based electronic laboratory notebook (ELN) system that helps researchers and developers organize their work through notebooks, entries, notes, and tags.

[![SWH](https://archive.softwareheritage.org/badge/origin/https://github.com/mauriceling/projeb/)](https://archive.softwareheritage.org/browse/origin/directory/?origin_url=https://github.com/mauriceling/projeb/)

## Features

### Notebook Management
- Create and manage multiple notebooks
- Add descriptions and status (`active` / `archived`)
- Unique naming with timestamps
- List, rename, and archive/activate notebooks

### Entry Management
- Create entries within active notebooks
- Add text content and attachments
- Tag entries for organization
- Unique titles within each notebook
- List entries filtered by notebook or tag
- Search by title, content, or tags

### Note Management
- Add notes to existing entries (by `--entry-id` or `--notebook`/`--notebook-id` + `--entry`)
- Erratum support via `--supersedes <note_id>` (append-only corrections within the same entry)
- Support for text content and attachments
- Tag-based organization
- Chronological tracking

### Tag System
- Create, list, rename, delete, and merge tags
- Apply and remove tags on entries and notes
- Search entries and notes by tag name or ID

### File Management
- Secure attachment handling
- Automatic UUID-based file renaming on storage with SHA-256 checksums
- Original filename preservation in SQLite metadata
- Repeatable `--attachment <path>` support (safe for paths containing commas) alongside `--attachments`
- Attachment retrieval commands: `list-attachments`, `export-attachment`, and `open-attachment`
- Organized storage structure

### Search Capabilities
- Full-text search across both entries and notes
- Tag-based filtering (including note-only tags)
- Combined query and tag filters

### Data Management
- Lossless JSON export (default timestamped file or custom `--output` path)
- Atomic JSON import with relationship remapping
- ZIP backup and restore (database + attachments; default timestamped file or custom `--output` path)
- Enforced SQLite foreign keys (`PRAGMA foreign_keys = ON`), versioned `PRAGMA user_version` schema migrations with automatic pre-migration backups, UTC ISO-8601 timestamps (`...Z`), and optional author attribution
- Entry-to-entry provenance links (`link-entries`, `unlink-entries`, `list-entry-links`)
- Integrity verification (`verify`) checking SQLite integrity, foreign keys, errata invariants, missing/orphan attachment files, and SHA-256 checksums
- Data integrity protection

## Installation

1. Clone the repository:
```bash
git clone https://github.com/mauriceling/projeb.git
cd projeb
```

2. Install dependencies:
```bash
pip install -r requirements.txt
```

## Configuration

The system reads `configuration.ini` by default. You can point ProjEB to an alternate configuration file by setting the `PROJEB_CONFIG` environment variable. Relative paths in `configuration.ini` (`[database] file`, `[attachments] dir`, `[backup] dir`, `[export] dir`) are resolved relative to the configuration file's directory rather than the current working directory.

```ini
[database]
file = project_binder.db

[attachments]
dir = attachments

[backup]
dir = backups

[export]
dir = exports

# Optional default author for entries and notes:
# [user]
# name = Dr. Ada Lovelace
```

## Usage Examples

### Basic Operations

1. Show help or version:
```bash
python peb.py help
python peb.py version
```

2. Initialize the database and configured directories:
```bash
python peb.py init
```

### Notebook Management

1. Create notebooks:
```bash
python peb.py create-notebook --name "Lab Work 2025" --description "Laboratory experiments"
python peb.py create-notebook --name "Archive Scratch" --description "Temporary notebook"
```

2. List notebooks:
```bash
python peb.py list-notebooks
```

3. Rename a notebook (`--notebook-id <int>` is also supported):
```bash
python peb.py rename-notebook --notebook "Archive Scratch" --new-name "Archived Work 2024"
```

4. Archive or re-activate a notebook:
```bash
python peb.py set-notebook-status --notebook "Archived Work 2024" --status archived
python peb.py set-notebook-status --notebook "Archived Work 2024" --status active
```

### Entry Management

Entries can be added to `active` notebooks using `--notebook <name>` or `--notebook-id <int>`.

1. Create an entry with content, tags, and optional `--author` (overrides `[user] name` in `configuration.ini`):
```bash
python peb.py create-entry --notebook "Lab Work 2025" --title "Experiment 001" --content "Initial setup" --tags "setup,test" --author "Dr. Ada"
```

2. Create an entry with attachments (comma-separated `--attachments` or repeatable `--attachment`):
```bash
python peb.py create-entry --notebook "Lab Work 2025" --title "Experiment 002" --content "Results analysis" --attachments "data.csv,results.png" --tags "validation,analysis"
```

3. List entries (optionally filtered by notebook and/or tag; includes `Attachments` counts):
```bash
python peb.py list-entries --notebook "Lab Work 2025"
python peb.py list-entries --notebook "Lab Work 2025" --tag "analysis"
```

### Note Management

Notes can target an entry via `--notebook` (or `--notebook-id`) + `--entry`, or directly via `--entry-id <int>`, with optional `--attachment` / `--attachments`, `--tags`, and `--author`.

1. Add a note (or erratum superseding an earlier note) to an entry:
```bash
python peb.py create-note --notebook "Lab Work 2025" --entry "Experiment 001" --content "Updated protocol" --attachment "data.csv" --tags "protocol"
python peb.py create-note --entry-id 1 --content "Erratum: corrected concentration" --supersedes 1
```

2. List notes for an entry (includes `Attachments` counts and `SupersedesNoteID`):
```bash
python peb.py list-notes --notebook "Lab Work 2025" --entry "Experiment 001"
```

### Entry Provenance Links

1. Link two entries, list links for an entry, or remove a link:
```bash
python peb.py link-entries --source-entry-id 2 --target-entry-id 1 --link-type "follows"
python peb.py list-entry-links --entry-id 2
python peb.py unlink-entries --source-entry-id 2 --target-entry-id 1 --link-type "follows"
```

### Attachment Retrieval

1. List attachments for an entry (`--entry-id` or `--notebook`/`--notebook-id` + `--entry`) or a note (`--note-id`):
```bash
python peb.py list-attachments --notebook "Lab Work 2025" --entry "Experiment 002"
python peb.py list-attachments --note-id 1
```

2. Export a stored attachment by ID (to `[export] dir` or `--output`; pass `--overwrite` to replace an existing file):
```bash
python peb.py export-attachment --id 1
python peb.py export-attachment --id 1 --output "exported_results.png" --overwrite
```

3. Open a stored attachment by ID with the system default application using `python peb.py open-attachment --id 1`.

### Tag Operations

1. List all tags:
```bash
python peb.py list-tags
```

2. Add, remove, and delete tags (`add-tag` and `remove-tag` also support `--entry-id <int>` and `--note-id <int>`):
```bash
python peb.py add-tag --notebook "Lab Work 2025" --entry "Experiment 001" --tag "draft"
python peb.py remove-tag --notebook "Lab Work 2025" --entry "Experiment 001" --tag "draft"
python peb.py delete-tag --tag "draft"
```

3. Rename a tag:
```bash
python peb.py rename-tag --old-tag "setup" --new-tag "initialization"
```

4. Merge tags:
```bash
python peb.py merge-tags --tags "test,validation" --new-tag "verification"
```

### Search Functions

1. Search across entries and notes:
```bash
python peb.py search --query "protocol"
```

2. Search with a tag filter:
```bash
python peb.py search --query "Results" --tag "analysis"
```

### Data Management

1. Export data to JSON (into the configured `[export] dir`, or a custom `--output` path; pass `--overwrite` to replace an existing file):
```bash
python peb.py export
python peb.py export --output "export_data.json"
```

2. Import data from a JSON export:
```bash
python peb.py import --file "export_data.json"
```

3. Create a ZIP backup (into the configured `[backup] dir`, or a custom `--output` path resolved against the current directory; pass `--overwrite` to replace an existing `--output` file; the output may not be the active database or inside the attachments directory, and a same-second default backup is refused rather than replaced):
```bash
python peb.py backup
python peb.py backup --output "custom_backup.zip"
```

4. Restore from a ZIP backup:
```bash
python peb.py restore --backup-file "backups/backup_20250401_120000.zip"
```

5. Verify database integrity, foreign keys, errata links, and attachment SHA-256 checksums (pass `--backfill-checksums` to compute checksums for legacy attachments):
```bash
python peb.py verify
python peb.py verify --backfill-checksums
```

## Sample Workflow

A Windows batch script (`use_peb.bat`) supports two modes:

1. **CLI wrapper mode** — pass any ProjEB command and arguments to forward directly to `python peb.py` and exit with its status code:
```bash
use_peb.bat list-notebooks
```

2. **Sample workflow mode** — run with no arguments to execute the built-in demonstration workflow (uses an isolated temporary directory automatically when `PROJEB_CONFIG` is not set):
```bash
use_peb.bat
```

## API Mode

ProjEB can run in two modes:
- **CLI mode (default):** Results displayed on screen; exits `0` on success and `1` on command or configuration failures (writing configuration and database diagnostics to `stderr` without raw Python tracebacks).
- **API mode:** Returns `{"message": ..., "data": ...}` when called programmatically (`ProjEB(api_mode=True)`). When invoked as a subprocess via `--api`, emits deterministic JSON (`{"data": ..., "message": ...}`) to `stdout`, writes warnings and error diagnostics only to `stderr`, and exits `0` on success (`data` is non-null) or `1` on failure (`data` is `null`) across all subcommands:
```bash
python peb.py --api <command>
```

## Testing

Run the test suite using Python's built-in `unittest` runner:
```bash
python -m unittest discover -v -s . -p "test_*.py"
```

## Project Structure

```
projeb/
├── peb.py              # Main application
├── database.py         # Database operations
├── configuration.ini   # Configuration file
├── requirements.txt    # Dependencies
├── use_peb.bat         # Windows CLI wrapper and sample workflow
└── tests/              # Modular unittest suite
    ├── helpers.py      # Shared fixtures, Args, and CLI runner
    ├── test_core.py
    ├── test_tags.py
    ├── test_attachments.py
    ├── test_import_export.py
    ├── test_backup_restore.py
    ├── test_config_api.py
    └── test_cli_e2e.py
```

## Requirements

- Python 3.7 or later
- SQLite3 (Python Standard Library)
- Dependencies listed in `requirements.txt` (`tabulate==0.9.0`)

## Contributing

1. Fork the repository
2. Create your feature branch
3. Commit your changes
4. Push to the branch
5. Create a Pull Request

## License

This project is licensed under the GNU General Public License v3.0 (GPL-3.0) - see the LICENSE file for details.

## Acknowledgments

- SQLite for database operations
- Python community for libraries
- Contributors and testers
