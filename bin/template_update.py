"""Update only known upstream application files, preserving local edits and data."""
import hashlib
import fcntl
import json
import os
import contextlib
import shutil
import stat
from pathlib import Path
import re
import tempfile
import threading
from urllib.request import HTTPRedirectHandler, Request, build_opener

UPSTREAM = "https://api.github.com/repos/iamcheyan/chishiki/commits/master"
RAW = "https://raw.githubusercontent.com/iamcheyan/chishiki/{}/{}"
# Hashes of the initial supported upstream template, commit 9510d06.
BASELINE = {
    'bin/chishiki_app.py': '',
    'bin/template_update.py': '',
    'bin/build_search_index.py': 'fde91c7b90c2f4774921038ac39260fc2ad6f60600019c562af516dd9e233a83',
    'bin/mdrender.py': '2ea71dab8b726c6e43cb612448b4388afdc0fb3832bd574cd53357cbc16f5580',
    'web/index.html': '568285db54bb09cef95901a019a8214b58e0341ba4585d28ccf5c89567fce916',
    'web/app.css': 'd49580a210d2a703b41f915d9dd37ab7ca8e760c0d7a1a1c90424bcf66d8f44a',
    'web/js/app.js': '2539cd71b85f6f6fd09ad241bf906d48031e5cf40bcb6f2afca6a5c821a13b61',
    'web/js/editor.js': 'fd25db2cb700745e4be46219580db7d6e136cb7e399a97f1cebd630723e28586',
    'web/js/gallery.js': '3be6c4cbcbbfbea9598f13c2ef0a4eefd130ad846417cc53651b2bde147e996a',
    'web/js/git.js': '9400a5c01c7ae30b64de434eac74511e36d782bde38e993d9b7d09cff135cc22',
    'web/js/health.js': '7b649b2d3bb5edea9316e471207a6c0c43bbcb483ae6f869a649c88bc9fcd327',
    'web/js/search.js': '91d232c6a51c82d33cf15d9cb5b2a7ddfeb82206418025b71222d3bde92e2c39',
    'web/js/tree.js': 'a845cfc01b5bd46934558bab6b06a6b96f4c57172aa3c985ed93b30ed360394c',
    'web/js/ui.js': 'a9333e650b4a49ac90c941300376a4738d0c1bfe0c4963ca1f4ccb6d99e09256',
    'web/js/viewer.js': 'b070bb7abb73cf4560e599aad43f9b1718eab7736c605c36d5da8a3ee73d19d4',
}

from template_update_bootstrap import (UpdateError, LOCK, TXN, LOCKFILE, MANIFEST,
    _root_lock, _recover, recover, _target, _write_file, _sync_dir, _journal, _cleanup)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise UpdateError('upstream redirect rejected')

def fetch(url):
    # No request-controlled URL, redirects, proxies, or unbounded responses.
    from urllib.request import ProxyHandler
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(url, headers={'User-Agent': 'chishiki-updater'}), timeout=15) as response:
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise UpdateError('upstream file too large')
        return data

def digest(data):
    return hashlib.sha256(data).hexdigest()

def startup_hashes(root):
    """Capture the template files visible to this process at startup."""
    hashes = {}
    for name in BASELINE:
        try:
            path = Path(root) / name
            hashes[name] = digest(path.read_bytes()) if not path.is_symlink() else None
        except OSError:
            hashes[name] = None
    return hashes


def restart_required(root, started):
    return startup_hashes(root) != started


def update(root, docs_dir, download=fetch):
    root, docs_dir = Path(root).resolve(), Path(docs_dir).resolve()
    for internal in (root / TXN, root / LOCKFILE, root / MANIFEST):
        if internal == docs_dir or docs_dir in internal.parents or internal in docs_dir.parents:
            raise UpdateError('update metadata overlaps documents')
    if not LOCK.acquire(blocking=False):
        raise UpdateError('update already running')
    try:
        with _root_lock(root):
            _recover(root)
            return _update(root, docs_dir, download)
    finally:
        LOCK.release()

def validate_upstream_manifest(data):
    try:
        manifest = json.loads(data)
        hashes = manifest['hashes']
        if not isinstance(hashes, dict) or any(
            not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value)
            for value in hashes.values()
        ):
            raise ValueError('invalid hashes')
        if set(hashes) != set(BASELINE):
            raise UpdateError('upstream template file list changed; manual upgrade required')
        return hashes
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError('upstream template manifest missing or invalid; manual upgrade required') from exc


def _update(root, docs_dir, download):
    # Refuse symlinks anywhere in a target path, including final files.
    manifest_path = root / 'bin' / '.template-manifest.json'
    if manifest_path.is_symlink() or manifest_path.parent.is_symlink():
        raise UpdateError('manifest symlink rejected')
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        hashes = manifest['hashes']
        if set(hashes) != set(BASELINE) or any(not isinstance(v, str) or not re.fullmatch(r'[0-9a-f]{64}', v) for v in hashes.values()):
            raise ValueError('invalid hashes')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UpdateError('installed template manifest missing or invalid') from exc
    originals = {}
    for name, expected in hashes.items():
        path = root / name
        if path == docs_dir or docs_dir in path.parents or path in docs_dir.parents:
            raise UpdateError('template overlaps documents: ' + name)
        for part in (path, *list(path.parents)[:len(path.relative_to(root).parts)-1]):
            if part.is_symlink():
                raise UpdateError('symlink rejected: ' + name)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise UpdateError('template missing: ' + name) from exc
        if digest(data) != expected:
            raise UpdateError('locally modified template: ' + name)
        originals[name] = data
    try:
        sha = json.loads(download(UPSTREAM))['sha']
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha):
            raise UpdateError('invalid upstream revision')
        upstream_hashes = validate_upstream_manifest(download(RAW.format(sha, 'bin/.template-manifest.json')))
        files = {name: download(RAW.format(sha, name)) for name in BASELINE}
        if any(digest(data) != upstream_hashes[name] for name, data in files.items()):
            raise UpdateError('upstream template does not match its manifest; manual upgrade required')
        if b'/api/update' not in files['bin/chishiki_app.py'] or b'import template_update' not in files['bin/chishiki_app.py']:
            raise UpdateError('upstream does not yet support template updates')
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError('upstream download failed') from exc
    # Avoid rewriting unchanged templates and an unnecessary service restart.
    if all(files[name] == originals[name] for name in files):
        return {'revision': sha, 'updated': [], 'restart_required': False}
    # Manifest is generated locally, never accepted from upstream.
    manifest_name = 'bin/.template-manifest.json'
    originals[manifest_name] = manifest_bytes
    files[manifest_name] = (json.dumps({'revision': sha, 'hashes': {n: digest(data) for n, data in files.items()}}, sort_keys=True, indent=2) + '\n').encode()
    _transaction(root, files, originals)
    return {'revision': sha, 'updated': list(BASELINE), 'restart_required': True}

def _transaction(root, files, originals):
    txn = root / TXN
    entries = []
    for name in files:
        target = _target(root, name)
        if target.stat().st_dev != root.stat().st_dev:
            raise UpdateError('template on different filesystem: ' + name)
        entries.append({'name': name, 'old': digest(originals[name]),
                        'new': digest(files[name]), 'mode': target.stat().st_mode & 0o777})
    try:
        txn.mkdir(mode=0o700)
        _sync_dir(root)
        for i, entry in enumerate(entries):
            name = entry['name']
            _write_file(txn / ('backup-' + str(i)), originals[name], entry['mode'])
            _write_file(txn / ('stage-' + str(i)), files[name], entry['mode'])
        _sync_dir(txn)
        record = {'state': 'prepared', 'entries': entries}
        _journal(txn, record)
        for i, entry in enumerate(entries):
            target = _target(root, entry['name'])
            if digest(target.read_bytes()) != entry['old']:
                raise UpdateError('template changed during update: ' + entry['name'])
            os.replace(txn / ('stage-' + str(i)), target)
            _sync_dir(target.parent)
        record['state'] = 'committed'
        _journal(txn, record)
        _cleanup(root, txn)
    except Exception as exc:
        try:
            recovered = _recover(root)
        except Exception as recovery_exc:
            raise UpdateError('update failed; recovery required: ' + str(recovery_exc)) from exc
        if recovered == 'committed':
            return
        raise UpdateError('update failed; changes rolled back') from exc
