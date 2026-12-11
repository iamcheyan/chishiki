/* app.js — 引导 + hash 路由 + 快捷键 + 抽屉/大纲/返回顶部 */
const VSN = (import.meta.url.match(/\?v=\d+/) || [''])[0];
import { $, $$, showdialog } from './ui.js?v=32';
import * as tree from './tree.js?v=32';
import * as viewer from './viewer.js?v=32';
import * as editor from './editor.js?v=32';
import * as search from './search.js?v=32';
import * as gallery from './gallery.js?v=32';
import * as health from './health.js?v=32';

/* 固定 GitHub Light，不再读取旧主题偏好。 */
document.documentElement.dataset.theme = 'github-light';
document.documentElement.style.colorScheme = 'light';

/* ---------- 视图切换 ---------- */
const VIEWS = ['view-home', 'view-doc', 'view-editor', 'view-gallery', 'view-health'];
const LAYOUT_PREFS = 'chishiki:layout';
function readLayoutPrefs() {
  try { return JSON.parse(localStorage.getItem(LAYOUT_PREFS)) || {}; } catch (e) { return {}; }
}
function applyLayoutPrefs() {
  const p = readLayoutPrefs();
  const layout = $('#layout');
  layout.classList.toggle('sidebar-hidden', !!p.sidebarHidden);
  layout.classList.toggle('outline-hidden', !!p.outlineHidden);
  $('#btn-sidebar-toggle').setAttribute('aria-pressed', String(!!p.sidebarHidden));
  $('#btn-outline-toggle').setAttribute('aria-pressed', String(!!p.outlineHidden));
  $('#outline').classList.toggle('user-hidden', !!p.outlineHidden);
}
function toggleLayoutPref(key) {
  const p = readLayoutPrefs(); p[key] = !p[key];
  try { localStorage.setItem(LAYOUT_PREFS, JSON.stringify(p)); } catch (e) { /* noop */ }
  applyLayoutPrefs();
}
function showView(name) {
  for (const id of VIEWS) $('#' + id).hidden = id !== name;
  if (name !== 'view-doc') viewer.hideOutline(), hideMobileOutline();
  closeDrawer();
}

/* ---------- 路由 ---------- */
function parseHash() {
  const h = location.hash || '#/';
  const [pathPart, queryPart] = h.slice(1).split('?');
  const params = new URLSearchParams(queryPart || '');
  const seg = pathPart.split('/'); // ['', 'doc', rest...]
  const kind = seg[1] || '';
  const rest = seg.slice(2).join('/');
  return { kind, rest, params };
}

async function route() {
  const { kind, rest, params } = parseHash();
  // 离开编辑器: 脏内容同步落草稿, 停冲突轮询
  if (!$('#view-editor').hidden && kind !== 'edit') editor.leaveEditor();
  if (kind === 'doc' && rest) {
    const path = decodeURIComponent(rest);
    const anchor = params.get('h') || null;
    showView('view-doc');
    viewer.state.currentPath = path;
    tree.setCurrent(path);
    renderCrumb(path);
    updateStarBtn(path);
    try {
      await viewer.showDoc(path, anchor);
    } catch (e) {
      $('#md-body').innerHTML = `<p>Load failed: ${e.message}</p>`;
    }
  } else if (kind === 'edit' && rest) {
    const path = decodeURIComponent(rest);
    showView('view-editor');
    setCrumb(path + ' — Edit');
    tree.setCurrent(path);
    try {
      await editor.openEditor(path);
      editor.startConflictWatch();
    } catch (e) {
      location.hash = '#/doc/' + encodeURIComponent(path);
    }
  } else if (kind === 'health') {
    showView('view-health');
    setCrumb('Health check');
    tree.setCurrent(null);
    await health.showHealth();
  } else if (kind === 'gallery') {
    const dir = rest ? decodeURIComponent(rest) : '';
    showView('view-gallery');
    setCrumb(dir ? dir + ' — Gallery' : 'Gallery');
    tree.setCurrent(null);
    await gallery.showGallery(dir);
  } else {
    showView('view-home');
    viewer.state.currentPath = null;
    tree.setCurrent(null);
    setCrumb('');
    // 有文档时首页默认打开第一篇
    const first = firstDoc(tree.treeState.data);
    if (first) { location.hash = '#/doc/' + encodeURIComponent(first); return; }
  }
}

function firstDoc(nodes) {
  for (const n of nodes || []) {
    if (n.type === 'file') return n.path;
    const f = firstDoc(n.children);
    if (f) return f;
  }
  return null;
}

/* ---------- 收藏星标 ---------- */
function updateStarBtn(path) {
  const btn = $('#btn-star');
  btn.classList.toggle('on', !!path && tree.isStarred(path));
  btn.setAttribute('aria-pressed', btn.classList.contains('on') ? 'true' : 'false');
}
document.addEventListener('chishiki:star', () => updateStarBtn(viewer.state.currentPath));

/* ---------- 编辑按钮 ---------- */
// 打印结束(对话框关闭)后清理标记
window.addEventListener('afterprint', () => document.body.classList.remove('printing'));
$('#btn-export-pdf').addEventListener('click', () => {
  const p = currentDocPath();
  if (!p) return;
  document.body.classList.add('printing');   // @media print 只留正文
  window.print();                            // 浏览器"另存为 PDF"转 PDF
});
$('#btn-edit').addEventListener('click', () => {
  if (viewer.state.currentPath) location.hash = '#/edit/' + encodeURIComponent(viewer.state.currentPath);
});
$('#btn-star').addEventListener('click', () => {
  if (viewer.state.currentPath) tree.toggleStar(viewer.state.currentPath);
});
$('#btn-home-new').addEventListener('click', () => editor.newDocFlow(undefined));

/* ---------- 抽屉(移动) ---------- */
function openDrawer() {
  $('#sidebar').classList.add('open');
  const bd = $('#drawer-backdrop');
  bd.hidden = false;
}
function closeDrawer() {
  $('#sidebar').classList.remove('open');
  $('#drawer-backdrop').hidden = true;
}
$('#btn-menu').addEventListener('click', openDrawer);
$('#drawer-backdrop').addEventListener('click', closeDrawer);

/* ---------- 移动大纲面板 ---------- */
let mobileOutlineOpen = false;
function hideMobileOutline() {
  mobileOutlineOpen = false;
  $('#outline').removeAttribute('mobile-panel');
  $('#btn-outline').setAttribute('aria-expanded', 'false');
}
async function updateRequest(url, options = {}, timeoutMs = 0) {
  const controller = timeoutMs ? new AbortController() : null;
  const timer = controller && setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { cache: 'no-store', ...options, ...(controller ? { signal: controller.signal } : {}) });
    let data;
    try { data = await response.json(); } catch (error) {
      if (controller?.signal.aborted) throw error;
      throw new Error(`Invalid response from ${url} (HTTP ${response.status}).`);
    }
    if (!response.ok || data?.ok !== true) throw new Error(data?.error || data?.message || `HTTP ${response.status}`);
    return data;
  } catch (error) {
    if (controller?.signal.aborted) throw new Error('Update check timed out. Check your network connection and try again.');
    throw error;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

$('#btn-update').addEventListener('click', async e => {
  const button = e.currentTarget;
  button.disabled = true;
  let panel;
  let polling = false;
  let pollPromise;
  try {
    panel = document.createElement('div');
    panel.className = 'dlg-scrim';
    panel.innerHTML = `<div class="dlg update-dialog" role="dialog" aria-modal="true" aria-labelledby="update-check-title">
      <h3 id="update-check-title">Checking for updates</h3><p role="status">Checking for updates…</p>
      <progress aria-label="Checking for updates"></progress></div>`;
    $('#dialog-root').appendChild(panel);
    const check = await updateRequest('/api/update/check', {}, 40000);
    panel.remove(); panel = null;
    if (typeof check.available !== 'boolean') throw new Error('Update check response is missing available.');
    if (!check.available) {
      await showdialog({ title: 'Online update', message: check.message || 'Already up to date.', okText: 'OK' });
      return;
    }
    const confirmed = await showdialog({
      title: 'Update available',
      message: (check.message ? check.message + '\n\n' : '') + 'Save any open drafts before continuing. Restart the server after the update.',
      okText: 'Update', cancelText: 'Cancel',
    });
    if (!confirmed) return;
    const auth = await updateRequest('/api/update-token');
    if (typeof auth.token !== 'string' || !auth.token) throw new Error('Unable to authorize update.');

    panel = document.createElement('div');
    panel.className = 'dlg-scrim';
    panel.innerHTML = `<div class="dlg update-dialog" role="dialog" aria-modal="true" aria-labelledby="update-title">
      <h3 id="update-title">Updating</h3><p class="update-message" role="status">Starting update…</p>
      <progress class="update-progress" max="100" aria-label="Update progress"></progress>
      <p class="update-percent" aria-live="polite">Waiting for progress…</p></div>`;
    $('#dialog-root').appendChild(panel);
    const progress = panel.querySelector('progress');
    const message = panel.querySelector('.update-message');
    const percent = panel.querySelector('.update-percent');
    let latest;
    const result = await updateRequest('/api/update', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Update-Token': auth.token }, body: JSON.stringify({ confirm: true, revision: check.revision }),
    });
    if (result.state !== 'running') throw new Error('Unexpected update response; check the server before retrying.');
    polling = true;
    pollPromise = (async () => {
      let failures = 0;
      while (polling) {
        try {
          const state = await updateRequest('/api/update/progress');
          if (!polling) break;
          latest = state;
          failures = 0;
          if (Number.isFinite(state.completed) && Number.isFinite(state.total) && state.total > 0 && state.completed >= 0 && state.completed <= state.total) {
            progress.value = state.completed / state.total * 100;
            percent.textContent = `${state.completed} / ${state.total} (${Math.round(progress.value)}%)`;
          } else {
            progress.removeAttribute('value');
            percent.textContent = 'Waiting for progress…';
          }
          message.textContent = state.message || (state.phase ? `Updating: ${state.phase}` : 'Updating…');
          if (state.state === 'completed' || state.state === 'failed') break;
        } catch {
          if (polling) { progress.removeAttribute('value'); percent.textContent = 'Progress unavailable; update may still be running.'; }
          if (++failures >= 3) break;
        }
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
    })();
    await pollPromise;
    if (!latest || latest.state !== 'completed') throw new Error(latest?.state === 'failed' ? (latest.error || latest.message || 'Update failed.') : 'Progress unavailable; update outcome is unknown. Check the server before retrying.');
    polling = false;
    panel.remove(); panel = null;
    await showdialog({ title: 'Update successful', message: (result.message || latest?.message || 'Update completed.') + '\nPlease restart the server to apply the update.', okText: 'OK' });
  } catch (error) {
    polling = false;
    if (panel) panel.remove();
    const detail = error.message || 'Network error';
    await showdialog({ title: detail.includes('outcome is unknown') || detail.includes('check the server before retrying') ? 'Update status unknown' : 'Update failed', message: detail, okText: 'OK' });
  } finally {
    polling = false;
    button.disabled = false;
  }
});
$('#btn-sidebar-toggle').addEventListener('click', () => toggleLayoutPref('sidebarHidden'));
$('#btn-outline-toggle').addEventListener('click', () => toggleLayoutPref('outlineHidden'));
applyLayoutPrefs();
$('#btn-outline').addEventListener('click', () => {
  mobileOutlineOpen = !mobileOutlineOpen;
  if (mobileOutlineOpen) {
    $('#outline').setAttribute('mobile-panel', '');
    $('#outline').hidden = false;
  } else hideMobileOutline();
  $('#btn-outline').setAttribute('aria-expanded', String(mobileOutlineOpen));
});

// 面板内点链接 → 跳转后收起
$('#outline-nav').addEventListener('click', e => {
  if (mobileOutlineOpen && e.target.closest('a')) hideMobileOutline();
});

/* ---------- 返回顶部 ---------- */
const main = $('#main');
main.addEventListener('scroll', () => {
  $('#back-top').hidden = main.scrollTop < 600;
  viewer.spyScroll();
}, { passive: true });
$('#back-top').addEventListener('click', () => main.scrollTo({ top: 0, behavior: 'smooth' }));

/* ---------- 锚点事件(同文档搜索跳转) ---------- */
document.addEventListener('chishiki:anchor', e => {
  const id = e.detail;
  if (!id) return;
  const el = $('#md-body').querySelector(`[id="${CSS.escape(id)}"]`);
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
});

/* ---------- 搜索入口 ---------- */
$('#btn-search-top').addEventListener('click', () => search.open());
$('#btn-newdoc-top').addEventListener('click', () => editor.newDocFlow(undefined));
$('#btn-health').addEventListener('click', () => { location.hash = '#/health'; });

/* ---------- 快捷键 ---------- */
document.addEventListener('keydown', e => {
  const mod = e.metaKey || e.ctrlKey;
  if (mod && (e.key === 'k' || e.key === 'K')) {
    e.preventDefault();
    if (search.isOpen()) search.close(); else search.open();
  } else if (mod && (e.key === 's' || e.key === 'S')) {
    if (!$('#view-editor').hidden) { e.preventDefault(); editor.save(); }
  } else if (mod && (e.key === 'e' || e.key === 'E')) {
    // 文档视图 → Edit(帮助面板承诺的 ⌘E, 此前未实现)
    const cur = viewer.state.currentPath;
    if (cur && $('#view-doc').hidden === false) { e.preventDefault(); location.hash = '#/edit/' + encodeURIComponent(cur); }
  } else if (mod && (e.key === 'n' || e.key === 'N')) {
    e.preventDefault();
    editor.newDocFlow(undefined);
  } else if (e.key === 'Escape') {
    if (viewer.lightboxIsOpen()) return; // lightbox 自行处理
    if (!$('#search-panel').hidden) { search.close(); return; }
    if (mobileOutlineOpen) { hideMobileOutline(); return; }
    if ($('#sidebar').classList.contains('open')) { closeDrawer(); return; }
  }
});

/* ---------- Lightbox Esc ---------- */
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || !viewer.lightboxIsOpen()) return;
  viewer.lightboxClose();
});
document.addEventListener('keydown', e => {
  if (!viewer.lightboxIsOpen()) return;
  if (e.key === 'ArrowLeft') document.getElementById('lb-prev').click();
  if (e.key === 'ArrowRight') document.getElementById('lb-next').click();
});

/* ---------- 响应式辅助类 ---------- */
function syncResponsive() {
  const mobile = innerWidth < 768;
  $('#btn-menu').hidden = !mobile;
  $('#btn-outline').hidden = !mobile;
  if (!mobile) hideMobileOutline();
}
addEventListener('resize', syncResponsive);

/* ---------- boot ---------- */
async function boot() {
  tree.setupTabs();
  search.init();
  editor.initFileInput();
  syncResponsive();
  await tree.refresh().catch(() => {});
  addEventListener('hashchange', route);
  viewer.watchScroll(() => viewer.state.currentPath);
  await route();
  // 空闲时预载搜索索引
  setTimeout(() => search.loadIndex().catch(() => {}), 1200);
}
boot();


/* setCrumb: 纯文本视图的面包屑(套 .crumb-txt 以保留 ellipsis) */
function setCrumb(text) {
  const el = document.getElementById('crumb');
  el.textContent = '';
  if (!text) return;
  const s = document.createElement('span');
  s.className = 'crumb-txt';
  s.textContent = text;
  el.appendChild(s);
}
function renderCrumb(path) {
  const el = document.getElementById('crumb');
  el.textContent = '';
  // 文字段: 承接截断(ellipsis 只作用于这里, copy 按钮不被裁掉)
  const txt = document.createElement('span');
  txt.className = 'crumb-txt';
  el.appendChild(txt);
  const parts = path.split('/');
  parts.forEach((seg, i) => {
    if (i) txt.appendChild(document.createTextNode(' / '));
    if (i === parts.length - 1) {
      txt.appendChild(document.createTextNode(seg));
      const cp = document.createElement('button');
      cp.type = 'button';
      cp.className = 'crumb-copy';
      cp.setAttribute('aria-label', 'Copy link');
      cp.title = 'Copy link';
      cp.addEventListener('click', async () => {
        const url = location.origin + '/#/doc/' + encodeURIComponent(path);
        try { await navigator.clipboard.writeText(url); }
        catch (e) {
          const ta = document.createElement('textarea');
          ta.value = url; document.body.appendChild(ta); ta.select();
          document.execCommand('copy'); ta.remove();
        }
        import('./ui.js' + VSN).then(m => m.toast('Link copied'));
      });
      el.appendChild(cp);
    } else {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'crumb-dir';
      b.textContent = seg;
      b.addEventListener('click', () => {
        // 展开并滚到该目录
        import('./tree.js' + VSN).then(m => m.expandTo && m.expandTo(parts.slice(0, i + 1).join('/')));
      });
      txt.appendChild(b);
    }
  });
}

/* ---------- 快捷键帮助面板(? 呼出) ---------- */
const SHORTCUTS = [
  ['⌘/Ctrl + K', 'Full-text search'],
  ['⌘/Ctrl + E', 'Edit document'],
  ['⌘/Ctrl + S', 'Save (editor)'],
  ['Esc', 'Close search or dialog'],
  ['?', 'This help'],
];
export function toggleShortcutHelp() {
  let el = document.getElementById('shortcut-help');
  if (el) { el.hidden = !el.hidden; return; }
  el = document.createElement('div');
  el.id = 'shortcut-help';
  el.className = 'scrim';
  el.addEventListener('click', e => { if (e.target === el) el.hidden = true; });
  const card = document.createElement('div');
  card.className = 'sc-help';
  card.innerHTML = '<h2>Keyboard shortcuts</h2>' +
    SHORTCUTS.map(([k, v]) => `<div class="sc-row"><kbd>${k}</kbd><span>${v}</span></div>`).join('') +
    '<button type="button" class="sc-close">Close</button>';
  card.querySelector('.sc-close').addEventListener('click', () => { el.hidden = true; });
  el.appendChild(card);
  document.body.appendChild(el);
}
document.addEventListener('keydown', e => {
  if (e.key === '?' && !e.ctrlKey && !e.metaKey && !e.altKey) {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    e.preventDefault();
    toggleShortcutHelp();
  }
});


export function currentDocPath() { return viewer.state.currentPath; }
