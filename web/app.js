// Application entry: loads data from the API, keeps the view state, and renders the toolbar and the table.

import {
  COLUMNS, COL, TOGGLES, makeState, encodeState, decodeState, sameState, builtinViews,
  filterSort, groupRows, valueCounts, valueLabel, passToggles, localDate, rowKey,
} from './model.js';
import { CELLS } from './cells.js';
import { renderDetail } from './detail.js';
import { h, age, stamp } from './dom.js';

const $ = (id) => document.getElementById(id);
const thead = document.querySelector('#table thead');
const tbody = document.querySelector('#table tbody');

const app = {
  meta: null,
  rows: [],
  byKey: new Map(),
  /** Saved views from the server, as `[{name, state}]`. */
  views: [],
  builtins: [],
  state: makeState(),
  /** Keys of rows with the expanded area open. */
  expanded: new Set(),
  /** `group column=value` ids of collapsed groups. */
  collapsed: new Set(),
  /** Keys of the rows that pass the current filters. */
  shown: new Set(),
  /** Loaded assessment history by row key: `{assessments}` or `{error}`. */
  history: new Map(),
  /** Built expanded areas by row object, so open areas keep their input across renders. */
  details: new WeakMap(),
};

const ctx = () => ({ me: app.meta?.me, now: Date.now(), patch });

// API.

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}

const rowPath = (row) => `${row.repo.split('/').map(encodeURIComponent).join('/')}/${row.number}`;

function setRows(rows) {
  app.rows = rows;
  app.byKey.clear();
  for (const r of rows) app.byKey.set(rowKey(r), r);
  app.history.clear();
}

async function loadRows() {
  setRows((await api('GET', 'api/rows')).rows);
}

async function loadViews() {
  app.views = ((await api('GET', 'api/views')).views ?? []).map((v) => ({ name: v.name, state: makeState(v.state) }));
}

async function patch(row, body) {
  try {
    const next = await api('PATCH', `api/user-state/${rowPath(row)}`, body);
    const i = app.rows.indexOf(app.byKey.get(rowKey(next)));
    if (i >= 0) app.rows[i] = next;
    app.byKey.set(rowKey(next), next);
    render();
  } catch (e) {
    flash(e.message);
  }
}

async function loadHistory(row) {
  const key = rowKey(row);
  try {
    app.history.set(key, await api('GET', `api/history/${rowPath(row)}`));
  } catch (e) {
    app.history.set(key, { error: e.message });
  }
  app.details.delete(app.byKey.get(key));
  render();
}

let flashTimer;
function flash(msg) {
  $('status').textContent = msg;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { $('status').textContent = ''; }, 8000);
}

// State.

function setState(part) {
  app.state = makeState({ ...app.state, ...part });
  const q = encodeState(app.state);
  history.replaceState(null, '', q ? `?${q}` : location.pathname);
  render();
}

function allViews() {
  return [...app.builtins.map((v) => ({ ...v, builtin: true })), ...app.views];
}

/** The view whose state equals the current state, if any. A saved view wins over a built-in one. */
function currentView() {
  const all = allViews();
  return all.reverse().find((v) => sameState(v.state, app.state)) ?? null;
}

// Rendering.

function render() {
  const c = ctx();
  const rows = filterSort(app.rows, app.state, c);
  app.shown = new Set(rows.map(rowKey));
  renderHead();
  renderBody(rows, c);
  renderToolbar(rows.length);
}

function renderHead() {
  const { sort, filters } = app.state;
  thead.replaceChildren(h('tr', null, app.state.cols.map((id) => {
    const i = sort.findIndex((k) => k.col === id);
    const mark = i < 0 ? '' : (sort[i].dir < 0 ? '▼' : '▲') + (sort.length > 1 ? i + 1 : '');
    return h('th', {
      class: `col-${id}${filters[id] ? ' filtered' : ''}`, 'data-col': id,
      title: 'Click to sort. Shift-click to add a sort key.',
      'aria-sort': i === 0 ? (sort[0].dir < 0 ? 'descending' : 'ascending') : null,
    }, COL[id].label, mark && h('span', { class: 'sort' }, mark));
  })));
}

function renderBody(rows, c) {
  const cols = app.state.cols.map((id) => COL[id]);
  const out = [];
  const groups = app.state.group ? groupRows(rows, app.state.group, c) : [{ key: null, rows }];
  for (const g of groups) {
    if (g.key !== null) {
      const id = `${app.state.group}=${g.key}`;
      const closed = app.collapsed.has(id);
      out.push(h('tr', { class: 'group', 'data-group': id },
        h('td', { colspan: cols.length },
          h('span', { class: 'caret' }, closed ? '▸' : '▾'), ` ${g.label} `,
          h('span', { class: 'muted' }, String(g.rows.length)))));
      if (closed) continue;
    }
    for (const r of g.rows) {
      const key = rowKey(r);
      const open = app.expanded.has(key);
      out.push(h('tr', {
        class: `row stale-${r.stale}${open ? ' open' : ''}`, 'data-key': key, tabindex: 0, 'aria-expanded': String(open),
      }, cols.map((col) => h('td', { class: `col-${col.id}${col.llm ? ' llm' : ''}` }, CELLS[col.id](r, c)))));
      if (open) out.push(h('tr', { class: 'detail' }, h('td', { colspan: cols.length }, detailFor(r))));
    }
  }
  if (!out.length) out.push(h('tr', null, h('td', { colspan: cols.length, class: 'muted' }, 'No PRs match.')));
  tbody.replaceChildren(...out);
}

const detailCtx = {
  get me() { return app.meta?.me; },
  patch,
  loadHistory,
  history: app.history,
  rowsByKey: app.byKey,
  isShown: (key) => app.shown.has(key),
  reveal,
};

function detailFor(row) {
  let node = app.details.get(row);
  if (!node) {
    node = renderDetail(row, detailCtx);
    app.details.set(row, node);
  }
  return node;
}

/** Opens the row with the key, scrolls to it and marks it for a moment. */
function reveal(key) {
  app.expanded.add(key);
  render();
  const tr = tbody.querySelector(`tr[data-key="${CSS.escape(key)}"]`);
  if (!tr) return;
  tr.scrollIntoView({ block: 'center' });
  tr.classList.add('flash');
  setTimeout(() => tr.classList.remove('flash'), 1500);
}

function renderToolbar(shownCount) {
  const cur = currentView();
  const sel = $('view');
  sel.replaceChildren(
    !cur && h('option', { value: '', selected: true }, 'Custom'),
    h('optgroup', { label: 'Built-in' }, app.builtins.map((v) =>
      h('option', { value: `b:${v.name}`, selected: cur?.builtin && cur.name === v.name }, v.name))),
    app.views.length > 0 && h('optgroup', { label: 'Saved' }, app.views.map((v) =>
      h('option', { value: `s:${v.name}`, selected: cur && !cur.builtin && cur.name === v.name }, v.name))));
  $('delete-view').disabled = !cur || !!cur.builtin;

  const search = $('search');
  if (search.value !== app.state.search) search.value = app.state.search;
  $('group').value = app.state.group ?? '';
  for (const [t, box] of toggleBoxes) box.checked = app.state.toggles[t];
  $('count').textContent = `${shownCount} of ${app.rows.length}`;

  const chips = Object.entries(app.state.filters).map(([id, vals]) => h('span', { class: 'chip' },
    `${COL[id].label}: ${vals.map((v) => valueLabel(COL[id], v)).join(', ')} `,
    h('button', { title: 'Remove filter', onclick: () => setFilter(id, []) }, '×')));
  if (chips.length > 1) chips.push(h('button', { onclick: () => setState({ filters: {} }) }, 'Clear filters'));
  $('chips').replaceChildren(...chips);
  $('chips').hidden = !chips.length;
}

function setFilter(id, vals) {
  setState({ filters: { ...app.state.filters, [id]: vals } });
}

function renderFilterPanel() {
  const c = { ...ctx(), today: localDate(Date.now()) };
  const base = app.rows.filter((r) => passToggles(r, app.state.toggles, c));
  $('filter-panel').replaceChildren(...COLUMNS.filter((col) => col.key).map((col) => {
    const active = new Set(app.state.filters[col.id] ?? []);
    const counts = new Map(valueCounts(base, col.id, c));
    for (const v of active) if (!counts.has(v)) counts.set(v, 0);
    return h('fieldset', null, h('legend', null, col.label), [...counts].map(([v, n]) => h('label', null,
      h('input', {
        type: 'checkbox', checked: active.has(v),
        onchange: (e) => {
          const next = new Set(app.state.filters[col.id] ?? []);
          if (e.target.checked) next.add(v); else next.delete(v);
          setFilter(col.id, [...next]);
        },
      }), ` ${valueLabel(col, v)} `, h('span', { class: 'muted' }, String(n)))));
  }));
}

function renderColumnPanel() {
  const shown = new Set(app.state.cols);
  $('column-panel').replaceChildren(...COLUMNS.map((col) => h('label', null,
    h('input', {
      type: 'checkbox', checked: shown.has(col.id),
      onchange: (e) => setState({ cols: e.target.checked ? [...app.state.cols, col.id] : app.state.cols.filter((x) => x !== col.id) }),
    }), ` ${col.label}`)),
  h('button', { onclick: () => { setState({ cols: undefined }); renderColumnPanel(); } }, 'Default columns'));
}

function renderSync() {
  const repos = app.meta?.repos ?? [];
  const syncing = repos.some((r) => r.syncing);
  const btn = $('sync');
  btn.disabled = syncing;
  btn.textContent = syncing ? 'Syncing…' : 'Sync';
  const times = repos.map((r) => r.last_sync_at).filter(Boolean).sort();
  const oldest = repos.some((r) => !r.last_sync_at) ? null : times[0];
  const info = $('sync-info');
  info.textContent = oldest ? `synced ${age(oldest, Date.now())} ago` : 'not synced';
  info.title = repos.map((r) => `${r.slug}: ${r.last_sync_at ? stamp(r.last_sync_at) : 'never'}${r.syncing ? ' (syncing)' : ''}`).join('\n');
  const failed = repos.filter((r) => r.last_error);
  const err = $('sync-error');
  err.textContent = failed.length ? `sync failed: ${failed.map((r) => r.slug).join(', ')}` : '';
  err.title = failed.map((r) => `${r.slug}: ${r.last_error}`).join('\n');
}

// Sync.

let pollTimer = null;

function pollMeta() {
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    try {
      app.meta = await api('GET', 'api/meta');
    } catch (e) {
      flash(e.message);
      return;
    }
    renderSync();
    if (!app.meta.repos.some((r) => r.syncing)) {
      clearInterval(pollTimer);
      pollTimer = null;
      await loadRows().catch((e) => flash(e.message));
      render();
    }
  }, 1500);
}

async function startSync() {
  try {
    await api('POST', 'api/sync', {});
  } catch (e) {
    flash(e.message);
    return;
  }
  for (const r of app.meta.repos) r.syncing = true;
  renderSync();
  pollMeta();
}

// Events.

const toggleBoxes = new Map();

function onHeaderClick(e) {
  const th = e.target.closest('th');
  if (!th) return;
  const id = th.dataset.col;
  const sort = app.state.sort;
  const i = sort.findIndex((k) => k.col === id);
  if (e.shiftKey) {
    setState({ sort: i < 0 ? [...sort, { col: id, dir: COL[id].firstDir ?? 1 }] : sort.map((k, j) => (j === i ? { ...k, dir: -k.dir } : k)) });
  } else {
    setState({ sort: [{ col: id, dir: i === 0 && sort.length === 1 ? -sort[0].dir : COL[id].firstDir ?? 1 }] });
  }
}

function onBodyClick(e) {
  if (e.target.closest('a, button, input, select, textarea, label, summary, tr.detail')) return;
  const g = e.target.closest('tr.group');
  if (g) {
    const id = g.dataset.group;
    if (!app.collapsed.delete(id)) app.collapsed.add(id);
    render();
    return;
  }
  const tr = e.target.closest('tr.row');
  if (!tr || getSelection().toString()) return;
  const key = tr.dataset.key;
  if (!app.expanded.delete(key)) app.expanded.add(key);
  render();
}

async function saveView() {
  const name = prompt('View name')?.trim();
  if (!name) return;
  if (app.builtins.some((v) => v.name === name)) {
    flash('That name is used by a built-in view.');
    return;
  }
  try {
    await api('PUT', `api/views/${encodeURIComponent(name)}`, { state: app.state });
    await loadViews();
  } catch (e) {
    flash(e.message);
  }
  render();
}

async function deleteView() {
  const cur = currentView();
  if (!cur || cur.builtin || !confirm(`Delete the view "${cur.name}"?`)) return;
  try {
    await api('DELETE', `api/views/${encodeURIComponent(cur.name)}`);
    await loadViews();
  } catch (e) {
    flash(e.message);
  }
  render();
}

function wireToolbar() {
  $('view').addEventListener('change', (e) => {
    const [kind, name] = [e.target.value.slice(0, 1), e.target.value.slice(2)];
    const v = (kind === 'b' ? app.builtins : app.views).find((x) => x.name === name);
    if (v) setState(v.state);
  });
  $('save-view').addEventListener('click', saveView);
  $('delete-view').addEventListener('click', deleteView);

  let searchTimer;
  $('search').addEventListener('input', (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => setState({ search: e.target.value }), 80);
  });

  $('group').replaceChildren(h('option', { value: '' }, 'none'),
    ...COLUMNS.filter((c) => c.key).map((c) => h('option', { value: c.id }, c.label)));
  $('group').addEventListener('change', (e) => setState({ group: e.target.value || null }));

  for (const [t, label] of Object.entries(TOGGLES)) {
    const box = h('input', { type: 'checkbox', onchange: (e) => setState({ toggles: { ...app.state.toggles, [t]: e.target.checked } }) });
    toggleBoxes.set(t, box);
    $('toggles').append(h('label', { class: 'toggle' }, box, ` ${label}`));
  }

  $('filters').addEventListener('toggle', (e) => { if (e.target.open) renderFilterPanel(); });
  $('columns').addEventListener('toggle', (e) => { if (e.target.open) renderColumnPanel(); });
  $('sync').addEventListener('click', startSync);
  thead.addEventListener('click', onHeaderClick);
  tbody.addEventListener('click', onBodyClick);
  // Enter on a focused row toggles its expanded area, and focus stays on the rebuilt row.
  tbody.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || !e.target.matches('tr.row')) return;
    const key = e.target.dataset.key;
    if (!app.expanded.delete(key)) app.expanded.add(key);
    render();
    tbody.querySelector(`tr[data-key="${CSS.escape(key)}"]`)?.focus();
  });

  document.addEventListener('click', (e) => {
    for (const d of document.querySelectorAll('details.menu[open]')) if (!d.contains(e.target)) d.open = false;
  });
  document.addEventListener('keydown', (e) => {
    const typing = e.target.closest?.('input, textarea, select');
    if (e.key === '/' && !typing) {
      e.preventDefault();
      $('search').focus();
    } else if (e.key === 'Escape') {
      const menus = document.querySelectorAll('details.menu[open]');
      if (menus.length) for (const d of menus) d.open = false;
      else if (e.target === $('search')) {
        clearTimeout(searchTimer);
        setState({ search: '' });
        e.target.blur();
      } else if (typing) e.target.blur();
    }
  });
}

async function init() {
  wireToolbar();
  try {
    const [meta, rows] = await Promise.all([api('GET', 'api/meta'), api('GET', 'api/rows')]);
    app.meta = meta;
    app.builtins = builtinViews(meta.me);
    setRows(rows.rows);
  } catch (e) {
    tbody.replaceChildren(h('tr', null, h('td', { class: 'bad' }, `Load failed: ${e.message}`)));
    return;
  }
  await loadViews().catch((e) => flash(e.message));
  app.state = decodeState(location.search);
  render();
  renderSync();
  if (app.meta.repos.some((r) => r.syncing)) pollMeta();
}

init();
