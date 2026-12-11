import hashlib
import http.client
import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import template_update as updater
import template_update_bootstrap as bootstrap


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # The updater resolves its root; Windows may canonicalize temp paths
        # (for example, short names or junctions), so fault injection must too.
        self.root = Path(self.tmp.name).resolve()
        self.docs = self.root / 'docs'
        self.docs.mkdir()
        (self.docs / 'README.md').write_text('private')
        (self.docs / '.git').mkdir()
        (self.docs / '.git' / 'config').write_text('private docs repo')
        (self.root / '.git').mkdir()
        (self.root / '.git' / 'config').write_text('private repo')
        self.original = {'bin/chishiki_app.py': b'import template_update\n# /api/update\n# old', 'web/index.html': b'old page', 'web/js/test.js': b'old script'}
        for name, data in self.original.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        self.baseline = {k: hashlib.sha256(v).hexdigest() for k, v in self.original.items()}
        self.patch = patch.object(updater, 'BASELINE', self.baseline)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        bootstrap_patch = patch.object(bootstrap, 'BASELINE', self.baseline)
        bootstrap_patch.start()
        self.addCleanup(bootstrap_patch.stop)
        (self.root / 'bin/.template-manifest.json').write_text(json.dumps({'hashes': self.baseline}))

    def download(self, url):
        if url == updater.UPSTREAM:
            return json.dumps({'sha': 'a' * 40}).encode()
        if url.endswith('bin/.template-manifest.json'):
            files = {'bin/chishiki_app.py': b'import template_update\n# /api/update', 'web/index.html': b'new page', 'web/js/test.js': b'new script'}
            return json.dumps({'hashes': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}).encode()
        if url.endswith('bin/chishiki_app.py'):
            return b'import template_update\n# /api/update'
        return b'new script' if url.endswith('web/js/test.js') else b'new page'

    def test_check_is_read_only_and_confirmed_revision_cannot_change(self):
        before = (self.root / updater.MANIFEST).read_bytes()
        result = updater.check(self.root, self.download)
        self.assertTrue(result['available'])
        self.assertEqual((self.root / updater.MANIFEST).read_bytes(), before)
        with self.assertRaisesRegex(updater.UpdateError, 'revision changed'):
            updater.update(self.root, self.docs, self.download, expected_revision='b' * 40)
        self.assertEqual((self.root / updater.MANIFEST).read_bytes(), before)
        self.assertFalse((self.root / updater.TXN).exists())
        phases = []
        updater.update(self.root, self.docs, self.download, expected_revision=result['revision'],
                       progress=lambda **state: phases.append(state))
        self.assertIn({'phase': 'downloading', 'completed': 3, 'total': 3}, phases)
        self.assertEqual(phases[-1]['phase'], 'installing')
        self.assertFalse(updater.check(self.root, self.download)['available'])

    def test_process_lock_rejects_concurrent_recovery(self):
        code = ('import sys; from pathlib import Path; '
                'from template_update_bootstrap import recover; '
                'recover(Path(sys.argv[1]))')
        with bootstrap._root_lock(self.root):
            result = subprocess.run([sys.executable, '-c', code, str(self.root)],
                                    cwd=Path(__file__).parent, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('update already running', result.stderr)
        self.assertEqual(bootstrap.recover(self.root), 'none')

    def test_lock_symlink_rejected(self):
        victim = self.root / 'victim'
        victim.write_bytes(b'untouched')
        try:
            (self.root / bootstrap.LOCKFILE).symlink_to(victim)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        with self.assertRaises((OSError, bootstrap.UpdateError)):
            bootstrap.recover(self.root)
        self.assertEqual(victim.read_bytes(), b'untouched')

    def test_windows_reserved_and_case_colliding_names_rejected(self):
        for name in ('web/CON.js', 'web/nul/file.js', 'bin/APP.py', 'web/lpt1.txt'):
            with self.subTest(name=name):
                self.assertFalse(bootstrap.valid_name(name))
        hashes = dict(self.baseline, **{'web/INDEX.html': 'a' * 64})
        with self.assertRaises(updater.UpdateError):
            updater.validate_upstream_manifest(json.dumps({'hashes': hashes}).encode())

    def test_upstream_manifest_validates_dynamic_paths(self):
        hashes = dict(self.baseline, **{'bin/new_module.py': 'a' * 64})
        self.assertEqual(updater.validate_upstream_manifest(json.dumps({'hashes': hashes}).encode()), hashes)
        for name in ('../escape', 'docs/note.md', 'bin/app.py', 'web/.git/config', 'web//evil.js'):
            with self.subTest(name=name), self.assertRaises(updater.UpdateError):
                updater.validate_upstream_manifest(json.dumps({'hashes': {**hashes, name: 'a' * 64}}).encode())

    def download_with_new_file(self, url):
        if url.endswith('bin/.template-manifest.json'):
            manifest = json.loads(self.download(url))
            manifest['hashes']['web/js/new.js'] = updater.digest(b'new file')
            return json.dumps(manifest).encode()
        if url.endswith('web/js/new.js'):
            return b'new file'
        return self.download(url)

    def download_nested(self, url):
        name = 'web/new/deep/file.js'
        if url.endswith('bin/.template-manifest.json'):
            manifest = json.loads(self.download(url))
            manifest['hashes'][name] = updater.digest(b'nested file')
            return json.dumps(manifest).encode()
        if url.endswith(name):
            return b'nested file'
        return self.download(url)

    def test_new_nested_file_and_repeated_update(self):
        updater.update(self.root, self.docs, self.download_nested)
        self.assertEqual((self.root / 'web/new/deep/file.js').read_bytes(), b'nested file')
        self.assertFalse(updater.update(self.root, self.docs, self.download_nested)['restart_required'])
        self.assertEqual((self.docs / 'README.md').read_text(), 'private')
        self.assertEqual((self.docs / '.git/config').read_text(), 'private docs repo')

    def test_nested_interruption_before_and_after_creation(self):
        for after_creation in (False, True):
            with self.subTest(after_creation=after_creation):
                original = updater.os.link
                def crash(src, dst, **kwargs):
                    if Path(dst) == self.root / 'web/new/deep/file.js':
                        if after_creation:
                            original(src, dst, **kwargs)
                        raise KeyboardInterrupt()
                    return original(src, dst, **kwargs)
                with patch.object(updater.os, 'link', side_effect=crash):
                    with self.assertRaises(KeyboardInterrupt):
                        updater.update(self.root, self.docs, self.download_nested)
                self.assertEqual(bootstrap.recover(self.root), 'rolled_back')
                self.assertFalse((self.root / 'web/new/deep/file.js').exists())
                for name, data in self.original.items():
                    self.assertEqual((self.root / name).read_bytes(), data)

    def test_nested_parent_conflicts_and_docs_overlap(self):
        parent = self.root / 'web/new'
        parent.write_text('user file')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, self.download_nested)
        self.assertEqual(parent.read_text(), 'user file')
        parent.unlink()
        try:
            parent.symlink_to(self.docs, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, self.download_nested)
        parent.unlink()
        with self.assertRaisesRegex(updater.UpdateError, 'overlaps documents'):
            updater.update(self.root, self.root / 'web/new', self.download_nested)
        self.assertFalse(parent.exists())

    def test_file_to_directory_migration_is_rejected(self):
        (self.root / 'web/js/old').write_bytes(b'old file')
        self.baseline['web/js/old'] = updater.digest(b'old file')
        (self.root / 'bin/.template-manifest.json').write_text(json.dumps({'hashes': self.baseline}))
        def download(url):
            if url.endswith('bin/.template-manifest.json'):
                manifest = json.loads(self.download_nested(url))
                manifest['hashes']['web/js/old/child.js'] = updater.digest(b'child')
                return json.dumps(manifest).encode()
            return self.download_nested(url)
        with self.assertRaisesRegex(updater.UpdateError, 'file and directory conflict'):
            updater.update(self.root, self.docs, download)
        self.assertEqual((self.root / 'web/js/old').read_bytes(), b'old file')
        self.assertFalse((self.root / updater.TXN).exists())

    def test_new_file_installed_and_repeat_update(self):
        result = updater.update(self.root, self.docs, self.download_with_new_file)
        self.assertIn('web/js/new.js', result['updated'])
        self.assertEqual((self.root / 'web/js/new.js').read_bytes(), b'new file')
        self.assertFalse(updater.update(self.root, self.docs, self.download_with_new_file)['restart_required'])
        updater.update(self.root, self.docs, self.download)
        self.assertFalse((self.root / 'web/js/new.js').exists())

    def test_new_file_conflict_and_documents_are_preserved(self):
        new = self.root / 'web/js/new.js'
        new.write_text('user file')
        with self.assertRaisesRegex(updater.UpdateError, 'conflicts'):
            updater.update(self.root, self.docs, self.download_with_new_file)
        self.assertEqual(new.read_text(), 'user file')
        new.unlink()
        with self.assertRaisesRegex(updater.UpdateError, 'overlaps documents'):
            updater.update(self.root, self.root / 'web/js', self.download_with_new_file)

    def test_deleted_file_recovers_after_interruption(self):
        updater.update(self.root, self.docs, self.download_with_new_file)
        # Deletions follow the manifest; crash during the committed journal write.
        original_journal = updater._journal
        def crash_commit(txn, record):
            if record['state'] == 'committed':
                raise KeyboardInterrupt()
            return original_journal(txn, record)
        with patch.object(updater, '_journal', side_effect=crash_commit):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download)
        self.assertFalse((self.root / 'web/js/new.js').exists())
        self.assertEqual(bootstrap.recover(self.root), 'rolled_back')
        self.assertEqual((self.root / 'web/js/new.js').read_bytes(), b'new file')
        (self.root / 'web/js/new.js').write_text('local edit')
        with self.assertRaisesRegex(updater.UpdateError, 'locally modified'):
            updater.update(self.root, self.docs, self.download)

    def test_new_file_is_removed_on_interrupted_transaction(self):
        replace = updater.os.replace
        def crash(src, dst):
            if Path(dst) == self.root / 'bin/.template-manifest.json':
                raise KeyboardInterrupt()
            return replace(src, dst)
        with patch.object(updater.os, 'replace', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download_with_new_file)
        self.assertTrue((self.root / 'web/js/new.js').exists())
        self.assertEqual(bootstrap.recover(self.root), 'rolled_back')
        self.assertFalse((self.root / 'web/js/new.js').exists())
        for name, data in self.original.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_interrupted_update_recovers_on_next_call(self):
        replace = updater.os.replace
        def crash(src, dst):
            if Path(dst) == self.root / 'web/js/test.js':
                raise KeyboardInterrupt()
            return replace(src, dst)
        with patch.object(updater.os, 'replace', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download)
        self.assertEqual(bootstrap.recover(self.root), 'rolled_back')
        for name, data in self.original.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertTrue(updater.update(self.root, self.docs, self.download)['restart_required'])

    def test_committed_transaction_cleanup_after_crash(self):
        with patch.object(updater, '_cleanup', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download)
        self.assertEqual(updater.recover(self.root), 'committed')
        self.assertEqual((self.root / 'web/index.html').read_bytes(), b'new page')
        self.assertFalse(updater.update(self.root, self.docs, self.download)['restart_required'])

    def test_launcher_recovers_committed_update_before_running_new_app(self):
        source = Path(__file__).parent
        shutil.copy(source / 'app.py', self.root / 'bin/app.py')
        bootstrap_source = (source / 'template_update_bootstrap.py').read_text()
        start = bootstrap_source.index('BASELINE = frozenset(')
        end = bootstrap_source.index('\n', start)
        (self.root / 'bin/template_update_bootstrap.py').write_text(
            bootstrap_source[:start] + 'BASELINE = frozenset(' + repr(tuple(self.baseline)) + ')' + bootstrap_source[end:])
        new_app = b'import template_update\n# /api/update\nfrom pathlib import Path\nassert not (Path(__file__).resolve().parent.parent / ".chishiki-update-transaction").exists()\nprint("new app started")\n'
        def download(url):
            if url == updater.UPSTREAM:
                return json.dumps({'sha': 'a' * 40}).encode()
            files = {'bin/chishiki_app.py': new_app, 'web/index.html': b'new page', 'web/js/test.js': b'new script'}
            if url.endswith('bin/.template-manifest.json'):
                return json.dumps({'hashes': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}).encode()
            return next(data for name, data in files.items() if url.endswith(name))
        shutil.copy(source / 'template_update.py', self.root / 'bin/template_update.py')
        with patch.object(updater, '_cleanup', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, download)
        result = subprocess.run([sys.executable, str(self.root / 'bin/app.py')], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('new app started', result.stdout)
        self.assertFalse((self.root / updater.TXN).exists())

    def test_committed_damage_keeps_recovery_material(self):
        with patch.object(updater, '_cleanup', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download)
        (self.root / 'web/index.html').write_text('external change')
        with self.assertRaisesRegex(updater.UpdateError, 'backups retained'):
            bootstrap.recover(self.root)
        self.assertEqual((self.root / 'web/index.html').read_text(), 'external change')
        self.assertTrue((self.root / updater.TXN / 'journal.json').exists())

    def test_recovery_preserves_post_crash_conflict(self):
        replace = updater.os.replace
        def crash(src, dst):
            if Path(dst) == self.root / 'web/js/test.js':
                raise KeyboardInterrupt()
            return replace(src, dst)
        with patch.object(updater.os, 'replace', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                updater.update(self.root, self.docs, self.download)
        (self.root / 'web/index.html').write_text('local edit')
        with self.assertRaisesRegex(updater.UpdateError, 'recovery conflict'):
            updater.update(self.root, self.docs, self.download)
        self.assertEqual((self.root / 'web/index.html').read_text(), 'local edit')
        self.assertTrue((self.root / updater.TXN).exists())

    def test_update_preserves_docs_and_repo(self):
        result = updater.update(self.root, self.docs, self.download)
        self.assertTrue(result['restart_required'])
        self.assertEqual((self.docs / 'README.md').read_text(), 'private')
        self.assertEqual((self.docs / '.git/config').read_text(), 'private docs repo')
        self.assertEqual((self.root / '.git/config').read_text(), 'private repo')
        self.assertEqual((self.root / 'web/index.html').read_bytes(), b'new page')
        updater.update(self.root, self.docs, self.download)
        (self.root / 'web/index.html').write_text('custom after update')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, self.download)

    def test_repeated_update_is_noop_and_keeps_user_data(self):
        updater.update(self.root, self.docs, self.download)
        result = updater.update(self.root, self.docs, self.download)
        self.assertFalse(result['restart_required'])
        self.assertEqual(result['updated'], [])
        self.assertEqual((self.docs / 'README.md').read_text(), 'private')
        self.assertEqual((self.root / '.git/config').read_text(), 'private repo')

    def test_local_change_and_symlink_rejected(self):
        page = self.root / 'web/index.html'
        page.write_text('custom')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, self.download)
        page.unlink()
        try:
            page.symlink_to(self.docs / 'README.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, self.download)
        self.assertEqual((self.docs / 'README.md').read_text(), 'private')

    def test_second_replace_failure_rolls_back(self):
        replace = updater.os.replace
        calls = 0
        def fail_once(src, dst):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('injected failure')
            return replace(src, dst)
        with patch.object(updater.os, 'replace', side_effect=fail_once):
            with self.assertRaises(updater.UpdateError):
                updater.update(self.root, self.docs, self.download)
        for name, data in self.original.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertEqual((self.docs / 'README.md').read_text(), 'private')

    def test_download_failure_changes_nothing(self):
        def fail(url):
            raise OSError('offline')
        with self.assertRaises(updater.UpdateError):
            updater.update(self.root, self.docs, fail)
        for name, data in self.original.items():
            self.assertEqual((self.root / name).read_bytes(), data)

class EndpointTests(unittest.TestCase):
    def test_javascript_module_mime_ignores_system_registry(self):
        import chishiki_app as app
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        self.addCleanup(conn.close)
        with patch.object(app.template_update, 'restart_required', return_value=False), \
             patch('mimetypes.guess_type', return_value=('text/plain', None)), \
             patch('mimetypes.guess_file_type', return_value=('text/plain', None), create=True):
            conn.request('GET', '/js/app.js?v=31')
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader('Content-Type'), 'text/javascript')

    def test_check_start_progress_and_failure(self):
        import chishiki_app as app
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        self.addCleanup(conn.close)
        host = '127.0.0.1:' + str(server.server_port)
        headers = {'Host': host, 'Origin': 'http://' + host, 'Content-Type': 'application/json',
                   'X-Update-Token': app.UPDATE_TOKEN}
        def request(method, path, body=None, hdrs=None):
            conn.request(method, path, body, hdrs or headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def update(root, docs, expected_revision, progress):
            try:
                self.assertEqual(expected_revision, 'a' * 40)
                with updater.LOCK:
                    progress(phase='downloading', completed=1, total=3)
                    entered.set()
                    release.wait(3)
                raise updater.UpdateError('download failed')
            finally:
                finished.set()
        self.addCleanup(release.set)
        self.addCleanup(finished.wait, 4)
        with patch.object(app, 'UPDATE_STATE', {'state': 'idle', 'phase': None, 'completed': 0, 'total': None,
                                               'revision': None, 'available': None, 'error': None, 'restart_required': False}), \
             patch.object(app.Handler, 'allowed_origins', {('http', '127.0.0.1', server.server_port)}), \
             patch.object(updater, 'restart_required', return_value=False), \
             patch.object(updater, 'check', side_effect=[{'available': True, 'revision': 'b' * 40},
                                                         {'available': True, 'revision': 'a' * 40}]), \
             patch.object(updater, 'update', side_effect=update) as update_mock:
            confirmed = json.dumps({'confirm': True, 'revision': 'a' * 40})
            self.assertEqual(request('POST', '/api/update', confirmed)[0], 409)
            for body in ('{}', '{"confirm":true}', '{"confirm":true,"revision":null}',
                         '{"confirm":true,"revision":""}', '{"confirm":1,"revision":"a"}',
                         '{"confirm":true,"revision":"a","url":"https://evil"}'):
                self.assertEqual(request('POST', '/api/update', body)[0], 400)
            self.assertEqual(request('GET', '/api/update/check', hdrs={'Host': 'evil.example'})[0], 403)
            status, first = request('GET', '/api/update/check')
            self.assertEqual((status, first['revision']), (200, 'b' * 40))
            self.assertEqual(request('GET', '/api/update/check')[0], 200)
            stale = json.dumps({'confirm': True, 'revision': first['revision']})
            self.assertEqual(request('POST', '/api/update', stale)[0], 409)
            update_mock.assert_not_called()
            self.assertEqual(request('POST', '/api/update', confirmed)[0], 202)
            self.assertTrue(entered.wait(3))
            status, state = request('GET', '/api/update/progress')
            self.assertEqual((status, state['state'], state['completed'], state['total']), (200, 'running', 1, 3))
            self.assertEqual(request('GET', '/api/update/check')[0], 409)
            release.set()
            self.assertTrue(finished.wait(3))
            for _ in range(100):
                state = request('GET', '/api/update/progress')[1]
                if state['state'] == 'failed':
                    break
            self.assertEqual(state['error'], 'download failed')

    def test_worker_records_success_and_restart(self):
        import chishiki_app as app
        state = {'state': 'running'}
        result = {'revision': 'a' * 40, 'updated': ['web/index.html'], 'restart_required': True}
        with patch.object(app, 'UPDATE_STATE', state), patch.object(updater, 'update', return_value=result):
            app._run_update(Path('/tmp'), 'a' * 40)
        self.assertEqual(state['state'], 'completed')
        self.assertTrue(state['restart_required'])
        self.assertEqual(state['updated'], ['web/index.html'])

    def test_restart_barrier_and_status(self):
        import chishiki_app as app
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
        self.addCleanup(conn.close)
        allowed = {('http', '127.0.0.1', server.server_port)}
        with patch.object(app.Handler, 'allowed_origins', allowed), \
             patch.object(app.template_update, 'restart_required', return_value=True):
            for method, path in [('GET', '/'), ('GET', '/app.css'), ('GET', '/api/tree'), ('HEAD', '/app.css')]:
                conn.request(method, path)
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, 503, (method, path))
            conn.request('GET', '/api/update/status')
            response = conn.getresponse()
            self.assertTrue(json.loads(response.read())['restart_required'])
            conn.request('GET', '/api/update/progress')
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(json.loads(response.read())['restart_required'])
            conn.request('GET', '/api/update-token')
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(json.loads(response.read())['token'])
        with patch.object(app.template_update, 'restart_required', return_value=False):
            conn.request('GET', '/api/update/status')
            response = conn.getresponse()
            self.assertFalse(json.loads(response.read())['restart_required'])
            conn.request('GET', '/')
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 200)

    def test_update_authorization(self):
        import chishiki_app as app
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = '127.0.0.1:' + str(server.server_port)
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
        self.addCleanup(conn.close)
        def request(method, path, headers, body=None):
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        state = {'state': 'idle'}
        with patch.object(app, 'UPDATE_STATE', state), \
             patch.object(app.Handler, 'allowed_origins', {('https', 'kb.example', 443), ('http', '127.0.0.1', server.server_port)}), \
             patch.object(app.template_update, 'restart_required', return_value=False), \
             patch.object(app.template_update, 'check', return_value={'available': True, 'revision': 'a' * 40}), \
             patch.object(app, '_run_update') as run_update:
            for headers in ({'Host': 'evil.example'},
                            {'Host': host, 'Origin': 'http://evil.example'},
                            {'Host': host, 'Sec-Fetch-Site': 'cross-site'},
                            {'Host': 'kb.example', 'Origin': 'http://kb.example'}):
                self.assertEqual(request('GET', '/api/update-token', headers)[0], 403)
            status, payload = request('GET', '/api/update-token', {'Host': host})
            self.assertEqual(status, 200)
            token = payload['token']
            base = {'Host': host, 'Origin': 'http://' + host, 'Content-Type': 'application/json', 'X-Update-Token': token}
            for changes in ({'Host': 'evil.example', 'Origin': 'http://evil.example'},
                            {'Origin': 'https://evil.example'}, {'Origin': 'http://' + host + '/path'},
                            {'X-Update-Token': 'wrong'}, {'X-Update-Token': ''},
                            {'Sec-Fetch-Site': 'cross-site'}, {'Content-Type': 'text/plain'}):
                self.assertEqual(request('POST', '/api/update', {**base, **changes}, '{}')[0], 403)
            missing = dict(base)
            del missing['Origin']
            self.assertEqual(request('POST', '/api/update', missing, '{}')[0], 403)
            run_update.assert_not_called()
            self.assertEqual(request('POST', '/api/update', base, '{}')[0], 400)
            self.assertEqual(request('GET', '/api/update/check', base)[0], 200)
            confirmed = json.dumps({'confirm': True, 'revision': 'a' * 40})
            self.assertEqual(request('POST', '/api/update', base, confirmed)[0], 202)
            proxy = {'Host': 'kb.example', 'Origin': 'https://kb.example'}
            status, payload = request('GET', '/api/update-token', proxy)
            self.assertEqual(status, 200)
            state['state'] = 'checked'
            self.assertEqual(request('POST', '/api/update', {**proxy, 'Content-Type': 'application/json', 'X-Update-Token': payload['token']}, confirmed)[0], 202)
            self.assertEqual(run_update.call_count, 2)

if __name__ == '__main__':
    unittest.main()
