import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
PEB_PY = REPO_ROOT / 'peb.py'
if not PEB_PY.is_file():
    raise FileNotFoundError(f'peb.py not found at {PEB_PY}')
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from peb import ProjEB
from database import parse_timestamp


def parse_ts(ts):
    """Parse a stored UTC or legacy ISO-8601 timestamp."""
    try:
        return parse_timestamp(ts)
    except ValueError as exc:
        raise AssertionError(f"Unexpected timestamp format: {ts!r}") from exc


class Args:
    """Mock namespace for ProjEB controller methods."""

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
        self.file = None
        self.backup_file = None
        self.author = None
        self.supersedes = None
        self.backfill_checksums = False
        self.source_entry_id = None
        self.target_entry_id = None
        self.link_type = None
        for key, value in kwargs.items():
            setattr(self, key, value)


def write_ini(
    path,
    db_file='a.db',
    att_dir='att',
    bak_dir='bak',
    exp_dir='exp',
    skip=None,
):
    """Write a 4-section INI file, optionally omitting one option."""
    lines = []
    for section, option, value in (
        ('database', 'file', db_file),
        ('attachments', 'dir', att_dir),
        ('backup', 'dir', bak_dir),
        ('export', 'dir', exp_dir),
    ):
        lines.append(f'[{section}]')
        if (section, option) != skip:
            lines.append(f'{option} = {value}')
    path = Path(path)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


class ProjEBTestCase(unittest.TestCase):
    """Isolated TemporaryDirectory fixture for in-process ProjEB tests."""

    def setUp(self):
        self._orig_cfg = os.environ.get('PROJEB_CONFIG')
        self._tmp = tempfile.TemporaryDirectory(prefix='projeb_test_')
        self.base_dir = Path(self._tmp.name)
        self.db_file = self.base_dir / 'test.db'
        self.dirs = {
            k: self.base_dir / k for k in ('attachments', 'backups', 'exports')
        }
        self.config_path = write_ini(
            self.base_dir / 'test_config.ini',
            db_file=str(self.db_file),
            att_dir=str(self.dirs['attachments']),
            bak_dir=str(self.dirs['backups']),
            exp_dir=str(self.dirs['exports']),
        )
        os.environ['PROJEB_CONFIG'] = str(self.config_path)
        self.peb = ProjEB(api_mode=True)

    def tearDown(self):
        try:
            if getattr(self, 'peb', None) and getattr(self.peb, 'db', None):
                self.peb.db.close()
                self.peb = None
        finally:
            if self._orig_cfg is None:
                os.environ.pop('PROJEB_CONFIG', None)
            else:
                os.environ['PROJEB_CONFIG'] = self._orig_cfg
            self._tmp.cleanup()

    def make_notebook(self, name='NB', description='d'):
        """Create a notebook and fail loudly if setup fails."""
        res = self.peb.create_notebook(
            Args(name=name, description=description)
        )
        self.assertIsNotNone(res.get('data'), f'Setup notebook failed: {res}')
        return res['data']['id']

    def make_entry(
        self,
        notebook_id=None,
        notebook=None,
        title='Entry',
        content='body',
        **kwargs,
    ):
        """Create an entry and fail loudly if setup fails."""
        res = self.peb.create_entry(
            Args(
                notebook_id=notebook_id,
                notebook=notebook,
                title=title,
                content=content,
                **kwargs,
            )
        )
        self.assertIsNotNone(res.get('data'), f'Setup entry failed: {res}')
        return res['data']['id']

    def make_note(self, entry_id=None, content='note', **kwargs):
        """Create a note and fail loudly if setup fails."""
        res = self.peb.create_note(
            Args(entry_id=entry_id, content=content, **kwargs)
        )
        self.assertIsNotNone(res.get('data'), f'Setup note failed: {res}')
        return res['data']['id']

    def make_file(self, rel_path, content='payload'):
        """Create a fixture file inside base_dir and return its Path."""
        path = self.base_dir / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding='utf-8')
        return path

    def assert_ok(self, res, msg_substr=None):
        """Assert API response succeeded and optionally match message."""
        self.assertIsNotNone(res.get('data'), f'Expected success, got: {res}')
        if msg_substr is not None:
            self.assertIn(msg_substr, res['message'])
        return res['data']

    def assert_fail(self, res, msg_substr=None):
        """Assert API response failed and optionally match message."""
        self.assertIsNone(res.get('data'), f'Expected failure, got: {res}')
        if msg_substr is not None:
            self.assertIn(msg_substr, res['message'])
        return res['message']


class ProjEBCLITestCase(unittest.TestCase):
    """Isolated TemporaryDirectory fixture for subprocess CLI tests."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='projeb_cli_')
        self.base_dir = Path(self._tmp.name)
        self.db_file = self.base_dir / 'cli.db'
        self.dirs = {
            k: self.base_dir / k for k in ('attachments', 'backups', 'exports')
        }
        self.config_path = write_ini(
            self.base_dir / 'cli_config.ini',
            db_file=str(self.db_file),
            att_dir=str(self.dirs['attachments']),
            bak_dir=str(self.dirs['backups']),
            exp_dir=str(self.dirs['exports']),
        )
        self.env = os.environ.copy()
        self.env['PROJEB_CONFIG'] = str(self.config_path)

    def tearDown(self):
        self._tmp.cleanup()

    def run_peb(self, *cli_args, env=None, cwd=None, expect_rc=None,
                timeout=15):
        """Run peb.py in a subprocess and optionally assert return code."""
        proc = subprocess.run(
            [sys.executable, str(PEB_PY), *cli_args],
            cwd=str(cwd or REPO_ROOT),
            env=env if env is not None else self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if expect_rc is not None:
            self.assertEqual(
                proc.returncode,
                expect_rc,
                f'cmd={cli_args!r} rc={proc.returncode}\n'
                f'stdout={proc.stdout!r}\nstderr={proc.stderr!r}',
            )
        return proc

    def assert_api_json(self, proc, expected_rc):
        """Assert --api subprocess exit code and JSON envelope."""
        self.assertEqual(
            proc.returncode,
            expected_rc,
            f'rc={proc.returncode} stdout={proc.stdout!r} '
            f'stderr={proc.stderr!r}',
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(list(payload.keys()), ['data', 'message'])
        if expected_rc == 0:
            self.assertIsNotNone(payload['data'])
        else:
            self.assertIsNone(payload['data'])
        return payload
