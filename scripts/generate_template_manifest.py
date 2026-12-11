#!/usr/bin/env python3
"""Generate or check the release template manifest from the working tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / 'bin' / '.template-manifest.json'
# Only explicitly reviewed bin templates are distributed by the updater.
# Add or remove entries here when the managed bin templates change.
BIN_TEMPLATES = (
    'bin/build_search_index.py',
    'bin/chishiki_app.py',
    'bin/mdrender.py',
    'bin/template_update.py',
)
NAME = re.compile(r'(?:bin|web)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?\Z')
EXCLUDED = {'bin/app.py', 'bin/template_update_bootstrap.py'}


def collect():
    names = list(BIN_TEMPLATES)
    web = ROOT / 'web'
    if web.is_symlink() or not web.is_dir():
        raise ValueError('web must be a real directory')
    for directory, dirs, files in os.walk(web, followlinks=False):
        for entry in dirs + files:
            path = Path(directory) / entry
            if path.is_symlink():
                raise ValueError(f'symlink rejected: {path.relative_to(ROOT)}')
        names.extend((Path(directory) / name).relative_to(ROOT).as_posix() for name in files)
    if len(names) != len(set(names)) or len(names) > 256:
        raise ValueError('duplicate template paths or more than 256 templates')
    hashes = {}
    for name in sorted(names):
        if not NAME.fullmatch(name) or name in EXCLUDED:
            raise ValueError(f'invalid template path: {name}')
        path = ROOT / name
        if any((ROOT.joinpath(*path.relative_to(ROOT).parts[:i])).is_symlink()
               for i in range(1, len(path.relative_to(ROOT).parts) + 1)) or not path.is_file():
            raise ValueError(f'template missing, not a regular file, or symlink: {name}')
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='check without writing')
    args = parser.parse_args()
    try:
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if not isinstance(manifest, dict) or not isinstance(manifest.get('hashes'), dict):
            raise ValueError('manifest must be an object with a hashes object')
        hashes = collect()
        if args.check:
            old = manifest['hashes']
            missing = sorted(hashes.keys() - old.keys())
            extra = sorted(old.keys() - hashes.keys())
            changed = sorted(name for name in hashes.keys() & old.keys() if hashes[name] != old[name])
            if missing or extra or changed:
                for label, names in (('missing from manifest', missing), ('no longer managed', extra), ('hash mismatch', changed)):
                    for name in names:
                        print(f'{label}: {name}', file=sys.stderr)
                return 1
            print('Template manifest is consistent.')
        else:
            manifest['hashes'] = hashes
            MANIFEST.write_text(json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
            print(f'Updated {MANIFEST.relative_to(ROOT)} ({len(hashes)} files).')
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(f'manifest error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
