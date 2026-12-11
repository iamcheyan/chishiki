"""Stable standalone recovery entry point. Import before application modules."""
import contextlib
import errno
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


def _is_link(path):
    """Reject symlinks and Windows junctions/other reparse points."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & 0x400)


def _sync_dir(path):
    # Windows cannot fsync directories via os.open.
    if os.name == 'nt':
        if _is_link(path) or not path.is_dir():
            raise UpdateError('invalid directory')
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    try:
        try:
            os.fsync(fd)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, getattr(errno, 'ENOTSUP', errno.EINVAL)):
                raise
    finally:
        os.close(fd)


def _open_lock(path):
    if os.name != 'nt':
        if not hasattr(os, 'O_NOFOLLOW'):
            raise UpdateError('safe lock opening is unavailable')
        return os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000 | 0x40000000, 0x1 | 0x2 | 0x4,
                    None, 4, 0x00200000, None)  # OPEN_ALWAYS, OPEN_REPARSE_POINT
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        class AttributeTagInfo(ctypes.Structure):
            _fields_ = [('attributes', wintypes.DWORD), ('tag', wintypes.DWORD)]
        info = AttributeTagInfo()
        get_info = kernel.GetFileInformationByHandleEx
        get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        if not get_info(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & 0x400:
            raise UpdateError('invalid update lock')
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise


@contextlib.contextmanager
def _root_lock(root):
    fd = _open_lock(root / LOCKFILE)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise UpdateError('invalid update lock')
        try:
            if os.name == 'nt':
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise UpdateError('update already running') from exc
        yield
    finally:
        os.close(fd)


def valid_name(name):
    return (isinstance(name, str) and bool(re.fullmatch(r'(?:bin|web)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?', name))
            and name.lower() not in ('bin/app.py', 'bin/template_update_bootstrap.py')
            and all(not re.fullmatch(r'(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])', part.split('.')[0])
                    for part in name.split('/')))


def _target(root, name, allow_missing=False):
    if name != MANIFEST and not valid_name(name):
        raise UpdateError('transaction path rejected')
    parts = Path(name).parts
    path = root
    for index, part in enumerate(parts):
        path = path / part
        if _is_link(path):
            raise UpdateError('symlink rejected: ' + name)
        if index < len(parts) - 1 and path.exists() and not path.is_dir():
            raise UpdateError('template parent is not a directory: ' + name)
    if not path.is_file() and not (allow_missing and not path.exists()):
        raise UpdateError('template missing or invalid: ' + name)
    return path


def _write_file(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), mode)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
        f.flush()
        if hasattr(os, 'fchmod'):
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
    if _is_link(txn) or not txn.is_dir():
        raise UpdateError('invalid transaction directory')
    journal = txn / 'journal.json'
    if _is_link(journal):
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
    if _is_link(txn):
        raise UpdateError('transaction symlink rejected')
    if not txn.exists():
        return 'none'
    if not txn.is_dir():
        raise UpdateError('invalid transaction directory')
    journal = txn / 'journal.json'
    if _is_link(journal):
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
        if (len(names) != len({name.lower() for name in names}) or MANIFEST not in names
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
        if entry['old'] is not None and (_is_link(backup) or not backup.is_file() or digest(backup.read_bytes()) != entry['old']):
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