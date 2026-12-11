"""Update only known upstream application files, preserving local edits and data."""
import hashlib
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
    _root_lock, _recover, recover, _target, _write_file, _sync_dir, _journal, _cleanup, _is_link, valid_name)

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
    for name in (*BASELINE, MANIFEST):
        try:
            path = Path(root) / name
            hashes[name] = digest(path.read_bytes()) if not path.is_symlink() else None
        except OSError:
            hashes[name] = None
    return hashes


def restart_required(root, started):
    return startup_hashes(root) != started


def check(root, download=fetch):
    """Compare trusted upstream metadata with the installed manifest, without writes."""
    root = Path(root).resolve()
    if not LOCK.acquire(blocking=False):
        raise UpdateError('update already running')
    try:
        with _root_lock(root):
            path = root / MANIFEST
            if _is_link(path) or _is_link(path.parent):
                raise UpdateError('manifest symlink rejected')
            try:
                installed = validate_upstream_manifest(path.read_bytes())
                sha = json.loads(download(UPSTREAM))['sha']
                if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha):
                    raise UpdateError('invalid upstream revision')
                upstream = validate_upstream_manifest(download(RAW.format(sha, MANIFEST)))
            except UpdateError:
                raise
            except Exception as exc:
                raise UpdateError('update check failed') from exc
            return {'revision': sha, 'available': installed != upstream}
    finally:
        LOCK.release()


def update(root, docs_dir, download=fetch, expected_revision=None, progress=None):
    root, docs_dir = Path(root).resolve(), Path(docs_dir).resolve()
    for internal in (root / TXN, root / LOCKFILE, root / MANIFEST):
        if internal == docs_dir or docs_dir in internal.parents or internal in docs_dir.parents:
            raise UpdateError('update metadata overlaps documents')
    if not LOCK.acquire(blocking=False):
        raise UpdateError('update already running')
    try:
        with _root_lock(root):
            _recover(root)
            return _update(root, docs_dir, download, expected_revision, progress)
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
        if (len(hashes) > 256 or len({name.lower() for name in hashes if isinstance(name, str)}) != len(hashes) or 'bin/chishiki_app.py' not in hashes
                or 'bin/template_update.py' not in hashes and 'bin/template_update.py' in BASELINE
                or any(not valid_name(name) for name in hashes)):
            raise UpdateError('upstream template file list invalid; manual upgrade required')
        return hashes
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError('upstream template manifest missing or invalid; manual upgrade required') from exc


def _update(root, docs_dir, download, expected_revision=None, progress=None):
    report = progress or (lambda **kwargs: None)
    report(phase='validating', completed=0, total=None)
    # Refuse symlinks anywhere in a target path, including final files.
    manifest_path = root / 'bin' / '.template-manifest.json'
    if _is_link(manifest_path) or _is_link(manifest_path.parent):
        raise UpdateError('manifest symlink rejected')
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        hashes = manifest['hashes']
        if (not isinstance(hashes, dict) or len(hashes) > 256 or len({name.lower() for name in hashes if isinstance(name, str)}) != len(hashes) or 'bin/chishiki_app.py' not in hashes
                or any(not valid_name(k) or not isinstance(v, str) or not re.fullmatch(r'[0-9a-f]{64}', v) for k, v in hashes.items())):
            raise ValueError('invalid hashes')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UpdateError('installed template manifest missing or invalid') from exc
    originals = {}
    for name, expected in hashes.items():
        path = root / name
        if path == docs_dir or docs_dir in path.parents or path in docs_dir.parents:
            raise UpdateError('template overlaps documents: ' + name)
        for part in (path, *list(path.parents)[:len(path.relative_to(root).parts)-1]):
            if _is_link(part):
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
        if expected_revision is not None and sha != expected_revision:
            raise UpdateError('upstream revision changed; check again')
        upstream_hashes = validate_upstream_manifest(download(RAW.format(sha, 'bin/.template-manifest.json')))
        names = set(upstream_hashes) | set(hashes)
        lower_names = {name.lower() for name in names}
        if len(lower_names) != len(names) or any('/'.join(name.split('/')[:i]).lower() in lower_names
               for name in names for i in range(1, len(name.split('/')))):
            raise UpdateError('template file and directory conflict; manual upgrade required')
        for name in upstream_hashes.keys() - hashes.keys():
            path = root / name
            if path == docs_dir or docs_dir in path.parents or path in docs_dir.parents:
                raise UpdateError('template overlaps documents: ' + name)
            path = _target(root, name, allow_missing=True)
            if path.exists():
                raise UpdateError('new template conflicts with existing file: ' + name)
            originals[name] = None
        files = {}
        report(phase='downloading', completed=0, total=len(upstream_hashes))
        for name in upstream_hashes:
            files[name] = download(RAW.format(sha, name))
            report(phase='downloading', completed=len(files), total=len(upstream_hashes))
        if any(digest(data) != upstream_hashes[name] for name, data in files.items()):
            raise UpdateError('upstream template does not match its manifest; manual upgrade required')
        if b'/api/update' not in files['bin/chishiki_app.py'] or b'import template_update' not in files['bin/chishiki_app.py']:
            raise UpdateError('upstream does not yet support template updates')
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError('upstream download failed') from exc
    # Avoid rewriting unchanged templates and an unnecessary service restart.
    if set(files) == set(originals) and all(files[name] == originals[name] for name in files):
        return {'revision': sha, 'updated': [], 'restart_required': False}
    # Manifest is generated locally, never accepted from upstream.
    manifest_name = 'bin/.template-manifest.json'
    originals[manifest_name] = manifest_bytes
    files[manifest_name] = (json.dumps({'revision': sha, 'hashes': {n: digest(data) for n, data in files.items()}}, sort_keys=True, indent=2) + '\n').encode()
    for name in hashes.keys() - upstream_hashes.keys():
        files[name] = None
    report(phase='installing', completed=0, total=None)
    _transaction(root, files, originals)
    return {'revision': sha, 'updated': list(dict.fromkeys((*upstream_hashes, *hashes))), 'restart_required': True}

def _transaction(root, files, originals):
    txn = root / TXN
    entries = []
    for name in files:
        old = originals[name]
        target = _target(root, name, allow_missing=old is None)
        ancestor = target.parent if old is None else target
        while not ancestor.exists():
            ancestor = ancestor.parent
        if ancestor.stat().st_dev != root.stat().st_dev:
            raise UpdateError('template on different filesystem: ' + name)
        entries.append({'name': name, 'old': digest(old) if old is not None else None,
                        'new': digest(files[name]) if files[name] is not None else None, 'mode': target.stat().st_mode & 0o777 if old is not None else 0o644})
    try:
        txn.mkdir(mode=0o700)
        _sync_dir(root)
        for i, entry in enumerate(entries):
            name = entry['name']
            if originals[name] is not None:
                _write_file(txn / ('backup-' + str(i)), originals[name], entry['mode'])
            if files[name] is not None:
                _write_file(txn / ('stage-' + str(i)), files[name], entry['mode'])
        _sync_dir(txn)
        record = {'state': 'prepared', 'entries': entries}
        _journal(txn, record)
        for i, entry in enumerate(entries):
            target = _target(root, entry['name'], allow_missing=entry['old'] is None)
            if entry['old'] is None:
                parent = root
                for part in Path(entry['name']).parts[:-1]:
                    parent = parent / part
                    if not parent.exists():
                        parent.mkdir()
                        _sync_dir(parent.parent)
                    if _is_link(parent) or not parent.is_dir() or parent.stat().st_dev != root.stat().st_dev:
                        raise UpdateError('invalid template directory: ' + entry['name'])
                target = _target(root, entry['name'], allow_missing=True)
                os.link(txn / ('stage-' + str(i)), target)
                (txn / ('stage-' + str(i))).unlink()
            else:
                if digest(target.read_bytes()) != entry['old']:
                    raise UpdateError('template changed during update: ' + entry['name'])
                if entry['new'] is None:
                    target.unlink()
                else:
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
