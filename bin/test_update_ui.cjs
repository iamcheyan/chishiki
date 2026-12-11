const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../web/js/app.js'), 'utf8');
const start = source.indexOf('async function updateRequest(');
const end = source.indexOf("$('#btn-sidebar-toggle')", start);
assert(start >= 0 && end > start);

async function run(fetchImpl) {
  const button = { disabled: false, addEventListener(_type, fn) { this.click = fn; } };
  const root = { children: [], appendChild(el) { this.children.push(el); el.parent = this; } };
  const dialogs = [];
  const context = {
    $, document: { createElement() { return { remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); } }; } },
    fetch: fetchImpl, AbortController, setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 20)), clearTimeout,
    showdialog: async options => { dialogs.push(options); return null; },
  };
  function $(selector) { return selector === '#btn-update' ? button : root; }
  vm.runInNewContext(source.slice(start, end), context);
  const promise = button.click({ currentTarget: button });
  assert.equal(button.disabled, true);
  assert.equal(root.children.length, 1, 'checking indicator must appear before the request completes');
  assert.match(root.children[0].innerHTML, /Checking/i);
  await promise;
  assert.equal(root.children.length, 0);
  assert.equal(button.disabled, false);
  return dialogs;
}

(async () => {
  let dialogs = await run(async () => ({ ok: true, json: async () => ({ ok: true, available: false }) }));
  assert.equal(dialogs[0].title, 'Online update');
  dialogs = await run(async () => ({ ok: false, json: async () => ({ ok: false, error: 'untrusted request' }) }));
  assert.match(dialogs[0].message, /untrusted request/);
  dialogs = await run((_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(new Error('aborted')));
  }));
  assert.match(dialogs[0].message, /timed out/i);
  console.log('Update UI checking, error and timeout tests passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
