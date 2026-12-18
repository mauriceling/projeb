# ProjEB (Project Electronic Book)

A command-line based electronic laboratory notebook (ELN) system that helps researchers and developers organize their work through notebooks, entries, notes, and tags.

[![SWH](https://archive.softwareheritage.org/badge/origin/https://github.com/mauriceling/projeb/)](https://archive.softwareheritage.org/browse/origin/directory/?origin_url=https://github.com/mauriceling/projeb/)

## Features

### Notebook Management
- Create and manage multiple notebooks
- Add descriptions and status (active/archived)
- Unique naming with timestamps
- List all notebooks
- Archive/activate notebooks

### Entry Management
- Create entries within notebooks
- Add text content and attachments
- Tag entries for organization
- Unique titles within each notebook
- Search by title, content, or tags

### Note Management
- Add notes to existing entries
- Support for text content and attachments
- Tag-based organization
- Chronological tracking

### Tag System
- Create and manage tags
- Tag merging capability
- Apply tags to entries and notes
- Search by tags
- Rename and merge tags

### File Management
- Secure attachment handling
- Automatic file renaming
- Original filename preservation
- Organized storage structure

### Search Capabilities
- Full-text search across entries and notes
- Tag-based filtering
- Combined search queries

### Data Management
- Export functionality (JSON format)
- Import capability
- Backup and restore features
- Data integrity protection

## Installation

1. Clone the repository:
```bash
git clone https://github.com/yourusername/projeb.git
cd projeb
```

2. Install dependencies:
```bash
pip install -r requirements.txt
```

## Configuration

The system uses `configuration.ini` for settings:

```ini
[database]
file = project_binder.db

[attachments]
dir = attachments

[backup]
dir = backups

[export]
dir = exports
```

## Usage Examples

### Basic Operations

1. Initialize the system:
```bash
python peb.py init
```

2. Create a notebook:
```bash
python peb.py create-notebook --name "Lab Work 2025" --description "Laboratory experiments"
```

3. Create an entry:
```bash
python peb.py create-entry --notebook "Lab Work 2025" --title "Experiment 001" --content "Initial setup" --tags "setup,test"
```

4. Add attachments:
```bash
python peb.py create-entry --notebook "Lab Work 2025" --title "Experiment 002" --attachments "data.csv,results.png"
```

### Note Management

1. Add a note to an entry:
```bash
python peb.py create-note --notebook "Lab Work 2025" --entry "Experiment 001" --content "Updated protocol"
```

2. List notes:
```bash
python peb.py list-notes --notebook "Lab Work 2025" --entry "Experiment 001"
```

### Tag Operations

1. List all tags:
```bash
python peb.py list-tags
```

2. Rename a tag:
```bash
python peb.py rename-tag --old-tag "setup" --new-tag "initialization"
```

3. Merge tags:
```bash
python peb.py merge-tags --tags "test,validation" --new-tag "verification"
```

### Search Functions

1. Search entries:
```bash
python peb.py search --query "protocol"
```

2. Search with tag filter:
```bash
python peb.py search --query "results" --tag "analysis"
```

### Data Management

1. Export data:
```bash
python peb.py export --format json --output "export_data.json"
```

2. Create backup:
```bash
python peb.py backup --output "projeb_backup.zip"
```

3. Restore from backup:
```bash
python peb.py restore --backup-file "projeb_backup.zip"
```

## Sample Workflow

A batch file (`use_peb.bat`) is provided with sample commands demonstrating typical workflow:

```bash
use_peb.bat
```

## API Mode

ProjEB can run in two modes:
- CLI mode (default): Results displayed on screen
- API mode: Results returned programmatically
```bash
python peb.py --api <command>
```

## Testing

Run the test suite:
```bash
python -m pytest test_peb.py
python -m pytest test_use_peb.py
```

## Project Structure

```
projeb/
├── peb.py              # Main application
├── database.py         # Database operations
├── configuration.ini   # Configuration file
├── requirements.txt    # Dependencies
├── use_peb.bat        # Sample commands
├── test_peb.py        # Unit tests
└── test_use_peb.py    # Integration tests
```

## Requirements

- Python 3.6 or later
- SQLite3
- Dependencies listed in requirements.txt

## Contributing

1. Fork the repository
2. Create your feature branch
3. Commit your changes
4. Push to the branch
5. Create a Pull Request

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Acknowledgments

- SQLite for database operations
- Python community for libraries
- Contributors and testers
