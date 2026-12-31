import sqlite3
import os
import sys
import datetime
import shutil
import tempfile
import uuid
from pathlib import Path

SCHEMA_VERSION = 1
BUSY_TIMEOUT_MS = 5000


def _now():
    """Return the current UTC time as 'YYYY-MM-DDTHH:MM:SS.ffffffZ'."""
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ'
    )


def parse_timestamp(value):
    """Parse UTC ISO-8601 ('...Z') or legacy naive ISO timestamps.

    Compatible with Python 3.7+ (handles trailing 'Z'/'z' and arbitrary
    fractional-second precision). Raises ValueError on invalid input.
    """
    if not isinstance(value, str):
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}")
    text = value.strip()
    if not text:
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}")

    candidate = text
    if candidate.endswith(('Z', 'z')):
        candidate = candidate[:-1] + '+00:00'

    try:
        return datetime.datetime.fromisoformat(candidate)
    except ValueError:
        pass

    # Python 3.7-3.10 fromisoformat only accepts 0, 3, or 6 fractional digits.
    if '.' in candidate:
        sep_idx = candidate.find('T')
        if sep_idx == -1:
            sep_idx = candidate.find(' ')
        dot_idx = candidate.find('.', sep_idx if sep_idx != -1 else 0)
        if dot_idx != -1:
            tz_idx = len(candidate)
            for idx in range(dot_idx + 1, len(candidate)):
                if candidate[idx] in ('+', '-'):
                    tz_idx = idx
                    break
            frac = candidate[dot_idx + 1:tz_idx]
            if frac.isdigit():
                norm_frac = (frac + '000000')[:6]
                normalized = (
                    candidate[:dot_idx + 1] + norm_frac + candidate[tz_idx:]
                )
                try:
                    return datetime.datetime.fromisoformat(normalized)
                except ValueError:
                    pass

    try:
        return datetime.datetime.strptime(text, '%Y-%m-%d')
    except ValueError:
        pass
    raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}")


def _normalize_author(author):
    """Validate and normalize an optional author name."""
    if author is None:
        return None
    if not isinstance(author, str) or '\x00' in author:
        raise ValueError("Invalid author name")
    stripped = author.strip()
    if not stripped:
        raise ValueError("Author name cannot be empty")
    return stripped

def _safe_unlink(path):
    """Remove a file, clearing read-only permissions first if needed."""
    try:
        os.chmod(str(path), 0o666)
    except OSError:
        pass
    try:
        path.unlink()
    except OSError:
        pass

_EXPORT_TABLES = (
    'notebooks',
    'entries',
    'notes',
    'tags',
    'entry_tags',
    'note_tags',
    'attachments',
)

def _is_int(value):
    """Return True if value is an int (excluding bool)."""
    return isinstance(value, int) and not isinstance(value, bool)

def _is_nonempty_str(value):
    """Return True if value is a non-blank string."""
    return isinstance(value, str) and value.strip() != ''

def _escape_like(text):
    """Escape LIKE wildcards (%, _, and \\) for ESCAPE '\\' queries."""
    return (
        text.replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

def _validate_import_payload(data):
    """Validate and normalize an import JSON payload before DB writes."""
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object")

    unknown_keys = sorted(set(data.keys()) - set(_EXPORT_TABLES))
    if unknown_keys:
        raise ValueError(
            f"Unknown top-level key(s): {', '.join(unknown_keys)}"
        )

    for key in _EXPORT_TABLES:
        if key in data and not isinstance(data[key], list):
            raise ValueError(f"'{key}' must be a list")

    nb_ids = set()
    notebooks = []
    for i, row in enumerate(data.get('notebooks', [])):
        if not isinstance(row, (list, tuple)) or not (3 <= len(row) <= 5):
            raise ValueError(
                f"Invalid row at 'notebooks[{i}]' (expected 3-5 elements)"
            )
        old_id, name, desc = row[0], row[1], row[2]
        if not _is_int(old_id) or old_id in nb_ids:
            raise ValueError(f"Invalid or duplicate id at 'notebooks[{i}]'")
        if not _is_nonempty_str(name):
            raise ValueError(f"Invalid 'name' at 'notebooks[{i}]'")
        if desc is not None and not isinstance(desc, str):
            raise ValueError(f"Invalid 'description' at 'notebooks[{i}]'")
        created_at = row[3] if len(row) >= 4 else _now()
        if not _is_nonempty_str(created_at):
            raise ValueError(f"Invalid 'created_at' at 'notebooks[{i}]'")
        try:
            parse_timestamp(created_at)
        except ValueError:
            raise ValueError(f"Invalid 'created_at' at 'notebooks[{i}]'")
        raw_status = row[4] if len(row) == 5 else 'active'
        status = 'active' if raw_status is None else raw_status
        if status not in ('active', 'archived'):
            raise ValueError(
                f"Invalid status '{status}' at 'notebooks[{i}]' "
                "(expected 'active' or 'archived')"
            )
        nb_ids.add(old_id)
        notebooks.append((old_id, name.strip(), desc, created_at, status))

    entry_ids = set()
    entries = []
    for i, row in enumerate(data.get('entries', [])):
        if not isinstance(row, (list, tuple)) or not (4 <= len(row) <= 6):
            raise ValueError(
                f"Invalid row at 'entries[{i}]' (expected 4-6 elements)"
            )
        old_id, old_nb_id, title, content = row[0], row[1], row[2], row[3]
        if not _is_int(old_id) or old_id in entry_ids:
            raise ValueError(f"Invalid or duplicate id at 'entries[{i}]'")
        if not _is_int(old_nb_id):
            raise ValueError(f"Invalid 'notebook_id' at 'entries[{i}]'")
        if old_nb_id not in nb_ids:
            raise ValueError(
                f"Dangling notebook_id={old_nb_id} at 'entries[{i}]'"
            )
        if not _is_nonempty_str(title):
            raise ValueError(f"Invalid 'title' at 'entries[{i}]'")
        if content is not None and not isinstance(content, str):
            raise ValueError(f"Invalid 'content' at 'entries[{i}]'")
        created_at = row[4] if len(row) >= 5 else _now()
        if not _is_nonempty_str(created_at):
            raise ValueError(f"Invalid 'created_at' at 'entries[{i}]'")
        try:
            parse_timestamp(created_at)
        except ValueError:
            raise ValueError(f"Invalid 'created_at' at 'entries[{i}]'")
        raw_author = row[5] if len(row) == 6 else None
        try:
            author = _normalize_author(raw_author)
        except ValueError:
            raise ValueError(f"Invalid 'author' at 'entries[{i}]'")
        entry_ids.add(old_id)
        entries.append(
            (old_id, old_nb_id, title.strip(), content, created_at, author)
        )

    note_ids = set()
    notes = []
    for i, row in enumerate(data.get('notes', [])):
        if not isinstance(row, (list, tuple)) or not (3 <= len(row) <= 5):
            raise ValueError(
                f"Invalid row at 'notes[{i}]' (expected 3-5 elements)"
            )
        old_id, old_entry_id, content = row[0], row[1], row[2]
        if not _is_int(old_id) or old_id in note_ids:
            raise ValueError(f"Invalid or duplicate id at 'notes[{i}]'")
        if not _is_int(old_entry_id):
            raise ValueError(f"Invalid 'entry_id' at 'notes[{i}]'")
        if old_entry_id not in entry_ids:
            raise ValueError(
                f"Dangling entry_id={old_entry_id} at 'notes[{i}]'"
            )
        if not isinstance(content, str):
            raise ValueError(f"Invalid 'content' at 'notes[{i}]'")
        created_at = row[3] if len(row) >= 4 else _now()
        if not _is_nonempty_str(created_at):
            raise ValueError(f"Invalid 'created_at' at 'notes[{i}]'")
        try:
            parse_timestamp(created_at)
        except ValueError:
            raise ValueError(f"Invalid 'created_at' at 'notes[{i}]'")
        raw_author = row[4] if len(row) == 5 else None
        try:
            author = _normalize_author(raw_author)
        except ValueError:
            raise ValueError(f"Invalid 'author' at 'notes[{i}]'")
        note_ids.add(old_id)
        notes.append((old_id, old_entry_id, content, created_at, author))

    tag_ids = set()
    tags = []
    for i, row in enumerate(data.get('tags', [])):
        if not isinstance(row, (list, tuple)) or len(row) not in (2, 3):
            raise ValueError(
                f"Invalid row at 'tags[{i}]' (expected 2-3 elements)"
            )
        old_id, name = row[0], row[1]
        desc = row[2] if len(row) == 3 else ""
        if not _is_int(old_id) or old_id in tag_ids:
            raise ValueError(f"Invalid or duplicate id at 'tags[{i}]'")
        if not _is_nonempty_str(name):
            raise ValueError(f"Invalid 'name' at 'tags[{i}]'")
        if desc is not None and not isinstance(desc, str):
            raise ValueError(f"Invalid 'description' at 'tags[{i}]'")
        tag_ids.add(old_id)
        tags.append((old_id, name, desc))

    entry_tags = []
    for i, row in enumerate(data.get('entry_tags', [])):
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError(
                f"Invalid row at 'entry_tags[{i}]' (expected 2 elements)"
            )
        old_entry_id, old_tag_id = row[0], row[1]
        if not _is_int(old_entry_id):
            raise ValueError(f"Invalid 'entry_id' at 'entry_tags[{i}]'")
        if not _is_int(old_tag_id):
            raise ValueError(f"Invalid 'tag_id' at 'entry_tags[{i}]'")
        if old_entry_id not in entry_ids:
            raise ValueError(
                f"Dangling entry_id={old_entry_id} at 'entry_tags[{i}]'"
            )
        if old_tag_id not in tag_ids:
            raise ValueError(
                f"Dangling tag_id={old_tag_id} at 'entry_tags[{i}]'"
            )
        entry_tags.append((old_entry_id, old_tag_id))

    note_tags = []
    for i, row in enumerate(data.get('note_tags', [])):
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError(
                f"Invalid row at 'note_tags[{i}]' (expected 2 elements)"
            )
        old_note_id, old_tag_id = row[0], row[1]
        if not _is_int(old_note_id):
            raise ValueError(f"Invalid 'note_id' at 'note_tags[{i}]'")
        if not _is_int(old_tag_id):
            raise ValueError(f"Invalid 'tag_id' at 'note_tags[{i}]'")
        if old_note_id not in note_ids:
            raise ValueError(
                f"Dangling note_id={old_note_id} at 'note_tags[{i}]'"
            )
        if old_tag_id not in tag_ids:
            raise ValueError(
                f"Dangling tag_id={old_tag_id} at 'note_tags[{i}]'"
            )
        note_tags.append((old_note_id, old_tag_id))

    att_ids = set()
    attachments = []
    for i, row in enumerate(data.get('attachments', [])):
        if not isinstance(row, (list, tuple)) or len(row) != 6:
            raise ValueError(
                f"Invalid row at 'attachments[{i}]' (expected 6 elements)"
            )
        old_id, orig, stored, old_entry_id, old_note_id, created_at = row
        if not _is_int(old_id) or old_id in att_ids:
            raise ValueError(f"Invalid or duplicate id at 'attachments[{i}]'")
        if not _is_nonempty_str(orig):
            raise ValueError(
                f"Invalid 'original_name' at 'attachments[{i}]'"
            )
        if (
            not isinstance(stored, str)
            or not stored.strip()
            or '\x00' in stored
            or ':' in stored
            or '/' in stored
            or '\\' in stored
            or stored in ('.', '..')
            or Path(stored).name != stored
        ):
            raise ValueError(
                f"Invalid stored_name '{stored}' at 'attachments[{i}]'"
            )
        if (old_entry_id is None) == (old_note_id is None):
            raise ValueError(
                f"Attachment at 'attachments[{i}]' must reference "
                "exactly one of entry_id or note_id"
            )
        if old_entry_id is not None:
            if not _is_int(old_entry_id):
                raise ValueError(f"Invalid 'entry_id' at 'attachments[{i}]'")
            if old_entry_id not in entry_ids:
                raise ValueError(
                    f"Dangling entry_id={old_entry_id} at 'attachments[{i}]'"
                )
        if old_note_id is not None:
            if not _is_int(old_note_id):
                raise ValueError(f"Invalid 'note_id' at 'attachments[{i}]'")
            if old_note_id not in note_ids:
                raise ValueError(
                    f"Dangling note_id={old_note_id} at 'attachments[{i}]'"
                )
        if not _is_nonempty_str(created_at):
            raise ValueError(f"Invalid 'created_at' at 'attachments[{i}]'")
        try:
            parse_timestamp(created_at)
        except ValueError:
            raise ValueError(f"Invalid 'created_at' at 'attachments[{i}]'")
        att_ids.add(old_id)
        attachments.append(
            (old_id, orig, stored, old_entry_id, old_note_id, created_at)
        )

    return {
        'notebooks': notebooks,
        'entries': entries,
        'notes': notes,
        'tags': tags,
        'entry_tags': entry_tags,
        'note_tags': note_tags,
        'attachments': attachments,
    }

class Database:
    _MIGRATIONS = ((1, '_migrate_v0_to_v1'),)

    def __init__(self, db_file, attachments_dir=None, backup_dir=None):
        self.db_file = db_file
        self.attachments_dir = (
            Path(attachments_dir) if attachments_dir is not None else None
        )
        self.backup_dir = (
            Path(backup_dir) if backup_dir is not None else None
        )
        self.conn = None
        try:
            self.create_database()
        except Exception:
            self.close()
            raise

    def connect(self):
        """Return the active database connection, creating one if needed."""
        if self.conn is not None:
            return self.conn
        conn = None
        try:
            conn = sqlite3.connect(self.db_file)
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA foreign_keys = ON")
            self.conn = conn
            return self.conn
        except sqlite3.Error as e:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            sys.stderr.write(f"Error connecting to database: {e}\n")
            self.conn = None
            return None

    def _get_user_version(self, conn):
        """Return the integer PRAGMA user_version of the database."""
        return conn.execute("PRAGMA user_version").fetchone()[0]

    def _list_user_tables(self, conn):
        """Return non-internal table names present in the database."""
        rows = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return [row[0] for row in rows]

    def _check_legacy_fk_integrity(self, conn):
        """Verify legacy v0 tables have no NULL/orphan FK rows."""
        existing = set(self._list_user_tables(conn))
        issues = []

        def _record(label, bad_ids):
            if bad_ids:
                sample = ', '.join(str(x) for x in bad_ids[:5])
                more = '...' if len(bad_ids) > 5 else ''
                issues.append(
                    f"{label}: {len(bad_ids)} row(s) (ids: {sample}{more})"
                )

        if 'entries' in existing:
            if 'notebooks' not in existing:
                rows = conn.execute(
                    "SELECT id FROM entries ORDER BY id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM entries WHERE notebook_id IS NULL "
                    "OR notebook_id NOT IN (SELECT id FROM notebooks) "
                    "ORDER BY id"
                ).fetchall()
            _record(
                "entries with missing/orphan notebook_id", [r[0] for r in rows]
            )

        if 'notes' in existing:
            if 'entries' not in existing:
                rows = conn.execute(
                    "SELECT id FROM notes ORDER BY id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM notes WHERE entry_id IS NULL "
                    "OR entry_id NOT IN (SELECT id FROM entries) "
                    "ORDER BY id"
                ).fetchall()
            _record("notes with missing/orphan entry_id", [r[0] for r in rows])

        if 'attachments' in existing:
            conds = ["(entry_id IS NULL) = (note_id IS NULL)"]
            if 'entries' in existing:
                conds.append(
                    "(entry_id IS NOT NULL AND entry_id NOT IN "
                    "(SELECT id FROM entries))"
                )
            else:
                conds.append("entry_id IS NOT NULL")
            if 'notes' in existing:
                conds.append(
                    "(note_id IS NOT NULL AND note_id NOT IN "
                    "(SELECT id FROM notes))"
                )
            else:
                conds.append("note_id IS NOT NULL")
            rows = conn.execute(
                "SELECT id FROM attachments WHERE "
                + " OR ".join(conds)
                + " ORDER BY id"
            ).fetchall()
            _record(
                "attachments with invalid/orphan parent",
                [r[0] for r in rows],
            )

        if 'entry_tags' in existing:
            e_cond = (
                "entry_id NOT IN (SELECT id FROM entries)"
                if 'entries' in existing else "1 = 1"
            )
            t_cond = (
                "tag_id NOT IN (SELECT id FROM tags)"
                if 'tags' in existing else "1 = 1"
            )
            rows = conn.execute(
                "SELECT entry_id, tag_id FROM entry_tags "
                f"WHERE entry_id IS NULL OR tag_id IS NULL "
                f"OR {e_cond} OR {t_cond}"
            ).fetchall()
            if rows:
                issues.append(
                    f"entry_tags with orphan/NULL keys: {len(rows)} row(s)"
                )

        if 'note_tags' in existing:
            n_cond = (
                "note_id NOT IN (SELECT id FROM notes)"
                if 'notes' in existing else "1 = 1"
            )
            t_cond = (
                "tag_id NOT IN (SELECT id FROM tags)"
                if 'tags' in existing else "1 = 1"
            )
            rows = conn.execute(
                "SELECT note_id, tag_id FROM note_tags "
                f"WHERE note_id IS NULL OR tag_id IS NULL "
                f"OR {n_cond} OR {t_cond}"
            ).fetchall()
            if rows:
                issues.append(
                    f"note_tags with orphan/NULL keys: {len(rows)} row(s)"
                )

        if issues:
            raise sqlite3.IntegrityError(
                "Cannot migrate database: integrity violation(s) found — "
                + "; ".join(issues)
                + ". Repair orphan/invalid rows before upgrading."
            )

    def _create_pre_migration_backup(self, conn, from_version, to_version):
        """Create an atomic SQLite snapshot before schema migrations."""
        if str(self.db_file) == ':memory:':
            return None
        db_path = Path(self.db_file)
        if not db_path.is_file():
            return None

        target_dir = (
            self.backup_dir if self.backup_dir is not None else db_path.parent
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
            '%Y%m%dT%H%M%SZ'
        )
        base_name = (
            f"{db_path.stem}_pre_migration_"
            f"v{from_version}_to_v{to_version}_{stamp}"
        )
        backup_path = target_dir / f"{base_name}.db"
        counter = 1
        while backup_path.exists():
            backup_path = target_dir / f"{base_name}_{counter}.db"
            counter += 1

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='wb',
                dir=str(target_dir),
                prefix='.projeb_migbak_',
                suffix='.tmp',
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
            dst_conn = sqlite3.connect(str(tmp_path))
            try:
                conn.backup(dst_conn)
            finally:
                dst_conn.close()
            os.replace(str(tmp_path), str(backup_path))
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                _safe_unlink(tmp_path)
                if tmp_path.exists():
                    sys.stderr.write(
                        f"Warning: could not remove temp file {tmp_path}\n"
                    )

        sys.stderr.write(
            f"Pre-migration database backup created: {backup_path}\n"
        )
        return backup_path

    def _v1_schema_statements(self):
        """Return DDL statements for schema version 1."""
        return (
            """CREATE TABLE IF NOT EXISTS notebooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT,
                created_at TIMESTAMP NOT NULL,
                status TEXT DEFAULT 'active'
            );""",
            """CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notebook_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT,
                created_at TIMESTAMP NOT NULL,
                author TEXT,
                FOREIGN KEY (notebook_id) REFERENCES notebooks (id),
                UNIQUE(notebook_id, title)
            );""",
            """CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL,
                author TEXT,
                FOREIGN KEY (entry_id) REFERENCES entries (id)
            );""",
            """CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT
            );""",
            """CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                entry_id INTEGER,
                note_id INTEGER,
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY (entry_id) REFERENCES entries (id),
                FOREIGN KEY (note_id) REFERENCES notes (id),
                CHECK ((entry_id IS NOT NULL) != (note_id IS NOT NULL))
            );""",
            """CREATE TABLE IF NOT EXISTS entry_tags (
                entry_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                FOREIGN KEY (entry_id) REFERENCES entries (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (entry_id, tag_id)
            );""",
            """CREATE TABLE IF NOT EXISTS note_tags (
                note_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                FOREIGN KEY (note_id) REFERENCES notes (id),
                FOREIGN KEY (tag_id) REFERENCES tags (id),
                PRIMARY KEY (note_id, tag_id)
            );""",
            "CREATE INDEX IF NOT EXISTS idx_entries_notebook_id "
            "ON entries(notebook_id)",
            "CREATE INDEX IF NOT EXISTS idx_notes_entry_id "
            "ON notes(entry_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_entry_id "
            "ON attachments(entry_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_note_id "
            "ON attachments(note_id)",
            "CREATE INDEX IF NOT EXISTS idx_entry_tags_tag_id "
            "ON entry_tags(tag_id)",
            "CREATE INDEX IF NOT EXISTS idx_note_tags_tag_id "
            "ON note_tags(tag_id)",
        )

    def _migrate_v0_to_v1(self, conn):
        """Migrate a legacy v0 schema to v1 with enforced FKs and author."""
        existing = set(self._list_user_tables(conn))
        if conn.in_transaction:
            conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN")
            cur = conn.cursor()
            cur.execute(
                """CREATE TABLE IF NOT EXISTS notebooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT,
                    created_at TIMESTAMP NOT NULL,
                    status TEXT DEFAULT 'active'
                );"""
            )
            cur.execute(
                """CREATE TABLE IF NOT EXISTS tags (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT
                );"""
            )

            if 'entries' in existing:
                cols = {
                    r[1]
                    for r in cur.execute(
                        "PRAGMA table_info(entries)"
                    ).fetchall()
                }
                author_expr = "author" if 'author' in cols else "NULL"
                cur.execute(
                    """CREATE TABLE entries_v1 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        notebook_id INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        content TEXT,
                        created_at TIMESTAMP NOT NULL,
                        author TEXT,
                        FOREIGN KEY (notebook_id) REFERENCES notebooks (id),
                        UNIQUE(notebook_id, title)
                    );"""
                )
                cur.execute(
                    "INSERT INTO entries_v1"
                    "(id, notebook_id, title, content, created_at, author) "
                    "SELECT id, notebook_id, title, content, created_at, "
                    f"{author_expr} FROM entries"
                )
                cur.execute("DROP TABLE entries")
                cur.execute("ALTER TABLE entries_v1 RENAME TO entries")
            else:
                cur.execute(self._v1_schema_statements()[1])

            if 'notes' in existing:
                cols = {
                    r[1]
                    for r in cur.execute("PRAGMA table_info(notes)").fetchall()
                }
                author_expr = "author" if 'author' in cols else "NULL"
                cur.execute(
                    """CREATE TABLE notes_v1 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        entry_id INTEGER NOT NULL,
                        content TEXT NOT NULL,
                        created_at TIMESTAMP NOT NULL,
                        author TEXT,
                        FOREIGN KEY (entry_id) REFERENCES entries (id)
                    );"""
                )
                cur.execute(
                    "INSERT INTO notes_v1"
                    "(id, entry_id, content, created_at, author) "
                    "SELECT id, entry_id, content, created_at, "
                    f"{author_expr} FROM notes"
                )
                cur.execute("DROP TABLE notes")
                cur.execute("ALTER TABLE notes_v1 RENAME TO notes")
            else:
                cur.execute(self._v1_schema_statements()[2])

            if 'attachments' in existing:
                cur.execute(
                    """CREATE TABLE attachments_v1 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        original_name TEXT NOT NULL,
                        stored_name TEXT NOT NULL,
                        entry_id INTEGER,
                        note_id INTEGER,
                        created_at TIMESTAMP NOT NULL,
                        FOREIGN KEY (entry_id) REFERENCES entries (id),
                        FOREIGN KEY (note_id) REFERENCES notes (id),
                        CHECK ((entry_id IS NOT NULL) != (note_id IS NOT NULL))
                    );"""
                )
                cur.execute(
                    "INSERT INTO attachments_v1"
                    "(id, original_name, stored_name, entry_id, note_id, "
                    "created_at) "
                    "SELECT id, original_name, stored_name, entry_id, "
                    "note_id, created_at FROM attachments"
                )
                cur.execute("DROP TABLE attachments")
                cur.execute("ALTER TABLE attachments_v1 RENAME TO attachments")
            else:
                cur.execute(self._v1_schema_statements()[4])

            if 'entry_tags' in existing:
                cur.execute(
                    """CREATE TABLE entry_tags_v1 (
                        entry_id INTEGER NOT NULL,
                        tag_id INTEGER NOT NULL,
                        FOREIGN KEY (entry_id) REFERENCES entries (id),
                        FOREIGN KEY (tag_id) REFERENCES tags (id),
                        PRIMARY KEY (entry_id, tag_id)
                    );"""
                )
                cur.execute(
                    "INSERT INTO entry_tags_v1(entry_id, tag_id) "
                    "SELECT entry_id, tag_id FROM entry_tags"
                )
                cur.execute("DROP TABLE entry_tags")
                cur.execute("ALTER TABLE entry_tags_v1 RENAME TO entry_tags")
            else:
                cur.execute(self._v1_schema_statements()[5])

            if 'note_tags' in existing:
                cur.execute(
                    """CREATE TABLE note_tags_v1 (
                        note_id INTEGER NOT NULL,
                        tag_id INTEGER NOT NULL,
                        FOREIGN KEY (note_id) REFERENCES notes (id),
                        FOREIGN KEY (tag_id) REFERENCES tags (id),
                        PRIMARY KEY (note_id, tag_id)
                    );"""
                )
                cur.execute(
                    "INSERT INTO note_tags_v1(note_id, tag_id) "
                    "SELECT note_id, tag_id FROM note_tags"
                )
                cur.execute("DROP TABLE note_tags")
                cur.execute("ALTER TABLE note_tags_v1 RENAME TO note_tags")
            else:
                cur.execute(self._v1_schema_statements()[6])

            for stmt in self._v1_schema_statements()[7:]:
                cur.execute(stmt)

            fk_errors = cur.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                raise sqlite3.IntegrityError(
                    f"Post-migration foreign key check failed: {fk_errors}"
                )
            cur.execute("PRAGMA user_version = 1")
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    def _run_migrations(self, conn):
        """Run any pending schema migrations in version order."""
        current_version = self._get_user_version(conn)
        for target_ver, method_name in self._MIGRATIONS:
            if current_version < target_ver:
                getattr(self, method_name)(conn)
                current_version = self._get_user_version(conn)

    def create_database(self):
        """Create or migrate database tables to SCHEMA_VERSION."""
        conn = self.connect()
        if conn is None:
            sys.stderr.write("Error: Cannot create database connection.\n")
            return False

        current_version = self._get_user_version(conn)
        if current_version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {current_version} is newer than "
                f"supported version {SCHEMA_VERSION}; upgrade ProjEB"
            )

        existing_tables = self._list_user_tables(conn)
        if current_version < SCHEMA_VERSION and existing_tables:
            self._check_legacy_fk_integrity(conn)
            self._create_pre_migration_backup(
                conn, current_version, SCHEMA_VERSION
            )
            self._run_migrations(conn)
            return True

        try:
            c = conn.cursor()
            for stmt in self._v1_schema_statements():
                c.execute(stmt)
            if current_version < SCHEMA_VERSION:
                c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            return True
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error creating database tables: {e}\n")
            return False

    def create_notebook(self, name, description=""):
        """Create a new notebook."""
        if not _is_nonempty_str(name):
            sys.stderr.write(
                "Error creating notebook: Notebook name cannot be empty\n"
            )
            return None
        normalized_name = name.strip()
        sql = """INSERT INTO notebooks(name, description, created_at)
                 VALUES(?, ?, ?)"""
        conn = self.connect()
        if conn is None:
            return None
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM notebooks WHERE name = ? OR TRIM(name) = ?",
                (normalized_name, normalized_name),
            )
            if cur.fetchone() is not None:
                sys.stderr.write(
                    f"Error creating notebook: Notebook '{normalized_name}' "
                    "already exists\n"
                )
                return None
            cur.execute(sql, (normalized_name, description, _now()))
            notebook_id = cur.lastrowid
            conn.commit()
            return notebook_id
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error creating notebook: {e}\n")
            return None

    def get_notebooks(self):
        """Get all notebooks.

        Raises sqlite3.Error on connection or query failure.
        """
        sql = """SELECT id, name, description, created_at, status 
                 FROM notebooks ORDER BY created_at DESC"""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql)
        return cur.fetchall()

    def _store_attachment(self, cur, entry_id, note_id, file_path):
        """Copy an attachment into storage and insert its metadata row."""
        if self.attachments_dir is None:
            raise OSError("Attachments directory is not configured")
        src = Path(file_path)
        if not src.is_file():
            raise OSError(f"Attachment file not found: {file_path}")

        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        dest = None
        stored_name = None
        for _ in range(5):
            candidate_name = f"{uuid.uuid4()}{src.suffix}"
            candidate_path = self.attachments_dir / candidate_name
            try:
                with open(candidate_path, 'xb'):
                    pass
                dest = candidate_path
                stored_name = candidate_name
                break
            except FileExistsError:
                continue
        if dest is None:
            raise FileExistsError(
                "Could not allocate unique attachment filename"
            )

        try:
            shutil.copy2(str(src), str(dest))
        except OSError:
            _safe_unlink(dest)
            raise

        sql = """INSERT INTO attachments(original_name, stored_name, entry_id,
                 note_id, created_at) VALUES(?, ?, ?, ?, ?)"""
        try:
            cur.execute(
                sql, (src.name, stored_name, entry_id, note_id, _now())
            )
        except sqlite3.Error:
            _safe_unlink(dest)
            raise
        return dest

    def create_entry(
        self, notebook_id, title, content="", attachments=None, author=None
    ):
        """Create a new entry in an active notebook."""
        if not _is_nonempty_str(title):
            sys.stderr.write(
                "Error creating entry: Entry title cannot be empty\n"
            )
            return None
        try:
            normalized_author = _normalize_author(author)
        except ValueError as e:
            sys.stderr.write(f"Error creating entry: {e}\n")
            return None
        normalized_title = title.strip()
        sql = """INSERT INTO entries(
                     notebook_id, title, content, created_at, author
                 ) VALUES(?, ?, ?, ?, ?)"""
        conn = self.connect()
        if conn is None:
            return None
        copied_files = []
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT status FROM notebooks WHERE id = ?",
                (notebook_id,)
            )
            nb_row = cur.fetchone()
            if nb_row is None:
                sys.stderr.write(
                    f"Error creating entry: Notebook ID {notebook_id} "
                    "not found\n"
                )
                return None
            if nb_row[0] != 'active':
                sys.stderr.write(
                    f"Error creating entry: Notebook ID {notebook_id} "
                    f"is {nb_row[0]}\n"
                )
                return None

            cur.execute(
                sql,
                (
                    notebook_id,
                    normalized_title,
                    content,
                    _now(),
                    normalized_author,
                ),
            )
            entry_id = cur.lastrowid

            if attachments:
                for attachment in attachments:
                    dest = self._store_attachment(
                        cur, entry_id, None, attachment
                    )
                    copied_files.append(dest)

            conn.commit()
            return entry_id
        except (sqlite3.Error, OSError) as e:
            if conn.in_transaction:
                conn.rollback()
            for dest in copied_files:
                _safe_unlink(dest)
            sys.stderr.write(f"Error creating entry: {e}\n")
            return None

    def add_attachment(self, entry_id, note_id, file_path):
        """Add an attachment to an entry or note."""
        conn = self.connect()
        if conn is None:
            return None
        dest = None
        try:
            cur = conn.cursor()
            dest = self._store_attachment(cur, entry_id, note_id, file_path)
            conn.commit()
            return dest.name
        except (sqlite3.Error, OSError) as e:
            if conn.in_transaction:
                conn.rollback()
            if dest is not None:
                _safe_unlink(dest)
            sys.stderr.write(f"Error adding attachment: {e}\n")
            return None

    def create_note(self, entry_id, content, attachments=None, author=None):
        """Create a new note for an entry in an active notebook."""
        try:
            normalized_author = _normalize_author(author)
        except ValueError as e:
            sys.stderr.write(f"Error creating note: {e}\n")
            return None
        sql = """INSERT INTO notes(entry_id, content, created_at, author)
                 VALUES(?, ?, ?, ?)"""
        conn = self.connect()
        if conn is None:
            return None
        copied_files = []
        try:
            cur = conn.cursor()
            cur.execute(
                """SELECT n.status FROM entries e
                   JOIN notebooks n ON e.notebook_id = n.id
                   WHERE e.id = ?""",
                (entry_id,)
            )
            parent = cur.fetchone()
            if parent is None:
                sys.stderr.write(
                    f"Error creating note: Entry ID {entry_id} not found\n"
                )
                return None
            if parent[0] != 'active':
                sys.stderr.write(
                    f"Error creating note: Entry ID {entry_id} belongs to an "
                    f"{parent[0]} notebook\n"
                )
                return None

            cur.execute(
                sql, (entry_id, content, _now(), normalized_author)
            )
            note_id = cur.lastrowid

            if attachments:
                for attachment in attachments:
                    dest = self._store_attachment(
                        cur, None, note_id, attachment
                    )
                    copied_files.append(dest)

            conn.commit()
            return note_id
        except (sqlite3.Error, OSError) as e:
            if conn.in_transaction:
                conn.rollback()
            for dest in copied_files:
                _safe_unlink(dest)
            sys.stderr.write(f"Error creating note: {e}\n")
            return None

    # Matches the exact stored name first, then legacy names stored with
    # leading/trailing whitespace (written before names were trimmed).
    _TAG_BY_NAME_SQL = """SELECT {cols} FROM tags
                          WHERE name = ? OR TRIM(name) = ?
                          ORDER BY (name = ?) DESC, id LIMIT 1"""

    def create_tag(self, name, description=""):
        """Create a tag or return the existing tag ID if it already exists."""
        if name is None:
            return None
        normalized_name = name.strip()
        if not normalized_name:
            return None
        sql_get = self._TAG_BY_NAME_SQL.format(cols="id")
        params = (normalized_name,) * 3
        sql_insert = """INSERT OR IGNORE INTO tags(name, description)
                        VALUES(?, ?)"""
        conn = self.connect()
        if conn is None:
            return None
        try:
            cur = conn.cursor()
            cur.execute(sql_get, params)
            existing = cur.fetchone()
            if existing:
                return existing[0]
            # OR IGNORE + re-select tolerates a concurrent writer
            cur.execute(sql_insert, (normalized_name, description))
            conn.commit()
            cur.execute(sql_get, params)
            created = cur.fetchone()
            return created[0] if created else None
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error creating tag: {e}\n")
            return None

    def _add_link(self, table, owner_col, owner_table, owner_id, tag_id):
        """Link a tag to an entry/note; True only if the link exists after.

        Returns False if the owner or tag does not exist (no orphan rows).
        Re-linking an existing link is a successful no-op.
        """
        if owner_id is None or tag_id is None:
            return False
        sql_insert = ("INSERT OR IGNORE INTO {t}({o}, tag_id) "
                      "SELECT x.id, g.id FROM {ot} x, tags g "
                      "WHERE x.id = ? AND g.id = ?").format(
                          t=table, o=owner_col, ot=owner_table)
        sql_check = "SELECT 1 FROM {t} WHERE {o} = ? AND tag_id = ?".format(
            t=table, o=owner_col)
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute(sql_insert, (owner_id, tag_id))
            conn.commit()
            cur.execute(sql_check, (owner_id, tag_id))
            return cur.fetchone() is not None
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error adding tag link: {e}\n")
            return False

    def add_tag_to_entry(self, entry_id, tag_id):
        """Add a tag to an entry (idempotent; False if entry/tag missing)."""
        return self._add_link("entry_tags", "entry_id", "entries",
                              entry_id, tag_id)

    def add_tag_to_note(self, note_id, tag_id):
        """Add a tag to a note (idempotent; False if note/tag missing)."""
        return self._add_link("note_tags", "note_id", "notes",
                              note_id, tag_id)

    def _remove_link(self, table, owner_col, owner_id, tag_id):
        """Remove a tag link from an entry or note; True if deleted."""
        if owner_id is None or tag_id is None:
            return False
        sql = "DELETE FROM {t} WHERE {o} = ? AND tag_id = ?".format(
            t=table, o=owner_col
        )
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute(sql, (owner_id, tag_id))
            removed = cur.rowcount > 0
            conn.commit()
            return removed
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error removing tag link: {e}\n")
            return False

    def remove_tag_from_entry(self, entry_id, tag_id):
        """Remove a tag link from an entry; False if not linked."""
        return self._remove_link("entry_tags", "entry_id", entry_id, tag_id)

    def remove_tag_from_note(self, note_id, tag_id):
        """Remove a tag link from a note; False if not linked."""
        return self._remove_link("note_tags", "note_id", note_id, tag_id)

    def get_tags(self):
        """Get all tags.

        Raises sqlite3.Error on connection or query failure.
        """
        sql = """SELECT id, name, description 
                 FROM tags 
                 ORDER BY name"""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql)
        return cur.fetchall()

    def get_entry_tags(self, entry_id):
        """Get all tags for an entry."""
        sql = """SELECT t.id, t.name, t.description 
                 FROM tags t
                 JOIN entry_tags et ON t.id = et.tag_id
                 WHERE et.entry_id = ?
                 ORDER BY t.name"""
        conn = self.connect()
        if conn is None:
            return []
        try:
            cur = conn.cursor()
            cur.execute(sql, (entry_id,))
            return cur.fetchall()
        except sqlite3.Error as e:
            sys.stderr.write(f"Error getting entry tags: {e}\n")
            return []

    def get_note_tags(self, note_id):
        """Get all tags for a note."""
        sql = """SELECT t.id, t.name, t.description 
                 FROM tags t
                 JOIN note_tags nt ON t.id = nt.tag_id
                 WHERE nt.note_id = ?
                 ORDER BY t.name"""
        conn = self.connect()
        if conn is None:
            return []
        try:
            cur = conn.cursor()
            cur.execute(sql, (note_id,))
            return cur.fetchall()
        except sqlite3.Error as e:
            sys.stderr.write(f"Error getting note tags: {e}\n")
            return []

    def get_entries(self, notebook_id=None, tag_id=None):
        """Get entries with optional filters.

        Raises sqlite3.Error on connection or query failure.
        """
        if notebook_id is not None and tag_id is not None:
            sql = """SELECT DISTINCT e.* FROM entries e
                     JOIN entry_tags et ON e.id = et.entry_id
                     WHERE e.notebook_id = ? AND et.tag_id = ?
                     ORDER BY e.created_at DESC"""
            params = (notebook_id, tag_id)
        elif notebook_id is not None:
            sql = """SELECT * FROM entries
                     WHERE notebook_id = ?
                     ORDER BY created_at DESC"""
            params = (notebook_id,)
        elif tag_id is not None:
            sql = """SELECT DISTINCT e.* FROM entries e
                     JOIN entry_tags et ON e.id = et.entry_id
                     WHERE et.tag_id = ?
                     ORDER BY e.created_at DESC"""
            params = (tag_id,)
        else:
            sql = "SELECT * FROM entries ORDER BY created_at DESC"
            params = ()

        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()

    def get_notes(self, entry_id):
        """Get all notes for an entry.

        Raises sqlite3.Error on connection or query failure.
        """
        sql = """SELECT * FROM notes
                 WHERE entry_id = ?
                 ORDER BY created_at DESC"""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql, (entry_id,))
        return cur.fetchall()

    def search(self, query, tag_id=None):
        """Search entries and notes by content with optional tag filter.

        Raises sqlite3.Error on connection or query failure.
        """
        if not isinstance(query, str):
            raise ValueError("Search query must be a string")
        pattern = f"%{_escape_like(query)}%"
        if tag_id is not None:
            sql = """SELECT id, notebook_id, title, content, created_at,
                            item_type, entry_id, author
                     FROM (
                         SELECT DISTINCT e.id AS id,
                                e.notebook_id AS notebook_id,
                                e.title AS title,
                                e.content AS content,
                                e.created_at AS created_at,
                                'entry' AS item_type,
                                e.id AS entry_id,
                                e.author AS author
                         FROM entries e
                         JOIN entry_tags et ON e.id = et.entry_id
                         WHERE (
                             e.title LIKE ? ESCAPE '\\'
                             OR e.content LIKE ? ESCAPE '\\'
                         )
                         AND et.tag_id = ?
                         UNION ALL
                         SELECT DISTINCT n.id AS id,
                                e.notebook_id AS notebook_id,
                                e.title AS title,
                                n.content AS content,
                                n.created_at AS created_at,
                                'note' AS item_type,
                                n.entry_id AS entry_id,
                                n.author AS author
                         FROM notes n
                         JOIN entries e ON n.entry_id = e.id
                         JOIN note_tags nt ON n.id = nt.note_id
                         WHERE n.content LIKE ? ESCAPE '\\'
                         AND nt.tag_id = ?
                     )
                     ORDER BY created_at DESC, item_type ASC, id DESC"""
            params = (pattern, pattern, tag_id, pattern, tag_id)
        else:
            sql = """SELECT id, notebook_id, title, content, created_at,
                            item_type, entry_id, author
                     FROM (
                         SELECT e.id AS id,
                                e.notebook_id AS notebook_id,
                                e.title AS title,
                                e.content AS content,
                                e.created_at AS created_at,
                                'entry' AS item_type,
                                e.id AS entry_id,
                                e.author AS author
                         FROM entries e
                         WHERE e.title LIKE ? ESCAPE '\\'
                         OR e.content LIKE ? ESCAPE '\\'
                         UNION ALL
                         SELECT n.id AS id,
                                e.notebook_id AS notebook_id,
                                e.title AS title,
                                n.content AS content,
                                n.created_at AS created_at,
                                'note' AS item_type,
                                n.entry_id AS entry_id,
                                n.author AS author
                         FROM notes n
                         JOIN entries e ON n.entry_id = e.id
                         WHERE n.content LIKE ? ESCAPE '\\'
                     )
                     ORDER BY created_at DESC, item_type ASC, id DESC"""
            params = (pattern, pattern, pattern)

        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()

    def merge_tags(self, old_tag_ids, new_tag_name):
        """Merge multiple tags into a NEW tag.

        Fails (returns None) if any source tag is missing or if a tag named
        new_tag_name already exists. Source tag descriptions are preserved by
        concatenating them into the new tag's description.
        """
        if not old_tag_ids or new_tag_name is None:
            return None
        normalized_new_name = new_tag_name.strip()
        if not normalized_new_name:
            return None
        unique_old_ids = list(dict.fromkeys(old_tag_ids))

        conn = self.connect()
        if conn is None:
            return None
        try:
            cur = conn.cursor()

            # Verify all source tags exist and collect their descriptions
            placeholders = ','.join('?' * len(unique_old_ids))
            cur.execute(
                "SELECT id, description FROM tags WHERE id IN ({})".format(
                    placeholders),
                unique_old_ids
            )
            rows = cur.fetchall()
            if len(rows) != len(unique_old_ids):
                return None

            # Refuse to merge into an existing tag (backward compatible)
            cur.execute(self._TAG_BY_NAME_SQL.format(cols="id"),
                        (normalized_new_name,) * 3)
            if cur.fetchone():
                sys.stderr.write(
                    f"Error merging tags: tag '{normalized_new_name}' "
                    "already exists\n"
                )
                return None

            # Preserve source descriptions on the new tag
            descriptions = []
            for row in rows:
                if row[1] and row[1] not in descriptions:
                    descriptions.append(row[1])
            cur.execute(
                "INSERT INTO tags (name, description) VALUES (?, ?)",
                (normalized_new_name, "; ".join(descriptions))
            )
            new_tag_id = cur.lastrowid

            # Update entry tags
            cur.execute("""
                INSERT OR IGNORE INTO entry_tags (entry_id, tag_id)
                SELECT DISTINCT entry_id, ? 
                FROM entry_tags 
                WHERE tag_id IN ({})
            """.format(placeholders),
            (new_tag_id, *unique_old_ids))

            # Update note tags
            cur.execute("""
                INSERT OR IGNORE INTO note_tags (note_id, tag_id)
                SELECT DISTINCT note_id, ? 
                FROM note_tags 
                WHERE tag_id IN ({})
            """.format(placeholders),
            (new_tag_id, *unique_old_ids))

            # Delete old tag links and tags (links now live on the new tag)
            for table, column in (("entry_tags", "tag_id"),
                                  ("note_tags", "tag_id"),
                                  ("tags", "id")):
                cur.execute(
                    "DELETE FROM {} WHERE {} IN ({})".format(
                        table, column, placeholders),
                    unique_old_ids
                )

            conn.commit()
            return new_tag_id
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error merging tags: {e}\n")
            return None

    def update_notebook_status(self, notebook_id, status):
        """Update notebook status ('active' or 'archived')."""
        if notebook_id is None or status not in ('active', 'archived'):
            return False
        sql = """UPDATE notebooks 
                 SET status = ?
                 WHERE id = ?"""
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute(sql, (status, notebook_id))
            updated = cur.rowcount > 0
            conn.commit()
            return updated
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error updating notebook status: {e}\n")
            return False

    def rename_notebook(self, notebook_id, new_name):
        """Rename a notebook; False if missing, blank, or already taken."""
        if notebook_id is None or not _is_nonempty_str(new_name):
            return False
        normalized_name = new_name.strip()
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM notebooks WHERE name = ? OR TRIM(name) = ?",
                (normalized_name, normalized_name)
            )
            if cur.fetchone() is not None:
                return False
            cur.execute(
                "UPDATE notebooks SET name = ? WHERE id = ?",
                (normalized_name, notebook_id)
            )
            updated = cur.rowcount > 0
            conn.commit()
            return updated
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error renaming notebook: {e}\n")
            return False

    def rename_tag(self, tag_id, new_name):
        """Rename a tag; False if missing, blank, or name already exists."""
        if tag_id is None or not _is_nonempty_str(new_name):
            return False
        normalized_name = new_name.strip()
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute(
                self._TAG_BY_NAME_SQL.format(cols="id"),
                (normalized_name,) * 3
            )
            if cur.fetchone() is not None:
                return False
            cur.execute(
                "UPDATE tags SET name = ? WHERE id = ?",
                (normalized_name, tag_id)
            )
            updated = cur.rowcount > 0
            conn.commit()
            return updated
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error renaming tag: {e}\n")
            return False

    def delete_tag(self, tag_id):
        """Delete a tag and its relationships; False if tag does not exist."""
        if tag_id is None:
            return False
        conn = self.connect()
        if conn is None:
            return False
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM entry_tags WHERE tag_id = ?", (tag_id,))
            cur.execute("DELETE FROM note_tags WHERE tag_id = ?", (tag_id,))
            cur.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            return deleted
        except sqlite3.Error as e:
            if conn.in_transaction:
                conn.rollback()
            sys.stderr.write(f"Error deleting tag: {e}\n")
            return False

    def get_notebook_by_name(self, name):
        """Get notebook by name (exact match preferred over trimmed).

        Raises sqlite3.Error on connection or query failure.
        """
        if not _is_nonempty_str(name):
            return None
        normalized = name.strip()
        sql = """SELECT * FROM notebooks
                 WHERE name = ? OR TRIM(name) = ?
                 ORDER BY CASE WHEN name = ? THEN 0 ELSE 1 END, id ASC"""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql, (normalized, normalized, normalized))
        return cur.fetchone()

    def get_notebook_by_id(self, notebook_id):
        """Get notebook by ID.

        Raises sqlite3.Error on connection or query failure.
        """
        if notebook_id is None:
            return None
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,))
        return cur.fetchone()

    def get_note_by_id(self, note_id):
        """Get note by ID.

        Raises sqlite3.Error on connection or query failure.
        """
        if note_id is None:
            return None
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute("SELECT * FROM notes WHERE id = ?", (note_id,))
        return cur.fetchone()

    def get_entry_by_title(self, notebook_id, title):
        """Get entry by title within a notebook.

        Raises sqlite3.Error on connection or query failure.
        """
        if notebook_id is None or not _is_nonempty_str(title):
            return None
        normalized = title.strip()
        sql = """SELECT * FROM entries
                 WHERE notebook_id = ?
                 AND (title = ? OR TRIM(title) = ?)
                 ORDER BY CASE WHEN title = ? THEN 0 ELSE 1 END, id ASC"""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(
            sql, (notebook_id, normalized, normalized, normalized)
        )
        return cur.fetchone()

    def get_entry_by_id(self, entry_id):
        """Get entry by ID.

        Raises sqlite3.Error on connection or query failure.
        """
        if entry_id is None:
            return None
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute("SELECT * FROM entries WHERE id = ?", (entry_id,))
        return cur.fetchone()

    def get_attachments(self, entry_id=None, note_id=None):
        """Get attachments for an entry or note.

        Raises ValueError if target is missing/ambiguous, or sqlite3.Error.
        """
        if (entry_id is None) == (note_id is None):
            raise ValueError("Specify exactly one of entry_id or note_id")
        if entry_id is not None:
            sql = """SELECT * FROM attachments
                     WHERE entry_id = ?
                     ORDER BY created_at DESC"""
            params = (entry_id,)
        else:
            sql = """SELECT * FROM attachments
                     WHERE note_id = ?
                     ORDER BY created_at DESC"""
            params = (note_id,)

        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()

    def get_attachment_by_id(self, attachment_id):
        """Get a single attachment row by ID, or None if not found.

        Raises sqlite3.Error on connection or query failure.
        """
        if not _is_int(attachment_id):
            return None
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM attachments WHERE id = ?",
            (attachment_id,),
        )
        return cur.fetchone()

    def get_attachment_counts(self, entry_ids=None, note_ids=None):
        """Return {owner_id: count} for the given entry_ids or note_ids.

        Raises ValueError if target is missing/ambiguous, or sqlite3.Error.
        """
        if (entry_ids is None) == (note_ids is None):
            raise ValueError("Specify exactly one of entry_ids or note_ids")
        if entry_ids is not None:
            col = 'entry_id'
            ids = list(dict.fromkeys(entry_ids))
        else:
            col = 'note_id'
            ids = list(dict.fromkeys(note_ids))
        if not ids:
            return {}
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        counts = {}
        chunk_size = 500
        for start in range(0, len(ids), chunk_size):
            chunk = ids[start:start + chunk_size]
            placeholders = ', '.join('?' for _ in chunk)
            sql = (
                f"SELECT {col}, COUNT(*) FROM attachments "
                f"WHERE {col} IN ({placeholders}) GROUP BY {col}"
            )
            cur.execute(sql, tuple(chunk))
            for owner_id, count in cur.fetchall():
                counts[owner_id] = count
        return counts

    def get_tag_by_name(self, name):
        """Get tag by name."""
        if name is None:
            return None
        normalized_name = name.strip()
        if not normalized_name:
            return None
        sql = self._TAG_BY_NAME_SQL.format(cols="*")
        conn = self.connect()
        if conn is None:
            return None
        try:
            cur = conn.cursor()
            cur.execute(sql, (normalized_name,) * 3)
            return cur.fetchone()
        except sqlite3.Error as e:
            sys.stderr.write(f"Error getting tag: {e}\n")
            return None

    def get_tag_by_id(self, tag_id):
        """Get tag by ID."""
        if tag_id is None:
            return None
        sql = """SELECT * FROM tags
                 WHERE id = ?"""
        conn = self.connect()
        if conn is None:
            return None
        try:
            cur = conn.cursor()
            cur.execute(sql, (tag_id,))
            return cur.fetchone()
        except sqlite3.Error as e:
            sys.stderr.write(f"Error getting tag: {e}\n")
            return None

    def get_export_data(self):
        """Return all database tables with deterministic primary-key order."""
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        cur = conn.cursor()
        cur.execute(
            "SELECT id, name, description, created_at, status "
            "FROM notebooks ORDER BY id ASC"
        )
        notebooks = cur.fetchall()
        cur.execute(
            "SELECT id, notebook_id, title, content, created_at, author "
            "FROM entries ORDER BY id ASC"
        )
        entries = cur.fetchall()
        cur.execute(
            "SELECT id, entry_id, content, created_at, author "
            "FROM notes ORDER BY id ASC"
        )
        notes = cur.fetchall()
        cur.execute(
            "SELECT id, name, description FROM tags ORDER BY id ASC"
        )
        tags = cur.fetchall()
        cur.execute(
            "SELECT entry_id, tag_id FROM entry_tags "
            "ORDER BY entry_id ASC, tag_id ASC"
        )
        entry_tags = cur.fetchall()
        cur.execute(
            "SELECT note_id, tag_id FROM note_tags "
            "ORDER BY note_id ASC, tag_id ASC"
        )
        note_tags = cur.fetchall()
        cur.execute(
            "SELECT id, original_name, stored_name, entry_id, note_id, "
            "created_at FROM attachments ORDER BY id ASC"
        )
        attachments = cur.fetchall()
        return {
            'notebooks': notebooks,
            'entries': entries,
            'notes': notes,
            'tags': tags,
            'entry_tags': entry_tags,
            'note_tags': note_tags,
            'attachments': attachments,
        }

    def import_records(self, data):
        """Validate and atomically import records with payload-only FK maps."""
        normalized = _validate_import_payload(data)
        conn = self.connect()
        if conn is None:
            raise sqlite3.Error("Cannot connect to database")
        try:
            cur = conn.cursor()

            notebook_map = {}
            for old_id, name, desc, created_at, status in (
                normalized['notebooks']
            ):
                cur.execute(
                    "SELECT id FROM notebooks "
                    "WHERE name = ? OR TRIM(name) = ? "
                    "ORDER BY CASE WHEN name = ? THEN 0 ELSE 1 END, id ASC",
                    (name, name, name),
                )
                existing = cur.fetchone()
                if existing:
                    notebook_map[old_id] = existing[0]
                else:
                    cur.execute(
                        "INSERT INTO notebooks(name, description, created_at, "
                        "status) VALUES(?, ?, ?, ?)",
                        (name, desc, created_at, status)
                    )
                    notebook_map[old_id] = cur.lastrowid

            entry_map = {}
            skipped_entries = 0
            for old_id, old_nb_id, title, content, created_at, author in (
                normalized['entries']
            ):
                new_nb_id = notebook_map[old_nb_id]
                cur.execute(
                    "SELECT id FROM entries WHERE notebook_id = ? "
                    "AND (title = ? OR TRIM(title) = ?)",
                    (new_nb_id, title, title),
                )
                if cur.fetchone() is None:
                    cur.execute(
                        "INSERT INTO entries(notebook_id, title, content, "
                        "created_at, author) VALUES(?, ?, ?, ?, ?)",
                        (new_nb_id, title, content, created_at, author)
                    )
                    entry_map[old_id] = cur.lastrowid
                else:
                    skipped_entries += 1

            note_map = {}
            skipped_notes = 0
            for old_id, old_entry_id, content, created_at, author in (
                normalized['notes']
            ):
                new_entry_id = entry_map.get(old_entry_id)
                if new_entry_id is not None:
                    cur.execute(
                        "INSERT INTO notes(entry_id, content, created_at, "
                        "author) VALUES(?, ?, ?, ?)",
                        (new_entry_id, content, created_at, author)
                    )
                    note_map[old_id] = cur.lastrowid
                else:
                    skipped_notes += 1

            tag_map = {}
            sql_get_tag = self._TAG_BY_NAME_SQL.format(cols="id")
            for old_id, name, desc in normalized['tags']:
                trimmed = name.strip()
                cur.execute(sql_get_tag, (trimmed,) * 3)
                existing = cur.fetchone()
                if existing:
                    tag_map[old_id] = existing[0]
                else:
                    cur.execute(
                        "INSERT INTO tags(name, description) VALUES(?, ?)",
                        (trimmed, desc)
                    )
                    tag_map[old_id] = cur.lastrowid

            for old_entry_id, old_tag_id in normalized['entry_tags']:
                new_entry_id = entry_map.get(old_entry_id)
                new_tag_id = tag_map.get(old_tag_id)
                if new_entry_id is not None and new_tag_id is not None:
                    cur.execute(
                        "INSERT OR IGNORE INTO entry_tags(entry_id, tag_id) "
                        "VALUES(?, ?)",
                        (new_entry_id, new_tag_id)
                    )

            for old_note_id, old_tag_id in normalized['note_tags']:
                new_note_id = note_map.get(old_note_id)
                new_tag_id = tag_map.get(old_tag_id)
                if new_note_id is not None and new_tag_id is not None:
                    cur.execute(
                        "INSERT OR IGNORE INTO note_tags(note_id, tag_id) "
                        "VALUES(?, ?)",
                        (new_note_id, new_tag_id)
                    )

            skipped_attachments = 0
            for (
                _, orig, stored, old_entry_id, old_note_id, created_at
            ) in normalized['attachments']:
                if old_entry_id is not None:
                    new_entry_id = entry_map.get(old_entry_id)
                    if new_entry_id is None:
                        skipped_attachments += 1
                        continue
                    new_note_id = None
                else:
                    new_note_id = note_map.get(old_note_id)
                    if new_note_id is None:
                        skipped_attachments += 1
                        continue
                    new_entry_id = None
                cur.execute(
                    "INSERT INTO attachments(original_name, stored_name, "
                    "entry_id, note_id, created_at) VALUES(?, ?, ?, ?, ?)",
                    (orig, stored, new_entry_id, new_note_id, created_at)
                )

            conn.commit()
            return {
                'skipped_entries': skipped_entries,
                'skipped_notes': skipped_notes,
                'skipped_attachments': skipped_attachments,
            }
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise

    def close(self):
        """Close the database connection idempotently."""
        conn = getattr(self, 'conn', None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self.conn = None

    def __enter__(self):
        """Enter runtime context and ensure connection is established."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit runtime context and close the database connection."""
        self.close()
        return False

    def __del__(self):
        """Ensure the database connection is closed upon garbage collection."""
        try:
            self.close()
        except Exception:
            pass