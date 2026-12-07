// Application entry: loads data from the API, keeps the view state, and renders the toolbar and the table.

import {
  COLUMNS, COL, TOGGLES, makeState, makeLayout, moveColumn, fitWidth, encodeState, decodeState, sameState, builtinViews,
  filterSort, groupRows, valueCounts, valueLabel, passToggles, localDate, rowKey, isSnoozed,
} from './model.js';
import { CELLS } from './cells.js';
import { renderDetail } from './detail.js';
import { h, age, stamp } from './dom.js';

const $ = (id) => document.getElementById(id);
const table = $('table');
const colgroup = document.querySelector('#table colgroup');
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
  /** Column order and widths for the whole tool, as made by `makeLayout`. Not part of a view. */
  layout: makeLayout(null),
  /** Keys of rows with the expanded area open. */
  expanded: new Set(),
  /** `group column=value` ids of collapsed groups. */
  collapsed: new Set(),
  /** Keys of the rows that pass the current filters. */
  shown: new Set(),
  /** Loaded assessment history by row key: `{assessments}` or `{error}`. */
  history: new Map(),
  /** Built expanded areas by row object, as `{node, cols}`, so open areas keep their input across renders. */
  details: new WeakMap(),
  /** A hue for each area, spread evenly over the sorted areas. */
  areaHues: new Map(),
};

/** Permission maps by repo slug, from `/api/meta`. */
const permissions = () => Object.fromEntries((app.meta?.repos ?? []).map((r) => [r.slug, r.permissions ?? {}]));

const ctx = () => ({
  me: app.meta?.me, now: Date.now(), today: localDate(Date.now()), permissions: permissions(), patch, areaHue: (a) => app.areaHues.get(a) ?? 0,
});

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
  const areas = [...new Set(rows.flatMap((r) => r.areas ?? []))].sort();
  app.areaHues = new Map(areas.map((a, i) => [a, Math.round((i * 360) / areas.length + 200) % 360]));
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

async function loadLayout() {
  app.layout = makeLayout((await api('GET', 'api/layout')).layout);
}

function saveLayout() {
  api('PUT', 'api/layout', { layout: app.layout }).catch((e) => flash(e.message));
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

/** The shown columns in layout order. */
const visibleCols = () => app.layout.order.filter((id) => app.state.cols.includes(id));

/** The width of a column in pixels: the user's, else the default. */
const colWidth = (id) => app.layout.widths[id] ?? COL[id].width;

/** The least width of a column, and of a people column (one picture and the padding). */
const MIN_WIDTH = 16, MIN_PEOPLE_WIDTH = 42;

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
  const ids = visibleCols();
  // The table is as wide as its columns; a wider table scrolls to the right. In a wider window the
  // filler column takes the free width, so the rows reach the right edge.
  colgroup.replaceChildren(...ids.map((id) => h('col', { 'data-col': id, style: `width:${colWidth(id)}px` })), h('col'));
  table.style.width = `${ids.reduce((sum, id) => sum + colWidth(id), 0)}px`;
  thead.replaceChildren(h('tr', null, ids.map((id) => {
    const i = sort.findIndex((k) => k.col === id);
    const mark = i < 0 ? '' : (sort[i].dir < 0 ? '▼' : '▲') + (sort.length > 1 ? i + 1 : '');
    return h('th', {
      class: `col-${id}${filters[id] ? ' filtered' : ''}`, 'data-col': id, draggable: 'true',
      title: 'Click to sort. Shift-click to add a sort key. Drag to move. Drag the right edge to resize.',
      'aria-sort': i === 0 ? (sort[0].dir < 0 ? 'descending' : 'ascending') : null,
      'aria-label': COL[id].label,
    }, h('span', { class: 'label' }, COL[id].head ?? COL[id].label, mark && h('span', { class: 'sort' }, mark)),
    h('span', { class: 'resizer', title: 'Drag to resize. Double-click to fit.' }));
  }), h('th', { class: 'filler' })));
}

function renderBody(rows, c) {
  const cols = visibleCols().map((id) => COL[id]);
  const span = cols.length + 1;
  const tdClass = Object.fromEntries(cols.map((col) => [col.id,
    `col-${col.id}${col.llm ? ' llm' : ''}${colWidth(col.id) < col.compactBelow ? ' compact' : ''}`]));
  const out = [];
  const groups = app.state.group ? groupRows(rows, app.state.group, c) : [{ key: null, rows }];
  for (const g of groups) {
    if (g.key !== null) {
      const id = `${app.state.group}=${g.key}`;
      const closed = app.collapsed.has(id);
      out.push(h('tr', { class: 'group', 'data-group': id },
        h('td', { colspan: span },
          h('span', { class: 'caret' }, closed ? '▸' : '▾'), ` ${g.label} `,
          h('span', { class: 'muted' }, String(g.rows.length)))));
      if (closed) continue;
    }
    for (const [i, r] of g.rows.entries()) {
      const key = rowKey(r);
      const open = app.expanded.has(key);
      out.push(h('tr', {
        class: `row stale-${r.stale}${i % 2 ? ' alt' : ''}${open ? ' open' : ''}${isSnoozed(r, c.today) ? ' snoozed' : ''}`, 'data-key': key, tabindex: 0,
        'aria-expanded': String(open),
      }, cols.map((col) => h('td', { class: tdClass[col.id] }, col.id === 'title' ? CELLS.title(r, c) : h('span', { class: 'cell' }, CELLS[col.id](r, c)))), h('td', { class: 'filler' })));
      if (open) out.push(h('tr', { class: 'detail' }, h('td', { colspan: span }, detailFor(r))));
    }
  }
  if (!out.length) out.push(h('tr', null, h('td', { colspan: span, class: 'muted' }, 'No PRs match.')));
  tbody.replaceChildren(...out);
  // A clamped discussion that fits needs no clamp. This needs layout, so it runs after insertion.
  for (const more of tbody.querySelectorAll('button.more:not([data-checked])')) {
    const md = more.previousElementSibling;
    more.dataset.checked = '';
    if (md.scrollHeight <= md.clientHeight + 4) {
      md.classList.remove('clamped');
      more.hidden = true;
    }
  }
}

const detailCtx = {
  get me() { return app.meta?.me; },
  patch,
  loadHistory,
  history: app.history,
  rowsByKey: app.byKey,
  cols: () => app.state.cols,
  get permissions() { return permissions(); },
  isShown: (key) => app.shown.has(key),
  reveal,
};

function detailFor(row) {
  const cols = app.state.cols.join();
  let d = app.details.get(row);
  if (d?.cols !== cols) {
    d = { node: renderDetail(row, detailCtx), cols };
    app.details.set(row, d);
  }
  return d.node;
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

  const chips = Object.entries(app.state.filters).map(([id, vals]) => h('span', { class: 'fchip' },
    `${COL[id].label}: ${vals.map((v) => valueLabel(COL[id], v)).join(', ')} `,
    h('button', { title: 'Remove filter', onclick: () => setFilter(id, []) }, '×')));
  if (chips.length > 1) chips.push(h('button', { onclick: () => setState({ filters: {} }) }, 'Clear filters'));
  $('chips').replaceChildren(...chips);
  $('chips').hidden = !chips.length;
}

function setFilter(id, vals) {
  setState({ filters: { ...app.state.filters, [id]: vals } });
}

/** Lists with more values than this get a text box to narrow them. */
const LONG_LIST = 10;

/**
 * Builds the filter panel: one list for each discrete column with two values or more, or with an
 * active filter.
 */
function renderFilterPanel() {
  const c = ctx();
  const base = app.rows.filter((r) => passToggles(r, app.state.toggles, c));
  const lists = [];
  for (const col of COLUMNS.filter((x) => x.key)) {
    const active = app.state.filters[col.id] ?? [];
    const counts = new Map(valueCounts(base, col.id, c));
    for (const v of active) if (!counts.has(v)) counts.set(v, 0);
    if (counts.size < 2 && !active.length) continue;
    // Values with no rank order list the most common first.
    const entries = col.order ? [...counts] : [...counts].sort((x, y) => y[1] - x[1]);
    const items = entries.map(([v, n]) => h('label', { 'data-text': valueLabel(col, v).toLowerCase() },
      h('input', {
        type: 'checkbox', checked: active.includes(v),
        onchange: (e) => {
          const next = new Set(app.state.filters[col.id] ?? []);
          if (e.target.checked) next.add(v); else next.delete(v);
          setFilter(col.id, [...next]);
        },
      }), h('span', null, valueLabel(col, v)), h('span', { class: 'n' }, String(n))));
    // A long list shows its first values and the checked ones; the text box finds the others.
    const narrowTo = (q) => items.forEach((it, i) => {
      it.hidden = !it.querySelector('input').checked && (q ? !it.dataset.text.includes(q) : i >= LONG_LIST);
    });
    const narrow = counts.size > LONG_LIST && h('input', {
      type: 'search', placeholder: `Find (${counts.size})`, class: 'narrow',
      oninput: (e) => narrowTo(e.target.value.toLowerCase()),
    });
    if (narrow) narrowTo('');
    lists.push(h('fieldset', null, h('legend', null, col.label), narrow, h('div', { class: 'values' }, items)));
  }
  $('filter-panel').replaceChildren(...lists);
}

/** Lists all columns in layout order. Showing or hiding a column does not move it. */
function renderColumnPanel() {
  const shown = new Set(app.state.cols);
  $('column-panel').replaceChildren(...app.layout.order.map((id) => h('label', null,
    h('input', {
      type: 'checkbox', checked: shown.has(id),
      onchange: (e) => setState({ cols: e.target.checked ? [...app.state.cols, id] : app.state.cols.filter((x) => x !== id) }),
    }), ` ${COL[id].label}`)),
  h('div', { class: 'buttons' },
    h('button', { onclick: () => { setState({ cols: undefined }); renderColumnPanel(); } }, 'Default columns'),
    h('button', { onclick: () => { setLayout(makeLayout(null)); renderColumnPanel(); } }, 'Reset layout')));
}

function setLayout(layout) {
  app.layout = layout;
  saveLayout();
  render();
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

/** True while a resize gesture is in progress or has just ended, so the header click does not sort. */
let resizing = false;

function onHeaderClick(e) {
  const th = e.target.closest('th[data-col]');
  if (!th || resizing || e.target.closest('.resizer')) return;
  const id = th.dataset.col;
  const sort = app.state.sort;
  const i = sort.findIndex((k) => k.col === id);
  if (e.shiftKey) {
    setState({ sort: i < 0 ? [...sort, { col: id, dir: COL[id].firstDir ?? 1 }] : sort.map((k, j) => (j === i ? { ...k, dir: -k.dir } : k)) });
  } else {
    setState({ sort: [{ col: id, dir: i === 0 && sort.length === 1 ? -sort[0].dir : COL[id].firstDir ?? 1 }] });
  }
}

/**
 * Moves a column by dragging its header. The drop goes to the gap nearest the pointer: the left or
 * the right edge of the header under it. A marker shows that gap.
 */
function wireColumnDrag() {
  let dragged = null;
  const clear = () => thead.querySelectorAll('.drop-left, .drop-right').forEach((th) => th.classList.remove('drop-left', 'drop-right'));
  /** The target column and side under the pointer, or null if the drop would change nothing. */
  const dropAt = (e) => {
    const th = e.target.closest('th[data-col]');
    if (!dragged || !th) return null;
    const r = th.getBoundingClientRect();
    const side = e.clientX < r.left + r.width / 2 ? 'left' : 'right';
    const order = moveColumn(app.layout.order, app.state.cols, dragged, th.dataset.col, side);
    return order === app.layout.order ? null : { th, side, order };
  };
  thead.addEventListener('dragstart', (e) => {
    if (resizing) {
      e.preventDefault();
      return;
    }
    dragged = e.target.closest('th')?.dataset.col ?? null;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', dragged ?? '');
  });
  thead.addEventListener('dragover', (e) => {
    if (!dragged) return;
    e.preventDefault();
    clear();
    const at = dropAt(e);
    if (at) at.th.classList.add(`drop-${at.side}`);
  });
  thead.addEventListener('dragleave', clear);
  thead.addEventListener('drop', (e) => {
    e.preventDefault();
    clear();
    const at = dropAt(e);
    dragged = null;
    if (at) setLayout({ ...app.layout, order: at.order });
  });
  thead.addEventListener('dragend', () => { dragged = null; clear(); });
}

/** Resizes a column by dragging the right edge of its header. A double-click fits the content. */
function wireColumnResize() {
  thead.addEventListener('pointerdown', (e) => {
    const handle = e.target.closest('.resizer');
    if (!handle) return;
    e.preventDefault();
    resizing = true;
    const id = handle.parentElement.dataset.col;
    const col = colgroup.querySelector(`col[data-col="${id}"]`);
    const start = e.clientX, startW = colWidth(id), tableW = parseFloat(table.style.width);
    let width = startW;
    let compact = startW < COL[id].compactBelow;
    handle.setPointerCapture(e.pointerId);
    const move = (ev) => {
      // The table grows with the column, so the other columns keep their widths.
      width = Math.max(COL[id].people ? MIN_PEOPLE_WIDTH : MIN_WIDTH, startW + ev.clientX - start);
      col.style.width = `${width}px`;
      table.style.width = `${tableW + width - startW}px`;
      if (compact !== width < COL[id].compactBelow) {
        compact = !compact;
        for (const td of tbody.querySelectorAll(`td.col-${id}`)) td.classList.toggle('compact', compact);
      }
    };
    const up = () => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', up);
      setTimeout(() => { resizing = false; });
      if (width !== startW) setLayout({ ...app.layout, widths: { ...app.layout.widths, [id]: width } });
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
  });
  thead.addEventListener('dblclick', (e) => {
    const handle = e.target.closest('.resizer');
    if (!handle) return;
    const id = handle.parentElement.dataset.col;
    // In a very wide column nothing is cut or wrapped, so the extent of each cell's content is its natural width.
    colgroup.querySelector(`col[data-col="${id}"]`).style.width = '4000px';
    table.style.width = 'auto';
    const range = document.createRange();
    const cells = [handle.parentElement, ...tbody.querySelectorAll(`td.col-${id}`)];
    // A people column fits its full form, pictures and logins; other columns fit the form that shows.
    const compact = !COL[id].people && colWidth(id) < COL[id].compactBelow;
    if (COL[id].people) for (const c of cells) c.classList.remove('compact');
    const width = fitWidth(id, cells.map((c) => {
      range.selectNodeContents(c.querySelector('.label') ?? c);
      const style = getComputedStyle(c);
      return range.getBoundingClientRect().width + ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth']
        .reduce((sum, p) => sum + parseFloat(style[p]), 0);
    }));
    // The fitted width keeps the form that was measured on the right side of the compact threshold.
    const below = COL[id].compactBelow;
    const fitted = !below ? width : compact ? Math.min(width, below - 1) : Math.max(width, below);
    setLayout({ ...app.layout, widths: { ...app.layout.widths, [id]: fitted } });
  });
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
  wireColumnDrag();
  wireColumnResize();

  const theme = $('theme');
  theme.value = document.documentElement.dataset.theme ?? 'auto';
  theme.addEventListener('change', () => {
    document.documentElement.dataset.theme = theme.value;
    localStorage.setItem('pr-triage.theme', theme.value);
  });
  // The expanded area is as wide as the visible part of the table, so it can center in it.
  const scroll = $('scroll');
  new ResizeObserver(() => table.style.setProperty('--view-width', `${scroll.clientWidth}px`)).observe(scroll);
  tbody.addEventListener('click', onBodyClick);
  // The next-action card opens to the left when it does not fit to the right.
  tbody.addEventListener('mouseover', (e) => {
    const td = e.target.closest?.('td.col-next');
    if (td) td.classList.toggle('flip', td.getBoundingClientRect().left + 380 > document.documentElement.clientWidth);
  });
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
  await Promise.all([loadViews(), loadLayout()]).catch((e) => flash(e.message));
  app.state = decodeState(location.search);
  render();
  renderSync();
  if (app.meta.repos.some((r) => r.syncing)) pollMeta();
}

init();
