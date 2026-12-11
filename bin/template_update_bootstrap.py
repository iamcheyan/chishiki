"""Stable standalone recovery entry point. Import before application modules."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import threading

class UpdateError(Exception):
    pass

def digest(data):
    return hashlib.sha256(data).hexdigest()

LOCK = threading.Lock()
# Fixed paths are intentionally independent of the modules being updated.
BASELINE = frozenset(('bin/chishiki_app.py', 'bin/template_update.py', 'bin/build_search_index.py', 'bin/mdrender.py', 'web/index.html', 'web/app.css', 'web/js/app.js', 'web/js/editor.js', 'web/js/gallery.js', 'web/js/git.js', 'web/js/health.js', 'web/js/search.js', 'web/js/tree.js', 'web/js/ui.js', 'web/js/viewer.js'))

# A transaction lives on the same filesystem as every target. Its journal is
# durable before the first replacement; backups remain intact until commit.
TXN = '.chishiki-update-transaction'
LOCKFILE = '.chishiki-update.lock'
MANIFEST = 'bin/.template-manifest.json'


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _root_lock(root):
    fd = os.open(root / LOCKFILE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UpdateError('invalid update lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError('update already running') from exc
        yield
    finally:
        os.close(fd)


def valid_name(name):
    return (isinstance(name, str) and bool(re.fullmatch(r'(?:bin|web)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?', name))
            and name not in ('bin/app.py', 'bin/template_update_bootstrap.py'))


def _target(root, name, allow_missing=False):
    if name != MANIFEST and not valid_name(name):
        raise UpdateError('transaction path rejected')
    parts = Path(name).parts
    path = root
    for index, part in enumerate(parts):
        path = path / part
        if path.is_symlink():
            raise UpdateError('symlink rejected: ' + name)
        if index < len(parts) - 1 and path.exists() and not path.is_dir():
            raise UpdateError('template parent is not a directory: ' + name)
    if not path.is_file() and not (allow_missing and not path.exists()):
        raise UpdateError('template missing or invalid: ' + name)
    return path


def _write_file(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())


def _journal(txn, record):
    temp = txn / 'journal.new'
    if temp.exists() or temp.is_symlink():
        temp.unlink()
    _write_file(temp, json.dumps(record, sort_keys=True).encode())
    os.replace(temp, txn / 'journal.json')
    _sync_dir(txn)


def _cleanup(root, txn):
    if txn.is_symlink() or not txn.is_dir():
        raise UpdateError('invalid transaction directory')
    journal = txn / 'journal.json'
    if journal.is_symlink():
        raise UpdateError('transaction journal symlink rejected')
    if journal.exists():
        journal.unlink()
        _sync_dir(txn)
    shutil.rmtree(txn)
    _sync_dir(root)


def recover(root):
    """Roll back an interrupted update, or finish cleanup after commit."""
    root = Path(root).resolve()
    if not LOCK.acquire(blocking=False):
        raise UpdateError('update already running')
    try:
        with _root_lock(root):
            return _recover(root)
    finally:
        LOCK.release()


def _recover(root):
    txn = root / TXN
    if txn.is_symlink():
        raise UpdateError('transaction symlink rejected')
    if not txn.exists():
        return 'none'
    if not txn.is_dir():
        raise UpdateError('invalid transaction directory')
    journal = txn / 'journal.json'
    if journal.is_symlink():
        raise UpdateError('transaction journal symlink rejected')
    if not journal.exists():
        # No durable journal means replacements cannot have started.
        _cleanup(root, txn)
        return 'preparing'
    try:
        record = json.loads(journal.read_bytes())
        state = record['state']
        entries = record['entries']
        if state not in ('prepared', 'committed') or not isinstance(entries, list):
            raise ValueError('invalid state')
        names = [e['name'] for e in entries]
        if (len(names) != len(set(names)) or MANIFEST not in names
                or any(name != MANIFEST and not valid_name(name) for name in names)):
            raise ValueError('invalid file list')
        for entry in entries:
            if ((entry['new'] is None and entry['old'] is None)
                    or (entry['new'] is not None and (not isinstance(entry['new'], str) or not re.fullmatch(r'[0-9a-f]{64}', entry['new'])))
                    or (entry['old'] is not None and (not isinstance(entry['old'], str) or not re.fullmatch(r'[0-9a-f]{64}', entry['old'])))):
                raise ValueError('invalid digest')
            if type(entry['mode']) is not int or not 0 <= entry['mode'] <= 0o777:
                raise ValueError('invalid mode')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UpdateError('invalid transaction journal; backups retained') from exc
    if state == 'committed':
        for entry in entries:
            try:
                target = _target(root, entry['name'], allow_missing=entry['new'] is None)
                valid = (digest(target.read_bytes()) if target.exists() else None) == entry['new']
            except (OSError, UpdateError):
                valid = False
            if not valid:
                raise UpdateError('committed update is damaged or modified; backups retained: ' + entry['name'])
        _cleanup(root, txn)
        return 'committed'
    # Check all targets and backups before changing anything. This also protects
    # edits made after a crash from being overwritten during recovery.
    for i, entry in enumerate(entries):
        target = _target(root, entry['name'], allow_missing=entry['old'] is None or entry['new'] is None)
        backup = txn / ('backup-' + str(i))
        if entry['old'] is not None and (backup.is_symlink() or not backup.is_file() or digest(backup.read_bytes()) != entry['old']):
            raise UpdateError('invalid transaction backup; backups retained')
        current = digest(target.read_bytes()) if target.exists() else None
        if current not in (entry['old'], entry['new']):
            raise UpdateError('recovery conflict; local changes retained: ' + entry['name'])
    for i, entry in enumerate(entries):
        target = _target(root, entry['name'], allow_missing=entry['old'] is None or entry['new'] is None)
        current = digest(target.read_bytes()) if target.exists() else None
        if current == entry['old']:
            continue
        if current != entry['new']:
            raise UpdateError('recovery conflict; local changes retained: ' + entry['name'])
        if entry['old'] is None:
            target.unlink()
            _sync_dir(target.parent)
            continue
        temp = txn / ('restore-' + str(i))
        if temp.exists() or temp.is_symlink():
            temp.unlink()
        _write_file(temp, (txn / ('backup-' + str(i))).read_bytes(), entry['mode'])
        os.replace(temp, target)
        _sync_dir(target.parent)
    _cleanup(root, txn)
    return 'rolled_back'